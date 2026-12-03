"""Hidden-test scoring via pytest + JUnit XML."""

from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from enum import Enum

from .runner import _kill_tree, build_env
from .sandbox import Sandbox, Workspace
from .tasks import Task

MAX_MESSAGES = 20
MAX_MESSAGE_CHARS = 500
_PYTEST_ENV_KEYS = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "APPDATA")  # APPDATA: Windows user-site (pytest deps)


class Status(str, Enum):
    OK = "ok"
    HARNESS_ERROR = "harness_error"


@dataclass(frozen=True)
class ScoreResult:
    status: Status
    passed: int
    failed: int  # failures + errors
    skipped: int
    total: int
    score: float | None
    reason: str = ""
    failure_messages: tuple[str, ...] = ()


def _harness_error(reason: str) -> ScoreResult:
    return ScoreResult(Status.HARNESS_ERROR, 0, 0, 0, 0, None, reason, ())


def parse_junit(xml_text: str) -> tuple[int, int, int, tuple[str, ...]]:
    """Return (passed, failed, skipped, messages). Raises ET.ParseError on bad XML."""
    root = ET.fromstring(xml_text)
    passed = failed = skipped = 0
    messages: list[str] = []
    for case in root.iter("testcase"):
        bad = [c for c in case if c.tag in ("failure", "error")]
        if bad:
            failed += 1
            if len(messages) < MAX_MESSAGES:
                node = bad[0]
                name = f"{case.get('classname', '')}.{case.get('name', '')}".strip(".")
                detail = node.get("message") or (node.text or "").strip()
                msg = f"{name}: {detail}" if detail else name
                messages.append(msg[:MAX_MESSAGE_CHARS])
        elif any(c.tag == "skipped" for c in case):
            skipped += 1
        else:
            passed += 1
    return passed, failed, skipped, tuple(messages)


def compute_score(passed: int, failed: int, skipped: int, expected: int | None) -> tuple[int, float]:
    total = max(passed + failed + skipped, expected or 0)
    return total, (passed / total if total > 0 else 0.0)


def score_workspace(ws: Workspace, task: Task, sandbox: Sandbox) -> ScoreResult:
    eval_dir = ws.root / ".eval"
    junit = eval_dir / "junit.xml"
    eval_dir.mkdir(parents=True, exist_ok=True)
    try:
        junit.unlink()
    except FileNotFoundError:
        pass

    prefix = list(sandbox.command_prefix(ws))
    python = "python" if prefix else sys.executable
    cmd = [
        *prefix,
        python,
        "-m",
        "pytest",
        "tests",
        "-q",
        "-p",
        "no:cacheprovider",
        f"--junitxml={junit}",
    ]
    env = sandbox.env(ws, build_env(_PYTEST_ENV_KEYS, os.environ))
    kwargs: dict = {}
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(ws.root),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            **kwargs,
        )
    except OSError:
        return _harness_error("pytest_exit_127")
    try:
        proc.communicate(timeout=task.test_timeout_s)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        return _harness_error("pytest_timeout")

    code = proc.returncode
    if code in (3, 4):
        return _harness_error(f"pytest_exit_{code}")
    if not junit.is_file():
        return _harness_error(f"pytest_exit_{code}")
    try:
        passed, failed, skipped, messages = parse_junit(junit.read_text(encoding="utf-8", errors="replace"))
    except (ET.ParseError, OSError):
        return _harness_error("junit_unparseable")
    total, score = compute_score(passed, failed, skipped, task.expected_tests)
    return ScoreResult(Status.OK, passed, failed, skipped, total, score, "", messages)
