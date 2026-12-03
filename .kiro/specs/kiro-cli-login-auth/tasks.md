# Implementation Plan: kiro-cli Login Authentication

## Overview

The implementation language is Python, matching the design and the existing `evosteer` package. The plan first adds the auth primitives to `runner.py` (mode resolution, Login_Probe, constants), then config validation and the sandbox auth-data copy. It then extends `run_preflight_checks` in `service.py`, threads the resolved auth mode into the job and mutator environments, adds mid-run authentication failure handling, confirms the Tool_Server picks everything up, and finishes with the verification procedure and documentation. Property tests use Hypothesis, as the project already does. The default `runner.auth` is `api_key`, so existing tests must keep passing with no assertion changes.

## Tasks

- [x] 1. Add authentication primitives to `evosteer/runner.py`
  - [x] 1.1 Add `AUTH_MODES`, `RunnerConfig.auth` and `resolve_auth_mode`
    - Add `AUTH_MODES = ("api_key", "login", "auto")` and the frozen field `RunnerConfig.auth: str = "api_key"`
    - Implement the pure function `resolve_auth_mode(auth, environ)`: `auto` resolves to `api_key` only when `KIRO_API_KEY` is a non-empty string, otherwise `login`
    - Confirm the `config.json` snapshot round trip carries `runner.auth` through the existing generic dataclass serialization
    - _Requirements: 1.1, 1.2, 1.3, 1.4_

  - [x] 1.2 Add the Login_Probe, `AUTH_ENV_VARS` and `AUTH_DATA_RELATIVE_PATH`
    - Add `LOGIN_PROBE_ARGS = ("whoami", "-f", "json")` and `LOGIN_PROBE_TIMEOUT_S = 30`
    - Add the frozen `LoginProbeResult(ok, provider, message)`
    - Implement `parse_login_probe(code, stdout, timed_out)`: `ok` only for exit 0 with a JSON object holding a non-empty `accountType`; `{"account":null}`, invalid JSON, non-zero exit and timeout give `ok=False`; never read the `email` field
    - Implement `run_login_probe(binary, env, timeout)` using the same no-shell, `stdin=DEVNULL` pattern as the `--version` check; map `OSError` to a failed result that names the binary path
    - Add the `AUTH_ENV_VARS` constant and `AUTH_DATA_RELATIVE_PATH = Path("AppData/Local/kiro-cli/data.sqlite3")`, each with the verification-citing comment from the design
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.7, 3.8, 5.4_

  - [x] 1.3 Write property test for auto-resolution
    - **Property 1: Auto-resolution is a pure function of the API key's presence**
    - Place in `tests/test_auth_resolve.py`
    - **Validates: Requirements 1.2, 1.3, 1.4**

  - [x] 1.4 Write property test for Login_Probe classification
    - **Property 3: The Login_Probe classifies exactly the two observed JSON shapes correctly**
    - Place in `tests/test_login_probe.py`; also add example tests that pin the two literal shapes from the design, and the launch-failure and timeout cases
    - **Validates: Requirements 3.2, 3.3, 3.4**

  - [x] 1.5 Write property test that the email never appears in probe output
    - **Property 4: The `email` field is never present in a parsed probe result or any note derived from it**
    - Place in `tests/test_login_probe_email.py`
    - **Validates: Requirements 3.8**

- [x] 2. Validate `runner.auth` in the config
  - [x] 2.1 Add the `runner.auth` check to `parse_config` in `evosteer/config.py`
    - Reject values outside `AUTH_MODES` with a message that lists `api_key`, `login` and `auto`; the existing config-error path gives exit code 1
    - Keep `config.py` free of `os.environ` reads
    - Keep rejecting `KIRO_API_KEY` as a config field, and add no field that holds a token, password or session content
    - _Requirements: 1.5, 2.4, 2.5_

  - [x] 2.2 Write property test for invalid auth values
    - **Property 2: Invalid auth values are always rejected with the same message shape**
    - Place in `tests/test_config_auth.py`
    - **Validates: Requirements 1.5**

- [x] 3. Copy authentication data into the Fake_Home
  - [x] 3.1 Add `copy_auth_data(fake_home, real_home)` to `evosteer/sandbox.py`
    - Copy only `AUTH_DATA_RELATIVE_PATH` from the real home into the fake home, creating parent directories
    - Do nothing when the source file does not exist
    - Never write under `.kiro` and never write outside the fake home
    - Leave `LocalSandbox.create`, `LocalSandbox.cleanup` and `preflight_leak_check` unchanged; existing cleanup already removes the whole Fake_Home
    - _Requirements: 4.2, 4.4, 4.5, 4.6, 6.1, 6.2_

  - [x] 3.2 Write property test for the copy footprint
    - **Property 5: Copying authentication data never touches any other path under the Fake_Home**
    - Place in `tests/test_sandbox_auth_copy.py`
    - **Validates: Requirements 4.4, 4.6, 6.2**

  - [x] 3.3 Write property test for cleanup after copy
    - **Property 6: Cleanup always removes everything copy_auth_data wrote**
    - Place in `tests/test_sandbox_auth_cleanup.py`; cover normal completion, an exception during the run, and cancellation
    - **Validates: Requirements 4.5**

