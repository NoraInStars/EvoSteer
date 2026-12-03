"""Dry-run end-to-end: init -> run --dry-run -> eval-heldout --dry-run -> report.

Validates: Requirements 21.8, 22.1, 23.6, 23.7
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from evosteer import cli, runner as runner_mod

ROOT = Path(__file__).resolve().parents[2]


def _guard_no_kiro(monkeypatch):
    real_popen = subprocess.Popen

    def guarded_popen(args, *a, **kw):
        first = args if isinstance(args, (str, bytes)) else (args[0] if args else "")
        if "kiro" in str(first).lower():
            raise AssertionError(f"kiro-cli launched in dry run: {args!r}")
        return real_popen(args, *a, **kw)

    def no_kiro(*a, **kw):
        raise AssertionError("KiroRunner used in dry run")

    monkeypatch.setattr(subprocess, "Popen", guarded_popen)
    monkeypatch.setattr(cli, "KiroRunner", no_kiro)
    monkeypatch.setattr(runner_mod, "KiroRunner", no_kiro)


def test_dry_run_end_to_end(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    _guard_no_kiro(monkeypatch)

    raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
    raw["name"] = "e2e"
    raw["tasks_dir"] = str(ROOT / "tasks")
    raw["pool_path"] = str(ROOT / "rules.yaml")
    raw.setdefault("eval", {})["backoff_s"] = 0
    cfg = tmp_path / "experiment.yaml"
    cfg.write_text(yaml.safe_dump(raw), encoding="utf-8")

    runs = tmp_path / "runs"
    base = ["--runs-dir", str(runs)]
    assert cli.main([*base, "init", "e2e", "--config", str(cfg)]) == 0
    assert cli.main([*base, "run", "e2e", "--dry-run", "--generations", "2"]) == 0
    assert cli.main([*base, "eval-heldout", "e2e", "--dry-run"]) == 0
    assert cli.main([*base, "report", "e2e"]) == 0
    capsys.readouterr()

    d = runs / "e2e"
    for name in ("config.json", "pool.json", "budget.json", "cache.jsonl"):
        assert (d / name).is_file(), name
    for g in ("gen_000", "gen_001"):
        gd = d / g
        for name in ("population.json", "generation.json", "results.jsonl", "_COMPLETE"):
            assert (gd / name).is_file(), f"{g}/{name}"
        assert (gd / "transcripts").is_dir(), f"{g}/transcripts"
    assert (d / "gen_002" / "population.json").is_file()
    assert (d / "heldout" / "results.jsonl").is_file()
    assert (d / "heldout" / "summary.json").is_file()
    for name in ("report.md", "fitness.png", "best_steering.md", "diff.patch"):
        assert (d / "report" / name).is_file(), name

    md = (d / "report" / "report.md").read_text(encoding="utf-8")
    assert md.startswith("> **Synthetic dry-run scores.**") and "\n# Report" in md
    assert "Held-out evaluation" in md
    assert "baseline" in md and "best" in md
    assert "Total runs" in md
    assert "fitness.png" in md
