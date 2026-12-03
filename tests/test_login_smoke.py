"""Smoke tests against a real kiro-cli. See docs/kiro-cli-login-verification.md."""

from __future__ import annotations

import os
import shutil

import pytest

from evosteer.runner import LoginProbeResult, run_login_probe

BINARY = shutil.which("kiro-cli")


@pytest.mark.skipif(BINARY is None, reason="kiro-cli not found on PATH")
def test_run_login_probe_real_binary():
    result = run_login_probe(BINARY, dict(os.environ))
    # Logged in or not, the probe must classify rather than raise.
    assert isinstance(result, LoginProbeResult)


@pytest.mark.skip(
    reason="Linux/macOS XDG_DATA_HOME session lookup is unverified; "
    "see docs/kiro-cli-login-verification.md"
)
def test_unix_session_lookup():
    pass
