"""Evaluator data types, result cache and run budget."""

from __future__ import annotations

import json
import logging
import math
import os
import random
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

from .config import EvalConfig
from .genome import Genome, RulePool, render_steering
from .runner import RunnerConfig, RunResult, Runner, build_command, build_env, call_runner, classify_run
from .sandbox import Sandbox, copy_auth_data
from .scorer import ScoreResult, Status, score_workspace
from .tasks import Task
from .util import append_jsonl, atomic_write, canonical_json, mask_secret, read_jsonl, sha256_hex

logger = logging.getLogger(__name__)


class BudgetExceeded(RuntimeError):
    """The run or credit cap was reached; no further launches are allowed."""


class Cancelled(RuntimeError):
    """Cancellation was requested while a generation was being evaluated; it is not complete."""

    def __init__(self, message: str = "evaluation cancelled"):
        super().__init__(message)


@dataclass(frozen=True)
class JobKey:
    genome_id: str
    task_id: str
    task_hash: str
    repeat: int
    runner_fp: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "JobKey":
        return cls(
            genome_id=str(d["genome_id"]),
            task_id=str(d["task_id"]),
            task_hash=str(d["task_hash"]),
            repeat=int(d["repeat"]),
            runner_fp=str(d["runner_fp"]),
        )

    def digest(self) -> str:
        return sha256_hex(canonical_json(self.to_dict()))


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

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key.to_dict(),
            "status": self.status.value,
            "score": self.score,
            "seconds": self.seconds,
            "attempts": self.attempts,
            "credits": self.credits,
            "transcript_path": self.transcript_path,
            "failure_messages": list(self.failure_messages),
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "JobResult":
        return cls(
            key=JobKey.from_dict(d["key"]),
            status=Status(d["status"]),
            score=d.get("score"),
            seconds=float(d.get("seconds", 0.0)),
            attempts=int(d.get("attempts", 1)),
            credits=d.get("credits"),
            transcript_path=str(d.get("transcript_path", "")),
            failure_messages=tuple(d.get("failure_messages", ())),
            reason=str(d.get("reason", "")),
        )

    def to_json(self) -> str:
        return canonical_json(self.to_dict())

    @classmethod
    def from_json(cls, text: str) -> "JobResult":
        return cls.from_dict(json.loads(text))


@dataclass(frozen=True)
class Fitness:
    mean: float | None  # None when no OK samples
    n: int  # OK samples
    std: float
    harness_errors: int
    eliminated: bool = False  # dropped by racing

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Fitness":
        return cls(
            mean=d.get("mean"),
            n=int(d.get("n", 0)),
            std=float(d.get("std", 0.0)),
            harness_errors=int(d.get("harness_errors", 0)),
            eliminated=bool(d.get("eliminated", False)),
        )


def aggregate(results: Iterable[JobResult]) -> Fitness:
    """Mean and population std over OK results; harness errors are counted, not scored."""
    scores: list[float] = []
    errors = 0
    for r in results:
        if r.status == Status.OK and r.score is not None:
            scores.append(float(r.score))
        elif r.status == Status.HARNESS_ERROR:
            errors += 1
    n = len(scores)
    if n == 0:
        return Fitness(mean=None, n=0, std=0.0, harness_errors=errors, eliminated=False)
    mean = math.fsum(scores) / n
    var = math.fsum((s - mean) ** 2 for s in scores) / n
    return Fitness(mean=mean, n=n, std=math.sqrt(var), harness_errors=errors, eliminated=False)


class ResultCache(Protocol):
    def get(self, key: JobKey) -> JobResult | None: ...

    def put(self, result: JobResult) -> None: ...


