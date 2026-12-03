"""Tool_Server login-mode start path (Requirements 1.7, 7.1-7.6)."""

from __future__ import annotations

import inspect
import os
from pathlib import Path
from unittest import mock

from evosteer import mcp_server, service
from evosteer.config import ExperimentConfig, IsolationConfig
from evosteer.runner import LoginProbeResult, RunnerConfig


def _cfg(auth="login"):
    return ExperimentConfig(
        name="x", seed=0, tasks_dir=Path("."), pool_path=Path("."),
        runner=RunnerConfig(auth=auth),
        isolation=IsolationConfig(isolate_home=False, docker=False),
    )


def _start(probe_ok: bool, tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "KIRO_API_KEY"}
    env["EVOSTEER_RUNS_DIRS"] = str(tmp_path)
    probe = LoginProbeResult(probe_ok, "Google" if probe_ok else None, "not logged in; run kiro-cli login")
    with mock.patch.dict(os.environ, env, clear=True), \
            mock.patch.object(service, "_load_experiment", return_value=(tmp_path, _cfg())), \
            mock.patch.object(service, "check_kiro_cli", return_value=None), \
            mock.patch.object(service, "preflight_leak_check", return_value=[]), \
            mock.patch.object(service, "run_login_probe", return_value=probe), \
            mock.patch.object(mcp_server.JOB_MANAGER, "start", return_value="job1") as start:
        result = mcp_server.run("exp", runs_dir=str(tmp_path))
    return result, start


def test_login_probe_failure_returns_error_and_starts_no_job(tmp_path):
    result, start = _start(False, tmp_path)
    assert result["status"] == "error"
    assert result["exit_code"] == service.EXIT_PREFLIGHT
    assert "kiro-cli login" in result["error"]
    start.assert_not_called()


def test_login_success_starts_job_with_auth_notes_without_api_key(tmp_path):
    result, start = _start(True, tmp_path)
    assert result["status"] == "ok"
    assert result["data"]["job_id"] == "job1"
    assert "AUTH: resolved mode is login" in result["warnings"]
    start.assert_called_once()


def test_tools_have_no_auth_or_credential_parameter():
    for tool in (mcp_server.run, mcp_server.resume, mcp_server.eval_heldout):
        names = set(inspect.signature(tool).parameters)
        assert not {n for n in names if "auth" in n or "key" in n or "token" in n}


def test_tool_parameter_lists_unchanged():
    expected = {
        mcp_server.run: ["experiment", "generations", "dry_run", "max_runs", "runs_dir"],
        mcp_server.resume: ["experiment", "generations", "dry_run", "max_runs", "runs_dir"],
        mcp_server.eval_heldout: ["experiment", "repeats", "dry_run", "runs_dir"],
    }
    for tool, params in expected.items():
        assert list(inspect.signature(tool).parameters) == params


def test_login_probe_failure_error_is_masked_and_mentions_login(tmp_path):
    secret = "s3cr3t-key-value"
    env = {k: v for k, v in os.environ.items() if k != "KIRO_API_KEY"}
    env["EVOSTEER_RUNS_DIRS"] = str(tmp_path)
    env["KIRO_API_KEY"] = secret
    probe = LoginProbeResult(False, None, f"not logged in ({secret}); run kiro-cli login")
    with mock.patch.dict(os.environ, env, clear=True), \
            mock.patch.object(service, "_load_experiment", return_value=(tmp_path, _cfg())), \
            mock.patch.object(service, "check_kiro_cli", return_value=None), \
            mock.patch.object(service, "preflight_leak_check", return_value=[]), \
            mock.patch.object(service, "run_login_probe", return_value=probe), \
            mock.patch.object(mcp_server.JOB_MANAGER, "start", return_value="job1") as start:
        result = mcp_server.run("exp", runs_dir=str(tmp_path))
    assert result["status"] == "error"
    assert secret not in str(result)
    assert "kiro-cli login" in result["error"]
    start.assert_not_called()


def test_envelope_masks_secret_in_warnings_and_data(monkeypatch):
    monkeypatch.setenv("KIRO_API_KEY", "topsecret")
    out = mcp_server.envelope("ok", warnings=["w topsecret"], data={"k": ["topsecret"]})
    assert "topsecret" not in str(out)
