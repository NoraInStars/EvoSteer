"""The `demo` and `demo_status` tools: one call, no setup, no handoff between steps."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from evosteer import mcp_server, service
from evosteer.config import load_config
from evosteer.tasks import load_tasks


@pytest.fixture
def runs(tmp_path, monkeypatch):
    d = tmp_path / "runs"
    monkeypatch.setenv(mcp_server.RUNS_DIR_ENV, str(d))
    monkeypatch.chdir(tmp_path)  # a cwd unrelated to the project, as under Crew
    return d


def demo(mode: str, **kw):
    return asyncio.run(mcp_server.demo(mode, **kw))


def demo_status(mode: str, **kw):
    return asyncio.run(mcp_server.demo_status(mode, **kw))


@pytest.mark.parametrize("mode", ["dry", "live"])
def test_bundled_demo_configs_are_valid(mode):
    cfg = load_config(mcp_server.DEMO_DIR / f"{mode}.yaml")
    assert cfg.hand_written, "demo needs the hand-written control genome"
    assert cfg.runner.auth == "auto"
    assert not cfg.isolation.docker


def test_live_demo_is_small():
    cfg = load_config(mcp_server.DEMO_DIR / "live.yaml")
    train = load_tasks(cfg.tasks_dir, "train")
    assert cfg.population_size * len(train) * cfg.repeats <= cfg.budget_max_runs <= 4
    assert cfg.generations == 1
    assert cfg.p_llm == 0.0


@pytest.mark.parametrize("tool", [demo, demo_status])
def test_invalid_mode_is_rejected(runs, tool):
    result = tool("fast")
    assert result["status"] == "error"
    assert "dry, live" in result["error"]
    assert not runs.exists()


def test_dry_demo_returns_final_result_in_one_call(runs):
    result = demo("dry")
    assert result["status"] == "ok", result
    data = result["data"]
    exp = data["experiment"]
    assert exp.startswith("demo-dry-")
    assert data["final"] is True
    assert data["state"] == "succeeded"
    assert data["generations_completed"] == 3
    assert data["best_fitness"] is not None
    assert data["budget_used"] > 0 and data["budget_cap"] == 300
    assert data["experiment_dir"] == str(runs.resolve() / exp)
    assert "next_step" not in data

    report_dir = Path(data["report_dir"])
    for name in ("report.md", "fitness.png", "best_steering.md", "diff.patch"):
        assert (report_dir / name).is_file(), name
    exp_dir = runs / exp
    assert (exp_dir / "heldout" / "summary.json").is_file()
    cfg = json.loads((exp_dir / "config.json").read_text(encoding="utf-8"))
    assert len(cfg["hand_written"]) == 8
    assert Path(cfg["tasks_dir"]).resolve() == (mcp_server.PROJECT_ROOT / "tasks").resolve()


def test_demo_status_finds_latest_demo_without_ids(runs):
    first = demo("dry")
    second = demo("dry")
    assert first["data"]["experiment"] != second["data"]["experiment"]
    status = demo_status("dry")
    assert status["status"] == "ok", status
    d = status["data"]
    assert d["experiment"] == second["data"]["experiment"]
    assert d["job_id"] == second["data"]["job_id"]
    assert d["final"] is True and d["state"] == "succeeded"
    assert d["best_fitness"] == second["data"]["best_fitness"]


def test_demo_status_reads_jobs_file_after_restart(runs, monkeypatch):
    done = demo("dry")
    # A fresh server process has no live job records; state must come from jobs.json.
    monkeypatch.setattr(mcp_server, "JOB_MANAGER", mcp_server.JobManager())
    d = demo_status("dry", wait_s=0)["data"]
    assert d["experiment"] == done["data"]["experiment"]
    assert d["state"] == "succeeded" and d["final"] is True


def test_demo_status_without_any_demo_says_what_to_do(runs):
    result = demo_status("live", wait_s=0)
    assert result["status"] == "error"
    assert "call demo with mode 'live'" in result["error"]


def test_unfinished_demo_points_to_demo_status(runs, monkeypatch):
    # Hold the job open so the zero-second wait returns before it finishes.
    import threading

    release = threading.Event()
    real = mcp_server._demo_pipeline

    def slow(*a, **k):
        release.wait(30)
        return real(*a, **k)

    monkeypatch.setattr(mcp_server, "_demo_pipeline", slow)
    try:
        result = demo("dry", wait_s=0)
        d = result["data"]
        assert d["final"] is False
        assert "demo_status" in d["next_step"] and "Do not start another demo" in d["next_step"]
    finally:
        release.set()
    final = demo_status("dry", wait_s=60)["data"]
    assert final["experiment"] == d["experiment"]
    assert final["final"] is True and final["state"] == "succeeded"


def test_live_demo_failed_preflight_creates_nothing(runs, monkeypatch):
    msg = "kiro-cli login check failed: not logged in. Run `kiro-cli login` and retry"
    monkeypatch.setattr(service, "run_preflight_checks", lambda cfg, dry_run, **k: [msg])
    result = demo("live")
    assert result["status"] == "error"
    assert result["exit_code"] == service.EXIT_PREFLIGHT
    assert "kiro-cli login" in result["error"]
    assert not runs.exists() or not any(runs.iterdir())


def test_agent_prompt_keeps_demo_to_one_step():
    agent = json.loads((mcp_server.PROJECT_ROOT / "agents" / "evosteer-agent.json")
                       .read_text(encoding="utf-8"))
    prompt = agent["prompt"]
    assert "ONE step" in prompt
    assert "demo_status" in prompt
    assert "Never ask the user for a job id" in prompt
    assert "@evosteer:evosteer-tools" in agent["tools"]
