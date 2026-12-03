# Design Document: Evolving Steering Docs

## Overview

Evolving Steering Docs is a Python orchestrator that runs an evolutionary algorithm over Kiro steering files. Each candidate (a *genome*) is an ordered list of steering rules. The orchestrator renders a genome to `.kiro/steering/evolved.md`, drops it into a fresh copy of a small benchmark repository, runs Kiro headlessly with a fixed custom agent, then copies in hidden tests and scores the variant by pytest pass rate. Scores feed selection, crossover and mutation, which produce the next generation. A second custom agent (the *mutator*) rewrites rules using summaries of failed transcripts, so the search is partly LLM-guided.

The engine is split into small modules with narrow interfaces: genome representation (`genome.py`), task loading (`tasks.py`), workspace isolation (`sandbox.py`), Kiro invocation (`runner.py`), test scoring (`scorer.py`), cached parallel evaluation with racing and a hard budget (`evaluate.py`), pure evolutionary operators (`evolve.py`), the LLM mutator (`mutator.py`), reporting (`report.py`), cooperative run control (`runctl.py`) and the command-line entry points (`cli.py`). All randomness flows through seeded `random.Random` instances, and every artifact (population, results, transcripts) is written as plain JSON/JSONL/text under `runs/<experiment>/gen_NNN/`, which makes resume and reporting simple file reads. Two files at the top level of an experiment directory, `run.lock` and `STOP_REQUESTED`, let a supervisor (the training dashboard) prevent concurrent runs and stop a run gracefully; a stop ends the process with exit code 4 and leaves the experiment resumable.

Evaluation cost is the main risk. The design controls it in five ways: tiny benchmark tasks, a content-addressed result cache keyed on `(genome, task, repeat, runner fingerprint)`, racing that stops evaluating candidates that provably cannot reach the elite set, a small thread-pool worker limit sized for rate limits, and a hard run-count budget that aborts before the cap is exceeded. The runner is a swappable protocol, so a `FakeRunner` with scripted results exercises the whole engine offline, and Hypothesis property tests check the engine invariants without spending credits.

### Kiro features used

| Kiro feature | Role in this system |
|---|---|
| Steering (`.kiro/steering/*.md`, `inclusion: always`) | The evolved artifact. One rendered file per candidate. |
| Custom agents (`.kiro/agents/*.json`) | `evaluated` agent (fixed prompt, full toolset, loads workspace steering as a resource) and `mutator` agent (rewrites rules, read-only tools, JSON output). |
| Headless mode (`KIRO_API_KEY`, `--no-interactive`) | Unattended runs; response printed to stdout, process exits. |
| `--agent <name>`, `--model <id>`, `--v2/--v3` | Agent, model and harness pinning. All configurable; harness must be named explicitly so runs don't drift with CLI defaults. |
| Hooks (optional) | A `PreToolUse` guard hook in the evaluated agent that denies tool calls touching paths outside the workspace or under `tests/`. Defense in depth only; isolation does not depend on it. |
| Exit codes, optional `--output-format stream-json` | Distinguish infrastructure failure from agent behaviour; stream-json gives structured `runError` records (`errorType` such as `ThrottlingException`) on V3. |

## Architecture

```mermaid
graph TD
    CLI[cli.py<br/>init / run / resume / report / eval-heldout] --> LOOP[Main loop<br/>cli.run_generations]
    LOOP --> EVO[evolve.py<br/>pure operators, seeded RNG]
    LOOP --> EVAL[evaluate.py<br/>cache, pool, racing, budget]
    LOOP --> STORE[(runs/&lt;exp&gt;/gen_NNN/<br/>population.json, results.jsonl,<br/>transcripts/)]
    EVO --> GEN[genome.py<br/>Rule pool, Genome, render, JSON]
    EVO --> MUT[mutator.py<br/>LLM rewrite + validation + fallback]
    MUT --> RUNNER
    MUT --> EVO
    EVAL --> CACHE[(cache.jsonl)]
    EVAL --> BUDGET[BudgetGuard]
    EVAL --> JOB[run_job]
    JOB --> TASKS[tasks.py<br/>prompt.md, repo_template/, tests/]
    JOB --> SB[sandbox.py<br/>LocalSandbox / DockerSandbox]
    JOB --> RUNNER[runner.py<br/>Runner protocol:<br/>KiroRunner / FakeRunner]
    JOB --> SCORER[scorer.py<br/>pytest + JUnit XML]
    RUNNER --> KIRO[[kiro-cli chat --no-interactive]]
    SCORER --> PYTEST[[pytest --junitxml]]
    CLI --> REPORT[report.py<br/>fitness plot, diff, held-out table]
    REPORT --> STORE
    CLI --> RUNCTL["runctl.py<br/>run.lock, STOP_REQUESTED,<br/>exit codes, runs-dir"]
    EVAL --> STOPSIG[StopSignal protocol]
    MUT --> STOPSIG
    STOPSIG --> RUNCTL
```

Dependency direction is strictly downward: `genome`, `tasks` and `evolve` import no I/O modules; `evaluate` depends on `sandbox`, `runner`, `scorer` only through protocols; `cli` wires concrete implementations together. `runctl.py` imports only the standard library. `evaluate` and `mutator` see it only through the `StopSignal` protocol and the `StopRequested` exception. This keeps `evolve.py` and most of `genome.py` testable as pure functions.

## Sequence Diagrams

### One evaluation job (genome × task × repeat)

```mermaid
sequenceDiagram
    participant E as Evaluator
    participant C as Cache
    participant B as BudgetGuard
    participant S as Sandbox
    participant R as Runner
    participant K as kiro-cli
    participant Sc as Scorer

    E->>C: lookup(cache_key)
    alt hit (status OK)
        C-->>E: JobResult
    else miss
        E->>B: reserve(kind="agent")
        B-->>E: ok / raise BudgetExceeded
        E->>S: create(task, genome)
        S-->>E: Workspace(repo copy + steering + agent json, no tests)
        E->>R: run(workspace, prompt, timeout)
        R->>K: kiro-cli chat --no-interactive --trust-all-tools --agent evaluated ...
        K-->>R: stdout, stderr, exit code
        R-->>E: RunResult(stdout stripped, code, seconds, credits?)
        E->>E: save transcript to gen_NNN/transcripts/<digest>-a<attempt>.txt
        alt runner harness error (timeout / nonzero exit / throttling)
            E->>E: retry with backoff (up to max_retries)
        else agent finished
            E->>S: install_hidden_tests(workspace, task)
            E->>Sc: score(workspace)
            Sc-->>E: ScoreResult(status, passed, total)
        end
        E->>S: cleanup(workspace)
        E->>C: put(cache_key, JobResult) (only status OK)
    end
```

### One generation

```mermaid
sequenceDiagram
    participant L as Main loop
    participant Ev as evaluate()
    participant Evo as evolve.py
    participant M as Mutator
    participant D as Disk

    L->>Ev: evaluate(pop, train_tasks, repeats, racing=True)
    Ev-->>L: dict[genome_id, Fitness]
    L->>Evo: select_elites(pop, scores, k)
    Evo-->>L: elites
    L->>Evo: breed(elites, scores, rng, mutator, n_children)
    loop per child
        Evo->>Evo: tournament pick parents, crossover
        alt rng < p_llm
            Evo->>M: llm_mutate(parent, failure_summaries)
            M-->>Evo: Genome (valid) or structural fallback
        else
            Evo->>Evo: structural_mutate(child, pool, rng)
        end
    end
    Evo-->>L: children
    L->>D: write gen_NNN/population.json, generation.json, _COMPLETE
```

### LLM-guided mutation with fallback

```mermaid
sequenceDiagram
    participant Evo as evolve.breed
    participant M as mutator.llm_mutate
    participant R as Runner
    participant V as validate

    Evo->>M: parent genome, failure summaries, rng
    M->>M: build prompt (rules + summaries + JSON schema)
    M->>R: run(mutator_workdir, prompt, agent="mutator")
    R-->>M: RunResult
    M->>M: strip_ansi, extract_json_object
    M->>V: validate_mutator_payload(obj)
    alt valid payload and valid genome
        M-->>Evo: MutationOutcome(genome, source="llm")
    else parse / schema / genome validation failure / harness error
        M->>M: log reason
        M-->>Evo: MutationOutcome(structural_mutate(parent), source="fallback", reason)
    end
```

### Stop request mid-generation, then resume

```mermaid
sequenceDiagram
    participant Op as Operator or Dashboard
    participant CLI as cli.run_command
    participant RC as runctl
    participant L as run_generations
    participant Ev as evaluate
    participant W as Worker threads
    participant B as BudgetGuard
    participant D as Disk

    CLI->>RC: stop_requested(exp_dir) is false
    CLI->>RC: acquire_run_lock(exp_dir, command, now, is_alive)
    RC->>D: write temp file, link to run.lock
    CLI->>L: run_generations(start, end)
    L->>Ev: evaluate(pop, tasks)
    Ev->>W: submit jobs
    W->>B: reserve("agent", gate=stop.check)
    B-->>W: ok, used = n
    Op->>D: create STOP_REQUESTED
    W->>B: reserve("agent", gate=stop.check)
    B->>RC: gate: stop.check()
    RC-->>B: raise StopRequested (latched)
    B-->>W: StopRequested, used unchanged
    W->>Ev: abort.set_once(StopRequested)
    Note over Ev,W: running jobs finish and append results.jsonl, cache.jsonl, budget.json. Queued jobs are cancelled.
    Ev-->>L: raise StopRequested
    L-->>CLI: propagates. No generation.json, no next population.json, no _COMPLETE
    CLI->>RC: release_run_lock(exp_dir, own pid)
    CLI-->>Op: message "stopped, resumable", exit 4
    Op->>D: delete STOP_REQUESTED
    Op->>CLI: resume
    CLI->>L: start after highest _COMPLETE generation
    L->>Ev: evaluate: cache hits, launches only missing jobs
    L->>D: generation.json, population.json (g+1), then _COMPLETE
```

## Components and Interfaces

### Component 1: genome.py

**Purpose**: Rule pool, genome dataclass, rendering to steering markdown, validation and JSON serialization.

**Interface**:
```python
@dataclass(frozen=True)
class Rule:
    id: str            # stable id, e.g. "test-first" or "llm-3f9a2c1d"
    text: str          # one rule, plain markdown, single paragraph or short list
    category: str      # "testing" | "workflow" | "style" | "tooling" | "llm" | ...
    origin: str = "pool"   # "pool" | "llm"

@dataclass(frozen=True)
class RulePool:
    rules: Mapping[str, Rule]          # id -> Rule
    def get(self, rule_id: str) -> Rule: ...
    def with_rules(self, new: Iterable[Rule]) -> "RulePool": ...   # returns new pool

@dataclass(frozen=True)
class GenomeLimits:
    min_rules: int = 1
    max_rules: int = 12
    max_rule_chars: int = 600
    max_total_chars: int = 4000

@dataclass(frozen=True)
class Genome:
    rule_ids: tuple[str, ...]          # ordered; order affects rendering
    parents: tuple[str, ...] = ()      # parent genome_ids (provenance only)
    origin: str = "init"               # "baseline" | "init" | "crossover" | "mutation" | "llm" | "fallback"

    @property
    def genome_id(self) -> str: ...    # sha256 of rule_ids only (provenance excluded)

def load_pool(path: Path) -> RulePool: ...                      # rules.yaml
def validate_genome(g: Genome, pool: RulePool, limits: GenomeLimits) -> list[str]: ...  # [] == valid
def render_steering(g: Genome, pool: RulePool) -> str: ...      # markdown with front matter
def parse_rendered(md: str) -> list[str]: ...                   # inverse of render (rule texts)
def genome_to_json(g: Genome) -> dict: ...
def genome_from_json(d: dict) -> Genome: ...
def baseline_genome() -> Genome: ...                            # empty-steering control (see below)
```

**Responsibilities**:
- Genes are rule ids, not raw text. Rule text lives in the pool. LLM-authored rules are added to the pool with an `llm-<sha8>` id, so crossover and structural mutation operate on ids and provenance checks stay trivial.
- `genome_id` is a content hash of `rule_ids`, so identical genomes from different lineages share cache entries.
- The baseline is the "no evolved steering" control. Its `rule_ids` is empty and it bypasses `min_rules` through `origin == "baseline"`. A hand-written steering file is represented as a normal genome built from a curated pool subset (`hand_written` in the config) for the feasibility test in build step 2.

### Component 2: tasks.py

**Purpose**: Load benchmark tasks from disk.

