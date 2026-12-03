"""Secret masking in logs and artifact writers. Validates: Requirements 24.2, 24.3."""

import json
import logging
from pathlib import Path

import pytest

from evosteer.evaluate import BudgetGuard, JobKey, JobResult, JsonlCache
from evosteer.scorer import Status
from evosteer.util import (
    SECRET_MASK,
    SecretMaskingFilter,
    append_jsonl,
    install_log_masking,
    read_jsonl,
)

SECRET = 'sk-test"secret\\123'


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("KIRO_API_KEY", SECRET)


def _rec(msg, args=None):
    return logging.LogRecord("x", logging.INFO, __file__, 1, msg, args, None)


def test_filter_masks_msg_and_percent_args():
    r = _rec("key=%s n=%d", (SECRET, 3))
    assert SecretMaskingFilter().filter(r)
    out = r.getMessage()
    assert SECRET not in out and SECRET_MASK in out and "n=3" in out


def test_filter_masks_msg_literal_and_dict_args():
    r = _rec(f"literal {SECRET}")
    SecretMaskingFilter().filter(r)
    assert SECRET not in r.getMessage()
    r = _rec("%(k)s", ({"k": SECRET},))
    SecretMaskingFilter().filter(r)
    assert r.getMessage() == SECRET_MASK


def test_install_idempotent_and_masks_handler_output():
    install_log_masking()
    install_log_masking()
    root = logging.getLogger()
    assert sum(isinstance(f, SecretMaskingFilter) for f in root.filters) == 1
    assert sum(isinstance(f, SecretMaskingFilter) for f in logging.getLogger("evosteer").filters) == 1


def test_root_handler_output_masked_for_child_logger():
    import io
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    root = logging.getLogger()
    root.addHandler(h)
    old = root.level
    root.setLevel(logging.INFO)
    try:
        install_log_masking()
        assert sum(isinstance(f, SecretMaskingFilter) for f in h.filters) == 1
        logging.getLogger("evosteer.evaluate").warning("boom %s", SECRET)
        logging.getLogger("third.party").warning(f"lib {SECRET}")
    finally:
        root.removeHandler(h)
        root.setLevel(old)
    out = buf.getvalue()
    assert SECRET not in out and out.count(SECRET_MASK) == 2


def _result(key, msg):
    return JobResult(key=key, status=Status.OK, score=1.0, seconds=0.1, attempts=1, credits=None,
                     transcript_path="t.txt", failure_messages=(msg,), reason=msg)


def test_cache_line_masked_valid_json_and_key_unchanged(tmp_path: Path):
    key = JobKey("g", "t", "h", 0, "fp")
    digest = key.digest()
    cache = JsonlCache(tmp_path / "cache.jsonl")
    cache.put(_result(key, f"stderr leaked {SECRET}"))
    text = (tmp_path / "cache.jsonl").read_text(encoding="utf-8")
    assert SECRET not in text and "sk-test" not in text
    rows = read_jsonl(tmp_path / "cache.jsonl")
    assert rows[0]["failure_messages"] == [f"stderr leaked {SECRET_MASK}"]
    assert JobKey.from_dict(rows[0]["key"]).digest() == digest
    assert JsonlCache(tmp_path / "cache.jsonl").get(key) is not None


def test_append_jsonl_mask_flag(tmp_path: Path):
    append_jsonl(tmp_path / "a.jsonl", {"m": SECRET}, mask=True)
    append_jsonl(tmp_path / "b.jsonl", {"m": SECRET})
    assert read_jsonl(tmp_path / "a.jsonl") == [{"m": SECRET_MASK}]
    assert read_jsonl(tmp_path / "b.jsonl") == [{"m": SECRET}]


def test_results_jsonl_masked_and_parseable(tmp_path: Path):
    from evosteer.evaluate import EvalContext
    ctx = EvalContext(pool=None, sandbox=None, runner=None, cache=None, budget=None,
                      gen_dir=tmp_path, evaluated_agent={})
    key = JobKey("g", "t", "h", 1, "fp")
    ctx.log_result(_result(key, f"Traceback: token={SECRET}"), cached=False)
    text = (tmp_path / "results.jsonl").read_text(encoding="utf-8")
    assert SECRET not in text
    row = read_jsonl(tmp_path / "results.jsonl")[0]
    assert row["digest"] == key.digest() and SECRET_MASK in row["reason"]


def test_budget_json_written_and_parseable(tmp_path: Path):
    g = BudgetGuard(10, path=tmp_path / "budget.json")
    g.save()
    text = (tmp_path / "budget.json").read_text(encoding="utf-8")
    assert SECRET not in text and json.loads(text)["used"] == 0


def test_sandbox_workspace_and_docker_prefix_never_contain_key(tmp_path: Path):
    from evosteer.sandbox import DockerSandbox, IsolationConfig, LocalSandbox
    from evosteer.tasks import Task
    tpl = tmp_path / "task" / "repo_template"
    tpl.mkdir(parents=True)
    (tpl / "a.py").write_text("x = 1\n")
    (tmp_path / "task" / "tests").mkdir()
    task = Task(id="t", root=tmp_path / "task", prompt="p", repo_template=tpl,
                tests_dir=tmp_path / "task" / "tests", split="train", timeout_s=10,
                test_timeout_s=10, expected_tests=None, content_hash="h")
    sb = LocalSandbox(IsolationConfig(), temp_root=tmp_path / "tmp")
    ws = sb.create(task, "# steer\n", {"name": "evaluated"})
    try:
        for p in [ws.root, *( [ws.home] if ws.home else [])]:
            for f in Path(p).rglob("*"):
                if f.is_file():
                    assert SECRET.encode() not in f.read_bytes(), f
    finally:
        sb.cleanup(ws)
    dsb = DockerSandbox(IsolationConfig(docker=True, docker_image="img:1"), temp_root=tmp_path / "d")
    dws = dsb.create(task, "s", {})
    try:
        prefix = dsb.command_prefix(dws)
        assert not any(SECRET in part or "KIRO_API_KEY=" in part for part in prefix)
        for f in Path(dws.root).rglob("*"):
            if f.is_file():
                assert SECRET.encode() not in f.read_bytes(), f
    finally:
        dsb.cleanup(dws)
