"""Property 11: Scores are bounded and harness errors never count.

**Validates: Requirements 9.5, 9.6, 10.5, 10.6**
"""

from __future__ import annotations

import math

from hypothesis import given, strategies as st

from evosteer.evaluate import JobKey, JobResult, aggregate
from evosteer.scorer import Status, compute_score

_count = st.integers(min_value=0, max_value=200)


@given(_count, _count, _count, st.one_of(st.none(), _count))
def test_compute_score_bounded(p, f, s, expected):
    total, score = compute_score(p, f, s, expected)
    assert total == max(p + f + s, expected or 0)
    assert 0.0 <= score <= 1.0
    if score == 1.0:
        assert p == total > 0
    if p == total and total > 0:
        assert score == 1.0


_key = JobKey("g", "t", "h", 0, "fp")

_ok = st.floats(min_value=0.0, max_value=1.0, allow_nan=False).map(
    lambda sc: JobResult(_key, Status.OK, sc, 0.0, 1, None, "", ())
)
_err = st.just(JobResult(_key, Status.HARNESS_ERROR, None, 0.0, 1, None, "", (), "boom"))


@given(st.lists(st.one_of(_ok, _err), max_size=20))
def test_aggregate_ignores_harness_errors(results):
    fit = aggregate(results)
    oks = [r.score for r in results if r.status == Status.OK]
    assert fit.n == len(oks)
    assert fit.harness_errors == sum(1 for r in results if r.status == Status.HARNESS_ERROR)
    if not oks:
        assert fit.mean is None
        assert fit.std == 0.0
    else:
        assert math.isclose(fit.mean, math.fsum(oks) / len(oks), abs_tol=1e-9)
        assert 0.0 <= fit.mean <= 1.0 + 1e-9
        assert fit.std >= 0.0
        # Removing harness errors does not change the result.
        only_ok = aggregate([r for r in results if r.status == Status.OK])
        assert only_ok.mean == fit.mean and only_ok.std == fit.std
