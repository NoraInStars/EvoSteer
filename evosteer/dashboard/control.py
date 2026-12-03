"""Pure Control_Module: every Control_Mode decision as a side-effect-free function.

No network, subprocess, file, environment or clock access. Every fact (process
liveness, creation time, current time, directory listing) is an argument. This
module imports nothing from ``reader``, ``server``, ``run_controller`` or
``process_launcher`` and nothing outside the standard library.
"""

from __future__ import annotations

import hmac
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Literal, Mapping, Sequence

MASK_STRING = "***KIRO_API_KEY***"
MAX_EXPERIMENT_NAME_LENGTH = 128
MAX_BODY_BYTES = 4096
STALE_CREATION_TOLERANCE_S = 5.0

ACTIONS = ("start", "resume", "stop", "force-stop", "eval-heldout", "remove-stale-lock")
LAUNCH_ACTIONS = ("start", "resume", "eval-heldout")

_SUBCOMMAND = {"start": "run", "resume": "resume", "eval-heldout": "eval-heldout"}
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")


class InvalidExperimentName(ValueError):
    """The experiment name is not acceptable (Requirement 18.7)."""


class InvalidField(ValueError):
    """A request field, or an argv input, is invalid (Requirements 18.10, 15.15)."""

    def __init__(self, field_name: str, message: str | None = None) -> None:
        self.field = field_name
        super().__init__(message or f"invalid field {field_name!r}")


# --------------------------------------------------------------------------- names


def validate_experiment_name(name: str, *, runs_dir_listing: Callable[[], frozenset[str]]) -> str:
    """Return ``name`` if valid, else raise InvalidExperimentName (Requirement 18.7)."""
    if not isinstance(name, str) or name == "":
        raise InvalidExperimentName("empty experiment name")
    if len(name) > MAX_EXPERIMENT_NAME_LENGTH:
        raise InvalidExperimentName("experiment name too long")
    if "/" in name or "\\" in name:
        raise InvalidExperimentName("experiment name contains a path separator")
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise InvalidExperimentName("experiment name contains a control character")
    if name in (".", ".."):
        raise InvalidExperimentName("experiment name is a dot segment")
    if name.startswith("-"):
        raise InvalidExperimentName("experiment name starts with '-'")
    if name not in runs_dir_listing():
        raise InvalidExperimentName("unknown experiment")
    return name


# ------------------------------------------------------------ origin / host / token


def _header_values(headers: Mapping[str, Sequence[str]], name: str) -> list[str]:
    out: list[str] = []
    lname = name.lower()
    for k, v in headers.items():
        if isinstance(k, str) and k.lower() == lname:
            if isinstance(v, str):
                out.append(v)
            else:
                out.extend(v)
    return out


def _parse_port(text: str) -> int | None:
    if not text or not text.isascii() or not text.isdigit():
        return None
    return int(text)


def _split_host_port(text: str) -> tuple[str, int] | None:
    host, sep, port = text.rpartition(":")
    if not sep:
        return None
    p = _parse_port(port)
    if p is None:
        return None
    host = host.lower()
    if host not in _LOOPBACK_HOSTS:
        return None
    return host, p


def check_origin_host(headers: Mapping[str, Sequence[str]], *, bound_port: int) -> bool:
    """True only for exactly one matching loopback Origin and exactly one matching Host."""
    origins = _header_values(headers, "Origin")
    hosts = _header_values(headers, "Host")
    if len(origins) != 1 or len(hosts) != 1:
        return False
    origin, host = origins[0], hosts[0]
    if not origin.lower().startswith("http://"):
        return False
    o = _split_host_port(origin[len("http://"):])
    h = _split_host_port(host)
    if o is None or h is None:
        return False
    return o[0] == h[0] and o[1] == bound_port and h[1] == bound_port


def check_token(header_values: Sequence[str], expected: str) -> bool:
    """True only for exactly one header value equal to ``expected`` (constant-time compare)."""
    if isinstance(header_values, str) or len(header_values) != 1:
        return False
    got = header_values[0]
    if not isinstance(got, str) or not isinstance(expected, str):
        return False
    return hmac.compare_digest(got.encode("utf-8"), expected.encode("utf-8"))


