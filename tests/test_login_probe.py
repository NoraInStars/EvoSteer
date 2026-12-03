"""Tests for the Login_Probe classification (parse_login_probe / run_login_probe)."""
from __future__ import annotations

import json
import subprocess

from hypothesis import given, settings, strategies as st

from evosteer import runner
from evosteer.runner import parse_login_probe, run_login_probe

LOGGED_IN = '{"accountType":"SocialGoogle","provider":"Google","email":"a@b.c"}'
LOGGED_OUT = '{"account":null}'

_text = st.text(max_size=20)
_nonempty = st.text(min_size=1, max_size=20)


# Feature: kiro-cli-login-auth, Property 3: The Login_Probe classifies exactly the two observed JSON shapes correctly
# **Validates: Requirements 3.2, 3.3, 3.4**
@settings(max_examples=100)
@given(
    account_type=_nonempty,
    provider=st.one_of(st.none(), _nonempty),
    extra=st.dictionaries(
        st.sampled_from(["email", "foo", "bar"]), _text, max_size=3
    ),
)
def test_logged_in_shape_is_ok(account_type, provider, extra):
    obj = dict(extra)
    obj["accountType"] = account_type
    if provider is not None:
        obj["provider"] = provider
    r = parse_login_probe(0, json.dumps(obj), False)
    assert r.ok is True
    assert r.provider == provider


# Feature: kiro-cli-login-auth, Property 3: The Login_Probe classifies exactly the two observed JSON shapes correctly
# **Validates: Requirements 3.2, 3.3, 3.4**
@settings(max_examples=100)
@given(
    code=st.one_of(st.none(), st.integers(min_value=-5, max_value=300)),
    stdout=st.one_of(
        st.just(LOGGED_IN),
        st.just(LOGGED_OUT),
        _text,
        st.dictionaries(_text, st.one_of(st.none(), _text, st.integers()), max_size=3).map(json.dumps),
    ),
    timed_out=st.booleans(),
)
def test_ok_only_for_exit0_with_account_type(code, stdout, timed_out):
    r = parse_login_probe(code, stdout, timed_out)
    expected = False
    if not timed_out and code == 0:
        try:
            d = json.loads(stdout)
        except ValueError:
            d = None
        expected = isinstance(d, dict) and isinstance(d.get("accountType"), str) and d["accountType"] != ""
    assert r.ok is expected
    if not r.ok:
        assert r.provider is None


# Feature: kiro-cli-login-auth, Property 3: The Login_Probe classifies exactly the two observed JSON shapes correctly
# **Validates: Requirements 3.2, 3.3, 3.4**
@settings(max_examples=100)
@given(code=st.integers(min_value=1, max_value=255))
def test_nonzero_exit_never_ok_even_with_logged_in_json(code):
    assert parse_login_probe(code, LOGGED_IN, False).ok is False


# Feature: kiro-cli-login-auth, Property 3: The Login_Probe classifies exactly the two observed JSON shapes correctly
# **Validates: Requirements 3.2, 3.3, 3.4**
@settings(max_examples=100)
@given(stdout=_text.filter(lambda s: not _is_json(s)))
def test_invalid_json_not_ok(stdout):
    assert parse_login_probe(0, stdout, False).ok is False


def _is_json(s: str) -> bool:
    try:
        json.loads(s)
        return True
    except ValueError:
        return False


# --- Example tests -------------------------------------------------------------------------


def test_logged_in_literal_shape():
    r = parse_login_probe(0, LOGGED_IN, False)
    assert r.ok is True
    assert r.provider == "Google"


def test_logged_out_literal_shape():
    r = parse_login_probe(1, LOGGED_OUT, False)
    assert r.ok is False and r.provider is None
    # Even with exit 0, the logged-out JSON has no accountType.
    assert parse_login_probe(0, LOGGED_OUT, False).ok is False


def test_timeout_is_not_ok():
    assert parse_login_probe(None, "", True).ok is False
    assert parse_login_probe(0, LOGGED_IN, True).ok is False


def test_run_login_probe_launch_failure(monkeypatch):
    def boom(*a, **k):
        raise OSError("no such file")

    monkeypatch.setattr(runner.subprocess, "run", boom)
    r = run_login_probe("kiro-cli", {})
    assert r.ok is False and r.provider is None
    assert "cannot launch" in r.message and "kiro-cli" in r.message


def test_run_login_probe_timeout(monkeypatch):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired(cmd="kiro-cli", timeout=1)

    monkeypatch.setattr(runner.subprocess, "run", slow)
    r = run_login_probe("kiro-cli", {}, timeout=1)
    assert r.ok is False
    assert "timed out" in r.message


def test_run_login_probe_logged_in(monkeypatch):
    def fake(cmd, **k):
        assert cmd == ["kiro-cli", "whoami", "-f", "json"]
        assert k["shell"] is False
        return subprocess.CompletedProcess(cmd, 0, stdout=LOGGED_IN.encode(), stderr=b"")

    monkeypatch.setattr(runner.subprocess, "run", fake)
    r = run_login_probe("kiro-cli", {})
    assert r.ok is True and r.provider == "Google"
