"""Per-experiment run lock shared by the service and the dashboard (IMP-07).

File: ``<exp_dir>/run.lock``, JSON ``{"pid", "started_at", "token"}``. ``pid`` and
``started_at`` (ISO-8601 UTC creation time of that process) are what the dashboard reads
(``evosteer.dashboard.control.parse_run_lock``); ``token`` is a random nonce that tells two
holders in the same process apart. The stop file ``STOP_REQUESTED`` is written by the dashboard.

Only stdlib-only dashboard modules (``control``, ``process_launcher``) are imported.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .dashboard import control
from .dashboard.process_launcher import OsProcessLauncher

LOCK_FILE = "run.lock"
STOP_FILE = "STOP_REQUESTED"

log = logging.getLogger(__name__)

_held: dict[str, str] = {}  # resolved lock path -> token held by this process
_held_guard = threading.Lock()
_launcher = OsProcessLauncher()


class RunLockError(Exception):
    """The experiment is locked by another run."""


def _now_iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None


def _is_stale(lock: control.RunLock) -> bool:
    try:
        alive = _launcher.is_alive(lock.pid)
        created = _launcher.creation_time(lock.pid) if alive else None
    except Exception:  # noqa: BLE001
        return False  # cannot tell: treat as held
    return control.lock_liveness(lock, True, is_alive=alive, creation_time=created,
                                 now=0.0) == "stale"


class RunLock:
    """A held lock. Use as a context manager or call ``release()``."""

    def __init__(self, exp_dir: Path, path: Path, token: str) -> None:
        self.exp_dir, self.path, self.token = exp_dir, path, token
        self.stop_path = exp_dir / STOP_FILE
        self._released = False

    def stop_requested(self) -> bool:
        return self.stop_path.exists()

    def release(self) -> None:
        """Delete the lock and the stop file, only if the lock is still ours."""
        if self._released:
            return
        self._released = True
        key = str(self.path)
        with _held_guard:
            if _held.get(key) == self.token:
                del _held[key]
        try:
            doc = json.loads(self.path.read_text(encoding="utf-8"))
            mine = isinstance(doc, dict) and doc.get("token") == self.token
        except (OSError, ValueError):
            mine = False
        if not mine:
            return
        for p in (self.stop_path, self.path):
            try:
                p.unlink()
            except OSError:
                pass

    def __enter__(self) -> "RunLock":
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def acquire(exp_dir: Path) -> RunLock:
    """Take the exclusive lock or raise RunLockError naming the holder. A stale lock is replaced."""
    exp_dir = Path(exp_dir)
    path = exp_dir / LOCK_FILE
    key = str(path.resolve())
    pid = os.getpid()
    try:
        created = _launcher.creation_time(pid)
    except Exception:  # noqa: BLE001
        created = None
    started = _now_iso(created if created is not None else time.time())
    token = secrets.token_hex(8)
    payload = json.dumps({"pid": pid, "started_at": started, "token": token}, sort_keys=True)
    for _ in range(3):
        with _held_guard:
            if key in _held:
                raise RunLockError(
                    f"experiment is already running in this process (pid {pid}); lock {path}")
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                fd = None
            if fd is not None:
                try:
                    os.write(fd, payload.encode("utf-8"))
                finally:
                    os.close(fd)
                _held[key] = token
                lock = RunLock(exp_dir, path, token)
                try:  # a stop file older than the lock cannot be meant for this run
                    lock.stop_path.unlink()
                except OSError:
                    pass
                return lock
        text = _read(path)
        if text is None:
            continue  # released between our attempts
        parsed = control.parse_run_lock(text)
        if parsed is None:
            raise RunLockError(f"{path} cannot be parsed; remove it manually if no run is active")
        if parsed.pid == pid or not _is_stale(parsed):
            if parsed.pid != pid:
                raise RunLockError(
                    f"experiment is locked by another run (pid {parsed.pid}, "
                    f"started {parsed.started_at}); lock {path}")
            # Our pid but not in _held: left by an earlier holder in this process that never released.
        log.warning("replacing stale run lock %s (pid %s)", path, parsed.pid)
        if _read(path) == text:  # do not delete a lock another process just took
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as e:
                raise RunLockError(f"cannot remove stale lock {path}: {e}") from e
    raise RunLockError(f"could not take lock {path}")
