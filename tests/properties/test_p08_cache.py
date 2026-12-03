"""Property 8: Cache prevents re-execution.
**Validates: Requirements 11.4, 11.5, 12.1, 12.2, 12.3, 12.4, 12.5**
"""
from __future__ import annotations

import tempfile
from dataclasses import replace
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from evosteer.config import EvalConfig, default_evaluated_agent
from evosteer.evaluate import BudgetGuard, EvalContext, JobKey, JsonlCache, evaluate, run_job
from evosteer.genome import Genome, Rule, RulePool
from evosteer.runner import FakeOutcome, FakeRunner
from evosteer.sandbox import LocalSandbox
from evosteer.scorer import Status
from evosteer.tasks import load_task
from evosteer.util import read_jsonl

TASK_DIR = Path(__file__).resolve().parents[2] / "tasks" / "fizzbuzz-cli"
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
SETTINGS = settings(max_examples=25, deadline=None, suppress_health_check=list(HealthCheck))


def _bad_marker(workdir: Path) -> set[str]:
    """Rule texts present in the rendered steering file(s) of the workspace."""
    text = ""
    for p in Path(workdir).rglob("*.md"):
        try:
            text += p.read_text(encoding="utf-8")
        except OSError:
            pass
    return {f"Rule number {i}" for i in range(4) if f"Rule number {i}" in text}


def _make(root: Path, bad: set[int]):
    def script(workdir, prompt, agent):
        present = _bad_marker(workdir)
        if any(f"Rule number {i}" in present for i in bad):
            return FakeOutcome.exit(1, stderr="boom")
        return FakeOutcome.write_files({"fizzbuzz/core.py": CORE, "fizzbuzz/cli.py": CLI})

    (root / "sb").mkdir()
    runner = FakeRunner(script)
    budget = BudgetGuard(10_000)
    cache = JsonlCache(root / "cache.jsonl")
    ctx = EvalContext(
        pool=POOL,
        sandbox=LocalSandbox(temp_root=root / "sb"),
        runner=runner,
        cache=cache,
        budget=budget,
        gen_dir=root / "gen",
        evaluated_agent=default_evaluated_agent(),
        max_retries=0,
        backoff_s=0.0,
        sleep=lambda _s: None,
    )
    return ctx, runner, budget


@SETTINGS
@given(
    idx=st.lists(st.integers(0, 3), min_size=1, max_size=5),  # may contain duplicate genomes
    repeats=st.integers(1, 2),
    workers=st.integers(1, 3),
    bad=st.sets(st.integers(0, 2), max_size=3),  # genome 3 is always good
)
def test_second_evaluation_only_reruns_uncached_failures(idx, repeats, workers, bad):
    task = load_task(TASK_DIR)
    idx = [*idx, 3]  # a good genome keeps the round from aborting on all-harness-error
    pop = [GENOMES[i] for i in idx]
    distinct = sorted(set(idx))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ctx, runner, budget = _make(root, bad)
        cfg = EvalConfig(workers=workers, repeats=repeats, max_retries=0, backoff_s=0.0, racing=False)

        first = evaluate(pop, [task], cfg, ctx=ctx)
        # No (genome, task, repeat) triple runs twice, even with duplicate genomes.
        assert len(runner.calls) == len(distinct) * repeats
        assert budget.used == len(runner.calls)

        # The cache holds OK results only.
        entries = [JobResult_status(o) for o in read_jsonl(root / "cache.jsonl")]
        assert all(s == Status.OK.value for s in entries)
        good = [i for i in distinct if i not in bad]
        assert len(entries) == len(good) * repeats

        calls_before, used_before = len(runner.calls), budget.used
        second = evaluate(pop, [task], cfg, ctx=ctx)
        # Only harness-error jobs (never cached) run again.
        n_bad = len([i for i in distinct if i in bad])
        assert len(runner.calls) - calls_before == n_bad * repeats
        assert budget.used - used_before == n_bad * repeats
        assert second == first
        if not n_bad:
            assert len(runner.calls) == calls_before and budget.used == used_before


def JobResult_status(obj) -> str:
    return obj["status"]


@SETTINGS
@given(repeat=st.integers(0, 2), idx=st.integers(0, 3))
def test_run_job_cache_hit_makes_no_runner_call_and_matches(repeat, idx):
    task = load_task(TASK_DIR)
    with tempfile.TemporaryDirectory() as tmp:
        ctx, runner, budget = _make(Path(tmp), set())
        a = run_job(GENOMES[idx], task, repeat, ctx)
        assert a.status == Status.OK
        n, used = len(runner.calls), budget.used
        b = run_job(GENOMES[idx], task, repeat, ctx)
        assert len(runner.calls) == n and budget.used == used
        assert b == a


@SETTINGS
@given(
    gid=st.text("abc", min_size=1, max_size=4),
    repeat=st.integers(0, 5),
    other=st.text("xyz", min_size=1, max_size=4),
)
def test_every_key_component_changes_digest(gid, repeat, other):
    base = JobKey(gid, "t", "hash", repeat, "fp")
    variants = [
        replace(base, genome_id=gid + other),
        replace(base, task_hash="hash" + other),
        replace(base, repeat=repeat + 1),
        replace(base, runner_fp="fp" + other),
    ]
    digests = {v.digest() for v in variants}
    assert base.digest() not in digests
    assert len(digests) == len(variants)
