"""Opt-in day-one checks against the real kiro-cli (`pytest -m kiro`).

Skipped by tests/conftest.py when KIRO_API_KEY is unset, so no real call is made
without a key. Each test answers one open question from the design (Q1-Q4) or runs
the full loop once.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from evosteer.runner import KiroRunner, RunnerConfig, build_env, classify_run, strip_ansi
from evosteer.sandbox import IsolationConfig, LocalSandbox
from evosteer.scorer import Status, score_workspace
from evosteer.tasks import load_task

pytestmark = pytest.mark.kiro

TASK_DIR = Path(__file__).resolve().parents[2] / "tasks" / "fizzbuzz-cli"
AGENT = "evaluated"
CANARY_RULE = "---\ninclusion: always\n---\n\n# Rules\n\n- End your reply with the word CANARY.\n"
BASELINE_STEERING = "---\ninclusion: always\n---\n\n# Rules\n\n- Run the code you write before finishing.\n"
EVALUATED_AGENT = {
    "name": AGENT,
    "description": "Solves a benchmark coding task. Prompt is fixed; only steering varies.",
    "prompt": "You are working in a small Python repository. Complete the task. "
    "Run the code you write. Do not ask questions; there is no user.",
    "tools": ["*"],
    "allowedTools": ["*"],
    "resources": ["file://.kiro/steering/**/*.md"],
}
CREDIT_CANDIDATES = (
    r"(?i)(\d+(?:\.\d+)?)\s*credits?",
    r"(?i)credits?\s*(?:used|spent|consumed|remaining)?\s*[:=]\s*(\d+(?:\.\d+)?)",
    r"(?i)usage\s*[:=]?\s*(\d+(?:\.\d+)?)",
)
SHORT_PROMPT = "Reply with one short sentence saying hello. Do not use any tools."


def _cfg() -> RunnerConfig:
    model = os.environ.get("EVOSTEER_KIRO_MODEL") or None
    return RunnerConfig(model=model)


def _run(tmp_path: Path, steering: str, prompt: str, *, isolate: bool, timeout: int = 300):
    cfg = _cfg()
    runner = KiroRunner(cfg)
    task = load_task(TASK_DIR)
    sandbox = LocalSandbox(IsolationConfig(isolate_home=isolate), temp_root=tmp_path / "ws")
    ws = sandbox.create(task, steering, EVALUATED_AGENT)
    env = sandbox.env(ws, build_env(cfg.env_passthrough, os.environ))
    result = runner.run(ws.root, prompt, agent=AGENT, timeout=timeout, env=env)
    return runner, task, sandbox, ws, env, result


def test_q1_workspace_agent_selected_and_exits_zero(tmp_path):
    cfg = _cfg()
    _, _, sandbox, ws, _, result = _run(tmp_path, BASELINE_STEERING, SHORT_PROMPT, isolate=True)
    try:
        assert (ws.root / ".kiro" / "agents" / "evaluated.json").is_file()
        assert result.timed_out is False
        assert result.code == 0, f"agent_flag={cfg.agent_flag} model={cfg.model}\n{result.stderr[-2000:]}"
    finally:
        sandbox.cleanup(ws)


def test_q4_canary_rule_in_transcript(tmp_path):
    _, _, sandbox, ws, _, result = _run(tmp_path, CANARY_RULE, SHORT_PROMPT, isolate=True)
    try:
        assert result.code == 0, result.stderr[-2000:]
        assert "CANARY" in result.stdout, result.stdout[-2000:]
    finally:
        sandbox.cleanup(ws)


def test_q3_isolated_home_authenticates_with_api_key_only(tmp_path):
    _, _, sandbox, ws, env, result = _run(tmp_path, BASELINE_STEERING, SHORT_PROMPT, isolate=True)
    try:
        assert ws.home is not None
        assert env["HOME"] == str(ws.home) and env["USERPROFILE"] == str(ws.home)
        assert env.get("KIRO_API_KEY") == os.environ["KIRO_API_KEY"]
        assert result.code == 0, f"auth under fake home failed:\n{result.stderr[-2000:]}"
    finally:
        sandbox.cleanup(ws)


def test_q2_credit_text_candidates_reported(tmp_path, capsys):
    _, _, sandbox, ws, _, result = _run(tmp_path, BASELINE_STEERING, SHORT_PROMPT, isolate=True)
    try:
        out_dir = tmp_path / "q2"
        out_dir.mkdir()
        tail_out = strip_ansi(result.stdout)[-4000:]
        tail_err = strip_ansi(result.stderr)[-4000:]
        (out_dir / "stdout_tail.txt").write_text(tail_out, encoding="utf-8")
        (out_dir / "stderr_tail.txt").write_text(tail_err, encoding="utf-8")
        combined = tail_out + "\n" + tail_err
        matches = {p: m.group(0) for p in CREDIT_CANDIDATES if (m := re.search(p, combined))}
        with capsys.disabled():
            print(f"\n[Q2] output tails written to {out_dir}")
            if matches:
                print(f"[Q2] credit-like text FOUND: {matches}")
            else:
                print("[Q2] no credit-like text matched any candidate pattern")
        assert (out_dir / "stdout_tail.txt").is_file()
    finally:
        sandbox.cleanup(ws)


def test_full_loop_baseline_on_fizzbuzz(tmp_path, capsys):
    runner, task, sandbox, ws, _, result = _run(
        tmp_path, BASELINE_STEERING, load_task(TASK_DIR).prompt, isolate=True, timeout=load_task(TASK_DIR).timeout_s
    )
    try:
        status = classify_run(result)
        sandbox.install_hidden_tests(ws, task)
        score = score_workspace(ws, task, sandbox)
        with capsys.disabled():
            print(
                f"\n[full loop] fingerprint={runner.fingerprint} run_ok={status.ok} reason={status.reason!r} "
                f"seconds={result.seconds:.1f} score={score.score} "
                f"passed={score.passed} failed={score.failed} total={score.total}"
            )
        assert status.ok, status.reason
        assert score.status is Status.OK, score.reason
    finally:
        sandbox.cleanup(ws)