**Interface**:
```python
@dataclass(frozen=True)
class Task:
    id: str                  # directory name
    root: Path
    prompt: str              # contents of prompt.md
    repo_template: Path      # root / "repo_template"
    tests_dir: Path          # root / "tests"
    split: str               # "train" | "heldout"; "train" when task.yaml is absent or omits split
    timeout_s: int           # agent timeout, default 600
    test_timeout_s: int      # pytest timeout, default 120
    expected_tests: int | None
    content_hash: str        # sha256 over prompt, template tree, tests tree, task.yaml

def load_task(root: Path) -> Task: ...
def load_tasks(tasks_dir: Path, split: str | None = None) -> list[Task]: ...
def tree_hash(path: Path) -> str: ...
```

**Task directory layout**:
```
tasks/
  fizzbuzz-cli/
    prompt.md          # instruction given to the agent
    task.yaml          # optional: split, timeout_s, test_timeout_s, expected_tests
    repo_template/     # starting repository copied into the sandbox
    tests/             # hidden tests, copied in only after the agent exits
```

**Responsibilities**:
- Reject tasks missing `prompt.md`, `repo_template/` or `tests/`, or whose `repo_template/` already contains a `tests/` path that would collide with hidden tests.
- `content_hash` enters the cache key, so editing a task invalidates its cached results.

### Component 3: sandbox.py

**Purpose**: Create and clean disposable, isolated workspaces.

**Interface**:
```python
@dataclass(frozen=True)
class Workspace:
    root: Path               # temp dir; agent cwd
    home: Path | None        # isolated fake HOME when isolate_home is on

class Sandbox(Protocol):
    def create(self, task: Task, steering_md: str, agent_json: dict) -> Workspace: ...
    def install_hidden_tests(self, ws: Workspace, task: Task) -> None: ...
    def command_prefix(self, ws: Workspace) -> list[str]: ...     # [] for local, docker run ... for Docker
    def env(self, ws: Workspace, base: Mapping[str, str]) -> dict[str, str]: ...
    def cleanup(self, ws: Workspace) -> None: ...

class LocalSandbox(Sandbox): ...
class DockerSandbox(Sandbox): ...       # optional; image configured in experiment.yaml

def preflight_leak_check(cfg: IsolationConfig) -> list[str]: ...   # warnings/errors
```

**Responsibilities**:
- `create`: `shutil.copytree(task.repo_template, tmp/"ws")`, write `.kiro/steering/evolved.md` and `.kiro/agents/evaluated.json`. Never copies `tests/`.
- `install_hidden_tests`: copies `task.tests_dir` to `ws.root/"tests"` after the agent exits, overwriting anything the agent created at that path.
- Home isolation: with `isolate_home: true`, `env()` points `HOME` and `USERPROFILE` at an empty per-run directory so global steering (`~/.kiro/steering`) and global agents cannot load. Whether kiro-cli still authenticates with only `KIRO_API_KEY` under a fake home is open question Q3; `preflight_leak_check` reports which mode is active.
- `preflight_leak_check`: if `isolate_home` is false and `~/.kiro/steering/` contains files, return an error unless `allow_global_steering: true`. Global steering would add the same rules to every candidate and blur the fitness signal.
- `DockerSandbox.command_prefix`: `docker run --rm --network <cfg> -v <ws>:/work -w /work -e KIRO_API_KEY <image>`. The scorer runs pytest through the same prefix.
- `cleanup` is idempotent and tolerant of Windows file locks (retry `rmtree` with `onexc` chmod handler).

### Component 4: runner.py

**Purpose**: Invoke kiro-cli and capture transcript, time, exit status and optional credit usage.

**Interface**:
```python
@dataclass(frozen=True)
class RunResult:
    stdout: str                  # ANSI-stripped
    stderr: str                  # ANSI-stripped
    code: int | None             # None on timeout
    seconds: float
    timed_out: bool
    credits: float | None        # parsed if credit_regex configured and matched, else None
    error_type: str | None       # e.g. "ThrottlingException" from stream-json runError, else None

@dataclass(frozen=True)
class RunnerConfig:
    binary: str = "kiro-cli"
    engine_flag: str = "--v3"            # always explicit; "--v2" allowed
    agent_flag: str = "--agent"          # configurable (Q1)
    model_flag: str = "--model"          # configurable (Q1)
    model: str | None = None
    trust_flags: tuple[str, ...] = ("--trust-all-tools",)
    output_format: str = "text"          # "text" | "stream-json"
    extra_args: tuple[str, ...] = ()
    credit_regex: str | None = None      # Q2: optional; None disables parsing
    env_passthrough: tuple[str, ...] = ("KIRO_API_KEY", "PATH", "SYSTEMROOT", "TEMP", "TMP")

class Runner(Protocol):
    fingerprint: str                     # hash of config fields that change behaviour (binary version, agent, model, engine)
    def run(self, workdir: Path, prompt: str, *, agent: str, timeout: int,
            env: Mapping[str, str], prefix: Sequence[str] = ()) -> RunResult: ...

class KiroRunner(Runner): ...
class FakeRunner(Runner): ...            # scripted; see Testing Strategy

def build_command(cfg: RunnerConfig, agent: str, prompt: str) -> list[str]: ...
def strip_ansi(s: str) -> str: ...
def parse_credits(text: str, pattern: str | None) -> float | None: ...
def classify_run(r: RunResult) -> RunStatus: ...    # OK | HARNESS_ERROR, with reason
```

**Responsibilities**:
- Pass the prompt as a single positional argv element (never through a shell), so prompt content cannot inject shell syntax.
- Build the env from an allow-list (`env_passthrough`) plus sandbox overrides, not by copying `os.environ`. This keeps unrelated secrets out of the agent's environment.
- On `subprocess.TimeoutExpired`, kill the process tree and return `timed_out=True, code=None` with whatever output was captured.
- `KiroRunner.fingerprint` includes `kiro-cli --version` output captured once at startup.

### Component 5: scorer.py

**Purpose**: Run hidden tests and compute a pass fraction, separating agent failures from harness failures.

**Interface**:
```python
class Status(str, Enum):
    OK = "ok"
    HARNESS_ERROR = "harness_error"

@dataclass(frozen=True)
class ScoreResult:
    status: Status
    passed: int
    failed: int          # failures + errors (collection errors count as failures)
    skipped: int
    total: int           # denominator actually used
    score: float | None  # passed / total when OK, else None
    reason: str = ""
    failure_messages: tuple[str, ...] = ()   # truncated, for mutator summaries

def score_workspace(ws: Workspace, task: Task, sandbox: Sandbox) -> ScoreResult: ...
def parse_junit(xml_text: str) -> tuple[int, int, int, tuple[str, ...]]: ...   # passed, failed, skipped, messages
def compute_score(passed: int, failed: int, skipped: int, expected: int | None) -> tuple[int, float]: ...
```

**Responsibilities**:
- Run `python -m pytest tests -q -p no:cacheprovider --junitxml=<ws>/.eval/junit.xml` with `task.test_timeout_s`, after deleting any stale `.eval/junit.xml` so only the current run's XML is parsed.
- pytest exit codes 0 and 1 mean tests ran; exit code 2 with a JUnit file means collection errors caused by the agent's code, which counts as failures. Exit codes 3/4, a missing or unparseable XML file, or a pytest timeout are `HARNESS_ERROR`.
- Denominator: `max(passed + failed + skipped, expected_tests or 0)`. A task whose tests all vanish (agent deleted modules, nothing collected) scores 0, not a harness error, when `expected_tests` is set.

### Component 6: evaluate.py

**Purpose**: Parallel job scheduling, caching, repeats, racing, retries and the hard budget.

**Interface**:
```python
@dataclass(frozen=True)
class JobKey:
    genome_id: str
    task_id: str
    task_hash: str
    repeat: int
    runner_fp: str
    def digest(self) -> str: ...        # sha256 of canonical JSON

@dataclass(frozen=True)
class JobResult:
    key: JobKey
    status: Status
    score: float | None
    seconds: float
    attempts: int
    credits: float | None
    transcript_path: str
    failure_messages: tuple[str, ...]
    reason: str = ""

@dataclass(frozen=True)
class Fitness:
    mean: float | None      # None when no OK samples
    n: int                  # OK samples
    std: float
    harness_errors: int
    eliminated: bool        # dropped by racing

class ResultCache(Protocol):
    def get(self, key: JobKey) -> JobResult | None: ...
    def put(self, result: JobResult) -> None: ...

class JsonlCache(ResultCache): ...      # runs/<exp>/cache.jsonl, in-memory index, append under lock

class BudgetGuard:
    def __init__(self, max_runs: int, used: int = 0, max_credits: float | None = None): ...
    def reserve(self, kind: str, gate: Callable[[], None] | None = None) -> None: ...
        # thread-safe. Under the guard's lock: call gate() first (it may raise StopRequested),
        # then test the cap (raises BudgetExceeded), then increment and persist budget.json.
        # An exception from either step leaves `used` unchanged.
    def record_credits(self, c: float | None) -> None: ...
    @property
    def used(self) -> int: ...

@dataclass(frozen=True)
class EvalConfig:
    workers: int = 2
    repeats: int = 1
    max_retries: int = 2
    backoff_s: float = 30.0
    racing: bool = True
    elite_k: int = 4

def evaluate(pop: Sequence[Genome], tasks: Sequence[Task], cfg: EvalConfig, *,
             ctx: EvalContext) -> dict[str, Fitness]: ...
def run_job(genome: Genome, task: Task, repeat: int, ctx: EvalContext) -> JobResult: ...
def aggregate(results: Iterable[JobResult]) -> Fitness: ...
def race_bounds(results: Sequence[JobResult], n_total: int) -> tuple[float, float]: ...  # (lower, upper)
def racing_survivors(bounds: Mapping[str, tuple[float, float]], k: int) -> set[str]: ...
```

`EvalContext` bundles the pool, sandbox, runner, scorer, cache, budget, stop signal (`StopSignal`, Component 11), generation directory and logger, so `evaluate` takes no globals. It exposes `reserve(kind)`, which is `budget.reserve(kind, gate=stop.check)`, so the stop check and the budget reservation are one atomic step.

**Responsibilities**:
- Cache only `Status.OK` results. Harness errors are never cached, so a later run retries them.
- Retries: a harness error is retried up to `max_retries` with exponential backoff (`backoff_s * 2**attempt`, plus jitter from a job-seeded RNG). Every attempt reserves budget. After the last retry the job is recorded as `HARNESS_ERROR` and excluded from fitness.
- Workers: `ThreadPoolExecutor(max_workers=cfg.workers)`. Threads fit because each job is dominated by subprocess wait.
- Racing: jobs are scheduled in rounds (round r = repeat r across all tasks). After each round, candidates whose optimistic bound is below the k-th best pessimistic bound stop being scheduled.
- Budget: `reserve` is called before every subprocess launch (agent run and mutator run). When the cap is hit, `BudgetExceeded` propagates, in-flight futures finish, results so far are persisted, and the CLI exits with a clear message. `resume` can continue with a raised cap.
- Stop: the stop signal is checked inside every `reserve` (agent and mutator launches), before each racing round and generation, and during every backoff wait. On detection, no further reservation is made, queued jobs are cancelled, running jobs finish, and `StopRequested` is raised after results, cache entries and `budget.json` are on disk (they are written incrementally as each job ends or reserves). When a `BudgetExceeded` and a `StopRequested` are both raised by different workers, an `AbortCell` (set once, under a lock) keeps whichever was raised first, and `evaluate` re-raises that one. If a single `reserve` call sees both conditions, the stop gate runs first, so `StopRequested` wins.

### Component 7: evolve.py

**Purpose**: Selection, crossover and structural mutation as pure functions with an injected `random.Random`.

**Interface**:
```python
def init_population(pool: RulePool, rng: Random, size: int, limits: GenomeLimits,
                    seeds: Sequence[Genome] = ()) -> list[Genome]: ...
def rank(pop: Sequence[Genome], scores: Mapping[str, Fitness], pool: RulePool) -> list[Genome]: ...
def select_elites(pop: Sequence[Genome], scores: Mapping[str, Fitness], k: int, pool: RulePool) -> list[Genome]: ...
def tournament(pop: Sequence[Genome], scores: Mapping[str, Fitness], rng: Random, size: int, pool: RulePool) -> Genome: ...
def crossover(a: Genome, b: Genome, rng: Random, limits: GenomeLimits, pool: RulePool) -> Genome: ...
def structural_mutate(g: Genome, pool: RulePool, rng: Random, limits: GenomeLimits) -> Genome: ...
def repair(ids: Sequence[str], donors: Sequence[str], rng: Random, limits: GenomeLimits, pool: RulePool) -> tuple[str, ...]: ...
def breed(elites: Sequence[Genome], scores: Mapping[str, Fitness], rng: Random, n_children: int,
          pool: RulePool, limits: GenomeLimits, mutator: Mutator | None, p_llm: float,
          p_crossover: float, tournament_size: int = 2) -> tuple[list[Genome], RulePool]: ...
def generation_rng(seed: int, gen: int) -> Random: ...     # Random(sha256(f"{seed}:{gen}"))
```

