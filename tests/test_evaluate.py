"""Unit tests for the evaluator: retries, transcripts, results log, throttling, aborts, budget, cache."""

from __future__ import annotations

import dataclasses
import json
import logging
import threading
from pathlib import Path

import pytest

from evosteer.config import EvalConfig, default_evaluated_agent
from evosteer.evaluate import (
    BudgetExceeded,
    BudgetGuard,
    EvalContext,
    GenerationAborted,
    JobKey,
    JsonlCache,
    backoff_schedule,
    evaluate,
    run_job,
)
from evosteer.genome import Genome, Rule, RulePool
from evosteer.runner import FakeOutcome, FakeRunner
from evosteer.sandbox import LocalSandbox
from evosteer.scorer import Status
from evosteer.tasks import load_task

TASK_DIR = Path(__file__).resolve().parents[1] / "tasks" / "fizzbuzz-cli"

CORE = '''def fizzbuzz(n: int) -> str:
    if n % 15 == 0:
        return "FizzBuzz"
    if n % 3 == 0:
        return "Fizz"
    if n % 5 == 0:
        return "Buzz"
    return str(n)


def fizzbuzz_range(start: int, stop: int) -> list[str]:
    return [fizzbuzz(i) for i in range(start, stop + 1)]
'''

CLI = '''import sys

from fizzbuzz.core import fizzbuzz_range


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        nums = [int(a) for a in args]
    except ValueError:
        nums = []
    if len(nums) not in (1, 2):
        print("usage: fizzbuzz [START] STOP (integers)", file=sys.stderr)
        return 2
    start, stop = (1, nums[0]) if len(nums) == 1 else (nums[0], nums[1])
    for line in fizzbuzz_range(start, stop):
        print(line)
    return 0
'''

POOL = RulePool({f"r{i}": Rule(id=f"r{i}", text=f"Rule number {i}", category="style") for i in range(4)})
GENOMES = [Genome(rule_ids=(f"r{i}",)) for i in range(4)]


def good() -> FakeOutcome:
    return FakeOutcome.write_files({"fizzbuzz/core.py": CORE, "fizzbuzz/cli.py": CLI})


class CreditRunner(FakeRunner):
    """FakeRunner that reports a fixed credit cost per run."""

    def __init__(self, script, credits: float):
        super().__init__(script)
        self._credits = credits

    def run(self, *a, **kw):
        return dataclasses.replace(super().run(*a, **kw), credits=self._credits)


@pytest.fixture
def task():
    return load_task(TASK_DIR)


def make_ctx(tmp_path, script, *, max_runs=100, max_retries=2, backoff_s=1.0, sleeps=None, runner=None, **kw):
    (tmp_path / "sb").mkdir(exist_ok=True)
    sleeps = [] if sleeps is None else sleeps
    return EvalContext(
        pool=POOL,
        sandbox=LocalSandbox(temp_root=tmp_path / "sb"),
        runner=runner or FakeRunner(script),
        cache=JsonlCache(tmp_path / "cache.jsonl"),
        budget=kw.pop("budget", None) or BudgetGuard(max_runs),
        gen_dir=tmp_path / "gen",
        evaluated_agent=default_evaluated_agent(),
        max_retries=max_retries,
        backoff_s=backoff_s,
        sleep=sleeps.append,
        **kw,
    )


def read_results(ctx):
    path = ctx.gen_dir / "results.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def fail_then_succeed(n_failures):
    lock = threading.Lock()
    count = [0]

    def script(workdir, prompt, agent):
        with lock:
            i = count[0]
            count[0] += 1
        return FakeOutcome.exit(1, stderr="ThrottlingException") if i < n_failures else good()

    return script


def test_backoff_waits_are_deterministic_per_job_key(tmp_path, task):
    sleeps: list[float] = []
    ctx = make_ctx(tmp_path, fail_then_succeed(2), sleeps=sleeps, backoff_s=2.0)
    g = GENOMES[0]
    res = run_job(g, task, 0, ctx)
    assert res.status == Status.OK
    assert res.attempts == 3
    key = JobKey(g.genome_id, task.id, task.content_hash, 0, ctx.runner.fingerprint)
    assert sleeps == backoff_schedule(key, 2.0, 2)
    # exponential floor with jitter in [0, backoff_s]
    assert 2.0 <= sleeps[0] <= 4.0
    assert 4.0 <= sleeps[1] <= 6.0
    # a different key gives a different schedule
    other = JobKey(g.genome_id, task.id, task.content_hash, 1, ctx.runner.fingerprint)
    assert backoff_schedule(other, 2.0, 2) != sleeps


def test_transcripts_are_named_per_attempt(tmp_path, task):
    ctx = make_ctx(tmp_path, fail_then_succeed(2))
    g = GENOMES[0]
    res = run_job(g, task, 0, ctx)
    key = JobKey(g.genome_id, task.id, task.content_hash, 0, ctx.runner.fingerprint)
    for attempt in range(3):
        assert (ctx.gen_dir / "transcripts" / f"{key.digest()}-a{attempt}.txt").is_file()
    assert res.transcript_path == f"transcripts/{key.digest()}-a2.txt"


