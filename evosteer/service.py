"""Shared service layer used by Legacy_CLI and the Tool_Server.

No function here reads `sys.argv`, writes to `sys.stdout`, or calls `sys.exit`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import report, run_lock
from .config import (
    SECRET_FIELD,
    ConfigError,
    EvalConfig,
    ExperimentConfig,
    build_hand_written_genome,
    config_from_dict,
    config_to_dict,
    load_config,
    load_snapshot,
    parse_config,
)
from .evaluate import (
    RESULTS_FILE,
    BudgetExceeded,
    Cancelled,
    BudgetGuard,
    EvalContext,
    GenerationAborted,
    JobResult,
    JsonlCache,
    aggregate,
    build_base_env,
    evaluate,
)
from .evolve import (
    breed,
    generation_rng,
    init_population,
    rank,
    select_elites,
    structural_mutate,
)
from .genome import (
    Genome,
    GenomeError,
    Rule,
    RulePool,
    baseline_genome,
    load_pool,
    load_population,
    save_population,
    validate_genome,
)
from .mutator import (
    MAX_FAILURE_MESSAGES,
    FailureSummary,
    LlmMutator,
    Mutator,
    summarize_failures,
)
from .runner import (
    FakeOutcome,
    FakeRunner,
    KiroRunner,
    LoginProbeResult,
    Runner,
    build_env,
    resolve_auth_mode,
    run_login_probe,
)
from .sandbox import (
    DockerSandbox,
    LocalSandbox,
    Sandbox,
    Workspace,
    copy_auth_data,
    preflight_leak_check,
)
from .scorer import ScoreResult, Status
from .tasks import Task, load_tasks
from .util import append_jsonl, atomic_write, mask_secret, sha256_hex

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_BUDGET = 2
EXIT_PREFLIGHT = 3

EXP_NAME_RE = re.compile(r"[A-Za-z0-9._-]+")


@dataclass(frozen=True)
class ServiceResult:
    """Outcome of a service call. `exit_code` has the same meaning as in Legacy_CLI."""

    ok: bool
    exit_code: int
    message: str
    data: Mapping[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- names


class InvalidExperimentName(ValueError):
    """Raised for an experiment name outside [A-Za-z0-9._-]+, equal to '.' / '..', or ending in '.'."""


def is_valid_experiment_name(name: str) -> bool:
    return (
        isinstance(name, str) and EXP_NAME_RE.fullmatch(name) is not None
        and name not in (".", "..")
        # Windows strips a trailing '.' from folder names, so "a." would be stored as "a".
        and not name.endswith(".")
    )


def validate_experiment_name(name: str) -> str:
    """Return `name` when valid; otherwise raise InvalidExperimentName naming the value."""
    if not is_valid_experiment_name(name):
        raise InvalidExperimentName(
            f"invalid experiment name {name!r}: use letters, digits, '.', '_' or '-', "
            "and don't end with '.'"
        )
    return name


# --------------------------------------------------------------------------- preflight


def check_kiro_cli(binary: str) -> str | None:
    """Return an error message when `binary` cannot be resolved or run with --version."""
    resolved = shutil.which(binary)
    if resolved is None:
        return f"kiro-cli not found: {binary!r} is not on PATH"
    try:
        p = subprocess.run(
            [resolved, "--version"], capture_output=True, stdin=subprocess.DEVNULL,
            timeout=30, check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return f"kiro-cli not runnable: {binary!r} --version failed ({e})"
    if p.returncode != 0:
        return f"kiro-cli not runnable: {binary!r} --version exited with code {p.returncode}"
    return None


def _probe_login(
    cfg: ExperimentConfig,
    home: Path | None,
    probe: Callable[[str, Mapping[str, str]], LoginProbeResult],
) -> LoginProbeResult:
    """Run the login probe once, in the same env a real run would use."""
    env = build_base_env("login", cfg.runner.env_passthrough, os.environ)
    if not cfg.isolation.isolate_home:
        return probe(cfg.runner.binary, env)
    fake_home = Path(tempfile.mkdtemp(prefix="evosteer-probe-home-"))
    try:
        copy_auth_data(fake_home, home if home is not None else Path.home())
        env["HOME"] = str(fake_home)
        env["USERPROFILE"] = str(fake_home)
        return probe(cfg.runner.binary, env)
    finally:
        shutil.rmtree(fake_home, ignore_errors=True)


def run_preflight_checks(
    cfg: ExperimentConfig,
    dry_run: bool,
    *,
    home: Path | None = None,
    kiro_cli_check: Callable[[str], str | None] | None = None,
    notes: list[str] | None = None,
    login_probe: Callable[[str, Mapping[str, str]], LoginProbeResult] | None = None,
) -> list[str]:
    """Run all preflight checks and return one string per failed check ([] means pass).

    The leak check always runs (except for the login+docker early return); the auth and
    kiro-cli checks are skipped in a dry run. Informational lines (isolation mode, auth,
    warnings) are appended to `notes` when given, so the caller decides where to show them.
    """
    check = kiro_cli_check or check_kiro_cli
    probe = login_probe or run_login_probe
    failures: list[str] = []
    if not dry_run:
        mode = resolve_auth_mode(cfg.runner.auth, os.environ)
        if notes is not None and cfg.runner.auth != "api_key":
            notes.append(f"AUTH: resolved mode is {mode}")
        if mode == "api_key":
            if not os.environ.get(SECRET_FIELD):
                failures.append(f"{SECRET_FIELD} is not set in the process environment")
            cli_err = check(cfg.runner.binary)
            if cli_err:
                failures.append(cli_err)
        else:
            if cfg.isolation.docker:
                failures.append(
                    "login auth is not supported with isolation.docker: "
                    "Docker supports only api_key"
                )
                return failures
            cli_err = check(cfg.runner.binary)
            if cli_err:
                failures.append(cli_err)
            else:
                result = _probe_login(cfg, home, probe)
                if result.ok:
                    if notes is not None:
                        notes.append(f"AUTH: logged in as provider {result.provider or 'unknown'}")
                else:
                    failures.append(
                        f"kiro-cli login check failed: {result.message}. "
                        "Run `kiro-cli login` and retry"
                    )
            if cfg.isolation.isolate_home and notes is not None:
                notes.append(
                    "AUTH: the isolated Fake_Home hides Global_Steering "
                    "(login auth with isolate_home on)"
                )
    for msg in preflight_leak_check(cfg.isolation, home):
        if msg.startswith("ERROR:"):
            failures.append(msg[len("ERROR:"):].strip())
        elif notes is not None:
            notes.append(msg)
    return failures


# --------------------------------------------------------------------------- orchestration

DEFAULT_RUNS_DIR = Path("runs")
MUTATOR_TAIL_CHARS = 2000
COMPLETE_MARKER = "_COMPLETE"


@dataclass(frozen=True)
class RunnerFactories:
    """Optional overrides for how runners are built. Legacy_CLI uses them so that tests can
    patch names in `cli`. Any field left None uses the service default."""

    kiro: Callable[[Any], Runner] | None = None
    dry: Callable[[], Runner] | None = None
    dry_mutator: Callable[[], Runner] | None = None

    def make_kiro(self, runner_cfg) -> Runner:
        return (self.kiro or KiroRunner)(runner_cfg)

    def make_dry(self) -> Runner:
        return (self.dry or make_dry_runner)()

    def make_dry_mutator(self) -> Runner:
        return (self.dry_mutator or make_dry_mutator_runner)()


_DEFAULT_FACTORIES = RunnerFactories()


class ServiceError(Exception):
    """A failure with a Legacy_CLI exit code. Public service functions turn it into a ServiceResult."""

    def __init__(self, message: str, exit_code: int = EXIT_ERROR):
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(frozen=True)
class GenerationEvent:
    """Passed to `on_generation` at the start and end of every generation.

    `phase` is "start" (before evaluation), "end" (after `_COMPLETE` is written) or
    "abort" (budget exhausted or generation aborted; no `_COMPLETE` for that generation).
    """

    phase: str
    generation: int
    target_generations: int
    best_fitness: float | None
    budget_used: int
    budget_cap: int


def _noop_event(_event: GenerationEvent) -> None:
    return None


def _never_cancel() -> bool:
    return False


PROGRESS_FILE = "progress.jsonl"


def utc_timestamp() -> str:
    """Current UTC time as ISO 8601, e.g. 2025-01-15T18:04:33Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def progress_record(
    event: GenerationEvent, experiment: str, job_id: str, job_state: str,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Progress_Record (Requirement 8.1) for one generation event."""
    return {
        "experiment": experiment,
        "job_id": job_id,
        "job_state": job_state,
        "generation": event.generation,
        "target_generations": event.target_generations,
        "best_fitness": event.best_fitness,
        "budget_used": event.budget_used,
        "budget_cap": event.budget_cap,
        "timestamp": timestamp or utc_timestamp(),
    }


def make_progress_writer(
    runs_dir: Path, experiment: str, job_id: str,
    job_state: str | Callable[[], str] = "running",
    clock: Callable[[], str] | None = None,
) -> Callable[[GenerationEvent], None]:
    """Return an `on_generation` callback that appends Progress_Records to
    `<runs_dir>/<experiment>/progress.jsonl` (secrets masked). `job_state` may be a callable
    so a job manager can supply the live state."""
    path = _exp_dir(Path(runs_dir), experiment) / PROGRESS_FILE

    def write(event: GenerationEvent) -> None:
        state = job_state() if callable(job_state) else job_state
        rec = progress_record(event, experiment, job_id, state, clock() if clock else None)
        append_jsonl(path, rec, mask=True)

    return write


@contextmanager
def _locked(exp_dir: Path, should_cancel: Callable[[], bool] | None):
    """Hold the experiment's run.lock; yield a should_cancel that also honours STOP_REQUESTED."""
    try:
        lock = run_lock.acquire(exp_dir)
    except run_lock.RunLockError as e:
        raise ServiceError(str(e)) from e

    def cancel() -> bool:
        return lock.stop_requested() or bool(should_cancel and should_cancel())

    try:
        yield cancel
    finally:
        lock.release()


def _fail(e: ServiceError | ConfigError) -> ServiceResult:
    return ServiceResult(False, e.exit_code, mask_secret(str(e)))


def _exp_dir(runs_dir: Path, exp: str) -> Path:
    try:
        validate_experiment_name(exp)
    except InvalidExperimentName as e:
        raise ServiceError(str(e)) from e
    return Path(runs_dir) / exp


def _pool_to_json(pool: RulePool) -> list[dict]:
    return [
        {"id": r.id, "text": r.text, "category": r.category, "origin": r.origin}
        for r in pool.rules.values()
    ]


def gen_dir_of(exp_dir: Path, gen: int) -> Path:
    return Path(exp_dir) / f"gen_{gen:03d}"


def load_base_pool(exp_dir: Path) -> RulePool:
    """Base pool from the pool.json snapshot written by init."""
    path = Path(exp_dir) / "pool.json"
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
        rules = [Rule(d["id"], d["text"], d["category"], d.get("origin", "pool")) for d in items]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ServiceError(f"cannot read pool snapshot {path}: {e}") from e
    return RulePool({r.id: r for r in rules})


def _local_trust_all_warning(cfg: ExperimentConfig) -> str | None:
    if cfg.isolation.docker:
        return None
    if any(f == "--trust-all-tools" for f in cfg.runner.trust_flags):
        return (
            "WARNING: running with LocalSandbox and --trust-all-tools; the local sandbox "
            "is not a security boundary. Use isolation.docker for filesystem isolation."
        )
    return None


def _preflight(
    cfg: ExperimentConfig, dry_run: bool,
    kiro_cli_check: Callable[[str], str | None] | None = None,
) -> list[str]:
    """Raise ServiceError(exit 3) on failed checks; return warning lines otherwise."""
    notes: list[str] = []
    failures = run_preflight_checks(cfg, dry_run, kiro_cli_check=kiro_cli_check, notes=notes)
    if failures:
        raise ServiceError(
            "preflight failed:\n" + "\n".join(f"  - {f}" for f in failures), EXIT_PREFLIGHT
        )
    warning = _local_trust_all_warning(cfg)
    return [*notes, *([warning] if warning else [])]


def _load_experiment(exp: str, runs_dir: Path) -> tuple[Path, ExperimentConfig]:
    exp_dir = _exp_dir(runs_dir, exp)
    if not (exp_dir / "config.json").is_file():
        raise ServiceError(f"experiment {exp!r} not found: {exp_dir / 'config.json'} does not exist")
    return exp_dir, load_snapshot(exp_dir / "config.json")


def experiment_mode(exp_dir: Path) -> str | None:
    """'dry', 'live' or None (unknown, e.g. an experiment made before the mode was recorded)."""
    return report.experiment_mode(exp_dir)


def _check_mode(exp: str, exp_dir: Path, dry_run: bool) -> None:
    """Refuse to mix dry (synthetic) and live results in one experiment. Writes nothing."""
    mode = experiment_mode(exp_dir)
    if mode == "live" and dry_run:
        raise ServiceError(
            f"experiment {exp!r} has live results; dry runs would mix synthetic scores into it. "
            "Init a new experiment for dry runs.")
    if mode == "dry" and not dry_run:
        raise ServiceError(
            f"experiment {exp!r} has dry-run (synthetic) results; a live run would build on fake "
            "scores. Init a new experiment for live runs.")


def _target_generations(cfg: ExperimentConfig, generations: int | None, max_runs: int | None) -> int:
    target = generations if generations is not None else cfg.generations
    if target < 1:
        raise ServiceError(f"--generations must be at least 1, got {target}")
    if max_runs is not None and max_runs < 1:
        raise ServiceError(f"--max-runs must be at least 1, got {max_runs}")
    return target


def highest_complete_gen(exp_dir: Path) -> int | None:
    best: int | None = None
    for d in Path(exp_dir).glob("gen_*"):
        m = re.fullmatch(r"gen_(\d+)", d.name)
        if m and d.is_dir() and (d / COMPLETE_MARKER).is_file():
            n = int(m.group(1))
            best = n if best is None else max(best, n)
    return best


# ---- init ----------------------------------------------------------------------------


def _init_experiment(exp: str, config: Path | Mapping[str, Any], runs_dir: Path,
                     base_dir: Path | None = None) -> ServiceResult:
    exp_dir = _exp_dir(runs_dir, exp)
    if (exp_dir / "config.json").exists():
        raise ServiceError(f"experiment {exp!r} already exists: {exp_dir / 'config.json'}")

    if isinstance(config, Mapping) and base_dir is not None:
        # An inline user config: relative paths resolve against base_dir, not the cwd, and
        # the files are checked the same way as for a config file.
        cfg = parse_config(dict(config), Path(base_dir), check_files=True)
    elif isinstance(config, Mapping):
        cfg = config_from_dict(dict(config))
    else:
        cfg = load_config(Path(config))  # raises ConfigError (exit 1, or 3 for KIRO_API_KEY)
    try:
        pool = load_pool(cfg.pool_path, cfg.limits)
        seeds = [build_hand_written_genome(cfg, pool)] if cfg.hand_written else []
        population = init_population(
            pool, generation_rng(cfg.seed, 0), cfg.population_size, cfg.limits, seeds
        )
    except GenomeError as e:
        raise ServiceError(str(e)) from e
    except ValueError as e:
        if isinstance(e, ConfigError):
            raise
        raise ServiceError(f"cannot build initial population: {e}") from e

    # Nothing is written above this line. config.json goes last, so an interrupted init
    # leaves no config.json and can be retried.
    exp_dir.mkdir(parents=True, exist_ok=True)
    atomic_write(exp_dir / "pool.json",
                 mask_secret(json.dumps(_pool_to_json(pool), indent=2, ensure_ascii=False)) + "\n")
    save_population(exp_dir, 0, population)
    atomic_write(exp_dir / "config.json",
                 mask_secret(json.dumps(config_to_dict(cfg), indent=2, ensure_ascii=False)) + "\n")
    return ServiceResult(
        True, EXIT_OK, f"initialized {exp_dir} with {len(population)} genomes in gen_000",
        {"exp_dir": str(exp_dir), "population_size": len(population)},
    )


def init_experiment(exp: str, config: Path | Mapping[str, Any], runs_dir: Path = DEFAULT_RUNS_DIR,
                    *, base_dir: Path | None = None) -> ServiceResult:
    """Create an experiment directory from a config file path or an inline config dict.

    `base_dir` applies to inline dicts only: relative paths resolve against it and the
    files are validated. Without it an inline dict resolves against the current directory.
    """
    try:
        return _init_experiment(exp, config, runs_dir, base_dir)
    except (ServiceError, ConfigError) as e:
        return _fail(e)


# ---- dry run -------------------------------------------------------------------------


def dry_run_score(steering_md: str, task_id: str) -> float:
    """Pure function of rendered steering and task id; hash-derived value in [0, 1]."""
    h = int(sha256_hex(f"{task_id}\0{steering_md}")[:16], 16)
    return (h % 101) / 100.0


def dry_run_scorer(ws: Workspace, task: Task, sandbox: Sandbox) -> ScoreResult:
    path = ws.root / ".kiro" / "steering" / "evolved.md"
    try:
        steering = path.read_text(encoding="utf-8")
    except OSError as e:
        return ScoreResult(Status.HARNESS_ERROR, 0, 0, 0, 0, None, f"dry_run_no_steering: {e}", ())
    passed = round(dry_run_score(steering, task.id) * 100)
    return ScoreResult(Status.OK, passed, 100 - passed, 0, 100, passed / 100.0, "", ())


def make_dry_runner() -> FakeRunner:
    def script(workdir: Path, prompt: str, agent: str) -> FakeOutcome:
        return FakeOutcome(stdout=f"[dry-run] agent={agent}\n", code=0)

    return FakeRunner(script)


_PROMPT_RULE_ID_RE = re.compile(r"^- id: (\S+)$", re.MULTILINE)


def make_dry_mutator_runner() -> FakeRunner:
    """Fake mutator agent: keeps the first parent rule and adds one prompt-hashed rule.

    Output is a pure function of the prompt, so dry runs stay deterministic.
    """

    def script(workdir: Path, prompt: str, agent: str) -> FakeOutcome:
        rules: list[dict] = []
        ids = _PROMPT_RULE_ID_RE.findall(prompt)
        if ids:
            rules.append({"text": "kept", "keep_id": ids[0]})
        rules.append({"text": f"Dry-run rule {sha256_hex(prompt)[:8]}", "keep_id": None})
        payload = {"rules": rules, "rationale": "dry-run deterministic mutation"}
        return FakeOutcome(stdout=json.dumps(payload) + "\n", code=0)

    return FakeRunner(script)


def _read_gen_results(gdir: Path) -> list[JobResult]:
    """JobResults of one generation from results.jsonl (extra keys ignored, last record per job wins)."""
    path = gdir / RESULTS_FILE
    by_digest: dict[str, JobResult] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            res = JobResult.from_dict(json.loads(line))
        except (ValueError, KeyError, TypeError):
            continue
        by_digest[res.key.digest()] = res
    return list(by_digest.values())


def build_failures(gdir: Path, tail_chars: int = MUTATOR_TAIL_CHARS) -> dict[str, list[FailureSummary]]:
    """Failure summaries per parent genome_id for one evaluated generation."""
    grouped: dict[str, list[JobResult]] = {}
    for r in _read_gen_results(gdir):
        grouped.setdefault(r.key.genome_id, []).append(r)
    return {
        gid: summarize_failures(rs, MAX_FAILURE_MESSAGES, tail_chars, gdir)
        for gid, rs in sorted(grouped.items())
    }


# ---- generation loop -----------------------------------------------------------------


def _pool_additions(pool: RulePool, base: RulePool) -> list[Rule]:
    return [r for rid, r in pool.rules.items() if rid not in base.rules]


def _outcome_to_json(o) -> dict:
    return {
        "genome_id": o.genome.genome_id,
        "source": o.source,
        "reason": o.reason,
        "new_rule_ids": [r.id for r in o.new_rules],
    }


def _distinct(pop: Sequence[Genome]) -> list[Genome]:
    seen: set[str] = set()
    out: list[Genome] = []
    for g in pop:
        if g.genome_id not in seen:
            seen.add(g.genome_id)
            out.append(g)
    return out


def fill_population(
    elites: Sequence[Genome], children: Sequence[Genome], pool: RulePool, rng, cfg: ExperimentConfig,
    next_gen: int,
) -> list[Genome]:
    """Elites first, then children; dedupe by genome_id; top up with distinct valid structural mutants."""
    size = cfg.population_size
    pop: list[Genome] = []
    seen: set[str] = set()
    for g in [*elites, *children]:
        if g.genome_id in seen or validate_genome(g, pool, cfg.limits):
            continue
        seen.add(g.genome_id)
        pop.append(g)
    pop = pop[:size]
    attempts = 0
    max_attempts = 200 * max(size, 1)
    while len(pop) < size:
        if not pop or attempts >= max_attempts:
            raise ServiceError(
                f"cannot build {size} distinct valid genomes for generation {next_gen} "
                f"(got {len(pop)})"
            )
        attempts += 1
        parent = pop[rng.randrange(len(pop))]
        m = structural_mutate(parent, pool, rng, cfg.limits)
        if m.genome_id in seen or validate_genome(m, pool, cfg.limits):
            continue
        seen.add(m.genome_id)
        pop.append(m)
    return pop


def run_generations(
    exp_dir: Path,
    cfg: ExperimentConfig,
    start_gen: int,
    target_gen: int,
    *,
    dry_run: bool = False,
    max_runs: int | None = None,
    runner: Runner | None = None,
    sandbox: Sandbox | None = None,
    mutator: Mutator | None = None,
    sleep=None,
    on_generation: Callable[[GenerationEvent], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    runner_factory: RunnerFactories | None = None,
) -> list[Genome]:
    """Run generations start_gen .. target_gen-1 and return the latest population.

    On normal completion that is the population of generation `target_gen`. When
    `should_cancel()` returns True the loop stops at the generation boundary, after that
    generation's `_COMPLETE` marker is written and Budget_Guard state is saved, and returns the
    population of the next generation to run.

    Raises ServiceError(exit 2) when the evaluator exhausts the budget (state persisted, no
    _COMPLETE for that generation) and ServiceError(exit 1) for other failures.
    """
    on_generation = on_generation or _noop_event
    cancel_signal = should_cancel  # None when the caller cannot cancel
    should_cancel = should_cancel or _never_cancel
    factories = runner_factory or _DEFAULT_FACTORIES
    exp_dir = Path(exp_dir)
    base_pool = load_base_pool(exp_dir)
    cap = max_runs if max_runs is not None else cfg.budget_max_runs
    budget = BudgetGuard.load(exp_dir / "budget.json", cap, cfg.budget_max_credits)
    budget.dry_run = bool(dry_run)
    cache = JsonlCache(exp_dir / "cache.jsonl")
    try:
        tasks = load_tasks(cfg.tasks_dir, "train")
    except Exception as e:  # noqa: BLE001
        raise ServiceError(f"cannot load tasks from {cfg.tasks_dir}: {e}") from e
    if not tasks:
        raise ServiceError("no train task available")
    if runner is None:
        runner = factories.make_dry() if dry_run else factories.make_kiro(cfg.runner)
    mutator_runner: Runner = factories.make_dry_mutator() if dry_run else runner
    if sandbox is None:
        sandbox = DockerSandbox(cfg.isolation) if cfg.isolation.docker else LocalSandbox(cfg.isolation)

    try:
        pop, pool = load_population(exp_dir, start_gen, base_pool)
    except GenomeError as e:
        raise ServiceError(str(e)) from e

    auth_kwargs = {} if dry_run else {"auth_mode": resolve_auth_mode(cfg.runner.auth, os.environ)}
    ctx = EvalContext(
        pool=pool, sandbox=sandbox, runner=runner, cache=cache, budget=budget,
        gen_dir=gen_dir_of(exp_dir, start_gen), evaluated_agent=cfg.evaluated_agent,
        max_retries=cfg.eval.max_retries, backoff_s=cfg.eval.backoff_s,
        env_passthrough=tuple(cfg.runner.env_passthrough), **auth_kwargs,
    )
    if dry_run:
        ctx.scorer = dry_run_scorer
    if sleep is not None:
        ctx.sleep = sleep
    ctx.cancel = cancel_signal

    def event(phase: str, gen: int, best: float | None = None) -> GenerationEvent:
        return GenerationEvent(phase, gen, target_gen, best, budget.used, budget.max_runs)

    for gen in range(start_gen, target_gen):
        gdir = gen_dir_of(exp_dir, gen)
        gdir.mkdir(parents=True, exist_ok=True)
        ctx.pool = pool
        ctx.gen_dir = gdir
        rng = generation_rng(cfg.seed, gen)
        on_generation(event("start", gen))
        try:
            scores = evaluate(pop, tasks, cfg.eval, ctx=ctx)
        except Cancelled:
            # Finished jobs stay in cache.jsonl; no generation.json or _COMPLETE, so resume reruns it.
            budget.save()
            on_generation(event("abort", gen))
            return pop
        except BudgetExceeded as e:
            budget.save()
            on_generation(event("abort", gen))
            raise ServiceError(
                f"budget exhausted during generation {gen}: used {budget.used} of "
                f"max_runs {budget.max_runs} ({e}). State saved; generation {gen} is not complete. "
                f"Raise the cap and continue with: evosteer resume {exp_dir.name} --max-runs <N>",
                EXIT_BUDGET,
            ) from e
        except GenerationAborted as e:
            budget.save()
            on_generation(event("abort", gen))
            if e.reason == "auth_failed" and auth_kwargs.get("auth_mode") == "login":
                # Completed generations and their _COMPLETE markers stay; generation `gen` has
                # no marker, so the run is interrupted and `resume` restarts from it.
                raise ServiceError(
                    f"authentication failed during generation {gen}: kiro-cli is not logged in "
                    f"or the session expired. Completed generations are kept and generation "
                    f"{gen} is not complete. Run `kiro-cli login`, then continue with: "
                    f"evosteer resume {exp_dir.name}"
                ) from e
            raise ServiceError(f"generation {gen}: {e}") from e

        elites = select_elites(pop, scores, cfg.elite_k, pool)
        gen_mutator = mutator
        failures = None
        if cfg.p_llm > 0:
            failures = build_failures(gdir, 0 if dry_run else MUTATOR_TAIL_CHARS)
            if gen_mutator is None:
                gen_mutator = LlmMutator(
                    mutator_runner, budget, cfg.limits, cfg.mutator_agent, gdir,
                    env_passthrough=tuple(cfg.runner.env_passthrough), cancel=cancel_signal,
                    **auth_kwargs,
                )
        else:
            gen_mutator = None
        children, new_pool, outcomes = breed(
            elites, scores, rng, cfg.population_size - len(elites), pool, cfg.limits,
            gen_mutator, cfg.p_llm, cfg.p_crossover, cfg.tournament_size, failures=failures,
        )
        if cancel_signal is not None and cancel_signal():
            # A cancelled mutator run falls back silently; do not complete this generation.
            budget.save()
            on_generation(event("abort", gen))
            return pop
        next_pop = fill_population(elites, children, new_pool, rng, cfg, gen + 1)

        ranking = [g.genome_id for g in rank(_distinct(pop), scores, pool)]
        summary = {
            "generation": gen,
            "fitness": {gid: scores[gid].to_dict() for gid in ranking if gid in scores},
            "ranking": ranking,
            "best_genome_id": ranking[0] if ranking else None,
            "elite_ids": [g.genome_id for g in elites],
            "mutator_outcomes": [_outcome_to_json(o) for o in outcomes],
            "budget_used": budget.used,
            "dry_run": bool(dry_run),
        }
        atomic_write(gdir / "generation.json",
                     mask_secret(json.dumps(summary, sort_keys=True, indent=2, ensure_ascii=False)) + "\n")
        save_population(exp_dir, gen + 1, next_pop, _pool_additions(new_pool, base_pool))
        atomic_write(gdir / COMPLETE_MARKER, "complete\n")  # last file for this generation
        pool, pop = new_pool, next_pop

        best_id = summary["best_genome_id"]
        best_mean = scores[best_id].mean if best_id in scores else None
        on_generation(event("end", gen, best_mean))
        if should_cancel():  # once per generation boundary, after _COMPLETE
            budget.save()
            break
    return pop


# ---- run / resume --------------------------------------------------------------------


def _run_loop(
    exp_dir: Path, cfg: ExperimentConfig, start_gen: int, target: int, *, dry_run: bool,
    max_runs: int | None, on_generation, should_cancel, warnings: list[str],
    runner_factory=None,
) -> ServiceResult:
    cancel = should_cancel or _never_cancel
    tripped = False

    def watched() -> bool:
        nonlocal tripped
        if cancel():
            tripped = True
        return tripped

    run_generations(
        exp_dir, cfg, start_gen, target, dry_run=dry_run, max_runs=max_runs,
        on_generation=on_generation, should_cancel=watched, runner_factory=runner_factory,
    )
    highest = highest_complete_gen(exp_dir)
    done = 0 if highest is None else highest + 1
    cancelled = tripped and done < target
    data = {"exp_dir": str(exp_dir), "generations_completed": done, "cancelled": cancelled,
            "warnings": warnings}
    if cancelled:
        return ServiceResult(
            True, EXIT_OK, (f"cancelled after generation {done - 1} in {exp_dir}" if done else
             f"cancelled before any generation completed in {exp_dir}"), data
        )
    if start_gen == 0:
        msg = f"completed {target} generation(s) in {exp_dir}"
    else:
        msg = f"completed generations {start_gen}..{target - 1} in {exp_dir}"
    return ServiceResult(True, EXIT_OK, msg, data)


def run_experiment(
    exp: str, *, generations: int | None = None, dry_run: bool = False, max_runs: int | None = None,
    runs_dir: Path = DEFAULT_RUNS_DIR,
    on_generation: Callable[[GenerationEvent], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    runner_factory: RunnerFactories | None = None,
    kiro_cli_check: Callable[[str], str | None] | None = None,
) -> ServiceResult:
    """Run generations from 0. Exit codes: 0 ok, 1 error, 2 budget exhausted, 3 preflight."""
    try:
        exp_dir, cfg = _load_experiment(exp, runs_dir)
        target = _target_generations(cfg, generations, max_runs)
        _check_mode(exp, exp_dir, dry_run)
        with _locked(exp_dir, should_cancel) as cancel:
            _check_mode(exp, exp_dir, dry_run)
            warnings = _preflight(cfg, dry_run, kiro_cli_check)
            return _run_loop(exp_dir, cfg, 0, target, dry_run=dry_run, max_runs=max_runs,
                             on_generation=on_generation, should_cancel=cancel,
                             warnings=warnings, runner_factory=runner_factory)
    except (ServiceError, ConfigError) as e:
        return _fail(e)


def resume_experiment(
    exp: str, *, generations: int | None = None, max_runs: int | None = None,
    dry_run: bool = False, runs_dir: Path = DEFAULT_RUNS_DIR,
    on_generation: Callable[[GenerationEvent], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    runner_factory: RunnerFactories | None = None,
    kiro_cli_check: Callable[[str], str | None] | None = None,
) -> ServiceResult:
    """Continue after the highest completed generation."""
    try:
        exp_dir, cfg = _load_experiment(exp, runs_dir)
        target = _target_generations(cfg, generations, max_runs)
        _check_mode(exp, exp_dir, dry_run)
        with _locked(exp_dir, should_cancel) as cancel:
            _check_mode(exp, exp_dir, dry_run)
            return _resume_locked(exp, exp_dir, cfg, target, generations, max_runs, dry_run,
                                  on_generation, cancel, runner_factory, kiro_cli_check)
    except (ServiceError, ConfigError) as e:
        return _fail(e)


def _resume_locked(exp, exp_dir, cfg, target, generations, max_runs, dry_run,
                   on_generation, should_cancel, runner_factory, kiro_cli_check) -> ServiceResult:
    highest = highest_complete_gen(exp_dir)
    start_gen = 0 if highest is None else highest + 1
    if start_gen >= target:
        return ServiceResult(
            True, EXIT_OK,
            f"nothing to do: generations up to {target} are already complete in {exp_dir}",
            {"exp_dir": str(exp_dir), "generations_completed": start_gen,
             "cancelled": False, "warnings": []},
        )
    pop_path = gen_dir_of(exp_dir, start_gen) / "population.json"
    if not pop_path.is_file():
        raise ServiceError(f"missing starting population: {pop_path} does not exist")

    cap = max_runs if max_runs is not None else cfg.budget_max_runs
    used = BudgetGuard.load(exp_dir / "budget.json", cap, cfg.budget_max_credits).used
    if used >= cap:
        raise ServiceError(
            f"budget exhausted: used {used} of max_runs {cap}. "
            f"Raise the cap with: evosteer resume {exp} --max-runs <N>",
            EXIT_BUDGET,
        )
    warnings = _preflight(cfg, dry_run, kiro_cli_check)
    return _run_loop(exp_dir, cfg, start_gen, target, dry_run=dry_run, max_runs=cap,
                     on_generation=on_generation, should_cancel=should_cancel,
                     warnings=warnings, runner_factory=runner_factory)


# ---- report / status -----------------------------------------------------------------


def report_experiment(exp: str, runs_dir: Path = DEFAULT_RUNS_DIR) -> ServiceResult:
    try:
        exp_dir, _cfg = _load_experiment(exp, runs_dir)
        try:
            out_dir = report.write_report(exp_dir)
        except report.ReportError as e:
            raise ServiceError(str(e)) from e
        return ServiceResult(True, EXIT_OK, f"report written to {out_dir}",
                             {"report_dir": str(out_dir)})
    except (ServiceError, ConfigError) as e:
        return _fail(e)


def experiment_status(exp: str, runs_dir: Path = DEFAULT_RUNS_DIR) -> ServiceResult:
    """Read-only: completed generation count, best fitness, budget used and cap."""
    try:
        exp_dir, cfg = _load_experiment(exp, runs_dir)
        highest = highest_complete_gen(exp_dir)
        best_fitness: float | None = None
        best_genome_id: str | None = None
        mode = experiment_mode(exp_dir)
        if highest is not None:
            try:
                summary = json.loads(
                    (gen_dir_of(exp_dir, highest) / "generation.json").read_text(encoding="utf-8")
                )
                best_genome_id = summary.get("best_genome_id")
                if best_genome_id is not None:
                    best_fitness = summary.get("fitness", {}).get(best_genome_id, {}).get("mean")
            except (OSError, ValueError, AttributeError):
                pass
        budget_path = exp_dir / "budget.json"
        used = 0
        try:
            used = int(json.loads(budget_path.read_text(encoding="utf-8")).get("used", 0))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        completed = 0 if highest is None else highest + 1
        data = {
            "experiment": exp,
            "generations_completed": completed,
            "target_generations": cfg.generations,
            "best_fitness": best_fitness,
            "best_genome_id": best_genome_id,
            "budget_used": used,
            "budget_cap": cfg.budget_max_runs,
            "remaining_runs": max(cfg.budget_max_runs - used, 0),
            "dry_run": None if mode is None else mode == "dry",
        }
        return ServiceResult(
            True, EXIT_OK,
            f"{completed} generation(s) complete; budget {used}/{cfg.budget_max_runs}", data,
        )
    except (ServiceError, ConfigError) as e:
        return _fail(e)


# ---- eval-heldout --------------------------------------------------------------------


def _heldout_rows(
    labeled: Sequence[tuple[str, Genome]], results: Sequence[JobResult]
) -> list[dict]:
    by_genome: dict[str, list[JobResult]] = {}
    for r in results:
        by_genome.setdefault(r.key.genome_id, []).append(r)
    rows: list[dict] = []
    for label, g in labeled:
        rs = by_genome.get(g.genome_id, [])
        fit = aggregate(rs)
        per_task: dict[str, list[float]] = {}
        for r in rs:
            if r.status == Status.OK and r.score is not None:
                per_task.setdefault(r.key.task_id, []).append(r.score)
        rows.append({
            "label": label,
            "genome_id": g.genome_id,
            "mean": fit.mean,
            "std": fit.std,
            "n": fit.n,
            "per_task": {
                t: {"mean": sum(v) / len(v), "n": len(v)} for t, v in sorted(per_task.items())
            },
        })
    return rows


def _eval_heldout(
    exp: str, repeats: int | None, dry_run: bool, runs_dir: Path,
    should_cancel: Callable[[], bool] | None,
    runner_factory: RunnerFactories | None = None,
    kiro_cli_check: Callable[[str], str | None] | None = None,
) -> ServiceResult:
    exp_dir, cfg = _load_experiment(exp, runs_dir)
    n_rep = repeats if repeats is not None else cfg.heldout_repeats
    if n_rep < 1:
        raise ServiceError(f"--repeats must be at least 1, got {n_rep}")
    try:
        best, pool, best_gen = report.best_genome(exp_dir)
    except report.ReportError as e:
        raise ServiceError(str(e)) from e
    try:
        tasks = load_tasks(cfg.tasks_dir, "heldout")
    except Exception as e:  # noqa: BLE001
        raise ServiceError(f"cannot load tasks from {cfg.tasks_dir}: {e}") from e
    if not tasks:
        raise ServiceError("no held-out task available (no task with split 'heldout')")

    # Context pool: union of the grown pool and the base pool, so every labeled genome renders.
    base_pool = load_base_pool(exp_dir)
    pool = RulePool({**base_pool.rules, **pool.rules})
    labeled: list[tuple[str, Genome]] = [("baseline", baseline_genome())]
    if cfg.hand_written:
        try:
            labeled.append(("hand_written", build_hand_written_genome(cfg, pool)))
        except ConfigError as e:
            raise ServiceError(str(e)) from e
    labeled.append(("best", best))

    warnings = _preflight(cfg, dry_run, kiro_cli_check)

    if (should_cancel or _never_cancel)():
        return ServiceResult(True, EXIT_OK, "cancelled before held-out evaluation started",
                             {"cancelled": True, "warnings": warnings})

    hdir = exp_dir / "heldout"
    hdir.mkdir(parents=True, exist_ok=True)
    budget = BudgetGuard.load(exp_dir / "budget.json", cfg.budget_max_runs, cfg.budget_max_credits)
    budget.dry_run = bool(dry_run)
    cache = JsonlCache(exp_dir / "cache.jsonl")
    runner: Runner = (runner_factory or _DEFAULT_FACTORIES).make_dry() if dry_run else (runner_factory or _DEFAULT_FACTORIES).make_kiro(cfg.runner)
    sandbox: Sandbox = (
        DockerSandbox(cfg.isolation) if cfg.isolation.docker else LocalSandbox(cfg.isolation)
    )
    auth_kwargs = {} if dry_run else {"auth_mode": resolve_auth_mode(cfg.runner.auth, os.environ)}
    ctx = EvalContext(
        pool=pool, sandbox=sandbox, runner=runner, cache=cache, budget=budget, gen_dir=hdir,
        evaluated_agent=cfg.evaluated_agent, max_retries=cfg.eval.max_retries,
        backoff_s=cfg.eval.backoff_s, env_passthrough=tuple(cfg.runner.env_passthrough),
        **auth_kwargs,
    )
    if dry_run:
        ctx.scorer = dry_run_scorer
    eval_cfg = EvalConfig(
        workers=cfg.eval.workers, repeats=n_rep, max_retries=cfg.eval.max_retries,
        backoff_s=cfg.eval.backoff_s, racing=False, elite_k=cfg.eval.elite_k,
    )
    try:
        evaluate([g for _, g in labeled], tasks, eval_cfg, ctx=ctx)
    except BudgetExceeded as e:
        budget.save()
        raise ServiceError(
            f"budget exhausted during held-out evaluation: used {budget.used} of max_runs "
            f"{budget.max_runs} ({e}). State saved; raise the cap and rerun eval-heldout.",
            EXIT_BUDGET,
        ) from e
    except GenerationAborted as e:
        budget.save()
        raise ServiceError(f"held-out evaluation: {e}") from e
    budget.save()

    # Per-job results of this invocation (results.jsonl is append-only across invocations).
    genome_ids = {g.genome_id for _, g in labeled}
    task_ids = {t.id for t in tasks}
    cached_flag: dict[str, bool] = {}
    try:
        for line in (hdir / RESULTS_FILE).read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    rec = json.loads(line)
                    cached_flag[rec["digest"]] = bool(rec.get("cached", False))
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        pass
    results = [
        r for r in _read_gen_results(hdir)
        if r.key.genome_id in genome_ids and r.key.task_id in task_ids and r.key.repeat < n_rep
        and r.key.runner_fp == runner.fingerprint
    ]
    results.sort(key=lambda r: (r.key.task_id, r.key.repeat))
    lines = []
    for label, g in labeled:
        for r in results:
            if r.key.genome_id != g.genome_id:
                continue
            lines.append(json.dumps({
                "label": label, "genome_id": g.genome_id, "task_id": r.key.task_id,
                "repeat": r.key.repeat,
                "status": r.status.value if hasattr(r.status, "value") else str(r.status),
                "score": r.score, "cached": cached_flag.get(r.key.digest(), False),
            }, sort_keys=True, ensure_ascii=False))
    atomic_write(hdir / "results.jsonl", mask_secret("\n".join(lines) + ("\n" if lines else "")))
    summary = {"repeats": n_rep, "dry_run": bool(dry_run), "rows": _heldout_rows(labeled, results)}
    atomic_write(hdir / "summary.json",
                 mask_secret(json.dumps(summary, sort_keys=True, indent=2, ensure_ascii=False)) + "\n")
    return ServiceResult(
        True, EXIT_OK, f"held-out evaluation of generation {best_gen} best written to {hdir}",
        {"heldout_dir": str(hdir), "best_generation": best_gen, "cancelled": False,
         "warnings": warnings},
    )


def eval_heldout(
    exp: str, *, repeats: int | None = None, dry_run: bool = False,
    runs_dir: Path = DEFAULT_RUNS_DIR, should_cancel: Callable[[], bool] | None = None,
    runner_factory: RunnerFactories | None = None,
    kiro_cli_check: Callable[[str], str | None] | None = None,
) -> ServiceResult:
    """Evaluate baseline, hand-written and best genomes on held-out tasks.

    `should_cancel` is checked once, before any run is launched, because the evaluation is a
    single pass with no generation boundary.
    """
    try:
        exp_dir = _exp_dir(runs_dir, exp)
        if not (exp_dir / "config.json").is_file():
            raise ServiceError(
                f"experiment {exp!r} not found: {exp_dir / 'config.json'} does not exist")
        _check_mode(exp, exp_dir, dry_run)
        with _locked(exp_dir, should_cancel) as cancel:
            _check_mode(exp, exp_dir, dry_run)
            return _eval_heldout(exp, repeats, dry_run, runs_dir, cancel,
                                 runner_factory, kiro_cli_check)
    except (ServiceError, ConfigError) as e:
        return _fail(e)
