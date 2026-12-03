"""Property 17: Resume equivalence.

**Validates: Requirements 20.1, 20.2, 20.5**
"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

from evosteer import cli

ROOT = Path(__file__).resolve().parent.parent.parent


def _init(base: Path, seed: int, generations: int) -> Path:
    raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
    raw.update(name="demo", tasks_dir=str(ROOT / "tasks"), pool_path=str(ROOT / "rules.yaml"),
               seed=seed, generations=generations)
    base.mkdir(parents=True, exist_ok=True)
    cfg = base / "experiment.yaml"
    cfg.write_text(yaml.safe_dump(raw), encoding="utf-8")
    runs = base / "runs"
    assert cli.main(["--runs-dir", str(runs), "init", "demo", "--config", str(cfg)]) == 0
    return runs


def _run(runs: Path, n: int) -> None:
    assert cli.cmd_run("demo", n, True, None, runs) == 0


def _resume(runs: Path, n: int) -> None:
    assert cli.cmd_resume("demo", n, None, runs, dry_run=True) == 0


def _pops(runs: Path, n: int) -> list[bytes]:
    return [(runs / "demo" / f"gen_{g:03d}" / "population.json").read_bytes() for g in range(n + 1)]


@st.composite
def _plans(draw):
    seed = draw(st.integers(0, 10_000))
    n = draw(st.integers(2, 3))
    k = draw(st.integers(1, n - 1))
    return seed, n, k


@settings(max_examples=6, deadline=None)
@given(_plans())
def test_resume_equals_straight_run(plan):
    seed, n, k = plan
    tmp = Path(tempfile.mkdtemp(prefix="p17_"))
    try:
        straight = _init(tmp / "a", seed, n)
        _run(straight, n)

        split = _init(tmp / "b", seed, n)
        _run(split, k)
        _resume(split, n)
        assert _pops(split, n) == _pops(straight, n)

        # interrupted last generation: no _COMPLETE and no next population
        broken = _init(tmp / "c", seed, n)
        _run(broken, n)
        exp = broken / "demo"
        (exp / f"gen_{n - 1:03d}" / cli.COMPLETE_MARKER).unlink()
        shutil.rmtree(exp / f"gen_{n:03d}")
        _resume(broken, n)
        assert _pops(broken, n) == _pops(straight, n)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
