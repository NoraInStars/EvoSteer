"""Property 19: Remaining-run confirmation logic matches the displayed count exactly.

**Validates: Requirements 18.9**
"""

import re

import pytest
from hypothesis import given, settings, strategies as st

from evosteer.dashboard.control import (
    ControlState,
    InvalidField,
    check_preconditions,
    remaining_runs,
    validate_fields,
)

counts = st.integers(min_value=0, max_value=10_000)
LAUNCH = ["start", "resume", "eval-heldout"]


def _state(action: str, *, used: int, cap: int, confirm: int | None,
           request_max_runs: int | None) -> ControlState:
    """A state in which every launch precondition other than 18.9 passes."""
    return ControlState(
        experiment="exp",
        lock_state="absent",
        has_pool_json=True,
        has_population_json=(action == "resume"),
        complete_generations=1,
        configured_generations=5,
        budget_cap=cap,
        budget_used=used,
        request_max_runs=request_max_runs if action == "resume" else None,
        confirm_remaining=confirm,
        max_concurrent_runs=1,
    )


@settings(max_examples=300)
@given(used=counts, cap=counts)
def test_remaining_runs_formula(used, cap):
    assert remaining_runs(used=used, cap=cap) == max(cap - used, 0)


@settings(max_examples=300)
@given(
    action=st.sampled_from(LAUNCH),
    used=counts,
    cap=counts,
    request_max_runs=st.one_of(st.none(), st.integers(min_value=1, max_value=10_000)),
    data=st.data(),
)
def test_rejection_iff_confirmation_fails(action, used, cap, request_max_runs, data):
    effective_cap = request_max_runs if (action == "resume" and request_max_runs is not None) else cap
    remaining = remaining_runs(used=used, cap=effective_cap)
    confirm = data.draw(st.one_of(
        st.none(),
        st.just(remaining),
        st.integers(min_value=-5, max_value=20_000),
    ))
    rej = check_preconditions(action, _state(action, used=used, cap=cap, confirm=confirm,
                                             request_max_runs=request_max_runs))

    should_reject = (
        confirm is None
        or confirm != remaining
        or (action in ("start", "resume") and remaining == 0)
    )
    if should_reject:
        assert rej is not None
        assert rej.status in (409, 422)
        if confirm is None:
            assert rej.status == 422
    else:
        assert rej is None


@settings(max_examples=300)
@given(
    action=st.sampled_from(LAUNCH),
    value=st.one_of(
        st.booleans(),
        st.floats(allow_nan=True),
        st.none(),
        st.text().filter(lambda s: re.fullmatch(r"-?[0-9]+\n?", s) is None),
        st.lists(st.integers(), max_size=2),
    ),
)
def test_non_integer_confirm_remaining_is_rejected(action, value):
    with pytest.raises(InvalidField):
        validate_fields(action, {"confirm_remaining": value},
                        complete_generations=1, configured_generations=5)


@settings(max_examples=300)
@given(action=st.sampled_from(LAUNCH), n=st.integers(min_value=-10_000, max_value=10_000),
       as_text=st.booleans())
def test_integer_confirm_remaining_is_coerced(action, n, as_text):
    out = validate_fields(action, {"confirm_remaining": str(n) if as_text else n},
                          complete_generations=1, configured_generations=5)
    assert out["confirm_remaining"] == n
