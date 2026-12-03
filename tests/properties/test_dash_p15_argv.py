"""Property 15: Orchestrator argv construction is always well-formed and injection-safe.

**Validates: Requirements 18.23, 18.26, 15.15**
"""

import sys
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from evosteer.dashboard.control import (
    InvalidField,
    build_orchestrator_argv,
    validate_experiment_name,
)

_RUNS_DIR = Path(Path(sys.executable).resolve().anchor) / "runs dir"

# Valid names may contain spaces and flag-like text (but not a leading '-').
valid_names = st.text(
    alphabet=st.characters(blacklist_categories=("Cc", "Cs"), blacklist_characters="/\\"),
    min_size=1, max_size=128,
).filter(lambda n: not n.startswith("-") and n not in (".", ".."))

# Names that validate_experiment_name must reject.
bad_names = st.one_of(
    st.just(""), st.just("."), st.just(".."),
    st.text(min_size=129, max_size=200, alphabet="ab"),
    valid_names.map(lambda n: "-" + n),
    valid_names.map(lambda n: n + "/x"),
    valid_names.map(lambda n: n + "\\x"),
    valid_names.map(lambda n: n + "\x00"),
    valid_names.map(lambda n: "a\n" + n),
)

actions = st.sampled_from(["start", "resume", "eval-heldout"])
ok_max_runs = st.one_of(st.none(), st.integers(1, 100000))
ok_generations = st.one_of(st.none(), st.integers(1, 1000))


def _valid(name: str) -> bool:
    try:
        validate_experiment_name(name, runs_dir_listing=lambda: frozenset({name}))
        return True
    except ValueError:
        return False


@settings(max_examples=200)
@given(action=actions, name=valid_names, dry_run=st.booleans(),
       max_runs=ok_max_runs, generations=ok_generations)
def test_valid_inputs_give_well_formed_argv(action, name, dry_run, max_runs, generations):
    if action != "resume":
        max_runs = generations = None
    argv = build_orchestrator_argv(action, runs_dir=_RUNS_DIR, experiment=name, dry_run=dry_run,
                                   max_runs=max_runs, generations=generations)
    assert all(isinstance(a, str) for a in argv)
    sub = {"start": "run", "resume": "resume", "eval-heldout": "eval-heldout"}[action]
    expected = [sys.executable, "-m", "evosteer.cli", sub, "--runs-dir", str(_RUNS_DIR), name]
    if dry_run:
        expected.append("--dry-run")
    if max_runs is not None:
        expected += ["--max-runs", str(max_runs)]
    if generations is not None:
        expected += ["--generations", str(generations)]
    assert argv == expected
    # The name is one standalone element at index 6, never merged with other tokens.
    assert argv[6] == name
    # Flags after the name appear at most once (names start without '-', so no confusion).
    tail = argv[7:]
    assert tail.count("--dry-run") == (1 if dry_run else 0)


@settings(max_examples=200)
@given(action=actions, name=bad_names, dry_run=st.booleans())
def test_invalid_name_raises_and_builds_nothing(action, name, dry_run):
    if _valid(name):
        return
    with pytest.raises(InvalidField):
        build_orchestrator_argv(action, runs_dir=_RUNS_DIR, experiment=name, dry_run=dry_run)


@settings(max_examples=200)
@given(name=valid_names,
       bad=st.one_of(st.integers(max_value=0), st.integers(min_value=100001)),
       which=st.sampled_from(["max_runs", "generations"]))
def test_out_of_range_integers_raise(name, bad, which):
    kwargs = {which: bad}
    with pytest.raises(InvalidField):
        build_orchestrator_argv("resume", runs_dir=_RUNS_DIR, experiment=name, **kwargs)


@settings(max_examples=100)
@given(name=valid_names, n=st.integers(1, 1000))
def test_resume_only_options_rejected_for_other_actions(name, n):
    for action in ("start", "eval-heldout"):
        with pytest.raises(InvalidField):
            build_orchestrator_argv(action, runs_dir=_RUNS_DIR, experiment=name, max_runs=n)
        with pytest.raises(InvalidField):
            build_orchestrator_argv(action, runs_dir=_RUNS_DIR, experiment=name, generations=n)
