"""Property 18: Token checking is constant in its accept/reject semantics regardless of header multiplicity.

**Validates: Requirements 18.5, 15.17**
"""

from hypothesis import given, settings, strategies as st

from evosteer.dashboard.control import check_token

tokens = st.text(min_size=0, max_size=64)
value_lists = st.lists(tokens, max_size=4)


@settings(max_examples=200)
@given(values=value_lists, expected=tokens)
def test_accepts_iff_single_exact_match(values, expected):
    assert check_token(values, expected) == (len(values) == 1 and values[0] == expected)


@settings(max_examples=200)
@given(token=tokens, n=st.integers(min_value=2, max_value=4))
def test_duplicates_always_rejected(token, n):
    assert check_token([token] * n, token) is False


@settings(max_examples=200)
@given(expected=tokens)
def test_empty_list_rejected(expected):
    assert check_token([], expected) is False


@settings(max_examples=200)
@given(
    base=st.text(alphabet="abcdef0123456789", min_size=1, max_size=64),
    data=st.data(),
)
def test_single_byte_difference_only_depends_on_equality(base, data):
    i = data.draw(st.integers(min_value=0, max_value=len(base) - 1))
    other = data.draw(st.sampled_from([c for c in "abcdef0123456789" if c != base[i]]))
    mutated = base[:i] + other + base[i + 1 :]
    assert len(mutated) == len(base)
    assert check_token([mutated], base) is False
    assert check_token([base], base) is True
