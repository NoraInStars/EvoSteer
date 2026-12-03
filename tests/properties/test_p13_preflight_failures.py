"""Property 13: preflight failures block the job and enumerate every failed check."""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

from hypothesis import given, settings, strategies as st

from evosteer import service
from evosteer.config import ExperimentConfig, IsolationConfig


# Feature: kiro-crew-application, Property 13: Preflight failures always block the job and enumerate every failed check
# **Validates: Requirements 6.1, 6.2**
@settings(max_examples=100)
@given(
    key_missing=st.booleans(),
    cli_failed=st.booleans(),
    leak_failed=st.booleans(),
    dry_run=st.booleans(),
)
def test_preflight_enumerates_exactly_the_failed_checks(
    key_missing, cli_failed, leak_failed, dry_run
):
    cfg = ExperimentConfig(name="x", seed=0, tasks_dir=Path("."), pool_path=Path("."),
                           isolation=IsolationConfig())
    cli_msg = "kiro-cli not found: 'kiro-cli' is not on PATH"
    leak_msg = "isolation leak: ~/.kiro/steering is readable"

    def cli_check(_binary):
        return cli_msg if cli_failed else None

    def leak_check(_cfg, _home=None):
        out = ["MODE: local"]
        if leak_failed:
            out.append(f"ERROR: {leak_msg}")
        return out

    env = {k: v for k, v in os.environ.items() if k != "KIRO_API_KEY"}
    if not key_missing:
        env["KIRO_API_KEY"] = "test-key"
    with mock.patch.dict(os.environ, env, clear=True), \
            mock.patch.object(service, "preflight_leak_check", leak_check):
        failures = service.run_preflight_checks(
            cfg, dry_run, home=Path("/nonexistent-home"), kiro_cli_check=cli_check
        )

    expected_key = key_missing and not dry_run
    expected_cli = cli_failed and not dry_run
    key_lines = [f for f in failures if "KIRO_API_KEY" in f]
    assert len(key_lines) == int(expected_key)
    assert (cli_msg in failures) == expected_cli
    assert (leak_msg in failures) == leak_failed
    # one line per failed check, exactly those that failed
    assert len(failures) == int(expected_key) + int(expected_cli) + int(leak_failed)
    assert len(set(failures)) == len(failures)
    # a non-empty list is what makes the job refuse to start
    assert bool(failures) == (expected_key or expected_cli or leak_failed)
