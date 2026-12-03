"""Read-only route for the Crew Dynamic Dashboard page (Requirements 8.4, 8.5).

Serves fitness per generation and budget usage for one experiment, chosen by
the ``experiment`` query parameter. Values come only from ``progress.jsonl``
and ``gen_NNN/generation.json``. Nothing is written. A value that is missing
is reported as ``"-"`` (never 0); parse problems go into ``warnings``. The
handler never raises.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from evosteer.dashboard.reader.parsing import parse_json_file, parse_jsonl_file

MISSING = "-"
ROUTE_PATH = "/evosteer/dashboard"
_GEN_DIR_RE = re.compile(r"gen_(\d+)")
_EXP_NAME_RE = re.compile(r"[A-Za-z0-9._-]+")


def _runs_dir() -> Path:
    return Path(os.environ.get("EVOSTEER_RUNS_DIR") or "runs")


def _num(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value:  # NaN
        return None
    return value


def _fmt(value: int | float | None) -> int | float | str:
    return MISSING if value is None else value


def _warn(w: Any) -> str:
    return f"{w.file}: {w.message}" + (f" (line {w.line})" if w.line is not None else "")


def _best_fitness_from_summary(doc: dict) -> int | float | None:
    best = doc.get("best_genome_id")
    fitness = doc.get("fitness")
    if not isinstance(best, str) or not isinstance(fitness, dict):
        return None
    entry = fitness.get(best)
    return _num(entry.get("mean")) if isinstance(entry, dict) else None


def build_dashboard_payload(experiment: str | None, runs_dir: Path | None = None) -> dict[str, Any]:
    """Build the response body. Never raises."""
    warnings: list[str] = []
    payload: dict[str, Any] = {
        "experiment": experiment if experiment else MISSING,
        "generations": [],
        "budget": {"used": MISSING, "cap": MISSING, "fraction": MISSING},
        "warnings": warnings,
    }
    try:
        if (not experiment or not _EXP_NAME_RE.fullmatch(experiment)
                or experiment in {".", ".."} or experiment.endswith(".")):
            warnings.append("query parameter 'experiment' is missing or invalid")
            return payload
        exp_dir = (runs_dir if runs_dir is not None else _runs_dir()) / experiment

        progress = parse_jsonl_file(exp_dir / "progress.jsonl")
        warnings.extend(_warn(w) for w in progress.warnings)

        # Last progress record per generation, plus the most recent budget values.
        by_gen: dict[int, dict] = {}
        last_budget: dict | None = None
        for rec in progress.records:
            gen = rec.get("generation")
            if isinstance(gen, int) and not isinstance(gen, bool):
                by_gen[gen] = rec
            if _num(rec.get("budget_used")) is not None or _num(rec.get("budget_cap")) is not None:
                last_budget = rec

        summaries: dict[int, dict] = {}
        if exp_dir.is_dir():
            for d in exp_dir.glob("gen_*"):
                m = _GEN_DIR_RE.fullmatch(d.name)
                if not m or not (d / "generation.json").exists():
                    continue
                res = parse_json_file(d / "generation.json")
                warnings.extend(_warn(w) for w in res.warnings)
                if isinstance(res.value, dict):
                    summaries[int(m.group(1))] = res.value

        rows = []
        for gen in sorted(set(by_gen) | set(summaries)):
            summary = summaries.get(gen, {})
            rec = by_gen.get(gen, {})
            fitness = _best_fitness_from_summary(summary)
            if fitness is None:
                fitness = _num(rec.get("best_fitness"))
            used = _num(summary.get("budget_used"))
            if used is None:
                used = _num(rec.get("budget_used"))
            rows.append({"generation": gen, "best_fitness": _fmt(fitness), "budget_used": _fmt(used)})
        payload["generations"] = rows

        used = _num(last_budget.get("budget_used")) if last_budget else None
        cap = _num(last_budget.get("budget_cap")) if last_budget else None
        if used is None:
            known = [r["budget_used"] for r in rows if r["budget_used"] != MISSING]
            used = known[-1] if known else None
        fraction = used / cap if used is not None and cap else None
        payload["budget"] = {"used": _fmt(used), "cap": _fmt(cap), "fraction": _fmt(fraction)}
    except Exception as exc:  # the dashboard must never answer 500
        warnings.append(f"unexpected error reading experiment files: {type(exc).__name__}")
    return payload


def get_dashboard(experiment: str | None = None) -> dict[str, Any]:
    """Route handler: ``GET /evosteer/dashboard?experiment=<name>``."""
    return build_dashboard_payload(experiment)


def register_routes(router: Any) -> None:
    """Register the dashboard route on the Gateway's router (``router.get`` decorator style)."""
    router.get(ROUTE_PATH)(get_dashboard)
