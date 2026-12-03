"""IMP-05: cancellation takes effect inside a generation, not only between generations."""
from __future__ import annotations
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

from evosteer import service
from evosteer.evaluate import Cancelled
from evosteer.jobs import CANCELLED, TERMINAL_STATES, JobManager
from evosteer.runner import (
    FakeOutcome, FakeRunner, KiroRunner, RunnerConfig, _wait_process, call_runner,
)

ROOT = Path(__file__).resolve().parents[1]
SLOW_S = 5.0


def _slow_runner() -> FakeRunner:
    return FakeRunner(lambda w, p, a: FakeOutcome(stdout="ok\n"), delay_s=SLOW_S)


def _make_experiment(tmp_path: Path, name: str = "cx") -> Path:
    raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
    raw.update(name=name, tasks_dir=str(ROOT / "tasks"), pool_path=str(ROOT / "rules.yaml"),
               population_size=2, elite_k=1, generations=2, p_llm=0)
    raw["eval"] = {"workers": 2, "max_retries": 0, "backoff_s": 0, "racing": False}
    cfg = tmp_path / "experiment.yaml"
    cfg.write_text(yaml.safe_dump(raw), encoding="utf-8")
    runs = tmp_path / "runs"
    res = service.init_experiment(name, cfg, runs)
    assert res.ok, res.message
    return runs


def _flip_after(seconds: float):
    t0 = time.monotonic()
    return lambda: time.monotonic() - t0 >= seconds


def test_cancel_during_generation_zero_returns_fast_and_resume_completes(tmp_path):
    runs = _make_experiment(tmp_path)
    slow = _slow_runner()
    factories = service.RunnerFactories(dry=lambda: slow)
    t0 = time.monotonic()
    res = service.run_experiment("cx", dry_run=True, runs_dir=runs, should_cancel=_flip_after(1.0),
                                 runner_factory=factories)
    elapsed = time.monotonic() - t0
    assert elapsed < 10, elapsed
    assert res.ok and res.data["cancelled"] is True
    assert res.data["generations_completed"] == 0
    gen0 = runs / "cx" / "gen_000"
    assert not (gen0 / service.COMPLETE_MARKER).exists()
    assert not (gen0 / "generation.json").exists()
    assert slow.kills > 0  # running fake "processes" were told to stop
    assert (runs / "cx" / "budget.json").is_file()

    resumed = service.resume_experiment("cx", dry_run=True, runs_dir=runs)
    assert resumed.ok and resumed.data["cancelled"] is False
    assert (gen0 / service.COMPLETE_MARKER).exists()
    assert (runs / "cx" / "gen_001" / service.COMPLETE_MARKER).exists()


def test_cancelled_runs_are_not_cached_or_logged_as_results(tmp_path):
    runs = _make_experiment(tmp_path)
    slow = _slow_runner()
    service.run_experiment("cx", dry_run=True, runs_dir=runs, should_cancel=_flip_after(0.5),
                           runner_factory=service.RunnerFactories(dry=lambda: slow))
    cache = runs / "cx" / "cache.jsonl"
    assert not cache.exists() or cache.read_text(encoding="utf-8").strip() == ""
    results = runs / "cx" / "gen_000" / "results.jsonl"
    assert not results.exists() or results.read_text(encoding="utf-8").strip() == ""


def test_cancel_before_start_runs_nothing(tmp_path):
    runs = _make_experiment(tmp_path)
    slow = _slow_runner()
    res = service.run_experiment("cx", dry_run=True, runs_dir=runs, should_cancel=lambda: True,
                                 runner_factory=service.RunnerFactories(dry=lambda: slow))
    assert res.ok and res.data["cancelled"] is True
    assert slow.calls == []