# ---------------------------------------------------------------------------- lock


@dataclass(frozen=True)
class RunLock:
    pid: int
    started_at: str  # ISO 8601, as stored


def format_run_lock(lock: RunLock) -> str:
    return json.dumps({"pid": lock.pid, "started_at": lock.started_at}, sort_keys=True)


def parse_run_lock(text: str) -> RunLock | None:
    """None for empty, invalid JSON, or JSON without an integer ``pid``. Never raises."""
    try:
        if not isinstance(text, str) or not text.strip():
            return None
        doc = json.loads(text)
        if not isinstance(doc, dict):
            return None
        pid = doc.get("pid")
        if isinstance(pid, bool) or not isinstance(pid, int):
            return None
        started = doc.get("started_at")
        return RunLock(pid=pid, started_at=started if isinstance(started, str) else "")
    except Exception:  # noqa: BLE001 - total by contract
        return None


LockState = Literal["absent", "live", "stale", "unparseable"]


def _iso_to_epoch(text: str) -> float | None:
    try:
        s = text.strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:  # noqa: BLE001
        return None


def lock_liveness(lock: RunLock | None, parsed_ok: bool, *, is_alive: bool,
                  creation_time: float | None, now: float) -> LockState:
    """Classify a Run_Lock from explicit facts (Requirements 2.16, 2.17, 18.40, 18.41)."""
    if not parsed_ok:
        return "unparseable"
    if lock is None:
        return "absent"
    if creation_time is not None:
        started = _iso_to_epoch(lock.started_at)
        if started is not None and abs(creation_time - started) > STALE_CREATION_TOLERANCE_S:
            return "stale"
    return "live" if is_alive else "stale"


# ---------------------------------------------------------------------------- argv


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def build_orchestrator_argv(action: Literal["start", "resume", "eval-heldout"], *, runs_dir: Path,
                            experiment: str, dry_run: bool = False, max_runs: int | None = None,
                            generations: int | None = None, python: str = sys.executable) -> list[str]:
    """Build the Orchestrator argument list, or raise InvalidField and build nothing."""
    if action not in _SUBCOMMAND:
        raise InvalidField("action", f"action {action!r} does not launch an Orchestrator")
    try:
        validate_experiment_name(experiment, runs_dir_listing=lambda: frozenset({experiment}))
    except InvalidExperimentName as e:
        raise InvalidField("experiment", str(e)) from e
    if not isinstance(runs_dir, Path) or not runs_dir.is_absolute():
        raise InvalidField("runs_dir", "runs_dir must be an absolute path")
    if not isinstance(dry_run, bool):
        raise InvalidField("dry_run", "dry_run must be a boolean")
    if action != "resume" and (max_runs is not None or generations is not None):
        raise InvalidField("max_runs" if max_runs is not None else "generations",
                           "only resume accepts max_runs and generations")
    if max_runs is not None and not (_is_int(max_runs) and 1 <= max_runs <= 100000):
        raise InvalidField("max_runs", "max_runs must be an integer from 1 to 100000")
    if generations is not None and not (_is_int(generations) and 1 <= generations <= 1000):
        raise InvalidField("generations", "generations must be an integer from 1 to 1000")
    argv = [python, "-m", "evosteer.cli", _SUBCOMMAND[action], "--runs-dir", str(runs_dir), experiment]
    if dry_run:
        argv.append("--dry-run")
    if max_runs is not None:
        argv += ["--max-runs", str(max_runs)]
    if generations is not None:
        argv += ["--generations", str(generations)]
    return argv


# -------------------------------------------------------------------------- fields

# field name -> (type, range-or-None). Range is (min, max) for ints.
FIELD_SPECS: Mapping[str, Mapping[str, tuple[type, object]]] = {
    "start": {"confirm_remaining": (int, None), "dry_run": (bool, None)},
    "resume": {"confirm_remaining": (int, None), "dry_run": (bool, None),
               "max_runs": (int, (1, 100000)), "generations": (int, (1, 1000))},
    "eval-heldout": {"confirm_remaining": (int, None), "dry_run": (bool, None)},
    "stop": {},
    "force-stop": {"confirm_experiment": (str, None)},
    "remove-stale-lock": {"confirm_experiment": (str, None)},
}

