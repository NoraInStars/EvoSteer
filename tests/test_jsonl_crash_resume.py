"""IMP-04: JSONL files survive a crash mid-write; resume tolerates a corrupt cache line."""
import logging
from pathlib import Path

import yaml

from evosteer import service, util

ROOT = Path(__file__).resolve().parent.parent


def test_append_after_torn_write_starts_new_line(tmp_path):
    path = tmp_path / "x.jsonl"
    util.append_jsonl(path, {"n": 1})
    util.append_jsonl(path, {"n": 2, "pad": "y" * 20})
    data = path.read_bytes()
    path.write_bytes(data[: len(data) - 12])  # cut mid-way through record 2
    assert not path.read_bytes().endswith(b"\n")
    util.append_jsonl(path, {"n": 3})
    assert [r["n"] for r in util.read_jsonl(path)] == [1, 3]
    assert [r["n"] for r in util.read_jsonl(path, strict=False)] == [1, 3]
    lines = path.read_bytes().split(b"\n")
    assert lines[-1] == b"" and lines[-2] == b'{"n":3}'
    assert lines[1] != b"" and b'"n":2' in lines[1]  # fragment sits alone on its own line


def test_read_jsonl_warns_with_line_number(tmp_path, caplog):
    path = tmp_path / "x.jsonl"
    path.write_text('{"a":1}\nnot json\n{"a":3}\n', encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="evosteer.util"):
        assert util.read_jsonl(path) == [{"a": 1}, {"a": 3}]
    assert any("line 2" in r.getMessage() and "x.jsonl" in r.getMessage() for r in caplog.records)


def test_read_jsonl_strict_raises_on_bad_middle_line(tmp_path):
    import json

    import pytest

    path = tmp_path / "x.jsonl"
    path.write_text('{"a":1}\nnot json\n{"a":3}\n', encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        util.read_jsonl(path, strict=True)


def test_resume_with_corrupt_cache_middle_line(tmp_path, caplog):
    raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
    raw.update(name="crash", tasks_dir=str(ROOT / "tasks"), pool_path=str(ROOT / "rules.yaml"),
               seed=3, generations=2)
    cfg = tmp_path / "experiment.yaml"
    cfg.write_text(yaml.safe_dump(raw), encoding="utf-8")
    runs = tmp_path / "runs"
    service.init_experiment("crash", cfg, runs)
    service.run_experiment("crash", generations=1, dry_run=True, runs_dir=runs)

    cache = runs / "crash" / "cache.jsonl"
    lines = cache.read_text(encoding="utf-8").split("\n")
    lines = [ln for ln in lines if ln]
    assert len(lines) >= 3
    lines[1] = lines[1][: len(lines[1]) // 2]
    cache.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        service.resume_experiment("crash", generations=2, dry_run=True, runs_dir=runs)
    assert any("unparseable line 2" in r.getMessage() for r in caplog.records)
    assert (runs / "crash" / "gen_001").exists()
