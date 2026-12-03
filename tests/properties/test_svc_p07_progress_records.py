"""Property 7: A Progress_Record is written at the start and end of every generation.

**Validates: Requirements 3.6**
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import yaml
from hypothesis import given, settings, strategies as st

from evosteer import service

ROOT = Path(__file__).resolve().parent.parent.parent

REQUIRED = {
    "experiment", "job_id", "job_state", "generation", "target_generations",
    "best_fitness", "budget_used", "budget_cap", "timestamp",
}


# Feature: kiro-crew-application, Property 7: A Progress_Record is written at the start and end of every generation
@settings(max_examples=6, deadline=None)
@given(
    generations=st.integers(min_value=1, max_value=3),
    job_id=st.from_regex(r"[a-z0-9]{4,12}", fullmatch=True),
)
def test_progress_records_at_generation_boundaries(generations, job_id):
    raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
    raw["name"] = "p7"
    raw["tasks_dir"] = str(ROOT / "tasks")
    raw["pool_path"] = str(ROOT / "rules.yaml")
    raw.setdefault("eval", {})["backoff_s"] = 0

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        cfg = tmp_path / "experiment.yaml"
        cfg.write_text(yaml.safe_dump(raw), encoding="utf-8")
        runs = tmp_path / "runs"
        assert service.init_experiment("p7", cfg, runs).ok

        writer = service.make_progress_writer(runs, "p7", job_id)
        res = service.run_experiment(
            "p7", generations=generations, dry_run=True, runs_dir=runs, on_generation=writer
        )
        assert res.ok, res.message

        path = runs / "p7" / service.PROGRESS_FILE
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
        assert len(records) >= 2 * generations
        for r in records:
            assert REQUIRED <= set(r)
            assert r["job_id"] == job_id
            assert r["experiment"] == "p7"
            assert r["timestamp"].endswith("Z")

        by_gen: dict[int, list[dict]] = {}
        for r in records:
            by_gen.setdefault(r["generation"], []).append(r)
        for g in range(generations):
            assert len(by_gen.get(g, [])) >= 2, f"generation {g} lacks start+end records"
            assert (runs / "p7" / f"gen_{g:03d}" / "_COMPLETE").is_file()
        # Start record precedes end record: file order is chronological per generation,
        # and the last record of the run belongs to the final generation.
        assert records[-1]["generation"] == generations - 1