_INT_RE = re.compile(r"^-?[0-9]+$")


def _coerce_int(name: str, v: object) -> int:
    if isinstance(v, bool):
        raise InvalidField(name, f"field {name!r} must be an integer")
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.isascii() and _INT_RE.match(v):
        return int(v)
    raise InvalidField(name, f"field {name!r} must be an integer")


def validate_fields(action: str, fields: Mapping[str, object], *, complete_generations: int,
                    configured_generations: int) -> dict[str, object]:
    """Validate and coerce request fields, or raise InvalidField naming the first offender."""
    spec = FIELD_SPECS.get(action)
    if spec is None:
        raise InvalidField("action", f"unknown action {action!r}")
    out: dict[str, object] = {}
    for name, value in fields.items():
        if name not in spec:
            raise InvalidField(name, f"unknown field {name!r}")
        typ, rng = spec[name]
        if typ is bool:
            if value is True or value == "true":
                out[name] = True
            elif value is False or value == "false":
                out[name] = False
            else:
                raise InvalidField(name, f"field {name!r} must be true or false")
        elif typ is int:
            n = _coerce_int(name, value)
            if rng is not None:
                lo, hi = rng  # type: ignore[misc]
                if not lo <= n <= hi:
                    raise InvalidField(name, f"field {name!r} must be from {lo} to {hi}")
                if name == "generations" and n < complete_generations:
                    raise InvalidField(
                        name, f"field {name!r} must not be less than the {complete_generations} "
                              "complete generations")
            out[name] = n
        else:
            if not isinstance(value, str):
                raise InvalidField(name, f"field {name!r} must be a string")
            out[name] = value
    return out


def remaining_runs(*, used: int, cap: int) -> int:
    return max(cap - used, 0)


# ------------------------------------------------------------------- preconditions


@dataclass(frozen=True)
class Rejection:
    status: int  # 403/404/409/422/413/500
    reason: str


@dataclass(frozen=True)
class ControlState:
    """Facts about one experiment at request time, gathered by the caller."""

    experiment: str = ""
    lock_state: LockState = "absent"
    lock: RunLock | None = None
    stop_request_exists: bool = False
    stop_request_age_s: float | None = None
    complete_generations: int = 0
    configured_generations: int = 0
    confirm_remaining: int | None = None
    confirm_experiment: str | None = None
    max_concurrent_runs: int = 1
    live_pids_in_runs_dir: frozenset[int] = frozenset()
    launched_pids_this_dashboard: frozenset[int] = frozenset()
    audit_has_launch_for_pid: Callable[[int], bool] = field(default=lambda pid: False)
    stop_timeout_s: float = 60.0
    # Additional facts needed by the start/resume/eval-heldout checks.
    has_pool_json: bool = True
    has_population_json: bool = False
    budget_cap: int = 0
    budget_used: int = 0
    request_max_runs: int | None = None
    request_generations: int | None = None
    experiment_process_running: bool = False  # a process launched by this Dashboard has not exited
    experiment_process_pid: int | None = None


def _lock_description(state: ControlState) -> str:
    if state.lock is None:
        return ""
    return f" (pid {state.lock.pid}, started {state.lock.started_at})"


