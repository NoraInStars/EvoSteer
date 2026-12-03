"""RunController: sequences one Control_Action from validated request to recorded outcome.

Sequence inside the per-experiment lock (Requirements 18.4, 18.32, 18.33):
append ``pending`` -> re-read live state -> ``control.check_preconditions`` ->
side effect -> append the final outcome.

This module never imports ``subprocess``; processes are started and killed only
through the injected ``ProcessLauncher``. It never reads request headers beyond
passing them through (they are never written to the Audit_Log).
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import control
from .control import ControlState, Rejection
from .process_launcher import ProcessLauncher

AUDIT_FILE = "control_audit.jsonl"
LOG_FILE = "control.log"
STOP_FILE = "STOP_REQUESTED"
LOCK_FILE = "run.lock"

_REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class LaunchedProcess:
    pid: int
    action: str
    started_at_utc: str
    popen_or_fake: object = None


@dataclass(frozen=True)
class ControlResult:
    status: int
    body: Mapping[str, object]


class AuditWriteError(OSError):
    """An Audit_Log append failed."""


class RunController:
    def __init__(self, *, runs_dir: Path, process_launcher: ProcessLauncher, python: str,
                 max_concurrent_runs: int, stop_timeout_s: int, clock: Callable[[], float],
                 repo_root: Path | None = None, env: Mapping[str, str] | None = None) -> None:
        self._runs_dir = Path(runs_dir).resolve()
        self._launcher = process_launcher
        self._python = python
        self._max_concurrent = max_concurrent_runs
        self._stop_timeout_s = stop_timeout_s
        self._clock = clock
        self._repo_root = Path(repo_root) if repo_root is not None else _REPO_ROOT
        self._env = env
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        self._launched: dict[str, list[LaunchedProcess]] = {}
        self._registry_guard = threading.Lock()

    # ------------------------------------------------------------------ helpers

    def _lock_for(self, experiment: str) -> threading.Lock:
        with self._locks_guard:
            lk = self._locks.get(experiment)
            if lk is None:
                lk = self._locks[experiment] = threading.Lock()
            return lk

    def _exp_dir(self, experiment: str) -> Path:
        return self._runs_dir / experiment

    def _listing(self) -> frozenset[str]:
        try:
            return frozenset(p.name for p in self._runs_dir.iterdir()
                             if p.is_dir() and (p / "config.json").is_file())
        except OSError:
            return frozenset()

    def _now_iso(self) -> str:
        return datetime.fromtimestamp(self._clock(), tz=timezone.utc).isoformat()

    def _append_audit(self, experiment: str, record: control.AuditRecord) -> None:
        doc = {
            "time_utc": record.time_utc, "action": record.action, "experiment": record.experiment,
            "arguments": dict(record.arguments), "outcome": record.outcome,
            "reason": record.reason, "pid": record.pid,
        }
        line = json.dumps(doc, sort_keys=True) + "\n"
        try:
            with open(self._exp_dir(experiment) / AUDIT_FILE, "a", encoding="utf-8", newline="") as f:
                f.write(line)
        except OSError as e:
            raise AuditWriteError(str(e)) from e

    def _record(self, action: str, experiment: str, args: Mapping[str, object], outcome: str,
                reason: str | None = None, pid: int | None = None) -> None:
        self._append_audit(experiment, control.audit_record(
            time_utc=self._now_iso(), action=action, experiment=experiment,
            arguments=args, outcome=outcome, reason=reason, pid=pid))  # type: ignore[arg-type]

    def _audit_has_launch(self, experiment: str, pid: int) -> bool:
        try:
            text = (self._exp_dir(experiment) / AUDIT_FILE).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        for line in text.splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("outcome") == "launched" and d.get("pid") == pid:
                return True
        return False

    @staticmethod
    def _read_json(path: Path) -> dict | None:
        try:
            d = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return None
        return d if isinstance(d, dict) else None

    def _lock_info(self, exp_dir: Path) -> tuple[control.LockState, control.RunLock | None]:
        try:
            text = (exp_dir / LOCK_FILE).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return "absent", None
        except OSError:
            return "unparseable", None
        lock = control.parse_run_lock(text)
        if lock is None:
            return "unparseable", None
        try:
            alive = self._launcher.is_alive(lock.pid)
            created = self._launcher.creation_time(lock.pid)
        except Exception:  # noqa: BLE001
            alive, created = False, None
        return control.lock_liveness(lock, True, is_alive=alive, creation_time=created,
                                     now=self._clock()), lock

    def _complete_generations(self, exp_dir: Path) -> tuple[int, bool]:
        complete, has_pop = 0, False
        try:
            entries = list(exp_dir.iterdir())
        except OSError:
            return 0, False
        for p in entries:
            if p.is_dir() and p.name.startswith("gen_"):
                if (p / "_COMPLETE").exists():
                    complete += 1
                if (p / "population.json").exists():
                    has_pop = True
        return complete, has_pop

    def _live_pids(self) -> frozenset[int]:
        pids: set[int] = set()
        for name in self._listing():
            state, lock = self._lock_info(self._exp_dir(name))
            if state == "live" and lock is not None:
                pids.add(lock.pid)
        return frozenset(pids)

    def _live_launched(self) -> frozenset[int]:
        with self._registry_guard:
            all_pids = [p.pid for procs in self._launched.values() for p in procs]
        return frozenset(p for p in all_pids if self._launcher.is_alive(p))

    def _gather_state(self, action: str, experiment: str, v: Mapping[str, object]) -> ControlState:
        exp_dir = self._exp_dir(experiment)
        lock_state, lock = self._lock_info(exp_dir)
        complete, has_pop = self._complete_generations(exp_dir)
        cfg = self._read_json(exp_dir / "config.json") or {}
        budget = self._read_json(exp_dir / "budget.json") or {}
        cap_raw, gens_raw, used_raw = cfg.get("budget_max_runs", 300), cfg.get("generations", 0), budget.get("used", 0)
        cap = cap_raw if isinstance(cap_raw, int) and not isinstance(cap_raw, bool) else 0
        gens = gens_raw if isinstance(gens_raw, int) and not isinstance(gens_raw, bool) else 0
        used = used_raw if isinstance(used_raw, int) and not isinstance(used_raw, bool) else 0

        stop_exists, stop_age = False, None
        try:
            st = os.stat(exp_dir / STOP_FILE)
            stop_exists, stop_age = True, max(self._clock() - st.st_mtime, 0.0)
        except OSError:
            pass

        running_pid: int | None = None
        for p in self.launched_pids(experiment):
            if self._launcher.is_alive(p):
                running_pid = p
        cr = v.get("confirm_remaining")
        ce = v.get("confirm_experiment")
        return ControlState(
            experiment=experiment, lock_state=lock_state, lock=lock,
            stop_request_exists=stop_exists, stop_request_age_s=stop_age,
            complete_generations=complete, configured_generations=gens,
            confirm_remaining=cr if isinstance(cr, int) else None,
            confirm_experiment=ce if isinstance(ce, str) else None,
            max_concurrent_runs=self._max_concurrent,
            live_pids_in_runs_dir=self._live_pids(),
            launched_pids_this_dashboard=self._live_launched(),
            audit_has_launch_for_pid=lambda pid, _e=experiment: self._audit_has_launch(_e, pid),
            stop_timeout_s=float(self._stop_timeout_s),
            has_pool_json=(exp_dir / "pool.json").is_file(),
            has_population_json=has_pop, budget_cap=cap, budget_used=used,
            request_max_runs=v.get("max_runs") if isinstance(v.get("max_runs"), int) else None,  # type: ignore[arg-type]
            request_generations=v.get("generations") if isinstance(v.get("generations"), int) else None,  # type: ignore[arg-type]
            experiment_process_running=running_pid is not None,
            experiment_process_pid=running_pid,
        )

    # ------------------------------------------------------------------- perform

    def perform(self, action: str, experiment: str, fields: Mapping[str, object], *,
                headers: Mapping[str, Sequence[str]]) -> ControlResult | Rejection:
        """See the module docstring. ``headers`` is accepted for the caller's convenience and
        is never written anywhere."""
        if action not in control.LAUNCH_ACTIONS:
            return Rejection(404, f"unsupported action {action!r}")
        try:
            control.validate_experiment_name(experiment, runs_dir_listing=self._listing)
        except control.InvalidExperimentName as e:
            return Rejection(404, str(e))

        with self._lock_for(experiment):
            safe_args = {k: v for k, v in fields.items()
                         if isinstance(k, str) and isinstance(v, (str, int, bool))}
            try:
                self._record(action, experiment, safe_args, "pending")
            except AuditWriteError as e:
                return Rejection(500, f"Audit_Log append failed: {e}")

            # Validate fields against the current experiment facts.
            exp_dir = self._exp_dir(experiment)
            complete, _ = self._complete_generations(exp_dir)
            cfg = self._read_json(exp_dir / "config.json") or {}
            gens = cfg.get("generations")
            try:
                valid = control.validate_fields(
                    action, fields, complete_generations=complete,
                    configured_generations=gens if isinstance(gens, int) else 0)
            except control.InvalidField as e:
                return self._reject(action, experiment, safe_args, Rejection(422, str(e)))

            state = self._gather_state(action, experiment, valid)
            rejection = control.check_preconditions(action, state)
            if rejection is not None:
                return self._reject(action, experiment, valid, rejection)
            return self._launch(action, experiment, valid)

    def _reject(self, action: str, experiment: str, args: Mapping[str, object],
                rejection: Rejection) -> Rejection:
        try:
            self._record(action, experiment, args, "rejected", reason=rejection.reason)
        except AuditWriteError:
            pass  # the rejection response is unchanged (Requirement 18.33)
        return rejection

    def _fail(self, action: str, experiment: str, args: Mapping[str, object], reason: str) -> Rejection:
        rej = Rejection(500, reason)
        try:
            self._record(action, experiment, args, "failed", reason=reason)
        except AuditWriteError:
            pass
        return rej

    def _launch(self, action: str, experiment: str, valid: Mapping[str, object]) -> ControlResult | Rejection:
        exp_dir = self._exp_dir(experiment)
        # A leftover Stop_Request must not stop the new run immediately (Requirement 18.37).
        stop_path = exp_dir / STOP_FILE
        try:
            stop_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            return self._fail(action, experiment, valid, f"could not delete leftover {STOP_FILE}: {e}")

        try:
            argv = control.build_orchestrator_argv(
                action,  # type: ignore[arg-type]
                runs_dir=self._runs_dir, experiment=experiment,
                dry_run=bool(valid.get("dry_run", False)),
                max_runs=valid.get("max_runs"), generations=valid.get("generations"),  # type: ignore[arg-type]
                python=self._python)
        except control.InvalidField as e:
            return self._fail(action, experiment, valid, str(e))

        env = dict(self._env) if self._env is not None else dict(os.environ)
        try:
            pid = self._launcher.launch(argv, cwd=self._repo_root, log_path=exp_dir / LOG_FILE,
                                        env=env, detached=True)
        except Exception as e:  # noqa: BLE001 - launcher errors and unopenable log both map to 500
            return self._fail(action, experiment, valid, f"launch failed: {e}")

        with self._registry_guard:
            self._launched.setdefault(experiment, []).append(
                LaunchedProcess(pid=pid, action=action, started_at_utc=self._now_iso()))
        body: dict[str, object] = {"pid": pid}
        try:
            self._record(action, experiment, valid, "launched", pid=pid)
        except AuditWriteError as e:
            body["audit_error"] = f"Audit_Log append failed: {e}"
        return ControlResult(200, body)

    # ------------------------------------------------------------------- queries

    def launched_pids(self, experiment: str) -> frozenset[int]:
        with self._registry_guard:
            return frozenset(p.pid for p in self._launched.get(experiment, []))

    def exit_code(self, experiment: str) -> int | None:
        with self._registry_guard:
            procs = list(self._launched.get(experiment, []))
        if not procs:
            return None
        return self._launcher.exit_code(procs[-1].pid)

    def control_log_tail(self, experiment: str, *, lines: int = 200) -> list[str]:
        try:
            control.validate_experiment_name(experiment, runs_dir_listing=self._listing)
            text = (self._exp_dir(experiment) / LOG_FILE).read_text(encoding="utf-8", errors="replace")
        except (OSError, control.InvalidExperimentName):
            return []
        tail = text.splitlines()[-lines:] if lines > 0 else []
        return control.mask_control_log(tail)

    def shutdown(self) -> None:
        """Report launched processes that are still alive. Never signals them (Requirement 18.31)."""
        with self._registry_guard:
            items = [(p.pid, exp) for exp, procs in self._launched.items() for p in procs]
        for pid, exp in items:
            try:
                alive = self._launcher.is_alive(pid)
            except Exception:  # noqa: BLE001
                alive = False
            if alive:
                print(f"control: process {pid} for experiment {exp!r} is still running "
                      "and was left running")
