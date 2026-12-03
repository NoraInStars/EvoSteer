"""Property 1: Experiment name validation rejects the same inputs everywhere.

# Feature: kiro-crew-application, Property 1: Experiment name validation rejects the same inputs everywhere

**Validates: Requirements 2.4**
"""
from __future__ import annotations

import contextlib
import io
from pathlib import Path

from hypothesis import given, settings, strategies as st

from evosteer import cli, service

_RUNS = Path("nonexistent-runs-dir-for-property-1")

_valid = st.from_regex(r"[A-Za-z0-9._-]+", fullmatch=True).filter(
    lambda s: s not in (".", "..") and not s.endswith(".")
)
_invalid = st.one_of(
    st.text(max_size=40).filter(lambda s: not service.is_valid_experiment_name(s)),
    st.sampled_from(["", ".", "..", "a/b", "a\\b", "has space", "x\x00y", "naïve"]),
)


def _cli_report(name: str) -> tuple[int, str]:
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        code = cli.cmd_report(name, _RUNS)
    return code, err.getvalue()


@settings(max_examples=100, deadline=None)
@given(_invalid)
def test_invalid_names_rejected_by_service_and_cli_naming_the_value(name):
    # Feature: kiro-crew-application, Property 1: Experiment name validation rejects the same inputs everywhere
    try:
        service.validate_experiment_name(name)
    except service.InvalidExperimentName as e:
        assert repr(name) in str(e)
    else:
        raise AssertionError("validator accepted an invalid name")

    result = service.report_experiment(name, _RUNS)
    assert not result.ok and repr(name) in result.message

    code, stderr = _cli_report(name)
    assert code == result.exit_code != 0
    assert repr(name) in stderr
    assert not _RUNS.exists()


@settings(max_examples=100, deadline=None)
@given(_valid)
def test_valid_names_pass_validation_everywhere(name):
    # Feature: kiro-crew-application, Property 1: Experiment name validation rejects the same inputs everywhere
    assert service.validate_experiment_name(name) == name
    # Passes name validation; fails later only because the experiment does not exist.
    result = service.report_experiment(name, _RUNS)
    assert "invalid experiment name" not in result.message
    code, stderr = _cli_report(name)
    assert "invalid experiment name" not in stderr
