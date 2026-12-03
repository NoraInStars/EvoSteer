"""Property 1: Rendering round-trips through the dashboard's own renderer.

**Validates: Requirements 7.11**
"""

from hypothesis import given, settings, strategies as st

from evosteer.dashboard.reader.diff import parse_rendered, render_steering_from_pool

# Rule text lines: any characters except line breaks recognised by the renderer/parser.
_line = st.text(
    alphabet=st.characters(blacklist_characters="\r\n", blacklist_categories=("Cs",)),
    max_size=40,
)
_rule_text = st.lists(_line, min_size=1, max_size=4).map("\n".join)


@st.composite
def _pool_and_ids(draw):
    n = draw(st.integers(1, 12))
    texts = draw(st.lists(_rule_text, min_size=n, max_size=n))
    pool = {f"r{i:02d}": {"id": f"r{i:02d}", "text": t} for i, t in enumerate(texts)}
    # A genome may be empty (baseline) or hold any ordered subset of the pool.
    ids = draw(st.lists(st.sampled_from(sorted(pool)), unique=True, max_size=n))
    return pool, ids


@settings(max_examples=200)
@given(_pool_and_ids())
def test_render_then_parse_returns_rule_texts(data):
    pool, ids = data
    rendered = render_steering_from_pool(ids, pool)
    assert rendered is not None
    assert parse_rendered(rendered) == [pool[i]["text"] for i in ids]


@settings(max_examples=100)
@given(_pool_and_ids())
def test_round_trip_survives_crlf_normalisation(data):
    pool, ids = data
    rendered = render_steering_from_pool(ids, pool)
    assert rendered is not None
    assert parse_rendered(rendered.replace("\n", "\r\n")) == [pool[i]["text"] for i in ids]
