"""IMP-07: exclusive per-experiment run.lock and STOP_REQUESTED handling."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

from evosteer import run_lock, service
from evosteer.dashboard.process_launcher import OsProcessLauncher
from evosteer.dashboard.run_controller import RunController
from evosteer.runner import FakeOutcome, FakeRunner

ROOT = Path(__file__).resolve().parents[1]


def _make_experiment(tmp_path: Path, name: str = "lk", slow_s: float = 0.0) -> Path:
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


def _slow(delay: float) -> service.RunnerFactories:
    r = FakeRunner(lambda w, p, a: FakeOutcome(stdout="ok\n"), delay_s=delay)
    return service.RunnerFactories(dry=lambda: r)


def _snapshot(root: Path) -> dict[str, tuple[int, int]]:
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def foreign():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        yield proc
    finally:
        proc.kill()
        proc.wait()


def _write_lock(exp_dir: Path, pid: int) -> None:
    created = OsProcessLauncher().creation_time(pid)
    started = run_lock._now_iso(created if created is not None else time.time())
    (exp_dir / "run.lock").write_text(json.dumps({"pid": pid, "started_at": started}),
                                      encoding="utf-8")


@pytest.mark.parametrize("fn", ["run", "resume", "heldout"])
def test_live_foreign_lock_rejects_without_touching_files(tmp_path, foreign, fn):
    runs = _make_experiment(tmp_path)
    exp_dir = runs / "lk"
    _write_lock(exp_dir, foreign.pid)
    before = _snapshot(exp_dir)
    if fn == "run":
        res = service.run_experiment("lk", dry_run=True, runs_dir=runs)
    elif fn == "resume":
        res = service.resume_experiment("lk", dry_run=True, runs_dir=runs)
    else:
        res = service.eval_heldout("lk", dry_run=True, runs_dir=runs)
    assert not res.ok and res.exit_code == 1
    assert str(foreign.pid) in res.message
    assert _snapshot(exp_dir) == before


def test_stale_lock_is_replaced_and_run_succeeds(tmp_path):
    runs = _make_experiment(tmp_path)
    exp_dir = runs / "lk"
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    _write_lock(exp_dir, dead.pid)
    res = service.run_experiment("lk", dry_run=True, runs_dir=runs)
    assert res.ok and res.data["generations_completed"] == 2, res.message
    assert not (exp_dir / "run.lock").exists()


def test_pid_reuse_start_time_mismatch_is_stale(tmp_path, foreign):
    runs = _make_experiment(tmp_path)
    exp_dir = runs / "lk"
    if OsProcessLauncher().creation_time(foreign.pid) is None:
        pytest.skip("process creation time unavailable on this platform")
    (exp_dir / "run.lock").write_text(
        json.dumps({"pid": foreign.pid, "started_at": "2001-01-01T00:00:00+00:00"}), encoding="utf-8")
    res = service.run_experiment("lk", dry_run=True, runs_dir=runs)
    assert res.ok, res.message


def test_unparseable_lock_rejects(tmp_path):
    runs = _make_experiment(tmp_path)
    (runs / "lk" / "run.lock").write_text("garbage", encoding="utf-8")
    res = service.run_experiment("lk", dry_run=True, runs_dir=runs)
    assert not res.ok and "cannot be parsed" in res.message


def test_second_thread_same_process_is_rejected(tmp_path):
    runs = _make_experiment(tmp_path)
    results: dict[str, service.ServiceResult] = {}

    def first():
        results["a"] = service.run_experiment(
            "lk", dry_run=True, runs_dir=runs, runner_factory=_slow(1.0),
            on_generation=lambda e: None, should_cancel=lambda: False)

    t = threading.Thread(target=first)
    t.start()
    deadline = time.monotonic() + 10
    while not (runs / "lk" / "run.lock").exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    second = service.run_experiment("lk", dry_run=True, runs_dir=runs)
    assert not second.ok and second.exit_code == 1
    t.join(60)
    assert results["a"].ok and results["a"].data["generations_completed"] == 2
    assert not (runs / "lk" / "run.lock").exists()


def test_stop_requested_cancels_run_and_is_removed(tmp_path):
    runs = _make_experiment(tmp_path)
    exp_dir = runs / "lk"

    def stopper():
        deadline = time.monotonic() + 10
        while not (exp_dir / "run.lock").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(1.0)
        (exp_dir / "STOP_REQUESTED").write_text("", encoding="utf-8")

    threading.Thread(target=stopper, daemon=True).start()
    t0 = time.monotonic()
    res = service.run_experiment("lk", dry_run=True, runs_dir=runs, runner_factory=_slow(5.0))
    assert time.monotonic() - t0 < 10
    assert res.ok and res.data["cancelled"] is True
    assert not (exp_dir / "STOP_REQUESTED").exists()
    assert not (exp_dir / "run.lock").exists()


def test_leftover_stop_file_from_before_the_run_is_ignored(tmp_path):
    runs = _make_experiment(tmp_path)
    (runs / "lk" / "STOP_REQUESTED").write_text("", encoding="utf-8")
    res = service.run_experiment("lk", dry_run=True, runs_dir=runs)
    assert res.ok and res.data["cancelled"] is False


def test_dashboard_lock_state_is_live_during_run_and_absent_after(tmp_path):
    runs = _make_experiment(tmp_path)
    exp_dir = runs / "lk"
    ctl = RunController(runs_dir=runs, process_launcher=OsProcessLauncher(), python=sys.executable,
                        max_concurrent_runs=2, stop_timeout_s=5, clock=time.time)
    seen: list[tuple[str, object]] = []

    def probe(event):
        seen.append(ctl._lock_info(exp_dir))

    assert ctl._lock_info(exp_dir)[0] == "absent"
    res = service.run_experiment("lk", dry_run=True, runs_dir=runs, on_generation=probe)
    assert res.ok
    assert seen and all(state == "live" for state, _ in seen)
    lock = seen[0][1]
    assert lock.pid == os.getpid()
    assert ctl._lock_info(exp_dir)[0] == "absent"


def test_lock_released_after_failures(tmp_path):
    runs = _make_experiment(tmp_path)
    exp_dir = runs / "lk"
    res = service.run_experiment(
        "lk", dry_run=False, runs_dir=runs, kiro_cli_check=lambda b: "kiro-cli missing")
    assert not res.ok
    assert not (exp_dir / "run.lock").exists()
    res = service.resume_experiment("lk", dry_run=True, max_runs=0, runs_dir=runs)
    assert not (exp_dir / "run.lock").exists()
    res = service.eval_heldout("lk", dry_run=True, repeats=0, runs_dir=runs)
    assert not res.ok
    assert not (exp_dir / "run.lock").exists()
    # and the experiment is still runnable
    assert service.run_experiment("lk", dry_run=True, runs_dir=runs).ok


def test_release_does_not_delete_foreign_lock(tmp_path):
    lock = run_lock.acquire(tmp_path)
    (tmp_path / "run.lock").write_text(json.dumps({"pid": 1, "started_at": "", "token": "x"}))
    lock.release()
    assert (tmp_path / "run.lock").exists()