- [x] 4. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise. The existing `tests/test_sandbox.py` and `tests/test_config.py` must pass with no assertion changes.

- [x] 5. Extend preflight and classify authentication failures
  - [x] 5.1 Branch `run_preflight_checks` in `evosteer/service.py` on the Resolved_Auth_Mode
    - Compute the mode with `resolve_auth_mode(cfg.runner.auth, os.environ)`
    - `api_key`: keep the existing body unchanged, including exit code 3 and the existing message when `KIRO_API_KEY` is unset
    - `login`: skip the `KIRO_API_KEY` check; fail with exit code 3 when `isolation.docker` is true (message says Docker supports only `api_key`) and return before the probe; otherwise run the Login_Probe once with the same environment path real runs use, and with `copy_auth_data` into a throwaway temp home when `isolate_home` is on (delete it afterwards)
    - Add an optional `login_probe` override parameter, next to the existing `kiro_cli_check` override, for tests
    - On probe failure add a failure that tells the user to run `kiro-cli login`
    - Add `AUTH: resolved mode is ...` and `AUTH: logged in as provider ...` notes, and a note that the Fake_Home hides Global_Steering when `login` and `isolate_home` are both on; never include the email
    - Keep the dry-run early return before both branches, and keep the existing leak check when `isolate_home` is false
    - Confirm that the Legacy_CLI prints these notes in its Preflight output
    - _Requirements: 1.6, 2.1, 2.3, 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.8, 4.8, 6.3, 6.4_

  - [x] 5.2 Make `classify_run` in `evosteer/runner.py` recognize authentication failures
    - Add an auth-failure marker check on `stderr`, next to `THROTTLE_MARKERS`, returning `RunStatus(False, "auth_failed")`
    - Leave existing classifications unchanged
    - _Requirements: 8.1_

  - [x] 5.3 Write property test for the Docker and login rejection
    - **Property 7: Docker isolation and login auth are mutually exclusive at preflight, for every input that resolves to login**
    - Place in `tests/test_preflight_auth_docker.py`
    - **Validates: Requirements 4.8**

  - [x] 5.4 Write property test for login-mode preflight
    - **Property 9: Preflight never requires `KIRO_API_KEY` under login mode and never skips the Login_Probe**
    - Place in `tests/test_preflight_auth_login.py`; use the `login_probe` override to count probe calls
    - **Validates: Requirements 3.1, 3.5**

  - [x] 5.5 Write property test for unchanged `api_key` preflight
    - **Property 10: Existing `api_key`-mode preflight behavior is byte-identical to before this feature**
    - Place in `tests/test_preflight_auth_apikey.py`
    - **Validates: Requirements 2.1, 2.2, 2.4**

- [x] 6. Thread the Resolved_Auth_Mode into run environments
  - [x] 6.1 Add `auth_mode` to `EvalContext` and `LlmMutator`
    - Add `EvalContext.auth_mode: str = "api_key"` in `evosteer/evaluate.py` and an `auth_mode` constructor parameter (default `api_key`) on `LlmMutator` in `evosteer/mutator.py`
    - When `auth_mode == "login"`: call `copy_auth_data` right after `sandbox.create` returns a Workspace with a Fake_Home, pass `AUTH_ENV_VARS` through, and leave `KIRO_API_KEY` out of the subprocess environment
    - When `auth_mode == "api_key"`: build the environment exactly as before
    - Write no auth file, token or `AUTH_ENV_VARS` value to experiment directories, transcripts, `config.json`, `budget.json` or job records
    - _Requirements: 2.2, 4.1, 4.2, 4.3, 4.4, 4.6, 4.7, 6.1, 6.2_

  - [x] 6.2 Set `auth_mode` from `service.py` for `run`, `resume` and `eval_heldout`
    - Compute `resolve_auth_mode(cfg.runner.auth, os.environ)` once per execution and pass it to `EvalContext` and `LlmMutator`
    - Skip all of it in Dry_Run
    - _Requirements: 1.6, 2.3, 4.1, 4.7_

  - [x] 6.3 Write property test that `KIRO_API_KEY` is absent in login mode
    - **Property 8: `KIRO_API_KEY` is absent from the subprocess environment whenever the Resolved_Auth_Mode is login**
    - Place in `tests/test_env_auth_login.py`
    - **Validates: Requirements 4.7**

