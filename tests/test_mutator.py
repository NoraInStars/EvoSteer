"""Unit tests for LlmMutator, build_mutator_prompt and payload_to_genome."""

import json
from random import Random

import pytest

from evosteer.evaluate import BudgetGuard
from evosteer.genome import Genome, GenomeLimits, Rule, RulePool
from evosteer.mutator import (
    FailureSummary,
    LlmMutator,
    build_mutator_prompt,
    payload_to_genome,
)
from evosteer.runner import FakeOutcome, FakeRunner
from evosteer.util import SECRET_MASK, sha256_hex

LIMITS = GenomeLimits(min_rules=1, max_rules=5, max_rule_chars=100, max_total_chars=1000)
POOL = RulePool(
    {
        "r1": Rule("r1", "Always write tests.", "t"),
        "r2": Rule("r2", "Keep functions small.", "t"),
        "r3": Rule("r3", "Handle errors.", "t"),
    }
)
PARENT = Genome(rule_ids=("r1", "r2"), origin="init")
AGENT = {"name": "mutator", "tools": []}


def _payload(**kw):
    obj = {"rules": [{"text": "New rule.", "keep_id": None}]}
    obj.update(kw)
    return json.dumps(obj)


def _make(tmp_path, script, environ=None):
    runner = FakeRunner(script)
    m = LlmMutator(
        runner,
        BudgetGuard(max_runs=100),
        LIMITS,
        AGENT,
        tmp_path / "gen",
        environ=environ or {},
        tmp_root=_tmp_root(tmp_path),
    )
    return m, runner


def _tmp_root(tmp_path):
    p = tmp_path / "tmp"
    p.mkdir(exist_ok=True)
    return p


def _mutate(m, failures=()):
    return m.mutate(PARENT, POOL, Random(0), failures)


def test_success_is_llm(tmp_path):
    m, _ = _make(tmp_path, lambda w, p, a: FakeOutcome(stdout=_payload()))
    out = _mutate(m)
    assert out.source == "llm"
    assert out.genome.origin == "llm"
    assert out.genome.parents == (PARENT.genome_id,)
    assert len(out.new_rules) == 1


def test_fallback_harness_error(tmp_path):
    m, _ = _make(tmp_path, lambda w, p, a: FakeOutcome(stdout=_payload(), code=1))
    out = _mutate(m)
    assert out.source == "fallback"
    assert out.reason == "mutator_harness_error"
    assert out.genome.origin == "fallback"
    assert out.new_rules == ()


def test_fallback_no_json(tmp_path):
    m, _ = _make(tmp_path, lambda w, p, a: FakeOutcome(stdout="sorry, no"))
    out = _mutate(m)
    assert (out.source, out.reason) == ("fallback", "no_json")


def test_fallback_schema(tmp_path):
    m, _ = _make(tmp_path, lambda w, p, a: FakeOutcome(stdout='{"rules": []}'))
    out = _mutate(m)
    assert out.source == "fallback"
    assert out.reason.startswith("schema: ")


def test_fallback_genome(tmp_path):
    tight = GenomeLimits(min_rules=1, max_rules=5, max_rule_chars=100, max_total_chars=10)
    body = json.dumps({"rules": [{"text": "A rule longer than ten chars.", "keep_id": None}]})
    runner = FakeRunner(lambda w, p, a: FakeOutcome(stdout=body))
    m = LlmMutator(
        runner, BudgetGuard(100), tight, AGENT, tmp_path / "gen", environ={},
        tmp_root=_tmp_root(tmp_path),
    )
    out = m.mutate(PARENT, POOL, Random(0), ())
    assert out.source == "fallback"
    assert out.reason.startswith("genome: ")


def test_fallback_unknown_keep_id(tmp_path):
    body = json.dumps({"rules": [{"text": "x", "keep_id": "nope"}]})
    m, _ = _make(tmp_path, lambda w, p, a: FakeOutcome(stdout=body))
    out = _mutate(m)
    assert out.source == "fallback"
    assert out.reason.startswith("schema: ")
    assert "nope" in out.reason


def test_fallback_rationale_too_long(tmp_path):
    m, _ = _make(tmp_path, lambda w, p, a: FakeOutcome(stdout=_payload(rationale="x" * 1001)))
    out = _mutate(m)
    assert out.source == "fallback"
    assert out.reason.startswith("schema: ")
    assert "rationale" in out.reason


