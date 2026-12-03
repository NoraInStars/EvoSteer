"""Auth failure, resume and budget behavior in login mode.

Validates: Requirements 8.1, 8.2, 8.3, 8.4
"""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

import pytest
import yaml

from evosteer import service
from evosteer.runner import FakeOutcome, FakeRunner, LoginProbeResult
from evosteer.service import RunnerFactories

ROOT = Path(__file__).resolve().parents[1]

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
    nums = [int(a) for a in args]
    start, stop = (1, nums[0]) if len(nums) == 1 else (nums[0], nums[1])
    for line in fizzbuzz_range(start, stop):
        print(line)
    return 0
'''
AUTH_STDERR = "AuthenticationException: not logged in"


def _good() -> FakeOutcome:
    return FakeOutcome.write_files({"fizzbuzz/core.py": CORE, "fizzbuzz/cli.py": CLI})


class CreditRunner(FakeRunner):
    def __init__(self, script, credits: float):
        super().__init__(script)
        self._credits = credits

    def run(self, *a, **kw):
        return dataclasses.replace(super().run(*a, **kw), credits=self._credits)


@pytest.fixture(autouse=True)
def login_env(monkeypatch, tmp_path):
    """Login mode: no API key, no real home, probe and CLI check stubbed out."""
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(
        service, "run_login_probe", lambda b, env, *a, **kw: LoginProbeResult(True, "builder", "logged in")
    )


def _init(tmp_path, **overrides) -> Path:
    raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
    tasks = tmp_path / "tasks"
    shutil.copytree(ROOT / "tasks" / "fizzbuzz-cli", tasks / "fizzbuzz-cli")
    raw.update(
        name="auth", tasks_dir=str(tasks), pool_path=str(ROOT / "rules.yaml"),
        population_size=2, elite_k=1, generations=2, p_llm=0, hand_written=[],
        **overrides,
    )
    raw["eval"] = {"workers": 1, "max_retries": 0, "backoff_s": 0, "racing": False}
    raw["runner"]["auth"] = "login"
    cfg = tmp_path / "experiment.yaml"
    cfg.write_text(yaml.safe_dump(raw), encoding="utf-8")
    runs = tmp_path / "runs"
    assert service.init_experiment("auth", cfg, runs).ok
    return runs


def _factories(runner) -> RunnerFactories:
    return RunnerFactories(kiro=lambda _cfg: runner)


def _no_cli(_binary):
    return None


def _auth_stop(runs):
    """Run login-mode experiment where generation 1 hits an auth failure."""
    state = {"fail": False}

    def script(workdir, prompt, agent):
        if state["fail"]:
            return FakeOutcome(code=1, stderr=AUTH_STDERR)
        return _good()

    runner = FakeRunner(script)

    def on_gen(ev):
        if ev.phase == "start" and ev.generation == 1:
            state["fail"] = True
            # A new fingerprint keeps the carried-over elite from hitting the result cache,
            # so every job of generation 1 really runs and fails.
            runner.fingerprint = "fake-v2"

    return service.run_experiment(
        "auth", runs_dir=runs, on_generation=on_gen, kiro_cli_check=_no_cli,
        runner_factory=_factories(runner),
    )


def test_auth_failed_stop_keeps_completed_generations(tmp_path):
    runs = _init(tmp_path)
    res = _auth_stop(runs)

    assert not res.ok
    assert res.exit_code == service.EXIT_ERROR
    assert "kiro-cli login" in res.message
    assert "resume" in res.message
    exp = runs / "auth"
    assert (exp / "gen_000" / service.COMPLETE_MARKER).is_file()
    assert not (exp / "gen_001" / service.COMPLETE_MARKER).exists()
    assert service.highest_complete_gen(exp) == 0


def test_resume_after_auth_failure_skips_completed_generations(tmp_path):
    runs = _init(tmp_path)
    _auth_stop(runs)
    started: list[int] = []
    runner = FakeRunner(lambda w, p, a: _good())

    res = service.resume_experiment(
        "auth", runs_dir=runs, kiro_cli_check=_no_cli, runner_factory=_factories(runner),
        on_generation=lambda ev: started.append(ev.generation) if ev.phase == "start" else None,
    )

    assert res.ok and res.exit_code == service.EXIT_OK
    assert started == [1]
    assert (runs / "auth" / "gen_000" / service.COMPLETE_MARKER).is_file()
    assert (runs / "auth" / "gen_001" / service.COMPLETE_MARKER).is_file()


def test_credit_exhaustion_in_login_mode_is_a_budget_stop(tmp_path):
    runs = _init(tmp_path, budget_max_credits=1.0)
    runner = CreditRunner(lambda w, p, a: _good(), credits=1.0)

    res = service.run_experiment(
        "auth", runs_dir=runs, kiro_cli_check=_no_cli, runner_factory=_factories(runner),
    )

    assert not res.ok
    assert res.exit_code == service.EXIT_BUDGET == 2
    assert "budget exhausted" in res.message
    assert "credit budget exhausted" in res.message
    assert not (runs / "auth" / "gen_000" / service.COMPLETE_MARKER).exists()
    assert (runs / "auth" / "budget.json").is_file()
