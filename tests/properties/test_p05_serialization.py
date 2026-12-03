"""Property 5: Serialization round-trips.

**Validates: Requirements 1.4, 3.2, 3.5**
"""

import tempfile
from dataclasses import replace
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from evosteer.genome import (
    Genome,
    GenomeError,
    Rule,
    RulePool,
    genome_from_json,
    genome_to_json,
    load_population,
    save_population,
)

from tests.strategies import genomes, pools

_parent_ids = st.lists(st.text("abcdef0123456789", min_size=8, max_size=64), max_size=2)
_origins = st.sampled_from(["init", "crossover", "mutation", "llm", "fallback", "baseline"])


@st.composite
def pool_and_genome(draw):
    pool = draw(pools())
    g = draw(genomes(pool))
    g = replace(g, parents=tuple(draw(_parent_ids)), origin=draw(_origins))
    return pool, g


@st.composite
def population_case(draw):
    pool = draw(pools())
    gens = draw(st.lists(genomes(pool), min_size=0, max_size=6))
    ids = sorted(pool.rules)
    n_add = draw(st.integers(0, len(ids)))
    add_ids = set(draw(st.permutations(ids))[:n_add])
    additions = [
        replace(pool.rules[i], origin=draw(st.sampled_from(["llm", "pool"])))
        for i in ids
        if i in add_ids
    ]
    base = RulePool({i: r for i, r in pool.rules.items() if i not in add_ids})
    # genomes may only reference rules known to base + additions (always true here)
    return base, additions, gens, draw(st.integers(0, 999))


@settings(max_examples=100, deadline=None)
@given(pool_and_genome())
def test_genome_json_roundtrip(pg):
    _, g = pg
    d = genome_to_json(g)
    back = genome_from_json(d)
    assert back == g
    assert back.rule_ids == g.rule_ids  # order preserved
    assert back.parents == g.parents
    assert back.origin == g.origin
    assert back.genome_id == g.genome_id == d["genome_id"]


@settings(max_examples=100, deadline=None)
@given(pool_and_genome(), st.text("abcdef0123456789", min_size=1, max_size=64))
def test_tampered_genome_id_raises(pg, bogus):
    _, g = pg
    d = genome_to_json(g)
    if bogus == d["genome_id"]:
        bogus += "0"
    d["genome_id"] = bogus
    with pytest.raises(GenomeError):
        genome_from_json(d)


@settings(max_examples=100, deadline=None)
@given(pool_and_genome(), _parent_ids, _origins)
def test_genome_id_depends_only_on_rule_ids(pg, parents, origin):
    _, g = pg
    other = Genome(rule_ids=g.rule_ids, parents=tuple(parents), origin=origin)
    assert other.genome_id == g.genome_id


@settings(max_examples=100, deadline=None)
@given(pool_and_genome())
def test_genome_id_changes_with_rule_ids(pg):
    _, g = pg
    extended = Genome(rule_ids=g.rule_ids + ("zz-extra",))
    assert extended.genome_id != g.genome_id
    if len(g.rule_ids) > 1:
        rev = Genome(rule_ids=tuple(reversed(g.rule_ids)))
        assert rev.genome_id != g.genome_id


@settings(max_examples=50, deadline=None)
@given(population_case())
def test_population_roundtrip_and_byte_identical(case):
    base, additions, gens, generation = case
    with tempfile.TemporaryDirectory() as tmp:
        p1 = save_population(Path(tmp) / "a", generation, gens, additions)
        p2 = save_population(Path(tmp) / "b", generation, gens, additions)
        b1 = p1.read_bytes()
        assert b1 == p2.read_bytes()
        save_population(Path(tmp) / "a", generation, gens, additions)  # repeated save
        assert p1.read_bytes() == b1

        loaded, pool = load_population(Path(tmp) / "a", generation, base)
        assert loaded == gens
        for r in additions:
            assert pool.rules[r.id] == r
        for i, r in base.rules.items():
            assert pool.rules[i] == r
        assert set(pool.rules) == set(base.rules) | {r.id for r in additions}
