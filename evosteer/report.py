"""Reporting: fitness history, plot, steering diff, held-out table and report files.

Held-out input schema (``<exp_dir>/heldout/summary.json``, written by ``eval-heldout``)::

    {"repeats": int,
     "rows": [{"label": "baseline" | "hand_written" | "best",
               "genome_id": str,
               "mean": float | None,
               "std": float,
               "n": int,
               "per_task": {...}}]}

Only ``label``, ``mean``, ``std`` and ``n`` are used here; ``per_task`` is ignored.
"""

from __future__ import annotations

import difflib
import json
import math
import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from .evaluate import Fitness, JobResult
from .genome import (
    Genome,
    GenomeError,
    Rule,
    RulePool,
    baseline_genome,
    load_population,
    render_steering,
)
from .scorer import Status
from .util import atomic_write, mask_secret

COMPLETE_MARKER = "_COMPLETE"
REPORT_DIR = "report"
NA = "n/a"


class ReportError(RuntimeError):
    """Reporting failed (e.g. no completed generation)."""


@dataclass(frozen=True)
class GenerationSummary:
    generation: int
    fitness: Mapping[str, Fitness]
    ranking: tuple[str, ...]
    best_genome_id: str | None
    mutator_outcomes: tuple[Mapping[str, Any], ...] = ()
    budget_used: int = 0


@dataclass(frozen=True)
class HeldoutRow:
    label: str
    mean: float | None
    std: float
    n: int
    genome_id: str = ""


# ---- history -------------------------------------------------------------------------

DRY_BANNER = (
    "> **Synthetic dry-run scores.** These numbers come from a hash of the steering text, "
    "not from real agent runs. They test the pipeline, not steering quality."
)


def _read_dry_flag(path: Path) -> bool | None:
    try:
        v = json.loads(path.read_text(encoding="utf-8")).get("dry_run")
    except (OSError, ValueError, AttributeError):
        return None
    return v if isinstance(v, bool) else None


def experiment_mode(exp_dir: Path) -> str | None:
    """'dry' or 'live' as recorded by the first run, or None when unknown (old experiments).

    Reads generation.json of completed generations, then budget.json as a fallback.
    """
    exp_dir = Path(exp_dir)
    for n in _complete_generations(exp_dir):
        flag = _read_dry_flag(exp_dir / f"gen_{n:03d}" / "generation.json")
        if flag is not None:
            return "dry" if flag else "live"
    flag = _read_dry_flag(exp_dir / "budget.json")
    if flag is not None:
        return "dry" if flag else "live"
    return None



def _complete_generations(exp_dir: Path) -> list[int]:
    out: list[int] = []
    for d in Path(exp_dir).glob("gen_*"):
        m = re.fullmatch(r"gen_(\d+)", d.name)
        if m and d.is_dir() and (d / COMPLETE_MARKER).is_file():
            out.append(int(m.group(1)))
    return sorted(out)


