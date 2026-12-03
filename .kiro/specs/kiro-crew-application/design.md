# Design Document

## Overview

EvoSteer_Core already separates cleanly from its CLI: `evolve.py`, `evaluate.py`, `genome.py`, `config.py`, `runner.py`, `sandbox.py`, `mutator.py`, `report.py` contain no `sys.argv`, `sys.stdout`, or `sys.exit` calls. `cli.py` is the one place that parses arguments, calls these modules, and prints/exits. The Crew_App rewrite extracts the orchestration currently inlined in `cli.py` functions (`cmd_init`, `cmd_run`, `cmd_resume`, `cmd_report`, `cmd_eval_heldout`, `run_generations`, `preflight`) into a new `evosteer/service.py` module of plain functions that take explicit parameters and return result dataclasses, with no process-global side effects beyond writing experiment files. Both `evosteer/cli.py` (kept as Legacy_CLI) and the new `evosteer/mcp_server.py` (Tool_Server) call `service.py`. This satisfies Requirement 12 directly and gives every other requirement a single implementation to depend on.

The Tool_Server is a Python MCP server (library choice below) that Kiro Crew's Gateway starts as a subprocess over stdio, declared in an `app.json` App manifest alongside an `EvoSteer_Agent` definition, a cron example, and a Dynamic Dashboard page. Long-running work (`run`, `resume`, `eval-heldout`) is handed to a background `JobManager` thread per Experiment so tool calls return immediately with a job id (Requirement 3), while `init`, `report`, and the status tool stay synchronous because they are fast.

Existing on-disk layout, `BudgetGuard`, `JsonlCache`, atomic-write-then-`_COMPLETE` ordering, and secret masking are reused unchanged, which is what makes Requirement 4 (durable, interchangeable state between Legacy_CLI and Crew_App) and Requirement 11 (dry run) hold for free once the service layer is the single caller of these primitives.

### Key design decisions

| Decision | Choice | Rationale |
|---|---|---|
| MCP library | Official `mcp` Python SDK (PyPI `mcp`, the reference `modelcontextprotocol/python-sdk`), using its `FastMCP` server class | Reference implementation of the protocol Kiro Crew's MCP client already speaks; typed tool registration via Python type hints + docstrings generates the JSON Schemas Requirement 2.3 asks for; stdio transport matches "Gateway starts the Tool_Server" (Requirement 1.2); adds exactly one third-party runtime dependency, satisfying Requirement 12.5 |
| Background execution model | One daemon `threading.Thread` per Evolution_Job, tracked in an in-process `JobManager` keyed by job id, with a `threading.Event` cancellation flag threaded through `run_generations` | `evaluate.py`'s evaluator already does its own thread-pool fan-out per generation (see `EvalConfig.workers`); nesting a process pool here would double-manage concurrency. A single supervisory thread per job is enough to satisfy the 2-second return requirement (3.1) and gives `evaluate()` a natural cancellation check point between generations (3.4) |
| Job/crash recovery | A `jobs.json` file per Experiment directory records `{job_id, action, state, pid, started_at}`; on Tool_Server startup, any entry with `state == "running"` whose `pid` is not alive is rewritten to `failed` / `interrupted` before any tool is served | Matches the existing `run.lock`-style liveness pattern already used by `evosteer.dashboard.control.lock_liveness`; keeps crash recovery a pure startup step, not a background poller |
| Progress reporting | `Progress_Record` append to `progress.jsonl` happens inside `run_generations` itself (new optional callback parameter), not bolted on from outside | Requirement 8.2 ties the record to generation boundaries that only the generation loop knows about exactly; a callback keeps `service.py` import-free of MCP or Crew concepts |
| Agent-to-Crew notifications and memory | Left to the `EvoSteer_Agent` system prompt and Crew's own `kirocrew-core` tools (`send message`, `learn lesson`), not to the Tool_Server | Requirements 8.3, 10.1–10.3 describe agent behavior ("the EvoSteer_Agent SHALL..."), not Tool_Server behavior; the Tool_Server stays a stateless-per-call capability provider and the agent supplies judgment (which summaries are "most relevant", when a job is "done") |
| Dashboard page | Static-data Dynamic Dashboard page (Python route handler under `backend.hooks.routes`) that reads `progress.jsonl` and `generation.json` directly, no new storage | Requirement 8.4 restricts the page to "only values read from" those files; reusing `evosteer.dashboard.reader.parsing` helpers avoids a second JSON/JSONL parser |

