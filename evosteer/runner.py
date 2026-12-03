"""Kiro invocation: run result types, command building and pure helpers."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable, Mapping, Protocol, Sequence

THROTTLE_MARKERS = ("ThrottlingException", "THROTTLING", "rate limit", "429")
AUTH_FAILURE_MARKERS = ("AuthenticationException", "not logged in", "kiro-cli login")
AUTH_MODES = ("api_key", "login", "auto")
THROTTLE_ERROR_TYPE = "ThrottlingException"
STREAM_JSON_FLAGS = ("--output-format", "stream-json")

# CSI: ESC [ params intermediates final.  OSC: ESC ] ... terminated by BEL or ESC \.
_ANSI_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
)


@dataclass(frozen=True)
class RunResult:
    stdout: str  # ANSI-stripped
    stderr: str  # ANSI-stripped
    code: int | None  # None on timeout
    seconds: float
    timed_out: bool
    credits: float | None = None
    error_type: str | None = None
    cancelled: bool = False  # stopped on request; never retried, cached or scored


@dataclass(frozen=True)
class RunnerConfig:
    binary: str = "kiro-cli"
    engine_flag: str = "--v3"
    agent_flag: str = "--agent"
    model_flag: str = "--model"
    model: str | None = None
    trust_flags: tuple[str, ...] = ("--trust-all-tools",)
    output_format: str = "text"  # "text" | "stream-json"
    extra_args: tuple[str, ...] = ()
    credit_regex: str | None = None
    env_passthrough: tuple[str, ...] = ("KIRO_API_KEY", "PATH", "SYSTEMROOT", "TEMP", "TMP")
    auth: str = "api_key"  # one of AUTH_MODES


def resolve_auth_mode(auth: str, environ: Mapping[str, str]) -> str:
    """Resolve `auto` to a concrete mode: api_key iff KIRO_API_KEY is non-empty, else login."""
    if auth == "auto":
        return "api_key" if environ.get("KIRO_API_KEY") else "login"
    return auth


@dataclass(frozen=True)
class RunStatus:
    ok: bool
    reason: str = ""


class Runner(Protocol):
    fingerprint: str

    def run(
        self,
        workdir: Path,
        prompt: str,
        *,
        agent: str,
        timeout: int,
        env: Mapping[str, str],
        prefix: Sequence[str] = (),
        cancel: "Callable[[], bool] | None" = None,
    ) -> RunResult: ...


def build_command(cfg: RunnerConfig, agent: str, prompt: str) -> list[str]:
    if not prompt:
        raise ValueError("prompt is empty")
    cmd = [cfg.binary, "chat", cfg.engine_flag, "--no-interactive", *cfg.trust_flags, cfg.agent_flag, agent]
    if cfg.model is not None:
        cmd += [cfg.model_flag, cfg.model]
    if cfg.output_format == "stream-json":
        cmd += list(STREAM_JSON_FLAGS)
    cmd += list(cfg.extra_args)
    cmd.append(prompt)
    return cmd


def strip_ansi(s: str) -> str:
    """Remove CSI and OSC escape sequences. Idempotent."""
    prev = None
    while prev != s:
        prev = s
        s = _ANSI_RE.sub("", s)
    return s


def parse_credits(text: str, pattern: str | None) -> float | None:
    """First match of pattern: first capture group if defined, else whole match; non-negative decimal or None."""
    if not pattern:
        return None
    try:
        m = re.search(pattern, text)
    except re.error:
        return None
    if m is None:
        return None
    raw = m.group(1) if m.re.groups >= 1 else m.group(0)
    if raw is None:
        return None
    try:
        d = Decimal(raw.strip())
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite() or d < 0:
        return None
    value = float(d)
    return value if math.isfinite(value) else None


def _is_run_error(rec: dict) -> bool:
    return any(rec.get(k) == "runError" for k in ("type", "event", "kind"))


def extract_error_type(stdout: str) -> str | None:
    """Return errorType of the first stream-json runError record in stdout, else None."""
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        candidates = []
        if _is_run_error(rec):
            candidates.append(rec)
        if isinstance(rec.get("runError"), dict):
            candidates.append(rec["runError"])
        for c in candidates:
            et = c.get("errorType")
            if isinstance(et, str) and et:
                return et
    return None


def build_env(
    passthrough: Sequence[str],
    base: Mapping[str, str],
    overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Allow-listed variables from base that are set, plus overrides."""
    env = {k: base[k] for k in passthrough if k in base}
    if overrides:
        env.update(overrides)
    return env


def classify_run(r: RunResult) -> RunStatus:
    if r.timed_out:
        return RunStatus(False, "agent_timeout")
    if r.error_type == THROTTLE_ERROR_TYPE or any(m in r.stderr for m in THROTTLE_MARKERS):
        return RunStatus(False, "throttled")
    if any(m in r.stderr for m in AUTH_FAILURE_MARKERS):
        return RunStatus(False, "auth_failed")
    if r.code != 0:
        return RunStatus(False, f"exit_{r.code}")
    return RunStatus(True, "")