def _launch_checks(action: str, s: ControlState) -> Rejection | None:
    # 18.21: already running (takes precedence over the per-experiment limit).
    if s.lock_state == "live":
        return Rejection(409, f"a run is already live for this experiment{_lock_description(s)}")
    if s.experiment_process_running:
        pid = s.experiment_process_pid
        return Rejection(409, "a process launched by this Dashboard has not exited"
                              + (f" (pid {pid})" if pid is not None else ""))
    # 18.40: stale or unparseable lock blocks.
    if s.lock_state == "stale":
        return Rejection(409, "run.lock is stale; remove it with remove-stale-lock before launching")
    if s.lock_state == "unparseable":
        return Rejection(409, "run.lock cannot be parsed; remove it manually before launching")

    # Action-specific preconditions.
    if action == "start":
        if not s.has_pool_json:
            return Rejection(409, "pool.json is missing; run 'python -m evosteer.cli init' first")
        if s.has_population_json:
            return Rejection(409, "the run already exists; resume it instead")
    elif action == "resume":
        if not s.has_population_json:
            return Rejection(409, "no population.json exists in any generation directory; nothing to resume")
        effective = s.request_generations if s.request_generations is not None else s.configured_generations
        if s.complete_generations >= effective:
            return Rejection(409, f"{s.complete_generations} generations are already complete "
                                  f"(effective generations: {effective})")
    elif action == "eval-heldout":
        if s.complete_generations < 1:
            return Rejection(409, "held-out evaluation needs at least one completed generation")

    # 18.9: confirm_remaining.
    cap = s.request_max_runs if (action == "resume" and s.request_max_runs is not None) else s.budget_cap
    remaining = remaining_runs(used=s.budget_used, cap=cap)
    if s.confirm_remaining is None:
        return Rejection(422, "confirm_remaining is required and must be an integer")
    if s.confirm_remaining != remaining:
        return Rejection(409, f"confirm_remaining does not match the remaining run count ({remaining})")
    if action in ("start", "resume") and remaining == 0:
        return Rejection(409, "the remaining run count is 0")

    # 18.30: concurrency across the Runs_Directory.
    pids = set(s.live_pids_in_runs_dir) | set(s.launched_pids_this_dashboard)
    if len(pids) >= s.max_concurrent_runs:
        return Rejection(409, f"the limit of {s.max_concurrent_runs} concurrent runs is reached")
    return None


def check_preconditions(action: str, state: ControlState) -> Rejection | None:
    """Return None to proceed, or the Rejection for the first failed precondition."""
    if action in LAUNCH_ACTIONS:
        return _launch_checks(action, state)

    if action == "stop":
        if state.lock_state != "live":
            return Rejection(409, "no run is active")
        return None

    if action == "force-stop":
        if state.lock_state != "live" or state.lock is None:
            return Rejection(409, "no run is active")
        if not state.stop_request_exists or state.stop_request_age_s is None:
            return Rejection(409, "no stop request exists; request a stop first")
        if state.stop_request_age_s < state.stop_timeout_s:
            left = int(-(-(state.stop_timeout_s - state.stop_request_age_s) // 1))
            return Rejection(409, f"the stop timeout has not elapsed; {left} seconds remain")
        if state.confirm_experiment != state.experiment:
            return Rejection(409, "confirm_experiment must equal the experiment name")
        if not state.audit_has_launch_for_pid(state.lock.pid):
            return Rejection(409, "the process was not launched by the Dashboard and must be stopped manually")
        return None

    if action == "remove-stale-lock":
        if state.lock_state != "stale" or state.lock is None:
            return Rejection(409, "no stale run.lock exists")
        if state.confirm_experiment != state.experiment:
            return Rejection(409, "confirm_experiment must equal the experiment name")
        if not state.audit_has_launch_for_pid(state.lock.pid):
            return Rejection(409, "the lock was not created by a Dashboard launch and must be removed manually")
        return None

    return Rejection(404, f"unknown action {action!r}")


# ------------------------------------------------------------------------- audit


@dataclass(frozen=True)
class AuditRecord:
    time_utc: str  # ISO 8601
    action: str
    experiment: str
    arguments: Mapping[str, object]  # validated arguments only; never a header, token or env var
    outcome: Literal["pending", "rejected", "launched", "stopped", "killed", "removed", "failed"]
    reason: str | None = None
    pid: int | None = None


def audit_record(**kwargs) -> AuditRecord:
    """Build one immutable AuditRecord from keyword arguments."""
    return AuditRecord(**kwargs)


# ----------------------------------------------------------------------- masking

_KEY_RE = re.compile(r"(KIRO_API_KEY[=:])\S*")


def mask_control_log(lines: Iterable[str]) -> list[str]:
    """Mask text after ``KIRO_API_KEY=`` / ``KIRO_API_KEY:`` on each line, before escaping."""
    return [_KEY_RE.sub(lambda m: m.group(1) + MASK_STRING, line) for line in lines]