class JsonlCache:
    """cache.jsonl with an in-memory index. Only OK results are stored."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._index: dict[str, JobResult] = {}
        for obj in read_jsonl(self.path):  # tolerant: skips unparseable lines with a warning
            try:
                res = JobResult.from_dict(obj)
            except (ValueError, KeyError, TypeError, AttributeError) as e:
                logger.warning("skipping invalid cache record in %s: %s", self.path, e)
                continue
            if res.status == Status.OK:
                self._index[res.key.digest()] = res

    def __len__(self) -> int:
        return len(self._index)

    def get(self, key: JobKey) -> JobResult | None:
        with self._lock:
            return self._index.get(key.digest())

    def put(self, result: JobResult) -> None:
        if result.status != Status.OK:
            return
        digest = result.key.digest()
        with self._lock:
            if digest in self._index:
                return
            append_jsonl(self.path, result.to_dict(), mask=True)
            self._index[digest] = result


class BudgetGuard:
    """Thread-safe cap on subprocess launches (and optionally credits)."""

    def __init__(
        self,
        max_runs: int,
        used: int = 0,
        max_credits: float | None = None,
        credits: float = 0.0,
        path: str | Path | None = None,
    ):
        self.max_runs = max_runs
        self.max_credits = max_credits
        self._used = used
        self._credits = credits
        self.path = Path(path) if path is not None else None
        self.dry_run: bool | None = None  # recorded in budget.json when known
        self._lock = threading.Lock()

    @property
    def used(self) -> int:
        with self._lock:
            return self._used

    @property
    def credits(self) -> float:
        with self._lock:
            return self._credits

    def reserve(self, kind: str) -> None:
        """Count one launch of `kind` ('agent' or 'mutator'). Raises BudgetExceeded without changing counters."""
        with self._lock:
            if self._used >= self.max_runs:
                raise BudgetExceeded(f"run budget exhausted: {self._used}/{self.max_runs} ({kind})")
            if self.max_credits is not None and self._credits >= self.max_credits:
                raise BudgetExceeded(f"credit budget exhausted: {self._credits}/{self.max_credits} ({kind})")
            self._used += 1
            self._save_locked()

    def record_credits(self, c: float | None) -> None:
        if c is None:
            return
        with self._lock:
            self._credits += float(c)
            self._save_locked()

    def _doc_locked(self) -> dict:
        doc: dict = {"used": self._used, "credits": self._credits}
        if self.dry_run is not None:
            doc["dry_run"] = self.dry_run
        return doc

    def _save_locked(self) -> None:
        if self.path is not None:
            atomic_write(self.path, mask_secret(canonical_json(self._doc_locked())))

    def save(self, path: str | Path | None = None) -> None:
        target = Path(path) if path is not None else self.path
        if target is None:
            return
        with self._lock:
            atomic_write(target, mask_secret(canonical_json(self._doc_locked())))

    @classmethod
    def load(cls, path: str | Path, max_runs: int, max_credits: float | None = None) -> "BudgetGuard":
        """Resume from budget.json; a missing or unreadable file starts from zero."""
        p = Path(path)
        used, credits = 0, 0.0
        dry: bool | None = None
        if p.exists():
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                used = int(d.get("used", 0))
                credits = float(d.get("credits", 0.0))
                if isinstance(d.get("dry_run"), bool):
                    dry = d["dry_run"]
            except (ValueError, OSError, TypeError, AttributeError):
                logger.warning("unreadable budget file %s; starting from zero", p)
        guard = cls(max_runs, used=used, max_credits=max_credits, credits=credits, path=p)
        guard.dry_run = dry
        return guard


# ---------------------------------------------------------------------------
# Single job: cache, budget, retries
# ---------------------------------------------------------------------------
AGENT_NAME = "evaluated"
TRANSCRIPT_DIR = "transcripts"
RESULTS_FILE = "results.jsonl"


def build_base_env(
    auth_mode: str, passthrough: Sequence[str], environ: Mapping[str, str]
) -> dict[str, str]:
    """Base subprocess env for `auth_mode`.

    "login": AUTH_ENV_VARS are passed through and KIRO_API_KEY is never included.
    anything else ("api_key"): exactly build_env(passthrough, environ).
    """
    if auth_mode != "login":
        return build_env(passthrough, environ)
    from .runner import AUTH_ENV_VARS  # AUTH_ENV_VARS lives next to the login probe

    names = [n for n in (*AUTH_ENV_VARS, *passthrough) if n != "KIRO_API_KEY"]
    env = build_env(tuple(dict.fromkeys(names)), environ)
    env.pop("KIRO_API_KEY", None)
    return env


@dataclass
class EvalContext:
    """Everything a job needs; no globals."""

    pool: RulePool
    sandbox: Sandbox
    runner: Runner
    cache: ResultCache
    budget: BudgetGuard
    gen_dir: Path
    evaluated_agent: dict
    logger: logging.Logger = logger
    scorer: Callable[..., ScoreResult] = score_workspace
    max_retries: int = 2
    backoff_s: float = 30.0
    env_passthrough: tuple[str, ...] = RunnerConfig().env_passthrough
    environ: Mapping[str, str] | None = None  # parent environment; os.environ when None
    sleep: Callable[[float], None] = time.sleep
    auth_mode: str = "api_key"  # resolved mode: "api_key" | "login"
    cancel: Callable[[], bool] | None = None  # polled; True means stop as soon as possible

    def cancelled(self) -> bool:
        return self.cancel is not None and bool(self.cancel())

    def wait(self, seconds: float) -> None:
        """Backoff wait. With the default sleep and a cancel signal it wakes early on cancel;
        an injected `sleep` is called as-is so tests can record the waits."""
        if self.cancel is None or self.sleep is not time.sleep:
            self.sleep(seconds)
            return
        end = time.monotonic() + seconds
        while not self.cancelled():
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(0.2, left))

    def base_env(self) -> dict[str, str]:
        return build_base_env(
            self.auth_mode, self.env_passthrough, os.environ if self.environ is None else self.environ
        )

    def transcript_rel(self, key: JobKey, attempt: int) -> str:
        return f"{TRANSCRIPT_DIR}/{key.digest()}-a{attempt}.txt"

    def save_transcript(self, key: JobKey, attempt: int, run: RunResult, task: Task, prefix: list[str]) -> str:
        """Write the masked transcript (header + stdout + stderr); returns the path relative to gen_dir."""
        rel = self.transcript_rel(key, attempt)
        cfg = getattr(self.runner, "cfg", None)
        if cfg is not None:
            try:
                cmd = [*prefix, *build_command(cfg, AGENT_NAME, task.prompt)]
            except ValueError:
                cmd = [*prefix, AGENT_NAME]
        else:
            cmd = [*prefix, "<runner>", "--agent", AGENT_NAME, task.prompt]
        text = (
            f"# cmd: {json.dumps(cmd, ensure_ascii=False)}\n"
            f"# code: {run.code}\n"
            f"# seconds: {run.seconds:.3f}\n"
            f"# timed_out: {run.timed_out}\n"
            f"--- stdout ---\n{run.stdout}\n"
            f"--- stderr ---\n{run.stderr}\n"
        )
        atomic_write(self.gen_dir / rel, mask_secret(text))
        return rel

    def log_result(self, result: JobResult, cached: bool) -> None:
        rec = result.to_dict()
        rec["digest"] = result.key.digest()
        rec["cached"] = cached
        append_jsonl(self.gen_dir / RESULTS_FILE, rec, mask=True)


def job_rng(key: JobKey) -> random.Random:
    return random.Random(int(key.digest(), 16))


def backoff(backoff_s: float, attempt: int, rng: random.Random) -> float:
    """backoff_s * 2**attempt plus jitter in [0, backoff_s]."""
    return backoff_s * (2**attempt) + rng.uniform(0.0, backoff_s)


def backoff_schedule(key: JobKey, backoff_s: float, attempts: int) -> list[float]:
    """Deterministic waits after failed attempts 0..attempts-1 for this key."""
    rng = job_rng(key)
    return [backoff(backoff_s, a, rng) for a in range(attempts)]


#: classify_run reasons for which a retry can help. Everything else is launched once.
RETRYABLE_REASONS = frozenset({"throttled"})


def run_job(genome: Genome, task: Task, repeat: int, ctx: EvalContext) -> JobResult:
    key = JobKey(genome.genome_id, task.id, task.content_hash, repeat, ctx.runner.fingerprint)
    hit = ctx.cache.get(key)
    if hit is not None:
        ctx.log_result(hit, cached=True)
        return hit

    steering = render_steering(genome, ctx.pool)
    waits = backoff_schedule(key, ctx.backoff_s, ctx.max_retries)
    last: JobResult | None = None
    for attempt in range(ctx.max_retries + 1):
        if ctx.cancelled():
            raise Cancelled()
        try:
            ctx.budget.reserve("agent")  # before any workspace or launch
        except BudgetExceeded:
            if last is None:
                raise
            ctx.logger.warning("budget exhausted; not retrying job %s", key.digest())
            break
        retryable = False
        ws = ctx.sandbox.create(task, steering, ctx.evaluated_agent)
        try:
            if ctx.auth_mode == "login" and ws.home is not None:
                copy_auth_data(ws.home, Path.home())  # removed with the Fake_Home by cleanup
            prefix = list(ctx.sandbox.command_prefix(ws))
            env = ctx.sandbox.env(ws, ctx.base_env())
            run = call_runner(
                ctx.runner, ws.root, task.prompt, agent=AGENT_NAME, timeout=task.timeout_s, env=env,
                prefix=prefix, cancel=ctx.cancel,
            )
            if run.cancelled:
                raise Cancelled()  # not saved, cached, scored or retried; the workspace is cleaned up
            ctx.budget.record_credits(run.credits)
            tpath = ctx.save_transcript(key, attempt, run, task, prefix)
            run_status = classify_run(run)
            retryable = (not run_status.ok) and run_status.reason in RETRYABLE_REASONS
            if run_status.ok:
                ctx.sandbox.install_hidden_tests(ws, task)
                sc = ctx.scorer(ws, task, ctx.sandbox)
            else:
                sc = ScoreResult(Status.HARNESS_ERROR, 0, 0, 0, 0, None, run_status.reason, ())
        finally:
            ctx.sandbox.cleanup(ws)
        last = JobResult(
            key=key,
            status=sc.status,
            score=sc.score if sc.status == Status.OK else None,
            seconds=run.seconds,
            attempts=attempt + 1,
            credits=run.credits,
            transcript_path=tpath,
            failure_messages=tuple(sc.failure_messages),
            reason=sc.reason,
        )
        if sc.status == Status.OK:
            ctx.cache.put(last)
            break
        if not retryable:
            break  # timeouts, auth failures, exit codes and scorer errors: another launch cannot help
        if not retryable:
            break  # only transient failures (RETRYABLE_REASONS) are worth another launch
        if attempt < ctx.max_retries:
            # The backoff sleeps inside the executor thread, so it occupies one of `workers` slots.
            # Concurrency is only the thread count (plus a per-round semaphore of the same size);
            # a retry wait is short next to a run, so the executor is not restructured.
            ctx.wait(waits[attempt])  # the next loop pass checks cancel before reserving
    assert last is not None
    ctx.log_result(last, cached=False)
    return last


# ---------------------------------------------------------------------------
# Racing and the generation-level evaluator
# ---------------------------------------------------------------------------
THROTTLED = "throttled"
AUTH_FAILED = "auth_failed"


class GenerationAborted(RuntimeError):
    """Every Job of a round failed with the same harness reason; the generation is not complete."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"generation aborted: every job in the round failed with harness error '{reason}'")