# ---------------------------------------------------------------------------
# KiroRunner
# ---------------------------------------------------------------------------
import hashlib  # noqa: E402
import inspect  # noqa: E402
import os  # noqa: E402
import signal  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402


def _kill_tree(proc: "subprocess.Popen") -> None:
    """Kill proc and all its descendants."""
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


CANCEL_POLL_S = 0.2


def _wait_process(
    proc: "subprocess.Popen", timeout: float, cancel: Callable[[], bool] | None
) -> tuple["bytes | str | None", "bytes | str | None", bool, bool]:
    """Wait for proc; kill its tree on timeout or when cancel() turns True.

    Returns (stdout, stderr, timed_out, cancelled). Polls cancel every CANCEL_POLL_S seconds.
    """
    deadline = time.monotonic() + timeout
    out = err = None
    while True:
        if cancel is not None and cancel():
            _kill_tree(proc)
            cancelled, timed_out = True, False
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _kill_tree(proc)
            cancelled, timed_out = False, True
            break
        try:
            out, err = proc.communicate(timeout=min(CANCEL_POLL_S, remaining) if cancel else remaining)
            return out, err, False, False
        except subprocess.TimeoutExpired as e:
            out, err = e.stdout, e.stderr
    try:
        out, err = proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    return out, err, timed_out, cancelled


def call_runner(runner: object, *args, cancel: Callable[[], bool] | None = None, **kwargs) -> RunResult:
    """runner.run(...), passing `cancel` only when set and the runner's run() accepts it."""
    if cancel is not None:
        try:
            params = inspect.signature(runner.run).parameters  # type: ignore[attr-defined]
        except (TypeError, ValueError):
            params = {}
        if "cancel" in params or any(p.kind is p.VAR_KEYWORD for p in params.values()):
            kwargs["cancel"] = cancel
    return runner.run(*args, **kwargs)  # type: ignore[attr-defined]


def _text(data: "bytes | str | None") -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        data = data.decode("utf-8", errors="replace")
    return strip_ansi(data)


# ---------------------------------------------------------------------------
# Login probe
# ---------------------------------------------------------------------------
LOGIN_PROBE_ARGS = ("whoami", "-f", "json")
LOGIN_PROBE_TIMEOUT_S = 30

# design.md (verified on Windows): kiro-cli locates its session through the effective home
# (USERPROFILE/HOME), so passing LOCALAPPDATA/APPDATA through alone cannot authenticate an
# isolated run. They are still forwarded as redundant-but-harmless (verified exit 0).
AUTH_ENV_VARS = ("LOCALAPPDATA", "APPDATA")
# design.md (verified): the session lives in <home>/AppData/Local/kiro-cli/data.sqlite3;
# copying this file into a fake home yields exit 0 with logged-in JSON from `whoami -f json`.
# Linux/macOS XDG_DATA_HOME lookup is NOT verified.
AUTH_DATA_RELATIVE_PATH = Path("AppData/Local/kiro-cli/data.sqlite3")


@dataclass(frozen=True)
class LoginProbeResult:
    ok: bool
    provider: str | None
    message: str


def parse_login_probe(code: int | None, stdout: str, timed_out: bool) -> LoginProbeResult:
    """ok only for exit 0 and a JSON object with a non-empty `accountType`. Never reads `email`."""
    if timed_out:
        return LoginProbeResult(False, None, "login probe timed out; run kiro-cli login")
    if code != 0:
        return LoginProbeResult(False, None, f"login probe exited with code {code}; run kiro-cli login")
    try:
        data = json.loads(stdout)
    except (ValueError, TypeError):
        return LoginProbeResult(False, None, "login probe output is not valid JSON; run kiro-cli login")
    if not isinstance(data, dict):
        return LoginProbeResult(False, None, "login probe output is not a JSON object; run kiro-cli login")
    account_type = data.get("accountType")
    if not isinstance(account_type, str) or not account_type:
        return LoginProbeResult(False, None, "not logged in; run kiro-cli login")
    provider = data.get("provider")
    provider = provider if isinstance(provider, str) and provider else None
    return LoginProbeResult(True, provider, "logged in")


def run_login_probe(
    binary: str, env: Mapping[str, str], timeout: int = LOGIN_PROBE_TIMEOUT_S
) -> LoginProbeResult:
    """Run `<binary> whoami -f json` (no shell, stdin closed) and classify the outcome."""
    try:
        p = subprocess.run(
            [binary, *LOGIN_PROBE_ARGS],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
            shell=False,
            env=dict(env),
        )
    except subprocess.TimeoutExpired:
        return parse_login_probe(None, "", True)
    except OSError as e:
        return LoginProbeResult(False, None, f"cannot launch {binary!r}: {e}")
    return parse_login_probe(p.returncode, _text(p.stdout), False)


