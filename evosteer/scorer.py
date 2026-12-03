"""Hidden-test scoring via pytest + JUnit XML."""

from __future__ import annotations

import fnmatch
import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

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


# Files that make pytest or Python start-up honour agent-written configuration.
_TAMPER_NAMES = (
    "conftest.py",
    "pytest.ini",
    "tox.ini",
    "setup.cfg",
    "pyproject.toml",
    "sitecustomize.py",
    "usercustomize.py",
)
_TAMPER_GLOBS = ("*.pth",)
# Top-level names that would shadow pytest or its dependencies when pytest runs from the workspace.
_SHADOW_MODULES = frozenset({"pytest", "_pytest", "pluggy", "iniconfig", "packaging", "py", "xdist"})
SCORER_INI = ".evosteer_pytest.ini"  # scorer-owned; written into the workspace so Docker sees it too
_SCORER_INI_TEXT = "[pytest]\naddopts =\n"
_STRIP_ENV = ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DEBUG", "PYTHONSTARTUP", "PYTHONPATH")


def _hidden_manifest(root: Path) -> set[str] | None:
    """Paths under tests/ that install_hidden_tests shipped, or None if it was not used."""
    try:
        data = json.loads((root / ".eval" / "hidden_tests.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return {str(x) for x in data} if isinstance(data, list) else None


def remove_tamper_files(root: Path) -> list[str]:
    """Delete agent-written pytest and site configuration. Files shipped with the hidden tests are kept.

    Without a manifest (hidden tests not installed by the sandbox) files under tests/ are trusted.
    Returns the removed paths relative to root, in POSIX form.
    """
    hidden = _hidden_manifest(root)
    tests_dir = root / "tests"
    removed: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            listed = name == SCORER_INI or name in _TAMPER_NAMES
            if not listed and not any(fnmatch.fnmatch(name, g) for g in _TAMPER_GLOBS):
                continue
            path = Path(dirpath) / name
            if path.is_relative_to(tests_dir):
                if hidden is None or path.relative_to(tests_dir).as_posix() in hidden:
                    continue
            try:
                path.unlink()
            except OSError:
                continue
            removed.append(path.relative_to(root).as_posix())
    # `python -m pytest` puts the workspace first on sys.path, so a top-level module named
    # like pytest or one of its dependencies would replace the real one.
    for name in sorted(_SHADOW_MODULES):
        for candidate in (root / f"{name}.py", root / name):
            if not candidate.exists():
                continue
            try:
                if candidate.is_dir():
                    shutil.rmtree(candidate)
                else:
                    candidate.unlink()
            except OSError:
                continue
            removed.append(candidate.relative_to(root).as_posix())
    return removed


def _with_note(reason: str, note: str) -> str:
    return f"{reason}; {note}" if note else reason


def score_workspace(ws: Workspace, task: Task, sandbox: Sandbox) -> ScoreResult:
    eval_dir = ws.root / ".eval"
    junit = eval_dir / "junit.xml"
    eval_dir.mkdir(parents=True, exist_ok=True)
    try:
        junit.unlink()
    except FileNotFoundError:
        pass

    removed = remove_tamper_files(ws.root)
    (ws.root / SCORER_INI).write_text(_SCORER_INI_TEXT, encoding="utf-8")
    note = f"tamper_files_removed: {', '.join(removed)}" if removed else ""
    prefix = list(sandbox.command_prefix(ws))
    python = "python" if prefix else sys.executable
    cmd = [
        *prefix,
        python,
        "-s",  # no user site-packages
        "-B",  # no bytecode written
        "-m",
        "pytest",
        "tests",
        "-q",
        "-p",
        "no:cacheprovider",
        "-c",
        SCORER_INI,
        "--rootdir=.",
        "--confcutdir=.",
        f"--junitxml={junit}",
    ]
    env = sandbox.env(ws, build_env(_PYTEST_ENV_KEYS, os.environ))
    for key in _STRIP_ENV:
        env.pop(key, None)
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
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
        return _harness_error(_with_note("pytest_exit_127", note))
    try:
        proc.communicate(timeout=task.test_timeout_s)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        return _harness_error(_with_note("pytest_timeout", note))

    code = proc.returncode
    if code in (3, 4):
        return _harness_error(_with_note(f"pytest_exit_{code}", note))
    if not junit.is_file():
        return _harness_error(_with_note(f"pytest_exit_{code}", note))
    try:
        passed, failed, skipped, messages = parse_junit(junit.read_text(encoding="utf-8", errors="replace"))
    except (ET.ParseError, OSError):
        return _harness_error(_with_note("junit_unparseable", note))
    total, score = compute_score(passed, failed, skipped, task.expected_tests)
    return ScoreResult(Status.OK, passed, failed, skipped, total, score, note, messages)