def race_bounds(results: Sequence[JobResult], n_total: int) -> tuple[float, float]:
    """(lower, upper) racing bounds over n_total planned samples.

    lower = sum(OK scores) / n_total; upper adds 1.0 for every sample that is not an OK result
    (unrun or harness error). Both lie in [0, 1] and lower <= upper.
    """
    if n_total <= 0:
        return (0.0, 0.0)
    ok = [min(1.0, max(0.0, float(r.score))) for r in results if r.status == Status.OK and r.score is not None]
    total = math.fsum(ok)
    lower = min(1.0, total / n_total)
    upper = min(1.0, (total + max(0, n_total - len(ok))) / n_total)
    return (lower, max(lower, upper))


def racing_survivors(bounds: Mapping[str, tuple[float, float]], k: int) -> set[str]:
    """Genome ids to keep scheduled: drop only those whose upper bound is strictly below the k-th highest lower bound."""
    ids = set(bounds)
    if k < 1 or len(ids) <= k:
        return ids
    kth_lower = sorted((b[0] for b in bounds.values()), reverse=True)[k - 1]
    # Every genome with lower >= kth_lower survives (upper >= lower), so at least k remain.
    return {g for g, (_lo, hi) in bounds.items() if not hi < kth_lower}


def evaluate(
    pop: Sequence[Genome],
    tasks: Sequence[Task],
    cfg: EvalConfig,
    *,
    ctx: EvalContext,
) -> dict[str, Fitness]:
    """Evaluate each distinct genome on every task for `cfg.repeats` rounds, with optional racing."""
    genomes: dict[str, Genome] = {}
    for g in pop:
        genomes.setdefault(g.genome_id, g)
    collected: dict[str, list[JobResult]] = {gid: [] for gid in genomes}
    scheduled: list[str] = list(genomes)
    eliminated: set[str] = set()
    repeats = max(1, cfg.repeats)
    n_total = len(tasks) * repeats
    workers = max(1, int(cfg.workers))
    effective = workers
    stop = threading.Event()
    budget_error: BudgetExceeded | None = None
    other_error: BaseException | None = None
    abort: GenerationAborted | None = None
    cancelled = threading.Event()

    with ThreadPoolExecutor(max_workers=workers) as executor:
        for r in range(repeats):
            jobs = [(gid, t) for gid in scheduled for t in tasks]
            if not jobs:
                break
            sem = threading.Semaphore(effective)

            def work(gid: str, task: Task, rep: int = r, sem: threading.Semaphore = sem) -> JobResult | None:
                with sem:
                    if stop.is_set():
                        return None
                    if ctx.cancelled():
                        cancelled.set()
                        stop.set()
                        return None
                    try:
                        res = run_job(genomes[gid], task, rep, ctx)
                        if res.status == Status.HARNESS_ERROR and res.reason == AUTH_FAILED:
                            stop.set()  # no new launches once credentials are known bad
                        return res
                    except Cancelled:
                        cancelled.set()
                        stop.set()
                        return None
                    except BaseException:
                        stop.set()
                        raise

            futures = [(gid, executor.submit(work, gid, t)) for gid, t in jobs]
            round_results: list[JobResult] = []
            for gid, fut in futures:  # waits for every launched job
                try:
                    res = fut.result()
                except BudgetExceeded as e:
                    budget_error = budget_error or e
                    continue
                except BaseException as e:  # noqa: BLE001 - re-raised after the round drains
                    other_error = other_error or e
                    continue
                if res is not None:
                    collected[gid].append(res)
                    round_results.append(res)
            if cancelled.is_set() or (r < repeats - 1 and ctx.cancelled()):
                cancelled.set()
                break
            if budget_error is not None or other_error is not None:
                break

            if any(x.status == Status.HARNESS_ERROR and x.reason == AUTH_FAILED for x in round_results):
                abort = GenerationAborted(AUTH_FAILED)
                break
            if round_results:
                bad = [x for x in round_results if x.status == Status.HARNESS_ERROR]
                if len(bad) == len(round_results) and len({x.reason for x in bad}) == 1:
                    abort = GenerationAborted(bad[0].reason)
                    break
                throttled = sum(1 for x in bad if x.reason == THROTTLED)
                if throttled * 2 > len(round_results) and effective > 1:
                    new = max(1, effective // 2)
                    ctx.logger.warning("throttling detected: concurrency %d -> %d", effective, new)
                    effective = new

            if cfg.racing and repeats > 1 and r < repeats - 1:
                bounds = {gid: race_bounds(collected[gid], n_total) for gid in scheduled}
                keep = racing_survivors(bounds, cfg.elite_k)
                eliminated.update(g for g in scheduled if g not in keep)
                scheduled = [g for g in scheduled if g in keep]

    if cancelled.is_set() and other_error is None:
        try:
            ctx.budget.save()  # finished jobs are already in cache.jsonl and results.jsonl
        except OSError:
            ctx.logger.warning("could not persist budget")
        raise Cancelled()
    if budget_error is not None or abort is not None or other_error is not None:
        try:
            ctx.budget.save()  # results.jsonl and cache are appended per job already
        except OSError:
            ctx.logger.warning("could not persist budget")
        if budget_error is not None:
            raise budget_error
        if abort is not None:
            raise abort
        assert other_error is not None
        raise other_error

    out: dict[str, Fitness] = {}
    for gid in genomes:
        f = aggregate(collected[gid])
        out[gid] = Fitness(f.mean, f.n, f.std, f.harness_errors, gid in eliminated)
    return out
