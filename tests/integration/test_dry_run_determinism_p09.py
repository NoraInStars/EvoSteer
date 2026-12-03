"""Dry-run determinism and cross-interface byte-identity.

Validates: Requirements 4.6, 11.4
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import yaml
from hypothesis import HealthCheck, given, settings, strategies as st

from evosteer import cli, service

ROOT = Path(__file__).resolve().parents[2]


def _write_config(base: Path, seed: int, population_size: int) -> Path:
    raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
    raw["name"] = "p9"
    raw["seed"] = seed
    raw["population_size"] = population_size
    raw["elite_k"] = min(raw.get("elite_k", 3), population_size)
    raw["tasks_dir"] = str(ROOT / "tasks")
    raw["pool_path"] = str(ROOT / "rules.yaml")
    raw.setdefault("eval", {})["backoff_s"] = 0
    cfg = base / "experiment.yaml"
    cfg.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return cfg


def _generation_bytes(runs: Path, gens: int) -> list[bytes]:
    return [(runs / "p9" / f"gen_{g:03d}" / "generation.json").read_bytes() for g in range(gens)]


def _via_service(base: Path, tag: str, cfg: Path, gens: int) -> list[bytes]:
    runs = base / f"svc_{tag}"
    assert service.init_experiment("p9", cfg, runs).ok
    res = service.run_experiment("p9", generations=gens, dry_run=True, runs_dir=runs)
    assert res.ok and res.exit_code == 0, res.message
    return _generation_bytes(runs, gens)


def _via_cli(base: Path, cfg: Path, gens: int) -> list[bytes]:
    runs = base / "cli"
    args = ["--runs-dir", str(runs)]
    assert cli.main([*args, "init", "p9", "--config", str(cfg)]) == 0
    assert cli.main([*args, "run", "p9", "--dry-run", "--generations", str(gens)]) == 0
    return _generation_bytes(runs, gens)


# Feature: kiro-crew-application, Property 9: Dry-run determinism and cross-interface byte-identity
@settings(max_examples=5, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    seed=st.integers(min_value=0, max_value=10_000),
    population_size=st.integers(min_value=4, max_value=6),
    gens=st.integers(min_value=1, max_value=2),
)
def test_dry_run_determinism_and_cross_interface_byte_identity(seed, population_size, gens):
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        cfg = _write_config(base, seed, population_size)
        first = _via_service(base, "a", cfg, gens)
        second = _via_service(base, "b", cfg, gens)
        legacy = _via_cli(base, cfg, gens)
        assert first == second
        assert first == legacy