## Architecture

```mermaid
graph TB
    subgraph "Kiro Crew Gateway"
        GW[Gateway process]
        SESS[Chat session]
        SCHED[Cron schedule]
        DASH[Dynamic Dashboard]
        MEM[Crew Memory]
        EvoAgent[EvoSteer_Agent]
    end

    subgraph "evosteer package (installed once)"
        CLI[cli.py - Legacy_CLI]
        MCPSRV[mcp_server.py - Tool_Server]
        SVC[service.py - shared service layer]
        CORE[evolve.py / evaluate.py / genome.py / config.py / runner.py / sandbox.py / mutator.py / report.py]
        JM[JobManager - background threads]
    end

    subgraph "Experiment directory (runs/<name>/)"
        FILES[config.json, pool.json, budget.json, cache.jsonl, gen_NNN/*, jobs.json, progress.jsonl]
    end

    SESS --> EvoAgent
    SCHED --> EvoAgent
    EvoAgent -- MCP tool calls --> MCPSRV
    GW -- spawns over stdio --> MCPSRV
    MCPSRV --> SVC
    MCPSRV --> JM
    JM --> SVC
    CLI --> SVC
    SVC --> CORE
    SVC <--> FILES
    DASH -- reads only --> FILES
    EvoAgent -- save/search --> MEM
```

### Process and lifecycle view

```mermaid
sequenceDiagram
    participant User
    participant Agent as EvoSteer_Agent
    participant Tool as Tool_Server
    participant JM as JobManager
    participant FS as Experiment files

    User->>Agent: "resume experiment foo"
    Agent->>Tool: call resume(experiment="foo", dry_run=false)
    Tool->>Tool: validate name + schema (Req 2.4, 2.5)
    Tool->>FS: run preflight checks (Req 6.1)
    Tool->>JM: start_job(resume, foo)
    JM-->>Tool: job_id
    Tool-->>Agent: {status: "started", job_id, remaining_runs} (<2s, Req 3.1)
    JM->>FS: run_generations(...) in background thread
    loop each generation
        JM->>FS: append Progress_Record (start, end)
        JM->>FS: write gen_NNN/generation.json then _COMPLETE
    end
    alt budget exhausted
        JM->>FS: persist budget.json
        JM->>JM: job state = budget_exhausted
        Agent->>User: ask to raise cap (Req 5.3)
    else succeeds
        JM->>JM: job state = succeeded
        Agent->>User: notify final state + best fitness (Req 8.3)
    end
```

## Components and Interfaces

### 1. `evosteer/service.py` (new)

Pure-ish orchestration layer. Every function takes explicit parameters (including `runs_dir: Path`) and returns a frozen result dataclass; none reads `sys.argv`, writes to `sys.stdout`, or calls `sys.exit`. This is the Requirement 12.3 contract.

```python
@dataclass(frozen=True)
class ServiceResult:
    ok: bool
    exit_code: int          # 0/1/2/3, same meaning as Legacy_CLI
    message: str
    data: Mapping[str, Any] = field(default_factory=dict)

def init_experiment(exp: str, config: Path | Mapping[str, Any], runs_dir: Path) -> ServiceResult: ...
def run_experiment(exp: str, *, generations: int | None, dry_run: bool, max_runs: int | None,
                    runs_dir: Path, on_generation: Callable[[GenerationEvent], None] | None = None,
                    should_cancel: Callable[[], bool] | None = None) -> ServiceResult: ...
def resume_experiment(exp: str, *, generations, max_runs, dry_run, runs_dir,
                       on_generation=None, should_cancel=None) -> ServiceResult: ...
def report_experiment(exp: str, runs_dir: Path) -> ServiceResult: ...
def eval_heldout(exp: str, *, repeats, dry_run, runs_dir,
                  should_cancel: Callable[[], bool] | None = None) -> ServiceResult: ...
def experiment_status(exp: str, runs_dir: Path) -> ServiceResult: ...
def run_preflight_checks(cfg: ExperimentConfig, dry_run: bool) -> list[str]: ...
```

