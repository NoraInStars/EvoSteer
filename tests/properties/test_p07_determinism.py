"""Property 7: Seeded determinism.

**Validates: Requirements 15.7, 15.8, 15.9**
"""

from __future__ import annotations

import dataclasses
from random import Random

from hypothesis import given, settings, strategies as st

from evosteer.evaluate import BudgetExceeded
from evosteer.evolve import breed, generation_rng, init_population, structural_mutate
from evosteer.genome import GenomeLimits
from evosteer.mutator import MutationOutcome
from tests.strategies import fitness_maps, genomes, pools, seeds


class DetMutator:
    """Deterministic: all randomness from the sub_rng it is given."""

    def __init__(self, limits):
        self.limits = limits

    def mutate(self, parent, pool, rng, failures):
        g = structural_mutate(parent, pool, rng, self.limits)
        return MutationOutcome(
            genome=dataclasses.replace(g, origin="llm"), new_rules=(), source="llm"
        )


class FailingMutator:
    """Fake mutator that fails after consuming some of its sub_rng."""

    def mutate(self, parent, pool, rng, failures):
        rng.random()
        raise BudgetExceeded("cap")


class InvalidMutator:
    """Returns an invalid outcome (unknown rule id)."""

    def mutate(self, parent, pool, rng, failures):
        from evosteer.genome import Genome

        rng.random()
        return MutationOutcome(
            genome=Genome(rule_ids=("no-such-rule",), origin="llm"),
            new_rules=(),
            source="llm",
        )


@st.composite
def scenario(draw):
    pool = draw(pools(min_rules=5, max_rules=20))
    limits = GenomeLimits()
    elites = draw(st.lists(genomes(pool, limits), min_size=1, max_size=4))
    scores = draw(fitness_maps(elites))
    return dict(
        pool=pool,
        limits=limits,
        elites=elites,
        scores=scores,
        seed=draw(seeds()),
        n=draw(st.integers(0, 8)),
        p_llm=draw(st.sampled_from([0.0, 0.5, 1.0])),
        p_cx=draw(st.sampled_from([0.0, 0.5, 1.0])),
    )


def _run(s, mutator, seed=None):
    rng = Random(s["seed"] if seed is None else seed)
    res = breed(
        s["elites"], s["scores"], rng, s["n"], s["pool"], s["limits"],
        mutator, s["p_llm"], s["p_crossover"] if "p_crossover" in s else s["p_cx"],
    )
    return res, rng.getstate()


def _key(res):
    children, pool, outcomes = res
    return (
        [(c.rule_ids, c.origin, c.parents) for c in children],
        sorted(pool.rules),
        [(o.genome.rule_ids, o.source, o.reason) for o in outcomes],
    )


@settings(max_examples=200, deadline=None)
@given(scenario())
def test_breed_deterministic_with_deterministic_mutator(s):
    a, sa = _run(s, DetMutator(s["limits"]))
    b, sb = _run(s, DetMutator(s["limits"]))
    assert _key(a) == _key(b)
    assert sa == sb


@settings(max_examples=200, deadline=None)
@given(scenario())
def test_breed_deterministic_without_mutator_and_with_budget_error(s):
    for make in (lambda: None, FailingMutator):
        a, sa = _run(s, make())
        b, sb = _run(s, make())
        assert _key(a) == _key(b)
        assert sa == sb
        children, _, outcomes = a
        assert len(children) == s["n"]
        for o in outcomes:
            assert o.source == "fallback"
            assert o.genome.origin == "fallback"


@settings(max_examples=200, deadline=None)
@given(scenario())
def test_main_rng_consumption_independent_of_mutator_outcome(s):
    states = []
    for m in (None, FailingMutator(), DetMutator(s["limits"]), InvalidMutator()):
        _, st_ = _run(s, m)
        states.append(st_)
    assert all(x == states[0] for x in states)


@settings(max_examples=200, deadline=None)
@given(scenario())
def test_fallback_children_origin(s):
    (children, _, outcomes), _ = _run(s, None)
    assert len(outcomes) == sum(1 for c in children if c.origin == "fallback")
    assert all(o.source == "fallback" for o in outcomes)


@settings(max_examples=200, deadline=None)
@given(seeds(), st.integers(0, 1000))
def test_generation_rng_same_args_same_stream(seed, gen):
    a, b = generation_rng(seed, gen), generation_rng(seed, gen)
    assert [a.random() for _ in range(10)] == [b.random() for _ in range(10)]


@settings(max_examples=200, deadline=None)
@given(seeds(), st.integers(0, 1000), st.integers(1, 1000))
def test_generation_rng_differs_across_generations(seed, gen, delta):
    a, b = generation_rng(seed, gen), generation_rng(seed, gen + delta)
    assert [a.random() for _ in range(5)] != [b.random() for _ in range(5)]


@settings(max_examples=200, deadline=None)
@given(st.data(), seeds(), st.integers(0, 50))
def test_init_population_deterministic(data, seed, gen):
    pool = data.draw(pools(min_rules=8, max_rules=20))
    limits = GenomeLimits()
    size = data.draw(st.integers(1, 4))
    seed_genomes = data.draw(st.lists(genomes(pool, limits), max_size=2))
    a = init_population(pool, generation_rng(seed, gen), size, limits, seed_genomes)
    b = init_population(pool, generation_rng(seed, gen), size, limits, seed_genomes)
    assert [g.rule_ids for g in a] == [g.rule_ids for g in b]
