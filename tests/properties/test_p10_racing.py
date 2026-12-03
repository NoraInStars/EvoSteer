"""Property 10: Racing is sound.

**Validates: Requirements 13.2, 13.3, 13.4, 13.5**
"""

from __future__ import annotations

from hypothesis import assume, given, settings, strategies as st

from evosteer.evaluate import JobKey, JobResult, race_bounds, racing_survivors
from evosteer.scorer import Status


def _result(gid: str, idx: int, score: int) -> JobResult:
    return JobResult(
        key=JobKey(genome_id=gid, task_id=f"t{idx}", task_hash="h", repeat=0, runner_fp="fp"),
        status=Status.OK,
        score=score / 10.0,
        seconds=0.0,
        attempts=1,
        credits=None,
        transcript_path="",
        failure_messages=(),
    )


@st.composite
def _tables(draw):
    n = draw(st.integers(1, 7))
    samples = draw(st.integers(1, 8))
    k = draw(st.integers(1, 8))
    table = draw(
        st.lists(
            st.lists(st.integers(0, 10), min_size=samples, max_size=samples),
            min_size=n,
            max_size=n,
        )
    )
    return k, samples, table


@settings(max_examples=200, deadline=None)
@given(_tables())
def test_racing_is_sound_at_every_round(data):
    k, samples, table = data
    n = len(table)
    ids = [f"g{i}" for i in range(n)]
    totals = [sum(row) for row in table]
    ordered = sorted(totals, reverse=True)
    if n > k:
        assume(ordered[k - 1] > ordered[k])  # strict gap at position k
    top_k = {ids[i] for i in range(n) if n <= k or totals[i] >= ordered[k - 1]}
    assert len(top_k) == min(k, n)

    for rnd in range(0, samples + 1):
        bounds = {
            gid: race_bounds([_result(gid, j, row[j]) for j in range(rnd)], samples)
            for gid, row in zip(ids, table)
        }
        for lo, hi in bounds.values():
            assert 0.0 <= lo <= hi <= 1.0

        survivors = racing_survivors(bounds, k)
        assert survivors <= set(ids)
        assert top_k <= survivors
        assert len(survivors) >= min(k, n)
        if n <= k:
            assert survivors == set(ids)

        if n > k:
            kth_lower = sorted((b[0] for b in bounds.values()), reverse=True)[k - 1]
            for gid in set(ids) - survivors:
                assert bounds[gid][1] < kth_lower
            for gid in survivors:
                assert not bounds[gid][1] < kth_lower


def test_no_drops_when_scheduled_not_above_k():
    bounds = {"a": (0.0, 0.1), "b": (0.9, 1.0)}
    assert racing_survivors(bounds, 2) == {"a", "b"}
    assert racing_survivors(bounds, 5) == {"a", "b"}


def test_clear_loser_is_dropped():
    bounds = {"a": (0.8, 0.9), "b": (0.0, 0.2)}
    assert racing_survivors(bounds, 1) == {"a"}
