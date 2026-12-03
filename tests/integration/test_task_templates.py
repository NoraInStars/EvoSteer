"""Every task's untouched repo_template (the "stub") must not pass, and the hidden tests must
collect exactly task.yaml's expected_tests. IMP-01 needs this when adding tasks."""
from __future__ import annotations

from pathlib import Path

import pytest

from evosteer.sandbox import LocalSandbox
from evosteer.scorer import Status, score_workspace
from evosteer.tasks import load_task

ROOT = Path(__file__).resolve().parents[2]
TASK_DIRS = sorted(
    p for base in (ROOT / "tasks", ROOT / "demo" / "live-tasks") if base.is_dir()
    for p in base.iterdir() if (p / "task.yaml").is_file()
)


def test_task_dirs_found():
    assert len(TASK_DIRS) >= 7


@pytest.mark.parametrize("task_dir", TASK_DIRS, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_stub_template_does_not_pass(task_dir, tmp_path):
    task = load_task(task_dir)
    sandbox = LocalSandbox(temp_root=tmp_path)
    ws = sandbox.create(task, "---\ninclusion: always\n---\n", {"name": "evaluated", "tools": ["*"]})
    try:
        sandbox.install_hidden_tests(ws, task)
        result = score_workspace(ws, task, sandbox)
    finally:
        sandbox.cleanup(ws)
    assert result.status is Status.OK, result.reason
    assert result.score is not None and result.score < 1.0, "stub template already scores 1.0"
    assert result.score == 0.0, f"stub template scores {result.score} (passed {result.passed})"
    if task.expected_tests is not None:
        collected = result.passed + result.failed + result.skipped
        assert collected == task.expected_tests, (
            f"hidden tests collect {collected}, task.yaml expected_tests is {task.expected_tests}"
        )
