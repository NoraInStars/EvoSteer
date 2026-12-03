"""Property 19: Genome validation is total and exact.

**Validates: Requirements 1.5, 1.6, 1.7**
"""

from hypothesis import given, settings, strategies as st

from evosteer.genome import Genome, GenomeLimits, baseline_genome, validate_genome

from tests.strategies import pools


@st.composite
def case(draw):
    pool = draw(pools(min_rules=3, max_rules=15))
    known = sorted(pool.rules)
    unknown = ["zz-unknown-1", "zz-unknown-2", "?bad id"]
    ids = draw(
        st.lists(
            st.one_of(st.sampled_from(known), st.sampled_from(known), st.sampled_from(unknown)),
            max_size=16,
        )
    )
    lo = draw(st.integers(0, 4))
    limits = GenomeLimits(
        min_rules=lo,
        max_rules=draw(st.integers(max(lo, 1), 14)),
        max_rule_chars=draw(st.integers(1, 700)),
        max_total_chars=draw(st.integers(1, 5000)),
    )
    origin = draw(st.sampled_from(["baseline", "init", "mutation", "crossover"]))
    return pool, Genome(rule_ids=tuple(ids), origin=origin), limits


def oracle(g, pool, lim):
    """Independent oracle: dict of violated condition -> offending ids."""
    ids = list(g.rule_ids)
    v = {}
    unk = {i for i in ids if i not in pool.rules}
    if unk:
        v["unknown"] = unk
    rep = {i for i in ids if ids.count(i) > 1}
    if rep:
        v["repeat"] = rep
    lo = 0 if g.origin == "baseline" else lim.min_rules
    if not (lo <= len(ids) <= lim.max_rules):
        v["count"] = set()
    long_ = {i for i in ids if i in pool.rules and len(pool.rules[i].text) > lim.max_rule_chars}
    if long_:
        v["rulelen"] = long_
    if sum(len(pool.rules[i].text) for i in ids if i in pool.rules) > lim.max_total_chars:
        v["total"] = set()
    return v


@settings(max_examples=200, deadline=None)
@given(case())
def test_validate_exact_and_total(c):
    pool, g, lim = c
    errors = validate_genome(g, pool, lim)  # must not raise
    assert isinstance(errors, list) and all(isinstance(e, str) for e in errors)
    v = oracle(g, pool, lim)
    assert (errors == []) == (not v)
    expected = (
        (1 if "unknown" in v else 0)
        + (1 if "repeat" in v else 0)
        + (1 if "count" in v else 0)
        + len(v.get("rulelen", ()))
        + (1 if "total" in v else 0)
    )
    assert len(errors) == expected
    text = "\n".join(errors)
    for key in ("unknown", "repeat", "rulelen"):
        for rid in v.get(key, ()):
            assert repr(rid) in text


@settings(max_examples=50, deadline=None)
@given(pools(min_rules=3, max_rules=10), st.integers(1, 5))
def test_baseline_exempt_from_min_only(pool, lo):
    lim = GenomeLimits(min_rules=lo, max_rules=12, max_rule_chars=700, max_total_chars=5000)
    assert validate_genome(baseline_genome(), pool, lim) == []
    assert validate_genome(Genome((), origin="init"), pool, lim) != []
    # baseline is still subject to the other conditions
    assert validate_genome(Genome(("zz-unknown-1",), origin="baseline"), pool, lim) != []
