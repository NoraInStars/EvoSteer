"""Property 3: Elites survive.

**Validates: Requirements 15.2, 15.3, 16.5**
"""

from __future__ import annotations

from hypothesis import given, strategies as st

from evosteer.evolve import rank, select_elites
from tests.strategies import fitness_maps, genomes, pools


@st.composite
def scenario(draw):
    pool = draw(pools(min_rules=5, max_rules=12))
    base = draw(st.lists(genomes(pool), min_size=1, max_size=12))
    # allow duplicate genomes (same id) in the population
    extra = [draw(st.sampled_from(base)) for _ in range(draw(st.integers(0, 3)))]
    pop = base + extra
    scores = draw(fitness_maps(pop))
    k = draw(st.integers(0, len(pop) + 2))
    return pool, pop, scores, k


def _mean(g, scores):
    f = scores.get(g.genome_id)
    return None if f is None else f.mean


def _next_population(elites, offspring, size):
    """Local stand-in for next-generation formation: elites first, then offspring."""
    return (list(elites) + list(offspring))[:size]


@given(scenario())
def test_rank_returns_every_input_once_null_last(s):
    pool, pop, scores, _ = s
    ranked = rank(pop, scores, pool)
    assert len(ranked) == len(pop)
    assert sorted(map(id, ranked)) == sorted(map(id, pop))
    means = [_mean(g, scores) for g in ranked]
    seen_null = False
    for m in means:
        if m is None:
            seen_null = True
        else:
            assert not seen_null
    nums = [m for m in means if m is not None]
    assert nums == sorted(nums, reverse=True)


@given(scenario())
def test_elites_are_distinct_top_of_rank(s):
    pool, pop, scores, k = s
    elites = select_elites(pop, scores, k, pool)
    ids = [g.genome_id for g in elites]
    assert len(elites) <= k
    assert len(set(ids)) == len(ids)
    assert len(elites) == min(k, len({g.genome_id for g in pop}))

    # elites are the first-occurring distinct ids of the ranking
    expected: list[str] = []
    for g in rank(pop, scores, pool):
        if g.genome_id not in expected:
            expected.append(g.genome_id)
    assert ids == expected[: len(ids)]

    if k >= 1:
        assert elites[0].genome_id == rank(pop, scores, pool)[0].genome_id

    # no non-elite has a strictly better mean than any elite
    elite_ids = set(ids)
    for g in pop:
        if g.genome_id in elite_ids:
            continue
        m = _mean(g, scores)
        if m is None:
            continue
        for e in elites:
            em = _mean(e, scores)
            assert em is not None and em >= m


@given(scenario(), st.integers(1, 20))
def test_next_population_starts_with_elites(s, size):
    pool, pop, scores, k = s
    elites = select_elites(pop, scores, min(k, size), pool)
    offspring = [g for g in pop if g.genome_id not in {e.genome_id for e in elites}]
    nxt = _next_population(elites, offspring, size)
    assert nxt[: len(elites)] == elites
    best = rank(pop, scores, pool)[0]
    if elites:
        assert nxt[0].genome_id == best.genome_id
