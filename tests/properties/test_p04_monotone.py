"""Property 4: best-so-far fitness is monotone under deterministic scoring.

**Validates: Requirements 16.11**
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import yaml
from hypothesis import HealthCheck, given, settings, strategies as st

from evosteer import cli
from evosteer.config import load_snapshot

ROOT = Path(__file__).resolve().parents[2]


@settings(max_examples=8, deadline=None, suppress_health_check=list(HealthCheck))
@given(
    seed=st.integers(0, 10_000),
    population_size=st.integers(3, 5),
    elite_k=st.integers(1, 2),
    generations=st.integers(2, 4),
)
def test_best_fitness_never_decreases(seed, population_size, elite_k, generations):
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
        raw.update(
            name="demo", seed=seed, population_size=population_size, elite_k=elite_k,
            generations=generations, repeats=1,
            tasks_dir=str(ROOT / "tasks"), pool_path=str(ROOT / "rules.yaml"),
        )
        raw["eval"].update(backoff_s=0, workers=2, racing=False)
        cfg_file = tmp / "experiment.yaml"
        cfg_file.write_text(yaml.safe_dump(raw), encoding="utf-8")
        runs = tmp / "runs"
        assert cli.main(["--runs-dir", str(runs), "init", "demo", "--config", str(cfg_file)]) == 0

        exp_dir = runs / "demo"
        cfg = load_snapshot(exp_dir / "config.json")
        cli.run_generations(exp_dir, cfg, 0, generations, dry_run=True, sleep=lambda s: None)

        best = []
        for g in range(generations):
            summary = json.loads(
                (exp_dir / f"gen_{g:03d}" / "generation.json").read_text(encoding="utf-8"))
            bid = summary["best_genome_id"]
            assert bid is not None
            best.append(summary["fitness"][bid]["mean"])
        assert all(m is not None for m in best)
        assert all(b >= a for a, b in zip(best, best[1:])), best