`cmd_init`/`cmd_run`/`cmd_resume`/`cmd_report`/`cmd_eval_heldout` in `cli.py` become thin wrappers: call the matching `service.py` function, print `result.message` (or `error`) to stdout/stderr, return `result.exit_code`. `run_generations` moves into `service.py` unchanged except for the two new optional callback parameters, which default to no-ops so Legacy_CLI behavior (including byte-identical output files, Requirement 4.6) is untouched.

### 2. `evosteer/mcp_server.py` (new) — the Tool_Server

Built on the `mcp` SDK's `FastMCP`. One `@mcp.tool()` function per operation; each parameter is a typed, `Annotated`/Pydantic field so the SDK derives the JSON Schema (Requirement 2.3) and Kiro Crew's client renders it. All tools return a single JSON-serializable dict with the `status`/`error`/`exit_code` contract (Requirement 2.7).

Tools:

- `init(experiment, config_path=None, config_json=None, runs_dir=None, dry_run=False) -> dict`
- `run(experiment, generations=None, dry_run=False, max_runs=None, runs_dir=None) -> dict` — starts a job, returns immediately
- `resume(experiment, generations=None, dry_run=False, max_runs=None, runs_dir=None) -> dict` — starts a job, returns immediately
- `eval_heldout(experiment, repeats=None, dry_run=False, runs_dir=None) -> dict` — starts a job, returns immediately
- `report(experiment, runs_dir=None) -> dict` — synchronous, returns output directory
- `job_status(job_id) -> dict` — one of `queued|running|succeeded|failed|budget_exhausted|cancelled`, plus `stalled: bool` (Requirement 9.4)
- `cancel_job(job_id) -> dict`
- `experiment_status(experiment, runs_dir=None) -> dict` — read-only: completed generation count, best fitness, budget used/cap (Requirement 2.2)

Cross-cutting validation, shared by every tool before it calls `service.py`:

- Experiment name: `re.fullmatch(r"[A-Za-z0-9._-]+", name)` and not in `{".", ".."}` (Requirement 2.4) — this reuses the existing `_EXP_NAME_RE` moved into `service.py` so Legacy_CLI and Tool_Server validate identically.
- Parameter schema violations surface as `mcp`'s `ToolError` with all violated constraints listed (Requirement 2.5), not just the first.
- `KIRO_API_KEY` is never a declared tool parameter (Requirement 6.4); the server reads it only from `os.environ`.
- Every result dict is passed through `evosteer.util.mask_secret` before being returned or logged (Requirement 6.3).

### 3. `JobManager` (inside `mcp_server.py`, or `evosteer/jobs.py`)

```python
@dataclass
class JobRecord:
    job_id: str
    experiment: str
    action: Literal["run", "resume", "eval-heldout"]
    state: Literal["queued", "running", "succeeded", "failed", "budget_exhausted", "cancelled"]
    pid: int
    started_at: str
    last_progress_at: str | None
    reason: str | None = None

class JobManager:
    def start(self, experiment: str, action: str, target: Callable[[Callable[[], bool]], ServiceResult],
              runs_dir: Path) -> str: ...
    def status(self, job_id: str) -> JobRecord | None: ...
    def cancel(self, job_id: str) -> bool: ...
    def running_job_for(self, experiment: str) -> JobRecord | None: ...
    def recover_on_startup(self, runs_dir: Path) -> None: ...
```