**Responsibilities**:
- No I/O, no global RNG, no clock. Everything random goes through the `rng` argument.
- Structural mutation operators: `add` (insert an unused pool rule at a random position), `remove`, `swap` (replace one rule with an unused pool rule), `move` (reorder). Operator choice is filtered to those legal for the current length, so the result always satisfies `GenomeLimits`.
- `breed` returns the possibly-extended pool because LLM mutations add rules.
- `generation_rng` derives a per-generation RNG from the experiment seed, so resuming at generation g needs no saved RNG state.

### Component 8: mutator.py

**Purpose**: LLM-guided rewrite through a second custom agent, with output validation and structural fallback.

**Interface**:
```python
@dataclass(frozen=True)
class FailureSummary:
    task_id: str
    score: float
    failure_messages: tuple[str, ...]   # from JUnit, truncated
    transcript_tail: str                # last N chars of the agent transcript

@dataclass(frozen=True)
class MutationOutcome:
    genome: Genome
    new_rules: tuple[Rule, ...]
    source: str                         # "llm" | "fallback"
    reason: str = ""

class Mutator(Protocol):
    def mutate(self, parent: Genome, pool: RulePool, rng: Random,
               failures: Sequence[FailureSummary]) -> MutationOutcome: ...

class LlmMutator(Mutator): ...

def summarize_failures(results: Iterable[JobResult], max_items: int, tail_chars: int) -> list[FailureSummary]: ...
def build_mutator_prompt(parent_rules: Sequence[Rule], failures: Sequence[FailureSummary],
                         limits: GenomeLimits) -> str: ...
def extract_json_object(text: str) -> dict | None: ...
def validate_mutator_payload(obj: object, limits: GenomeLimits) -> list[str]: ...
def payload_to_genome(obj: dict, parent: Genome, pool: RulePool) -> tuple[Genome, tuple[Rule, ...]]: ...
```

**Mutator output schema** (validated by hand to avoid a `jsonschema` dependency):
```python
MUTATOR_SCHEMA = {
    "rules": "list[1..max_rules] of {text: str[1..max_rule_chars], keep_id: str | None}",
    "rationale": "str (optional, <= 1000 chars)",
}
# keep_id set  -> reuse an existing parent rule unchanged (must be in parent.rule_ids)
# keep_id null -> new rule text; becomes Rule(id="llm-"+sha8(text), origin="llm")
```

**Responsibilities**:
- The mutator runs in its own empty temp workdir that contains only `.kiro/agents/mutator.json`; it never sees benchmark tests.
- The prompt asks for JSON only and repeats the schema. Parsing tolerates ANSI noise, prose around the JSON and fenced ```json blocks.
- Any failure (harness error, no JSON, schema violation, genome validation failure, budget exhausted) returns `structural_mutate(parent)` with `source="fallback"` and a logged reason. `mutate` never raises except `BudgetExceeded`, which `breed` catches to fall back.

### Component 9: report.py

**Purpose**: Fitness plot, best-vs-baseline diff, held-out results.

**Interface**:
```python
def load_history(exp_dir: Path) -> list[GenerationSummary]: ...
def plot_fitness(history: Sequence[GenerationSummary], out: Path) -> Path: ...     # best/median/mean per gen, matplotlib Agg
def steering_diff(baseline_md: str, best_md: str) -> str: ...                     # difflib.unified_diff
def heldout_table(rows: Sequence[HeldoutRow]) -> str: ...                         # markdown table
def write_report(exp_dir: Path, best: Genome, baseline: Genome, heldout: Mapping[str, Fitness] | None) -> Path: ...
```

**Responsibilities**:
- Output `runs/<exp>/report/report.md`, `fitness.png`, `best_steering.md`, `diff.patch`.
- Held-out rows show mean ± std and n for baseline, hand-written (if configured) and best, plus total runs and parsed credits when available.

### Component 10: cli.py

**Purpose**: Command-line entry points.

**Interface**:
```python
# python -m evosteer.cli <command> <experiment> [--runs-dir PATH] [options]
# Every command takes the experiment name and --runs-dir (default "runs").
def cmd_init(exp: str, runs_dir: str, config: Path) -> int: ...          # create <runs-dir>/<exp>/, snapshot config + pool, write gen_000/population.json; no lock
def cmd_run(exp: str, runs_dir: str, generations: int | None, max_runs: int | None, dry_run: bool) -> int: ...
def cmd_resume(exp: str, runs_dir: str, generations: int | None, max_runs: int | None) -> int: ...
def cmd_report(exp: str, runs_dir: str) -> int: ...                       # no lock
def cmd_eval_heldout(exp: str, runs_dir: str, repeats: int | None = None, dry_run: bool = False) -> int: ...
def run_command(command: str, args: Namespace, body: Callable[[CommandEnv], None]) -> int: ...   # lock, stop, exit codes
def exit_code_for(exc: BaseException | None) -> int: ...
def main(argv: Sequence[str] | None = None) -> int: ...
```

**Responsibilities**:
- `--dry-run` swaps in `FakeRunner` and a trivial scorer path so the whole loop runs offline in seconds.
- `resume` starts after the highest generation with `_COMPLETE`. Without `--generations`, it targets the `generations` value from the `config.json` snapshot; with `--generations`, it targets that value. If every generation up to the target is already complete, it exits 0 without launching anything.
- `report` and `eval-heldout` use the same best genome: the first genome in the `rank` order of the fitness recorded in `generation.json` of the highest-numbered generation with `_COMPLETE` (the last generation that was scored).
- `run` and `resume` accept `--generations` (integer 1 to 1000) and `--max-runs` (integer ≥ 1). `run` and `eval-heldout` accept `--dry-run`. `eval-heldout` also accepts `--repeats`. Without `--generations`, `run` and `resume` use the `generations` value of the `config.json` snapshot.
- `argparse` exits with code 2 on a usage error, which would collide with the budget code. `main` therefore uses an `ArgumentParser` subclass whose `error()` prints the message and exits with 1. A `--generations` or `--max-runs` value outside its range is rejected the same way, before any file is touched.
- `run`, `resume` and `eval-heldout` go through `run_command`, which applies this fixed startup order. Each step that fails exits 1 (or 3 for the preflight step) and leaves the experiment directory unchanged:
  1. Validate arguments (25.18) and resolve `--runs-dir` with `resolve_runs_dir(arg, create=False)` (25.1, 25.2).
  2. Require the experiment directory and load the `config.json` snapshot (20.6, 19.x). A `KIRO_API_KEY` field in the config exits 3 (24.4).
  3. Refuse when `STOP_REQUESTED` exists (25.15).
  4. `acquire_run_lock` (25.4 to 25.7). This happens before the `kiro-cli --version` check and before any `BudgetGuard.reserve`.
  5. Preflight: API key, kiro-cli resolvable, leak check (exit 3), then the `resume` check for an exhausted budget (exit 2, 20.6).
  6. Run the command body.
  The lock is released in a `finally` block that calls `release_run_lock(exp_dir, own_pid)`, so every exit path (success, budget, stop, preflight, error, `KeyboardInterrupt`) removes it (25.8). `init` and `report` never create a lock (25.9).
- `eval-heldout` honours the lock and the stop file like `run`. It evaluates with the same `EvalContext`, so a stop is detected between jobs. When it ends because of a stop or a budget error, `heldout/results.jsonl` keeps the lines already written and `heldout/summary.json` is not written (25.16). Jobs already finished are in the result cache, so a later invocation reuses them.
- Exit codes follow one table. `exit_code_for` maps the exception that ended the command, so exactly one code results:

| Outcome | Exception | Code |
|---|---|---|
| Success, including "no generations remain" | none | 0 (`EXIT_OK`) |
| Invalid config or arguments, missing experiment or runs dir, lock held, stale or unparseable lock, `STOP_REQUESTED` present at start, any other error, `KeyboardInterrupt` | `CliError` and subclasses, any other `Exception`, `KeyboardInterrupt` | 1 (`EXIT_ERROR`) |
| Budget exhausted (state saved, resumable) | `BudgetExceeded` | 2 (`EXIT_BUDGET`) |
| Preflight failure, secret in config | `PreflightError` | 3 (`EXIT_PREFLIGHT`) |
| Stopped by `STOP_REQUESTED` (state saved, resumable) | `StopRequested` | 4 (`EXIT_STOPPED`) |

- When a stop or a budget error ends a command, the message states the cause. For a stop it says the run is stopped and resumable (23.11); for a budget error it gives the used count, the cap and the `resume` hint (14.7). When both are possible, the first one observed wins (see Component 6, Stop).

### Component 11: runctl.py

**Purpose**: Cooperative run control: runs directory resolution, the run lock, the stop file, interruptible waits and the exit code constants. Pure helpers plus thin file I/O. Standard library only.

**Interface**:
```python
EXIT_OK, EXIT_ERROR, EXIT_BUDGET, EXIT_PREFLIGHT, EXIT_STOPPED = 0, 1, 2, 3, 4
LOCK_NAME = "run.lock"
STOP_NAME = "STOP_REQUESTED"
LOCK_COMMANDS = ("run", "resume", "eval-heldout")

class StopRequested(Exception): ...            # unrelated by inheritance to BudgetExceeded and PreflightError
class CliError(Exception): ...                 # exit 1
class PreflightError(Exception): ...           # exit 3
class LockError(CliError): ...
class LockHeldError(LockError):  pid: int; started_at: str       # live holder
class LockStaleError(LockError): path: Path; reason: str         # dead pid or unparseable; never auto-removed

@dataclass(frozen=True)
class RunLock:
    pid: int
    started_at: str        # "YYYY-MM-DDTHH:MM:SSZ" (UTC)
    command: str           # one of LOCK_COMMANDS

def resolve_runs_dir(arg: str | os.PathLike = "runs", *, create: bool = False) -> Path: ...
def lock_path(exp_dir: Path) -> Path: ...      # exp_dir / "run.lock"
def stop_path(exp_dir: Path) -> Path: ...      # exp_dir / "STOP_REQUESTED"
def format_run_lock(lock: RunLock) -> str: ...                 # canonical JSON, exactly pid, started_at, command
def parse_run_lock(text: str) -> RunLock | None: ...           # total; None when empty, not JSON, not an object or no integer pid
def is_pid_alive(pid: int) -> bool: ...                        # POSIX os.kill(pid, 0); Windows OpenProcess + GetExitCodeProcess
def acquire_run_lock(exp_dir: Path, command: str, now: datetime,
                     is_alive: Callable[[int], bool], *, pid: int | None = None) -> RunLock: ...
def release_run_lock(exp_dir: Path, pid: int) -> bool: ...     # True only if it removed a lock whose pid == pid
def stop_requested(exp_dir: Path) -> bool: ...
def interruptible_sleep(seconds: float, exp_dir: Path, poll_s: float = 1.0, *,
                        sleep: Callable[[float], None] = time.sleep,
                        clock: Callable[[], float] = time.monotonic) -> bool: ...   # True if cut short by a stop

class StopSignal(Protocol):
    path: Path
    def is_set(self) -> bool: ...                 # sticky: once True, stays True for this process
    def check(self) -> None: ...                  # raises StopRequested when is_set()
    def wait(self, seconds: float) -> bool: ...   # sleeps up to `seconds`, returns True if a stop ended it

