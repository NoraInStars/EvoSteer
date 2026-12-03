"""Regressions: trailing-dot experiment names, and inline config_json path resolution."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

import pytest
import yaml

from evosteer import cli, mcp_server, service

ROOT = mcp_server.PROJECT_ROOT


# ---- trailing '.' names --------------------------------------------------------------

@pytest.mark.parametrize("name", ["a.", "0..", "exp.v2.", "x-_."])
def test_names_ending_in_dot_are_rejected_everywhere(name, tmp_path):
    assert not service.is_valid_experiment_name(name)
    with pytest.raises(service.InvalidExperimentName) as ei:
        service.validate_experiment_name(name)
    assert repr(name) in str(ei.value) and "end with '.'" in str(ei.value)

    res = service.init_experiment(name, ROOT / "demo" / "dry.yaml", tmp_path / "runs")
    assert not res.ok
    assert not (tmp_path / "runs").exists() or not any((tmp_path / "runs").iterdir())

    envelope = mcp_server.init(name, config_path="demo/dry.yaml", runs_dir=str(tmp_path / "runs"))
    assert envelope["status"] == "error" and "end with '.'" in envelope["error"]

    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        code = cli.cmd_report(name, tmp_path / "runs")
    assert code != 0 and repr(name) in err.getvalue()


@pytest.mark.parametrize("name", ["a.b", ".hidden", "v1.2-final", "a"])
def test_dots_elsewhere_are_still_allowed(name):
    assert service.validate_experiment_name(name) == name


def test_trailing_dot_name_cannot_overwrite_existing_experiment(tmp_path):
    runs = tmp_path / "runs"
    assert service.init_experiment("exp", ROOT / "demo" / "dry.yaml", runs).ok
    before = (runs / "exp" / "config.json").read_bytes()
    assert not service.init_experiment("exp.", ROOT / "demo" / "live.yaml", runs).ok
    assert (runs / "exp" / "config.json").read_bytes() == before


# ---- inline config_json ----------------------------------------------------------------

def _inline_relative() -> dict:
    raw = yaml.safe_load((ROOT / "demo" / "dry.yaml").read_text(encoding="utf-8"))
    raw["tasks_dir"] = "tasks"          # relative to the project root
    raw["pool_path"] = "rules.yaml"
    return raw


@pytest.fixture
def crew_cwd(tmp_path, monkeypatch):
    cwd = tmp_path / "crew_task_folder"
    cwd.mkdir()
    monkeypatch.chdir(cwd)  # holds no tasks/ or rules.yaml, like a Crew task folder
    monkeypatch.setenv(mcp_server.RUNS_DIR_ENV, str(tmp_path / "runs"))
    return cwd


def test_tool_inline_config_resolves_against_project_root(crew_cwd, tmp_path):
    result = mcp_server.init("inline", config_json=_inline_relative())
    assert result["status"] == "ok", result
    cfg = json.loads((tmp_path / "runs" / "inline" / "config.json").read_text(encoding="utf-8"))
    assert Path(cfg["tasks_dir"]).resolve() == (ROOT / "tasks").resolve()
    assert Path(cfg["pool_path"]).resolve() == (ROOT / "rules.yaml").resolve()
    assert not (crew_cwd / "tasks").exists()


def test_tool_inline_config_is_validated_like_a_file(crew_cwd, tmp_path):
    raw = _inline_relative()
    raw["hand_written"] = ["no-such-rule"]
    result = mcp_server.init("badinline", config_json=raw)
    assert result["status"] == "error"
    assert "no-such-rule" in result["error"]
    assert not (tmp_path / "runs" / "badinline").exists()

    raw = _inline_relative()
    raw["tasks_dir"] = "missing-tasks"
    result = mcp_server.init("badtasks", config_json=raw)
    assert result["status"] == "error" and "tasks_dir" in result["error"]


def test_inline_and_file_give_the_same_snapshot_through_the_tool(crew_cwd, tmp_path):
    a = mcp_server.init("fromfile", config_path="demo/dry.yaml")
    raw = yaml.safe_load((ROOT / "demo" / "dry.yaml").read_text(encoding="utf-8"))
    raw["tasks_dir"], raw["pool_path"] = "tasks", "rules.yaml"
    b = mcp_server.init("frominline", config_json=raw)
    assert a["status"] == b["status"] == "ok", (a, b)
    runs = tmp_path / "runs"
    ca = json.loads((runs / "fromfile" / "config.json").read_text(encoding="utf-8"))
    cb = json.loads((runs / "frominline" / "config.json").read_text(encoding="utf-8"))
    for k in ("tasks_dir", "pool_path"):
        assert Path(ca[k]).resolve() == Path(cb[k]).resolve()
    ca.pop("tasks_dir"), ca.pop("pool_path"), cb.pop("tasks_dir"), cb.pop("pool_path")
    assert ca == cb
