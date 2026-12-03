# Implementation Plan: Kiro Crew Application

## Overview

The implementation language is Python, matching the design and the existing `evosteer` package. The plan first extracts a shared `evosteer/service.py` from `cli.py` and keeps Legacy_CLI behavior unchanged. It then adds progress recording, the job manager, the MCP Tool_Server, the dashboard route, the Crew manifest and installer, and the documentation. Each step is wired into the previous ones. Property tests use Hypothesis, as the project already does.

## Tasks

- [x] 1. Extract the shared service layer from `cli.py`
  - [x] 1.1 Create `evosteer/service.py` with `ServiceResult`, the shared experiment-name validator (moved `_EXP_NAME_RE`), and `run_preflight_checks`
    - Define the frozen `ServiceResult` dataclass (`ok`, `exit_code`, `message`, `data`)
    - Move name validation so Legacy_CLI and Tool_Server share one implementation, and the error names the invalid value
    - Move preflight logic out of `cli.py`, returning a list of failure strings
    - No `sys.argv`, `sys.stdout` or `sys.exit` use
    - _Requirements: 2.4, 6.1, 6.2, 12.2, 12.3_

  - [x] 1.2 Move `init`, `run`, `resume`, `report`, `eval-heldout` orchestration and `run_generations` into `service.py`
    - Implement `init_experiment`, `run_experiment`, `resume_experiment`, `report_experiment`, `eval_heldout`, `experiment_status`
    - Add optional `on_generation` and `should_cancel` parameters to `run_generations`, defaulting to no-ops
    - Check `should_cancel()` once per generation boundary, after `_COMPLETE` is written
    - Map `BudgetExceeded` to exit code 2 and `GenerationAborted` to exit code 1, persisting Budget_Guard state
    - Keep the `_COMPLETE` marker as the last file written for a generation
    - _Requirements: 3.4, 4.1, 4.2, 4.3, 5.1, 5.2, 12.2, 12.3_

  - [x] 1.3 Rewrite the `cmd_*` functions in `cli.py` as thin wrappers over `service.py`
    - Print `result.message` or error output and return `result.exit_code`
    - Preserve the existing `CliError` and `ConfigError` to exit-code mapping in `main()`
    - _Requirements: 12.1, 12.2, 12.4_

  - [x]* 1.4 Write property test for experiment name validation
    - **Property 1: Experiment name validation rejects the same inputs everywhere**
    - **Validates: Requirements 2.4**

  - [x]* 1.5 Write property test for preflight failure enumeration
    - **Property 13: Preflight failures always block the job and enumerate every failed check**
    - **Validates: Requirements 6.1, 6.2**

  - [x]* 1.6 Write property test for `init` rejection without side effects
    - **Property 3: `init` is rejected without side effects when already initialized**
    - **Validates: Requirements 2.6**

- [x] 2. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise. The existing `tests/test_cli.py` must pass with no assertion changes.

- [x] 3. Config parsing and printing
  - [x] 3.1 Add the inline-dict path for `init` and confirm parse errors name the offending field
    - Route `config_json` through `config_from_dict` and `config_path` through `load_config`, both into `service.init_experiment`
    - Ensure `ConfigError` messages name at least one offending field
    - Ensure the `config.json` snapshot serialization is idempotent after one parse
    - _Requirements: 7.1, 7.2, 7.3, 7.5_

  - [x]* 3.2 Write property test for config round-trip
    - **Property 16: Experiment_Config round-trips through parse/print/parse**
    - Extend `tests/strategies.py` with a valid `ExperimentConfig` strategy if needed
    - **Validates: Requirements 7.4, 7.5**

  - [x]* 3.3 Write property test for invalid config field naming
    - **Property 17: Invalid `experiment.yaml` always names the offending field**
    - **Validates: Requirements 7.2**

- [x] 4. Progress recording and dry-run guarantees
  - [x] 4.1 Implement Progress_Record writing in `service.py`
    - Build a `GenerationEvent` and a progress writer using `util.append_jsonl(..., mask=True)`
    - Write `<runs-dir>/<experiment>/progress.jsonl` at the start and end of every generation, with all fields from Requirement 8.1 and a UTC ISO 8601 timestamp
    - Legacy_CLI never passes the callback, so its output files stay byte-identical
    - _Requirements: 3.6, 8.1, 8.2_

  - [x] 4.2 Verify dry-run mode uses fake runners, skips preflight and makes no network calls
    - Wire `dry_run=True` to `make_dry_runner` and `dry_run_scorer`
    - Skip the `KIRO_API_KEY` and `kiro-cli` checks when `dry_run` is true
    - _Requirements: 11.1, 11.2, 11.3_

  - [x]* 4.3 Write property test for progress records at generation boundaries
    - **Property 7: A Progress_Record is written at the start and end of every generation**
    - **Validates: Requirements 3.6**

  - [x]* 4.4 Write property test for resume from the first incomplete generation
    - **Property 8: `resume` always continues from the first incomplete generation, from either interface**
    - **Validates: Requirements 4.3, 4.4, 4.5**

  - [x]* 4.5 Write property test for dry-run determinism and byte-identity
    - **Property 9: Dry-run determinism and cross-interface byte-identity**
    - Extend the pattern in `tests/integration/test_dry_run_e2e.py`
    - **Validates: Requirements 4.6, 11.4**

