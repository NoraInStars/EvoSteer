"""Shared service layer: ServiceResult, name validation, preflight (Requirements 2.4, 6.1, 6.2, 12.2, 12.3)."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

from evosteer import service
from evosteer.config import ExperimentConfig, IsolationConfig


def test_service_result_is_frozen_with_default_data():
    r = service.ServiceResult(ok=True, exit_code=0, message="m")
    assert r.data == {}
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.ok = False  # type: ignore[misc]


@pytest.mark.parametrize("name", ["", ".", "..", "a b", "a/b", "é"])
def test_invalid_names_rejected_and_named(name):
    with pytest.raises(service.InvalidExperimentName) as ei:
        service.validate_experiment_name(name)
    assert repr(name) in str(ei.value)


@given(st.from_regex(r"[A-Za-z0-9._-]+", fullmatch=True).filter(
    lambda s: s not in (".", "..") and not s.endswith(".")))
def test_valid_names_accepted(name):
    assert service.validate_experiment_name(name) == name


def test_preflight_checks_return_failure_list(monkeypatch):
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    cfg = ExperimentConfig(name="x", seed=0, tasks_dir=Path("."), pool_path=Path("."),
                           isolation=IsolationConfig())
    failures = service.run_preflight_checks(
        cfg, False, home=Path("/nonexistent-home"), kiro_cli_check=lambda b: "no cli"
    )
    assert any("KIRO_API_KEY" in f for f in failures)
    assert "no cli" in failures
    assert service.run_preflight_checks(cfg, True, home=Path("/nonexistent-home")) == []
