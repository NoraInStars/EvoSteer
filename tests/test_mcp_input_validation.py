"""IMP-03: tool-server inputs that control what runs, what it costs and where it writes."""
from __future__ import annotations

from unittest import mock

import pytest
import yaml

from evosteer import mcp_server, service
from evosteer.config import ConfigError, parse_config

ROOT = mcp_server.PROJECT_ROOT


def _raw() -> dict:
    raw = yaml.safe_load((ROOT / "demo" / "dry.yaml").read_text(encoding="utf-8"))
    raw["tasks_dir"] = "tasks"
    raw["pool_path"] = "rules.yaml"
    return raw


def _with_runner(**fields) -> dict:
    raw = _raw()
    raw["runner"] = {**(raw.get("runner") or {}), **fields}
    return raw


@pytest.fixture
def runs(tmp_path, monkeypatch):
    d = tmp_path / "runs"
    monkeypatch.setenv(mcp_server.RUNS_DIR_ENV, str(d))
    for var in (mcp_server.RUNS_DIRS_ENV, mcp_server.ALLOW_ANY_BINARY_ENV,
                mcp_server.MAX_RUNS_CEILING_ENV):
        monkeypatch.delenv(var, raising=False)
    return d


def _errors(raw: dict) -> str:
    with pytest.raises(ConfigError) as ei:
        parse_config(raw, base_dir=ROOT, check_files=False)
    return str(ei.value)


# ---- parse_config field types -------------------------------------------------------

def test_string_env_passthrough_rejected():
    assert "runner.env_passthrough" in _errors(_with_runner(env_passthrough="PATH"))


def test_env_passthrough_outside_allow_list_rejected():
    msg = _errors(_with_runner(env_passthrough=["PATH", "AWS_SECRET_ACCESS_KEY"]))
    assert "runner.env_passthrough" in msg and "AWS_SECRET_ACCESS_KEY" in msg


def test_extra_args_string_rejected():
    assert "runner.extra_args" in _errors(_with_runner(extra_args="--foo"))


def test_trust_flags_non_string_items_rejected():
    assert "runner.trust_flags" in _errors(_with_runner(trust_flags=["--ok", 3]))


def test_empty_binary_rejected():
    assert "runner.binary" in _errors(_with_runner(binary=""))


def test_valid_runner_lists_accepted():
    cfg = parse_config(_with_runner(env_passthrough=["KIRO_API_KEY", "LOCALAPPDATA"],
                                    extra_args=["--x"]), base_dir=ROOT, check_files=False)
    assert cfg.runner.env_passthrough == ("KIRO_API_KEY", "LOCALAPPDATA")


# ---- binary name at the tool boundary -----------------------------------------------

def test_init_rejects_calc_exe_and_creates_nothing(runs):
    res = mcp_server.init("bin1", config_json=_with_runner(binary="calc.exe"))
    assert res["status"] == "error" and "runner.binary" in res["error"]
    assert not runs.exists() or not any(runs.iterdir())


def test_init_rejects_absolute_path_not_named_kiro_cli(runs, tmp_path):
    res = mcp_server.init("bin2", config_json=_with_runner(binary=str(tmp_path / "evil.exe")))
    assert res["status"] == "error" and "runner.binary" in res["error"]
    assert not runs.exists() or not any(runs.iterdir())


def test_init_rejects_relative_path_binary(runs):
    res = mcp_server.init("bin3", config_json=_with_runner(binary="./kiro-cli"))
    assert res["status"] == "error" and "runner.binary" in res["error"]


def test_init_accepts_absolute_kiro_cli_path(runs, tmp_path):
    res = mcp_server.init("bin4", config_json=_with_runner(binary=str(tmp_path / "Kiro-CLI.EXE")))
    assert res["status"] == "ok", res


def test_init_config_path_checks_binary(runs, tmp_path):
    p = tmp_path / "exp.yaml"
    raw = _with_runner(binary="calc.exe")
    raw["tasks_dir"] = str(ROOT / "tasks")
    raw["pool_path"] = str(ROOT / "rules.yaml")
    p.write_text(yaml.safe_dump(raw), encoding="utf-8")
    res = mcp_server.init("bin5", config_path=str(p))
    assert res["status"] == "error" and "runner.binary" in res["error"]
    assert not runs.exists() or not any(runs.iterdir())


def test_allow_any_binary_env_lifts_name_check(runs, monkeypatch):
    monkeypatch.setenv(mcp_server.ALLOW_ANY_BINARY_ENV, "1")
    res = mcp_server.init("bin6", config_json=_with_runner(binary="calc.exe"))
    assert res["status"] == "ok", res


