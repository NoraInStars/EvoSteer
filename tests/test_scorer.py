"""Unit tests for evosteer.scorer (Requirements 9.3, 9.4, 9.5, 9.7, 9.8, 9.9)."""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from evosteer.sandbox import LocalSandbox, Workspace
from evosteer.scorer import (
    MAX_MESSAGE_CHARS,
    MAX_MESSAGES,
    Status,
    compute_score,
    parse_junit,
    score_workspace,
)
from evosteer.tasks import Task

FIXTURES = Path(__file__).parent / "fixtures" / "junit"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class _TestSandbox(LocalSandbox):
    """Adds user-site variables so the inner pytest can import user-installed plugins."""

    def env(self, ws, base):
        env = super().env(ws, base)
        for key in ("APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME", "PYTHONPATH"):
            if key in os.environ:
                env.setdefault(key, os.environ[key])
        return env


def _task(tmp_path: Path, expected: int | None = None, test_timeout_s: int = 60) -> Task:
    return Task(
        id="t",
        root=tmp_path,
        prompt="",
        repo_template=tmp_path,
        tests_dir=tmp_path,
        split="train",
        timeout_s=60,
        test_timeout_s=test_timeout_s,
        expected_tests=expected,
        content_hash="x",
    )


def _run(tmp_path: Path, files: dict[str, str] | None, expected: int | None = None, timeout: int = 60):
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    if files is not None:
        (ws_root / "tests").mkdir()
        for name, text in files.items():
            (ws_root / "tests" / name).write_text(text, encoding="utf-8")
    ws = Workspace(root=ws_root)
    return score_workspace(ws, _task(tmp_path, expected, timeout), _TestSandbox())


# --- parse_junit fixtures -------------------------------------------------


def test_all_pass_fixture():
    assert parse_junit(_read("all_pass.xml")) == (3, 0, 0, ())


def test_mixed_fixture_counts_failures_and_errors_together():
    passed, failed, skipped, messages = parse_junit(_read("mixed.xml"))
    assert (passed, failed, skipped) == (1, 2, 1)
    assert messages == ("tests.test_a.test_fail: assert 1 == 2", "tests.test_a.test_err: boom")


def test_collection_error_fixture_counts_as_failed():
    passed, failed, skipped, messages = parse_junit(_read("collection_error.xml"))
    assert (passed, failed, skipped) == (0, 1, 0)
    assert messages == ("tests.test_a: collection failure",)


def test_empty_fixture():
    assert parse_junit(_read("empty.xml")) == (0, 0, 0, ())


def test_malformed_fixture_raises_parse_error():
    with pytest.raises(ET.ParseError):
        parse_junit(_read("malformed.xml"))


# --- message truncation and cap ------------------------------------------


def _failing_xml(n: int, detail: str = "x") -> str:
    cases = "".join(
        f'<testcase classname="c" name="t{i}"><failure message="{detail}"/></testcase>' for i in range(n)
    )
    return f"<testsuites><testsuite>{cases}</testsuite></testsuites>"


def test_messages_capped_at_20_but_all_failures_counted():
    _, failed, _, messages = parse_junit(_failing_xml(MAX_MESSAGES + 5))
    assert failed == MAX_MESSAGES + 5
    assert len(messages) == MAX_MESSAGES


def test_message_truncated_to_500_chars():
    _, _, _, messages = parse_junit(_failing_xml(1, "y" * 2000))
    assert len(messages[0]) == MAX_MESSAGE_CHARS


def test_failure_text_used_when_message_attribute_missing():
    xml = '<testsuite><testcase classname="c" name="t"><failure>  body  </failure></testcase></testsuite>'
    assert parse_junit(xml)[3] == ("c.t: body",)


# --- compute_score --------------------------------------------------------


def test_compute_score_basic():
    assert compute_score(3, 1, 0, None) == (4, 0.75)


def test_compute_score_expected_raises_total():
    assert compute_score(2, 0, 0, 4) == (4, 0.5)


def test_zero_collected_with_expected_scores_zero():
    assert compute_score(0, 0, 0, 5) == (5, 0.0)


def test_zero_collected_without_expected_scores_zero():
    assert compute_score(0, 0, 0, None) == (0, 0.0)


# --- score_workspace with real pytest ------------------------------------


def test_score_all_passing(tmp_path):
    r = _run(tmp_path, {"test_a.py": "def test_a():\n    assert True\n"})
    assert (r.status, r.passed, r.failed, r.total, r.score) == (Status.OK, 1, 0, 1, 1.0)


def test_score_failing_exit_1_is_ok(tmp_path):
    r = _run(tmp_path, {"test_a.py": "def test_a():\n    assert False\n"})
    assert r.status is Status.OK
    assert (r.passed, r.failed, r.score) == (0, 1, 0.0)
    assert len(r.failure_messages) == 1


def test_collection_error_is_ok_with_zero_score(tmp_path):
    r = _run(tmp_path, {"test_a.py": "import does_not_exist_xyz\n"}, expected=2)
    assert r.status is Status.OK
    assert r.failed == 1 and r.total == 2 and r.score == 0.0


def test_zero_collected_with_expected_is_ok_zero(tmp_path):
    r = _run(tmp_path, {"test_a.py": "x = 1\n"}, expected=3)
    assert r.status is Status.OK
    assert (r.total, r.score) == (3, 0.0)


def test_exit_4_maps_to_harness_error(tmp_path):
    r = _run(tmp_path, None)  # no tests dir -> usage error
    assert r.status is Status.HARNESS_ERROR
    assert r.reason == "pytest_exit_4"
    assert r.score is None


def test_exit_3_maps_to_harness_error(tmp_path):
    conftest = "def pytest_sessionstart(session):\n    raise RuntimeError('boom')\n"
    r = _run(tmp_path, {"conftest.py": conftest, "test_a.py": "def test_a():\n    pass\n"})
    assert r.status is Status.HARNESS_ERROR
    assert r.reason == "pytest_exit_3"


def test_missing_junit_maps_to_exit_code_reason(tmp_path):
    conftest = "import os\n\ndef pytest_sessionstart(session):\n    os._exit(5)\n"
    r = _run(tmp_path, {"conftest.py": conftest})
    assert r.status is Status.HARNESS_ERROR
    assert r.reason == "pytest_exit_5"


def test_timeout_maps_to_harness_error(tmp_path):
    src = "import time\n\ndef test_slow():\n    time.sleep(60)\n"
    r = _run(tmp_path, {"test_a.py": src}, timeout=2)
    assert r.status is Status.HARNESS_ERROR
    assert r.reason == "pytest_timeout"


def test_unparseable_junit_maps_to_harness_error(tmp_path):
    conftest = (
        "import os, sys\n\n"
        "def pytest_sessionfinish(session):\n"
        "    p = os.path.join(str(session.config.rootpath), '.eval', 'junit.xml')\n"
        "    open(p, 'w').write('<testsuite><testcase')\n"
        "    os._exit(1)\n"
    )
    r = _run(tmp_path, {"conftest.py": conftest, "test_a.py": "def test_a():\n    pass\n"})
    assert r.status is Status.HARNESS_ERROR
    assert r.reason == "junit_unparseable"