- [x] 7. Handle mid-run authentication failure
  - [x] 7.1 Surface `auth_failed` in `run_generations` in `evosteer/service.py`
    - In the existing `GenerationAborted` handler, when `reason == "auth_failed"` in `login` mode, return a `ServiceError` message that tells the user to run `kiro-cli login` and then `resume`
    - Keep completed generations and their `_COMPLETE` markers, and mark the run as interrupted
    - Leave `BudgetGuard` behavior unchanged for `budget_max_runs`, `budget_max_credits` and credit exhaustion
    - _Requirements: 8.1, 8.2, 8.3, 8.4_

  - [x] 7.2 Write unit tests for auth failure, resume and budget in login mode
    - Cover an `auth_failed` stop with completed generations kept, `resume` that skips completed generations, and credit exhaustion that behaves as a budget stop
    - Place in `tests/test_service_auth_failure.py`
    - _Requirements: 8.1, 8.2, 8.3, 8.4_

- [x] 8. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise. The existing `tests/test_service.py` and `tests/test_cli.py` must pass with no assertion changes.

- [x] 9. Tool_Server wiring
  - [x] 9.1 Confirm and complete the `evosteer/mcp_server.py` path for `run`, `resume` and `eval_heldout`
    - Make sure the Resolved_Auth_Mode (the `AUTH:` notes) reaches the job start result through the existing `warnings` field
    - Make sure a failed Login_Probe returns an error envelope with the preflight message and `kiro-cli login`, and starts no background job
    - Add no tool parameter that selects the Auth_Mode or carries a credential; read the mode only from the Experiment_Config and the process environment
    - Keep every result passing through `mask_secret`
    - _Requirements: 1.7, 7.1, 7.2, 7.3, 7.4, 7.5, 7.6_

  - [x] 9.2 Write unit tests for the Tool_Server login path
    - Cover the failed probe (no job started, error text contains `kiro-cli login`), the resolved mode in the job start result, and the unchanged tool parameter lists
    - Place in `tests/test_mcp_server_auth.py`
    - _Requirements: 1.7, 7.1, 7.2, 7.3, 7.5, 7.6_

- [x] 10. Verification procedure and documentation
  - [x] 10.1 Add the manual verification procedure and a smoke test
    - Create `docs/kiro-cli-login-verification.md` with the `kiro-cli chat --no-interactive "say hi"` run under an empty `HOME`/`USERPROFILE`, the exit code and output of `kiro-cli whoami -f json` for logged-in and logged-out states, and the Windows results from the design
    - Mark the Linux/macOS `XDG_DATA_HOME` lookup as unverified, with steps for a maintainer to run
    - Add a smoke test in `tests/test_login_smoke.py` that runs `run_login_probe` against a real `kiro-cli`, skipped when the binary is missing; add a skipped Linux/macOS test whose reason points at the procedure
    - _Requirements: 5.1, 5.2, 5.3_

  - [x] 10.2 Update `README.md`
    - Describe the three Auth_Modes and the default, the `kiro-cli login`, `kiro-cli whoami` and `evosteer run` flow, and that Docker isolation supports only `api_key`
    - List the troubleshooting steps for a failed Login_Probe
    - _Requirements: 9.1, 9.3, 9.4_

  - [x] 10.3 Update `GETTING_STARTED_CREW.md`
    - Describe how to run the Crew_App with the Login_Session, including that the Gateway must run as the same OS user that ran `kiro-cli login`
    - _Requirements: 9.2_

- [x] 11. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Tasks marked with `*` are optional and can be skipped for a faster MVP
- Each task references specific requirements for traceability
- Checkpoints ensure incremental validation
- Property tests validate universal correctness properties from the design
- Unit tests validate specific examples and edge cases
- The default `runner.auth` is `api_key`, so existing tests must not need assertion changes

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2"] },
    { "id": 2, "tasks": ["1.3", "1.4", "1.5", "2.1", "3.1"] },
    { "id": 3, "tasks": ["2.2", "3.2", "3.3"] },
    { "id": 4, "tasks": ["4"] },
    { "id": 5, "tasks": ["5.1"] },
    { "id": 6, "tasks": ["5.2", "6.1"] },
    { "id": 7, "tasks": ["5.3", "5.4", "5.5", "6.2"] },
    { "id": 8, "tasks": ["6.3", "7.1"] },
    { "id": 9, "tasks": ["7.2"] },
    { "id": 10, "tasks": ["8"] },
    { "id": 11, "tasks": ["9.1"] },
    { "id": 12, "tasks": ["9.2", "10.1", "10.2", "10.3"] },
    { "id": 13, "tasks": ["11"] }
  ]
}
```
