"""Property 8: `resume` always continues from the first incomplete generation, from either interface.

**Validates: Requirements 4.3, 4.4, 4.5**
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import yaml
from hypothesis import given, settings, strategies as st

from evosteer import cli, service

ROOT = Path(__file__).resolve().parent.parent.parent
INTERFACES = ["cli", "service"]


def _init(base: Path, seed: int, generations: int) -> Path:
    raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
    raw.update(name="demo", tasks_dir=str(ROOT / "tasks"), pool_path=str(ROOT / "rules.yaml"),
               seed=seed, generations=generations)
    cfg = base / "experiment.yaml"
    cfg.write_text(yaml.safe_dump(raw), encoding="utf-8")
    runs = base / "runs"
    assert service.init_experiment("demo", cfg, runs).ok
    return runs


def _run(interface: str, runs: Path, n: int) -> None:
    if interface == "cli":
        assert cli.cmd_run("demo", n, True, None, runs) == 0
    else:
        assert service.run_experiment("demo", generations=n, dry_run=True, runs_dir=runs).ok


def _resume(interface: str, runs: Path, n: int) -> None:
    if interface == "cli":
        assert cli.cmd_resume("demo", n, None, runs, dry_run=True) == 0
    else:
        assert service.resume_experiment("demo", generations=n, dry_run=True, runs_dir=runs).ok


def _complete_gens(runs: Path) -> list[int]:
    exp = runs / "demo"
    return sorted(
        int(d.name[4:]) for d in exp.glob("gen_*")
        if (d / service.COMPLETE_MARKER).is_file()
    )


@st.composite
def _plans(draw):
    n = draw(st.integers(1, 4))
    k = draw(st.integers(0, n - 1))  # number of completed generations (a prefix)
    return (
        draw(st.integers(0, 10_000)), n, k,
        draw(st.sampled_from(INTERFACES)),  # interface that created the prefix
        draw(st.sampled_from(INTERFACES)),  # interface that calls resume
    )


# Feature: kiro-crew-application, Property 8: `resume` always continues from the first incomplete generation, from either interface
@settings(max_examples=12, deadline=None)
@given(_plans())
def test_resume_starts_at_first_incomplete_generation(plan):
    seed, n, k, creator, resumer = plan
    with tempfile.TemporaryDirectory() as tmp:
        runs = _init(Path(tmp), seed, n)
        if k > 0:
            _run(creator, runs, k)
        assert _complete_gens(runs) == list(range(k))

        started: list[int] = []
        real = service.run_generations

        def spy(exp_dir, cfg, start_gen, target, **kw):
            started.append(start_gen)
            return real(exp_dir, cfg, start_gen, target, **kw)

        service.run_generations = spy
        try:
            _resume(resumer, runs, n)
        finally:
            service.run_generations = real

        assert started == [k]
        assert _complete_gens(runs) == list(range(n))
