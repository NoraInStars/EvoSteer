"""Opt-in real-Kiro mutator check (`pytest -m kiro`).

Skipped by tests/conftest.py when KIRO_API_KEY is unset, so no real call is made
without a key.
"""

from __future__ import annotations

import os
from pathlib import Path
from random import Random

import pytest

from evosteer.config import default_mutator_agent
from evosteer.evaluate import BudgetGuard
from evosteer.genome import Genome, GenomeLimits, load_pool, validate_genome
from evosteer.mutator import FailureSummary, LlmMutator
from evosteer.runner import KiroRunner, RunnerConfig

pytestmark = pytest.mark.kiro

ROOT = Path(__file__).resolve().parents[2]


def test_real_mutator_call_returns_valid_genome(tmp_path, capsys):
    limits = GenomeLimits()
    pool = load_pool(ROOT / "rules.yaml", limits)
    parent = Genome(rule_ids=tuple(list(pool.rules)[:3]), origin="init")
    failures = [
        FailureSummary(
            task_id="fizzbuzz-cli",
            score=0.4,
            failure_messages=("test_multiples_of_15 failed: expected 'FizzBuzz'",),
            transcript_tail="agent stopped before running the tests",
        ),
        FailureSummary(
            task_id="fizzbuzz-cli",
            score=0.6,
            failure_messages=("test_cli_range failed: wrong exit code",),
            transcript_tail="",
        ),
    ]
    runner = KiroRunner(RunnerConfig(model=os.environ.get("EVOSTEER_KIRO_MODEL") or None))
    mutator = LlmMutator(
        runner,
        BudgetGuard(5),
        limits,
        default_mutator_agent(),
        tmp_path / "gen",
        environ=dict(os.environ),
        tmp_root=tmp_path,
    )
    outcome = mutator.mutate(parent, pool, Random(0), failures)

    errors = validate_genome(outcome.genome, pool.with_rules(outcome.new_rules), limits)
    with capsys.disabled():
        print(f"\n[mutator] source={outcome.source} reason={outcome.reason!r} "
              f"rules={len(outcome.genome.rule_ids)} new_rules={len(outcome.new_rules)}")
    assert not errors, errors
    assert outcome.source in ("llm", "fallback")
    if outcome.source == "fallback":
        assert outcome.reason.strip(), "fallback must carry a non-empty reason"
