"""Property 5: Snapshot JSON serialization round-trips.
**Validates: Requirements 15.5**
"""
import json

from hypothesis import given, settings, strategies as st

from evosteer.dashboard.reader.parsing import parse_jsonl_text

_finite = st.floats(allow_nan=False, allow_infinity=False)
_scalar = st.none() | st.booleans() | st.integers(-10**9, 10**9) | _finite | st.text(max_size=20)

_result_records = st.fixed_dictionaries(
    {
        "genome_id": st.text(min_size=1, max_size=16),
        "task_id": st.text(min_size=1, max_size=16),
        "repeat": st.integers(0, 10),
        "status": st.sampled_from(["ok", "harness_error", "timeout"]),
        "score": st.none() | st.floats(0.0, 1.0),
        "credits": st.none() | st.floats(0.0, 100.0),
        "cached": st.booleans(),
        "reason": st.none() | st.text(max_size=30),
    },
    optional={"extra": st.dictionaries(st.text(max_size=5), _scalar, max_size=3)},
)


@settings(max_examples=100)
@given(st.lists(_result_records, max_size=15))
def test_results_records_round_trip(records):
    text = "\n".join(json.dumps(r) for r in records)
    parsed, skipped = parse_jsonl_text(text)
    assert skipped == ()
    assert len(parsed) == len(records)
    for original, record in zip(records, parsed):
        dumped = json.dumps(record, sort_keys=True, separators=(",", ":"))
        assert json.loads(dumped) == original
