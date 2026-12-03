"""Property 9: JSONL parsing is total and exhaustive.

**Validates: Requirements 15.8, 4.5, 4.6**
"""

import json

from hypothesis import given, settings, strategies as st

from evosteer.dashboard.reader.parsing import parse_jsonl_text

_json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=10),
    lambda c: st.lists(c, max_size=3) | st.dictionaries(st.text(max_size=5), c, max_size=3),
    max_leaves=6,
)

_noise_lines = st.sampled_from(
    ["{", "}", '{"a": 1', '{"a": ', "[1, 2", "null", "42", '"s"', "[]", "\x00\x01", "{{}}", "   ", ""]
)
_lines = st.one_of(
    st.text(max_size=30).map(lambda s: s.replace("\n", " ")),
    _noise_lines,
    _json_values.map(json.dumps),
)


def _non_empty_line_numbers(text: str) -> list[int]:
    return [i for i, line in enumerate(text.split("\n"), start=1) if line.strip()]


@settings(max_examples=200)
@given(st.text(max_size=300))
def test_arbitrary_text_is_total_and_exhaustive(text):
    records, skipped = parse_jsonl_text(text)
    non_empty = _non_empty_line_numbers(text)

    assert len(skipped) == len(set(skipped))
    assert set(skipped) <= set(non_empty)
    assert len(records) + len(skipped) == len(non_empty)
    assert all(isinstance(r, dict) for r in records)


@settings(max_examples=200)
@given(st.lists(_lines, max_size=15), st.sampled_from(["\n", "\r\n"]))
def test_structured_lines_are_partitioned_exactly(lines, sep):
    text = sep.join(lines)
    # The reader decodes (CRLF -> LF) before parsing; mirror that here.
    normalised = text.replace("\r\n", "\n")
    records, skipped = parse_jsonl_text(normalised)
    non_empty = _non_empty_line_numbers(normalised)

    assert len(records) + len(skipped) == len(non_empty)
    assert set(skipped) <= set(non_empty)
    assert list(skipped) == sorted(skipped)

    expected_records = []
    for number in non_empty:
        try:
            value = json.loads(normalised.split("\n")[number - 1])
        except ValueError:
            assert number in skipped
            continue
        if isinstance(value, dict):
            expected_records.append(value)
        else:
            assert number in skipped
    assert list(records) == expected_records
