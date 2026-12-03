"""Tool_Server: MCP server over stdio exposing EvoSteer operations (shared guards).

KIRO_API_KEY is read only from the process environment and is never a tool parameter.
Every result is passed through `mask_secret` before it is returned.
"""
from __future__ import annotations

import asyncio
import functools
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Annotated, Any, Optional

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from . import service
from .config import check_runner_binary
from .jobs import JOBS_FILE, TERMINAL_STATES, JobError, JobManager, JobTarget
from .util import SECRET_ENV_VAR, install_log_masking, mask_secret

logger = logging.getLogger("evosteer.mcp_server")

mcp = FastMCP("evosteer-tools")

JOB_MANAGER = JobManager()


def get_api_key() -> str | None:
    """The only place the API key is read: the environment, never a tool argument."""
    return os.environ.get(SECRET_ENV_VAR)


def _mask(value: Any) -> Any:
    if isinstance(value, str):
        return mask_secret(value)
    if isinstance(value, dict):
        return {_mask(k): _mask(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_mask(v) for v in value]
    return value


def envelope(
    status: str,
    *,
    error: str | None = None,
    exit_code: int = service.EXIT_OK,
    warnings: list[str] | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Uniform, secret-masked tool result: status, error, exit_code, warnings, data."""
    return _mask({
        "status": status,
        "error": error,
        "exit_code": exit_code,
        "warnings": list(warnings or []),
        "data": dict(data or {}),
    })


def error_envelope(message: str, exit_code: int = service.EXIT_ERROR) -> dict[str, Any]:
    return envelope("error", error=message, exit_code=exit_code)


def guard_name(name: str) -> dict[str, Any] | None:
    """Return an error envelope when the experiment name is invalid, else None."""
    if service.is_valid_experiment_name(name):
        return None
    return error_envelope(
        f"invalid experiment name {name!r}: must match [A-Za-z0-9._-]+, not be '.' or '..', "
        "and not end with '.'"
    )


def result_envelope(result: service.ServiceResult) -> dict[str, Any]:
    """Convert a ServiceResult into the response envelope."""
    data = dict(result.data)
    warnings = data.pop("warnings", None) or []
    if result.ok:
        return envelope("ok", exit_code=result.exit_code, warnings=list(warnings), data=data)
    return envelope("error", error=result.message, exit_code=result.exit_code,
                    warnings=list(warnings), data=data)


ExperimentName = Annotated[
    str, Field(description="experiment name, [A-Za-z0-9._-]+, not ending in '.'")
]
RunsDir = Annotated[
    Optional[str],
    Field(description=(
        "directory holding experiment directories (default: $EVOSTEER_RUNS_DIR, else "
        "<project>/runs); relative paths resolve against the project root, not the cwd"
    )),
]

# Crew starts the server in a per-task working directory, so cwd-relative paths scatter
# experiments across task folders. Every path a tool takes is anchored here instead.
RUNS_DIR_ENV = "EVOSTEER_RUNS_DIR"
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _anchored(path: str | Path) -> Path:
    """Absolute form of `path`; relative paths resolve against PROJECT_ROOT."""
    p = Path(path).expanduser()
    return (p if p.is_absolute() else PROJECT_ROOT / p).resolve()


def default_runs_dir() -> Path:
    """$EVOSTEER_RUNS_DIR when set and non-empty, else <PROJECT_ROOT>/runs. Always absolute."""
    env = os.environ.get(RUNS_DIR_ENV, "").strip()
    return _anchored(env) if env else (PROJECT_ROOT / "runs").resolve()


RUNS_DIRS_ENV = "EVOSTEER_RUNS_DIRS"
ALLOW_ANY_BINARY_ENV = "EVOSTEER_ALLOW_ANY_BINARY"
MAX_RUNS_CEILING_ENV = "EVOSTEER_MAX_RUNS_CEILING"
MAX_RUNS_CEILING_DEFAULT = 1000
class ToolInputError(ValueError):
    """A tool argument was rejected before anything ran or was written."""
def _allowed_runs_roots() -> list[Path]:
    roots = [default_runs_dir()]
    for item in os.environ.get(RUNS_DIRS_ENV, "").split(os.pathsep):
        if item.strip():
            roots.append(_anchored(item.strip()))
    return roots
def _runs_dir(runs_dir: str | None) -> Path:
    """Resolved runs directory; an explicit one must sit inside an allowed root."""
    if not runs_dir:
        return default_runs_dir()
    p = _anchored(runs_dir)
    for root in _allowed_runs_roots():
        if p == root or root in p.parents:
            return p
    raise ToolInputError(
        f"runs_dir: {str(p)!r} is outside the allowed roots; use the default runs directory "
        f"or list its parent in {RUNS_DIRS_ENV} (separated by {os.pathsep!r}) in the server environment"
    )
def _guard_runs_dir(runs_dir: str | None) -> tuple[Path | None, dict[str, Any] | None]:
    try:
        return _runs_dir(runs_dir), None
    except ToolInputError as e:
        return None, error_envelope(str(e))
def _binary_error(cfg_runner_binary: Any) -> str | None:
    """Binary-name restriction for tool-originated configs; lifted by EVOSTEER_ALLOW_ANY_BINARY=1."""
    if os.environ.get(ALLOW_ANY_BINARY_ENV, "").strip() == "1":
        return None
    return check_runner_binary(cfg_runner_binary)


def _with_location(result: dict[str, Any], runs_dir: Path, experiment: str) -> dict[str, Any]:
    """Add the absolute runs and experiment directories so callers can find the files."""
    data = result.setdefault("data", {})
    data.setdefault("runs_dir", str(runs_dir))
    data.setdefault("experiment_dir", str(runs_dir / experiment))
    return result


def init(
    experiment: ExperimentName,
    config_path: Annotated[
        Optional[str], Field(description="path to experiment.yaml; relative paths resolve against the project root")
    ] = None,
    config_json: Annotated[
        Optional[dict[str, Any]],
        Field(description="inline experiment config object; relative paths resolve against the project root"),
    ] = None,
    runs_dir: RunsDir = None,
) -> dict[str, Any]:
    """Create an experiment directory from a config file path or an inline JSON config."""
    bad = guard_name(experiment)
    if bad:
        return bad
    if (config_path is None) == (config_json is None):
        return error_envelope("provide exactly one of config_path or config_json")
    config: Path | dict[str, Any] = (
        _anchored(config_path) if config_path is not None else config_json
    )
    rdir, bad = _guard_runs_dir(runs_dir)
    if bad:
        return bad
    if isinstance(config, dict):
        raw_runner = config.get("runner")
        if isinstance(raw_runner, dict) and "binary" in raw_runner:
            msg = _binary_error(raw_runner["binary"])
            if msg:
                return error_envelope(msg)
    else:
        try:
            msg = _binary_error(service.load_config(config, check_files=False).runner.binary)
        except Exception:  # an unreadable or invalid file is reported by init_experiment
            msg = None
        if msg:
            return error_envelope(msg)
    # Inline configs resolve relative paths against the project root, like config_path does.
    created = service.init_experiment(experiment, config, rdir, base_dir=PROJECT_ROOT)
    return _with_location(result_envelope(created), rdir, experiment)


def report(experiment: ExperimentName, runs_dir: RunsDir = None) -> dict[str, Any]:
    """Write plots and diffs for an experiment and return the output directory path."""
    bad = guard_name(experiment)
    if bad:
        return bad
    rdir, bad = _guard_runs_dir(runs_dir)
    if bad:
        return bad
    return _with_location(
        result_envelope(service.report_experiment(experiment, rdir)), rdir, experiment
    )


def experiment_status(experiment: ExperimentName, runs_dir: RunsDir = None) -> dict[str, Any]:
    """Read-only: completed generations, best fitness and budget usage of an experiment."""
    bad = guard_name(experiment)
    if bad:
        return bad
    rdir, bad = _guard_runs_dir(runs_dir)
    if bad:
        return bad
    return _with_location(
        result_envelope(service.experiment_status(experiment, rdir)), rdir, experiment
    )


MAX_RUNS_MINIMUM = 1


def max_runs_ceiling() -> int:
    """Hard upper bound for max_runs: $EVOSTEER_MAX_RUNS_CEILING (positive int), else 1000."""
    raw = os.environ.get(MAX_RUNS_CEILING_ENV, "").strip()
    try:
        value = int(raw) if raw else MAX_RUNS_CEILING_DEFAULT
    except ValueError:
        return MAX_RUNS_CEILING_DEFAULT
    return value if value >= 1 else MAX_RUNS_CEILING_DEFAULT
def _check_max_runs(max_runs: int | None) -> dict[str, Any] | None:
    if max_runs is not None and max_runs < MAX_RUNS_MINIMUM:
        return error_envelope(
            f"max_runs must be at least {MAX_RUNS_MINIMUM}, got {max_runs}"
        )
    ceiling = max_runs_ceiling()
    if max_runs is not None and max_runs > ceiling:
        return error_envelope(
            f"max_runs {max_runs} exceeds the server ceiling {ceiling}; the operator can raise "
            f"it with {MAX_RUNS_CEILING_ENV} in the server environment"
        )
    return None


def _start_job(
    action: str,
    experiment: str,
    runs_dir: Path,
    dry_run: bool,
    max_runs: int | None,
    make_target: Any,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Shared start path: load config, preflight (non-dry-run), start via JobManager.

    `make_target(job_id_getter)` returns the JobTarget; it is called before the job starts
    so no file is written when preflight or the duplicate-job check fails.
    """
    try:
        exp_dir, cfg = service._load_experiment(experiment, runs_dir)
    except (service.ServiceError, service.ConfigError) as e:
        return _with_location(
            error_envelope(mask_secret(str(e)), getattr(e, "exit_code", service.EXIT_ERROR)),
            runs_dir, experiment,
        )

    if not dry_run:
        msg = _binary_error(cfg.runner.binary)
        if msg:
            return error_envelope(msg)
    notes: list[str] = []
    failures = service.run_preflight_checks(cfg, dry_run, notes=notes)
    if failures:
        return error_envelope("\n".join(failures), service.EXIT_PREFLIGHT)
    warnings = list(notes)
    local_warning = service._local_trust_all_warning(cfg)
    if local_warning:
        warnings.append(local_warning)

    remaining: int | None = None
    if not dry_run:
        cap = max_runs if max_runs is not None else cfg.budget_max_runs
        used = service.BudgetGuard.load(
            exp_dir / "budget.json", cap, cfg.budget_max_credits
        ).used
        remaining = max(cap - used, 0)

    holder: dict[str, str] = {}
    ready = threading.Event()

    def job_id() -> str:
        ready.wait(timeout=10)
        return holder.get("id", "unknown")

    try:
        jid = JOB_MANAGER.start(experiment, action, make_target(job_id), runs_dir)
    except JobError as e:
        message = str(e)
        if e.running_job_id and e.running_job_id not in message:
            message += f" (running job: {e.running_job_id})"
        return error_envelope(message)
    holder["id"] = jid
    ready.set()

    data: dict[str, Any] = {
        "job_id": jid, "experiment": experiment, "action": action,
        "runs_dir": str(runs_dir), "experiment_dir": str(exp_dir),
    }
    if remaining is not None:
        data["remaining_runs"] = remaining
    if extra:
        data.update(extra)
    return envelope("ok", warnings=warnings, data=data)


def run(
    experiment: ExperimentName,
    generations: Annotated[Optional[int], Field(description="target generation count")] = None,
    dry_run: Annotated[bool, Field(description="use fake runner, no Kiro runs")] = False,
    max_runs: Annotated[Optional[int], Field(description="run budget cap, minimum 1")] = None,
    runs_dir: RunsDir = None,
) -> dict[str, Any]:
    """Start a background job running generations from 0. Returns the job id immediately."""
    bad = guard_name(experiment) or _check_max_runs(max_runs)
    if bad:
        return bad
    rdir, bad = _guard_runs_dir(runs_dir)
    if bad:
        return bad
    def make_target(job_id: Any) -> JobTarget:
        def target(should_cancel: Any) -> service.ServiceResult:
            writer = service.make_progress_writer(rdir, experiment, job_id())
            return service.run_experiment(
                experiment, generations=generations, dry_run=dry_run, max_runs=max_runs,
                runs_dir=rdir, on_generation=writer, should_cancel=should_cancel,
            )
        return target

    return _start_job("run", experiment, rdir, dry_run, max_runs, make_target)


def resume(
    experiment: ExperimentName,
    generations: Annotated[Optional[int], Field(description="target generation count")] = None,
    dry_run: Annotated[bool, Field(description="use fake runner, no Kiro runs")] = False,
    max_runs: Annotated[Optional[int], Field(description="run budget cap, minimum 1")] = None,
    runs_dir: RunsDir = None,
) -> dict[str, Any]:
    """Start a background job continuing after the last completed generation."""
    bad = guard_name(experiment) or _check_max_runs(max_runs)
    if bad:
        return bad
    rdir, bad = _guard_runs_dir(runs_dir)
    if bad:
        return bad
    try:
        exp_dir = service._exp_dir(rdir, experiment)
    except service.ServiceError as e:
        return error_envelope(mask_secret(str(e)))
    highest = service.highest_complete_gen(exp_dir)
    resume_generation = 0 if highest is None else highest + 1

    def make_target(job_id: Any) -> JobTarget:
        def target(should_cancel: Any) -> service.ServiceResult:
            writer = service.make_progress_writer(rdir, experiment, job_id())
            return service.resume_experiment(
                experiment, generations=generations, max_runs=max_runs, dry_run=dry_run,
                runs_dir=rdir, on_generation=writer, should_cancel=should_cancel,
            )
        return target

    return _start_job(
        "resume", experiment, rdir, dry_run, max_runs, make_target,
        extra={"resume_generation": resume_generation},
    )


def eval_heldout(
    experiment: ExperimentName,
    repeats: Annotated[Optional[int], Field(description="repeats per task")] = None,
    dry_run: Annotated[bool, Field(description="use fake runner, no Kiro runs")] = False,
    runs_dir: RunsDir = None,
) -> dict[str, Any]:
    """Start a background held-out evaluation of baseline, hand-written and best genomes."""
    bad = guard_name(experiment)
    if bad:
        return bad
    rdir, bad = _guard_runs_dir(runs_dir)
    if bad:
        return bad
    def make_target(job_id: Any) -> JobTarget:
        def target(should_cancel: Any) -> service.ServiceResult:
            return service.eval_heldout(
                experiment, repeats=repeats, dry_run=dry_run, runs_dir=rdir,
                should_cancel=should_cancel,
            )
        return target

    return _start_job("eval-heldout", experiment, rdir, dry_run, None, make_target)



def _threaded(fn: Any) -> Any:
    """Register an async twin of a blocking tool: same name, signature and docstring
    (functools.wraps), body run in a worker thread so the event loop keeps serving
    job_status and cancel_job. The plain `fn` stays importable and callable synchronously."""
    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        return await asyncio.to_thread(fn, *args, **kwargs)

    return mcp.tool(name=fn.__name__)(wrapper)


for _fn in (init, report, experiment_status, run, resume, eval_heldout):
    _threaded(_fn)


DEMO_DIR = PROJECT_ROOT / "demo"
DEMO_MODES = ("dry", "live")


def _demo_name(mode: str, runs_dir: Path) -> str:
    """Fresh experiment name `demo-<mode>-<UTC timestamp>`, suffixed when it already exists."""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    base = f"demo-{mode}-{stamp}"
    name, n = base, 2
    while (runs_dir / name).exists():
        name, n = f"{base}-{n}", n + 1
    return name


def _demo_pipeline(
    experiment: str, dry_run: bool, runs_dir: Path, job_id: Any, should_cancel: Any,
) -> service.ServiceResult:
    """run -> (dry only) eval_heldout -> report. Stops at the first step that fails."""
    writer = service.make_progress_writer(runs_dir, experiment, job_id())
    result = service.run_experiment(
        experiment, dry_run=dry_run, runs_dir=runs_dir,
        on_generation=writer, should_cancel=should_cancel,
    )
    if not result.ok:
        return result
    if dry_run:
        heldout = service.eval_heldout(
            experiment, dry_run=True, runs_dir=runs_dir, should_cancel=should_cancel
        )
        if not heldout.ok:
            return heldout
    rep = service.report_experiment(experiment, runs_dir)
    if not rep.ok:
        return rep
    data = {**result.data, **rep.data}
    return service.ServiceResult(True, service.EXIT_OK, f"demo complete; {rep.message}", data)


DEMO_WAIT_DEFAULT_S = 100  # below common MCP client tool timeouts (~120 s)
DEMO_WAIT_MAX_S = 600
_DEMO_POLL_S = 1.0

ModeParam = Annotated[str, Field(description="'dry' (no credits) or 'live' (real kiro-cli runs)")]
WaitParam = Annotated[
    int,
    Field(description=f"seconds to wait for the job to finish (0 to {DEMO_WAIT_MAX_S}); "
                      f"default {DEMO_WAIT_DEFAULT_S}"),
]


def _bad_mode(mode: str) -> dict[str, Any] | None:
    if mode in DEMO_MODES:
        return None
    return error_envelope(f"mode must be one of {', '.join(DEMO_MODES)}, got {mode!r}")


def _latest_demo(mode: str, runs_dir: Path) -> str | None:
    """Newest initialised `demo-<mode>-*` experiment, or None."""
    if not runs_dir.is_dir():
        return None
    names = [
        p.name for p in runs_dir.iterdir()
        if p.is_dir() and p.name.startswith(f"demo-{mode}-") and (p / "config.json").is_file()
    ]
    return max(names, key=lambda n: ((runs_dir / n / "config.json").stat().st_mtime, n),
               default=None)


def _latest_job(experiment: str, runs_dir: Path) -> dict[str, Any] | None:
    """The experiment's most recent job: live state when this process runs it, else jobs.json."""
    records = JobManager._read_file(runs_dir / experiment / JOBS_FILE)
    if not records:
        return None
    jid = max(records, key=lambda j: (records[j].started_at or "", j))
    live = JOB_MANAGER.status_dict(jid)
    if live is not None:
        return {"job_id": jid, **live}
    return {"job_id": jid, **records[jid].to_dict(), "stalled": False}


async def _await_job(experiment: str, runs_dir: Path, wait_s: int) -> dict[str, Any] | None:
    """Poll without blocking the server's event loop until the job is terminal or time runs out."""
    deadline = time.monotonic() + max(0, min(wait_s, DEMO_WAIT_MAX_S))
    while True:
        job = _latest_job(experiment, runs_dir)
        if job is None or job.get("state") in TERMINAL_STATES or time.monotonic() >= deadline:
            return job
        await asyncio.sleep(_DEMO_POLL_S)


def _demo_summary(mode: str, experiment: str, runs_dir: Path, job: dict[str, Any] | None) -> dict[str, Any]:
    """Everything a caller needs to report a demo, in one flat dict."""
    state = job.get("state") if job else None
    final = state in TERMINAL_STATES
    data: dict[str, Any] = {
        "mode": mode,
        "experiment": experiment,
        "experiment_dir": str(runs_dir / experiment),
        "job_id": job.get("job_id") if job else None,
        "state": state,
        "reason": job.get("reason") if job else None,
        "final": final,
    }
    status = service.experiment_status(experiment, runs_dir)
    if status.ok:
        data.update({k: v for k, v in status.data.items() if k != "experiment"})
    report_dir = runs_dir / experiment / "report"
    if (report_dir / "report.md").is_file():
        data["report_dir"] = str(report_dir)
    if not final:
        data["next_step"] = (
            f"still running: call demo_status with mode {mode!r} to wait again. "
            "Do not start another demo."
        )
    return data


@mcp.tool()
async def demo_status(mode: ModeParam, wait_s: WaitParam = DEMO_WAIT_DEFAULT_S) -> dict[str, Any]:
    """Final (or current) result of the most recent demo of this mode. Needs no job id or
    experiment name. Waits up to wait_s seconds for a running demo to finish."""
    bad = _bad_mode(mode)
    if bad:
        return bad
    rdir = _runs_dir(None)
    experiment = _latest_demo(mode, rdir)
    if experiment is None:
        return error_envelope(f"no {mode} demo exists yet in {rdir}; call demo with mode {mode!r}")
    job = await _await_job(experiment, rdir, wait_s)
    return envelope("ok", data=_demo_summary(mode, experiment, rdir, job))


@mcp.tool()
async def demo(mode: ModeParam, wait_s: WaitParam = DEMO_WAIT_DEFAULT_S) -> dict[str, Any]:
    """Complete demo in ONE call, no setup: creates a fresh experiment from the bundled demo
    config, runs it, waits for it and returns the final result (state, generations, best
    fitness, runs used, report_dir). dry: 3 generations + held-out eval + report, no credits.
    live: 1 generation of 2 genomes on 1 task (2 kiro-cli runs, cap 4) + report.
    If data.final is false the job is still running; call demo_status with the same mode."""
    bad = _bad_mode(mode)
    if bad:
        return bad
    started = await asyncio.to_thread(_start_demo, mode)
    if started["status"] != "ok":
        return started
    rdir = _runs_dir(None)
    experiment = started["data"]["experiment"]
    job = await _await_job(experiment, rdir, wait_s)
    data = {**started["data"], **_demo_summary(mode, experiment, rdir, job)}
    return envelope("ok", warnings=started["warnings"], data=data)


def _start_demo(mode: str) -> dict[str, Any]:
    """Preflight, create the fresh experiment and start its job. Returns the start envelope."""
    dry_run = mode == "dry"
    config_path = DEMO_DIR / f"{mode}.yaml"
    rdir = _runs_dir(None)
    try:
        cfg = service.load_config(config_path)
    except service.ConfigError as e:
        return error_envelope(mask_secret(str(e)), getattr(e, "exit_code", service.EXIT_ERROR))
    if not dry_run:
        msg = _binary_error(cfg.runner.binary)
        if msg:
            return error_envelope(msg)
    # Preflight before init, so a failed login check leaves no half-made experiment behind.
    failures = service.run_preflight_checks(cfg, dry_run)
    if failures:
        return error_envelope("\n".join(failures), service.EXIT_PREFLIGHT)

    experiment = _demo_name(mode, rdir)
    created = service.init_experiment(experiment, config_path, rdir)
    if not created.ok:
        return _with_location(result_envelope(created), rdir, experiment)

    def make_target(job_id: Any) -> JobTarget:
        def target(should_cancel: Any) -> service.ServiceResult:
            return _demo_pipeline(experiment, dry_run, rdir, job_id, should_cancel)
        return target

    return _start_job(
        "demo", experiment, rdir, dry_run, None, make_target,
        extra={"mode": mode, "config_path": str(config_path)},
    )


@mcp.tool()
def job_status(job_id: Annotated[str, Field(description="job id from run/resume/eval_heldout")]) -> dict[str, Any]:
    """State of a job (queued|running|succeeded|failed|budget_exhausted|cancelled) and stalled flag."""
    d = JOB_MANAGER.status_dict(job_id)
    if d is None:
        return error_envelope(f"unknown job id {job_id!r}")
    return envelope("ok", data=d)


@mcp.tool()
def cancel_job(job_id: Annotated[str, Field(description="job id to cancel")]) -> dict[str, Any]:
    """Request cancellation; the job stops at the next generation boundary."""
    if JOB_MANAGER.status(job_id) is None:
        return error_envelope(f"unknown job id {job_id!r}")
    if not JOB_MANAGER.cancel(job_id):
        return error_envelope(f"job {job_id} is not running and cannot be cancelled")
    return envelope("ok", data={"job_id": job_id, "cancel_requested": True})


def recover_jobs(runs_dir: Path | None = None) -> list[str]:
    """Mark jobs left active by a dead process as failed/interrupted (before serving tools)."""
    return JOB_MANAGER.recover_on_startup(_anchored(runs_dir) if runs_dir else default_runs_dir())


def preload_native_modules() -> None:
    """Import matplotlib (and with it numpy's native extensions) before serving stdio.

    On Windows, loading numpy's DLLs while the MCP stdin reader thread has a pending
    read on the stdin pipe blocks until that read finishes, i.e. until the client
    closes stdin. The `report` tool then hung indefinitely. Loading them before
    `mcp.run` starts the reader avoids the deadlock. Failure is logged, not fatal.
    """
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot  # noqa: F401
    except Exception:
        logger.exception("preloading matplotlib failed; report may be slow or fail")


def main() -> None:
    install_log_masking()
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    logger.info("cwd=%s runs_dir=%s", Path.cwd(), default_runs_dir())
    preload_native_modules()
    try:
        recover_jobs()
    except Exception:  # recovery must not stop the server from starting
        logger.exception("job recovery failed")
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
