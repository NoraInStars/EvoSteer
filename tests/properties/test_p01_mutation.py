"""Property 1: Mutation preserves validity.

**Validates: Requirements 15.5, 15.6**
"""

from __future__ import annotations

from random import Random

from hypothesis import given, strategies as st

from evosteer.evolve import structural_mutate
from evosteer.genome import GenomeLimits, validate_genome
from tests.strategies import genomes, pools, seeds


@st.composite
def scenario(draw):
    pool = draw(pools(min_rules=1, max_rules=15))
    lo = draw(st.integers(1, min(3, len(pool.rules))))
    hi = draw(st.integers(lo, 12))
    limits = GenomeLimits(min_rules=lo, max_rules=hi)
    g = draw(genomes(pool, limits))
    return pool, limits, g, draw(seeds())


@given(scenario())
def test_mutation_yields_valid_genome(s):
    pool, limits, g, seed = s
    if validate_genome(g, pool, limits):  # fallback genome may be invalid under tiny pools
        return
    m = structural_mutate(g, pool, Random(seed), limits)
    assert validate_genome(m, pool, limits) == []
    assert m.origin == "mutation"
    assert m.parents == (g.genome_id,)


@given(pools(min_rules=1, max_rules=1), seeds())
def test_identity_mutant_when_no_operator_legal(pool, seed):
    limits = GenomeLimits(min_rules=1, max_rules=1)
    (rid,) = pool.rules
    from evosteer.genome import Genome

    g = Genome(rule_ids=(rid,), origin="init")
    m = structural_mutate(g, pool, Random(seed), limits)
    assert m.rule_ids == g.rule_ids
    assert m.origin == "mutation"
    assert m.parents == (g.genome_id,)
    assert validate_genome(m, pool, limits) == []
