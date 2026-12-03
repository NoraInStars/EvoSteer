"""Property 16: Experiment-name validation rejects every escape shape.

**Validates: Requirements 18.7**
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings, strategies as st

from evosteer.dashboard.control import (
    MAX_EXPERIMENT_NAME_LENGTH,
    InvalidExperimentName,
    validate_experiment_name,
)

_VALID_CHARS = st.characters(
    whitelist_categories=("Lu", "Ll", "Nd"), whitelist_characters="_.-"
)
valid_names = (
    st.text(_VALID_CHARS, min_size=1, max_size=MAX_EXPERIMENT_NAME_LENGTH)
    .filter(lambda s: s not in (".", "..") and not s.startswith("-"))
)

_CONTROL = st.sampled_from([chr(i) for i in range(32)] + [chr(127)])
_SEPARATORS = st.sampled_from(["/", "\\"])


def _embed(prefix: str, bad: str, suffix: str) -> str:
    return prefix + bad + suffix


bad_names = st.one_of(
    st.just(""),
    st.just("."),
    st.just(".."),
    st.text(_VALID_CHARS, min_size=MAX_EXPERIMENT_NAME_LENGTH + 1, max_size=MAX_EXPERIMENT_NAME_LENGTH + 40),
    st.builds(_embed, st.text(_VALID_CHARS, max_size=10), _SEPARATORS, st.text(_VALID_CHARS, max_size=10)),
    st.builds(_embed, st.text(_VALID_CHARS, max_size=10), _CONTROL, st.text(_VALID_CHARS, max_size=10)),
    st.builds(lambda s: "-" + s, st.text(_VALID_CHARS, max_size=10)),
)


@settings(max_examples=100, deadline=None)
@given(name=bad_names, others=st.frozensets(valid_names, max_size=5))
def test_escape_shapes_rejected_even_if_listed(name, others):
    listing = frozenset(others | {name})  # even when "present" in the listing
    with pytest.raises(InvalidExperimentName):
        validate_experiment_name(name, runs_dir_listing=lambda: listing)


@settings(max_examples=100, deadline=None)
@given(name=valid_names, others=st.frozensets(valid_names, max_size=5))
def test_unlisted_name_rejected(name, others):
    listing = frozenset(others - {name})  # subdirectory lacking config.json
    with pytest.raises(InvalidExperimentName):
        validate_experiment_name(name, runs_dir_listing=lambda: listing)


@settings(max_examples=100, deadline=None)
@given(name=valid_names, others=st.frozensets(valid_names, max_size=5))
def test_listed_name_returned_unchanged(name, others):
    listing = frozenset(others | {name})
    assert validate_experiment_name(name, runs_dir_listing=lambda: listing) == name
