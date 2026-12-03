"""Background Evolution_Job management for the Tool_Server.

One daemon thread per job, a `threading.Event` cancellation flag, and a per-experiment
`jobs.json` (atomically rewritten) so a restarted process can mark interrupted jobs.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .service import (
    EXIT_BUDGET,
    EXIT_OK,
    PROGRESS_FILE,
    ServiceResult,
    InvalidExperimentName,
    highest_complete_gen,
    utc_timestamp,
    validate_experiment_name,
)
from .util import atomic_write, mask_secret, read_jsonl

logger = logging.getLogger(__name__)

JOBS_FILE = "jobs.json"
DEFAULT_STALL_THRESHOLD_S = 60 * 60.0

QUEUED = "queued"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
BUDGET_EXHAUSTED = "budget_exhausted"
CANCELLED = "cancelled"
ACTIVE_STATES = frozenset({QUEUED, RUNNING})
TERMINAL_STATES = frozenset({SUCCEEDED, FAILED, BUDGET_EXHAUSTED, CANCELLED})

JobTarget = Callable[[Callable[[], bool]], ServiceResult]


class JobError(Exception):
    """Raised when a job cannot be started; the message is safe to show to the user."""

    def __init__(self, message: str, running_job_id: str | None = None):
        super().__init__(message)
        self.running_job_id = running_job_id


@dataclass
class JobRecord:
    job_id: str
    experiment: str
    action: str  # "run" | "resume" | "eval-heldout"
    state: str
    pid: int
    started_at: str
    last_progress_at: str | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("job_id")
        return d

    @classmethod
    def from_dict(cls, job_id: str, d: dict[str, Any]) -> JobRecord:
        return cls(
            job_id=job_id, experiment=str(d["experiment"]), action=str(d["action"]),
            state=str(d["state"]), pid=int(d["pid"]), started_at=str(d["started_at"]),
            last_progress_at=d.get("last_progress_at"), reason=d.get("reason"),
        )


def _parse_ts(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _default_is_alive(pid: int) -> bool:
    from .dashboard.process_launcher import OsProcessLauncher

    return OsProcessLauncher().is_alive(pid)


def map_result_state(result: ServiceResult) -> tuple[str, str | None]:
    """Map a ServiceResult to (job state, reason)."""
    if result.ok and result.exit_code == EXIT_OK:
        if result.data.get("cancelled"):
            return CANCELLED, None
        return SUCCEEDED, None
    if result.exit_code == EXIT_BUDGET:
        return BUDGET_EXHAUSTED, mask_secret(result.message)
    return FAILED, mask_secret(result.message)


class JobManager:
    """Tracks Evolution_Jobs. Jobs are looked up by id across all experiments seen by this
    manager (via `start` or `recover_on_startup`)."""

    def __init__(
        self,
        *,
        stall_threshold_s: float = DEFAULT_STALL_THRESHOLD_S,
        clock: Callable[[], float] = time.time,
        is_alive: Callable[[int], bool] | None = None,
        pid: int | None = None,
    ) -> None:
        self.stall_threshold_s = stall_threshold_s
        self._clock = clock
        self._is_alive = is_alive or _default_is_alive
        self._pid = pid if pid is not None else os.getpid()
        self._lock = threading.RLock()
        self._jobs: dict[str, JobRecord] = {}
        self._runs_dirs: dict[str, Path] = {}  # job_id -> runs_dir
        self._events: dict[str, threading.Event] = {}
        self._threads: dict[str, threading.Thread] = {}

    # ------------------------------------------------------------------ persistence

    @staticmethod
    def _jobs_path(runs_dir: Path, experiment: str) -> Path:
        return Path(runs_dir) / experiment / JOBS_FILE

    @staticmethod
    def _read_file(path: Path) -> dict[str, JobRecord]:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        out: dict[str, JobRecord] = {}
        if not isinstance(raw, dict):
            return out
        for jid, d in raw.items():
            try:
                out[jid] = JobRecord.from_dict(jid, d)
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def _persist(self, runs_dir: Path, experiment: str) -> None:
        """Rewrite the experiment's jobs.json from the in-memory records. Caller holds the lock."""
        records = {
            jid: r.to_dict() for jid, r in self._jobs.items()
            if r.experiment == experiment and self._runs_dirs.get(jid) == Path(runs_dir)
        }
        text = mask_secret(json.dumps(records, indent=2, sort_keys=True, ensure_ascii=False)) + "\n"
        atomic_write(self._jobs_path(runs_dir, experiment), text)

    def _set_state(self, job_id: str, state: str, reason: str | None = None) -> None:
        with self._lock:
            rec = self._jobs[job_id]
            rec.state = state
            rec.reason = reason
            try:
                self._persist(self._runs_dirs[job_id], rec.experiment)
            except OSError:
                logger.exception("cannot persist %s for job %s", JOBS_FILE, job_id)

    # ------------------------------------------------------------------ public API

    def start(self, experiment: str, action: str, target: JobTarget, runs_dir: Path) -> str:
        """Start `target(should_cancel)` in a daemon thread and return the job id at once.

        Raises JobError naming the running job when the experiment already has one.
        """
        try:
            validate_experiment_name(experiment)
        except InvalidExperimentName as e:
            raise JobError(str(e)) from e
        runs_dir = Path(runs_dir)
        with self._lock:
            running = self.running_job_for(experiment, runs_dir)
            if running is not None:
                raise JobError(
                    f"experiment {experiment!r} already has a running job: {running.job_id}",
                    running.job_id,
                )
            job_id = f"job-{uuid.uuid4().hex[:12]}"
            rec = JobRecord(
                job_id=job_id, experiment=experiment, action=action, state=QUEUED,
                pid=self._pid, started_at=utc_timestamp(),
            )
            self._jobs[job_id] = rec
            self._runs_dirs[job_id] = runs_dir
            cancel = threading.Event()
            self._events[job_id] = cancel
            try:
                self._persist(runs_dir, experiment)
            except BaseException:
                del self._jobs[job_id], self._runs_dirs[job_id], self._events[job_id]
                raise
            thread = threading.Thread(
                target=self._run, args=(job_id, target, cancel), name=job_id, daemon=True
            )
            self._threads[job_id] = thread
            thread.start()
        return job_id

    def _run(self, job_id: str, target: JobTarget, cancel: threading.Event) -> None:
        try:
            self._set_state(job_id, RUNNING)
            result = target(cancel.is_set)
            state, reason = map_result_state(result)
        except BaseException as e:  # noqa: BLE001 - a job must never kill the server
            logger.error("job %s crashed: %s", job_id, mask_secret(f"{type(e).__name__}: {e}"))
            state = FAILED
            reason = "internal_error: " + mask_secret(f"{type(e).__name__}: {e}")
        try:
            self._set_state(job_id, state, reason)
        except Exception:  # noqa: BLE001
            logger.exception("cannot record final state of job %s", job_id)

    def status(self, job_id: str) -> JobRecord | None:
        """A snapshot of the record, with `last_progress_at` refreshed from progress.jsonl."""
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return None
            snap = JobRecord(**asdict(rec))
            runs_dir = self._runs_dirs[job_id]
        snap.last_progress_at = self._last_progress(runs_dir, snap)
        return snap

    def is_stalled(self, job_id: str) -> bool:
        """True when the job is active and the time since its last Progress_Record (or its
        start, when none yet) exceeds the stall threshold."""
        rec = self.status(job_id)
        if rec is None or rec.state not in ACTIVE_STATES:
            return False
        ref = _parse_ts(rec.last_progress_at) or _parse_ts(rec.started_at)
        if ref is None:
            return False
        return (self._clock() - ref) > self.stall_threshold_s

    def status_dict(self, job_id: str) -> dict[str, Any] | None:
        rec = self.status(job_id)
        if rec is None:
            return None
        d = asdict(rec)
        d["stalled"] = self.is_stalled(job_id)
        if rec.state in TERMINAL_STATES and rec.action in ("run", "resume", "demo"):
            # Requirement 4.7: the generation at which `resume` would continue.
            with self._lock:
                runs_dir = self._runs_dirs[job_id]
            highest = highest_complete_gen(Path(runs_dir) / rec.experiment)
            d["resume_generation"] = 0 if highest is None else highest + 1
        return d

    def cancel(self, job_id: str) -> bool:
        """Request cancellation of an active job. Returns False if unknown or already finished."""
        with self._lock:
            rec = self._jobs.get(job_id)
            ev = self._events.get(job_id)
            if rec is None or ev is None or rec.state not in ACTIVE_STATES:
                return False
            ev.set()
            return True

    def running_job_for(self, experiment: str, runs_dir: Path | None = None) -> JobRecord | None:
        with self._lock:
            for jid, rec in self._jobs.items():
                if rec.experiment != experiment or rec.state not in ACTIVE_STATES:
                    continue
                if runs_dir is not None and self._runs_dirs.get(jid) != Path(runs_dir):
                    continue
                return JobRecord(**asdict(rec))
        return None

    def join(self, job_id: str, timeout: float | None = None) -> None:
        """Wait for a job's thread (for tests and orderly shutdown)."""
        t = self._threads.get(job_id)
        if t is not None:
            t.join(timeout)

    def recover_on_startup(self, runs_dir: Path) -> list[str]:
        """Load every `<runs_dir>/*/jobs.json`; mark active jobs whose process is gone as
        `failed` / `interrupted`. Returns the ids that were marked."""
        runs_dir = Path(runs_dir)
        marked: list[str] = []
        if not runs_dir.is_dir():
            return marked
        for path in sorted(runs_dir.glob(f"*/{JOBS_FILE}")):
            experiment = path.parent.name
            records = self._read_file(path)
            changed = False
            with self._lock:
                for jid, rec in records.items():
                    if jid in self._events:  # live in this process
                        continue
                    if rec.state in ACTIVE_STATES:
                        owned_here = rec.pid == self._pid
                        if owned_here or not self._is_alive(rec.pid):
                            rec.state, rec.reason = FAILED, "interrupted"
                            marked.append(jid)
                            changed = True
                    self._jobs[jid] = rec
                    self._runs_dirs[jid] = runs_dir
                if changed:
                    try:
                        self._persist(runs_dir, experiment)
                    except OSError:
                        logger.exception("cannot persist %s", path)
        return marked

    # ------------------------------------------------------------------ helpers

    def _last_progress(self, runs_dir: Path, rec: JobRecord) -> str | None:
        """Latest Progress_Record timestamp for this job, else the stored value."""
        best = rec.last_progress_at
        try:
            lines = read_jsonl(Path(runs_dir) / rec.experiment / PROGRESS_FILE)
        except (OSError, ValueError):
            return best
        for entry in reversed(lines):
            if isinstance(entry, dict) and entry.get("job_id") == rec.job_id:
                ts = entry.get("timestamp")
                if isinstance(ts, str) and (best is None or (_parse_ts(ts) or 0) >= (_parse_ts(best) or 0)):
                    best = ts
                break
        return best
