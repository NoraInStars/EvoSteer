"""Tests for the optional guard hook. Validates: Requirements 18.1, 18.7, 18.8."""
import json
import subprocess
import sys

import pytest

from evosteer.sandbox import IsolationConfig, LocalSandbox
from evosteer.tasks import Task


@pytest.fixture
def task(tmp_path):
    root = tmp_path / "task"
    tpl = root / "repo_template"
    tpl.mkdir(parents=True)
    (tpl / "a.py").write_text("x = 1\n")
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("def test_a(): pass\n")
    return Task(
        id="t", root=root, prompt="p", repo_template=tpl, tests_dir=tests,
        split="train", timeout_s=10, test_timeout_s=10, expected_tests=None,
        content_hash="h",
    )


def _run(ws_root, stdin):
    return subprocess.run(
        [sys.executable, str(ws_root / ".kiro" / "guard.py")],
        input=stdin, capture_output=True, text=True, cwd=ws_root, timeout=30,
    )


def _call(path):
    return json.dumps({"tool_name": "fs_write", "tool_input": {"path": path}})


def test_guard_off_changes_nothing(task, tmp_path):
    sb = LocalSandbox(IsolationConfig(), temp_root=tmp_path / "tmp")
    ws = sb.create(task, "s", {"tools": ["read"]})
    assert not (ws.root / ".kiro" / "guard.py").exists()
    agent = json.loads((ws.root / ".kiro" / "agents" / "evaluated.json").read_text())
    assert "hooks" not in agent
    sb.cleanup(ws)


def test_guard_on_writes_hook_without_mutating_input(task, tmp_path):
    sb = LocalSandbox(IsolationConfig(guard_hook=True), temp_root=tmp_path / "tmp")
    src = {"tools": ["read"]}
    ws = sb.create(task, "s", src)
    assert src == {"tools": ["read"]}
    agent = json.loads((ws.root / ".kiro" / "agents" / "evaluated.json").read_text())
    assert agent["hooks"] == {"preToolUse": [{"matcher": "*", "command": "python .kiro/guard.py"}]}
    assert (ws.root / ".kiro" / "guard.py").is_file()
    sb.cleanup(ws)


def test_guard_decisions(task, tmp_path):
    sb = LocalSandbox(IsolationConfig(guard_hook=True), temp_root=tmp_path / "tmp")
    ws = sb.create(task, "s", {"tools": ["read"]})
    try:
        assert _run(ws.root, _call("a.py")).returncode == 0
        assert _run(ws.root, _call("sub/new.py")).returncode == 0
        r = _run(ws.root, _call("../escape.txt"))
        assert r.returncode == 2 and r.stderr.strip()
        assert _run(ws.root, _call(str(tmp_path / "elsewhere.txt"))).returncode == 2
        assert _run(ws.root, _call("tests/test_a.py")).returncode == 2
        assert _run(ws.root, _call("./tests/../tests/x.py")).returncode == 2
        assert _run(ws.root, "not json {{{").returncode == 0
        assert _run(ws.root, "").returncode == 0
    finally:
        sb.cleanup(ws)
