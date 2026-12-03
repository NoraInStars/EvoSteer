"""CLI skeleton, preflight and init (Requirements 19, 23, 24)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from evosteer import cli
from evosteer.config import ExperimentConfig
from evosteer.sandbox import IsolationConfig

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def cfg_path(tmp_path: Path) -> Path:
    raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
    raw["name"] = "demo"
    raw["tasks_dir"] = str(ROOT / "tasks")
    raw["pool_path"] = str(ROOT / "rules.yaml")
    p = tmp_path / "experiment.yaml"
    p.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return p


def test_init_writes_files_and_refuses_second_time(tmp_path, cfg_path, capsys):
    runs = tmp_path / "runs"
    assert cli.main(["--runs-dir", str(runs), "init", "demo", "--config", str(cfg_path)]) == 0
    d = runs / "demo"
    assert (d / "config.json").is_file() and (d / "pool.json").is_file()
    pop = json.loads((d / "gen_000" / "population.json").read_text(encoding="utf-8"))
    assert len(pop["genomes"]) == json.loads((d / "config.json").read_text())["population_size"]
    before = (d / "config.json").read_bytes()
    assert cli.main(["--runs-dir", str(runs), "init", "demo", "--config", str(cfg_path)]) == 1
    assert "already exists" in capsys.readouterr().err
    assert (d / "config.json").read_bytes() == before


def test_invalid_config_writes_nothing(tmp_path, cfg_path):
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    raw["elite_k"] = 0
    cfg_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    runs = tmp_path / "runs"
    assert cli.main(["--runs-dir", str(runs), "init", "demo", "--config", str(cfg_path)]) == 1
    assert not (runs / "demo").exists()


def test_secret_field_exits_3(tmp_path, cfg_path):
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    raw["KIRO_API_KEY"] = "sk-secret-value"
    cfg_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    runs = tmp_path / "runs"
    assert cli.main(["--runs-dir", str(runs), "init", "demo", "--config", str(cfg_path)]) == 3
    assert not (runs / "demo").exists()


def test_usage_errors_exit_1_and_stubs_return_1(capsys):
    assert cli.main([]) == 1
    assert cli.main(["bogus", "x"]) == 1
    assert cli.main(["run"]) == 1
    assert cli.main(["run", "demo"]) == 1  # run is implemented: missing experiment -> 1
    assert "not found" in capsys.readouterr().err
    assert cli.main(["resume", "demo"]) == 1  # resume is implemented: missing experiment -> 1
    assert "not found" in capsys.readouterr().err
    for cmd in ("report", "eval-heldout"):
        assert cli.main([cmd, "demo"]) == 1
        capsys.readouterr()


def _init(tmp_path, cfg_path, generations=3):
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    raw["generations"] = generations
    cfg_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    runs = tmp_path / "runs"
    assert cli.main(["--runs-dir", str(runs), "init", "demo", "--config", str(cfg_path)]) == 0
    return runs


def test_resume_matches_straight_run_and_noop_when_complete(tmp_path, cfg_path, capsys):
    a = _init(tmp_path / "a", cfg_path)
    assert cli.main(["--runs-dir", str(a), "run", "demo", "--dry-run", "--generations", "1"]) == 0
    assert cli.main(["--runs-dir", str(a), "resume", "demo", "--dry-run", "--generations", "3"]) == 0
    b = _init(tmp_path / "b", cfg_path)
    assert cli.main(["--runs-dir", str(b), "run", "demo", "--dry-run", "--generations", "3"]) == 0
    for g in range(4):
        rel = Path("demo") / f"gen_{g:03d}" / "population.json"
        assert (a / rel).read_bytes() == (b / rel).read_bytes()
    capsys.readouterr()
    assert cli.main(["--runs-dir", str(a), "resume", "demo", "--dry-run"]) == 0
    assert "nothing to do" in capsys.readouterr().out


def test_resume_budget_exhausted_exits_2(tmp_path, cfg_path, capsys):
    runs = _init(tmp_path, cfg_path)
    (runs / "demo" / "budget.json").write_text('{"used": 5, "credits": 0.0}', encoding="utf-8")
    assert cli.main(["--runs-dir", str(runs), "resume", "demo", "--dry-run", "--max-runs", "5"]) == 2
    assert "budget exhausted" in capsys.readouterr().err


def test_preflight_missing_key_and_dry_run(monkeypatch):
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    cfg = ExperimentConfig(name="x", seed=0, tasks_dir=Path("."), pool_path=Path("."),
                           isolation=IsolationConfig())
    failures = cli.preflight(cfg, dry_run=False)
    assert any("KIRO_API_KEY" in f for f in failures)
    assert cli.preflight(cfg, dry_run=True, home=Path("/nonexistent-home")) == []


def test_local_warning_printed_once(capsys):
    cfg = ExperimentConfig(name="x", seed=0, tasks_dir=Path("."), pool_path=Path("."))
    cli.warn_if_local_trust_all(cfg)
    assert capsys.readouterr().err.count("not a security boundary") == 1


# ---------------------------------------------------------------- task 13.7: exit codes


def _set(cfg_path: Path, **kw) -> None:
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    raw.update(kw)
    cfg_path.write_text(yaml.safe_dump(raw), encoding="utf-8")


def test_invalid_config_exit_1_no_files(tmp_path, cfg_path):
    _set(cfg_path, population_size=-1)
    runs = tmp_path / "runs"
    assert cli.main(["--runs-dir", str(runs), "init", "demo", "--config", str(cfg_path)]) == 1
    assert not runs.exists() or not any(runs.rglob("*"))


def test_init_existing_experiment_exit_1_leaves_files(tmp_path, cfg_path, capsys):
    runs = _init(tmp_path, cfg_path)
    snapshot = {p: p.read_bytes() for p in (runs / "demo").rglob("*") if p.is_file()}
    assert cli.main(["--runs-dir", str(runs), "init", "demo", "--config", str(cfg_path)]) == 1
    assert "already exists" in capsys.readouterr().err
    assert snapshot == {p: p.read_bytes() for p in (runs / "demo").rglob("*") if p.is_file()}


def test_run_missing_api_key_exit_3(tmp_path, cfg_path, monkeypatch, capsys):
    runs = _init(tmp_path, cfg_path)
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    assert cli.main(["--runs-dir", str(runs), "run", "demo"]) == 3
    assert "KIRO_API_KEY" in capsys.readouterr().err
    assert not (runs / "demo" / "gen_000" / "_COMPLETE").exists()


def test_run_leak_exit_3(tmp_path, cfg_path, monkeypatch, capsys):
    _set(cfg_path, isolation={"isolate_home": False, "allow_global_steering": False})
    runs = _init(tmp_path, cfg_path)
    home = tmp_path / "fakehome"
    (home / ".kiro" / "steering").mkdir(parents=True)
    (home / ".kiro" / "steering" / "global.md").write_text("leak", encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("KIRO_API_KEY", "dummy")
    monkeypatch.setattr(cli, "check_kiro_cli", lambda binary: None)
    assert cli.main(["--runs-dir", str(runs), "run", "demo"]) == 3
    assert "steering" in capsys.readouterr().err
    # a dry run still performs the leak check
    assert cli.main(["--runs-dir", str(runs), "run", "demo", "--dry-run"]) == 3


def test_budget_stop_exit_2_without_complete_marker(tmp_path, cfg_path, capsys):
    runs = _init(tmp_path, cfg_path)
    assert cli.main(["--runs-dir", str(runs), "run", "demo", "--dry-run", "--max-runs", "1"]) == 2
    assert "budget exhausted" in capsys.readouterr().err
    assert not (runs / "demo" / "gen_000" / "_COMPLETE").exists()
    assert (runs / "demo" / "budget.json").is_file()


def test_resume_edge_cases(tmp_path, cfg_path, capsys):
    runs = tmp_path / "runs"
    assert cli.main(["--runs-dir", str(runs), "resume", "nope", "--dry-run"]) == 1
    runs = _init(tmp_path, cfg_path)
    pop = runs / "demo" / "gen_000" / "population.json"
    pop.unlink()
    capsys.readouterr()
    assert cli.main(["--runs-dir", str(runs), "resume", "demo", "--dry-run"]) == 1
    assert "missing starting population" in capsys.readouterr().err


def test_resume_nothing_remains_exit_0(tmp_path, cfg_path, capsys):
    runs = _init(tmp_path, cfg_path, generations=1)
    assert cli.main(["--runs-dir", str(runs), "run", "demo", "--dry-run"]) == 0
    capsys.readouterr()
    assert cli.main(["--runs-dir", str(runs), "resume", "demo", "--dry-run"]) == 0
    assert "nothing to do" in capsys.readouterr().out


def test_dry_run_starts_no_kiro_processes(tmp_path, cfg_path, monkeypatch):
    import subprocess

    runs = _init(tmp_path, cfg_path, generations=2)

    def boom(*a, **k):
        raise AssertionError("a process was started during a dry run")

    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(cli, "KiroRunner", boom)
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    assert cli.main(["--runs-dir", str(runs), "run", "demo", "--dry-run"]) == 0
    assert (runs / "demo" / "gen_001" / "_COMPLETE").is_file()


# ---------------------------------------------------------------- task 17.3: report / eval-heldout


def test_report_and_eval_heldout_exit_1_without_completed_generation(tmp_path, cfg_path, capsys):
    runs = _init(tmp_path, cfg_path)
    assert cli.main(["--runs-dir", str(runs), "report", "demo"]) == 1
    assert "no completed generation" in capsys.readouterr().err
    assert not (runs / "demo" / "report").exists()
    assert cli.main(["--runs-dir", str(runs), "eval-heldout", "demo", "--dry-run"]) == 1
    assert "no completed generation" in capsys.readouterr().err
    assert not (runs / "demo" / "heldout").exists()


def test_eval_heldout_exit_1_without_heldout_tasks(tmp_path, cfg_path, capsys):
    tasks = tmp_path / "train_only"
    tasks.mkdir()
    shutil.copytree(ROOT / "tasks" / "fizzbuzz-cli", tasks / "fizzbuzz-cli")
    _set(cfg_path, tasks_dir=str(tasks))
    runs = _init(tmp_path, cfg_path, generations=1)
    assert cli.main(["--runs-dir", str(runs), "run", "demo", "--dry-run"]) == 0
    capsys.readouterr()
    assert cli.main(["--runs-dir", str(runs), "eval-heldout", "demo", "--dry-run"]) == 1
    assert "no held-out task" in capsys.readouterr().err
    assert not (runs / "demo" / "heldout" / "summary.json").exists()


def test_eval_heldout_dry_run_then_report_has_table(tmp_path, cfg_path, monkeypatch):
    import subprocess

    runs = _init(tmp_path, cfg_path, generations=1)
    assert cli.main(["--runs-dir", str(runs), "run", "demo", "--dry-run"]) == 0

    def boom(*a, **k):
        raise AssertionError("a process was started during a dry run")

    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    assert cli.main(["--runs-dir", str(runs), "eval-heldout", "demo", "--dry-run", "--repeats", "1"]) == 0
    hdir = runs / "demo" / "heldout"
    summary = json.loads((hdir / "summary.json").read_text(encoding="utf-8"))
    labels = [r["label"] for r in summary["rows"]]
    assert summary["repeats"] == 1 and "baseline" in labels and "best" in labels
    assert all(r["n"] >= 1 for r in summary["rows"])
    lines = [json.loads(x) for x in (hdir / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {x["label"] for x in lines} == set(labels)
    assert {"genome_id", "task_id", "repeat", "status", "score", "cached"} <= set(lines[0])

    assert cli.main(["--runs-dir", str(runs), "report", "demo"]) == 0
    md = (runs / "demo" / "report" / "report.md").read_text(encoding="utf-8")
    assert "| Genome | Mean | Std | n |" in md and "| baseline |" in md
