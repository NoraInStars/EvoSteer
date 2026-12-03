"""IMP-09: dry-run results are labelled synthetic and never mixed with live data."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "integration"))
from test_live_path_fake_cli import Env  # noqa: E402

from evosteer import report, service  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BANNER_START = "> **Synthetic dry-run scores.**"


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def dry_exp(tmp_path):
    runs = tmp_path / "runs"
    assert service.init_experiment("d", ROOT / "demo" / "dry.yaml", runs).ok
    res = service.run_experiment("d", generations=2, dry_run=True, runs_dir=runs)
    assert res.ok, res.message
    return runs


@pytest.fixture
def live_env(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, mode="solve")
    res = env.run()
    assert res.ok, res.message
    return env


def test_dry_experiment_is_labelled_and_report_has_banner(dry_exp):
    st = service.experiment_status("d", dry_exp)
    assert st.ok and st.data["dry_run"] is True
    assert service.experiment_mode(dry_exp / "d") == "dry"
    for rel in ("gen_000/generation.json", "gen_001/generation.json", "budget.json"):
        assert json.loads((dry_exp / "d" / rel).read_text(encoding="utf-8"))["dry_run"] is True
    assert service.report_experiment("d", dry_exp).ok
    md = (dry_exp / "d" / "report" / "report.md").read_text(encoding="utf-8")
    assert md.startswith(BANNER_START)
    assert "dry_run: true" in md


def test_dry_heldout_summary_records_dry_run(dry_exp):
    res = service.eval_heldout("d", dry_run=True, runs_dir=dry_exp)
    assert res.ok, res.message
    summary = json.loads((dry_exp / "d" / "heldout" / "summary.json").read_text(encoding="utf-8"))
    assert summary["dry_run"] is True


def test_live_experiment_is_not_labelled_dry(live_env):
    st = service.experiment_status("exp", live_env.runs)
    assert st.data["dry_run"] is False
    assert service.experiment_mode(live_env.exp_dir) == "live"
    assert json.loads((live_env.exp_dir / "budget.json").read_text(encoding="utf-8"))["dry_run"] is False
    assert service.report_experiment("exp", live_env.runs).ok
    md = (live_env.exp_dir / "report" / "report.md").read_text(encoding="utf-8")
    assert "Synthetic" not in md and md.startswith("# Report")


def test_live_resume_on_dry_experiment_refused_and_writes_nothing(dry_exp):
    before = _snapshot(dry_exp)
    res = service.resume_experiment("d", generations=3, dry_run=False, runs_dir=dry_exp)
    assert not res.ok and res.exit_code == 1
    assert "dry-run (synthetic)" in res.message and "new experiment" in res.message
    assert _snapshot(dry_exp) == before


def test_live_run_and_live_heldout_on_dry_experiment_refused(dry_exp):
    before = _snapshot(dry_exp)
    assert not service.run_experiment("d", dry_run=False, runs_dir=dry_exp).ok
    assert not service.eval_heldout("d", dry_run=False, runs_dir=dry_exp).ok
    assert _snapshot(dry_exp) == before


def test_dry_run_resume_heldout_on_live_experiment_refused(live_env):
    before = _snapshot(live_env.runs)
    for res in (
        service.run_experiment("exp", dry_run=True, runs_dir=live_env.runs),
        service.resume_experiment("exp", generations=2, dry_run=True, runs_dir=live_env.runs),
        service.eval_heldout("exp", dry_run=True, runs_dir=live_env.runs),
    ):
        assert not res.ok and res.exit_code == 1
        assert "has live results" in res.message and "Init a new experiment" in res.message
    assert _snapshot(live_env.runs) == before


def test_old_experiment_without_field_still_works(dry_exp):
    exp = dry_exp / "d"
    for p in [*exp.glob("gen_*/generation.json"), exp / "budget.json"]:
        doc = json.loads(p.read_text(encoding="utf-8"))
        doc.pop("dry_run")
        p.write_text(json.dumps(doc), encoding="utf-8")
    assert service.experiment_mode(exp) is None
    st = service.experiment_status("d", dry_exp)
    assert st.ok and st.data["dry_run"] is None
    assert service.report_experiment("d", dry_exp).ok
    md = (exp / "report" / "report.md").read_text(encoding="utf-8")
    assert not md.startswith(BANNER_START)
    res = service.resume_experiment("d", generations=3, dry_run=True, runs_dir=dry_exp)
    assert res.ok, res.message
    assert service.experiment_mode(exp) == "dry"  # newly written generation records the mode
    assert report.load_history(exp)


def test_budget_guard_loads_without_dry_run_key(tmp_path):
    from evosteer.evaluate import BudgetGuard
    p = tmp_path / "budget.json"
    p.write_text(json.dumps({"used": 3, "credits": 1.5}), encoding="utf-8")
    g = BudgetGuard.load(p, 10)
    assert g.used == 3 and g.dry_run is None
    g.save()
    assert "dry_run" not in json.loads(p.read_text(encoding="utf-8"))
