"""Unit tests for evosteer.util helpers."""

import json
import logging
import os
import threading

import pytest

from evosteer import util


def test_atomic_write_keeps_previous_content_when_replace_fails(tmp_path, monkeypatch):
    target = tmp_path / "f.txt"
    util.atomic_write(target, "old")

    def boom(*a, **k):
        raise OSError("interrupted")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        util.atomic_write(target, "new")
    monkeypatch.undo()

    assert target.read_text(encoding="utf-8") == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["f.txt"]


def test_concurrent_append_jsonl_yields_complete_lines(tmp_path):
    path = tmp_path / "log.jsonl"

    def worker(t):
        for i in range(50):
            util.append_jsonl(path, {"t": t, "i": i, "pad": "x" * 200})

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    lines = path.read_text(encoding="utf-8").split("\n")
    assert lines[-1] == ""
    parsed = [json.loads(ln) for ln in lines[:-1]]
    assert len(parsed) == 400


def test_read_jsonl_skips_truncated_last_line_and_warns(tmp_path, caplog):
    path = tmp_path / "log.jsonl"
    path.write_text('{"a":1}\n{"b":2}\n{"c":', encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="evosteer.util"):
        result = util.read_jsonl(path)
    assert result == [{"a": 1}, {"b": 2}]
    assert any(str(path) in r.getMessage() for r in caplog.records)


def test_read_jsonl_missing_file_returns_empty(tmp_path):
    assert util.read_jsonl(tmp_path / "nope.jsonl") == []


def test_mask_secret_masks_every_occurrence(monkeypatch):
    monkeypatch.setenv(util.SECRET_ENV_VAR, "s3cr3t")
    out = util.mask_secret("a s3cr3t b s3cr3t c")
    assert "s3cr3t" not in out
    assert out.count(util.SECRET_MASK) == 2


def test_mask_secret_noop_when_unset(monkeypatch):
    monkeypatch.delenv(util.SECRET_ENV_VAR, raising=False)
    assert util.mask_secret("hello s3cr3t") == "hello s3cr3t"
