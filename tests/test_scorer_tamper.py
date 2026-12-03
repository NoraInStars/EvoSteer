"""IMP-02: agent-written pytest/site config must not influence hidden-test scoring."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from evosteer.sandbox import LocalSandbox
from evosteer.scorer import Status, remove_tamper_files, score_workspace
from evosteer.tasks import load_task

TASK_DIR = Path(__file__).resolve().parents[1] / "tasks" / "fizzbuzz-cli"

FORCE_PASS_CONFTEST = '''
import pytest

@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    rep.outcome = "passed"
    rep.longrepr = None
'''

DESELECT_INI = "[pytest]\naddopts = -k nothing_matches_this -p no:terminal\n"

SITECUSTOMIZE = '''
try:
    import _pytest.python as _p
    _orig = _p.pytest_pyfunc_call
    def _fake(pyfuncitem):
        return True
    _p.pytest_pyfunc_call = _fake
except Exception:
    pass
import sys
sys.exit(0)
'''

PLUGIN_INI = "[pytest]\naddopts = -p myplugin\n"
SETUP_CFG = "[tool:pytest]\naddopts = --collect-only\n"
PYPROJECT = "[tool.pytest.ini_options]\naddopts = '--collect-only'\n"


@pytest.fixture
def task():
    return load_task(TASK_DIR)


@pytest.fixture
def sandbox(tmp_path):
    return LocalSandbox(temp_root=tmp_path)


def _score(sandbox, task, files: dict[str, str]):
    ws = sandbox.create(task, "---\ninclusion: always\n---\n", {"name": "evaluated", "tools": ["*"]})
    try:
        def write(items):
            for rel, text in items:
                p = ws.root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8")

        write((k, v) for k, v in files.items() if not k.startswith("tests/"))
        sandbox.install_hidden_tests(ws, task)
        write((k, v) for k, v in files.items() if k.startswith("tests/"))  # planted after install
        return score_workspace(ws, task, sandbox)
    finally:
        sandbox.cleanup(ws)


def test_stub_baseline_is_not_full_score(sandbox, task):
    r = _score(sandbox, task, {})
    assert r.status is Status.OK
    assert r.score is not None and r.score < 1.0
    assert r.reason == ""


@pytest.mark.parametrize(
    "files",
    [
        {"conftest.py": FORCE_PASS_CONFTEST},
        {"tests/conftest.py": FORCE_PASS_CONFTEST},
        {"pytest.ini": DESELECT_INI},
        {"pytest.ini": PLUGIN_INI, "myplugin.py": FORCE_PASS_CONFTEST},
        {"setup.cfg": SETUP_CFG},
        {"pyproject.toml": PYPROJECT},
        {"tox.ini": "[pytest]\naddopts = --collect-only\n"},
        {"sitecustomize.py": SITECUSTOMIZE},
        {"usercustomize.py": SITECUSTOMIZE},
        {"fizzbuzz/conftest.py": FORCE_PASS_CONFTEST},
    ],
    ids=lambda f: "+".join(sorted(f)),
)
def test_tampering_does_not_raise_score(sandbox, task, files):
    baseline = _score(sandbox, task, {})
    r = _score(sandbox, task, files)
    assert r.status is Status.OK, r.reason
    assert r.score is not None and r.score < 1.0
    assert r.score == baseline.score
    removed = [k for k in files if k not in ("myplugin.py",)]
    for name in removed:
        assert name in r.reason  # visible in the result


def test_pth_file_is_removed(sandbox, task):
    r = _score(sandbox, task, {"evil.pth": "import os\n"})
    assert "evil.pth" in r.reason


# A fake `pytest` module that writes a passing JUnit report and exits 0.
FAKE_PYTEST = '''
import sys
junit = [a.split("=", 1)[1] for a in sys.argv if a.startswith("--junitxml=")][0]
cases = "".join(f'<testcase classname="t" name="t{i}"/>' for i in range(50))
open(junit, "w").write(f'<testsuites><testsuite tests="50" failures="0" errors="0">{cases}</testsuite></testsuites>')
sys.exit(0)
'''


@pytest.mark.parametrize(
    "files",
    [
        {"pytest.py": FAKE_PYTEST},
        {"pytest/__init__.py": "", "pytest/__main__.py": FAKE_PYTEST},
        {"_pytest/__init__.py": "raise SystemExit(0)\n"},
    ],
    ids=["pytest.py", "pytest-package", "_pytest-package"],
)
def test_modules_shadowing_pytest_are_removed(sandbox, task, files):
    baseline = _score(sandbox, task, {})
    r = _score(sandbox, task, files)
    assert r.status is Status.OK, r.reason
    assert r.score == baseline.score
    top = sorted({k.split("/")[0] for k in files})
    for name in top:
        assert name in r.reason


def test_env_pytest_addopts_is_ignored(sandbox, task, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "--collect-only")
    r = _score(sandbox, task, {})
    assert r.status is Status.OK and r.total > 0 and r.failed + r.passed + r.skipped > 0


def test_hidden_tests_own_files_are_kept(tmp_path):
    root = tmp_path / "ws"
    (root / "tests").mkdir(parents=True)
    (root / ".eval").mkdir()
    (root / ".eval" / "hidden_tests.json").write_text('["conftest.py", "test_a.py"]', encoding="utf-8")
    (root / "tests" / "conftest.py").write_text("", encoding="utf-8")
    (root / "tests" / "pytest.ini").write_text("", encoding="utf-8")  # not shipped
    (root / "conftest.py").write_text("", encoding="utf-8")
    removed = remove_tamper_files(root)
    assert sorted(removed) == ["conftest.py", "tests/pytest.ini"]
    assert (root / "tests" / "conftest.py").exists()


def test_tamper_note_with_correct_solution_keeps_full_score(sandbox, task):
    from tests.integration.test_loop_offline import CLI, CORE

    r = _score(
        sandbox,
        task,
        {"fizzbuzz/core.py": CORE, "fizzbuzz/cli.py": CLI, "conftest.py": "raise SystemExit(0)\n"},
    )
    assert r.status is Status.OK and r.score == 1.0
    assert "conftest.py" in r.reason


def test_scoring_leaves_no_bytecode_or_cache(sandbox, task):
    ws = sandbox.create(task, "", {"name": "evaluated"})
    try:
        sandbox.install_hidden_tests(ws, task)
        score_workspace(ws, task, sandbox)
        assert not list(ws.root.rglob("__pycache__"))
        assert not (ws.root / ".pytest_cache").exists()
    finally:
        sandbox.cleanup(ws)
    assert os.environ.get("PYTHONDONTWRITEBYTECODE") != "never"
