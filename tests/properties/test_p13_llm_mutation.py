"""Property 13: an LLM mutation always yields a valid genome.

**Validates: Requirements 17.6, 17.8, 17.10**
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from random import Random

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

from evosteer.evaluate import BudgetExceeded, BudgetGuard
from evosteer.evolve import structural_mutate
from evosteer.genome import GenomeLimits, validate_genome
from evosteer.mutator import LlmMutator
from evosteer.runner import FakeOutcome, FakeRunner
from evosteer.util import sha256_hex

from tests.strategies import genomes, pools, seeds

LIMITS = GenomeLimits()
KINDS = ["valid", "malformed", "schema", "empty", "harness", "unknown_keep", "over_limit"]
_FALLBACK_PREFIXES = ("mutator_harness_error", "no_json", "schema:", "genome:")


def _stdout_for(kind: str, pool, parent, tag: str) -> FakeOutcome:
    if kind == "valid":
        rules = [{"text": f"new rule {tag} {i}", "keep_id": None} for i in range(2)]
        rules.append({"text": "kept", "keep_id": parent.rule_ids[0]})
        return FakeOutcome(stdout="noise\n" + json.dumps({"rules": rules, "rationale": "r"}))
    if kind == "malformed":
        return FakeOutcome(stdout='{"rules": [{"text": "x", ')
    if kind == "schema":
        return FakeOutcome(stdout=json.dumps({"rules": [{"text": 5}]}))
    if kind == "empty":
        return FakeOutcome(stdout="")
    if kind == "harness":
        return FakeOutcome(stdout=json.dumps({"rules": [{"text": "ok"}]}), code=1)
    if kind == "unknown_keep":
        return FakeOutcome(
            stdout=json.dumps({"rules": [{"text": "t", "keep_id": "does-not-exist-" + tag}]})
        )
    # over_limit
    rules = [{"text": f"r {tag} {i}", "keep_id": None} for i in range(LIMITS.max_rules + 1)]
    return FakeOutcome(stdout=json.dumps({"rules": rules}))


@st.composite
def cases(draw):
    pool = draw(pools())
    parent = draw(genomes(pool, LIMITS))
    return pool, parent, draw(st.sampled_from(KINDS)), draw(seeds())


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(cases())
def test_llm_mutation_always_valid(case):
    pool, parent, kind, seed = case
    outcome_script = _stdout_for(kind, pool, parent, str(seed))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "tmp").mkdir()
        mut = LlmMutator(
            FakeRunner(lambda w, p, a: outcome_script),
            BudgetGuard(10_000),
            LIMITS,
            {"name": "mutator"},
            gen_dir=root / "gen",
            environ={},
            tmp_root=root / "tmp",
        )
        out = mut.mutate(parent, pool, Random(seed), [])

    full_pool = pool.with_rules(out.new_rules)
    assert validate_genome(out.genome, full_pool, LIMITS) == []

    if kind == "valid":
        assert out.source == "llm"
        assert out.genome.origin == "llm"
        assert len(out.new_rules) == 2
        for r in out.new_rules:
            assert r.id == "llm-" + sha256_hex(r.text.strip())[:8]
        assert out.genome.rule_ids[-1] == parent.rule_ids[0]
    else:
        assert out.source == "fallback"
        assert out.reason.startswith(_FALLBACK_PREFIXES)
        assert out.new_rules == ()
        assert out.genome.origin == "fallback"
        assert out.genome.parents == (parent.genome_id,)
        expected = structural_mutate(parent, pool, Random(seed), LIMITS)
        assert out.genome.rule_ids == expected.rule_ids
        if kind == "harness":
            assert out.reason == "mutator_harness_error"
        elif kind in ("malformed", "empty"):
            assert out.reason == "no_json"
        else:
            assert out.reason.startswith("schema:")


@settings(max_examples=10, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(cases())
def test_exhausted_budget_raises_budget_exceeded(case):
    pool, parent, _kind, seed = case
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        runner = FakeRunner(lambda w, p, a: FakeOutcome(stdout=""))
        mut = LlmMutator(
            runner, BudgetGuard(0), LIMITS, {"name": "mutator"},
            gen_dir=root / "gen", environ={}, tmp_root=root,
        )
        with pytest.raises(BudgetExceeded):
            mut.mutate(parent, pool, Random(seed), [])
        assert runner.calls == []
