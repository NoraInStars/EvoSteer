"""The Tool_Server anchors runs_dir and config_path, so results don't depend on the cwd.

Crew starts the server in a per-task working directory. Before this fix a default
`runs` path landed inside that task folder and later tasks couldn't find it.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from evosteer import mcp_server


@pytest.fixture
def other_cwd(tmp_path, monkeypatch):
    cwd = tmp_path / "crew_task_workdir"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.delenv(mcp_server.RUNS_DIR_ENV, raising=False)
    return cwd


def test_default_runs_dir_is_project_root_not_cwd(other_cwd):
    d = mcp_server.default_runs_dir()
    assert d.is_absolute()
    assert d == (mcp_server.PROJECT_ROOT / "runs").resolve()
    assert other_cwd not in d.parents


def test_env_var_sets_default_runs_dir(other_cwd, tmp_path, monkeypatch):
    target = tmp_path / "shared_runs"
    monkeypatch.setenv(mcp_server.RUNS_DIR_ENV, str(target))
    assert mcp_server.default_runs_dir() == target.resolve()


def test_blank_env_var_falls_back(other_cwd, monkeypatch):
    monkeypatch.setenv(mcp_server.RUNS_DIR_ENV, "   ")
    assert mcp_server.default_runs_dir() == (mcp_server.PROJECT_ROOT / "runs").resolve()


def test_relative_paths_anchor_to_project_root(other_cwd, monkeypatch):
    monkeypatch.setenv(mcp_server.RUNS_DIRS_ENV, str(mcp_server.PROJECT_ROOT / "some"))
    assert mcp_server._runs_dir("some/runs") == (mcp_server.PROJECT_ROOT / "some/runs").resolve()
    assert mcp_server._anchored("experiment.yaml") == (
        mcp_server.PROJECT_ROOT / "experiment.yaml"
    ).resolve()


def test_absolute_runs_dir_is_kept(other_cwd, tmp_path, monkeypatch):
    monkeypatch.setenv(mcp_server.RUNS_DIRS_ENV, str(tmp_path))
    assert mcp_server._runs_dir(str(tmp_path)) == tmp_path.resolve()


def test_init_relative_config_and_status_report_location(other_cwd, tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    monkeypatch.setenv(mcp_server.RUNS_DIR_ENV, str(runs))
    # Relative config path works from a cwd that doesn't contain it.
    result = mcp_server.init("locdemo", config_path="experiment.yaml")
    assert result["status"] == "ok", result
    assert result["data"]["runs_dir"] == str(runs.resolve())
    assert result["data"]["experiment_dir"] == str(runs.resolve() / "locdemo")
    assert (runs / "locdemo" / "config.json").is_file()
    assert not (other_cwd / "runs").exists()

    status = mcp_server.experiment_status("locdemo")
    assert status["status"] == "ok", status
    assert status["data"]["experiment_dir"] == str(runs.resolve() / "locdemo")


def test_missing_experiment_error_names_the_directory(other_cwd, tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    monkeypatch.setenv(mcp_server.RUNS_DIR_ENV, str(runs))
    result = mcp_server.run("nope", dry_run=True)
    assert result["status"] == "error"
    assert result["data"]["experiment_dir"] == str(runs.resolve() / "nope")


def test_manifest_template_has_no_hardcoded_runs_dir():
    import json
    manifest = json.loads(
        (mcp_server.PROJECT_ROOT / "app.template.json").read_text(encoding="utf-8"))
    env = manifest["mcpServers"]["evosteer-tools"].get("env", {})
    assert mcp_server.RUNS_DIR_ENV not in env