- [x] 5. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 6. Job manager
  - [x] 6.1 Create `evosteer/jobs.py` with `JobRecord` and `JobManager`
    - Implement `start`, `status`, `cancel`, `running_job_for`, `recover_on_startup`
    - Run one daemon thread per job with a `threading.Event` cancellation flag
    - Persist `jobs.json` per experiment using `util.atomic_write`
    - Reject a second job for the same experiment, naming the running job id
    - Mark jobs left `running` by a dead pid as `failed` with reason `interrupted` on startup
    - Map `ServiceResult` exit codes to `succeeded`, `failed`, `budget_exhausted`, `cancelled`
    - Catch unexpected exceptions in the thread, mask the message and set `failed` with `internal_error`
    - Compute `stalled` from time since the last Progress_Record against a configurable threshold (default 60 minutes)
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.7, 4.7, 5.2, 9.4_

  - [ ]* 6.2 Write stateful property test for the job manager
    - **Property 4: Starting a job is non-blocking and idempotent-against-duplicate-launch**
    - Use `RuleBasedStateMachine` with a fake clock and fake budget guard
    - **Validates: Requirements 3.1, 3.5**

  - [ ]* 6.3 Write property test for cancellation
    - **Property 5: Cancellation always reaches a terminal, budget-consistent stop**
    - **Validates: Requirements 3.3, 3.4**

  - [ ]* 6.4 Write property test for crash recovery
    - **Property 6: Interrupted jobs are marked failed on restart, never silently resumed as running**
    - **Validates: Requirements 3.7**

  - [ ]* 6.5 Write property test for budget exhaustion
    - **Property 10: Budget exhaustion always yields a consistent, resumable stop**
    - **Validates: Requirements 5.2**

  - [ ]* 6.6 Write property test for stall detection
    - **Property 18: Stall detection is a pure function of elapsed time since the last Progress_Record**
    - **Validates: Requirements 9.4**

- [x] 7. MCP Tool_Server
  - [x] 7.1 Add the `mcp` dependency and create `evosteer/mcp_server.py` with the `FastMCP` app and shared guards
    - Add `mcp` to `pyproject.toml` as the only new runtime dependency
    - Implement the name guard, a response envelope helper (`status`, `error`, `exit_code`, `warnings`, `data`) and secret masking via `evosteer.util.mask_secret`
    - Read `KIRO_API_KEY` only from `os.environ`; never expose it as a tool parameter
    - Run `JobManager.recover_on_startup` before serving tools
    - Add a `python -m evosteer.mcp_server` entry point over stdio
    - _Requirements: 1.5, 2.4, 2.7, 6.3, 6.4, 12.5_

  - [x] 7.2 Implement the `init`, `report` and `experiment_status` tools
    - Typed parameters derive JSON Schemas with the same names and constraints as the CLI
    - `init` accepts `config_path` or `config_json`, and fails without changes if `config.json` exists
    - `report` returns the output directory path
    - Schema violation errors list every violated constraint
    - _Requirements: 2.1, 2.2, 2.3, 2.5, 2.6, 7.5, 8.6_

  - [x] 7.3 Implement the `run`, `resume`, `eval_heldout`, `job_status` and `cancel_job` tools
    - Reject `max_runs < 1` with a message stating the minimum, before any file is touched
    - Run preflight for non-dry-run requests and return exit code 3, one line per failed check
    - Start the job through `JobManager` and return the job id, `remaining_runs` (non-dry-run) and the local-sandbox warning when applicable
    - Report the generation at which a resumable experiment will continue
    - _Requirements: 2.1, 3.1, 3.2, 3.3, 3.5, 4.7, 5.4, 5.5, 6.1, 6.2, 6.5, 11.1, 11.2_

  - [ ]* 7.4 Write property test for schema violation reporting
    - **Property 2: Tool schema violations are reported exhaustively**
    - **Validates: Requirements 2.5**

  - [ ]* 7.5 Write property test for `max_runs` rejection
    - **Property 11: `max_runs` below 1 is always rejected before any job starts**
    - **Validates: Requirements 5.4**

  - [ ]* 7.6 Write property test for remaining budget reporting
    - **Property 12: Remaining budget is reported correctly for every non-dry-run job start**
    - **Validates: Requirements 5.5**

  - [ ]* 7.7 Write property test for secret masking
    - **Property 14: `KIRO_API_KEY` never appears unmasked in any Tool_Server output**
    - **Validates: Requirements 6.3**

  - [ ]* 7.8 Write property test for the sandbox warning
    - **Property 15: Local-sandbox warning appears whenever the config requests it**
    - **Validates: Requirements 6.5**

  - [ ]* 7.9 Write unit and integration tests for the tools
    - Happy path for each tool, checking the result envelope shape
    - Spawn the real `mcp_server` subprocess and assert `tools/list` answers within 5 seconds
    - _Requirements: 1.5, 2.1, 2.7_

