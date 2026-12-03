"""Property 16: Experiment_Config round-trips through parse/print/parse.

**Validates: Requirements 7.4, 7.5**
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import yaml
from hypothesis import given, settings, strategies as st

from evosteer import service
from evosteer.config import config_from_dict, config_to_dict, parse_config
from tests.strategies import experiment_config_dicts

ROOT = Path(__file__).resolve().parent.parent.parent


# Feature: kiro-crew-application, Property 16: Experiment_Config round-trips through parse/print/parse
@settings(max_examples=100, deadline=None)
@given(raw=experiment_config_dicts())
def test_config_snapshot_round_trips(raw):
    cfg1 = parse_config(raw, check_files=False)
    d1 = config_to_dict(cfg1)
    # print (as config.json would be written) -> parse -> print -> parse
    cfg2 = config_from_dict(json.loads(json.dumps(d1)))
    d2 = config_to_dict(cfg2)
    cfg3 = config_from_dict(json.loads(json.dumps(d2)))
    assert cfg2 == cfg1
    assert d2 == d1
    assert cfg3 == cfg2
    assert config_to_dict(cfg3) == d2


# Feature: kiro-crew-application, Property 16: Experiment_Config round-trips through parse/print/parse
@settings(max_examples=10, deadline=None)
@given(
    name=st.from_regex(r"[A-Za-z0-9._-]{1,24}", fullmatch=True).filter(
        lambda s: s not in (".", "..") and not s.endswith(".")),
    seed=st.integers(0, 2**31),
)
def test_init_from_path_equals_init_from_inline_dict(name, seed):
    raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
    raw.update(name=name, seed=seed, tasks_dir=str(ROOT / "tasks"), pool_path=str(ROOT / "rules.yaml"))

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        cfg_path = tmp_path / "experiment.yaml"
        cfg_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
        runs_a, runs_b = tmp_path / "a", tmp_path / "b"

        ra = service.init_experiment(name, cfg_path, runs_a)
        rb = service.init_experiment(name, json.loads(json.dumps(raw)), runs_b)
        assert ra.ok and rb.ok

        files_a = {p.relative_to(runs_a / name).as_posix(): p.read_bytes() for p in (runs_a / name).rglob("*") if p.is_file()}
        files_b = {p.relative_to(runs_b / name).as_posix(): p.read_bytes() for p in (runs_b / name).rglob("*") if p.is_file()}
        assert files_a == files_b
