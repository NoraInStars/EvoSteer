"""Property 15: strip_ansi is idempotent and complete.

**Validates: Requirements 6.8**
"""

from __future__ import annotations

from hypothesis import given, strategies as st

from evosteer.runner import strip_ansi

# Text with no escape character.
plain = st.text(alphabet=st.characters(blacklist_characters="\x1b", blacklist_categories=("Cs",)))

# Well-formed CSI: ESC [ params(0x30-0x3F) intermediates(0x20-0x2F) final(0x40-0x7E)
csi = st.builds(
    lambda p, i, f: f"\x1b[{p}{i}{f}",
    st.text(alphabet="0123456789:;<=>?", max_size=8),
    st.text(alphabet=" !\"#$%&'()*+,-./", max_size=3),
    st.sampled_from(list("@ABCDHJKmsu~`")),
)

# Well-formed OSC terminated by BEL or ESC \
osc = st.builds(
    lambda body, term: f"\x1b]{body}{term}",
    st.text(alphabet=st.characters(blacklist_characters="\x1b\x07", blacklist_categories=("Cs",)), max_size=20),
    st.sampled_from(["\x07", "\x1b\\"]),
)

with_escapes = st.lists(st.one_of(plain, csi, osc), max_size=12).map("".join)


@given(with_escapes)
def test_idempotent_and_complete(s: str) -> None:
    out = strip_ansi(s)
    assert "\x1b" not in out
    assert strip_ansi(out) == out


@given(plain)
def test_text_without_escapes_unchanged(s: str) -> None:
    assert strip_ansi(s) == s


@given(st.lists(st.tuples(plain, st.one_of(csi, osc)), max_size=8), plain)
def test_removes_exactly_the_sequences(parts: list[tuple[str, str]], tail: str) -> None:
    s = "".join(p + e for p, e in parts) + tail
    assert strip_ansi(s) == "".join(p for p, _ in parts) + tail


@given(st.text())
def test_idempotent_on_arbitrary_text(s: str) -> None:
    once = strip_ansi(s)
    assert strip_ansi(once) == once