class FileStopSignal(StopSignal): ...             # default; reads STOP_REQUESTED, poll_s <= 1.0
class FakeStopSignal(StopSignal): ...             # tests: trigger(), trigger_after_checks(n); wait() advances a fake clock
```

**Responsibilities**:
- `resolve_runs_dir`: a relative path is resolved against the current working directory of the process. With `create=False` a missing path or a non-directory raises `CliError` naming the path (25.2). With `create=True` (used by `init` only) a missing directory is created and an existing non-directory raises `CliError` (25.3).
- `acquire_run_lock` never exposes a partial file. The content is written completely to a temporary file in the same directory, opened with `open(tmp, "x")` and fsynced, and is then published with `os.link(tmp, run.lock)`, which is atomic and fails with `FileExistsError` when the lock exists. The temporary file is always removed. On a file system without hard links the fallback is `os.rename`, used only on Windows where rename refuses to overwrite; on other systems the acquire raises `LockError`. Nothing is created when a lock already exists, because the existing lock is checked before the temporary file is written.
- A lock that exists is never removed or changed by `acquire_run_lock`. A live pid raises `LockHeldError(pid, started_at)` (25.6). A dead pid or unparseable text raises `LockStaleError` with a message that the lock must be removed through the Dashboard or manually (25.7).
- `release_run_lock` reads the lock and removes it only if it parses and `lock.pid == pid` (25.8). A missing, foreign or unparseable lock is left alone and the call returns False. It never raises.
- `FileStopSignal` latches: after the first observation of the file, `is_set()` stays True even if the file is deleted later in the same process, so no reservation can follow a detected stop (25.13). The orchestrator never creates or deletes `STOP_REQUESTED`.
- `interruptible_sleep` checks the file, sleeps `min(poll_s, remaining)`, and repeats until the deadline. With `poll_s <= 1.0` it returns within one poll interval of the file appearing (25.11). A `poll_s` above 1.0 is clamped to 1.0.
- The lock content holds only `pid`, `started_at` and `command`. It never contains environment values (25.10, Requirement 24).

**Algorithms**:

```python
def acquire_run_lock(exp_dir, command, now, is_alive, *, pid=None) -> RunLock:
    pid = os.getpid() if pid is None else pid
    target = lock_path(exp_dir)
    lock = RunLock(pid, now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), command)
    for _ in range(2):
        refuse_if_present(target, is_alive)              # raises LockHeldError / LockStaleError, writes nothing
        tmp = exp_dir / f".run.lock.{pid}.{uuid4().hex[:8]}.tmp"
        with open(tmp, "x", encoding="utf-8") as f:
            f.write(format_run_lock(lock)); f.flush(); os.fsync(f.fileno())
        try:
            os.link(tmp, target)                         # all-or-nothing publish
            return lock
        except FileExistsError:
            continue                                     # lost a race: the next pass reports the winner
        except OSError:
            if os.name != "nt":
                raise LockError("file system supports no exclusive publish")
            try:
                os.rename(tmp, target)                   # refuses to overwrite on Windows
                return lock
            except FileExistsError:
                continue
        finally:
            tmp.unlink(missing_ok=True)
    raise LockStaleError(target, "lock vanished during acquisition")   # refuse conservatively


def refuse_if_present(target, is_alive) -> None:
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    lock = parse_run_lock(text)
    if lock is None:
        raise LockStaleError(target, "unparseable")
    if is_alive(lock.pid):
        raise LockHeldError(lock.pid, lock.started_at)
    raise LockStaleError(target, "pid not running")


def interruptible_sleep(seconds, exp_dir, poll_s=1.0, *, sleep=time.sleep, clock=time.monotonic) -> bool:
    poll_s = min(max(poll_s, 0.001), 1.0)
    deadline = clock() + max(seconds, 0.0)
    while True:
        if stop_requested(exp_dir):
            return True
        remaining = deadline - clock()
        if remaining <= 0:
            return False
        sleep(min(poll_s, remaining))
```

**Preconditions:** `exp_dir` exists (all lock functions); `command` is in `LOCK_COMMANDS`; `now` is timezone-aware.

**Postconditions:**
- At most one `acquire_run_lock` call succeeds per lock lifetime. A reader of `run.lock` sees no file or the complete JSON of the winner.
- No function in this module removes a lock other than `release_run_lock` with the matching pid.
- `parse_run_lock(format_run_lock(l)) == l`, and `parse_run_lock` never raises.

**Loop Invariants:**
- `interruptible_sleep`: elapsed time before each check is less than `seconds + poll_s`, and the stop file has not been seen at any earlier check.

**Evaluator, Mutator and main-loop integration** (see their sections for the code):
- `EvalContext.reserve(kind)` calls `budget.reserve(kind, gate=stop.check)`. `run_job`, `LlmMutator.mutate` and every other launch site go through it.
- `run_job` waits for retry backoff with `ctx.stop.wait(seconds)`. A True result raises `StopRequested` after the workspace was already cleaned up.
- `LlmMutator.mutate` catches `StopRequested` from the reservation and returns a structural fallback with reason `stopped`, without reserving or launching.
- `run_generations` checks the stop signal before each generation, after `evaluate`, and after `breed`.

## Data Models

### Experiment config (`experiment.yaml`)

```python
@dataclass(frozen=True)
class ExperimentConfig:
    name: str
    seed: int
    tasks_dir: Path
    pool_path: Path
    population_size: int = 8
    elite_k: int = 3
    generations: int = 6
    repeats: int = 1
    heldout_repeats: int = 3
    p_crossover: float = 0.7
    p_llm: float = 0.3
    tournament_size: int = 2
    limits: GenomeLimits = GenomeLimits()
    runner: RunnerConfig = RunnerConfig()
    evaluated_agent: dict = ...          # JSON for .kiro/agents/evaluated.json
    mutator_agent: dict = ...            # JSON for .kiro/agents/mutator.json
    eval: EvalConfig = EvalConfig()
    isolation: IsolationConfig = IsolationConfig()
    budget_max_runs: int = 300
    budget_max_credits: float | None = None
    hand_written: tuple[str, ...] = ()   # pool ids for the hand-written control genome
```

**Validation Rules**:
- `1 <= elite_k < population_size`; `0 <= p_llm, p_crossover <= 1`; `repeats >= 1`; `budget_max_runs >= 1`.
- At least one `train` task and, for `eval-heldout`, at least one `heldout` task. Train and held-out task ids are disjoint.
- `runner.engine_flag` is non-empty (the harness must be pinned).
- Both agent JSONs must contain an explicit `tools` list. Omitting `tools` has been reported to make a custom agent lose tool bindings silently ([kirodotdev/Kiro#7839](https://github.com/kirodotdev/Kiro/issues/7839)).

### Agent configurations

```python
EVALUATED_AGENT = {
    "name": "evaluated",
    "description": "Solves a benchmark coding task. Prompt is fixed; only steering varies.",
    "prompt": "You are working in a small Python repository. Complete the task. "
              "Run the code you write. Do not ask questions; there is no user.",
    "tools": ["*"],
    "allowedTools": ["*"],
    "resources": ["file://.kiro/steering/**/*.md"],
    # optional guard hook (config isolation.guard_hook: true):
    # "hooks": {"preToolUse": [{"matcher": "*", "command": "python .kiro/guard.py"}]},
}

MUTATOR_AGENT = {
    "name": "mutator",
    "description": "Rewrites steering rules from failure evidence. Outputs JSON only.",
    "prompt": "You improve steering rules for a coding agent. Reply with a single JSON object "
              "matching the schema in the user message and nothing else.",
    "tools": ["read"],
    "allowedTools": ["read"],
    "resources": [],
}
```

The agent prompt stays fixed across all candidates. Only the rendered steering differs, so fitness differences come from steering alone. Field names for hooks follow the Kiro agent configuration reference and are checked on day one together with Q1.

### Rule pool file (`rules.yaml`)

```yaml
- id: test-first
  category: testing
  text: Before editing code, read the task and write or update a test that captures the expected behaviour, then make it pass.
- id: run-after-edit
  category: workflow
  text: After every edit, run the project's tests or the program itself and fix failures before finishing.
```

**Validation Rules**: ids unique and match `^[a-z0-9][a-z0-9-]{0,63}$`; text non-empty, ≤ `max_rule_chars`, no front-matter delimiters (`---` lines); texts unique after whitespace normalization.

### Genome JSON (`population.json`)

```json
{
  "generation": 3,
  "genomes": [
    {"rule_ids": ["run-after-edit", "test-first", "llm-3f9a2c1d"],
     "parents": ["9b1e...", "c044..."],
     "origin": "llm",
     "genome_id": "a1f0..."}
  ],
  "pool_additions": [
    {"id": "llm-3f9a2c1d", "category": "llm", "origin": "llm", "text": "..."}
  ]
}
```

`genome_id` is stored for readability and re-checked on load; a mismatch is a load error.

### Rendered steering (`.kiro/steering/evolved.md`)

```markdown
---
inclusion: always
---
# Project rules

- Before editing code, read the task and write or update a test ...
- After every edit, run the project's tests ...
```

Each rule renders as one top-level list item. Multi-line rule text is indented under its bullet, which lets `parse_rendered` invert rendering exactly.

### Result record (`results.jsonl`, one line per job attempt outcome)

```json
{"key": {"genome_id": "a1f0...", "task_id": "fizzbuzz-cli", "task_hash": "77c2...", "repeat": 0, "runner_fp": "e91d..."},
 "digest": "5d3c...", "status": "ok", "score": 0.75, "seconds": 142.3, "attempts": 1,
 "credits": null, "transcript_path": "transcripts/5d3c...-a0.txt",
 "failure_messages": ["test_cli.py::test_15 AssertionError: expected 'FizzBuzz'"], "reason": "", "cached": false}
```

### Directory layout

```
runs/<experiment>/
  config.json              # resolved ExperimentConfig snapshot
  pool.json                # base pool snapshot
  cache.jsonl              # JobResult for every OK job, across generations
  budget.json              # {"used": 137, "credits": 41.2}
  run.lock                 # only while run/resume/eval-heldout is active: {"pid", "started_at", "command"}
  STOP_REQUESTED           # created by an operator or the Dashboard; the orchestrator only reads it
  gen_000/
    population.json
    results.jsonl
    generation.json        # GenerationSummary: per-genome Fitness, best id, mutator outcomes, budget used
    transcripts/<digest>-a<attempt>.txt   # one per agent attempt (0-based); stdout + stderr + header (cmd, code, seconds)
    transcripts/mutator-<n>.txt           # n = per-generation mutator call number in breed order
    _COMPLETE              # written last; resume starts after the highest gen with this marker
  gen_001/ ...
  heldout/results.jsonl, heldout/summary.json
  report/report.md, fitness.png, best_steering.md, diff.patch
```

`<runs-dir>` is the `--runs-dir` option and defaults to `runs`. `run.lock` and `STOP_REQUESTED` exist only at the top level of the experiment directory, never in a `gen_NNN/` directory, and neither is referenced by `cache.jsonl`, `population.json` or any other artifact. `run.lock` is created through the exclusive temp-and-link sequence of `acquire_run_lock`, not through `atomic_write`, because it must fail when a lock exists.

All JSON writes go through `atomic_write(path, text)` (write temp file in same dir, `os.replace`). JSONL appends happen under a process-local lock, one complete line per write.

## Algorithmic Pseudocode

All algorithms are written in Python, the project language.

### Main loop (`cli.run_generations`)

```python
def run_generations(exp: Experiment, start_gen: int, end_gen: int, ctx: EvalContext) -> Genome:
    pool = exp.pool_at(start_gen)                       # base pool + additions up to start_gen
    pop = exp.load_population(start_gen)                # gen_000 written by init
    for gen in range(start_gen, end_gen):
        ctx.stop.check()                                # between generations: raises StopRequested, writes nothing (25.14)
        rng = generation_rng(exp.cfg.seed, gen)
        ctx = ctx.for_generation(gen, pool)
        scores = evaluate(pop, exp.train_tasks, exp.cfg.eval, ctx=ctx)
        # evaluate raises StopRequested or BudgetExceeded (whichever was observed first) after in-flight jobs finish
        ctx.stop.check()                                # stop seen after evaluation: do not breed
        elites = select_elites(pop, scores, exp.cfg.elite_k, pool)
        assert all(e in pop for e in elites)
        children, pool = breed(elites, scores, rng,
                               n_children=exp.cfg.population_size - len(elites),
                               pool=pool, limits=exp.cfg.limits,
                               mutator=ctx.mutator, p_llm=exp.cfg.p_llm,
                               p_crossover=exp.cfg.p_crossover,
                               tournament_size=exp.cfg.tournament_size)
        ctx.stop.check()                                # a stop during breeding degraded mutator calls to fallbacks:
                                                        # discard these children so a resumed run breeds them again
        # commit sequence below is never interrupted and contains no stop checks
        exp.log_generation(gen, pop, scores, pool)      # writes generation.json (fitness, best id, mutator outcomes, budget used)
        pop = dedupe_keep_order(elites + children)      # elites first
        pop = top_up(pop, pool, rng, exp.cfg)           # fill to population_size with structural mutants; raises if impossible
        exp.save_population(gen + 1, pop, pool)
        exp.mark_complete(gen)                          # _COMPLETE is the last file written for this generation
    final_scores = evaluate(pop, exp.train_tasks, exp.cfg.eval, ctx=ctx.for_generation(end_gen, pool))
    return pick_best(pop, final_scores, pool)