def test_run_rejects_snapshot_with_foreign_binary(runs, monkeypatch):
    monkeypatch.setenv(mcp_server.ALLOW_ANY_BINARY_ENV, "1")
    assert mcp_server.init("bin7", config_json=_with_runner(binary="calc.exe"))["status"] == "ok"
    monkeypatch.delenv(mcp_server.ALLOW_ANY_BINARY_ENV)
    with mock.patch.object(mcp_server.JOB_MANAGER, "start", return_value="j") as start:
        res = mcp_server.run("bin7")
    assert res["status"] == "error" and "runner.binary" in res["error"]
    start.assert_not_called()


# ---- max_runs ceiling ----------------------------------------------------------------

def _init_dry(name: str) -> None:
    assert mcp_server.init(name, config_json=_raw())["status"] == "ok"


@pytest.mark.parametrize("tool", ["run", "resume"])
def test_max_runs_above_ceiling_rejected_and_starts_no_job(runs, tool):
    _init_dry("cap1")
    with mock.patch.object(mcp_server.JOB_MANAGER, "start", return_value="j") as start:
        res = getattr(mcp_server, tool)("cap1", dry_run=True, max_runs=1001)
    assert res["status"] == "error"
    assert "1000" in res["error"] and mcp_server.MAX_RUNS_CEILING_ENV in res["error"]
    start.assert_not_called()


def test_max_runs_at_ceiling_accepted(runs):
    _init_dry("cap2")
    with mock.patch.object(mcp_server.JOB_MANAGER, "start", return_value="j") as start:
        res = mcp_server.run("cap2", dry_run=True, max_runs=1000)
    assert res["status"] == "ok", res
    start.assert_called_once()


def test_ceiling_raised_by_env(runs, monkeypatch):
    _init_dry("cap3")
    monkeypatch.setenv(mcp_server.MAX_RUNS_CEILING_ENV, "5000")
    with mock.patch.object(mcp_server.JOB_MANAGER, "start", return_value="j") as start:
        res = mcp_server.resume("cap3", dry_run=True, max_runs=4000)
        over = mcp_server.resume("cap3", dry_run=True, max_runs=5001)
    assert res["status"] == "ok", res
    assert over["status"] == "error"
    start.assert_called_once()


def test_invalid_ceiling_env_falls_back_to_default(monkeypatch):
    monkeypatch.setenv(mcp_server.MAX_RUNS_CEILING_ENV, "lots")
    assert mcp_server.max_runs_ceiling() == mcp_server.MAX_RUNS_CEILING_DEFAULT


# ---- runs_dir roots ------------------------------------------------------------------

def test_runs_dir_outside_roots_rejected(runs, tmp_path):
    outside = tmp_path / "elsewhere"
    res = mcp_server.init("rd1", config_json=_raw(), runs_dir=str(outside))
    assert res["status"] == "error" and "runs_dir" in res["error"]
    assert mcp_server.RUNS_DIRS_ENV in res["error"]
    assert not outside.exists()
    for call in (lambda: mcp_server.run("rd1", runs_dir=str(outside)),
                 lambda: mcp_server.resume("rd1", runs_dir=str(outside)),
                 lambda: mcp_server.eval_heldout("rd1", runs_dir=str(outside)),
                 lambda: mcp_server.report("rd1", runs_dir=str(outside)),
                 lambda: mcp_server.experiment_status("rd1", runs_dir=str(outside))):
        assert call()["status"] == "error"


def test_runs_dir_dotdot_escape_rejected(runs):
    res = mcp_server.init("rd2", config_json=_raw(), runs_dir=str(runs / ".." / "escape"))
    assert res["status"] == "error" and "runs_dir" in res["error"]


def test_runs_dir_inside_default_root_accepted(runs):
    res = mcp_server.init("rd3", config_json=_raw(), runs_dir=str(runs / "sub"))
    assert res["status"] == "ok", res


def test_runs_dir_inside_listed_root_accepted(runs, tmp_path, monkeypatch):
    extra = tmp_path / "extra_root"
    monkeypatch.setenv(mcp_server.RUNS_DIRS_ENV, str(extra))
    res = mcp_server.init("rd4", config_json=_raw(), runs_dir=str(extra / "nested"))
    assert res["status"] == "ok", res
    assert (extra / "nested" / "rd4" / "config.json").is_file()