class KiroRunner:
    """Runs kiro-cli as a subprocess (no shell)."""

    def __init__(self, cfg: RunnerConfig):
        self.cfg = cfg
        self.version = self._capture_version()
        self.fingerprint = hashlib.sha256(
            "\0".join([self.version, cfg.agent_flag, cfg.model or "", cfg.engine_flag]).encode("utf-8")
        ).hexdigest()[:16]

    def _capture_version(self) -> str:
        try:
            p = subprocess.run(
                [self.cfg.binary, "--version"],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=30,
                check=False,
                env=build_env(self.cfg.env_passthrough, os.environ),
            )
            return _text(p.stdout).strip() or _text(p.stderr).strip() or "unknown"
        except (OSError, subprocess.SubprocessError):
            return "unknown"

    def run(
        self,
        workdir: Path,
        prompt: str,
        *,
        agent: str,
        timeout: int,
        env: Mapping[str, str],
        prefix: Sequence[str] = (),
        cancel: Callable[[], bool] | None = None,
    ) -> RunResult:
        cmd = [*prefix, *build_command(self.cfg, agent, prompt)]
        kwargs: dict = {}
        if sys.platform != "win32":
            kwargs["start_new_session"] = True
        start = time.monotonic()
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(workdir),
                env=dict(env),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                **kwargs,
            )
        except OSError as e:
            return RunResult("", strip_ansi(f"failed to launch: {e}"), 127, time.monotonic() - start, False)
        out, err, timed_out, cancelled = _wait_process(proc, timeout, cancel)
        seconds = time.monotonic() - start
        stdout, stderr = _text(out), _text(err)
        credits = parse_credits(stdout + "\n" + stderr, self.cfg.credit_regex) if self.cfg.credit_regex else None
        error_type = extract_error_type(stdout) if self.cfg.output_format == "stream-json" else None
        return RunResult(
            stdout=stdout,
            stderr=stderr,
            code=None if (timed_out or cancelled) else proc.returncode,
            seconds=seconds,
            timed_out=timed_out,
            credits=credits,
            error_type=error_type,
            cancelled=cancelled,
        )


# ---------------------------------------------------------------------------
# FakeRunner
# ---------------------------------------------------------------------------
import threading  # noqa: E402
from dataclasses import field  # noqa: E402
from typing import Callable  # noqa: E402


@dataclass
class FakeOutcome:
    files: Mapping[str, str] = field(default_factory=dict)  # written into workdir to simulate edits
    stdout: str = ""
    code: int | None = 0
    timed_out: bool = False
    stderr: str = ""

    @classmethod
    def write_files(cls, files: Mapping[str, str], **kw) -> "FakeOutcome":
        return cls(files=dict(files), **kw)

    @classmethod
    def exit(cls, code: int | None = 0, **kw) -> "FakeOutcome":
        return cls(code=code, **kw)


@dataclass(frozen=True)
class FakeCall:
    listing: tuple[str, ...]  # relative posix paths of files present before any scripted write
    prompt: str
    agent: str


def _fake_target(root: Path, rel: str) -> Path:
    """Resolve rel under root, rejecting absolute or escaping paths."""
    p = Path(rel)
    if not rel or p.is_absolute() or p.drive or p.root or rel.startswith(("/", "\\")):
        raise ValueError(f"FakeRunner: scripted path must be relative and inside the workdir: {rel!r}")
    target = (root / p).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise ValueError(f"FakeRunner: scripted path escapes the workdir: {rel!r}") from None
    if target == root:
        raise ValueError(f"FakeRunner: scripted path does not name a file: {rel!r}")
    return target


class FakeRunner:
    """Scripted Runner: no subprocess, applies scripted file edits and returns scripted output."""

    fingerprint = "fake-v1"

    def __init__(self, script: Callable[[Path, str, str], FakeOutcome], delay_s: float = 0.0):
        self.script = script
        self.delay_s = delay_s  # simulated run time; interruptible through `cancel`
        self.calls: list[FakeCall] = []
        self.kills = 0  # runs stopped because cancel() turned True
        self._lock = threading.Lock()

    def run(
        self,
        workdir: Path,
        prompt: str,
        *,
        agent: str,
        timeout: int,
        env: Mapping[str, str],
        prefix: Sequence[str] = (),
        cancel: Callable[[], bool] | None = None,
    ) -> RunResult:
        start = time.monotonic()
        end = start + self.delay_s
        while True:
            if cancel is not None and cancel():
                with self._lock:
                    self.kills += 1
                return RunResult("", "", None, time.monotonic() - start, False, cancelled=True)
            left = end - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(CANCEL_POLL_S / 4, left))
        root = Path(workdir).resolve()
        listing = tuple(
            sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
        )
        outcome = self.script(Path(workdir), prompt, agent)
        targets = [(_fake_target(root, rel), text) for rel, text in outcome.files.items()]
        self.calls.append(FakeCall(listing, prompt, agent))
        for target, text in targets:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="")
        return RunResult(
            stdout=outcome.stdout,
            stderr=outcome.stderr,
            code=outcome.code,
            seconds=max(0.0, time.monotonic() - start),
            timed_out=outcome.timed_out,
            credits=None,
        )
