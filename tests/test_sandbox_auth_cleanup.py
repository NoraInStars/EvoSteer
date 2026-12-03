"""Property test: cleanup removes everything copy_auth_data wrote. Validates: Requirements 4.5."""

import tempfile
from pathlib import Path

from hypothesis import given, settings, strategies as st

from evosteer.runner import AUTH_DATA_RELATIVE_PATH
from evosteer.sandbox import IsolationConfig, LocalSandbox, copy_auth_data
from evosteer.tasks import Task


class _Cancelled(BaseException):
    """Stands in for KeyboardInterrupt / task cancellation."""


def _make_task(base: Path) -> Task:
    root = base / "task"
    tpl = root / "repo_template"
    tpl.mkdir(parents=True)
    (tpl / "mod.py").write_text("x = 1\n")
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("def test_a():\n    assert True\n")
    return Task(
        id="t", root=root, prompt="p", repo_template=tpl, tests_dir=tests,
        split="train", timeout_s=10, test_timeout_s=10, expected_tests=None,
        content_hash="h",
    )


# Feature: kiro-cli-login-auth, Property 6: Cleanup removes everything copy_auth_data wrote
# **Validates: Requirements 4.5**
@settings(max_examples=100, deadline=None)
@given(
    content=st.binary(min_size=0, max_size=256),
    scenario=st.sampled_from(["normal", "exception", "cancel"]),
)
def test_cleanup_removes_copied_auth_data(content, scenario):
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        real_home = base / "real_home"
        src = real_home / AUTH_DATA_RELATIVE_PATH
        src.parent.mkdir(parents=True)
        src.write_bytes(content)

        sandbox = LocalSandbox(IsolationConfig(isolate_home=True), temp_root=base / "tmp")
        ws = sandbox.create(_make_task(base), "# steer\n", {"name": "evaluated"})
        fake_home = ws.home
        assert fake_home is not None

        try:
            try:
                copy_auth_data(fake_home, real_home)
                copied = fake_home / AUTH_DATA_RELATIVE_PATH
                assert copied.read_bytes() == content
                if scenario == "exception":
                    raise RuntimeError("run failed")
                if scenario == "cancel":
                    raise _Cancelled()
            finally:
                sandbox.cleanup(ws)
        except (RuntimeError, _Cancelled):
            assert scenario in ("exception", "cancel")

        assert not fake_home.exists()
        assert not (fake_home / AUTH_DATA_RELATIVE_PATH).exists()
        assert not ws.root.exists()
        assert src.read_bytes() == content  # real home untouched