def test_results_jsonl_fields_and_cached_flag(tmp_path, task):
    ctx = make_ctx(tmp_path, lambda w, p, a: good())
    g = GENOMES[0]
    first = run_job(g, task, 0, ctx)
    second = run_job(g, task, 0, ctx)
    assert first.status == Status.OK
    assert second == first
    assert len(ctx.runner.calls) == 1  # second call served from cache

    recs = read_results(ctx)
    assert [r["cached"] for r in recs] == [False, True]
    for r in recs:
        for field in ("key", "status", "score", "seconds", "attempts", "credits", "transcript_path",
                      "failure_messages", "reason", "digest", "cached"):
            assert field in r
        assert r["digest"] == first.key.digest()
        assert r["status"] == "ok"
        assert r["score"] == 1.0


def test_failed_jobs_are_logged_but_not_cached(tmp_path, task):
    ctx = make_ctx(tmp_path, lambda w, p, a: FakeOutcome.exit(1, stderr="ThrottlingException"), max_retries=1)
    res = run_job(GENOMES[0], task, 0, ctx)
    assert res.status == Status.HARNESS_ERROR
    assert res.attempts == 2
    assert len(ctx.cache) == 0
    assert read_results(ctx)[0]["cached"] is False


def test_throttled_majority_halves_concurrency(tmp_path, task, caplog):
    lock = threading.Lock()
    count = [0]

    def script(workdir, prompt, agent):
        with lock:
            i = count[0]
            count[0] += 1
        if i < 2:
            return FakeOutcome.exit(1, stderr="429 rate limit")
        return good()

    ctx = make_ctx(tmp_path, script, max_retries=0, logger=logging.getLogger("test_evaluate"))
    cfg = EvalConfig(workers=4, repeats=2, max_retries=0, backoff_s=0.0, racing=False)
    with caplog.at_level(logging.WARNING, logger="test_evaluate"):
        evaluate(GENOMES[:3], [task], cfg, ctx=ctx)
    msgs = [r.getMessage() for r in caplog.records if "throttling detected" in r.getMessage()]
    assert msgs == ["throttling detected: concurrency 4 -> 2"]


def test_throttle_minority_keeps_concurrency(tmp_path, task, caplog):
    lock = threading.Lock()
    count = [0]

    def script(workdir, prompt, agent):
        with lock:
            i = count[0]
            count[0] += 1
        return FakeOutcome.exit(1, stderr="429") if i == 0 else good()

    ctx = make_ctx(tmp_path, script, max_retries=0, logger=logging.getLogger("test_evaluate"))
    cfg = EvalConfig(workers=4, repeats=2, max_retries=0, backoff_s=0.0, racing=False)
    with caplog.at_level(logging.WARNING, logger="test_evaluate"):
        evaluate(GENOMES[:3], [task], cfg, ctx=ctx)
    assert not [r for r in caplog.records if "throttling detected" in r.getMessage()]


def test_same_reason_failures_abort_generation(tmp_path, task):
    ctx = make_ctx(tmp_path, lambda w, p, a: FakeOutcome.exit(7, stderr="x"), max_retries=0)
    cfg = EvalConfig(workers=2, repeats=3, max_retries=0, backoff_s=0.0, racing=False)
    with pytest.raises(GenerationAborted) as ei:
        evaluate(GENOMES[:2], [task], cfg, ctx=ctx)
    assert ei.value.reason == "exit_7"
    assert len(ctx.runner.calls) == 2  # aborted after the first round


def test_credit_budget_stops_further_launches(tmp_path, task):
    budget = BudgetGuard(100, max_credits=1.0)
    runner = CreditRunner(lambda w, p, a: good(), credits=1.5)
    ctx = make_ctx(tmp_path, None, budget=budget, runner=runner)
    first = run_job(GENOMES[0], task, 0, ctx)
    assert first.credits == 1.5
    assert budget.credits == 1.5
    with pytest.raises(BudgetExceeded):
        run_job(GENOMES[1], task, 0, ctx)
    assert len(runner.calls) == 1

    cfg = EvalConfig(workers=1, repeats=1, max_retries=0, backoff_s=0.0, racing=False)
    with pytest.raises(BudgetExceeded):
        evaluate(GENOMES[2:4], [task], cfg, ctx=ctx)
    assert len(runner.calls) == 1


def test_truncated_last_cache_line_is_skipped(tmp_path, task):
    ctx = make_ctx(tmp_path, lambda w, p, a: good())
    res = run_job(GENOMES[0], task, 0, ctx)
    cache_path = tmp_path / "cache.jsonl"
    with cache_path.open("a", encoding="utf-8") as fh:
        fh.write('{"key": {"genome_id": "abc", "task_')  # interrupted write, no newline
    reloaded = JsonlCache(cache_path)
    assert len(reloaded) == 1
    assert reloaded.get(res.key) == res