def test_job_manager_cancel_moves_job_to_cancelled(tmp_path):
    runs = _make_experiment(tmp_path)
    slow = _slow_runner()
    factories = service.RunnerFactories(dry=lambda: slow)
    mgr = JobManager()

    def target(should_cancel):
        return service.run_experiment("cx", dry_run=True, runs_dir=runs,
                                      should_cancel=should_cancel, runner_factory=factories)

    job_id = mgr.start("cx", "run", target, runs)
    deadline = time.monotonic() + 10
    while not slow.calls and slow.kills == 0 and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.5)  # let workers be inside a run
    t0 = time.monotonic()
    assert mgr.cancel(job_id) is True
    mgr.join(job_id, timeout=10)
    assert time.monotonic() - t0 < 10
    rec = mgr.status(job_id)
    assert rec is not None and rec.state == CANCELLED
    assert slow.kills > 0


def test_cancel_interrupts_retry_backoff(tmp_path):
    """A long throttle backoff does not delay cancellation."""
    from evosteer import evaluate as ev

    flag = threading.Event()
    ctx = ev.EvalContext.__new__(ev.EvalContext)
    ctx.cancel = flag.is_set
    ctx.sleep = time.sleep  # the default: interruptible
    threading.Timer(0.3, flag.set).start()
    t0 = time.monotonic()
    ctx.wait(30)
    assert time.monotonic() - t0 < 3


def test_injected_sleep_still_receives_backoff_waits():
    from evosteer import evaluate as ev

    waits: list[float] = []
    ctx = ev.EvalContext.__new__(ev.EvalContext)
    ctx.cancel = lambda: False
    ctx.sleep = waits.append
    ctx.wait(12.5)
    assert waits == [12.5]


def test_call_runner_passes_cancel_only_when_accepted():
    class Old:
        def run(self, workdir, prompt, *, agent, timeout, env, prefix=()):
            return "old"

    class New:
        def run(self, workdir, prompt, *, agent, timeout, env, prefix=(), cancel=None):
            return cancel

    kw = dict(agent="a", timeout=1, env={})
    sentinel = lambda: False  # noqa: E731
    assert call_runner(Old(), Path("."), "p", cancel=sentinel, **kw) == "old"
    assert call_runner(New(), Path("."), "p", cancel=sentinel, **kw) is sentinel


def _sleeper() -> "subprocess.Popen":
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)


def test_wait_process_kills_real_child_on_cancel():
    proc = _sleeper()
    flag = threading.Event()
    threading.Timer(0.5, flag.set).start()
    t0 = time.monotonic()
    try:
        out, err, timed_out, cancelled = _wait_process(proc, 60, flag.is_set)
        assert time.monotonic() - t0 < 3
        assert cancelled and not timed_out
        assert proc.poll() is not None  # child is gone
    finally:
        if proc.poll() is None:
            proc.kill()


def test_wait_process_still_times_out_without_cancel():
    proc = _sleeper()
    try:
        t0 = time.monotonic()
        _out, _err, timed_out, cancelled = _wait_process(proc, 1, None)
        assert timed_out and not cancelled
        assert time.monotonic() - t0 < 5
        assert proc.poll() is not None
    finally:
        if proc.poll() is None:
            proc.kill()


def test_kiro_runner_run_returns_cancelled_result(tmp_path, monkeypatch):
    """KiroRunner.run with a real child: binary is the Python interpreter, args make it sleep."""
    monkeypatch.setattr(KiroRunner, "_capture_version", lambda self: "test")
    cfg = RunnerConfig(
        binary=sys.executable, trust_flags=(), engine_flag="-c", agent_flag="-X", extra_args=(),
    )
    # build_command yields: python chat -c --no-interactive -X agent <prompt>; use a wrapper
    # prefix that replaces it with a sleeper instead.
    runner = KiroRunner(cfg)
    flag = threading.Event()
    threading.Timer(0.5, flag.set).start()
    t0 = time.monotonic()
    res = runner.run(tmp_path, "x", agent="a", timeout=60, env={},
                     prefix=[sys.executable, "-c", "import time; time.sleep(60)"], cancel=flag.is_set)
    assert time.monotonic() - t0 < 3
    assert res.cancelled and res.code is None and not res.timed_out


def test_cancelled_is_exported():
    assert issubclass(Cancelled, RuntimeError)
    assert CANCELLED in TERMINAL_STATES