```

**Preconditions:**
- `gen_{start_gen}/population.json` exists and every genome validates against `pool`.
- `preflight` has passed (API key present unless dry run, leak check clean, kiro-cli resolvable).

**Postconditions:**
- For every `gen` in `[start_gen, end_gen)`, `gen_NNN/_COMPLETE` exists and `gen_{gen+1}/population.json` holds exactly `population_size` valid genomes.
- The elites of generation `gen` appear in the population of `gen + 1`.
- Total subprocess launches ≤ `budget_max_runs`.

**Loop Invariants:**
- `len(pop) == population_size` and every genome in `pop` is valid against the current `pool`.
- `pool` only grows; no rule id is ever removed or redefined.

**Stop and budget semantics of the loop:**
- A `StopRequested` or `BudgetExceeded` raised in generation g writes no `generation.json`, no `population.json` for g + 1 and no `_COMPLETE` for g. The commit order is unchanged: `generation.json`, then `population.json` for g + 1, then `_COMPLETE`, with `_COMPLETE` last (16.7).
- The stop checks sit before the evaluation, after it and after breeding, never inside the commit. A stop that appears during the commit is seen at the top of the next generation, after `_COMPLETE` was written, so exit 4 follows a complete generation with no further writes.
- Resuming re-enters generation g, takes finished jobs from the result cache and breeds with the same `generation_rng`, so the result matches an uninterrupted run (Property 23).

### Command wrapper (`cli.run_command`)

```python
def run_command(command, args, body) -> int:
    exc: BaseException | None = None
    lock: RunLock | None = None
    exp_dir: Path | None = None
    try:
        validate_args(args)                                       # 25.18, CliError
        exp_dir = resolve_runs_dir(args.runs_dir) / args.experiment   # 25.1, 25.2
        require_experiment(exp_dir)                               # 20.6
        cfg = load_config_snapshot(exp_dir)                       # 24.4 raises PreflightError
        if stop_requested(exp_dir):
            raise CliError(f"{stop_path(exp_dir)} exists; delete it before running")   # 25.15
        lock = acquire_run_lock(exp_dir, command, utcnow(), is_pid_alive)               # 25.4
        env = preflight(cfg, args)                                # PreflightError, or CliError for exhausted resume budget path
        body(env)
    except (Exception, KeyboardInterrupt) as e:
        exc = e
        report_outcome(e)                                         # stderr or stdout message per exception class
    finally:
        if lock is not None:
            release_run_lock(exp_dir, lock.pid)                   # 25.8: only a lock with our own pid
    return exit_code_for(exc)
```

An exhausted budget found at `resume` start raises `BudgetExceeded`, so it maps to exit 2 through the same table.

### Evaluation with racing (`evaluate`)

```python
def evaluate(pop, tasks, cfg, *, ctx) -> dict[str, Fitness]:
    unique = {g.genome_id: g for g in pop}              # dedupe identical genomes
    alive = set(unique)
    results: dict[str, list[JobResult]] = {gid: [] for gid in unique}
    n_total = len(tasks) * cfg.repeats

    abort = AbortCell()                                 # keeps the first BudgetExceeded or StopRequested, set once under a lock
    for r in range(cfg.repeats):
        ctx.stop.check()                                # before each round (a StopRequested here ends evaluate at once)
        jobs = [(unique[gid], t, r) for gid in sorted(alive) for t in tasks]
        with ThreadPoolExecutor(max_workers=cfg.workers) as ex:
            futures = {ex.submit(guarded_job, g, t, r, ctx, abort): g.genome_id for g, t, r in jobs}
            for fut in as_completed(futures):
                res = fut.result()                      # guarded_job never raises BudgetExceeded or StopRequested
                if res is not None:
                    results[futures[fut]].append(res)
                elif abort.is_set():
                    ex.shutdown(wait=False, cancel_futures=True)   # cancel queued jobs; running ones finish at the with-exit
        if abort.is_set():
            ctx.budget.flush()                          # budget.json already reflects every reservation
            raise abort.exc                             # first observed of BudgetExceeded / StopRequested
        if cfg.racing and r < cfg.repeats - 1:
            bounds = {gid: race_bounds(results[gid], n_total) for gid in alive}
            alive = racing_survivors(bounds, cfg.elite_k)

    return {gid: replace(aggregate(results[gid]), eliminated=gid not in alive) for gid in unique}


def guarded_job(genome, task, repeat, ctx, abort) -> JobResult | None:
    if abort.is_set():
        return None                                     # queued job started after an abort: skip it
    try:
        return run_job(genome, task, repeat, ctx)
    except (BudgetExceeded, StopRequested) as e:
        abort.set_once(e)                               # the first writer wins, the rest are ignored
        return None


def race_bounds(results, n_total) -> tuple[float, float]:
    ok = [x.score for x in results if x.status is Status.OK]
    remaining = n_total - len(ok)                       # unrun or harness-error samples
    lower = sum(ok) / n_total                           # remaining assumed 0.0
    upper = (sum(ok) + remaining) / n_total             # remaining assumed 1.0
    return lower, upper


def racing_survivors(bounds, k) -> set[str]:
    if len(bounds) <= k:
        return set(bounds)
    kth_lower = sorted((lo for lo, _ in bounds.values()), reverse=True)[k - 1]
    return {gid for gid, (lo, hi) in bounds.items() if hi >= kth_lower}
```

**Preconditions:**
- `cfg.workers >= 1`, `cfg.repeats >= 1`, `tasks` non-empty, `cfg.elite_k >= 1`.

**Postconditions:**
- Returns one `Fitness` per distinct `genome_id` in `pop`.
- `Fitness.mean` is the mean of OK scores, or `None` when there are none.
- A genome is marked `eliminated` only when its upper bound was below the k-th best lower bound at some round. Such a genome cannot rank in the top k under full evaluation (see Property 10).
- No `(genome_id, task, repeat)` triple is executed twice within one call.
- When the stop signal or the budget aborts the call, no reservation is made after the abort was observed, every job whose subprocess had launched has finished and been recorded, and the exception raised is the first one observed.

**Loop Invariants:**
- `alive` never grows, and it always contains at least `min(k, len(unique))` genomes.
- For every `gid` in `alive`, `results[gid]` holds exactly one `JobResult` per `(task, repeat < r+1)`.

The racing bound treats unrun samples as unknowns in [0, 1], and compares sums over the same `n_total` denominator. Fitness for ranking uses the mean over OK samples. For candidates that finish all rounds with no harness errors the two agree; harness-error-heavy candidates are flagged in `generation.json` (`harness_errors > 0`) so they are visible.

### Single job with cache, budget and retries (`run_job`)

```python
def run_job(genome, task, repeat, ctx) -> JobResult:
    key = JobKey(genome.genome_id, task.id, task.content_hash, repeat, ctx.runner.fingerprint)
    if (hit := ctx.cache.get(key)) is not None:
        ctx.log_result(hit, cached=True)
        return hit

    steering = render_steering(genome, ctx.pool)
    last: JobResult | None = None
    for attempt in range(ctx.eval_cfg.max_retries + 1):
        ctx.reserve("agent")                            # stop gate, then cap: raises StopRequested / BudgetExceeded before any launch
        ws = ctx.sandbox.create(task, steering, ctx.evaluated_agent)
        try:
            env = ctx.sandbox.env(ws, ctx.base_env)
            run = ctx.runner.run(ws.root, task.prompt, agent="evaluated",
                                 timeout=task.timeout_s, env=env,
                                 prefix=ctx.sandbox.command_prefix(ws))
            ctx.budget.record_credits(run.credits)
            tpath = ctx.save_transcript(key, attempt, run)
            run_status = classify_run(run)
            if run_status.ok:
                ctx.sandbox.install_hidden_tests(ws, task)
                sc = score_workspace(ws, task, ctx.sandbox)
            else:
                sc = ScoreResult(Status.HARNESS_ERROR, 0, 0, 0, 0, None, run_status.reason)
        finally:
            ctx.sandbox.cleanup(ws)
        last = JobResult(key, sc.status, sc.score, run.seconds, attempt + 1, run.credits,
                         tpath, sc.failure_messages, sc.reason)
        if sc.status is Status.OK:
            ctx.cache.put(last)
            break
        if ctx.stop.wait(backoff(ctx.eval_cfg.backoff_s, attempt, job_rng(key))):   # polls the stop file at most 1 s apart
            raise StopRequested(ctx.stop.path)          # workspace was already cleaned up above
    ctx.log_result(last, cached=False)
    return last
```

**Preconditions:**
- `genome` validates against `ctx.pool`; `task` loaded with a `content_hash`.

**Postconditions:**
- Hidden tests are present in the workspace only after `runner.run` has returned.
- The workspace is deleted on every path, including exceptions.
- A `StopRequested` raised during backoff or at a reservation records no Job_Result for that job and launches nothing further.
- Exactly one `budget.reserve` call precedes each runner launch.
- Only `Status.OK` results are cached.

**Loop Invariants:**
- `attempt <= max_retries`; each iteration uses a fresh workspace.

### Run classification (`classify_run`)

```python
THROTTLE_MARKERS = ("ThrottlingException", "THROTTLING", "rate limit", "429")

def classify_run(r: RunResult) -> RunStatus:
    if r.timed_out:
        return RunStatus(False, "agent_timeout")
    if r.error_type in ("ThrottlingException",) or any(m in r.stderr for m in THROTTLE_MARKERS):
        return RunStatus(False, "throttled")
    if r.code != 0:
        return RunStatus(False, f"exit_{r.code}")      # 1 generic, 3 MCP startup, 4 mode error, ...
    return RunStatus(True, "")
```

Per the user's requirement, timeouts and crashes are harness errors, retried and then excluded rather than scored as zero. The report shows the harness-error rate per genome so a steering variant that reliably causes timeouts is still visible.

### Scoring (`score_workspace`, `compute_score`)

```python
def score_workspace(ws, task, sandbox) -> ScoreResult:
    junit = ws.root / ".eval" / "junit.xml"
    cmd = [*sandbox.command_prefix(ws), "python", "-m", "pytest", "tests", "-q",
           "-p", "no:cacheprovider", f"--junitxml={junit}"]
    try:
        p = subprocess.run(cmd, cwd=ws.root, env=sandbox.env(ws, SCORER_ENV),
                           capture_output=True, text=True, timeout=task.test_timeout_s)
    except subprocess.TimeoutExpired:
        return harness_error("pytest_timeout")
    if p.returncode in (3, 4) or not junit.exists():
        return harness_error(f"pytest_exit_{p.returncode}")
    try:
        passed, failed, skipped, msgs = parse_junit(junit.read_text(encoding="utf-8"))
    except ET.ParseError:
        return harness_error("junit_unparseable")
    total, score = compute_score(passed, failed, skipped, task.expected_tests)
    return ScoreResult(Status.OK, passed, failed, skipped, total, score, "", msgs)


def compute_score(passed, failed, skipped, expected) -> tuple[int, float]:
    total = max(passed + failed + skipped, expected or 0)
    return total, (passed / total if total > 0 else 0.0)
```

**Preconditions:** hidden tests installed; `passed, failed, skipped >= 0`.

**Postconditions:** `0.0 <= score <= 1.0`; `score == 1.0` iff `passed == total > 0`; harness errors carry `score=None`.

### Crossover and repair (`crossover`, `repair`)

```python
def crossover(a, b, rng, limits, pool) -> Genome:
    # order-preserving uniform crossover over the union of both parents
    merged: list[str] = []
    for rid in interleave(a.rule_ids, b.rule_ids):      # a0, b0, a1, b1, ...
        if rid in merged:
            continue
        in_a, in_b = rid in a.rule_ids, rid in b.rule_ids
        p_keep = 0.9 if (in_a and in_b) else 0.5        # shared genes are usually kept
        if rng.random() < p_keep:
            merged.append(rid)
    donors = [r for r in interleave(a.rule_ids, b.rule_ids) if r not in merged]
    ids = repair(merged, donors, rng, limits, pool)
    return Genome(ids, parents=(a.genome_id, b.genome_id), origin="crossover")


def repair(ids, donors, rng, limits, pool) -> tuple[str, ...]:
    ids = list(dict.fromkeys(ids))                       # dedupe, keep order
    while len(ids) > limits.max_rules or total_chars(ids, pool) > limits.max_total_chars:
        ids.pop(rng.randrange(len(ids)))
    donors = [d for d in donors if d not in ids]
    while len(ids) < limits.min_rules and donors:
        d = donors.pop(rng.randrange(len(donors)))
        if total_chars(ids + [d], pool) <= limits.max_total_chars:
            ids.insert(rng.randrange(len(ids) + 1), d)
    return tuple(ids)
