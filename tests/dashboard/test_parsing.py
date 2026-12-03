"""Unit tests for evosteer.dashboard.reader.parsing."""
from __future__ import annotations

import builtins
import json

from evosteer.dashboard.reader import parsing
from evosteer.dashboard.reader.parsing import (
    decode_text,
    parse_json_file,
    parse_jsonl_file,
    parse_jsonl_text,
    read_file_bytes,
)


def test_empty_json_file_is_unavailable_with_warning(tmp_path):
    p = tmp_path / "config.json"
    p.write_bytes(b"")
    res = parse_json_file(p)
    assert res.value is None
    assert res.warnings and res.warnings[0].file == "config.json"


def test_empty_jsonl_file_has_no_records_and_no_warnings(tmp_path):
    p = tmp_path / "results.jsonl"
    p.write_bytes(b"")
    res = parse_jsonl_file(p)
    assert res.records == () and res.skipped_lines == () and res.warnings == ()


def test_bom_is_stripped(tmp_path):
    p = tmp_path / "pool.json"
    p.write_bytes(b"\xef\xbb\xbf" + json.dumps({"a": 1}).encode())
    res = parse_json_file(p)
    assert res.value == {"a": 1}
    assert res.warnings == ()


def test_crlf_equals_lf_content(tmp_path):
    lf = b'{"a": 1}\n{"b": 2}\n'
    crlf = lf.replace(b"\n", b"\r\n")
    p1, p2 = tmp_path / "lf.jsonl", tmp_path / "crlf.jsonl"
    p1.write_bytes(lf)
    p2.write_bytes(crlf)
    assert parse_jsonl_file(p1).records == parse_jsonl_file(p2).records == ({"a": 1}, {"b": 2})
    assert decode_text(crlf) == decode_text(lf)
    assert decode_text(b"a\rb") == "a\nb"


def test_invalid_utf8_is_replaced(tmp_path):
    assert "\ufffd" in decode_text(b"ab\xff\xfecd")
    p = tmp_path / "results.jsonl"
    p.write_bytes(b'{"msg": "bad \xff byte"}\n')
    res = parse_jsonl_file(p)
    assert len(res.records) == 1
    assert "\ufffd" in res.records[0]["msg"]


def test_truncated_last_line_is_skipped_with_warning(tmp_path):
    p = tmp_path / "results.jsonl"
    p.write_bytes(b'{"a": 1}\n{"b": 2}\n{"c": ')
    res = parse_jsonl_file(p)
    assert res.records == ({"a": 1}, {"b": 2})
    assert res.skipped_lines == (3,)
    assert len(res.warnings) == 1
    assert res.warnings[0].file == "results.jsonl"
    assert res.warnings[0].line == 3


def test_bad_middle_line_is_skipped_with_line_number(tmp_path):
    p = tmp_path / "results.jsonl"
    p.write_bytes(b'{"a": 1}\nnot json\n{"c": 3}\n')
    res = parse_jsonl_file(p)
    assert res.records == ({"a": 1}, {"c": 3})
    assert res.skipped_lines == (2,)
    assert [w.line for w in res.warnings] == [2]


def test_non_object_json_lines_are_skipped():
    records, skipped = parse_jsonl_text('[1, 2]\n"str"\n3\nnull\n{"ok": true}\n')
    assert records == ({"ok": True},)
    assert skipped == (1, 2, 3, 4)


def test_blank_lines_are_ignored():
    records, skipped = parse_jsonl_text('\n{"a": 1}\n   \n\n')
    assert records == ({"a": 1},)
    assert skipped == ()


def test_missing_file_is_unavailable(tmp_path):
    p = tmp_path / "budget.json"
    res = parse_json_file(p)
    assert res.value is None
    assert res.warnings[0].file == "budget.json"
    jres = parse_jsonl_file(tmp_path / "nope.jsonl")
    assert jres.records == () and jres.warnings
    assert read_file_bytes(p) is None


def test_invalid_json_and_scalar_json_are_unavailable(tmp_path):
    p = tmp_path / "x.json"
    p.write_text("{oops", encoding="utf-8")
    assert parse_json_file(p).value is None
    p.write_text("42", encoding="utf-8")
    assert parse_json_file(p).value is None


def test_required_keys_warn_per_missing_key(tmp_path):
    p = tmp_path / "config.json"
    p.write_text('{"generations": 3}', encoding="utf-8")
    res = parse_json_file(p, required_keys=("generations", "budget_max_runs"))
    assert res.value == {"generations": 3}
    assert len(res.warnings) == 1
    assert "budget_max_runs" in res.warnings[0].message


def test_read_retries_once_on_oserror(tmp_path, monkeypatch):
    p = tmp_path / "f.txt"
    p.write_bytes(b"data")
    real_open = builtins.open
    calls = {"n": 0}

    def flaky_open(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError("sharing violation")
        return real_open(*args, **kwargs)

    monkeypatch.setattr(parsing, "open", flaky_open, raising=False)
    monkeypatch.setattr(parsing.time, "sleep", lambda _s: None)
    assert read_file_bytes(p) == b"data"
    assert calls["n"] == 2


def test_read_gives_up_after_one_retry(tmp_path, monkeypatch):
    p = tmp_path / "f.txt"
    p.write_bytes(b"data")
    calls = {"n": 0}

    def failing_open(*args, **kwargs):
        calls["n"] += 1
        raise PermissionError("denied")

    monkeypatch.setattr(parsing, "open", failing_open, raising=False)
    monkeypatch.setattr(parsing.time, "sleep", lambda _s: None)
    assert read_file_bytes(p) is None
    assert calls["n"] == 2
    res = parse_json_file(p)
    assert res.value is None and res.warnings
