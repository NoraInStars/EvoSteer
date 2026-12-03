"""The injectable process boundary for Control_Mode.

``ProcessLauncher`` is the Protocol that ``RunController`` and the server are
written against. ``FakeProcessLauncher`` is the test double: it starts no process.
``OsProcessLauncher`` is the real implementation and the only module allowed to
import ``subprocess`` or call ``os.kill`` / ``os.killpg`` / ``taskkill``.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

_IS_WINDOWS = sys.platform == "win32"

# Windows process creation flags and API constants.
_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
# Seconds between 1601-01-01 (FILETIME epoch) and 1970-01-01.
_FILETIME_EPOCH_OFFSET_S = 11644473600


@runtime_checkable
class ProcessLauncher(Protocol):
    def launch(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        log_path: Path,
        env: Mapping[str, str],
        detached: bool,
    ) -> int:
        """Start argv without a shell, stdin closed, stdout/stderr appended to
        log_path, detached per Requirement 18.24. Returns the new pid."""
        ...

    def is_alive(self, pid: int) -> bool: ...

    def creation_time(self, pid: int) -> float | None:
        """None when the platform or launcher cannot determine it (Requirement 18.41)."""
        ...

    def kill_tree(self, pid: int) -> None:
        """Raises OSError (or CalledProcessError) on failure; the caller checks
        is_alive afterward."""
        ...

    def exit_code(self, pid: int) -> int | None:
        """None while still running or if this launcher never tracked pid."""
        ...


@dataclass(frozen=True)
class LaunchRecord:
    pid: int
    argv: tuple[str, ...]
    cwd: Path
    detached: bool
    log_path: Path | None = None


class FakeProcessLauncher:
    """Test double. Starts no process and touches no file.

    ``launch`` records the call and returns an incrementing fake pid that is
    alive. ``kill_tree`` records the pid and marks it dead unless
    ``kill_raises`` or ``kill_leaves_alive`` is set.
    """

    def __init__(self, *, first_pid: int = 1000) -> None:
        self._next_pid = first_pid
        self.launches: list[LaunchRecord] = []
        self.kills: list[int] = []
        self.launch_error: Exception | None = None
        self.kill_raises: Exception | None = None
        self.kill_leaves_alive: bool = False
        self._alive: dict[int, bool] = {}
        self._creation_times: dict[int, float | None] = {}
        self._exit_codes: dict[int, int | None] = {}

    # -- Protocol -----------------------------------------------------------
    def launch(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        log_path: Path,
        env: Mapping[str, str],
        detached: bool,
    ) -> int:
        if self.launch_error is not None:
            raise self.launch_error
        pid = self._next_pid
        self._next_pid += 1
        self.launches.append(
            LaunchRecord(
                pid=pid,
                argv=tuple(argv),
                cwd=Path(cwd),
                detached=detached,
                log_path=Path(log_path),
            )
        )
        self._alive[pid] = True
        return pid

    def is_alive(self, pid: int) -> bool:
        return self._alive.get(pid, False)

    def creation_time(self, pid: int) -> float | None:
        return self._creation_times.get(pid)

    def kill_tree(self, pid: int) -> None:
        self.kills.append(pid)
        if self.kill_raises is not None:
            raise self.kill_raises
        if not self.kill_leaves_alive:
            self._alive[pid] = False

    def exit_code(self, pid: int) -> int | None:
        if self._alive.get(pid, False):
            return None
        return self._exit_codes.get(pid)

    # -- Test controls ------------------------------------------------------
    def set_alive(self, pid: int, alive: bool) -> None:
        self._alive[pid] = alive

    def set_creation_time(self, pid: int, value: float | None) -> None:
        self._creation_times[pid] = value

    def set_exit_code(self, pid: int, code: int | None, *, finished: bool = True) -> None:
        """Set the exit code; by default also marks the process as no longer alive."""
        self._exit_codes[pid] = code
        if finished:
            self._alive[pid] = False


def windows_kill_argv(pid: int) -> list[str]:
    """The argument list used to kill a process tree on Windows (no shell)."""
    return ["taskkill", "/T", "/F", "/PID", str(int(pid))]


class OsProcessLauncher:
    """Real process launcher using only the standard library."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._procs: dict[int, subprocess.Popen] = {}
        self._exit_codes: dict[int, int] = {}

    # -- launch -------------------------------------------------------------
    def launch(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        log_path: Path,
        env: Mapping[str, str],
        detached: bool,
    ) -> int:
        kwargs: dict = {}
        if detached:
            if _IS_WINDOWS:
                kwargs["creationflags"] = _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP
            else:
                kwargs["start_new_session"] = True
        # Raises OSError if the Control_Log cannot be opened; nothing is started then.
        with open(log_path, "ab") as log_fh:
            proc = subprocess.Popen(
                list(argv),
                cwd=str(cwd),
                env=dict(env) if env else None,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=log_fh,
                close_fds=True,
                shell=False,
                **kwargs,
            )
        with self._lock:
            self._procs[proc.pid] = proc
        return proc.pid

    # -- tracked-process helpers --------------------------------------------
    def _poll_tracked(self, pid: int) -> tuple[bool, bool]:
        """Return (tracked, alive). Records the exit code once a tracked process ends."""
        with self._lock:
            proc = self._procs.get(pid)
        if proc is None:
            return False, False
        code = proc.poll()
        if code is None:
            return True, True
        with self._lock:
            self._exit_codes.setdefault(pid, code)
        return True, False

    # -- liveness -----------------------------------------------------------
    def is_alive(self, pid: int) -> bool:
        if not isinstance(pid, int) or pid <= 0:
            return False
        tracked, alive = self._poll_tracked(pid)
        if tracked:
            return alive
        if _IS_WINDOWS:
            return _windows_is_alive(pid)
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return not _posix_is_zombie(pid)

    def creation_time(self, pid: int) -> float | None:
        if not isinstance(pid, int) or pid <= 0:
            return None
        try:
            if _IS_WINDOWS:
                return _windows_creation_time(pid)
            if sys.platform.startswith("linux"):
                return _linux_creation_time(pid)
        except Exception:
            return None
        return None

    # -- kill ---------------------------------------------------------------
    def kill_tree(self, pid: int) -> None:
        if _IS_WINDOWS:
            subprocess.run(
                windows_kill_argv(pid),
                check=True,
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            os.killpg(pid, signal.SIGKILL)

    def exit_code(self, pid: int) -> int | None:
        tracked, alive = self._poll_tracked(pid)
        if not tracked or alive:
            return None
        with self._lock:
            return self._exit_codes.get(pid)


# -- platform helpers ---------------------------------------------------------
def _posix_is_zombie(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            data = fh.read().decode("ascii", "replace")
        return data[data.rindex(")") + 2 :].startswith("Z")
    except (OSError, ValueError):
        return False


def _linux_creation_time(pid: int) -> float | None:
    with open(f"/proc/{pid}/stat", "rb") as fh:
        data = fh.read().decode("ascii", "replace")
    # Fields after the ")" that closes comm; starttime is field 22 overall,
    # i.e. index 19 once pid and comm are removed.
    fields = data[data.rindex(")") + 2 :].split()
    start_ticks = int(fields[19])
    btime = None
    with open("/proc/stat", "rb") as fh:
        for line in fh.read().decode("ascii", "replace").splitlines():
            if line.startswith("btime "):
                btime = int(line.split()[1])
                break
    if btime is None:
        return None
    return btime + start_ticks / os.sysconf("SC_CLK_TCK")


def _windows_api():
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    k32.GetProcessTimes.restype = wintypes.BOOL
    return ctypes, wintypes, k32


def _windows_is_alive(pid: int) -> bool:
    try:
        ctypes, wintypes, k32 = _windows_api()
        handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            # Access denied means the process exists; anything else means it does not.
            return ctypes.get_last_error() == 5
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == _STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return False


def _windows_creation_time(pid: int) -> float | None:
    ctypes, wintypes, k32 = _windows_api()
    handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        ok = k32.GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        )
        if not ok:
            return None
        ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
        return ticks / 10_000_000 - _FILETIME_EPOCH_OFFSET_S
    finally:
        k32.CloseHandle(handle)
