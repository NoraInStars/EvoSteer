"""api_key-mode preflight is unchanged by the login-auth feature."""

from __future__ import annotations

import dataclasses
from pathlib import Path

from hypothesis import HealthCheck, given, settings, strategies as st

from evosteer import service
from evosteer.config import ExperimentConfig, IsolationConfig

LEAK_MESSAGES = st.lists(
    st.one_of(
        st.sampled_from(["MODE: isolated", "WARNING: something", "ERROR: leak found"]),
        st.text(min_size=1, max_size=20).map(lambda s: "ERROR: " + s),
        st.text(min_size=1, max_size=20).map(lambda s: "WARNING: " + s),
    ),
    max_size=4,
)


def _reference(dry_run, key_set, cli_err, leak_msgs):
    """Pre-feature behavior of run_preflight_checks."""
    failures: list[str] = []
    notes: list[str] = []
    if not dry_run:
        if not key_set:
            failures.append("KIRO_API_KEY is not set in the process environment")
        if cli_err:
            failures.append(cli_err)
    for msg in leak_msgs:
        if msg.startswith("ERROR:"):
            failures.append(msg[len("ERROR:"):].strip())
        else:
            notes.append(msg)
    return failures, notes


# Feature: kiro-cli-login-auth, Property 10: Existing api_key-mode preflight behavior is byte-identical to before this feature
# **Validates: Requirements 2.1, 2.2, 2.4**
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    dry_run=st.booleans(),
    key_set=st.booleans(),
    cli_err=st.one_of(st.none(), st.text(min_size=1, max_size=30)),
    leak_msgs=LEAK_MESSAGES,
    explicit_auth=st.booleans(),
    isolate_home=st.booleans(),
)
def test_api_key_preflight_unchanged(
    monkeypatch, dry_run, key_set, cli_err, leak_msgs, explicit_auth, isolate_home
):
    if key_set:
        monkeypatch.setenv("KIRO_API_KEY", "k")
    else:
        monkeypatch.delenv("KIRO_API_KEY", raising=False)
    monkeypatch.setattr(service, "preflight_leak_check", lambda iso, home=None: list(leak_msgs))

    cfg = ExperimentConfig(name="x", seed=0, tasks_dir=Path("."), pool_path=Path("."),
                           isolation=IsolationConfig(isolate_home=isolate_home))
    if explicit_auth:
        cfg = dataclasses.replace(cfg, runner=dataclasses.replace(cfg.runner, auth="api_key"))
    assert cfg.runner.auth == "api_key"

    def boom(*_a, **_k):
        raise AssertionError("login probe must not run in api_key mode")

    notes: list[str] = []
    failures = service.run_preflight_checks(
        cfg, dry_run, home=Path("/nonexistent-home"),
        kiro_cli_check=lambda b: cli_err, notes=notes, login_probe=boom,
    )
    assert (failures, notes) == _reference(dry_run, key_set, cli_err, leak_msgs)
