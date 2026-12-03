"""Unit tests for evosteer.dashboard.reader.diff."""

from evosteer.dashboard.reader.diff import (
    parse_rendered,
    render_steering_from_pool,
    unified_diff,
)

POOL = {
    "r1": {"text": "Use type hints."},
    "r2": {"text": "Write tests:\nfirst the failing one\n\nthen the fix"},
}


def test_multiline_rule_round_trip():
    rendered = render_steering_from_pool(["r1", "r2"], POOL)
    assert rendered is not None
    assert rendered.startswith("---\ninclusion: always\n---\n# Project rules\n")
    assert "  first the failing one\n" in rendered
    assert parse_rendered(rendered) == [POOL["r1"]["text"], POOL["r2"]["text"]]


def test_round_trip_crlf_input():
    rendered = render_steering_from_pool(["r2"], POOL)
    assert parse_rendered(rendered.replace("\n", "\r\n")) == [POOL["r2"]["text"]]


def test_identical_texts_give_empty_diff():
    assert unified_diff("a\nb\n", "a\nb\n", from_label="aaaa", to_label="bbbb") == ""


def test_missing_rule_id_returns_none():
    assert render_steering_from_pool(["r1", "nope"], POOL) is None


def test_diff_has_plus_minus_prefixes_and_short_labels():
    out = unified_diff(
        "keep\nold\n",
        "keep\nnew\n",
        from_label="0123456789abcdef",
        to_label="fedcba9876543210",
    )
    lines = out.split("\n")
    assert lines[0] == "--- 01234567"
    assert lines[1] == "+++ fedcba98"
    assert "-old" in lines
    assert "+new" in lines
    assert " keep" in lines
