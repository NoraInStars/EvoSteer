"""IMP-13: the live path (KiroRunner + login probe + sandbox) against a fake kiro-cli. Offline."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fakes"))
from wrapper import make_fake_kiro  # noqa: E402

from evosteer import service  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
LIVE_TASKS = ROOT / "demo" / "live-tasks"
RULES = ROOT / "rules.yaml"
pytestmark = pytest.mark.skipif(sys.platform != "win32" and shutil.which("python3") is None,
                                reason="needs a launchable script")


class Env:
    """One experiment wired to a fake kiro-cli."""

    def __init__(self, tmp: Path, monkeypatch, *, mode="solve", task_timeout=None,
                 logged_out=False, budget=6, max_retries=1):
        self.tmp = tmp
        self.log = tmp / "fake.jsonl"
        self.runs = tmp / "runs"
        self.real_home = tmp / "real-home"
        auth_dir = self.real_home / "AppData" / "Local" / "kiro-cli"
        auth_dir.mkdir(parents=True)
        (auth_dir / "data.sqlite3").write_bytes(b"fake-session")
        (auth_dir / "other-cache.bin").write_bytes(b"must not be copied")
        monkeypatch.setenv("USERPROFILE", str(self.real_home))
        monkeypatch.setenv("HOME", str(self.real_home))
        monkeypatch.delenv("KIRO_API_KEY", raising=False)
        self.binary = make_fake_kiro(tmp / "bin", mode=mode, log=self.log,
                                     state=tmp / "state", logged_out=logged_out)
        tasks = tmp / "tasks"
        shutil.copytree(LIVE_TASKS, tasks)
        if task_timeout is not None:
            tyaml = tasks / "fizzbuzz-cli" / "task.yaml"
            data = yaml.safe_load(tyaml.read_text(encoding="utf-8"))
            data["timeout_s"] = task_timeout
            tyaml.write_text(yaml.safe_dump(data), encoding="utf-8")
        cfg = yaml.safe_load((ROOT / "demo" / "live.yaml").read_text(encoding="utf-8"))
        cfg.update(name="fake-live", tasks_dir=str(tasks), pool_path=str(RULES),
                   population_size=2, elite_k=1, generations=1, p_llm=0.0,
                   budget_max_runs=budget)
        cfg["eval"].update(max_retries=max_retries, backoff_s=0.0, workers=2)
        cfg["runner"].update(binary=str(self.binary), auth="login")
        cfg["isolation"].update(isolate_home=True)
        self.cfg_path = tmp / "exp.yaml"
        self.cfg_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
        res = service.init_experiment("exp", self.cfg_path, self.runs)
        assert res.ok, res.message
        self.exp_dir = self.runs / "exp"

    def run(self):
        return service.run_experiment("exp", runs_dir=self.runs)

    def records(self, sub=None):
        if not self.log.exists():
            return []
        recs = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines() if line]
        return [r for r in recs if sub is None or r["subcommand"] == sub]

    def budget_used(self):
        return json.loads((self.exp_dir / "budget.json").read_text(encoding="utf-8"))["used"]

    def scores(self):
        gen = json.loads((self.exp_dir / "gen_000" / "generation.json").read_text(encoding="utf-8"))
        return [f["mean"] for f in gen["fitness"].values()]


@pytest.fixture
def make_env(tmp_path, monkeypatch):
    def factory(**kw):
        return Env(tmp_path, monkeypatch, **kw)
    return factory


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True,
                             text=True, stdin=subprocess.DEVNULL).stdout
        return str(pid) in out
    try:
        import os
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def test_success_scores_one_and_uses_two_runs(make_env):
    env = make_env(mode="solve")
    res = env.run()
    assert res.ok, res.message
    assert env.scores() == [1.0, 1.0]
    assert env.budget_used() == 2
    chats = env.records("chat")
    assert len(chats) == 2
    for r in chats:
        assert r["problems"] == []
        assert r["has_agent_file"]  # steering/agent json installed before launch
        a = r["argv"]
        assert a[:4] == ["chat", "--v3", "--no-interactive", "--trust-all-tools"]
        assert a[a.index("--agent") + 1] == "evaluated"


def test_stub_agent_scores_below_one(make_env):
    env = make_env(mode="stub")
    res = env.run()
    assert res.ok, res.message
    assert all(s < 1.0 for s in env.scores())
    assert env.budget_used() == 2


def test_timeout_kills_process_tree_and_aborts(make_env):
    env = make_env(mode="timeout", task_timeout=3, max_retries=2)
    start = time.monotonic()
    res = env.run()
    elapsed = time.monotonic() - start
    assert elapsed < 20
    # Every job timed out with the same harness reason: the generation aborts (exit 1).
    assert not res.ok and res.exit_code == 1, (res.exit_code, res.message)
    assert "agent_timeout" in res.message
    chats = env.records("chat")
    assert len(chats) == 2  # timeouts are not retried
    grandchildren = [r["grandchild_pid"] for r in env.records("chat-grandchild")]
    # A fake that is killed right after start can die before it logs its grandchild (seen
    # occasionally under load), so require at least one rather than exactly two.
    assert 1 <= len(grandchildren) <= 2
    deadline = time.monotonic() + 5
    pids = [r["pid"] for r in chats] + grandchildren
    while time.monotonic() < deadline and any(_alive(p) for p in pids):
        time.sleep(0.2)
    assert not [p for p in pids if _alive(p)], "child processes survived the timeout"
    assert not (env.exp_dir / "gen_000" / "_COMPLETE").exists()


def test_throttled_then_solved(make_env):
    env = make_env(mode="throttle_then_solve", max_retries=2)
    res = env.run()
    assert res.ok, res.message
    assert env.scores() == [1.0, 1.0]
    assert len(env.records("chat")) == 3
    assert env.budget_used() == 3


def test_auth_failure_tells_user_to_log_in(make_env):
    env = make_env(mode="auth", max_retries=2)
    res = env.run()
    assert not res.ok and res.exit_code == 1
    assert "kiro-cli login" in res.message
    assert len(env.records("chat")) == 2  # auth failures are not retried
    assert not (env.exp_dir / "gen_000" / "_COMPLETE").exists()


def test_budget_exhaustion_exits_2(make_env):
    env = make_env(mode="solve", budget=1)
    res = env.run()
    assert not res.ok and res.exit_code == 2
    assert "budget" in res.message.lower()
    assert len(env.records("chat")) == 1
    assert env.budget_used() == 1
    assert not (env.exp_dir / "gen_000" / "_COMPLETE").exists()


def test_home_isolation_and_api_key_absent(make_env, monkeypatch):
    env = make_env(mode="solve")
    monkeypatch.setenv("KIRO_API_KEY", "ksk-should-not-leak")
    res = env.run()
    assert res.ok, res.message
    real = str(env.real_home)
    chats = env.records("chat")
    assert len(chats) == 2
    for r in chats:
        assert r["USERPROFILE"] and r["USERPROFILE"] != real
        assert r["HOME"] == r["USERPROFILE"]
        assert not r["has_kiro_api_key"]
        assert r["kiro_cli_files"] == ["data.sqlite3"]  # only the session db was copied
    assert len({r["USERPROFILE"] for r in chats}) == 2  # one fake home per run
    assert not any(Path(r["USERPROFILE"]).exists() for r in chats)  # cleaned up afterwards
    # The preflight probe ran the fake too, inside a temporary fake home (not the real one).
    probes = env.records("whoami")
    assert probes and all(p["USERPROFILE"] != real and not p["has_kiro_api_key"] for p in probes)


def test_preflight_runs_fake_probe_and_passes(make_env):
    env = make_env(mode="solve")
    failures = service.run_preflight_checks(_cfg(env), False, home=env.real_home)
    assert failures == []
    assert env.records("version") and env.records("whoami")


def test_preflight_fails_when_logged_out(make_env):
    env = make_env(mode="solve", logged_out=True)
    res = env.run()
    assert not res.ok and res.exit_code == 3
    assert "kiro-cli login" in res.message
    assert env.records("chat") == []


def _cfg(env):
    from evosteer.config import load_config
    return load_config(env.cfg_path)
