"""Opt-in feasibility check (`pytest -m kiro`): does hand-written steering beat the baseline?

Skipped by tests/conftest.py when KIRO_API_KEY is unset, so no real call is made without
a key. Evaluates the Baseline_Genome and the Hand_Written_Genome from experiment.yaml on
every train task, 3 repeats each, in a simple sequential loop, and prints per-task and
overall mean +/- std. The hand-written genome must beat the baseline by more than the
run-to-run spread (the larger of the two overall stds).

Validates: Requirements 1.8, 1.9, 2.1, 9.5
"""

from __future__ import annotations

import os
import statistics
from pathlib import Path

import pytest

from evosteer.config import build_hand_written_genome, load_config
from evosteer.genome import baseline_genome, load_pool, render_steering
from evosteer.runner import KiroRunner, build_env, classify_run
from evosteer.sandbox import LocalSandbox
from evosteer.scorer import Status, score_workspace
from evosteer.tasks import load_tasks

pytestmark = pytest.mark.kiro

ROOT = Path(__file__).resolve().parents[2]
REPEATS = 3


def _mean_std(xs: list[float]) -> tuple[float, float]:
    if not xs:
        return 0.0, 0.0
    return statistics.fmean(xs), (statistics.stdev(xs) if len(xs) > 1 else 0.0)


def _evaluate(genome, cfg, pool, tasks, runner, sandbox, tmp_path) -> dict[str, list[float]]:
    """Sequentially run each train task REPEATS times; failed runs score 0.0."""
    steering = render_steering(genome, pool)
    scores: dict[str, list[float]] = {t.id: [] for t in tasks}
    for task in tasks:
        for _ in range(REPEATS):
            ws = sandbox.create(task, steering, cfg.evaluated_agent)
            try:
                env = sandbox.env(ws, build_env(cfg.runner.env_passthrough, os.environ))
                result = runner.run(
                    ws.root,
                    task.prompt,
                    agent=cfg.evaluated_agent["name"],
                    timeout=task.timeout_s,
                    env=env,
                    prefix=sandbox.command_prefix(ws),
                )
                value = 0.0
                if classify_run(result).ok:
                    sandbox.install_hidden_tests(ws, task)
                    s = score_workspace(ws, task, sandbox)
                    if s.status is Status.OK:
                        value = float(s.score)
                scores[task.id].append(value)
            finally:
                sandbox.cleanup(ws)
    return scores


def test_hand_written_beats_baseline_beyond_run_spread(tmp_path, capsys):
    cfg = load_config(ROOT / "experiment.yaml")
    pool = load_pool(cfg.pool_path, cfg.limits)
    hand = build_hand_written_genome(cfg, pool)
    base = baseline_genome()
    tasks = load_tasks(cfg.tasks_dir, "train")
    assert tasks, "no train tasks found"

    runner = KiroRunner(cfg.runner)
    sandbox = LocalSandbox(cfg.isolation, temp_root=tmp_path / "ws")

    results = {
        name: _evaluate(g, cfg, pool, tasks, runner, sandbox, tmp_path)
        for name, g in (("baseline", base), ("hand_written", hand))
    }

    overall = {}
    with capsys.disabled():
        print(f"\n[feasibility] fingerprint={runner.fingerprint} repeats={REPEATS} tasks={len(tasks)}")
        for name, per_task in results.items():
            for tid, xs in per_task.items():
                m, s = _mean_std(xs)
                print(f"[feasibility] {name:13s} {tid}: {m:.3f} +/- {s:.3f}  runs={xs}")
            flat = [x for xs in per_task.values() for x in xs]
            overall[name] = _mean_std(flat)
            print(f"[feasibility] {name:13s} OVERALL: {overall[name][0]:.3f} +/- {overall[name][1]:.3f}")
        (b_m, b_s), (h_m, h_s) = overall["baseline"], overall["hand_written"]
        spread = max(b_s, h_s)
        diff = h_m - b_m
        verdict = "PASS" if diff > spread else "FAIL"
        print(f"[feasibility] hand-baseline={diff:+.3f} run-to-run spread={spread:.3f} -> {verdict}")

    assert diff > spread, (
        f"hand-written ({h_m:.3f}) does not beat baseline ({b_m:.3f}) by more than "
        f"run-to-run spread ({spread:.3f}); the evolution experiment may not be feasible"
    )
