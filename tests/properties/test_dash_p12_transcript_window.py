"""Property 12: Transcript windowing preserves total byte accounting.

**Validates: Requirements 14.4, 16.7**
"""

import tempfile
from pathlib import Path

from hypothesis import given, settings, strategies as st

from evosteer.dashboard.reader.transcript import _decode, read_transcript_window


def _window(data: bytes, head: int, tail: int):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "t.txt"
        p.write_bytes(data)
        return read_transcript_window(p, head=head, tail=tail)


def _check(data: bytes, head: int, tail: int) -> None:
    w = _window(data, head, tail)
    length = len(data)
    assert w.error is None
    assert w.size == length
    if length <= head + tail:
        assert w.omitted_bytes is None
        assert not w.truncated
        assert w.head == _decode(data)
        assert w.tail == ""
    else:
        assert w.omitted_bytes == length - head - tail
        assert w.truncated
        assert w.head == _decode(data[:head])
        assert w.tail == _decode(data[length - tail :])


_sizes = st.integers(min_value=0, max_value=40)


@settings(max_examples=100, deadline=None)
@given(
    data=st.binary(max_size=200),
    head=_sizes,
    tail=_sizes,
)
def test_window_accounts_for_all_bytes(data: bytes, head: int, tail: int) -> None:
    _check(data, head, tail)


@settings(max_examples=100, deadline=None)
@given(
    head=_sizes,
    tail=_sizes,
    delta=st.sampled_from([-1, 0, 1]),
    fill=st.binary(min_size=1, max_size=1),
)
def test_window_at_exact_boundary_sizes(head: int, tail: int, delta: int, fill: bytes) -> None:
    length = max(0, head + tail + delta)
    _check(fill * length, head, tail)
