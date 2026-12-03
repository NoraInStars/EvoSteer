# Feature: kiro-cli-login-auth, Property 7: Docker isolation and login auth are mutually exclusive at preflight, for every input that resolves to login
"""Validates: Requirements 4.8"""

from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from evosteer import sandbox, service
from evosteer.config import ExperimentConfig, IsolationConfig
from evosteer.runner import LoginProbeResult, RunnerConfig


@st.composite
def _login_resolving_inputs(draw):
    """(cfg, KIRO_API_KEY value or None, cli check passes) where docker=True and auth resolves to login."""
    auth = draw(st.sampled_from(["login", "auto"]))
    if auth == "login":
        key = draw(st.one_of(st.none(), st.just(""), st.text(alphabet="abcXYZ019-_", min_size=1, max_size=12)))
    else:
        key = draw(st.sampled_from([None, ""]))
    cfg = ExperimentConfig(
        name="x", seed=0, tasks_dir=Path("."), pool_path=Path("."),
        runner=RunnerConfig(auth=auth),
        isolation=IsolationConfig(docker=True, isolate_home=draw(st.booleans())),
    )
    return cfg, key, draw(st.booleans())


# **Validates: Requirements 4.8**
@settings(max_examples=100, deadline=None)
@given(_login_resolving_inputs())
def test_property_7_docker_login_mutually_exclusive(inputs):
    cfg, key, cli_ok = inputs
    probe_calls: list[str] = []
    constructed: list[int] = []

    def probe(binary, env):
        probe_calls.append(binary)
        return LoginProbeResult(ok=True, provider="p", message="")

    def cli_check(binary):
        return None if cli_ok else "no cli"

    with pytest.MonkeyPatch.context() as mp:
        if key is None:
            mp.delenv("KIRO_API_KEY", raising=False)
        else:
            mp.setenv("KIRO_API_KEY", key)
        orig_init = sandbox.DockerSandbox.__init__

        def spy(self, *a, **k):
            constructed.append(1)
            orig_init(self, *a, **k)

        mp.setattr(sandbox.DockerSandbox, "__init__", spy)
        failures = service.run_preflight_checks(
            cfg, False, home=Path("/nonexistent-home"),
            kiro_cli_check=cli_check, login_probe=probe,
        )

    assert any("Docker" in f and "api_key" in f for f in failures), failures
    assert probe_calls == []
    assert constructed == []
