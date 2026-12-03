"""Property test: the account email never leaks into probe output."""
import dataclasses
import json

from hypothesis import given, settings, strategies as st

from evosteer.runner import parse_login_probe

# Unique-ish: fixed marker, '@', and a long random body, so it cannot coincide with
# other fields such as "logged in", accountType or provider.
_emails = st.builds(
    lambda local, domain: f"zq7x-{local}@{domain}.example",
    st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789._+-", min_size=6, max_size=40),
    st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-", min_size=3, max_size=20),
)
_words = st.text(alphabet="ABCDEFGHIJ", min_size=1, max_size=10)


# Feature: kiro-cli-login-auth, Property 4: the email field never appears in probe output
@settings(max_examples=100, deadline=None)
@given(email=_emails, account_type=_words, provider=st.one_of(st.none(), _words))
def test_email_never_in_probe_result(email, account_type, provider):
    """**Validates: Requirements 3.8**"""
    payload = {"accountType": account_type, "email": email}
    if provider is not None:
        payload["provider"] = provider
    result = parse_login_probe(0, json.dumps(payload), False)
    assert result.ok is True
    assert "email" not in {f.name for f in dataclasses.fields(result)}
    for value in dataclasses.asdict(result).values():
        assert email not in str(value)
    assert email not in repr(result)
