"""Property 2: Crossover uses only parents' genes.

**Validates: Requirements 15.4**
"""

from __future__ import annotations

from random import Random

from hypothesis import given, strategies as st

from evosteer.evolve import crossover
from evosteer.genome import GenomeLimits, validate_genome
from tests.strategies import genomes, pools, seeds


@st.composite
def scenario(draw):
    pool = draw(pools(min_rules=5, max_rules=20))
    limits = GenomeLimits()
    a = draw(genomes(pool, limits))
    b = draw(genomes(pool, limits))
    return pool, limits, a, b, draw(seeds())


@given(scenario())
def test_crossover_uses_only_parent_genes(s):
    pool, limits, a, b, seed = s
    child = crossover(a, b, Random(seed), limits, pool)
    assert validate_genome(child, pool, limits) == []
    assert set(child.rule_ids) <= set(a.rule_ids) | set(b.rule_ids)
    assert child.origin == "crossover"
    assert child.parents == (a.genome_id, b.genome_id)
