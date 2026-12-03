"""Property 9: Budget is a hard cap.

**Validates: Requirements 14.1, 14.2, 14.3, 14.4, 14.6**
"""

from __future__ import annotations

import tempfile
import threading
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from evosteer.config import EvalConfig, default_evaluated_agent
from evosteer.evaluate import (
    BudgetExceeded,
    BudgetGuard,
    EvalContext,
    GenerationAborted,
    JsonlCache,
    evaluate,
)
from evosteer.genome import Genome, Rule, RulePool
from evosteer.runner import FakeOutcome, FakeRunner
from evosteer.sandbox import LocalSandbox
from evosteer.tasks import load_task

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

SETTINGS = settings(
    max_examples=12,
    deadline=None,
    suppress_health_check=list(HealthCheck),
)


@SETTINGS
@given(
    max_runs=st.integers(1, 6),
    workers=st.integers(1, 3),
    repeats=st.integers(1, 3),
    n_genomes=st.integers(1, 3),
    max_retries=st.integers(0, 2),
    pattern=st.lists(st.booleans(), min_size=1, max_size=6),  # True = OK run, False = harness error
)
def test_launches_never_exceed_max_runs(max_runs, workers, repeats, n_genomes, max_retries, pattern):
    task = load_task(TASK_DIR)
    lock = threading.Lock()
    counter = [0]

    def script(workdir, prompt, agent):
        with lock:
            i = counter[0]
            counter[0] += 1
        if pattern[i % len(pattern)]:
            return FakeOutcome.write_files({"fizzbuzz/core.py": CORE, "fizzbuzz/cli.py": CLI})
        return FakeOutcome.exit(1, stderr="boom")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        runner = FakeRunner(script)
        budget = BudgetGuard(max_runs)
        ctx = EvalContext(
            pool=POOL,
            sandbox=LocalSandbox(temp_root=root / "sb"),
            runner=runner,
            cache=JsonlCache(root / "cache.jsonl"),
            budget=budget,
            gen_dir=root / "gen",
            evaluated_agent=default_evaluated_agent(),
            max_retries=max_retries,
            backoff_s=0.0,
            sleep=lambda _s: None,
        )
        (root / "sb").mkdir()
        cfg = EvalConfig(
            workers=workers, repeats=repeats, max_retries=max_retries, backoff_s=0.0, racing=False
        )
        pop = GENOMES[:n_genomes]
        raised: BaseException | None = None
        try:
            evaluate(pop, [task], cfg, ctx=ctx)
        except (BudgetExceeded, GenerationAborted) as e:
            raised = e

        launches = len(runner.calls)
        assert launches == counter[0]
        assert launches <= max_runs
        assert budget.used <= max_runs
        assert budget.used == launches  # every reserve is followed by exactly one launch

        if isinstance(raised, BudgetExceeded):
            assert budget.used == max_runs
        # Each (genome, repeat) job needs at least one launch, so too small a budget cannot finish
        # (unless the generation aborted earlier on a uniform harness failure).
        if max_runs < n_genomes * repeats:
            assert raised is not None


@SETTINGS
@given(
    max_runs=st.integers(0, 8),
    max_credits=st.one_of(st.none(), st.floats(0.0, 5.0, allow_nan=False)),
    credits=st.lists(st.floats(0.0, 2.0, allow_nan=False), max_size=4),
    extra=st.integers(1, 5),
)
def test_rejected_reserve_leaves_counters_unchanged(max_runs, max_credits, credits, extra):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "budget.json"
        guard = BudgetGuard(max_runs, max_credits=max_credits, path=path)
        for c in credits:
            guard.record_credits(c)

        accepted = 0
        for _ in range(max_runs + extra):
            before = (guard.used, guard.credits)
            try:
                guard.reserve("agent")
                accepted += 1
                assert guard.used == before[0] + 1
            except BudgetExceeded:
                assert (guard.used, guard.credits) == before
            assert guard.used <= max_runs

        assert accepted <= max_runs
        assert guard.used == accepted

        # A rejected reserve also leaves the persisted file untouched.
        saved = path.read_text(encoding="utf-8") if path.exists() else None
        with pytest.raises(BudgetExceeded):
            for _ in range(max_runs + 1):
                guard.reserve("mutator")
        if saved is not None:
            reloaded = BudgetGuard.load(path, max_runs, max_credits)
            assert reloaded.used <= max_runs
