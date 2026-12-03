"""Unit tests for the pure Control_Module (Requirement 15.14 rejection paths)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from evosteer.dashboard.control import (
    ControlState,
    InvalidExperimentName,
    InvalidField,
    RunLock,
    build_orchestrator_argv,
    check_origin_host,
    check_preconditions,
    check_token,
    format_run_lock,
    lock_liveness,
    mask_control_log,
    parse_run_lock,
    validate_experiment_name,
    validate_fields,
)

PORT = 8501
LOCK = RunLock(pid=123, started_at="2024-01-01T00:00:00+00:00")


def _headers(origin=("http://127.0.0.1:8501",), host=("127.0.0.1:8501",)):
    h = {}
    if origin is not None:
        h["Origin"] = list(origin)
    if host is not None:
        h["Host"] = list(host)
    return h


# ------------------------------------------------------------------ token


@pytest.mark.parametrize("values", [[], ["a", "a"], ["wrong"], [""]])
def test_token_rejects_missing_duplicate_wrong(values):
    assert not check_token(values, "secret")


def test_token_accepts_single_match():
    assert check_token(["secret"], "secret")


# ---------------------------------------------------------------- origin/host


@pytest.mark.parametrize("origin", [
    ("http://evil.example:8501",), ("null",), (), ("http://127.0.0.1:8501", "http://127.0.0.1:8501"),
    ("http://127.0.0.1:9999",), ("https://127.0.0.1:8501",),
])
def test_origin_rejected(origin):
    assert not check_origin_host(_headers(origin=origin), bound_port=PORT)


def test_origin_missing_header_rejected():
    assert not check_origin_host(_headers(origin=None), bound_port=PORT)


@pytest.mark.parametrize("host", [("rebound.example:8501",), ("127.0.0.1:9999",), (), ("127.0.0.1",)])
def test_host_rejected(host):
    assert not check_origin_host(_headers(host=host), bound_port=PORT)


def test_origin_host_mismatched_loopback_forms_rejected():
    assert not check_origin_host(_headers(origin=("http://localhost:8501",)), bound_port=PORT)


@pytest.mark.parametrize("name", ["127.0.0.1", "localhost", "[::1]"])
def test_origin_host_loopback_forms_accepted(name):
    h = _headers(origin=(f"http://{name}:{PORT}",), host=(f"{name}:{PORT}",))
    assert check_origin_host(h, bound_port=PORT)


# ------------------------------------------------------------------- names


@pytest.mark.parametrize("name", [
    "", "a/b", "a\\b", "..", ".", "-x", "a\x00b", "a\nb", "x" * 129, "missing",
])
def test_invalid_experiment_names(name):
    with pytest.raises(InvalidExperimentName):
        validate_experiment_name(name, runs_dir_listing=lambda: frozenset({"exp1"}))


def test_valid_experiment_name():
    assert validate_experiment_name("exp1", runs_dir_listing=lambda: frozenset({"exp1"})) == "exp1"


def test_argv_rejects_invalid_name_and_relative_runs_dir():
    with pytest.raises(InvalidField):
        build_orchestrator_argv("start", runs_dir=Path.cwd(), experiment="../x")
    with pytest.raises(InvalidField):
        build_orchestrator_argv("start", runs_dir=Path("rel"), experiment="x")


def test_argv_well_formed():
    argv = build_orchestrator_argv("resume", runs_dir=Path.cwd(), experiment="x", dry_run=True,
                                   max_runs=5, generations=3, python="py")
    assert argv == ["py", "-m", "evosteer.cli", "resume", "--runs-dir", str(Path.cwd()), "x",
                    "--dry-run", "--max-runs", "5", "--generations", "3"]


# ------------------------------------------------------------------- lock


def test_lock_roundtrip_and_unparseable():
    assert parse_run_lock(format_run_lock(LOCK)) == LOCK
    assert parse_run_lock("") is None
    assert parse_run_lock("{not json") is None
    assert parse_run_lock('{"pid": "x"}') is None


def test_lock_liveness_states():
    kw = dict(creation_time=None, now=0.0)
    assert lock_liveness(None, True, is_alive=False, **kw) == "absent"
    assert lock_liveness(None, False, is_alive=False, **kw) == "unparseable"
    assert lock_liveness(LOCK, True, is_alive=True, **kw) == "live"
    assert lock_liveness(LOCK, True, is_alive=False, **kw) == "stale"
    # pid reuse: creation time far from started_at
    assert lock_liveness(LOCK, True, is_alive=True, creation_time=1_704_067_200.0 + 60, now=0.0) == "stale"
    assert lock_liveness(LOCK, True, is_alive=True, creation_time=1_704_067_200.0 + 3, now=0.0) == "live"


# ------------------------------------------------------------------ fields


def _vf(action, fields, complete=1, configured=5):
    return validate_fields(action, fields, complete_generations=complete, configured_generations=configured)


def test_unknown_field_rejected():
    with pytest.raises(InvalidField) as e:
        _vf("start", {"bogus": 1})
    assert e.value.field == "bogus"


def test_unknown_action_rejected():
    with pytest.raises(InvalidField):
        _vf("explode", {})


@pytest.mark.parametrize("fields", [
    {"max_runs": 0}, {"max_runs": 100001}, {"max_runs": "abc"}, {"max_runs": True},
    {"generations": 0}, {"generations": 1001}, {"generations": 2},  # below complete=3 below
])
def test_out_of_range_fields_rejected(fields):
    with pytest.raises(InvalidField):
        _vf("resume", fields, complete=3)


def test_confirm_remaining_non_integer_rejected():
    with pytest.raises(InvalidField):
        _vf("start", {"confirm_remaining": "ten"})


def test_valid_fields_coerced():
    out = _vf("resume", {"max_runs": "7", "dry_run": "true", "confirm_remaining": "7"})
    assert out == {"max_runs": 7, "dry_run": True, "confirm_remaining": 7}


# ----------------------------------------------------------- preconditions


def _start_state(**kw):
    base = ControlState(experiment="exp", has_pool_json=True, budget_cap=10, budget_used=0,
                        confirm_remaining=10)
    return replace(base, **kw)


def test_start_ok_baseline():
    assert check_preconditions("start", _start_state()) is None


@pytest.mark.parametrize("lock_state", ["live", "stale", "unparseable"])
def test_launch_blocked_by_lock(lock_state):
    r = check_preconditions("start", _start_state(lock_state=lock_state, lock=LOCK))
    assert r is not None and r.status == 409


def test_confirm_remaining_missing_is_422():
    r = check_preconditions("start", _start_state(confirm_remaining=None))
    assert r is not None and r.status == 422


def test_confirm_remaining_mismatch_is_409():
    r = check_preconditions("start", _start_state(confirm_remaining=9))
    assert r is not None and r.status == 409


def test_zero_remaining_rejected():
    r = check_preconditions("start", _start_state(budget_used=10, confirm_remaining=0))
    assert r is not None and r.status == 409 and "0" in r.reason


def test_concurrency_exceeded():
    r = check_preconditions("start", _start_state(live_pids_in_runs_dir=frozenset({999})))
    assert r is not None and r.status == 409 and "concurrent" in r.reason


def test_eval_heldout_needs_complete_generation():
    s = _start_state(complete_generations=0)
    r = check_preconditions("eval-heldout", s)
    assert r is not None and r.status == 409
    assert check_preconditions("eval-heldout", replace(s, complete_generations=1)) is None


def test_stop_with_no_run():
    r = check_preconditions("stop", ControlState(experiment="exp", lock_state="absent"))
    assert r is not None and r.status == 409
    assert check_preconditions("stop", ControlState(experiment="exp", lock_state="live", lock=LOCK)) is None


def _force_state(**kw):
    base = ControlState(experiment="exp", lock_state="live", lock=LOCK, stop_request_exists=True,
                        stop_request_age_s=100.0, stop_timeout_s=60.0, confirm_experiment="exp",
                        audit_has_launch_for_pid=lambda pid: True)
    return replace(base, **kw)


def test_force_stop_ok():
    assert check_preconditions("force-stop", _force_state()) is None


def test_force_stop_before_timeout():
    r = check_preconditions("force-stop", _force_state(stop_request_age_s=10.0))
    assert r is not None and r.status == 409 and "50" in r.reason


def test_force_stop_without_stop_request():
    r = check_preconditions("force-stop", _force_state(stop_request_exists=False))
    assert r is not None and r.status == 409


def test_force_stop_wrong_confirm():
    r = check_preconditions("force-stop", _force_state(confirm_experiment="other"))
    assert r is not None and r.status == 409


def test_force_stop_without_recorded_launch():
    r = check_preconditions("force-stop", _force_state(audit_has_launch_for_pid=lambda pid: False))
    assert r is not None and r.status == 409


def test_remove_stale_lock_paths():
    ok = ControlState(experiment="exp", lock_state="stale", lock=LOCK, confirm_experiment="exp",
                      audit_has_launch_for_pid=lambda pid: True)
    assert check_preconditions("remove-stale-lock", ok) is None
    assert check_preconditions("remove-stale-lock", replace(ok, lock_state="live")).status == 409
    assert check_preconditions("remove-stale-lock", replace(ok, confirm_experiment="x")).status == 409
    assert check_preconditions("remove-stale-lock",
                               replace(ok, audit_has_launch_for_pid=lambda pid: False)).status == 409


def test_unknown_action_is_404():
    assert check_preconditions("nope", ControlState()).status == 404


# ----------------------------------------------------------------- masking


def test_mask_control_log():
    out = mask_control_log(["KIRO_API_KEY=abc123 x", "KIRO_API_KEY:s3cret", "plain"])
    assert "abc123" not in out[0] and "s3cret" not in out[1]
    assert out[2] == "plain"