- [x] 8. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 9. Dashboard page
  - [x] 9.1 Create `evosteer/dashboard_routes.py` with `register_routes`
    - Read `progress.jsonl` via `parse_jsonl_file` and `generation.json` via `parse_json_file`; never write
    - Return fitness per generation and budget usage for one experiment, selected by query parameter
    - Return `"-"` for missing values, plus a `warnings` array for parse problems, never a 500
    - _Requirements: 8.4, 8.5_

  - [x] 9.2 Add the dashboard UI entry and page definition under `dashboard/`
    - Define the page for the `/apps/evosteer` route: a fitness-per-generation chart and a budget bar
    - _Requirements: 8.4_

  - [ ]* 9.3 Write unit tests for the dashboard route
    - Cases: complete data, a missing field (expects `"-"`, not 0), and a corrupt `generation.json`
    - _Requirements: 8.4, 8.5_

- [x] 10. Crew manifest, agent definition and installer
  - [x] 10.1 Create `app.json` and `agents/evosteer-agent.json`
    - Manifest follows the design, with the `evosteer-tools` MCP entry using a `{PYTHON}` placeholder and the disabled nightly cron example
    - Agent JSON has `name`, `description`, `model`, `prompt`, `tools`; tools limited to `evosteer-tools/*` and read-only file access, with no shell
    - Prompt covers: asking before raising a budget cap, resume and status scheduling behavior, terminal-state notifications, memory save and search with the documented JSON shapes
    - _Requirements: 1.1, 1.2, 5.3, 6.6, 8.3, 9.1, 9.2, 9.3, 10.1, 10.2, 10.3_

  - [x] 10.2 Implement the install command (`evosteer crew-install`)
    - Compare the installed `evosteer.__version__` with `app.json["version"]`; on mismatch exit non-zero and print both versions
    - Copy the agent file and upsert the single `evosteer-tools` MCP entry by key, substituting `{PYTHON}`
    - A second run leaves the agents directory and MCP registration unchanged
    - _Requirements: 1.3, 1.4, 1.6_

  - [ ]* 10.3 Write tests for installer idempotency, version mismatch and agent file contents
    - Use a temporary agents directory; compare content hashes after two runs
    - Check the agent file has the required fields, no shell tool, and prompt memory shapes matching the design
    - _Requirements: 1.1, 1.4, 1.6, 6.6, 10.1, 10.3_

- [x] 11. Documentation
  - [x] 11.1 Add a README section for Crew_App
    - Steps to install the manifest, start the Gateway and run a dry-run experiment end to end
    - Reference for every tool: parameters, result fields and error codes
    - List the unverified day-one `experiment.yaml` values (Q1 to Q4) that need `KIRO_API_KEY` to confirm
    - _Requirements: 13.1, 13.2, 13.3_

- [x] 12. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Tasks marked with `*` are optional and can be skipped for a faster MVP
- Each task references specific requirements for traceability
- Checkpoints ensure incremental validation
- Property tests validate universal correctness properties from the design
- Unit tests validate specific examples and edge cases
- Requirements 9.1 to 9.3 and 10.1 to 10.3 describe agent behavior, which the agent prompt in task 10.1 implements; they are not unit-testable logic

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2"] },
    { "id": 2, "tasks": ["1.3"] },
    { "id": 3, "tasks": ["1.4", "1.5", "1.6"] },
    { "id": 4, "tasks": ["2"] },
    { "id": 5, "tasks": ["3.1"] },
    { "id": 6, "tasks": ["3.2", "3.3", "4.1"] },
    { "id": 7, "tasks": ["4.2"] },
    { "id": 8, "tasks": ["4.3", "4.4", "4.5"] },
    { "id": 9, "tasks": ["5"] },
    { "id": 10, "tasks": ["6.1"] },
    { "id": 11, "tasks": ["6.2", "6.3", "6.4", "6.5", "6.6", "7.1"] },
    { "id": 12, "tasks": ["7.2"] },
    { "id": 13, "tasks": ["7.3"] },
    { "id": 14, "tasks": ["7.4", "7.5", "7.6", "7.7", "7.8", "7.9"] },
    { "id": 15, "tasks": ["8"] },
    { "id": 16, "tasks": ["9.1", "10.1"] },
    { "id": 17, "tasks": ["9.2", "9.3", "10.2"] },
    { "id": 18, "tasks": ["10.3", "11.1"] },
    { "id": 19, "tasks": ["12"] }
  ]
}
```
