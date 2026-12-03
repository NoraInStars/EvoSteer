"""Property 6: Rendering is invertible and deterministic.

**Validates: Requirements 2.1, 2.2, 2.3, 2.4, 2.5, 2.6**
"""

from hypothesis import given, settings, strategies as st

from evosteer.genome import baseline_genome, parse_rendered, render_steering

from tests.strategies import genomes, pools


@st.composite
def pool_and_genome(draw):
    pool = draw(pools())
    return pool, draw(genomes(pool))


@settings(max_examples=100, deadline=None)
@given(pool_and_genome())
def test_render_roundtrip_and_determinism(pg):
    pool, g = pg
    out = render_steering(g, pool)
    assert parse_rendered(out) == [pool.get(i).text for i in g.rule_ids]
    assert "\r" not in out
    assert out.endswith("\n") and not out.endswith("\n\n")
    assert out == render_steering(g, pool)


@settings(max_examples=25, deadline=None)
@given(pools())
def test_baseline_renders_empty_and_roundtrips(pool):
    out = render_steering(baseline_genome(), pool)
    assert parse_rendered(out) == []
    assert "\r" not in out and out.endswith("\n") and not out.endswith("\n\n")
