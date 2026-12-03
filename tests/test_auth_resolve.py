"""Property tests for runner.resolve_auth_mode."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from evosteer.runner import resolve_auth_mode

_environ = st.dictionaries(
    st.one_of(st.just("KIRO_API_KEY"), st.text(max_size=12)),
    st.text(max_size=20),
    max_size=6,
)


# Feature: kiro-cli-login-auth, Property 1: Auto-resolution is a pure function of the API key's presence
# **Validates: Requirements 1.2, 1.3, 1.4**
@given(auth=st.sampled_from(["api_key", "login", "auto"]), environ=_environ)
@settings(max_examples=200)
def test_resolve_auth_mode_is_pure_function_of_api_key_presence(auth, environ):
    result = resolve_auth_mode(auth, environ)
    if auth == "api_key":
        assert result == "api_key"
    elif auth == "login":
        assert result == "login"
    else:
        expected = "api_key" if environ.get("KIRO_API_KEY") else "login"
        assert result == expected
        assert (result == "api_key") == (environ.get("KIRO_API_KEY", "") != "")
    # purity: same inputs, same output
    assert resolve_auth_mode(auth, dict(environ)) == result
