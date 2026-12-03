"""Inline-dict `init` path, field-naming ConfigError, snapshot idempotence (Req 7.1, 7.2, 7.3, 7.5)."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from evosteer import service
from evosteer.config import ConfigError, config_from_dict, config_to_dict, parse_config

ROOT = Path(__file__).resolve().parent.parent


def _raw(name="inline"):
    raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
    raw["name"] = name
    raw["tasks_dir"] = str(ROOT / "tasks")
    raw["pool_path"] = str(ROOT / "rules.yaml")
    return raw


def test_inline_dict_and_file_produce_same_snapshot(tmp_path):
    raw = _raw()
    p = tmp_path / "experiment.yaml"
    p.write_text(yaml.safe_dump(raw), encoding="utf-8")
    a = service.init_experiment("a", p, tmp_path / "ra")
    b = service.init_experiment("a", raw, tmp_path / "rb")
    assert a.ok and b.ok
    assert (tmp_path / "ra/a/config.json").read_text() == (tmp_path / "rb/a/config.json").read_text()


def test_inline_invalid_config_names_field_and_writes_nothing(tmp_path):
    raw = _raw()
    raw["elite_k"] = -1
    res = service.init_experiment("bad", raw, tmp_path / "runs")
    assert not res.ok and res.exit_code != 0
    assert "elite_k" in res.message
    assert not (tmp_path / "runs/bad/config.json").exists()


def test_config_error_names_each_offending_field():
    try:
        parse_config({"name": "x", "seed": "s", "p_llm": 5}, check_files=False)
    except ConfigError as e:
        text = "\n".join(e.errors) if hasattr(e, "errors") else str(e)
        assert "seed" in text and "p_llm" in text
    else:
        raise AssertionError("expected ConfigError")


def test_snapshot_serialization_idempotent_after_one_parse():
    cfg = config_from_dict(_raw())
    d1 = config_to_dict(cfg)
    d2 = config_to_dict(config_from_dict(json.loads(json.dumps(d1))))
    assert json.dumps(d1, sort_keys=True) == json.dumps(d2, sort_keys=True)
