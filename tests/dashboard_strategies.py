"""Hypothesis strategies shared by the dashboard property tests.

Everything here is built in memory: no filesystem access. Evosteer-level strategies
(rules, pools, genomes, fitness) are reused from ``strategies`` rather than redefined.
"""

from __future__ import annotations

import json
from typing import Any

from hypothesis import strategies as st

from evosteer.evaluate import JobKey, JobResult
from evosteer.genome import Genome, GenomeLimits, RulePool, genome_to_json
from evosteer.scorer import Status

from strategies import fitness_maps, genomes, pools


def rule_pools(min_rules: int = 5, max_rules: int = 20) -> st.SearchStrategy[RulePool]:
    """Small valid rule pools."""
    return pools(min_rules=min_rules, max_rules=max_rules)


@st.composite
def genomes_from(draw, pool: RulePool, limits: GenomeLimits | None = None) -> Genome:
    """A valid genome over ``pool`` (delegates to ``strategies.genomes``)."""
    return draw(genomes(pool, limits))


# ---- JSONL text -------------------------------------------------------------------

_json_scalars = st.one_of(
    st.none(), st.booleans(), st.integers(-1000, 1000),
    st.floats(allow_nan=False, allow_infinity=False), st.text(max_size=20),
)
_json_values = st.recursive(
    _json_scalars,
    lambda c: st.one_of(st.lists(c, max_size=3), st.dictionaries(st.text(max_size=8), c, max_size=3)),
    max_leaves=8,
)
_json_objects = st.dictionaries(st.text(max_size=8), _json_values, max_size=4)

_valid_line = _json_objects.map(lambda o: json.dumps(o, ensure_ascii=False))
_non_object_line = st.one_of(  # valid JSON that is not an object
    st.lists(_json_scalars, max_size=3).map(json.dumps),
    st.integers().map(str),
    st.just("null"),
    st.text(max_size=10).map(json.dumps),
)
_garbage_line = st.one_of(
    st.just("{"), st.just('{"a": '), st.just("}{"), st.just("[1, 2"),
    st.text(max_size=30).filter(lambda s: "\n" not in s and "\r" not in s),
    st.just('{"a": 1} trailing'),
)
_blank_line = st.sampled_from(["", " ", "\t"])


@st.composite
def jsonl_texts(draw) -> str:
    """Arbitrary JSONL-ish text: valid objects, non-objects, garbage, blanks, mixed EOLs,
    optional truncated final line and optional BOM."""
    lines = draw(st.lists(
        st.one_of(_valid_line, _valid_line, _non_object_line, _garbage_line, _blank_line),
        max_size=12,
    ))
    eol = draw(st.sampled_from(["\n", "\r\n", "\r"]))
    text = eol.join(lines)
    if lines and draw(st.booleans()):
        text += eol
    if draw(st.booleans()):
        text = "\ufeff" + text
    return text


# ---- job results ------------------------------------------------------------------

_hex = st.text("0123456789abcdef", min_size=8, max_size=16)


@st.composite
def job_results(draw, genome_id: str | None = None, task_id: str | None = None,
                repeat: int | None = None) -> JobResult:
    status = draw(st.sampled_from(list(Status)))
    ok = status == Status.OK
    key = JobKey(
        genome_id=genome_id or draw(_hex),
        task_id=task_id or draw(st.from_regex(r"task-[a-z0-9]{1,6}", fullmatch=True)),
        task_hash=draw(_hex),
        repeat=repeat if repeat is not None else draw(st.integers(0, 4)),
        runner_fp=draw(_hex),
    )
    return JobResult(
        key=key,
        status=status,
        score=draw(st.floats(0.0, 1.0, allow_nan=False)) if ok else None,
        seconds=draw(st.floats(0.0, 600.0, allow_nan=False)),
        attempts=draw(st.integers(1, 3)),
        credits=draw(st.one_of(st.none(), st.floats(0.0, 10.0, allow_nan=False))),
        transcript_path=f"transcripts/{key.genome_id[:8]}-{key.task_id}.txt",
        failure_messages=tuple(draw(st.lists(st.text(max_size=40), max_size=3))) if not ok else (),
        reason="" if ok else draw(st.sampled_from(["timeout", "pytest_exit_3", "no_junit"])),
    )


@st.composite
def job_result_lists(draw, min_size: int = 0, max_size: int = 20) -> list[JobResult]:
    """Job results with distinct (genome, task, repeat) keys."""
    n = draw(st.integers(min_size, max_size))
    out: list[JobResult] = []
    seen: set[tuple[str, str, int]] = set()
    for _ in range(n):
        r = draw(job_results())
        k = (r.key.genome_id, r.key.task_id, r.key.repeat)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


# ---- populations ------------------------------------------------------------------

@st.composite
def populations_with_fitness(draw, min_size: int = 1, max_size: int = 8):
    """(pool, genomes, {genome_id: Fitness}) with distinct genomes."""
    pool = draw(rule_pools())
    gs = draw(st.lists(genomes_from(pool), min_size=min_size, max_size=max_size,
                       unique_by=lambda g: g.genome_id))
    fit = draw(fitness_maps(gs))
    return pool, gs, fit


# ---- snapshots (hand-built, no filesystem) -----------------------------------------

def _pool_doc(pool: RulePool) -> dict[str, Any]:
    return {"rules": [
        {"id": r.id, "text": r.text, "category": r.category, "origin": getattr(r, "origin", "base")}
        for r in pool.rules.values()
    ]}


@st.composite
def snapshot_fixtures(draw, max_generations: int = 4):
    """A ``Snapshot`` assembled from in-memory dicts. Imported lazily because the
    snapshot module is implemented by a later task."""
    from evosteer.dashboard.reader.snapshot import GenerationData, Snapshot

    pool = draw(rule_pools())
    n_gens = draw(st.integers(0, max_generations))
    gens = []
    for i in range(n_gens):
        gs = draw(st.lists(genomes_from(pool), min_size=1, max_size=5,
                           unique_by=lambda g: g.genome_id))
        fit = draw(fitness_maps(gs))
        results = draw(job_result_lists(max_size=6))
        complete = i < n_gens - 1 or draw(st.booleans())
        summary = None
        if complete:
            means = [f.mean for f in fit.values() if f.mean is not None]
            summary = {
                "generation": i,
                "best_mean": max(means) if means else None,
                "fitness": {gid: f.to_dict() for gid, f in fit.items()},
            }
        gens.append(GenerationData(
            index=i,
            complete=complete,
            population={"generation": i, "genomes": [genome_to_json(g) for g in gs],
                        "pool_additions": []},
            results=tuple(r.to_dict() for r in results),
            generation_summary=summary,
            warnings=(),
        ))
    return Snapshot(
        experiment=draw(st.from_regex(r"[a-z][a-z0-9_-]{0,11}", fullmatch=True)),
        loaded_at_ns=draw(st.integers(0, 2**62)),
        config={"population_size": 5, "generations": max(n_gens, 1)},
        pool=_pool_doc(pool),
        budget={"cap": 100.0, "used": draw(st.floats(0.0, 100.0, allow_nan=False))},
        generations=tuple(gens),
        heldout_summary=None,
        heldout_results=(),
        file_mtimes={},
        warnings=(),
        unreadable_files=(),
    )
