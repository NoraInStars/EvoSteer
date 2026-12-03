import pytest
import yaml
from hypothesis import given, settings, strategies as st

from evosteer.config import ConfigError, parse_config
from evosteer.runner import AUTH_MODES
from tests.test_config import make_task

VALID = ("api_key", "login", "auto")

invalid_auth = st.one_of(
    st.text().filter(lambda s: s not in VALID),
    st.sampled_from(["API_KEY", "Login", " auto", "auto ", "", "none", "apikey"]),
    st.integers(),
    st.floats(allow_nan=False),
    st.booleans(),
    st.lists(st.text(), max_size=3),
)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    root = tmp_path_factory.mktemp("cfg_auth")
    (root / "rules.yaml").write_text(yaml.safe_dump([
        {"id": "r1", "text": "Write tests first.", "category": "a"},
        {"id": "r2", "text": "Keep functions small.", "category": "b"},
        {"id": "r3", "text": "Run the code before finishing.", "category": "c"},
    ]))
    make_task(root / "tasks" / "t_train", "train")
    make_task(root / "tasks" / "t_held", "heldout")
    return root


def test_auth_modes_constant():
    assert tuple(AUTH_MODES) == VALID


# Feature: kiro-cli-login-auth, Property 2: Invalid auth values are always rejected with the same message shape
# **Validates: Requirements 1.5**
@settings(max_examples=100, deadline=None)
@given(value=invalid_auth)
def test_invalid_auth_rejected_with_same_message_shape(env, value):
    with pytest.raises(ConfigError) as ei:
        parse_config({"name": "exp", "runner": {"auth": value}}, env)
    auth_errors = [e for e in ei.value.errors if e.startswith("runner.auth")]
    assert len(auth_errors) == 1
    for mode in VALID:
        assert mode in auth_errors[0]


# Feature: kiro-cli-login-auth, Property 2: valid values accepted
# **Validates: Requirements 1.5**
@settings(max_examples=100, deadline=None)
@given(value=st.sampled_from(VALID))
def test_valid_auth_accepted(env, value):
    assert parse_config({"name": "exp", "runner": {"auth": value}}, env).runner.auth == value


def test_absent_auth_defaults_to_api_key(env):
    assert parse_config({"name": "exp"}, env).runner.auth == "api_key"
    assert parse_config({"name": "exp", "runner": {}}, env).runner.auth == "api_key"
