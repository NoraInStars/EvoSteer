"""Unit tests for evosteer.runner helpers."""

from __future__ import annotations

import os
import sys
import time

import pytest

from evosteer.runner import (
    FakeOutcome,
    FakeRunner,
    KiroRunner,
    RunnerConfig,
    RunResult,
    build_command,
    build_env,
    classify_run,
    parse_credits,
)


def _rr(**kw) -> RunResult:
    base = dict(stdout="", stderr="", code=0, seconds=1.0, timed_out=False)
    base.update(kw)
    return RunResult(**base)


# --- build_command ---------------------------------------------------------

def test_build_command_default_no_model_text():
    cmd = build_command(RunnerConfig(), "agentx", "do it")
    assert cmd == ["kiro-cli", "chat", "--v3", "--no-interactive", "--trust-all-tools", "--agent", "agentx", "do it"]


def test_build_command_with_model():
    cmd = build_command(RunnerConfig(model="m1"), "a", "p")
    assert cmd[-3:-1] == ["--model", "m1"] and cmd[-1] == "p"


def test_build_command_stream_json_and_extra_args():
    cmd = build_command(RunnerConfig(output_format="stream-json", extra_args=("--x", "y")), "a", "p")
    assert cmd[-5:] == ["--output-format", "stream-json", "--x", "y", "p"]


def test_build_command_text_has_no_stream_flags():
    assert "--output-format" not in build_command(RunnerConfig(), "a", "p")


def test_build_command_empty_prompt_rejected():
    with pytest.raises(ValueError):
        build_command(RunnerConfig(), "a", "")


# --- parse_credits ---------------------------------------------------------

def test_parse_credits_without_pattern():
    assert parse_credits("Credits: 1.5", None) is None
    assert parse_credits("Credits: 1.5", "") is None


def test_parse_credits_capture_group_and_whole_match():
    assert parse_credits("Credits: 1.5 used", r"Credits: ([\d.]+)") == 1.5
    assert parse_credits("cost 2.25", r"\d+\.\d+") == 2.25


def test_parse_credits_no_match_or_invalid():
    assert parse_credits("nothing", r"Credits: ([\d.]+)") is None
    assert parse_credits("x", "(") is None
    assert parse_credits("Credits: abc", r"Credits: (\w+)") is None
    assert parse_credits("Credits: -3", r"Credits: (-?\d+)") is None


# --- classify_run ----------------------------------------------------------

@pytest.mark.parametrize(
    "result,ok,reason",
    [
        (_rr(), True, ""),
        (_rr(code=2), False, "exit_2"),
        (_rr(code=None, timed_out=True), False, "agent_timeout"),
        (_rr(code=1, error_type="ThrottlingException"), False, "throttled"),
        (_rr(code=1, stderr="HTTP 429 too many"), False, "throttled"),
        (_rr(code=0, stderr="rate limit hit"), False, "throttled"),
        (_rr(code=1, timed_out=True, stderr="429"), False, "agent_timeout"),
    ],
)
def test_classify_run_table(result, ok, reason):
    st = classify_run(result)
    assert (st.ok, st.reason) == (ok, reason)


def test_classify_run_stdout_only_throttle_text_is_not_throttled():
    st = classify_run(_rr(code=1, stdout="ThrottlingException 429 rate limit"))
    assert st.reason == "exit_1"


# --- build_env -------------------------------------------------------------

def test_build_env_excludes_non_allow_listed():
    base = {"PATH": "/bin", "SECRET": "s", "KIRO_API_KEY": "k"}
    env = build_env(("PATH", "KIRO_API_KEY", "MISSING"), base, {"EXTRA": "1"})
    assert env == {"PATH": "/bin", "KIRO_API_KEY": "k", "EXTRA": "1"}
    assert "SECRET" not in env


# --- FakeRunner ------------------------------------------------------------

@pytest.mark.parametrize("rel", ["../evil.txt", "a/../../evil.txt", "/abs.txt", "", "."])
def test_fake_runner_rejects_escaping_paths(tmp_path, rel):
    work = tmp_path / "work"
    work.mkdir()
    runner = FakeRunner(lambda w, p, a: FakeOutcome.write_files({rel: "x"}))
    with pytest.raises(ValueError):
        runner.run(work, "p", agent="a", timeout=5, env={})
    assert not (tmp_path / "evil.txt").exists()


def test_fake_runner_writes_relative_file(tmp_path):
    runner = FakeRunner(lambda w, p, a: FakeOutcome.write_files({"d/f.txt": "hi"}, stdout="out"))
    r = runner.run(tmp_path, "p", agent="a", timeout=5, env={})
    assert (tmp_path / "d" / "f.txt").read_text() == "hi"
    assert r.stdout == "out" and r.code == 0


# --- KiroRunner timeout ----------------------------------------------------

_SCRIPT = """
import subprocess, sys, time
child = (
    "import time,pathlib\\n"
    "p=pathlib.Path('beat.txt')\\n"
    "while True:\\n"
    "    p.write_text(str(time.time()))\\n"
    "    time.sleep(0.1)\\n"
)
subprocess.Popen([sys.executable, "-c", child])
time.sleep(60)
"""


def test_kiro_runner_timeout_kills_process_tree(tmp_path):
    # The runner executes `<binary> chat ...` in workdir; with python as the
    # binary, "chat" is the stand-in script file in the workdir.
    (tmp_path / "chat").write_text(_SCRIPT, encoding="utf-8")
    cfg = RunnerConfig(binary=sys.executable)
    runner = KiroRunner(cfg)
    env = build_env(cfg.env_passthrough, os.environ)
    t0 = time.monotonic()
    r = runner.run(tmp_path, "prompt", agent="a", timeout=2, env=env)
    assert time.monotonic() - t0 < 30
    assert r.timed_out is True
    assert r.code is None
    assert classify_run(r).reason == "agent_timeout"

    beat = tmp_path / "beat.txt"
    assert beat.exists(), "grandchild never started"
    time.sleep(0.5)
    m1 = beat.stat().st_mtime_ns
    time.sleep(0.6)
    assert beat.stat().st_mtime_ns == m1, "grandchild still running after tree kill"