def test_rationale_at_limit_ok(tmp_path):
    m, _ = _make(tmp_path, lambda w, p, a: FakeOutcome(stdout=_payload(rationale="x" * 1000)))
    assert _mutate(m).source == "llm"


def test_workdir_contains_only_mutator_agent(tmp_path):
    seen = {}

    def script(workdir, prompt, agent):
        seen["agent"] = agent
        seen["files"] = sorted(
            p.relative_to(workdir).as_posix() for p in workdir.rglob("*") if p.is_file()
        )
        return FakeOutcome(stdout=_payload())

    m, runner = _make(tmp_path, script)
    _mutate(m)
    assert seen["agent"] == "mutator"
    assert seen["files"] == [".kiro/agents/mutator.json"]
    assert runner.calls[0].listing == (".kiro/agents/mutator.json",)
    assert not any(f.startswith("tests/") or "steering" in f for f in seen["files"])


def test_transcripts_numbered_in_order(tmp_path):
    m, _ = _make(tmp_path, lambda w, p, a: FakeOutcome(stdout=_payload()))
    for _ in range(3):
        _mutate(m)
    tdir = tmp_path / "gen" / "transcripts"
    assert sorted(p.name for p in tdir.iterdir()) == [
        "mutator-0.txt",
        "mutator-1.txt",
        "mutator-2.txt",
    ]


def test_temp_dir_deleted(tmp_path):
    root = _tmp_root(tmp_path)
    m, _ = _make(tmp_path, lambda w, p, a: FakeOutcome(stdout=_payload()))
    _mutate(m)
    assert list(root.iterdir()) == []
    m2, _ = _make(tmp_path, lambda w, p, a: FakeOutcome(stdout="", code=1))
    _mutate(m2)
    assert list(root.iterdir()) == []


def test_build_prompt_contents():
    fails = [FailureSummary("task-a", 0.5, ("assert failed: foo", "bar broke"), "tail-text")]
    prompt = build_mutator_prompt([POOL.get("r1"), POOL.get("r2")], fails, LIMITS)
    for s in ("r1", "Always write tests.", "r2", "Keep functions small."):
        assert s in prompt
    for s in ("task-a", "assert failed: foo", "bar broke", "tail-text"):
        assert s in prompt
    assert f"1 and {LIMITS.max_rules} entries" in prompt
    assert f"1 to {LIMITS.max_rule_chars} characters" in prompt
    assert "1000" in prompt


def test_build_prompt_no_failures_or_rules():
    prompt = build_mutator_prompt([], [], LIMITS)
    assert prompt.count("(none)") == 2


def test_payload_to_genome_id_naming():
    text = "Brand new rule."
    obj = {
        "rules": [
            {"text": "  " + text + "  ", "keep_id": None},
            {"text": "ignored", "keep_id": "r2"},
            {"text": text, "keep_id": None},  # duplicate of the first
        ]
    }
    g, new = payload_to_genome(obj, PARENT, POOL)
    rid = "llm-" + sha256_hex(text)[:8]
    assert g.rule_ids == (rid, "r2")
    assert g.origin == "llm"
    assert g.parents == (PARENT.genome_id,)
    assert [r.id for r in new] == [rid]
    assert new[0].text == text
    assert new[0].origin == "llm"


def test_payload_to_genome_existing_pool_rule_not_new():
    rid = "llm-" + sha256_hex("Again.")[:8]
    pool = POOL.with_rules([Rule(rid, "Again.", "llm", "llm")])
    g, new = payload_to_genome({"rules": [{"text": "Again.", "keep_id": None}]}, PARENT, pool)
    assert g.rule_ids == (rid,)
    assert new == ()


def test_secret_masked_in_transcript(tmp_path, monkeypatch):
    secret = "sk-super-secret-value-123"
    monkeypatch.setenv("KIRO_API_KEY", secret)
    m, _ = _make(
        tmp_path,
        lambda w, p, a: FakeOutcome(stdout=f"key={secret}\n" + _payload(), stderr=secret),
    )
    _mutate(m)
    text = (tmp_path / "gen" / "transcripts" / "mutator-0.txt").read_text(encoding="utf-8")
    assert secret not in text
    assert SECRET_MASK in text
