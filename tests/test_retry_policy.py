"""IMP-06: only failures a retry can fix (throttled) are retried; auth_failed aborts the generation."""
from __future__ import annotations
import threading
import pytest
from evosteer.config import EvalConfig
from evosteer.evaluate import RETRYABLE_REASONS, BudgetGuard, GenerationAborted, evaluate, run_job
from evosteer.runner import FakeOutcome
from evosteer.scorer import Status
from tests.test_evaluate import GENOMES, good, make_ctx, task  # noqa: F401

THROTTLE = FakeOutcome.exit(1, stderr="ThrottlingException: slow down")
AUTH = FakeOutcome.exit(1, stderr="AuthenticationException: not logged in")


def counting(outcomes):
    """Script returning outcomes[i] for the i-th launch (last repeats)."""
    lock = threading.Lock()
    n = [0]

    def script(workdir, prompt, agent):
        with lock:
            i = n[0]
            n[0] += 1
        return outcomes[min(i, len(outcomes) - 1)]

    return script


def test_retryable_reasons_constant():
    assert RETRYABLE_REASONS == frozenset({"throttled"})


@pytest.mark.parametrize(
    "outcome",
    [FakeOutcome(timed_out=True, code=None), FakeOutcome.exit(3, stderr="boom")],
    ids=["timeout", "exit_code"],
)
def test_non_transient_failure_launched_once(tmp_path, task, outcome):
    ctx = make_ctx(tmp_path, counting([outcome]), max_retries=2)
    res = run_job(GENOMES[0], task, 0, ctx)
    assert res.status == Status.HARNESS_ERROR
    assert res.attempts == 1
    assert len(ctx.runner.calls) == 1
    assert ctx.budget.used == 1


def test_throttled_retried_up_to_max_retries_then_gives_up(tmp_path, task):
    sleeps: list[float] = []
    ctx = make_ctx(tmp_path, counting([THROTTLE]), max_retries=2, sleeps=sleeps)
    res = run_job(GENOMES[0], task, 0, ctx)
    assert res.status == Status.HARNESS_ERROR
    assert res.reason == "throttled"
    assert res.attempts == 3
    assert len(ctx.runner.calls) == 3
    assert len(sleeps) == 2
    assert ctx.budget.used == 3


def test_throttled_then_success(tmp_path, task):
    ctx = make_ctx(tmp_path, counting([THROTTLE, good()]), max_retries=2)
    res = run_job(GENOMES[0], task, 0, ctx)
    assert res.status == Status.OK
    assert res.attempts == 2
    assert len(ctx.runner.calls) == 2
    assert ctx.budget.used == 2


def test_auth_failed_launched_once_by_run_job(tmp_path, task):
    sleeps: list[float] = []
    ctx = make_ctx(tmp_path, counting([AUTH]), max_retries=2, sleeps=sleeps)
    res = run_job(GENOMES[0], task, 0, ctx)
    assert res.reason == "auth_failed"
    assert res.attempts == 1
    assert sleeps == []
    assert len(ctx.runner.calls) == 1
    assert ctx.budget.used == 1


def test_auth_failed_aborts_generation_without_further_launches(tmp_path, task):
    ctx = make_ctx(tmp_path, counting([AUTH]), max_retries=2)
    cfg = EvalConfig(workers=1, repeats=2, max_retries=2, backoff_s=0.0, racing=False)
    with pytest.raises(GenerationAborted) as ei:
        evaluate(GENOMES, [task], cfg, ctx=ctx)
    assert ei.value.reason == "auth_failed"
    assert len(ctx.runner.calls) == 1  # queued jobs were skipped
    assert ctx.budget.used == 1


def test_auth_failed_among_successes_still_aborts(tmp_path, task):
    ctx = make_ctx(tmp_path, counting([good(), AUTH]), max_retries=2)
    cfg = EvalConfig(workers=1, repeats=1, max_retries=2, backoff_s=0.0, racing=False)
    with pytest.raises(GenerationAborted) as ei:
        evaluate(GENOMES, [task], cfg, ctx=ctx)
    assert ei.value.reason == "auth_failed"
    assert ctx.budget.used == len(ctx.runner.calls) == 2


def test_budget_used_matches_launches_in_evaluate_with_timeouts(tmp_path, task):
    ctx = make_ctx(tmp_path, counting([FakeOutcome(timed_out=True, code=None)]), max_retries=2)
    cfg = EvalConfig(workers=2, repeats=1, max_retries=2, backoff_s=0.0, racing=False)
    with pytest.raises(GenerationAborted):  # every job failed with the same reason
        evaluate(GENOMES[:2], [task], cfg, ctx=ctx)
    assert len(ctx.runner.calls) == 2
    assert ctx.budget.used == 2
