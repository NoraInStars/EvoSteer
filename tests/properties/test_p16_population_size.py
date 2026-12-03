"""Property 16: population size is invariant across generations.

**Validates: Requirements 15.1, 16.1, 16.2, 16.4**
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import yaml
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from evosteer import cli
from evosteer.config import load_snapshot
from evosteer.genome import load_population, validate_genome

ROOT = Path(__file__).resolve().parent.parent.parent


@st.composite
def params(draw):
    pop = draw(st.integers(min_value=2, max_value=6))
    return {
        "seed": draw(st.integers(min_value=0, max_value=10_000)),
        "population_size": pop,
        "elite_k": draw(st.integers(min_value=1, max_value=pop - 1)),
        "generations": draw(st.integers(min_value=1, max_value=3)),
        "p_llm": draw(st.sampled_from([0.0, 0.3, 1.0])),
        "p_crossover": draw(st.sampled_from([0.0, 0.7, 1.0])),
    }


@settings(max_examples=8, deadline=None, suppress_health_check=list(HealthCheck))
@given(p=params())
def test_population_size_invariant(p):
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
        raw.update(p)
        raw["name"] = "demo"
        raw["tasks_dir"] = str(ROOT / "tasks")
        raw["pool_path"] = str(ROOT / "rules.yaml")
        cfg_file = tmp / "experiment.yaml"
        cfg_file.write_text(yaml.safe_dump(raw), encoding="utf-8")
        runs = tmp / "runs"
        assert cli.main(["--runs-dir", str(runs), "init", "demo", "--config", str(cfg_file)]) == 0
        exp_dir = runs / "demo"
        cfg = load_snapshot(exp_dir / "config.json")
        cli.run_generations(exp_dir, cfg, 0, p["generations"], dry_run=True)

        base_pool = cli.load_base_pool(exp_dir)
        prev_ids = None
        for g in range(p["generations"] + 1):
            pop, pool = load_population(exp_dir, g, base_pool)
            ids = [x.genome_id for x in pop]
            assert len(pop) == p["population_size"]
            assert len(set(ids)) == len(ids)
            for x in pop:
                assert validate_genome(x, pool, cfg.limits) == []
            if prev_ids is not None:
                assert ids[: len(prev_ids)] == prev_ids
            if g < p["generations"]:
                summary = json.loads(
                    (cli.gen_dir_of(exp_dir, g) / "generation.json").read_text(encoding="utf-8")
                )
                prev_ids = summary["elite_ids"]
                assert 1 <= len(prev_ids) <= p["elite_k"]