def load_history(exp_dir: Path) -> list[GenerationSummary]:
    """Summaries of every generation with a _COMPLETE marker, ordered by generation number."""
    exp_dir = Path(exp_dir)
    history: list[GenerationSummary] = []
    for n in _complete_generations(exp_dir):
        path = exp_dir / f"gen_{n:03d}" / "generation.json"
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            fitness = {gid: Fitness.from_dict(d) for gid, d in doc["fitness"].items()}
            history.append(
                GenerationSummary(
                    generation=int(doc.get("generation", n)),
                    fitness=fitness,
                    ranking=tuple(doc.get("ranking", ())),
                    best_genome_id=doc.get("best_genome_id"),
                    mutator_outcomes=tuple(doc.get("mutator_outcomes", ())),
                    budget_used=int(doc.get("budget_used", 0)),
                )
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            raise ReportError(f"cannot read {path}: {e}") from e
    return history


def _load_base_pool(exp_dir: Path) -> RulePool:
    path = Path(exp_dir) / "pool.json"
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
        rules = [Rule(d["id"], d["text"], d["category"], d.get("origin", "pool")) for d in items]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ReportError(f"cannot read pool snapshot {path}: {e}") from e
    return RulePool({r.id: r for r in rules})


def best_genome(exp_dir: Path) -> tuple[Genome, RulePool, int]:
    """Best genome of the last completed generation, its pool, and that generation number."""
    exp_dir = Path(exp_dir)
    history = load_history(exp_dir) if exp_dir.is_dir() else []
    if not history:
        raise ReportError(f"no completed generation is available to report in {exp_dir}")
    last = history[-1]
    best_id = last.ranking[0] if last.ranking else last.best_genome_id
    if best_id is None:
        raise ReportError(f"generation {last.generation} has an empty ranking; no best genome")
    try:
        genomes, pool = load_population(exp_dir, last.generation, _load_base_pool(exp_dir))
    except GenomeError as e:
        raise ReportError(str(e)) from e
    for g in genomes:
        if g.genome_id == best_id:
            return g, pool, last.generation
    raise ReportError(
        f"best genome {best_id} of generation {last.generation} is not in its population.json"
    )


# ---- plot, diff, table ---------------------------------------------------------------


def _series(history: Sequence[GenerationSummary]) -> tuple[list[int], list[float], list[float], list[float]]:
    xs: list[int] = []
    best: list[float] = []
    med: list[float] = []
    mean: list[float] = []
    for h in history:
        vals = [f.mean for f in h.fitness.values() if f.mean is not None]
        xs.append(h.generation)
        if vals:
            best.append(max(vals))
            med.append(statistics.median(vals))
            mean.append(math.fsum(vals) / len(vals))
        else:
            best.append(math.nan)
            med.append(math.nan)
            mean.append(math.nan)
    return xs, best, med, mean


def plot_fitness(history: Sequence[GenerationSummary], out: Path) -> Path:
    """Plot best/median/mean fitness per generation to ``out`` (PNG). Returns ``out``."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    xs, best, med, mean = _series(history)
    fig, ax = plt.subplots(figsize=(7, 4))
    try:
        ax.plot(xs, best, marker="o", label="best")
        ax.plot(xs, med, marker="s", label="median")
        ax.plot(xs, mean, marker="^", label="mean")
        ax.set_ylim(0.0, 1.0)
        ax.set_xlabel("generation")
        ax.set_ylabel("training fitness")
        if xs:
            ax.set_xticks(xs)
        ax.legend()
        ax.grid(True, alpha=0.3)
        fig.tight_layout()
        fig.savefig(out, format="png")
    finally:
        plt.close(fig)
    return out


def steering_diff(baseline_md: str, best_md: str) -> str:
    """Unified diff baseline -> best; empty string when identical."""
    if baseline_md == best_md:
        return ""
    lines = difflib.unified_diff(
        baseline_md.splitlines(keepends=True),
        best_md.splitlines(keepends=True),
        fromfile="baseline_steering.md",
        tofile="best_steering.md",
    )
    out = "".join(ln if ln.endswith("\n") else ln + "\n" for ln in lines)
    return out


def _row_of(row: Any) -> HeldoutRow:
    if isinstance(row, HeldoutRow):
        return row
    mean = row.get("mean")
    return HeldoutRow(
        label=str(row.get("label", "")),
        mean=None if mean is None else float(mean),
        std=float(row.get("std", 0.0)),
        n=int(row.get("n", 0)),
        genome_id=str(row.get("genome_id", "")),
    )


def heldout_table(rows: Sequence[HeldoutRow | Mapping[str, Any]]) -> str:
    """Markdown table: genome label, mean, std (3 decimals), n."""
    lines = ["| Genome | Mean | Std | n |", "| --- | --- | --- | --- |"]
    for r in map(_row_of, rows):
        mean = NA if r.mean is None else f"{r.mean:.3f}"
        lines.append(f"| {r.label} | {mean} | {r.std:.3f} | {r.n} |")
    return "\n".join(lines) + "\n"


def load_heldout_rows(exp_dir: Path) -> list[HeldoutRow] | None:
    """Rows from heldout/summary.json, or None when absent or unreadable."""
    path = Path(exp_dir) / "heldout" / "summary.json"
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return [_row_of(r) for r in doc["rows"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


# ---- statistics from results.jsonl / mutator outcomes --------------------------------


def _all_results(exp_dir: Path, generations: Sequence[int]) -> list[JobResult]:
    """JobResults of the completed generations (last record per job key wins in each)."""
    out: list[JobResult] = []
    for n in generations:
        path = Path(exp_dir) / f"gen_{n:03d}" / "results.jsonl"
        by_digest: dict[str, JobResult] = {}
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                res = JobResult.from_dict(json.loads(line))
            except (ValueError, KeyError, TypeError):
                continue
            by_digest[res.key.digest()] = res
        out.extend(by_digest.values())
    return out


def _short(gid: str) -> str:
    return gid[:12]


def _pct(num: int, den: int) -> str:
    return NA if den == 0 else f"{100.0 * num / den:.1f}%"


def _build_markdown(
    exp_dir: Path,
    history: Sequence[GenerationSummary],
    results: Sequence[JobResult],
    heldout: Sequence[HeldoutRow] | None,
    best: Genome,
    best_generation: int | None,
) -> str:
    last = history[-1]
    dry = experiment_mode(exp_dir) == "dry"
    lines = [DRY_BANNER, ""] if dry else []
    lines += [f"# Report: {Path(exp_dir).name}", ""]
    if dry:
        lines.append("- dry_run: true (synthetic scores)")
    lines.append(f"- Completed generations: {len(history)} (last: {last.generation})")
    lines.append(f"- Best genome: `{best.genome_id}` ({len(best.rule_ids)} rules)")
    lines.append(f"- Total runs: {last.budget_used}")
    credits = [r.credits for r in results if r.credits is not None]
    if credits:
        lines.append(f"- Total credits: {math.fsum(credits):.2f}")
    outcomes = [o for h in history for o in h.mutator_outcomes]
    llm = sum(1 for o in outcomes if o.get("source") == "llm")
    lines.append(f"- LLM mutation share: {_pct(llm, len(outcomes))} ({llm} of {len(outcomes)})")
    lines.append("")

    lines += ["## Training fitness", "", "![fitness](fitness.png)", ""]
    xs, b, m, a = _series(history)
    lines += ["| Generation | Best | Median | Mean |", "| --- | --- | --- | --- |"]
    for x, bv, mv, av in zip(xs, b, m, a):
        f = lambda v: NA if math.isnan(v) else f"{v:.3f}"  # noqa: E731
        lines.append(f"| {x} | {f(bv)} | {f(mv)} | {f(av)} |")
    lines.append("")

    lines += ["## Held-out evaluation", ""]
    if heldout:
        lines += [heldout_table(heldout)]
    else:
        lines += ["Held-out evaluation has not been run.", ""]

    lines += ["## Harness-error rate per genome", ""]
    counts: dict[str, list[int]] = {}
    for h in history:
        for gid in h.fitness:
            counts.setdefault(gid, [0, 0])
    for r in results:
        c = counts.setdefault(r.key.genome_id, [0, 0])
        if r.status == Status.OK:
            c[0] += 1
        elif r.status == Status.HARNESS_ERROR:
            c[1] += 1
    lines += ["| Genome | OK | Harness errors | Rate |", "| --- | --- | --- | --- |"]
    for gid in sorted(counts):
        ok, he = counts[gid]
        lines.append(f"| `{_short(gid)}` | {ok} | {he} | {_pct(he, ok + he)} |")
    lines.append("")
    return "\n".join(lines)


# ---- orchestration -------------------------------------------------------------------


def write_report(
    exp_dir: Path,
    best: Genome | None = None,
    baseline: Genome | None = None,
    heldout: Sequence[HeldoutRow | Mapping[str, Any]] | None = None,
    pool: RulePool | None = None,
) -> Path:
    """Write report.md, fitness.png, best_steering.md, diff.patch under <exp_dir>/report/.

    ``best``/``pool`` default to :func:`best_genome`; ``baseline`` to the empty baseline genome;
    ``heldout`` to the rows of heldout/summary.json (or a "not run" statement). Returns the
    report directory. Raises ReportError when no generation is complete.
    """
    exp_dir = Path(exp_dir)
    history = load_history(exp_dir) if exp_dir.is_dir() else []
    if not history:
        raise ReportError(f"no completed generation is available to report in {exp_dir}")
    gen = None
    if best is None or pool is None:
        b, p, gen = best_genome(exp_dir)
        best = best if best is not None else b
        pool = pool if pool is not None else p
    baseline = baseline if baseline is not None else baseline_genome()
    rows = [_row_of(r) for r in heldout] if heldout is not None else load_heldout_rows(exp_dir)

    try:
        best_md = render_steering(best, pool)
        baseline_md = render_steering(baseline, pool)
    except GenomeError as e:
        raise ReportError(str(e)) from e

    results = _all_results(exp_dir, [h.generation for h in history])
    md = _build_markdown(exp_dir, history, results, rows, best, gen)

    out_dir = exp_dir / REPORT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    plot_fitness(history, out_dir / "fitness.png")
    atomic_write(out_dir / "best_steering.md", mask_secret(best_md))
    atomic_write(out_dir / "diff.patch", mask_secret(steering_diff(baseline_md, best_md)))
    atomic_write(out_dir / "report.md", mask_secret(md))
    return out_dir
