"""Unit tests for evosteer.sandbox. Validates: Requirements 5.1, 5.3, 5.5, 5.7, 5.8, 5.9, 5.11, 24.3."""

import os
import stat
from pathlib import Path

import pytest

from evosteer.sandbox import (
    DockerSandbox,
    IsolationConfig,
    LocalSandbox,
    MODE_DOCKER,
    MODE_ISOLATED,
    MODE_NOT_ISOLATED,
    preflight_leak_check,
)
from evosteer.tasks import Task


@pytest.fixture
def task(tmp_path):
    root = tmp_path / "task"
    tpl = root / "repo_template"
    (tpl / "pkg").mkdir(parents=True)
    (tpl / "pkg" / "mod.py").write_text("x = 1\n")
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_bytes(b"def test_a():\n    assert True\r\n")
    (tests / "test_b.py").write_bytes(b"\x00\x01binary-ish\n")
    return Task(
        id="t", root=root, prompt="p", repo_template=tpl, tests_dir=tests,
        split="train", timeout_s=10, test_timeout_s=10, expected_tests=None,
        content_hash="h",
    )


@pytest.fixture
def sandbox(tmp_path):
    return LocalSandbox(IsolationConfig(), temp_root=tmp_path / "tmp")


def test_create_excludes_tests_dir(sandbox, task):
    ws = sandbox.create(task, "# steer\n", {"name": "evaluated"})
    try:
        assert not (ws.root / "tests").exists()
        assert (ws.root / "pkg" / "mod.py").is_file()
        assert (ws.root / ".kiro" / "steering" / "evolved.md").read_text() == "# steer\n"
        assert (ws.root / ".kiro" / "agents" / "evaluated.json").is_file()
        assert ws.home is not None and ws.home.is_dir()
    finally:
        sandbox.cleanup(ws)


def test_install_hidden_tests_overwrites_agent_tests(sandbox, task):
    ws = sandbox.create(task, "s", {})
    try:
        (ws.root / "tests").mkdir()
        (ws.root / "tests" / "test_a.py").write_text("tampered")
        (ws.root / "tests" / "extra.py").write_text("agent extra")
        sandbox.install_hidden_tests(ws, task)
        for src in task.tests_dir.iterdir():
            assert (ws.root / "tests" / src.name).read_bytes() == src.read_bytes()
        assert not (ws.root / "tests" / "extra.py").exists()
    finally:
        sandbox.cleanup(ws)


def test_install_hidden_tests_replaces_tests_file(sandbox, task):
    ws = sandbox.create(task, "s", {})
    try:
        (ws.root / "tests").write_text("agent made a file")
        sandbox.install_hidden_tests(ws, task)
        assert (ws.root / "tests").is_dir()
        assert (ws.root / "tests" / "test_a.py").read_bytes() == (task.tests_dir / "test_a.py").read_bytes()
    finally:
        sandbox.cleanup(ws)


def test_cleanup_twice_and_readonly(sandbox, task):
    ws = sandbox.create(task, "s", {})
    ro = ws.root / "pkg" / "mod.py"
    os.chmod(ro, stat.S_IREAD)
    os.chmod(ws.root / "pkg", stat.S_IREAD | stat.S_IEXEC) if os.name != "nt" else None
    sandbox.cleanup(ws)
    assert not ws.root.exists()
    assert ws.home is not None and not ws.home.exists()
    sandbox.cleanup(ws)  # second call must not raise


def test_env_overrides_home_when_isolated(sandbox, task):
    ws = sandbox.create(task, "s", {})
    try:
        env = sandbox.env(ws, {"PATH": "p", "HOME": "/real"})
        assert env["HOME"] == str(ws.home) == env["USERPROFILE"]
        assert env["PATH"] == "p"
    finally:
        sandbox.cleanup(ws)


def _fake_home(tmp_path, with_steering=True):
    home = tmp_path / "home"
    d = home / ".kiro" / "steering"
    d.mkdir(parents=True)
    if with_steering:
        (d / "global.md").write_text("global")
    return home


def test_leak_check_error(tmp_path):
    home = _fake_home(tmp_path)
    msgs = preflight_leak_check(IsolationConfig(isolate_home=False), home)
    assert msgs[0] == f"MODE: {MODE_NOT_ISOLATED}"
    assert any(m.startswith("ERROR:") for m in msgs)


def test_leak_check_warning(tmp_path):
    home = _fake_home(tmp_path)
    msgs = preflight_leak_check(IsolationConfig(isolate_home=False, allow_global_steering=True), home)
    assert any(m.startswith("WARNING:") for m in msgs)
    assert not any(m.startswith("ERROR:") for m in msgs)


def test_leak_check_no_files_is_clean(tmp_path):
    home = _fake_home(tmp_path, with_steering=False)
    msgs = preflight_leak_check(IsolationConfig(isolate_home=False), home)
    assert msgs == [f"MODE: {MODE_NOT_ISOLATED}"]


def test_leak_check_isolated_and_docker_skip_check(tmp_path):
    home = _fake_home(tmp_path)
    assert preflight_leak_check(IsolationConfig(isolate_home=True), home) == [f"MODE: {MODE_ISOLATED}"]
    assert preflight_leak_check(IsolationConfig(docker=True, isolate_home=False), home) == [
        f"MODE: {MODE_DOCKER}"
    ]


def test_docker_prefix_has_no_key_value(tmp_path, task):
    secret = "sk-super-secret-value"
    sb = DockerSandbox(IsolationConfig(docker=True, docker_image="img:1"), temp_root=tmp_path / "tmp")
    ws = sb.create(task, "s", {})
    try:
        assert ws.home is None
        prefix = sb.command_prefix(ws)
        assert prefix[:3] == ["docker", "run", "--rm"]
        assert prefix[-1] == "img:1"
        i = prefix.index("-e")
        assert prefix[i + 1] == "KIRO_API_KEY"
        assert not any(secret in part or "KIRO_API_KEY=" in part for part in prefix)
        env = sb.env(ws, {"KIRO_API_KEY": secret})
        assert env["KIRO_API_KEY"] == secret
    finally:
        sb.cleanup(ws)


def test_docker_requires_image():
    with pytest.raises(ValueError):
        DockerSandbox(IsolationConfig(docker=True))
