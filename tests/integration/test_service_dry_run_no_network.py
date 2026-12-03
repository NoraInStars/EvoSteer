"""Service dry runs use fake runners, skip preflight and make no network calls.

Validates: Requirements 11.1, 11.2, 11.3
"""

from __future__ import annotations

import socket
import subprocess
from pathlib import Path

import pytest
import yaml

from evosteer import service
from evosteer.service import RunnerFactories

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def guarded(monkeypatch):
    """No sockets, no kiro processes, no KIRO_API_KEY, no real KiroRunner."""
    monkeypatch.delenv("KIRO_API_KEY", raising=False)

    def no_net(*a, **kw):
        raise AssertionError(f"network access attempted in dry run: {a!r}")

    monkeypatch.setattr(socket.socket, "connect", no_net)
    monkeypatch.setattr(socket.socket, "connect_ex", no_net)
    monkeypatch.setattr(socket, "create_connection", no_net)
    monkeypatch.setattr(socket, "getaddrinfo", no_net)

    real_popen = subprocess.Popen

    def guarded_popen(args, *a, **kw):
        first = args if isinstance(args, (str, bytes)) else (args[0] if args else "")
        if "kiro" in str(first).lower():
            raise AssertionError(f"kiro-cli launched in dry run: {args!r}")
        return real_popen(args, *a, **kw)

    def no_kiro(*a, **kw):
        raise AssertionError("KiroRunner used in dry run")

    def no_cli_check(binary):
        raise AssertionError("kiro-cli check performed in dry run")

    monkeypatch.setattr(subprocess, "Popen", guarded_popen)
    monkeypatch.setattr(service, "KiroRunner", no_kiro)
    monkeypatch.setattr(service, "check_kiro_cli", no_cli_check)


@pytest.fixture
def runs(tmp_path):
    raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
    raw["name"] = "dry"
    raw["tasks_dir"] = str(ROOT / "tasks")
    raw["pool_path"] = str(ROOT / "rules.yaml")
    raw.setdefault("eval", {})["backoff_s"] = 0
    cfg = tmp_path / "experiment.yaml"
    cfg.write_text(yaml.safe_dump(raw), encoding="utf-8")
    runs_dir = tmp_path / "runs"
    assert service.init_experiment("dry", cfg, runs_dir).ok
    return runs_dir


def test_service_dry_run_uses_fake_runners_without_network(guarded, runs):
    used = {"dry": 0, "dry_mutator": 0}

    def dry():
        used["dry"] += 1
        return service.make_dry_runner()

    def dry_mutator():
        used["dry_mutator"] += 1
        return service.make_dry_mutator_runner()

    def kiro(_cfg):
        raise AssertionError("kiro runner factory used in dry run")

    factories = RunnerFactories(kiro=kiro, dry=dry, dry_mutator=dry_mutator)

    res = service.run_experiment("dry", generations=1, dry_run=True, runs_dir=runs,
                                 runner_factory=factories)
    assert res.ok and res.exit_code == 0
    assert used["dry"] >= 1
    assert (runs / "dry" / "gen_000" / "_COMPLETE").is_file()

    res = service.eval_heldout("dry", dry_run=True, runs_dir=runs, runner_factory=factories)
    assert res.ok and res.exit_code == 0


def test_dry_run_skips_key_and_cli_checks(guarded, runs):
    # Without dry_run the same environment fails preflight (exit 3).
    res = service.run_experiment("dry", generations=1, dry_run=False, runs_dir=runs,
                                 kiro_cli_check=lambda b: "kiro-cli missing")
    assert res.exit_code == 3
    assert not (runs / "dry" / "gen_000" / "_COMPLETE").exists()
