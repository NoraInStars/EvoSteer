"""Login-mode preflight (Requirements 3.1, 3.5)."""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

from hypothesis import given, settings, strategies as st

from evosteer import service
from evosteer.config import ExperimentConfig, IsolationConfig
from evosteer.runner import LoginProbeResult, RunnerConfig


# Feature: kiro-cli-login-auth, Property 9: Login preflight never requires KIRO_API_KEY and never skips the Login_Probe
# **Validates: Requirements 3.1, 3.5**
@settings(max_examples=100, deadline=None)
@given(
    auth_and_key=st.one_of(
        st.tuples(st.just("login"), st.one_of(st.none(), st.text(st.characters(min_codepoint=32, max_codepoint=126), max_size=12))),
        st.tuples(st.just("auto"), st.sampled_from([None, ""])),
    ),
    isolate_home=st.booleans(),
    probe_ok=st.booleans(),
)
def test_login_preflight_never_requires_api_key_and_always_probes(
    auth_and_key, isolate_home, probe_ok
):
    auth, key = auth_and_key
    cfg = ExperimentConfig(
        name="x", seed=0, tasks_dir=Path("."), pool_path=Path("."),
        runner=RunnerConfig(auth=auth),
        isolation=IsolationConfig(isolate_home=isolate_home, docker=False),
    )
    probe_calls: list[str] = []
    cli_calls: list[str] = []

    def fake_probe(binary, env):
        probe_calls.append(binary)
        return LoginProbeResult(probe_ok, "builder-id" if probe_ok else None, "m")

    def fake_cli(binary):
        cli_calls.append(binary)
        return None

    env = {} if key is None else {"KIRO_API_KEY": key}
    with mock.patch.dict(os.environ, env, clear=False):
        if key is None:
            os.environ.pop("KIRO_API_KEY", None)
        with mock.patch.object(service, "preflight_leak_check", lambda *a, **k: []):
            failures = service.run_preflight_checks(
                cfg, False, home=Path("/nonexistent-home"),
                kiro_cli_check=fake_cli, login_probe=fake_probe,
            )

    assert not any("KIRO_API_KEY" in f for f in failures)
    assert len(probe_calls) == 1
    assert len(cli_calls) == 1
    assert (failures == []) == probe_ok
