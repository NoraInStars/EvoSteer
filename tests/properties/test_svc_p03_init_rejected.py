"""Property 3: `init` is rejected without side effects when already initialized.

**Validates: Requirements 2.6**
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import yaml
from hypothesis import given, settings, strategies as st

from evosteer import service

ROOT = Path(__file__).resolve().parent.parent.parent

names = st.from_regex(r"[A-Za-z0-9._-]{1,24}", fullmatch=True).filter(
    lambda s: s not in (".", "..") and not s.endswith(".")
)
# What the second `init` is given: valid file, inline dict, missing file, or an invalid dict.
second_kinds = st.sampled_from(["path", "dict", "missing", "garbage"])


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }


def _tree(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*")}


# Feature: kiro-crew-application, Property 3: `init` is rejected without side effects when already initialized
@settings(max_examples=15, deadline=None)
@given(name=names, kind=second_kinds)
def test_init_on_existing_config_is_rejected_without_side_effects(name, kind):
    raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
    raw["name"] = name
    raw["tasks_dir"] = str(ROOT / "tasks")
    raw["pool_path"] = str(ROOT / "rules.yaml")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        cfg_path = tmp_path / "experiment.yaml"
        cfg_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
        runs = tmp_path / "runs"

        first = service.init_experiment(name, cfg_path, runs)
        assert first.ok and first.exit_code == 0

        exp_dir = runs / name
        files_before = _snapshot(exp_dir)
        tree_before = _tree(runs)

        second_cfg = {
            "path": cfg_path,
            "dict": raw,
            "missing": tmp_path / "nope.yaml",
            "garbage": {"elite_k": -1},
        }[kind]
        second = service.init_experiment(name, second_cfg, runs)

        assert not second.ok
        assert second.exit_code != 0
        assert "already exists" in second.message
        assert _snapshot(exp_dir) == files_before
        assert _tree(runs) == tree_before
