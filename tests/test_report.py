"""Unit tests for evosteer.report (Requirements 22.2, 22.5, 22.6, 22.7, 22.9, 22.10, 22.11)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evosteer.evaluate import Fitness, JobKey, JobResult
from evosteer.genome import Genome, Rule, RulePool, baseline_genome, render_steering, save_population
from evosteer.report import (
    HeldoutRow,
    ReportError,
    best_genome,
    heldout_table,
    load_history,
    plot_fitness,
    steering_diff,
    write_report,
)
from evosteer.scorer import Status

RULES = [
    Rule("r1", "Write tests first.", "testing"),
    Rule("r2", "Keep functions small.", "style"),
    Rule("r3", "Handle errors explicitly.", "robustness"),
]
G1 = Genome(rule_ids=("r1",))
G2 = Genome(rule_ids=("r2", "r3"))
G3 = Genome(rule_ids=("r3",))


def _job(genome: Genome, status=Status.OK, credits=None, repeat=0) -> JobResult:
    key = JobKey(genome.genome_id, "t1", "h", repeat, "fp")
    return JobResult(
        key=key,
        status=status,
        score=1.0 if status == Status.OK else None,
        seconds=1.0,
        attempts=1,
        credits=credits,
        transcript_path="",
        failure_messages=(),
    )


def _fit(mean, n=1, he=0) -> dict:
    return Fitness(mean=mean, n=n, std=0.0, harness_errors=he).to_dict()


def _add_gen(
    exp: Path,
    n: int,
    genomes,
    fitness: dict,
    ranking,
    results=(),
    outcomes=(),
    complete=True,
    budget_used=0,
) -> None:
    d = exp / f"gen_{n:03d}"
    d.mkdir(parents=True, exist_ok=True)
    save_population(exp, n, genomes)
    doc = {
        "generation": n,
        "fitness": fitness,
        "ranking": list(ranking),
        "best_genome_id": ranking[0] if ranking else None,
        "mutator_outcomes": list(outcomes),
        "budget_used": budget_used,
    }
    (d / "generation.json").write_text(json.dumps(doc), encoding="utf-8")
    (d / "results.jsonl").write_text("".join(r.to_json() + "\n" for r in results), encoding="utf-8")
    if complete:
        (d / "_COMPLETE").write_text("", encoding="utf-8")


@pytest.fixture
def exp(tmp_path: Path) -> Path:
    e = tmp_path / "exp"
    e.mkdir()
    (e / "pool.json").write_text(
        json.dumps([{"id": r.id, "text": r.text, "category": r.category, "origin": r.origin} for r in RULES]),
        encoding="utf-8",
    )
    return e


@pytest.fixture
def two_gen_exp(exp: Path) -> Path:
    _add_gen(
        exp, 0, [G1, G2],
        {G1.genome_id: _fit(0.4), G2.genome_id: _fit(0.6)},
        [G2.genome_id, G1.genome_id],
        results=[_job(G1), _job(G2)],
    )
    _add_gen(
        exp, 1, [G1, G3],
        {G1.genome_id: _fit(0.5), G3.genome_id: _fit(0.9)},
        [G3.genome_id, G1.genome_id],
        results=[_job(G1), _job(G3)],
    )
    return exp


def test_load_history_orders_and_skips_incomplete(two_gen_exp: Path):
    _add_gen(two_gen_exp, 2, [G1], {G1.genome_id: _fit(0.1)}, [G1.genome_id], complete=False)
    hist = load_history(two_gen_exp)
    assert [h.generation for h in hist] == [0, 1]
    assert hist[1].ranking[0] == G3.genome_id


def test_best_genome_is_first_of_ranking_in_last_completed_generation(two_gen_exp: Path):
    # An incomplete later generation must be ignored.
    _add_gen(two_gen_exp, 2, [G1], {G1.genome_id: _fit(1.0)}, [G1.genome_id], complete=False)
    g, pool, gen = best_genome(two_gen_exp)
    assert gen == 1
    assert g.genome_id == G3.genome_id
    assert "r3" in pool.rules


def test_best_genome_no_completed_generation(exp: Path):
    with pytest.raises(ReportError):
        best_genome(exp)


def test_steering_diff_empty_for_identical():
    assert steering_diff("same\n", "same\n") == ""


def test_steering_diff_non_empty_for_different():
    d = steering_diff("a\n", "b\n")
    assert "-a" in d and "+b" in d


def test_heldout_table_formats_rows():
    t = heldout_table([HeldoutRow("baseline", 0.5, 0.1, 3), {"label": "best", "mean": None, "std": 0.0, "n": 0}])
    assert "| baseline | 0.500 | 0.100 | 3 |" in t
    assert "| best | n/a | 0.000 | 0 |" in t


def test_report_heldout_absent_says_not_run(two_gen_exp: Path):
    out = write_report(two_gen_exp)
    md = (out / "report.md").read_text(encoding="utf-8")
    assert "not been run" in md
    assert "| Genome | Mean | Std | n |" not in md


def test_report_heldout_present_includes_table(two_gen_exp: Path):
    (two_gen_exp / "heldout").mkdir()
    summary = {"repeats": 3, "rows": [{"label": "hand_written", "genome_id": "x", "mean": 0.7, "std": 0.05, "n": 3}]}
    (two_gen_exp / "heldout" / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    md = (write_report(two_gen_exp) / "report.md").read_text(encoding="utf-8")
    assert "| hand_written | 0.700 | 0.050 | 3 |" in md
    assert "not been run" not in md


def test_report_na_for_zero_jobs_and_no_mutator_outcomes(exp: Path):
    _add_gen(exp, 0, [G1], {G1.genome_id: _fit(None, n=0)}, [G1.genome_id])
    md = (write_report(exp) / "report.md").read_text(encoding="utf-8")
    assert "LLM mutation share: n/a" in md
    assert f"| `{G1.genome_id[:12]}` | 0 | 0 | n/a |" in md


def test_report_llm_share_with_outcomes(exp: Path):
    _add_gen(
        exp, 0, [G1], {G1.genome_id: _fit(0.5)}, [G1.genome_id],
        outcomes=[{"source": "llm"}, {"source": "fallback"}],
    )
    md = (write_report(exp) / "report.md").read_text(encoding="utf-8")
    assert "LLM mutation share: 50.0% (1 of 2)" in md


def test_credit_total_omitted_without_credits(two_gen_exp: Path):
    md = (write_report(two_gen_exp) / "report.md").read_text(encoding="utf-8")
    assert "Total credits" not in md


def test_credit_total_present_with_credits(exp: Path):
    _add_gen(
        exp, 0, [G1], {G1.genome_id: _fit(0.5, n=2)}, [G1.genome_id],
        results=[_job(G1, credits=1.25, repeat=0), _job(G1, credits=2.0, repeat=1)],
    )
    md = (write_report(exp) / "report.md").read_text(encoding="utf-8")
    assert "Total credits: 3.25" in md


def test_harness_error_rate(exp: Path):
    _add_gen(
        exp, 0, [G1], {G1.genome_id: _fit(1.0, he=1)}, [G1.genome_id],
        results=[_job(G1, repeat=0), _job(G1, status=Status.HARNESS_ERROR, repeat=1)],
    )
    md = (write_report(exp) / "report.md").read_text(encoding="utf-8")
    assert f"| `{G1.genome_id[:12]}` | 1 | 1 | 50.0% |" in md


def test_write_report_outputs_and_diff(two_gen_exp: Path):
    out = write_report(two_gen_exp)
    assert out == two_gen_exp / "report"
    for name in ("report.md", "fitness.png", "best_steering.md", "diff.patch"):
        assert (out / name).is_file()
    assert (out / "fitness.png").stat().st_size > 0
    pool = RulePool({r.id: r for r in RULES})
    assert (out / "best_steering.md").read_text(encoding="utf-8") == render_steering(G3, pool)
    assert "+" in (out / "diff.patch").read_text(encoding="utf-8")


def test_diff_patch_empty_when_best_equals_baseline(exp: Path):
    # Baseline genome has no rules, so a baseline "best" gives an empty diff.
    _add_gen(exp, 0, [baseline_genome()], {baseline_genome().genome_id: _fit(0.3)}, [baseline_genome().genome_id])
    out = write_report(exp)
    assert (out / "diff.patch").read_text(encoding="utf-8") == ""


def test_write_report_overwrites_earlier_files(two_gen_exp: Path):
    out = write_report(two_gen_exp)
    for name in ("report.md", "best_steering.md", "diff.patch"):
        (out / name).write_text("STALE", encoding="utf-8")
    write_report(two_gen_exp)
    for name in ("report.md", "best_steering.md", "diff.patch"):
        assert (out / name).read_text(encoding="utf-8") != "STALE"


def test_write_report_error_leaves_existing_files_unchanged(exp: Path):
    out = exp / "report"
    out.mkdir()
    for name in ("report.md", "fitness.png", "best_steering.md", "diff.patch"):
        (out / name).write_text("KEEP", encoding="utf-8")
    _add_gen(exp, 0, [G1], {G1.genome_id: _fit(0.5)}, [G1.genome_id], complete=False)
    with pytest.raises(ReportError):
        write_report(exp)
    for name in ("report.md", "fitness.png", "best_steering.md", "diff.patch"):
        assert (out / name).read_text(encoding="utf-8") == "KEEP"


def test_plot_fitness_y_limits_and_png(two_gen_exp: Path, tmp_path: Path, monkeypatch):
    from matplotlib.figure import Figure

    seen: list[tuple[float, float]] = []
    orig = Figure.savefig

    def spy(self, *a, **kw):
        seen.append(tuple(self.axes[0].get_ylim()))
        return orig(self, *a, **kw)

    monkeypatch.setattr(Figure, "savefig", spy)
    out = plot_fitness(load_history(two_gen_exp), tmp_path / "sub" / "f.png")
    assert out.is_file() and out.stat().st_size > 0
    assert seen == [(0.0, 1.0)]


def test_report_masks_secret(two_gen_exp: Path, monkeypatch):
    monkeypatch.setenv("KIRO_API_KEY", "s3cr3t-token-value")
    (two_gen_exp / "heldout").mkdir()
    summary = {"rows": [{"label": "leak-s3cr3t-token-value", "mean": 0.5, "std": 0.0, "n": 1}]}
    (two_gen_exp / "heldout" / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    md = (write_report(two_gen_exp) / "report.md").read_text(encoding="utf-8")
    assert "s3cr3t-token-value" not in md
    assert "***KIRO_API_KEY***" in md
