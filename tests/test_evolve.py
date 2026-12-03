"""Unit tests for evosteer.evolve (Requirements 15.1, 15.2, 15.3, 15.12)."""

from __future__ import annotations

from random import Random

from evosteer.evaluate import BudgetExceeded, Fitness
from evosteer.evolve import (
    breed,
    init_population,
    rank,
    select_elites,
    tournament,
)
from evosteer.genome import Genome, GenomeLimits, Rule, RulePool
from evosteer.mutator import MutationOutcome

POOL = RulePool(
    {
        "a": Rule("a", "aaaa", "c"),
        "b": Rule("b", "bb", "c"),
        "c": Rule("c", "cccccc", "c"),
        "d": Rule("d", "d", "c"),
    }
)
LIMITS = GenomeLimits(min_rules=1, max_rules=3)


def G(*ids: str) -> Genome:
    return Genome(rule_ids=tuple(ids))


def F(mean):
    return Fitness(mean=mean, n=1, std=0.0, harness_errors=0)


def test_rank_higher_mean_first_and_null_last():
    ga, gb, gc = G("a"), G("b"), G("c")
    scores = {ga.genome_id: F(0.5), gb.genome_id: F(None), gc.genome_id: F(0.9)}
    ranked = rank([ga, gb, gc], scores, POOL)
    assert ranked == [gc, ga, gb]


def test_rank_unevaluated_is_last():
    ga, gb = G("a"), G("b")
    assert rank([gb, ga], {ga.genome_id: F(0.0)}, POOL) == [ga, gb]


def test_rank_tie_shorter_first_then_id():
    long_g, short_g = G("c"), G("d")
    scores = {long_g.genome_id: F(1.0), short_g.genome_id: F(1.0)}
    assert rank([long_g, short_g], scores, POOL) == [short_g, long_g]
    # equal length ("a" vs "b"+... use two genomes of same total chars)
    x, y = G("b", "d"), G("d", "b")  # both 3 chars
    scores = {x.genome_id: F(1.0), y.genome_id: F(1.0)}
    expected = sorted([x, y], key=lambda g: g.genome_id)
    assert rank([x, y], scores, POOL) == expected
    assert rank([y, x], scores, POOL) == expected


def test_tournament_picks_best_of_draws():
    ga, gb, gc = G("a"), G("b"), G("c")
    scores = {ga.genome_id: F(0.1), gb.genome_id: F(0.9), gc.genome_id: F(0.5)}
    pop = [ga, gb, gc]
    seed_rng = Random(3)
    probe = Random(3)
    drawn = [pop[probe.randrange(3)] for _ in range(3)]
    expected = rank(drawn, scores, POOL)[0]
    assert tournament(pop, scores, seed_rng, 3, POOL) == expected


def test_tournament_size_one_returns_a_member():
    pop = [G("a"), G("b")]
    assert tournament(pop, {}, Random(0), 1, POOL) in pop


def test_init_population_keeps_seeds_first_in_order():
    s1, s2 = G("c"), G("a", "b")
    pop = init_population(POOL, Random(1), 6, LIMITS, seeds=[s1, s2])
    assert pop[:2] == [s1, s2]
    assert len(pop) == 6
    assert len({g.genome_id for g in pop}) == 6


def test_select_elites_fewer_distinct_than_k():
    ga, gb = G("a"), G("b")
    pop = [ga, ga, gb, ga]
    scores = {ga.genome_id: F(1.0), gb.genome_id: F(0.5)}
    elites = select_elites(pop, scores, 5, POOL)
    assert elites == [ga, gb]


class _Raises:
    def mutate(self, parent, pool, rng, failures):
        raise BudgetExceeded("over")


class _Accepts:
    def __init__(self):
        self.new = Rule("n1", "new rule", "c", origin="llm")

    def mutate(self, parent, pool, rng, failures):
        g = Genome(rule_ids=(*parent.rule_ids, "n1"), parents=(parent.genome_id,))
        return MutationOutcome(genome=g, new_rules=(self.new,), source="llm")


def _breed(mutator):
    elites = [G("a"), G("b")]
    scores = {e.genome_id: F(0.5) for e in elites}
    return breed(
        elites, scores, Random(0), 3, POOL, LIMITS, mutator,
        p_llm=1.0, p_crossover=0.0,
    )


def test_breed_absent_mutator_falls_back():
    children, pool, outcomes = _breed(None)
    assert len(children) == 3
    assert pool == POOL
    assert [o.source for o in outcomes] == ["fallback"] * 3
    assert all(c.origin == "fallback" for c in children)


def test_breed_budget_exceeded_falls_back():
    children, pool, outcomes = _breed(_Raises())
    assert len(children) == 3
    assert pool == POOL
    assert all(o.source == "fallback" and o.reason == "budget" for o in outcomes)


def test_breed_accepted_mutator_extends_pool():
    children, pool, outcomes = _breed(_Accepts())
    assert "n1" in pool.rules
    assert all(o.source == "llm" for o in outcomes)
    assert all(c.origin == "llm" and "n1" in c.rule_ids for c in children)
