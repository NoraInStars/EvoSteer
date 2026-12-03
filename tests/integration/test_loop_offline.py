"""Offline end-to-end loop: sandbox + FakeRunner + hidden tests + scorer."""

from __future__ import annotations

from pathlib import Path

from evosteer.runner import FakeOutcome, FakeRunner
from evosteer.sandbox import LocalSandbox
from evosteer.scorer import Status, score_workspace
from evosteer.tasks import load_task

TASK_DIR = Path(__file__).resolve().parents[2] / "tasks" / "fizzbuzz-cli"

CORE = '''"""Core FizzBuzz logic."""


def fizzbuzz(n: int) -> str:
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

CLI = '''"""Command-line interface."""

import sys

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


def test_offline_loop_scores_perfect_and_hides_tests(tmp_path):
    task = load_task(TASK_DIR)
    sandbox = LocalSandbox(temp_root=tmp_path)
    ws = sandbox.create(task, "---\ninclusion: always\n---\n", {"name": "evaluated", "tools": ["*"]})
    try:
        runner = FakeRunner(
            lambda wd, prompt, agent: FakeOutcome.write_files(
                {"fizzbuzz/core.py": CORE, "fizzbuzz/cli.py": CLI}
            )
        )
        result = runner.run(
            ws.root,
            task.prompt,
            agent="evaluated",
            timeout=task.timeout_s,
            env=sandbox.env(ws, {}),
            prefix=sandbox.command_prefix(ws),
        )
        assert result.code == 0

        # Hidden tests are absent while the agent works.
        (call,) = runner.calls
        assert call.prompt == task.prompt
        assert not any(p == "tests" or p.startswith("tests/") for p in call.listing)
        hidden = {p.name for p in task.tests_dir.rglob("*") if p.is_file()}
        assert not hidden & {Path(p).name for p in call.listing}

        sandbox.install_hidden_tests(ws, task)
        score = score_workspace(ws, task, sandbox)
        assert score.status is Status.OK, score.reason
        assert score.score == 1.0
        assert score.failed == 0
    finally:
        sandbox.cleanup(ws)

    assert not ws.root.exists()
    if ws.home is not None:
        assert not ws.home.exists()