```

**Preconditions:** `a` and `b` valid; both parents together hold ≥ `min_rules` distinct ids whose texts fit `max_total_chars` (always true when each parent is valid).

**Postconditions:** child valid; `set(child.rule_ids) ⊆ set(a.rule_ids) | set(b.rule_ids)`; no duplicates.

**Loop Invariants:**
- First loop: every id in `ids` came from a parent.
- Repair loops: `ids` has no duplicates; donors only contain parent ids.

### Structural mutation (`structural_mutate`)

```python
OPS = ("add", "remove", "swap", "move")

def structural_mutate(g, pool, rng, limits) -> Genome:
    ids = list(g.rule_ids)
    unused = sorted(set(pool.rules) - set(ids))
    legal = [op for op in OPS if op_is_legal(op, ids, unused, limits, pool)]
    if not legal:
        return replace(g, parents=(g.genome_id,), origin="mutation")   # no-op mutant, still valid
    op = rng.choice(legal)
    if op == "add":
        ids.insert(rng.randrange(len(ids) + 1), rng.choice(fitting(unused, ids, limits, pool)))
    elif op == "remove":
        ids.pop(rng.randrange(len(ids)))
    elif op == "swap":
        i = rng.randrange(len(ids))
        ids[i] = rng.choice(fitting(unused, ids[:i] + ids[i+1:], limits, pool))
    else:  # move
        i, j = rng.sample(range(len(ids)), 2)
        ids.insert(j, ids.pop(i))
    return Genome(tuple(ids), parents=(g.genome_id,), origin="mutation")


def op_is_legal(op, ids, unused, limits, pool) -> bool:
    return {
        "add":    len(ids) < limits.max_rules and bool(fitting(unused, ids, limits, pool)),
        "remove": len(ids) > limits.min_rules,
        "swap":   len(ids) >= 1 and any(fitting(unused, ids[:i] + ids[i+1:], limits, pool)
                                        for i in range(len(ids))),
        "move":   len(ids) >= 2,
    }[op]
```

`fitting(candidates, ids, limits, pool)` returns candidates whose text keeps `total_chars ≤ max_total_chars`. For `swap`, the chosen index `i` is resampled among indexes with a non-empty fitting set.

**Preconditions:** `g` valid against `pool`.

**Postconditions:** result valid against `pool`; result ids ⊆ `pool.rules`; length changes by at most 1.

### Breeding (`breed`)

```python
def breed(elites, scores, rng, n_children, pool, limits, mutator, p_llm, p_crossover,
          tournament_size=2):
    children: list[Genome] = []
    for _ in range(n_children):
        a = tournament(elites, scores, rng, size=tournament_size, pool=pool)
        if len(elites) > 1 and rng.random() < p_crossover:
            b = tournament([e for e in elites if e != a], scores, rng, size=tournament_size, pool=pool)
            child = crossover(a, b, rng, limits, pool)
        else:
            child = a
        if rng.random() < p_llm:                          # drawn even without a mutator, so draw counts never depend on it
            sub_rng = Random(rng.getrandbits(64))         # keeps the main stream independent of mutator behaviour
            if mutator is None:
                child = as_fallback(structural_mutate(child, pool, sub_rng, limits))
            else:
                try:
                    out = mutator.mutate(child, pool, sub_rng, failures_for(child, a))
                except BudgetExceeded:
                    out = MutationOutcome(as_fallback(structural_mutate(child, pool, sub_rng, limits)),
                                          (), "fallback", "budget")
                pool = pool.with_rules(out.new_rules)
                child = out.genome
        else:
            child = structural_mutate(child, pool, rng, limits)
        children.append(child)
    return children, pool


def as_fallback(g: Genome) -> Genome:
    return replace(g, origin="fallback")                  # structural mutant produced in place of an LLM mutation
```

Because the mutator gets a derived `sub_rng`, the number of draws from the main `rng` per child is fixed regardless of LLM success or whether a mutator is configured, which keeps runs reproducible under `FakeRunner` and makes the mutator's own randomness independent. Children produced by structural mutation in place of an LLM mutation (mutator absent, budget exhausted, or any mutator fallback) carry `origin="fallback"`. Mutator calls are numbered per generation in breed order (`n = 0, 1, ...`), which names `transcripts/mutator-<n>.txt` deterministically.

### Mutator output handling (`LlmMutator.mutate`)

```python
def mutate(self, parent, pool, rng, failures) -> MutationOutcome:
    def fallback(reason: str) -> MutationOutcome:
        return MutationOutcome(as_fallback(structural_mutate(parent, pool, rng, self.limits)), (), "fallback", reason)

    prompt = build_mutator_prompt([pool.get(i) for i in parent.rule_ids], failures, self.limits)
    try:
        self.budget.reserve("mutator", gate=self.stop.check)    # stop gate first, then the cap
    except StopRequested:
        return fallback("stopped")                               # no reservation, no launch (25.13)
    with self.workdir_factory() as wd:                  # empty dir + .kiro/agents/mutator.json
        run = self.runner.run(wd, prompt, agent="mutator", timeout=self.timeout, env=self.env)
    self.save_transcript(run)
    if not classify_run(run).ok:
        return fallback("mutator_harness_error")
    obj = extract_json_object(strip_ansi(run.stdout))
    if obj is None:
        return fallback("no_json")
    if errs := validate_mutator_payload(obj, self.limits):
        return fallback("schema: " + "; ".join(errs[:3]))
    genome, new_rules = payload_to_genome(obj, parent, pool)
    if errs := validate_genome(genome, pool.with_rules(new_rules), self.limits):
        return fallback("genome: " + "; ".join(errs[:3]))
    return MutationOutcome(genome, new_rules, "llm")


def extract_json_object(text: str) -> dict | None:
    # 1) fenced ```json blocks, 2) every '{' position scanned with json.JSONDecoder.raw_decode;
    #    return the first decoded value that is a dict containing "rules".
    candidates = FENCE_RE.findall(text) + [text]
    dec = json.JSONDecoder()
    for chunk in candidates:
        for i, ch in enumerate(chunk):
            if ch != "{":
                continue
            try:
                obj, _ = dec.raw_decode(chunk, i)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and "rules" in obj:
                return obj
    return None
```

**Preconditions:** `parent` valid; budget not yet exhausted (otherwise `BudgetExceeded` propagates to `breed`).

**Postconditions:** the returned genome is always valid against `pool.with_rules(new_rules)`; `new_rules` ids are `llm-<sha8(text)>` and do not collide with existing ids that have different text; `extract_json_object` and `validate_mutator_payload` never raise on any input string or object.

**Loop Invariants (extract):** every returned value was produced by a successful `raw_decode`; scanning proceeds left-to-right so the first matching object wins.

### Elite selection and ranking

```python
def sort_key(g: Genome, scores, pool):
    f = scores.get(g.genome_id)
    mean = f.mean if (f is not None and f.mean is not None) else -1.0   # unevaluated sorts last
    return (-mean, total_chars(g.rule_ids, pool), g.genome_id)          # higher fitness, then shorter, then id

def rank(pop, scores, pool):
    return sorted(dict.fromkeys(pop), key=lambda g: sort_key(g, scores, pool))

def select_elites(pop, scores, k, pool):
    return rank(pop, scores, pool)[:k]

def pick_best(pop, scores, pool):
    return rank(pop, scores, pool)[0]
```

Ties break toward shorter steering (parsimony, which also lowers context cost) and then by id for determinism.

## Key Functions with Formal Specifications

### `render_steering(g, pool) -> str`

**Preconditions:** `validate_genome(g, pool, limits) == []`.
**Postconditions:** output starts with front matter `inclusion: always`; `parse_rendered(output) == [pool.get(i).text for i in g.rule_ids]`; deterministic (same inputs, same bytes); output uses `\n` line endings on every OS.

### `genome_id` / `genome_to_json` / `genome_from_json`

**Preconditions:** `rule_ids` is a tuple of strings.
**Postconditions:** `genome_from_json(genome_to_json(g)) == g`; `genome_id` depends only on `rule_ids`; `json.dumps(genome_to_json(g), sort_keys=True)` is stable across runs.

### `validate_genome(g, pool, limits) -> list[str]`

**Preconditions:** none (total function).
**Postconditions:** returns `[]` iff all hold: every id in `pool`; no duplicate ids; `min_rules ≤ len ≤ max_rules` (baseline exempt from `min_rules`); each rule text ≤ `max_rule_chars`; total text ≤ `max_total_chars`. Never raises.

### `build_command(cfg, agent, prompt) -> list[str]`

**Preconditions:** `prompt` non-empty.
**Postconditions:** result is `[binary, "chat", engine_flag, "--no-interactive", *trust_flags, agent_flag, agent, (model_flag, model if model), (output-format flags if stream-json), *extra_args, prompt]`; `prompt` is the last element and appears exactly once; no element is passed through a shell.

### `strip_ansi(s) -> str`

**Postconditions:** output contains no `\x1b` CSI/OSC sequences; idempotent (`strip_ansi(strip_ansi(s)) == strip_ansi(s)`); printable text without escapes is unchanged.

### `BudgetGuard.reserve(kind)`

**Preconditions:** none.
**Postconditions:** if `used < max_runs`, increments `used` atomically and returns; otherwise raises `BudgetExceeded` and leaves `used` unchanged. Under any interleaving of N threads, successful reservations ≤ `max_runs`. `used` is persisted to `budget.json` after each reservation so resume continues the count.

### `JobKey.digest()`

**Postconditions:** `sha256(json.dumps(asdict(key), sort_keys=True, separators=(",", ":")))`; equal keys give equal digests; changing any field changes the digest.

### `summarize_failures(results, max_items, tail_chars)`

**Postconditions:** only results with `status == OK and score < 1.0`; at most `max_items`, lowest score first; each `transcript_tail` ≤ `tail_chars`; output size bounded so the mutator prompt fits the model's context window (the CLI stops with exit 1 on oversized prompts from 3.4.0 onward).

## Example Usage

```python
# Offline smoke test of the whole engine with scripted results
from evosteer.runner import FakeRunner
from evosteer.cli import main

# FakeRunner decides each run's outcome from the steering text it finds in the workspace
fake = FakeRunner(script=lambda workdir, prompt, agent: (
    FakeOutcome.write_files({"solution.py": "def f(): return 1"})
    if "run-after-edit" in (workdir / ".kiro/steering/evolved.md").read_text()
    else FakeOutcome.exit(0)
))
```

```bash
# Initialise and run with real Kiro (KIRO_API_KEY must be set)
python -m evosteer.cli init exp1 --config experiment.yaml
python -m evosteer.cli run exp1 --generations 6 --max-runs 300
python -m evosteer.cli resume exp1 --max-runs 400       # continue after BudgetExceeded
python -m evosteer.cli eval-heldout exp1 --repeats 3
python -m evosteer.cli report exp1

# Cheap smoke test, no credits spent
python -m evosteer.cli run exp1-dry --generations 2 --dry-run
```

```python
# Build step 1: one task end to end
task = load_task(Path("tasks/fizzbuzz-cli"))
sb = LocalSandbox(IsolationConfig(isolate_home=True))
runner = KiroRunner(RunnerConfig(model=None))
ws = sb.create(task, render_steering(baseline_genome(), pool), EVALUATED_AGENT)
try:
    run = runner.run(ws.root, task.prompt, agent="evaluated", timeout=task.timeout_s,
                     env=sb.env(ws, os.environ), prefix=sb.command_prefix(ws))
    sb.install_hidden_tests(ws, task)
    print(classify_run(run), score_workspace(ws, task, sb))
finally:
    sb.cleanup(ws)
