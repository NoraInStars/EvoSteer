"""Property test: malformed experiment.yaml content always names the offending field."""
import yaml
from hypothesis import given, settings, strategies as st

import pytest

from evosteer.config import ConfigError, load_config, parse_config

BASE = {"name": "exp", "seed": 1, "population_size": 8, "elite_k": 3}

# (field name expected in the message, key path, malformed value) -- wrong type / out of range
_wrong_type = st.one_of(st.text(min_size=1, max_size=8), st.lists(st.integers(), max_size=2),
                        st.booleans(), st.dictionaries(st.text(max_size=3), st.integers(), max_size=2))
_INT_KEYS = ["seed", "population_size", "elite_k", "generations", "repeats", "heldout_repeats",
             "tournament_size", "budget_max_runs"]
_FLOAT_KEYS = ["p_crossover", "p_llm"]


@st.composite
def malformed(draw):
    """Return (config mapping, field name that must appear in the error message)."""
    raw = dict(BASE)
    kind = draw(st.sampled_from(["type_int", "type_float", "range", "missing_name", "bad_name",
                                 "unknown_nested"]))
    if kind == "type_int":
        key = draw(st.sampled_from(_INT_KEYS))
        raw[key] = draw(_wrong_type)
        return raw, key
    if kind == "type_float":
        key = draw(st.sampled_from(_FLOAT_KEYS))
        raw[key] = draw(_wrong_type)
        return raw, key
    if kind == "range":
        key, val = draw(st.sampled_from([
            ("population_size", draw(st.integers(max_value=1))),
            ("elite_k", draw(st.integers(max_value=0))),
            ("generations", draw(st.integers(max_value=0))),
            ("repeats", draw(st.integers(max_value=0))),
            ("budget_max_runs", draw(st.integers(max_value=0))),
            ("p_llm", draw(st.floats(min_value=1.0001, max_value=1e6))),
            ("p_crossover", draw(st.floats(max_value=-0.0001, min_value=-1e6))),
            ("budget_max_credits", draw(st.floats(max_value=0.0, min_value=-1e6))),
        ]))
        raw[key] = val
        return raw, key
    if kind == "missing_name":
        del raw["name"]
        return raw, "name"
    if kind == "bad_name":
        raw["name"] = draw(st.sampled_from(["", "has space", "a/b", 5, None]))
        return raw, "name"
    section = draw(st.sampled_from(["limits", "runner", "isolation", "eval"]))
    field = draw(st.text(alphabet="abcdefghijklmnop", min_size=12, max_size=16))
    raw[section] = {field: 1}
    return raw, f"{section}.{field}"


# Feature: kiro-crew-application, Property 17: Invalid `experiment.yaml` always names the offending field
# **Validates: Requirements 7.2**
@settings(max_examples=100, deadline=None)
@given(case=malformed())
def test_invalid_config_names_offending_field(case):
    raw, field = case
    with pytest.raises(ConfigError) as ei:
        parse_config(raw, check_files=False)
    err = ei.value
    assert err.errors, "ConfigError must carry at least one violation"
    assert any(field in e for e in err.errors), (field, err.errors)
    assert field in str(err)


# Feature: kiro-crew-application, Property 17: Invalid `experiment.yaml` always names the offending field
# **Validates: Requirements 7.2**
@settings(max_examples=25, deadline=None)
@given(case=malformed())
def test_invalid_yaml_file_names_offending_field(case, tmp_path_factory):
    raw, field = case
    path = tmp_path_factory.mktemp("cfg") / "experiment.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ConfigError) as ei:
        load_config(path, check_files=False)
    assert field in str(ei.value)
