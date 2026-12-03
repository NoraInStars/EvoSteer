"""Property 18: Pool only grows.

**Validates: Requirements 15.10, 17.7**
"""

from __future__ import annotations

import hashlib
import tempfile
from random import Random

from hypothesis import given, settings, strategies as st

from evosteer.evolve import breed
from evosteer.genome import (
    Genome,
    GenomeLimits,
    Rule,
    RulePool,
    load_population,
    save_population,
)
from evosteer.mutator import MutationOutcome
from tests.strategies import fitness_maps, genomes, pools, seeds


def _llm_rule(text: str) -> Rule:
    sha8 = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    return Rule(id=f"llm-{sha8}", text=text, category="llm", origin="llm")


class NewRuleMutator:
    """Deterministic fake: always proposes one new LLM rule, drawn from sub_rng."""

    def mutate(self, parent, pool, rng, failures):
        text = f"Prefer approach number {rng.randrange(40)} when practical."
        rule = _llm_rule(text)
        return MutationOutcome(
            genome=Genome(rule_ids=(rule.id,), parents=(parent.genome_id,), origin="llm"),
            new_rules=(rule,),
            source="llm",
        )


@st.composite
def scenario(draw):
    pool = draw(pools(min_rules=5, max_rules=20))
    limits = GenomeLimits()
    elites = draw(st.lists(genomes(pool, limits), min_size=1, max_size=4))
    return dict(
        pool=pool,
        limits=limits,
        elites=elites,
        scores=draw(fitness_maps(elites)),
        seed=draw(seeds()),
        n=draw(st.integers(0, 8)),
        p_llm=draw(st.sampled_from([0.0, 0.5, 1.0])),
        p_cx=draw(st.sampled_from([0.0, 0.5, 1.0])),
    )


def _snapshot(pool: RulePool):
    return {k: (r.text, r.category, r.origin) for k, r in pool.rules.items()}


@settings(max_examples=200, deadline=None)
@given(scenario(), st.booleans())
def test_breed_pool_is_superset_and_input_untouched(s, use_mutator):
    pool = s["pool"]
    before = _snapshot(pool)
    before_ids = list(pool.rules)
    mutator = NewRuleMutator() if use_mutator else None
    _, new_pool, outcomes = breed(
        s["elites"], s["scores"], Random(s["seed"]), s["n"], pool, s["limits"],
        mutator, s["p_llm"], s["p_cx"],
    )
    # input pool object not mutated
    assert _snapshot(pool) == before
    assert list(pool.rules) == before_ids
    # superset with every original rule unchanged
    for rid, rule in pool.rules.items():
        assert new_pool.rules[rid] == rule
    # new rules come only from outcomes' new_rules
    added = set(new_pool.rules) - set(pool.rules)
    offered = {r.id: r for o in outcomes for r in o.new_rules}
    assert added <= set(offered)
    for rid in added:
        assert new_pool.rules[rid] == offered[rid]
    if not use_mutator:
        assert added == set()


@settings(max_examples=200, deadline=None)
@given(scenario())
def test_breed_accepts_mutator_rules_when_valid(s):
    s = dict(s, p_llm=1.0, n=max(s["n"], 1))
    _, new_pool, outcomes = breed(
        s["elites"], s["scores"], Random(s["seed"]), s["n"], s["pool"], s["limits"],
        NewRuleMutator(), s["p_llm"], s["p_cx"],
    )
    for o in outcomes:
        for r in o.new_rules:
            assert new_pool.rules[r.id] == r
    assert any(r.origin == "llm" for r in new_pool.rules.values())


@settings(max_examples=200, deadline=None)
@given(pools(min_rules=1, max_rules=15), st.lists(st.integers(0, 30), max_size=8))
def test_with_rules_never_removes_or_alters_existing(pool, nums):
    before = _snapshot(pool)
    new = [_llm_rule(f"llm text {n}") for n in nums]
    grown = pool.with_rules(new)
    assert _snapshot(pool) == before  # original untouched
    for rid, rule in pool.rules.items():
        assert grown.rules[rid] == rule
    assert set(grown.rules) == set(pool.rules) | {r.id for r in new}
    # same text always maps to the same id; re-adding identically is a no-op
    assert grown.with_rules(new).rules == grown.rules
    assert _llm_rule("llm text 1").id == _llm_rule("llm text 1").id


@settings(max_examples=100, deadline=None)
@given(scenario())
def test_pool_additions_round_trip_preserves_grown_pool(s):
    base = s["pool"]
    children, grown, _ = breed(
        s["elites"], s["scores"], Random(s["seed"]), max(s["n"], 1), base, s["limits"],
        NewRuleMutator(), 1.0, s["p_cx"],
    )
    additions = [r for rid, r in grown.rules.items() if rid not in base.rules]
    with tempfile.TemporaryDirectory() as d:
        save_population(d, 3, children, additions)
        loaded, pool2 = load_population(d, 3, base)
    assert loaded == children
    assert pool2.rules == grown.rules
    for rid, rule in base.rules.items():
        assert pool2.rules[rid] == rule