```

## Correctness Properties

Each property is universally quantified and maps to a Hypothesis test. Strategies: `pools()` generates rule pools (5–40 rules, random texts within limits), `genomes(pool, limits)` draws valid genomes from a pool, `seeds()` draws ints for `Random`, `fitness_maps(pop)` draws `Fitness` values including `None` means.

### Property 1: Mutation preserves validity

∀ pool, ∀ valid genome g, ∀ seed s: `validate_genome(structural_mutate(g, pool, Random(s), L), pool, L) == []`, and the mutant's ids ⊆ `pool.rules`.

**Validates: Requirements 15.5, 15.6**

### Property 2: Crossover uses only parents' genes

∀ valid a, b, ∀ seed s: `c = crossover(a, b, Random(s), L, pool)` is valid and `set(c.rule_ids) ⊆ set(a.rule_ids) ∪ set(b.rule_ids)`, with no duplicates.

**Validates: Requirements 15.4**

### Property 3: Elites survive

∀ population P, ∀ fitness map F, ∀ k < |P|: `select_elites(P, F, k)` ⊆ P, has length k, and is the top k under `sort_key`; the next population built by `elites + children` contains every elite.

**Validates: Requirements 15.2, 15.3, 16.5**

### Property 4: Best-so-far is monotone under deterministic scoring

With a `FakeRunner` whose score is a pure function of genome content, the best training fitness across generations is non-decreasing (elitism plus the cache make re-scored elites identical).

**Validates: Requirements 16.11**

### Property 5: Serialization round-trips

∀ valid g: `genome_from_json(genome_to_json(g)) == g` and `genome_id` is preserved; ∀ populations: `load(save(P, pool)) == (P, pool)`. ∀ g and any change to `parents` or `origin` only: `genome_id` is unchanged.

**Validates: Requirements 1.4, 3.2, 3.5**

### Property 6: Rendering is invertible and deterministic

∀ valid g (including the baseline and rules with multi-line text): `parse_rendered(render_steering(g, pool)) == [pool.get(i).text for i in g.rule_ids]`, the output contains no `\r` and ends with exactly one `\n`, and two calls produce identical strings.

**Validates: Requirements 2.1, 2.2, 2.3, 2.4, 2.5, 2.6**

### Property 7: Seeded determinism

∀ seed s, ∀ inputs: `breed(..., Random(s), ...)` called twice with a deterministic fake mutator returns identical children and pools. `generation_rng(seed, gen)` yields identical streams for identical arguments. ∀ two fake mutators with different outcomes (including an absent mutator and one that raises `BudgetExceeded`): the main `rng` state after `breed` is identical, and children produced in place of a failed or absent LLM mutation have `origin == "fallback"`.

**Validates: Requirements 15.7, 15.8, 15.9**

### Property 8: Cache prevents re-execution

∀ population P and tasks T: after `evaluate(P, T)` with `FakeRunner`, a second `evaluate(P, T)` performs zero runner calls and returns equal fitness. Changing any of genome content, task hash, repeat index or runner fingerprint changes `JobKey.digest()`. ∀ scripted outcome mixes: the cache holds entries only for OK results, and within one `evaluate` call no `(genome_id, task, repeat)` triple is run twice, even when the population contains duplicate genomes.

**Validates: Requirements 11.4, 11.5, 12.1, 12.2, 12.3, 12.4, 12.5**

### Property 9: Budget is a hard cap

∀ max_runs m, ∀ population, tasks, repeats, worker count, and any scripted mix of OK/harness-error outcomes: total `FakeRunner` invocations (agent + mutator) ≤ m, and exceeding it raises `BudgetExceeded` after persisting all completed results.

**Validates: Requirements 14.1, 14.2, 14.3, 14.4, 14.6**

### Property 10: Racing is sound

∀ score tables (genome × task × repeat → [0,1], no harness errors) and k: no genome in the top k of full evaluation (with a strict gap at position k) is eliminated by `racing_survivors` at any round; equivalently, the elite set with racing equals the elite set without racing. At every round, at least `min(k, |genomes|)` genomes survive, and exactly the dropped genomes have `eliminated == True`.

**Validates: Requirements 13.2, 13.3, 13.4, 13.5**

### Property 11: Scores are bounded and harness errors never count

∀ passed, failed, skipped ≥ 0, expected: `0 ≤ compute_score(...)[1] ≤ 1`, and it equals 1 only when all tests passed and total > 0. ∀ result lists: `aggregate` ignores `HARNESS_ERROR` entries (adding any number of them leaves `mean` unchanged).

**Validates: Requirements 9.5, 9.6, 10.5, 10.6**

### Property 12: Mutator parsing is total and noise-tolerant

∀ text: `extract_json_object(text)` never raises. ∀ valid payload p, ∀ noise prefix/suffix (ANSI escapes, prose without `{`, code fences): `extract_json_object(noise_a + json.dumps(p) + noise_b) == p`. ∀ objects: `validate_mutator_payload` never raises.

**Validates: Requirements 17.4, 17.5**

### Property 13: LLM mutation always yields a valid genome

∀ scripted mutator stdout (valid JSON, malformed JSON, schema-violating JSON, empty, harness error): `LlmMutator.mutate` returns a genome valid against the returned pool; `source == "llm"` only when the payload validated.

**Validates: Requirements 17.6, 17.8, 17.10**

### Property 14: Hidden tests are invisible during the run

∀ task: the `FakeRunner` records the workspace file listing at call time; no path under `tests/` from `task.tests_dir` is present, and after `run_job` the workspace directory no longer exists.

**Validates: Requirements 5.2, 5.7, 11.1**

### Property 15: strip_ansi is idempotent and complete

∀ strings s: `strip_ansi(strip_ansi(s)) == strip_ansi(s)` and `"\x1b[" not in strip_ansi(s)`.

**Validates: Requirements 6.8**

### Property 16: Population size is invariant

∀ configs and seeds: every saved `population.json` holds exactly `population_size` distinct valid genomes.

**Validates: Requirements 15.1, 16.1, 16.2, 16.4**

### Property 17: Resume equivalence

∀ seed, G, 0 < j < G: running G generations straight and running j generations then `resume` to G produce byte-identical `population.json` files for every generation (with a deterministic `FakeRunner`).

**Validates: Requirements 20.1, 20.2, 20.5**

### Property 18: Pool only grows

∀ breeding steps: `old_pool.rules.items() ⊆ new_pool.rules.items()`; LLM rule ids are `llm-` + sha8(text), so the same text always maps to the same id.

**Validates: Requirements 15.10, 17.7**

### Property 19: Genome validation is total and exact

∀ genomes g (including unknown ids, duplicates, empty and over-long lists), ∀ pools and limits: `validate_genome(g, pool, L)` returns a list without raising, and the list is empty iff an independent oracle predicate over the five validity conditions (ids in pool, no duplicates, length bounds with baseline exemption, per-rule chars, total chars) holds.

**Validates: Requirements 1.5, 1.6, 1.7**

### Property 20: Prompt is passed as one final argument

∀ runner configs and ∀ non-empty prompts (including shell metacharacters, quotes, newlines and text that looks like flags): `build_command(cfg, agent, prompt)[-1] == prompt`, the prompt occurs exactly once in the list, and the list begins with `[binary, "chat", engine_flag, "--no-interactive"]`.

**Validates: Requirements 6.1, 6.2**

### Property 21: Failure summaries are filtered and bounded

∀ lists of `JobResult`, ∀ `max_items ≥ 0`, `tail_chars ≥ 0`: `summarize_failures` returns only OK results with score < 1.0, at most `max_items` entries, in ascending score order, each with `len(transcript_tail) ≤ tail_chars`.

**Validates: Requirements 17.3**

### Property 22: A stop never reserves after detection

∀ populations, tasks, repeats, worker counts and scripted outcome mixes, ∀ trigger points k (a `FakeStopSignal` is triggered after the k-th reservation, the k-th launch, or during a backoff wait): once the signal is observed, `BudgetGuard.used` and the `FakeRunner` call count (agent and mutator) stay constant for the rest of the process. Jobs whose subprocess had launched before the stop finish and appear in `results.jsonl`, `cache.jsonl` and `budget.json`. The run raises `StopRequested`, writes no `_COMPLETE` for the partial generation, and each mutator call after the stop returns a `fallback` outcome with reason `stopped` without a reservation.

**Validates: Requirements 25.11, 25.12, 25.13**

### Property 23: Stop-then-resume equals an uninterrupted run

∀ seeds, generation targets G, and stop points at arbitrary job boundaries (during evaluation, between evaluation and breeding, during breeding, between generations), with a deterministic `FakeRunner`: running until the stop, deleting `STOP_REQUESTED` and calling `resume` (any number of times) produces byte-identical `population.json` files for generations 0 to G compared with an uninterrupted run. The generation hit by the stop has no `_COMPLETE`, no `generation.json` and no `population.json` for the next generation until the resumed run commits them, in the order `generation.json`, `population.json`, `_COMPLETE`.

**Validates: Requirements 20.5, 25.12, 25.14, 25.17**

### Property 24: Lock exclusivity and ownership

∀ N ≥ 2 concurrent `acquire_run_lock` calls (threads or processes) on one experiment directory, with `is_alive` stubbed to True: exactly one succeeds, the others raise `LockHeldError`, and a reader polling `run.lock` sees either no file or the winner's complete JSON. ∀ existing locks with a dead pid or unparseable text: `acquire_run_lock` raises `LockStaleError`, and the directory listing and the lock bytes are unchanged afterwards. ∀ pids p and lock owners q: `release_run_lock(exp_dir, p)` removes the lock iff the lock parses and `q == p`, and otherwise leaves it byte-identical.

**Validates: Requirements 25.4, 25.6, 25.7, 25.8**

### Property 25: The lock is removed on every exit path

∀ commands in {`run`, `resume`, `eval-heldout`} (including `--dry-run`) and ∀ outcomes in {success, `BudgetExceeded`, `StopRequested`, `PreflightError`, an arbitrary exception, `KeyboardInterrupt`}: after `run_command` returns there is no `run.lock`, and `STOP_REQUESTED` is still present if it existed during the run. `init` and `report` never create `run.lock`, and no `run.lock` ever exists outside the experiment's top level.

**Validates: Requirements 25.8, 25.9, 25.10, 25.12**

### Property 26: `run.lock` parse round trip and totality

∀ locks with pid ≥ 1, an ISO-8601 UTC `started_at` and a command in {`run`, `resume`, `eval-heldout`}: `parse_run_lock(format_run_lock(l)) == l`, and the serialized object has exactly the fields `pid`, `started_at`, `command`. ∀ strings s, including empty text, non-JSON, JSON that is not an object and objects without an integer `pid`: `parse_run_lock(s)` never raises and returns `None` exactly when `s` is empty, not valid JSON, not an object, or has no integer `pid`.

**Validates: Requirements 25.5, 25.7, 25.10**

### Property 27: `interruptible_sleep` reacts within the poll interval

∀ durations `seconds ≥ 0`, poll intervals `0 < poll_s ≤ 1.0` and file appearance times `t_a` on a fake clock: if `t_a` falls inside the wait, the function returns True and no more than `poll_s` (so at most 1 second) of clock time passes after `t_a`. If the file never appears, it returns False after `seconds` of clock time with no single sleep longer than `poll_s`. A stop file that already exists makes it return True without sleeping.

**Validates: Requirements 25.11**

### Property 28: The exit-code mapping is total and consistent

∀ exceptions e (including subclasses and `None`): `exit_code_for(e)` is in {0, 1, 2, 3, 4}. It is 0 iff `e is None`, 4 iff `e` is a `StopRequested`, 2 iff `e` is a `BudgetExceeded`, 3 iff `e` is a `PreflightError`, and 1 otherwise. No exception class belongs to two of the classes `StopRequested`, `BudgetExceeded`, `PreflightError`. ∀ interleavings of a budget exhaustion and a stop observed by different workers, the exit code is the code of the first event observed, and a single `reserve` that sees both raises `StopRequested`. A usage error from the argument parser exits with 1, never 2.

**Validates: Requirements 23.5, 23.10, 23.11, 25.12, 25.18**

### Property 29: Startup refusals change nothing

∀ refusal conditions (`STOP_REQUESTED` present, `run.lock` held by a live pid, dead pid or unparseable, a missing or non-directory `--runs-dir`, a missing experiment, `--generations` or `--max-runs` out of range): the command exits with 1 and the experiment directory tree (paths and file bytes) is identical before and after, with no subprocess launched and no budget reservation. ∀ relative runs-dir arguments, `resolve_runs_dir` resolves against the process working directory. `resolve_runs_dir(create=True)` creates a missing directory and fails on an existing non-directory.

**Validates: Requirements 25.1, 25.2, 25.3, 25.6, 25.7, 25.15, 25.18**

## Error Handling

### Scenario 1: Agent timeout
**Condition**: `subprocess.TimeoutExpired` after `task.timeout_s`.
**Response**: kill the process tree (`taskkill /T /F` on Windows, process group kill on POSIX), save partial transcript, classify `agent_timeout`.
**Recovery**: retry up to `max_retries` with backoff; then record `HARNESS_ERROR`, exclude from fitness, count in `harness_errors`.

### Scenario 2: Rate limiting / throttling
**Condition**: stderr or stream-json `runError` with `ThrottlingException` / `THROTTLING`, or nonzero exit with throttle markers.
**Response**: harness error `throttled`; backoff doubles per attempt with jitter.
**Recovery**: retries; if more than half of a round's jobs are throttled, the evaluator halves effective concurrency for the rest of the generation (a semaphore inside the pool) and logs it.

### Scenario 3: kiro-cli crash or nonzero exit
**Condition**: exit code ≠ 0 (1 generic, 3 MCP startup, 4 mode error) or binary missing.
**Response**: harness error `exit_<code>`. A missing binary or missing `KIRO_API_KEY` is caught in preflight (CLI exit 3) before any budget is spent.
**Recovery**: retries; repeated identical failures across all genomes in a round abort the generation with a diagnostic, since that points to infrastructure, not steering.

### Scenario 4: pytest infrastructure failure
**Condition**: pytest exit 3/4, missing JUnit XML, unparseable XML, pytest timeout.
**Response**: harness error with reason.
**Recovery**: whole job retried (fresh workspace, fresh agent run), because the workspace has already been consumed.

### Scenario 5: Agent broke the project
**Condition**: collection errors, import errors, deleted modules.
**Response**: counted as failures; `expected_tests` keeps the denominator honest.
**Recovery**: none needed; this is a legitimate low score.

### Scenario 6: Malformed mutator output
**Condition**: no JSON, invalid JSON, schema violation, rules over limits, unknown `keep_id`.
**Response**: structural fallback with reason logged in `generation.json` (`mutator_outcomes`).
**Recovery**: automatic. The report shows the LLM success rate so prompt problems are visible.

### Scenario 7: Budget exhausted
**Condition**: `BudgetGuard.reserve` would exceed `max_runs` (or `max_credits` when credit parsing is available).
**Response**: raise `BudgetExceeded`; finish in-flight jobs; persist results and budget; do not write `_COMPLETE` for the partial generation.
**Recovery**: `resume` with a higher `--max-runs`. Cached OK results from the partial generation are reused, so completed work is not paid for twice. When a stop and a budget exhaustion occur in the same run, the one observed first decides the exit code (4 or 2); the saved state is the same for both.

### Scenario 8: Global steering leak
**Condition**: `isolate_home` off and `~/.kiro/steering/` non-empty.
**Response**: preflight error (CLI exit 3) unless `allow_global_steering: true`.
**Recovery**: enable `isolate_home`, use Docker, or move the global steering aside manually.

### Scenario 9: Corrupt or partial run directory
**Condition**: crash mid-write, missing `_COMPLETE`, `genome_id` mismatch on load.
**Response**: resume starts from the last generation with `_COMPLETE`; truncated last JSONL lines are ignored with a warning; id mismatches raise a load error.
**Recovery**: atomic writes for JSON make partial files impossible except for the final JSONL line.

### Scenario 10: Stop requested

**Condition**: `<exp>/STOP_REQUESTED` exists while `run`, `resume` or `eval-heldout` is running.
**Response**: the next reservation, round, generation check or backoff poll (at most 1 second apart) latches the stop. Queued jobs are cancelled, running jobs finish, results, cache entries and `budget.json` are persisted, no `_COMPLETE` is written for a partial generation, the lock is removed, the stop file is left in place, and the process exits with 4 and a message that the run is stopped and resumable. A stop seen between generations writes nothing else. For `eval-heldout`, `heldout/results.jsonl` keeps its lines and `heldout/summary.json` is not written.
**Recovery**: delete `STOP_REQUESTED` and run `resume` (or `eval-heldout` again). Starting a command while the file exists exits with 1 and changes nothing.

### Scenario 11: Lock held, stale or unparseable

**Condition**: `run.lock` exists when a command starts.
**Response**: a live pid exits with 1 and names the pid and `started_at`. A dead pid or unparseable content exits with 1, names the file and says it must be removed through the Dashboard or manually. The lock is never removed or edited by the command, and no other file changes.
**Recovery**: wait for the other process, or remove a stale lock after checking that no run is active.

### Scenario 12: Process killed hard

**Condition**: SIGKILL, power loss or a crash that skips the `finally` block.
**Response**: `run.lock` stays and is reported as stale at the next start. A leftover `.run.lock.<pid>.<id>.tmp` file may remain and is harmless. Job results and the budget are intact because they are written incrementally and atomically.
**Recovery**: remove the stale lock, then `resume`.

### Scenario 13: Invalid runs directory or options

**Condition**: `--runs-dir` is missing or not a directory (any command except `init`), `init` gets a path that is a file, or `--generations` or `--max-runs` is not an integer in its range.
**Response**: exit with 1, an error that names the path or option, and no file created or changed. Usage errors from the argument parser also exit with 1.
**Recovery**: correct the argument.

## Testing Strategy

### Unit Testing Approach

pytest unit tests per module, with no network and no kiro-cli:
- `genome`: pool loading and validation errors, render output for fixed genomes (snapshot), baseline handling.
- `tasks`: loading valid and invalid task directories, `content_hash` changes when any file changes.
- `sandbox`: `create` never copies `tests/`; `install_hidden_tests` overwrites agent-written `tests/`; `cleanup` idempotent; `preflight_leak_check` with a fake home containing steering.
- `runner`: `build_command` shapes for each config combination; `strip_ansi` on captured real-world samples; `parse_credits` with and without a pattern; `classify_run` table.
- `scorer`: `parse_junit` on fixture XML files (all pass, mixed, collection error, empty), exit-code mapping.
- `mutator`: payload validation cases and fallback reasons.
- `cli`: argument parsing, exit codes, `--dry-run` wiring, `--runs-dir` on every command, `--generations` and `--max-runs` ranges, usage errors exiting with 1, the startup order of `run_command`, and the exit-code table.
- `runctl`: lock acquire/release against live, dead and unparseable locks (injected `is_alive`), concurrent acquire from several processes, `FileStopSignal` latching, `FakeStopSignal`, `interruptible_sleep` with a fake clock, `resolve_runs_dir` for relative, missing and file paths. `is_pid_alive` is checked against the current pid and a freshly exited child on the host OS.

### Property-Based Testing Approach

Properties 1–29 above, implemented with Hypothesis. Engine properties (1–3, 5–7, 10–12, 15, 18–21, 26–28) are pure and run fast with `max_examples=200`. Engine-level properties (4, 8, 9, 13, 14, 16, 17, 22, 23, 25) use `FakeRunner`, `FakeStopSignal` and a tmp-path run directory with `max_examples=25` plus `deadline=None`; they drive `run_generations` and `run_command` in process, and Property 23 triggers the stop from inside the `FakeRunner` script at a drawn call index. Filesystem properties (24, 29) use a tmp path, with threads for the concurrent-acquire case and a small `multiprocessing` check for cross-process exclusivity. A `hypothesis` profile `ci` raises examples; `dev` keeps them low.

**Property Test Library**: Hypothesis (`hypothesis.strategies`, `@given`, `@settings`, stateful testing optional for `BudgetGuard` under concurrency).

`FakeRunner` design:
```python
@dataclass
class FakeOutcome:
    files: Mapping[str, str] = field(default_factory=dict)   # written into workdir to simulate edits
    stdout: str = ""
    code: int | None = 0
    timed_out: bool = False
    stderr: str = ""

class FakeRunner(Runner):
    fingerprint = "fake-v1"
    def __init__(self, script: Callable[[Path, str, str], FakeOutcome]): ...
    calls: list[FakeCall]          # (workdir listing, prompt, agent) recorded for Properties 8, 9, 14
```

### Integration Testing Approach

- Dry-run end to end: `cli run --dry-run` over two tiny tasks for two generations, then `report`; asserts files exist and the report renders.
- Stop and lock end to end: start `cli run --dry-run` in a subprocess, create `STOP_REQUESTED` after the first `results.jsonl` line, assert exit code 4, no `run.lock`, the stop file still present and no `_COMPLETE` on the partial generation. Then start a second concurrent `run` on the same experiment and assert exit 1 with the first still holding the lock.
- Real Kiro, opt-in (`pytest -m kiro`, skipped without `KIRO_API_KEY`): build step 1 (one task, baseline genome) and build step 2 (baseline vs hand-written steering on all train tasks, 3 repeats). Step 2 is the feasibility gate: if hand-written steering does not beat baseline by more than the run-to-run spread, the benchmark tasks need to be redesigned before evolution is worth paying for.

## Performance Considerations

- Cost model: runs ≈ `generations × population_size × |train_tasks| × repeats × (1 + retry_rate)` minus cache hits and racing eliminations, plus `generations × n_children × p_llm` mutator calls. Default config (6 gens, pop 8, 3 elites, 4 train tasks, 1 repeat) is ≈ 6 × (5 new × 4) + 8×4 = 152 agent runs before retries, under the default cap of 300. Elites are cache hits after their first evaluation.
- Task size: each task is solvable in under ~3 minutes by a competent agent, has 5–15 hidden tests, and a template under ~200 lines, so per-run time and credits stay small and scores are not all 0 or all 1.
- Concurrency defaults to 2 workers; rate limits dominate, and higher concurrency mainly increases throttling retries.
- Repeats: 1 for training (racing over tasks still applies), 3 for held-out where the comparison matters.
- Transcripts are stored once per attempt; mutator prompts only include truncated tails to stay within context limits.

## Security Considerations

- `--trust-all-tools` lets the evaluated agent run arbitrary commands. Preferred isolation is `DockerSandbox` with `--network` set as configured (network is needed for the Kiro backend, so isolation focuses on filesystem). Without Docker, `LocalSandbox` runs in a temp dir with a fake home; this limits accidental damage but is not a security boundary. The CLI prints a warning when running locally with `--trust-all-tools`.
- The optional `PreToolUse` guard hook denies tool calls that reference paths outside the workspace. Kiro's local command sandbox (`--sandbox`, `sandbox.json`, V3) is another option once its Windows support is confirmed.
- `KIRO_API_KEY` is read from the environment only, passed through the env allow-list, never written to transcripts, configs or logs. Transcript saving masks any value matching the key.
- Hidden tests are copied only after the agent exits and live outside the workspace before that, so the agent can neither read them nor tailor code to them.
- The mutator agent runs with read-only tools in an empty directory. Its output is data: parsed as JSON, validated, length-limited, and stripped of front-matter delimiters before it becomes steering text.
- Prompts go to subprocess as argv elements, never through a shell.
- `run.lock` holds only a pid, a timestamp and the command name, no environment values. The lock is a cooperative guard against two Orchestrator processes, not a security boundary, and a stale lock is never removed automatically, so a reused pid can only cause a refusal, never a takeover.

## Open Questions (verify on day one)

| # | Question | Current evidence | Design handling |
|---|---|---|---|
| Q1 | Exact flags for selecting a custom agent and model | Kiro headless docs list `--agent <name>`, `--model <id>`, and recommend naming the harness with `--v2`/`--v3` ([Headless mode](https://kiro.dev/docs/cli/headless/)) | `agent_flag`, `model_flag`, `engine_flag` are config values; build step 1 confirms the workspace-local `.kiro/agents/evaluated.json` is found by name |
| Q2 | Does per-run credit usage appear in the output? | Not documented in the headless reference | `credit_regex` optional; `credits=None` when absent; run-count budget is the hard guard; `max_credits` only active when parsing works |
| Q3 | Does kiro-cli run with `KIRO_API_KEY` under a fake `HOME`/`USERPROFILE`? | Unknown; settings and agents are read from home | `isolate_home` flag with leak preflight; fallback is Docker or moving global steering aside |
| Q4 | Does a custom agent auto-load workspace steering, or only via `resources`? | Unknown for V3 | Evaluated agent lists `file://.kiro/steering/**/*.md` in `resources` explicitly; build step 1 checks a canary rule (e.g. "end your reply with the word CANARY") shows up in the transcript |
| Q5 | Is `--output-format stream-json` stable enough for transcripts? | Documented for V2/V3; `runError` records on V3 from 3.5.0 | `output_format` config; default `text` |

## Dependencies

- Python 3.11+ (dataclasses, `tomllib` not needed, `shutil.rmtree(onexc=...)` on 3.12 with a 3.11 `onerror` fallback)
- pytest (scorer and test suite), with JUnit XML output built in
- hypothesis (property tests)
- pyyaml (`experiment.yaml`, `rules.yaml`, `task.yaml`)
- matplotlib (fitness plot, `Agg` backend)
- kiro-cli with headless mode and a `KIRO_API_KEY`
- Docker (optional, for `DockerSandbox`)

Standard library covers the rest: `subprocess`, `concurrent.futures`, `hashlib`, `json`, `difflib`, `xml.etree.ElementTree`, `tempfile`, `shutil`, `random`, `threading`, `argparse`.

Estimated size: 1,000–1,500 lines of source across the ten modules, plus tests.

### Build order

1. `runner` + `scorer` on one task, verifying the headless loop end to end (answers Q1, Q2, Q4).
2. Baseline vs hand-written steering feasibility test.
3. `genome` + `evaluate` with caching and budget guard.
4. `evolve` with structural mutation only.
5. LLM-guided `mutator`.
6. `report`, held-out evaluation and polish.