- One `jobs.json` (a small JSON object, atomically rewritten — reusing `util.atomic_write`) per Experiment directory tracks job records so `recover_on_startup` can mark interrupted jobs `failed` with `reason="interrupted"` (Requirement 3.7) without needing the Tool_Server's own in-memory state.
- `start()` refuses with an error naming the existing job id when `running_job_for(experiment)` is not `None` (Requirement 3.5).
- `cancel()` sets a `threading.Event`; `service.run_experiment`/`resume_experiment` check `should_cancel()` once per generation boundary (after a generation's `_COMPLETE` marker, before starting the next), so in-flight runs finish and Budget_Guard state is saved before the state flips to `cancelled` (Requirement 3.4).

### 4. Crew_App_Manifest (`app.json` + agent JSON + install docs)

```json
{
  "name": "evosteer",
  "version": "0.1.0",
  "displayName": "EvoSteer",
  "description": "Evolutionary search over Kiro steering documents",
  "agents": ["agents/evosteer-agent.json"],
  "mcpServers": {
    "evosteer-tools": {
      "command": "{PYTHON}",
      "args": ["-m", "evosteer.mcp_server"],
      "env": {}
    }
  },
  "crons": [
    {
      "name": "evosteer-nightly-resume",
      "cron_expr": "0 2 * * *",
      "message": "Resume experiment nightly-demo if it has remaining generations; otherwise report status.",
      "agent": "evosteer-agent",
      "enabled": false
    }
  ],
  "ui": {
    "entry": "dashboard/dist/index.mjs",
    "pages": [{ "route": "/apps/evosteer", "label": "EvoSteer", "icon": "Dna" }]
  },
  "backend": {
    "hooks": { "routes": "evosteer.dashboard_routes:register_routes" }
  },
  "permissions": { "storage": false, "cron": true, "memory": "app-scoped", "network": false }
}
```

- `{PYTHON}` is substituted by the install command with the interpreter that has `evosteer` importable (Requirement 1.2); `mcpServers` entries are not path-checked by Crew, so this is the one manifest field the installer must template.
- `agents/evosteer-agent.json` declares `tools: ["evosteer-tools/*"]` plus Crew's built-in read-only file tool, and omits any shell/exec tool (Requirement 6.6).
- The install command (`evosteer crew-install`, a new Legacy_CLI-adjacent script, or `kirocrew app install <path>`) is idempotent: it copies the agent file with `shutil.copy` (overwrite-if-identical-or-newer) and upserts the single `mcpServers["evosteer-tools"]` entry by key, so running it twice leaves both the agents directory and the MCP registration unchanged on the second run (Requirement 1.4). Before doing so it reads the installed `evosteer.__version__` and compares it with `app.json["version"]`; a mismatch raises `SystemExit(1)` and prints both versions (Requirement 1.6).
- `FastMCP`'s stdio handshake answers `tools/list` as soon as the process is up, well under 5 seconds for a module import that does no network I/O (Requirement 1.5).

### 5. Dashboard page (`evosteer/dashboard_routes.py`, new; distinct from the existing standalone `evosteer.dashboard` HTTP app)

A Python route handler registered via `backend.hooks.routes`, returning JSON the `ui` bundle renders as a fitness-per-generation chart and a budget-usage bar, scoped to one Experiment via a query parameter. It reads `progress.jsonl` (via `evosteer.dashboard.reader.parsing.parse_jsonl_file`, reused as-is) and each `gen_NNN/generation.json` (via `parse_json_file`), and never writes. Any field normally present but absent from a record (e.g. a generation still running) renders as `"-"` in the response rather than `0` (Requirement 8.5) — this is a response-shaping rule in the route handler, not a change to `parsing.py`.

### 6. `evosteer/config.py` additions

`parse_config`/`config_from_dict` already accept a dict (`check_files=False` path) as well as a YAML file, which the `init` tool's inline-JSON input (Requirement 7.5) reuses directly: the tool passes a `dict` through `config_from_dict` when `config_json` is supplied, or `load_config` when `config_path` is supplied, and both route into the same `service.init_experiment`.

## Data Models

### Progress_Record (JSON Lines, one per line in `progress.jsonl`)

```json
{
  "experiment": "demo",
  "job_id": "job-7f3a...",
  "job_state": "running",
  "generation": 2,
  "target_generations": 6,
  "best_fitness": 0.81,
  "budget_used": 54,
  "budget_cap": 300,
  "timestamp": "2025-01-15T18:04:33Z"
}
```

Matches Requirement 8.1 fields exactly. Written with `util.append_jsonl(..., mask=True)` at the start and end of every generation (Requirement 8.2), using the existing append-only, mask-on-write helper.

### JobRecord (JSON object in `jobs.json`, one entry per job id, keyed by `job_id`)

```json
{
  "job-7f3a...": {
    "experiment": "demo",
    "action": "resume",
    "state": "running",
    "pid": 48213,
    "started_at": "2025-01-15T18:00:00Z",
    "last_progress_at": "2025-01-15T18:04:33Z",
    "reason": null
  }
}
```

### Tool result envelope (every Tool_Server response)

```json
{
  "status": "ok",
  "job_id": "job-7f3a...",
  "remaining_runs": 246,
  "warnings": ["local sandbox is not a security boundary"],
  "data": { "...": "tool-specific fields" }
}
```

On failure: `{"status": "error", "error": "...", "exit_code": 1|2|3}` (Requirement 2.7).

### Experiment on-disk layout (unchanged from Legacy_CLI, Requirement 4.1)

`config.json`, `pool.json`, `budget.json`, `cache.jsonl`, `gen_NNN/population.json`, `gen_NNN/generation.json`, `gen_NNN/_COMPLETE`, plus two Crew_App-only additions that Legacy_CLI ignores and never writes: `jobs.json`, `progress.jsonl`.

### Memory summary (saved via Crew's `kirocrew-core` learn-lesson tool, Requirement 10.1/10.3)

```json
{
  "kind": "evosteer_experiment_summary",
  "experiment": "demo",
  "best_genome_id": "g-...",
  "best_fitness": 0.81,
  "rule_ids": ["r1", "r7", "r12"]
}
```

```json
{
  "kind": "evosteer_heldout_summary",
  "experiment": "demo",
  "baseline_mean": 0.52,
  "hand_written_mean": 0.67,
  "best_mean": 0.81
}
```

These are agent-authored memory writes (the EvoSteer_Agent calls Crew's memory tool with these shapes in its prompt instructions); the Tool_Server itself does not call the memory API.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system-essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: Experiment name validation rejects the same inputs everywhere

For all strings that are empty, equal to `.` or `..`, or contain a character outside `[A-Za-z0-9._-]`, validating that string as an experiment name SHALL raise/return an error, identically whether checked by the Legacy_CLI's `_exp_dir`, the Tool_Server's name guard, or `service.py`'s shared validator, and the error SHALL name the invalid value.

**Validates: Requirements 2.4**

### Property 2: Tool schema violations are reported exhaustively

For all tool calls whose parameters violate more than one constraint of that tool's JSON Schema (e.g. a negative `max_runs` and an unknown extra field), the returned tool error SHALL list every violated constraint, not just the first one encountered.

**Validates: Requirements 2.5**

### Property 3: `init` is rejected without side effects when already initialized

For all Experiment names and Experiment_Config inputs, if `config.json` already exists for that Experiment, calling the `init` tool SHALL return a tool error and leave every existing file under that Experiment directory byte-identical to its state before the call.

**Validates: Requirements 2.6**

### Property 4: Starting a job is non-blocking and idempotent-against-duplicate-launch

For all Experiments with no currently running Evolution_Job, calling `run`, `resume`, or `eval-heldout` SHALL return a job id within 2 seconds without waiting for the job to finish; for all Experiments with a currently running Evolution_Job, calling any of these tools again SHALL be rejected with an error naming the identifier of the already-running job, and SHALL NOT start a second job.

**Validates: Requirements 3.1, 3.5**

### Property 5: Cancellation always reaches a terminal, budget-consistent stop

For all running Evolution_Jobs and all points at which `cancel_job` is called, the job SHALL eventually report state `cancelled`, no new Kiro run SHALL be launched after the cancellation is observed, and the Budget_Guard state persisted to `budget.json` after cancellation SHALL account for exactly the runs that were launched before cancellation (no undercount or overcount).

**Validates: Requirements 3.3, 3.4**

### Property 6: Interrupted jobs are marked failed on restart, never silently resumed as running

For all `jobs.json` records left in state `running` by a Tool_Server process that no longer exists (by pid liveness), the next Tool_Server startup SHALL set that record's state to `failed` with reason `interrupted`, and SHALL NOT report that job as `running` or `queued` afterward.

**Validates: Requirements 3.7**

### Property 7: A Progress_Record is written at the start and end of every generation

For all Evolution_Jobs that run N generations (successfully or up to a budget/cancellation stop), `progress.jsonl` SHALL contain at least 2*N' Progress_Record entries for that job, where N' is the number of generations that were started, with each generation represented by one record before its evaluation begins and one record after its `_COMPLETE` marker (or abort) is written.

**Validates: Requirements 3.6**

### Property 8: `resume` always continues from the first incomplete generation, from either interface

For all Experiment directories with some prefix of generations marked `_COMPLETE` and the rest absent, calling `resume` (via Legacy_CLI or the Tool_Server) SHALL begin execution at the lowest-numbered generation without a `_COMPLETE` marker, regardless of which interface created the Experiment or which interface calls `resume`.

**Validates: Requirements 4.3, 4.4, 4.5**

### Property 9: Dry-run determinism and cross-interface byte-identity

For all valid Experiment_Config objects and seeds, running a Dry_Run to generation N through the Tool_Server SHALL produce `gen_NNN/generation.json` files byte-identical to running the same config, seed, and generation count as a Dry_Run through the Legacy_CLI; and running the same Dry_Run twice (either interface) SHALL produce byte-identical `generation.json` content both times.

**Validates: Requirements 4.6, 11.4**

### Property 10: Budget exhaustion always yields a consistent, resumable stop

For all Evolution_Jobs whose Budget_Guard cap is reached mid-run, the job SHALL end in state `budget_exhausted`, the persisted `budget.json` SHALL report `used >= cap`, the response/record SHALL include the runs used and the configured cap, and the generation in progress at the moment of exhaustion SHALL have no `_COMPLETE` marker.

**Validates: Requirements 5.2**

### Property 11: `max_runs` below 1 is always rejected before any job starts

For all tool calls to `run`, `resume`, or `eval-heldout` that supply a `max_runs` value less than 1, the Tool_Server SHALL return a tool error stating the minimum, and SHALL NOT start an Evolution_Job or mutate any Experiment file.

**Validates: Requirements 5.4**

### Property 12: Remaining budget is reported correctly for every non-dry-run job start

For all non-Dry_Run Evolution_Job starts with a configured or overridden cap C and a persisted used-count U at start time, the tool's response SHALL report `remaining_runs = max(C - U, 0)`.

**Validates: Requirements 5.5**

### Property 13: Preflight failures always block the job and enumerate every failed check

For all combinations of a missing `KIRO_API_KEY`, an unresolvable or non-responding `kiro-cli` binary, and a failing isolation leak check, requesting a non-Dry_Run job SHALL NOT start that job, SHALL return exit code 3, and the result SHALL contain one line per failed check among exactly the checks that failed.

**Validates: Requirements 6.1, 6.2**

### Property 14: `KIRO_API_KEY` never appears unmasked in any Tool_Server output

For all tool results, Progress_Records, log lines, and error messages produced during a job that had `KIRO_API_KEY` set in its process environment, the literal value of `KIRO_API_KEY` SHALL NOT appear in that output; only the masked form SHALL appear.

**Validates: Requirements 6.3**

### Property 15: Local-sandbox warning appears whenever the config requests it

For all Experiment_Config objects whose isolation is non-Docker and whose runner trust flags include `--trust-all-tools`, every tool-call result that starts a job for that Experiment SHALL include the local-sandbox-is-not-a-security-boundary warning string.

**Validates: Requirements 6.5**

### Property 16: Experiment_Config round-trips through parse/print/parse

For all valid Experiment_Config objects, serializing to the `config.json` snapshot format and parsing that snapshot back SHALL produce a config equivalent to the one obtained by serializing the parsed result again (serialize → parse → serialize → parse idempotent from the second step on), and the `init` tool SHALL produce the same Experiment for an `experiment.yaml` path and the equivalent inline JSON object.

**Validates: Requirements 7.4, 7.5**

### Property 17: Invalid `experiment.yaml` always names the offending field

For all malformed `experiment.yaml` inputs (wrong type, out-of-range value, or missing required field), `Config_Parser` SHALL raise an error whose message names at least one specific offending field, never a generic failure with no field reference.

**Validates: Requirements 7.2**

### Property 18: Stall detection is a pure function of elapsed time since the last Progress_Record

For all Evolution_Jobs and all stall thresholds T, the job's status SHALL report `stalled: true` if and only if the time since its most recent Progress_Record exceeds T, for every value of elapsed time on both sides of that boundary.

**Validates: Requirements 9.4**

## Error Handling

- **Tool-level validation errors** (bad experiment name, schema violation, `max_runs < 1`, duplicate `init`, duplicate running job): raised as `mcp.server.fastmcp.exceptions.ToolError` (or returned as a `{"status": "error", ...}` payload per Requirement 2.7) before any file is touched. These never reach `service.py`.
- **Preflight failures**: `service.run_preflight_checks` returns the list of failure strings; the calling tool function returns `exit_code=3` and joins the list, one failure per line, matching Legacy_CLI's `CliError(..., EXIT_PREFLIGHT)` behavior exactly (same message format, so `tests/test_cli.py`'s existing assertions keep passing unchanged, Requirement 12.4).
- **Budget exhaustion during a background job**: `run_generations` raises `BudgetExceeded` internally (unchanged); `service.run_experiment`/`resume_experiment` catch it, persist `BudgetGuard`, and return `ServiceResult(ok=False, exit_code=2, ...)`. The `JobManager` thread wrapper turns that into `JobRecord.state = "budget_exhausted"` and stores the used/cap numbers for the status tool and the Progress_Record.
- **Generation aborted (`GenerationAborted`)**: mapped to `exit_code=1`, job state `failed`, reason taken from the exception message (masked).
- **Tool_Server crash / Gateway restart mid-job**: handled by `JobManager.recover_on_startup`, not by exception handling at call time — see Property 6.
- **Unexpected exceptions in a background job thread**: caught at the top of the thread target, logged (masked), and turned into `JobRecord.state = "failed", reason="internal_error: <type>: <masked message>"` so a bug in one job never leaves the Tool_Server process itself in a broken state for other Experiments.
- **Dashboard route errors** (corrupt JSON, partially written file due to a concurrent write): `evosteer.dashboard.reader.parsing.parse_json_file`/`parse_jsonl_file` already return a `JsonFileResult`/`JsonlResult` with warnings instead of raising; the route handler surfaces those as `"-"` values (Requirement 8.5) plus a `warnings` array in the response, never a 500.
- **Legacy_CLI unaffected**: because `cli.py`'s command functions become thin wrappers over `service.py`, every existing `CliError`/`ConfigError` → exit-code mapping in `main()` is preserved verbatim, so `tests/test_cli.py` requires no changes to its assertions (Requirement 12.4).

## Testing Strategy

**Property-based testing applies** to this feature: the service layer, job-state machine, progress recording, config round-trip, and masking are pure-ish functions/state machines with large input spaces (arbitrary Experiment_Config objects, arbitrary sequences of generations/cancellations/restarts, arbitrary strings for name validation). The project already depends on `hypothesis` (see `pyproject.toml`, `tests/strategies.py`, `tests/properties/`), so PBT continues to use Hypothesis, with each property test run at Hypothesis's default of 100+ examples (`@settings(max_examples=100)` where the default profile is not already ≥100).

Each property test is tagged in a comment immediately above the test function:

```python
# Feature: kiro-crew-application, Property 4: Starting a job is non-blocking and idempotent-against-duplicate-launch
@given(...)
@settings(max_examples=100)
def test_job_start_is_nonblocking_and_rejects_duplicate(...):
    ...
```

**Property test placement and strategy per property:**

- Properties 1, 2, 3, 11, 13, 14, 15, 16, 17: pure functions/data — generate random experiment-name strings, random malformed config dicts, random tool-parameter dicts, random `ExperimentConfig` objects (extending `tests/strategies.py`) using Hypothesis; no subprocess or real `kiro-cli` involved; `KiroRunner`/`DockerSandbox` are never constructed because every test runs `dry_run=True` or mocks preflight.
- Properties 4, 5, 6, 10, 18: the `JobManager` state machine — modeled with Hypothesis's stateful testing (`RuleBasedStateMachine`) driving random sequences of `start`, `cancel`, simulated-crash-and-restart, and fake generation completions against a `FakeClock`/`FakeBudgetGuard`, asserting the state-machine invariants hold after every sequence. This isolates the property from real evaluator timing and keeps iteration cost low per the PBT cost guidance.
- Properties 7, 8, 9: integration with the real (but `dry_run=True`) generation loop — `service.run_experiment`/`resume_experiment` against the existing `make_dry_runner`/`dry_run_scorer` fakes, generating random small `(population_size, generations, seed)` tuples; compared against Legacy_CLI output for the same inputs (subprocess or direct `cli.main` call) to assert byte-identity, reusing the pattern already in `tests/integration/test_dry_run_e2e.py`.
- Property 12: a short calculation, covered by a property test but cheap enough to also run as part of the Property 4/10 state-machine invariants rather than a separate harness.

**Unit and integration tests** (not property-based), focused on specific examples, edge cases, and integration points:

- `init`/`run`/`resume`/`report`/`eval_heldout` tool happy paths with one representative Experiment, asserting the returned JSON shape matches the documented envelope (Requirement 2.7) — example-based, since the shape doesn't vary meaningfully with input.
- MCP tool-listing responds within 5 seconds on Tool_Server startup (Requirement 1.5) — a smoke/integration test spawning the real `mcp_server.py` subprocess once and timing the `tools/list` handshake; not a property, since this tests process startup cost, not input-dependent logic.
- Install command idempotency (Requirement 1.4) and version-mismatch rejection (Requirement 1.6) — example-based integration tests against a temp Kiro agents directory, run twice and asserting identical resulting file content/mtime-independent hash.
- Dashboard route: one example with complete data, one with a missing field (asserting `"-"` not `0`, Requirement 8.5), one with a corrupt `generation.json` — example/edge-case tests reusing `evosteer.dashboard.reader` fixtures.
- Scheduled invocation behavior (Requirement 9.1–9.3): example-based agent-prompt-level tests (or documented manual verification, since these describe `EvoSteer_Agent` behavior under a Crew schedule, which is integration behavior against Crew itself, not unit-testable pure logic) — one example for "resume with nothing left to do", one for "status summary uses only the read-only tool".
- Memory save/search behavior (Requirement 10.1–10.3): integration tests against Crew's memory API are out of this package's unit-test scope; covered by documenting the exact JSON shapes (see Data Models) that the `EvoSteer_Agent` prompt must produce, verified by a smoke test that the prompt's few-shot example matches those shapes.
- `tests/test_cli.py` and all other existing Legacy_CLI tests: run unchanged after the `service.py` extraction, verifying Requirement 12.4 directly — no new test needed, this is a regression check on the existing suite.
