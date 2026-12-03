"""Property 14: Hidden tests are invisible during the run.

**Validates: Requirements 5.2, 5.7, 11.1**
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from hypothesis import given, strategies as st

from evosteer.evaluate import BudgetGuard, EvalContext, JsonlCache, run_job
from evosteer.genome import RulePool, baseline_genome
from evosteer.runner import FakeOutcome, FakeRunner
from evosteer.sandbox import LocalSandbox
from evosteer.scorer import ScoreResult, Status
from evosteer.tasks import load_task

_name = st.from_regex(r"[a-z]{1,8}", fullmatch=True)
_rel_path = st.builds(
    lambda dirs, name: "/".join([*dirs, name]),
    st.lists(_name, max_size=2),
    _name,
)


@st.composite
def task_trees(draw):
    """(template files, hidden files): template paths avoid tests/ and a unique hidden_ prefix marks hidden ones."""
    template = draw(
        st.dictionaries(
            _rel_path.filter(lambda p: p.split("/")[0] not in ("tests", ".kiro")),
            st.text("abcdefgh \n", max_size=40),
            min_size=1,
            max_size=5,
        )
    )
    # Drop paths that would be both a file and a directory.
    paths = sorted(template)
    template = {
        p: template[p]
        for p in paths
        if not any(q.startswith(p + "/") for q in paths)
    }
    hidden_names = draw(st.lists(_name, min_size=1, max_size=4, unique=True))
    hidden = {}
    for i, n in enumerate(hidden_names):
        sub = draw(st.sampled_from(["", "sub/"]))
        body = draw(st.text("abcdef", max_size=20))
        hidden[f"{sub}hidden_{n}_{i}.py"] = f"# HIDDEN-MARKER-{i}-{n}\n{body}\r\n\x00\xff".encode("latin-1")
    return template, hidden


def _build_task(root: Path, template: dict[str, str], hidden: dict[str, bytes]):
    root.mkdir(parents=True, exist_ok=True)
    (root / "prompt.md").write_text("Do the thing.", encoding="utf-8")
    for rel, text in template.items():
        p = root / "repo_template" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="")
    (root / "repo_template").mkdir(exist_ok=True)
    for rel, data in hidden.items():
        p = root / "tests" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return load_task(root)


@given(task_trees())
def test_hidden_tests_invisible_until_after_run(tree):
    template, hidden = tree
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        task = _build_task(base / "task", template, hidden)
        markers = [b"HIDDEN-MARKER-"]
        seen_in_run: list[str] = []

        def script(workdir: Path, prompt: str, agent: str) -> FakeOutcome:
            for p in workdir.rglob("*"):
                if p.is_file() and any(m in p.read_bytes() for m in markers):
                    seen_in_run.append(p.as_posix())
            return FakeOutcome.write_files({"agent_output.txt": "done"})

        installed: dict[str, bytes] = {}
        roots: list[Path] = []

        def scorer(ws, t, sandbox) -> ScoreResult:
            roots.append(ws.root)
            tests = ws.root / "tests"
            for p in tests.rglob("*"):
                if p.is_file():
                    installed[p.relative_to(tests).as_posix()] = p.read_bytes()
            return ScoreResult(Status.OK, 1, 0, 0, 1, 1.0)

        runner = FakeRunner(script)
        sandbox = LocalSandbox(temp_root=base / "ws")
        ctx = EvalContext(
            pool=RulePool({}),
            sandbox=sandbox,
            runner=runner,
            cache=JsonlCache(base / "cache.jsonl"),
            budget=BudgetGuard(max_runs=5),
            gen_dir=base / "gen",
            evaluated_agent={"name": "evaluated", "tools": ["*"]},
            scorer=scorer,
            max_retries=0,
        )
        result = run_job(baseline_genome(), task, 0, ctx)

        assert result.status is Status.OK
        (call,) = runner.calls
        # Not visible during the run: paths, names, and contents.
        for rel in hidden:
            assert f"tests/{rel}" not in call.listing
        assert not any(p == "tests" or p.startswith("tests/") for p in call.listing)
        assert not any(Path(h).name == Path(p).name for h in hidden for p in call.listing)
        assert seen_in_run == []
        # Installed byte-identically after the run, before scoring.
        assert installed == hidden
        # Workspace removed afterwards.
        (root,) = roots
        assert not root.exists()
