# Implementation Plan: Evolving Steering Docs

## Overview

The `evosteer` package is built in Python 3.11+ (pytest, hypothesis, pyyaml, matplotlib, optional Docker) on a Windows host, following the build order from the design:

1. `runner` + `scorer` on one task, verifying the headless loop end to end and answering the day-one questions (Q1 agent/model flags, Q2 credit output, Q3 isolated HOME/USERPROFILE auth, Q4 canary steering load).
2. Baseline vs. hand-written steering feasibility test.
3. `genome` + `evaluate` with caching and the budget guard.
4. `evolve` with structural mutation only, plus the generation loop, `--dry-run` and `resume`.
5. LLM-guided `mutator`.
6. `report`, held-out evaluation and polish.

Tasks 13.8 to 13.22 add cooperative run control (Requirement 25 and Design Component 11, `runctl.py`): the `--runs-dir` option, the `run.lock` file, the `STOP_REQUESTED` stop file, the stop signal wired through the budget guard, evaluator, mutator and main loop, and the fixed exit-code table (0 to 4). These tasks supply the interface the training-progress-dashboard spec depends on. They extend the existing generation-loop and CLI tasks without renumbering them, and run before the LLM mutator step.

A `FakeRunner` is built in step 1 so every later step is testable offline without spending credits. Tests that need real kiro-cli carry the `kiro` pytest marker and skip when `KIRO_API_KEY` is unset. Hypothesis property tests live in `tests/properties/test_pNN_*.py`, one file per design property; shared strategies (`pools()`, `genomes()`, `seeds()`, `fitness_maps()`) live in `tests/strategies.py`, and later property tasks define any extra strategies inside their own test file. Benchmark tasks stay small: each template under ~200 lines, 5–15 hidden tests, solvable in under ~3 minutes.

## Tasks

- [x] 1. Set up project structure and shared helpers
  - [x] 1.1 Create package skeleton, test configuration and I/O helpers
    - Create `pyproject.toml` (package `evosteer`, Python ≥ 3.11, dependencies pytest, hypothesis, pyyaml, matplotlib; `evosteer` console entry pointing to `evosteer.cli:main`)
    - Create `evosteer/__init__.py` and empty module files for `genome`, `tasks`, `sandbox`, `runner`, `scorer`, `evaluate`, `evolve`, `mutator`, `report`, `cli`, `config`
    - Create `tests/conftest.py` registering the `kiro` marker (skipped unless `KIRO_API_KEY` is set) and Hypothesis profiles `dev` (low examples) and `ci` (high examples), selected by `HYPOTHESIS_PROFILE`
    - Implement `evosteer/util.py`: `atomic_write(path, text)` (temp file in same dir, `os.replace`, `\n` newlines), `append_jsonl(path, obj)` under a process-local lock writing one complete line, `read_jsonl(path)` that skips an unparseable last line with a warning naming the file, `sha256_hex`, canonical JSON dump (sorted keys, compact separators), and `mask_secret(text)` replacing the `KIRO_API_KEY` value with one fixed mask string
    - _Requirements: 3.6, 3.8, 12.7, 16.9, 16.10, 20.4, 24.1, 24.2_

  - [x] 1.2 Write unit tests for util helpers
    - `atomic_write` leaves previous content when the replace step is interrupted (monkeypatch `os.replace` to raise)
    - Concurrent `append_jsonl` from several threads yields only complete, parseable lines
    - `read_jsonl` skips a truncated last line and warns; `mask_secret` masks every occurrence and is a no-op when the key is unset
    - _Requirements: 3.8, 16.9, 16.10, 20.4, 24.2_

- [x] 2. Benchmark task loading and the first task
  - [x] 2.1 Implement `evosteer/tasks.py`
    - `Task` dataclass, `load_task`, `load_tasks(tasks_dir, split=None)` ordered by task id, `tree_hash` over sorted relative POSIX paths and file bytes (independent of listing order and mtimes)
    - `task.yaml` defaults (`train`, 600, 120, None) and validation of `split`, `timeout_s`, `test_timeout_s`, `expected_tests`
    - Reject tasks missing `prompt.md`, `repo_template/` or `tests/`, and templates with a top-level `tests` path
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7, 4.8, 4.9, 4.10_

  - [x] 2.2 Create benchmark task `tasks/fizzbuzz-cli/`
    - `prompt.md`, small `repo_template/` (package stub plus README, no `tests/`), `tests/` with 8–10 hidden pytest tests, `task.yaml` with `split: train`, `expected_tests` set and a short `timeout_s`
    - _Requirements: 4.1, 4.2_

  - [x] 2.3 Write unit tests for task loading
    - Valid and invalid directories, defaults, invalid `task.yaml` fields, `tests` collision, split filtering and ordering
    - `content_hash` changes on add/remove/rename/edit and is stable across repeated loads
    - _Requirements: 4.3, 4.4, 4.6, 4.7, 4.8, 4.9, 4.10_

- [x] 3. Runner, run classification and FakeRunner
  - [x] 3.1 Implement runner data types and pure helpers in `evosteer/runner.py`
    - `RunResult`, `RunnerConfig` with the design defaults, `Runner` protocol
    - `build_command(cfg, agent, prompt)` producing `[binary, "chat", engine_flag, "--no-interactive", *trust_flags, agent_flag, agent, (model_flag, model), (stream-json flags), *extra_args, prompt]`; raise on empty prompt
    - `strip_ansi` (CSI and OSC), `parse_credits(text, pattern)` (first capture group or whole match, non-negative decimal, else None), stream-json `runError` → `error_type` extraction, `build_env(passthrough, base, overrides)` allow-list
    - `classify_run(r) -> RunStatus` with reasons `agent_timeout`, `throttled` (stderr markers or `error_type`), `exit_<code>`, or completed
    - _Requirements: 6.1, 6.2, 6.5, 6.8, 6.10, 6.11, 7.1, 7.2, 7.3, 8.1, 8.2, 8.3, 8.4, 8.5, 8.6_

  - [x] 3.2 Implement `KiroRunner.run` and fingerprint
    - Launch with `subprocess.Popen` (no shell) using `prefix + build_command(...)`, cwd = workdir, env from `build_env`
    - On timeout kill the process tree (`taskkill /T /F /PID` on Windows, process-group kill on POSIX), return `timed_out=True`, `code=None` with captured output
    - Measure wall-clock seconds; strip ANSI; parse credits only when `credit_regex` is set
    - Capture `kiro-cli --version` once at construction; fingerprint = hash of version, agent, model, engine flag
    - _Requirements: 6.2, 6.6, 6.7, 6.9, 7.1, 7.3_

  - [x] 3.3 Implement `FakeOutcome`, `FakeCall` and `FakeRunner` in `evosteer/runner.py`
    - `FakeRunner(script)` with fingerprint `fake-v1`; records the workdir listing (relative paths) before writing files, plus prompt and agent, in `calls`
    - Writes scripted files at relative paths (creating parents, overwriting), rejecting absolute or escaping paths before any write or call record
    - Returns scripted stdout/stderr/code/timed_out with `credits=None` and `seconds >= 0`
    - _Requirements: 21.2, 21.3, 21.4, 21.5, 21.6_

  - [x] 3.4 Write property test for prompt placement
    - **Property 20: Prompt is passed as one final argument**
    - **Validates: Requirements 6.1, 6.2**
    - File `tests/properties/test_p20_build_command.py`; prompts include shell metacharacters, quotes, newlines and flag-like text

  - [x] 3.5 Write property test for ANSI stripping
    - **Property 15: strip_ansi is idempotent and complete**
    - **Validates: Requirements 6.8**
    - File `tests/properties/test_p15_strip_ansi.py`

  - [x] 3.6 Write unit tests for runner helpers
    - `build_command` shapes for model/no model, text/stream-json, extra args; `parse_credits` with and without pattern; `classify_run` table including stdout-only throttle text; `build_env` excludes non-allow-listed vars; FakeRunner path-escape rejection
    - KiroRunner timeout path using a stand-in binary (a small Python script that sleeps) to check tree kill and `timed_out`
    - _Requirements: 6.5, 6.6, 7.1, 7.2, 7.3, 8.1, 8.2, 8.3, 8.4, 8.5, 21.6_

- [x] 4. Sandbox
  - [x] 4.1 Implement `IsolationConfig`, `Workspace` and `LocalSandbox` in `evosteer/sandbox.py`
    - `create`: copy `repo_template` into a new temp dir, write steering byte-for-byte to `.kiro/steering/evolved.md` and agent JSON to `.kiro/agents/evaluated.json`; never copy `tests/`; distinct directory per attempt
    - `install_hidden_tests`: remove any agent-created `tests/`, copy the hidden tests
    - `env`: allow-listed base env plus `HOME`/`USERPROFILE` pointing at a fresh empty per-attempt dir when `isolate_home` is on
    - `cleanup`: idempotent `rmtree` of workspace and fake home with a read-only-clearing retry (`onexc` on 3.12+, `onerror` on 3.11)
    - `preflight_leak_check`: error/warning for non-empty `~/.kiro/steering/` per `isolate_home` and `allow_global_steering`, and a report of the active isolation mode
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8, 5.10, 5.11, 5.12, 18.1_

  - [x] 4.2 Implement `DockerSandbox` in `evosteer/sandbox.py`
    - `command_prefix`: `docker run --rm --network <net> -v <ws>:/work -w /work -e KIRO_API_KEY <image>` (key passed by name only, never by value)
    - Reuse LocalSandbox create/install/cleanup; preflight reports Docker isolation
    - _Requirements: 5.6, 5.9, 24.3_

  - [x] 4.3 Write unit tests for sandbox
    - `create` excludes `tests/`; `install_hidden_tests` overwrites agent-written `tests/` with byte-identical files; `cleanup` twice does not raise and handles read-only files; leak check with a fake home containing steering (error, warning, isolated modes); Docker prefix shape contains no key value
    - _Requirements: 5.1, 5.3, 5.5, 5.7, 5.8, 5.9, 5.11, 24.3_

- [x] 5. Scorer
  - [x] 5.1 Implement `evosteer/scorer.py`
    - `Status`, `ScoreResult`, `parse_junit` (passed, failures+errors, skipped, up to 20 messages truncated to 500 chars), `compute_score(passed, failed, skipped, expected)` with `total = max(p+f+s, expected or 0)`
    - `score_workspace`: delete stale `.eval/junit.xml`, run `python -m pytest tests -q -p no:cacheprovider --junitxml=<ws>/.eval/junit.xml` through the sandbox prefix and env with `test_timeout_s`; map exit 3/4/missing file → `pytest_exit_<code>`, unparseable XML → `junit_unparseable`, timeout → `pytest_timeout`
    - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7, 9.8, 9.9_

  - [x] 5.2 Write unit tests for scorer
    - Fixture JUnit XML files under `tests/fixtures/junit/` (all pass, mixed, collection error, empty, malformed); exit-code mapping; zero collected with `expected_tests` scores 0.0 as OK; message truncation and cap
    - _Requirements: 9.3, 9.4, 9.5, 9.7, 9.8, 9.9_

- [x] 6. Day-one end-to-end loop (build step 1)
  - [x] 6.1 Write offline end-to-end loop test
    - File `tests/integration/test_loop_offline.py`: LocalSandbox + FakeRunner (writes a correct solution for `fizzbuzz-cli`) + `install_hidden_tests` + `score_workspace`; assert score 1.0, no hidden test path in the recorded listing, workspace deleted afterwards
    - _Requirements: 5.1, 5.2, 5.3, 5.7, 9.1_

  - [x] 6.2 Write opt-in real-Kiro day-one checks
    - File `tests/integration/test_dayone_kiro.py`, marker `kiro`, run with `pytest -m kiro`
    - Q1: the workspace-local `evaluated` agent is selected by `agent_flag` (and `model_flag` when a model is configured) and the run exits 0
    - Q4: a canary rule ("end your reply with the word CANARY") in `evolved.md` appears in the transcript
    - Q3: with `isolate_home` on, kiro-cli authenticates using only `KIRO_API_KEY` under the fake `HOME`/`USERPROFILE`
    - Q2: write the ANSI-stripped stdout/stderr tail to the pytest tmp output and report whether any credit-like text matches candidate patterns
    - Full loop: baseline steering on `fizzbuzz-cli`, classify, install hidden tests, score; print the result
    - _Requirements: 5.4, 6.1, 6.7, 6.9, 7.1, 8.4, 9.1, 18.2_

  - [x] 6.3 Record day-one findings in runner defaults and `experiment.yaml`
    - Update `RunnerConfig` defaults in `evosteer/runner.py` if the confirmed `agent_flag`/`model_flag`/`engine_flag` differ, and create `experiment.yaml` with the confirmed values, `credit_regex` (or null when credits are not printed) and `isolation.isolate_home` (false with Docker fallback noted if Q3 failed)
    - _Requirements: 6.3, 7.3, 5.4_

- [x] 7. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 8. Baseline vs. hand-written feasibility (build step 2)
  - [x] 8.1 Implement core of `evosteer/genome.py`
    - `Rule`, `RulePool` (`get`, `with_rules`), `GenomeLimits`, `Genome` with `genome_id` = SHA-256 of `rule_ids` only, `baseline_genome()`
    - `load_pool(path)` with file/entry errors (missing file, bad YAML, not a list, empty, missing fields), id regex, duplicate ids, empty/over-long text, `---` lines and normalized-duplicate text
    - `render_steering` (front matter, `# Project rules`, one bullet per rule, two-space continuation indent, `\n` only, single trailing newline, error on unknown id) and `parse_rendered` (error on missing front matter)
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.8, 1.10, 2.1, 2.2, 2.3, 2.4, 2.6, 2.7, 2.8_

  - [x] 8.2 Create the initial rule pool `rules.yaml`
    - 15–20 rules across `testing`, `workflow`, `style` and `tooling` categories, each within `max_rule_chars`, including the subset used by `hand_written`
    - _Requirements: 1.1, 1.9_

  - [x] 8.3 Add three more small train benchmark tasks
    - For example `tasks/csv-stats/`, `tasks/slugify-lib/`, `tasks/todo-json-store/`, each with `prompt.md`, small `repo_template/`, 5–15 hidden tests, and `task.yaml` (`split: train`, `expected_tests`)
    - _Requirements: 4.1, 4.2_

  - [x] 8.4 Implement `evosteer/config.py` and extend `experiment.yaml`
    - `ExperimentConfig`, `EvalConfig`, nested `RunnerConfig`/`IsolationConfig`/`GenomeLimits` parsed from YAML with all defaults; default `evaluated_agent` and `mutator_agent` dicts from the design
    - Validation collecting every violated field: `elite_k`, `p_llm`, `p_crossover`, `repeats`, `budget_max_runs`, `workers`, `max_retries` (0–10), `backoff_s ≥ 0`, empty `engine_flag`, `output_format`, invalid `credit_regex`, `budget_max_credits ≤ 0`, missing/non-list agent `tools`, mutator tools other than `read`, train task presence and train/heldout overlap, `hand_written` ids and validity, a top-level `KIRO_API_KEY` field (flagged for exit code 3)
    - `build_hand_written_genome(cfg, pool)`; add `hand_written`, pool path and tasks dir to `experiment.yaml`
    - _Requirements: 1.9, 1.11, 6.3, 6.4, 6.13, 7.5, 10.1, 10.3, 11.7, 18.2, 18.3, 18.4, 18.5, 19.1, 19.2, 19.4, 19.6, 24.1, 24.4_

  - [x] 8.5 Write opt-in feasibility test
    - File `tests/integration/test_feasibility_kiro.py`, marker `kiro`: evaluate the Baseline_Genome and the Hand_Written_Genome on all train tasks with 3 repeats using sandbox, KiroRunner and scorer in a simple sequential loop; print per-task and overall mean ± std; assert (or report clearly) whether hand-written beats baseline by more than the run-to-run spread
    - _Requirements: 1.8, 1.9, 2.1, 9.5_

  - [x] 8.6 Write shared Hypothesis strategies and the rendering property test
    - Create `tests/strategies.py` with `pools()` (5–40 rules, texts within limits, some multi-line), `genomes(pool, limits)`, `seeds()`, `fitness_maps(pop)` (including None means)
    - **Property 6: Rendering is invertible and deterministic**
    - **Validates: Requirements 2.1, 2.2, 2.3, 2.4, 2.5, 2.6**
    - File `tests/properties/test_p06_render.py`

  - [x] 8.7 Write unit tests for pool loading and rendering
    - File `tests/test_genome.py`: each `load_pool` error case names the offending id or position; snapshot of rendered output for a fixed genome; baseline render has zero bullets; unknown id and malformed front matter errors
    - _Requirements: 1.2, 1.3, 1.10, 2.6, 2.7, 2.8_

  - [x] 8.8 Write unit tests for config validation
    - File `tests/test_config.py`: defaults applied, every bound violation named in one error, agent `tools` checks, mutator read-only check, train/heldout overlap, `hand_written` errors, `KIRO_API_KEY` field detection
    - _Requirements: 1.11, 6.3, 6.4, 6.13, 7.5, 11.7, 18.3, 18.5, 19.1, 19.2, 19.4, 19.6, 24.4_

- [x] 9. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 10. Genome validation, persistence and the evaluator (build step 3)
  - [x] 10.1 Complete `evosteer/genome.py` with validation and persistence
    - `validate_genome` (total, never raises, one error per violated condition naming offending ids, baseline exempt from `min_rules` only)
    - `genome_to_json` / `genome_from_json` with `genome_id` re-check; `save_population(dir, generation, genomes, pool_additions)` via `atomic_write` with deterministic bytes; `load_population` with full structural validation and no partial results
    - _Requirements: 1.5, 1.6, 1.7, 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8_

  - [x] 10.2 Write property test for genome validation
    - **Property 19: Genome validation is total and exact**
    - **Validates: Requirements 1.5, 1.6, 1.7**
    - File `tests/properties/test_p19_validate.py` with an independent oracle predicate

  - [x] 10.3 Write property test for serialization
    - **Property 5: Serialization round-trips**
    - **Validates: Requirements 1.4, 3.2, 3.5**
    - File `tests/properties/test_p05_serialization.py`

  - [x] 10.4 Implement evaluator data types, cache and budget in `evosteer/evaluate.py`
    - `JobKey` with canonical-JSON `digest()`, `JobResult` (JSON round trip), `Fitness`, `aggregate` (mean/std over OK only, `harness_errors` count)
    - `JsonlCache` loading `cache.jsonl` (skipping a bad last line with a warning), in-memory index, `put` via locked `append_jsonl`
    - `BudgetGuard(max_runs, used, max_credits)` thread-safe `reserve(kind, gate=None)`: under the guard's lock call `gate()` first (it may raise `StopRequested`), then test the cap (raises `BudgetExceeded`), then increment and persist; an exception from either step leaves counters unchanged. Also `record_credits`, persistence to `budget.json` before the launch, `load`/`save` for resume
    - The `gate` parameter is plain `Callable[[], None] | None`, so this task does not depend on `runctl.py`; task 13.9 supplies the gate
    - _Requirements: 7.4, 7.6, 7.7, 10.6, 12.1, 12.2, 12.4, 12.6, 12.7, 12.8, 14.3, 14.4, 14.5, 14.8, 25.13_

  - [x] 10.5 Implement `run_job` in `evosteer/evaluate.py`
    - `EvalContext` bundling pool, sandbox, runner, scorer, cache, budget, generation dir, logger, agent JSON
    - Cache hit → return with no reservation, launch or workspace, append `results.jsonl` with `cached: true`
    - Per attempt: reserve, create workspace, run, save masked transcript `transcripts/<digest>-a<attempt>.txt` with header, record credits, classify, install hidden tests and score only when completed, cleanup in `finally`
    - Retry harness errors up to `max_retries` with `backoff_s * 2**attempt` plus jitter from an RNG seeded by the Job_Key; cache OK results only; append one `results.jsonl` line per job
    - _Requirements: 5.10, 8.7, 10.1, 10.2, 10.3, 10.4, 10.5, 11.1, 11.2, 11.3, 11.8, 11.9, 12.3, 12.4, 12.5, 14.1, 14.2, 24.2_

  - [x] 10.6 Implement `evaluate` with racing in `evosteer/evaluate.py`
    - Deduplicate by Genome_Id; schedule rounds by repeat index on a `ThreadPoolExecutor(workers)` with a semaphore for effective concurrency
    - `race_bounds` and `racing_survivors` (drop only strictly below the k-th lower bound, keep ≥ `min(k, n)`, no drops when scheduled ≤ k); set `eliminated`
    - Halve concurrency (min 1) when more than half a round is `throttled`; abort the generation when every result in a round is a harness error with the same reason
    - On `BudgetExceeded`: stop scheduling, let launched jobs finish, persist results and budget, re-raise. Use an `AbortCell` (set once under a lock, first writer wins) with a `guarded_job` wrapper so the exception raised is the first one observed; task 13.9 extends the cell to `StopRequested`
    - _Requirements: 10.7, 10.8, 11.4, 11.5, 11.6, 13.1, 13.2, 13.3, 13.4, 13.5, 13.6, 13.7, 14.6_

  - [x] 10.7 Write property test for caching
    - **Property 8: Cache prevents re-execution**
    - **Validates: Requirements 11.4, 11.5, 12.1, 12.2, 12.3, 12.4, 12.5**
    - File `tests/properties/test_p08_cache.py` (FakeRunner, tmp run dir, `max_examples=25`, `deadline=None`)

  - [x] 10.8 Write property test for the budget cap
    - **Property 9: Budget is a hard cap**
    - **Validates: Requirements 14.1, 14.2, 14.3, 14.4, 14.6**
    - File `tests/properties/test_p09_budget.py`; vary `max_runs`, workers, repeats and OK/harness-error mixes

  - [x] 10.9 Write property test for racing soundness
    - **Property 10: Racing is sound**
    - **Validates: Requirements 13.2, 13.3, 13.4, 13.5**
    - File `tests/properties/test_p10_racing.py` over score tables with a strict gap at position k

  - [x] 10.10 Write property test for score bounds and harness-error exclusion
    - **Property 11: Scores are bounded and harness errors never count**
    - **Validates: Requirements 9.5, 9.6, 10.5, 10.6**
    - File `tests/properties/test_p11_scores.py` covering `compute_score` and `aggregate`

  - [x] 10.11 Write property test for hidden-test invisibility
    - **Property 14: Hidden tests are invisible during the run**
    - **Validates: Requirements 5.2, 5.7, 11.1**
    - File `tests/properties/test_p14_hidden_tests.py` using generated task trees and FakeRunner listings

  - [x] 10.12 Write unit tests for the evaluator
    - File `tests/test_evaluate.py`: backoff wait determinism per Job_Key (sleep injected), transcript naming per attempt, `results.jsonl` fields and `cached` flag, throttle halving, same-reason abort, credit budget stop, truncated `cache.jsonl` line
    - _Requirements: 7.4, 10.3, 10.7, 10.8, 11.2, 11.8, 12.7_

- [x] 11. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 12. Evolutionary operators with structural mutation (build step 4)
  - [x] 12.1 Implement selection and initialization in `evosteer/evolve.py`
    - `sort_key`, `rank`, `select_elites`, `pick_best`, `tournament`, `generation_rng(seed, gen)` from SHA-256 of `"<seed>:<gen>"`, `init_population` (seeds first in order, filled with distinct valid random genomes)
    - _Requirements: 15.1, 15.2, 15.3, 15.7, 15.12_

  - [x] 12.2 Implement crossover, repair and structural mutation in `evosteer/evolve.py`
    - `crossover` (origin `crossover`, parents set, ids subset of union, repaired to validity), `repair`, `structural_mutate` with `add`/`remove`/`swap`/`move` filtered to legal operators, identity mutant when none is legal
    - _Requirements: 15.4, 15.5, 15.6_

  - [x] 12.3 Implement the mutator protocol and `breed`
    - In `evosteer/mutator.py`: `FailureSummary`, `MutationOutcome`, `Mutator` protocol (LlmMutator comes in step 5)
    - In `evosteer/evolve.py`: `breed` with `p_crossover`, `p_llm`, one main-RNG draw per LLM child for `sub_rng`, `fallback` origin when the mutator is absent or raises `BudgetExceeded`, returned pool extended by mutator rules, list of Mutation_Outcomes returned alongside children
    - `breed` makes the same number of main-RNG draws whatever the mutator returns, so a Mutation_Outcome with source `fallback` and reason `stopped` (returned by `LlmMutator`, task 15.2) passes through like any other fallback; `breed` needs no stop-specific code
    - _Requirements: 14.9, 15.8, 15.9, 15.10, 15.11, 17.9_

  - [x] 12.4 Write property test for mutation validity
    - **Property 1: Mutation preserves validity**
    - **Validates: Requirements 15.5, 15.6**
    - File `tests/properties/test_p01_mutation.py`

  - [x] 12.5 Write property test for crossover genes
    - **Property 2: Crossover uses only parents' genes**
    - **Validates: Requirements 15.4**
    - File `tests/properties/test_p02_crossover.py`

  - [x] 12.6 Write property test for elite survival
    - **Property 3: Elites survive**
    - **Validates: Requirements 15.2, 15.3, 16.5**
    - File `tests/properties/test_p03_elites.py`

  - [x] 12.7 Write property test for seeded determinism
    - **Property 7: Seeded determinism**
    - **Validates: Requirements 15.7, 15.8, 15.9**
    - File `tests/properties/test_p07_determinism.py` with deterministic fake mutators, an absent mutator and one raising `BudgetExceeded`

  - [x] 12.8 Write unit tests for evolve
    - File `tests/test_evolve.py`: ranking tie-breaks (null means last, shorter first, then id), tournament picks best of draws, `init_population` keeps seeds, fewer than k distinct genomes in `select_elites`
    - _Requirements: 15.1, 15.2, 15.3, 15.12_

- [ ] 13. Generation loop, CLI, run control, dry run and resume
  - [x] 13.1 Implement CLI skeleton, preflight and `init` in `evosteer/cli.py`
    - `argparse` commands `init`, `run`, `resume`, `report`, `eval-heldout` with the experiment name positional and `--runs-dir` (default `runs`); `run` and `resume` take `--generations` (1 to 1000) and `--max-runs`; `main` maps errors to exit codes 0/1/2/3 (code 4 and the full table come with task 13.11)
    - Amended by Requirement 25: use an `ArgumentParser` subclass whose `error()` prints the message and exits with 1 (argparse's default exit code 2 would collide with the budget code); `init` resolves the runs directory with `create=True` semantics. The shared `resolve_runs_dir` helper arrives in task 13.8, so until then this task keeps a local equivalent that 13.11 replaces
    - Preflight: `KIRO_API_KEY` presence and kiro-cli resolvability/`--version` (skipped in dry run), leak check (always), isolation mode report, LocalSandbox + `--trust-all-tools` warning once per invocation, `KIRO_API_KEY` config field → exit 3
    - `cmd_init`: validate config, refuse existing `config.json`, write masked `config.json`, `pool.json`, `gen_000/population.json` from `init_population` (seeded with hand-written genome when configured)
    - _Requirements: 5.5, 5.6, 6.12, 19.1, 19.2, 19.4, 19.5, 19.6, 19.7, 23.1, 23.2, 23.4, 23.5, 23.9, 24.1, 24.4, 25.1, 25.3, 25.18_

  - [x] 13.2 Implement `run_generations`, `cmd_run` and `--dry-run` in `evosteer/cli.py`
    - Per generation: load population, evaluate on train tasks, select elites, breed (mutator `None` for now), form next population (elites first, dedupe, fill with distinct structural mutants, error if impossible), write `generation.json`, next `population.json`, then `_COMPLETE` last
    - `BudgetExceeded` from the evaluator → persist and exit 2 with used count, cap and resume hint; from breeding → continue
    - `--dry-run`: FakeRunner with a deterministic script plus a dry-run scorer whose score is a pure function of rendered steering and task id, counted by the budget guard, writing the same artifacts
    - Amended by Requirement 25: `run_generations` is the function that task 13.10 extends with stop checks, and `cmd_run` becomes a `run_command` body in task 13.11 (lock, stop file, exit codes); write the commit sequence (`generation.json`, next `population.json`, `_COMPLETE`) as one uninterrupted block so 13.10 can exempt it from stop checks
    - _Requirements: 14.6, 14.7, 14.9, 16.1, 16.2, 16.3, 16.4, 16.5, 16.6, 16.7, 16.8, 21.1, 21.7, 21.8, 23.3_

  - [x] 13.3 Implement `cmd_resume` in `evosteer/cli.py`
    - Start after the highest `_COMPLETE` generation; rebuild pool from `pool.json` plus `pool_additions`; restore `budget.json` and apply `--max-runs` as the new total cap; `--generations` or the snapshot's `generations` as target
    - Exit 1 for a missing experiment or starting `population.json`, exit 2 when the budget is already exhausted, exit 0 when nothing remains; cached results reused when re-evaluating an incomplete generation
    - Amended by Requirement 25: `cmd_resume` runs as a `run_command` body (task 13.11), so a resume after a stop (stop file deleted) starts from the same generation boundary as after a budget stop; the exhausted-budget check raises `BudgetExceeded` so it maps to exit 2 through the shared table
    - _Requirements: 7.7, 20.1, 20.2, 20.3, 20.4, 20.6, 20.7, 20.8, 20.9, 25.17_

  - [x] 13.4 Write property test for monotone best fitness
    - **Property 4: Best-so-far is monotone under deterministic scoring**
    - **Validates: Requirements 16.11**
    - File `tests/properties/test_p04_monotone.py` running `run_generations` in dry-run mode on a tmp run dir

  - [x] 13.5 Write property test for population size
    - **Property 16: Population size is invariant**
    - **Validates: Requirements 15.1, 16.1, 16.2, 16.4**
    - File `tests/properties/test_p16_population_size.py`

  - [x] 13.6 Write property test for resume equivalence
    - **Property 17: Resume equivalence**
    - **Validates: Requirements 20.1, 20.2, 20.5**
    - File `tests/properties/test_p17_resume.py` comparing `population.json` bytes for straight vs. split runs

  - [x] 13.7 Write unit tests for the CLI
    - File `tests/test_cli.py`: exit codes for invalid config (no files written), existing experiment, missing key (3), leak (3), budget stop (2, no `_COMPLETE`), resume edge cases, dry run starts zero kiro-cli processes
    - _Requirements: 14.7, 19.1, 19.7, 20.6, 20.8, 21.1, 23.2, 23.3, 23.4, 23.5_

  - [ ] 13.8 Implement `evosteer/runctl.py` (standard library only)
    - Constants `EXIT_OK, EXIT_ERROR, EXIT_BUDGET, EXIT_PREFLIGHT, EXIT_STOPPED = 0, 1, 2, 3, 4`, `LOCK_NAME`, `STOP_NAME`, `LOCK_COMMANDS`; exceptions `StopRequested`, `CliError`, `PreflightError`, `LockError`, `LockHeldError(pid, started_at)`, `LockStaleError(path, reason)`; `StopRequested`, `BudgetExceeded` and `PreflightError` must not share a base class other than `Exception`
    - `RunLock` dataclass, `format_run_lock` (exactly `pid`, `started_at` as UTC ISO-8601, `command`), total `parse_run_lock` (None for empty, non-JSON, non-object or missing integer `pid`), `lock_path`, `stop_path`, `stop_requested`
    - `resolve_runs_dir(arg, create=False)`: relative paths resolve against the process working directory; missing or non-directory paths raise `CliError` naming the path, except `create=True` creates a missing directory
    - `is_pid_alive(pid)`: `os.kill(pid, 0)` on POSIX, `OpenProcess` plus `GetExitCodeProcess` via `ctypes` on Windows
    - `acquire_run_lock(exp_dir, command, now, is_alive, *, pid=None)`: refuse (live pid → `LockHeldError`, dead or unparseable → `LockStaleError`) before writing anything; otherwise write a complete temp file in the same directory (`open(tmp, "x")`, flush, fsync), publish with `os.link` (all-or-nothing), fall back to `os.rename` only on Windows, always unlink the temp file, retry once after losing a race; never remove or edit an existing lock
    - `release_run_lock(exp_dir, pid)`: remove the lock only if it parses and its `pid` equals `pid`; never raises; returns whether it removed
    - `interruptible_sleep(seconds, exp_dir, poll_s=1.0, *, sleep, clock)`: clamp `poll_s` to at most 1.0, check the stop file before every sleep, return True when cut short
    - `StopSignal` protocol, `FileStopSignal` (sticky: once it sees the file it stays set, even if the file is deleted later in the process), `FakeStopSignal` (`trigger()`, `trigger_after_checks(n)`, `wait()` advancing a fake clock); the orchestrator never creates or deletes `STOP_REQUESTED`
    - _Requirements: 23.10, 25.1, 25.2, 25.3, 25.5, 25.6, 25.7, 25.8, 25.10, 25.11, 25.13_

  - [ ] 13.9 Wire the stop signal into the budget guard, evaluator and retry waits
    - Add `EvalContext.stop` (a `StopSignal`) and `EvalContext.reserve(kind)`, which calls `budget.reserve(kind, gate=stop.check)`; route every launch site (`run_job` attempts and, later, the mutator) through it so the stop check and the reservation are one atomic step, with the stop gate running first when both conditions hold
    - Replace the retry backoff sleep in `run_job` with `ctx.stop.wait(seconds)`; a True result raises `StopRequested` after the workspace is cleaned up and records no Job_Result for that job
    - Extend `AbortCell` and `guarded_job` in `evaluate` to catch `StopRequested` as well as `BudgetExceeded`; check the stop signal before each racing round; cancel queued jobs, let launched jobs finish, persist results, cache entries and `budget.json`, then re-raise the first exception observed
    - Make no reservation after a stop is detected; honour every reservation made before detection
    - _Requirements: 14.6, 25.11, 25.12, 25.13_

  - [ ] 13.10 Add stop checks and the commit-sequence exemption to `run_generations`
    - Call `ctx.stop.check()` before each generation, after `evaluate` and after `breed` (a stop during breeding degrades mutator calls to fallbacks, so discard those children and breed them again on resume)
    - Keep the commit sequence (`generation.json`, next `population.json`, `_COMPLETE`) free of stop checks; a stop that appears during the commit is seen at the top of the next generation, which then exits with code 4 and writes nothing else except the lock removal
    - A `StopRequested` or `BudgetExceeded` in generation g writes no `generation.json`, no next `population.json` and no `_COMPLETE` for g; make the final evaluation after the last generation stop-aware in the same way
    - _Requirements: 16.7, 20.5, 25.12, 25.14, 25.17_

  - [ ] 13.11 Implement `run_command`, the exit-code mapping and the run-control options in `evosteer/cli.py`
    - `exit_code_for(exc)`: None → 0, `StopRequested` → 4, `BudgetExceeded` → 2, `PreflightError` → 3, any other exception including `KeyboardInterrupt` and `CliError` → 1; replace the local runs-dir helper from 13.1 with `resolve_runs_dir`
    - `run_command(command, args, body)` for `run`, `resume` and `eval-heldout` with this fixed startup order, where each failing step changes no file: validate arguments (`--generations` 1 to 1000, `--max-runs` integer ≥ 1) and resolve the runs dir; require the experiment and load the `config.json` snapshot (a `KIRO_API_KEY` field → `PreflightError`); refuse when `STOP_REQUESTED` exists (exit 1, message names the file); `acquire_run_lock` before the `kiro-cli --version` check and before any reservation; preflight (exit 3); the exhausted-budget check for `resume` (exit 2); run the body
    - Release the lock in a `finally` block with `release_run_lock(exp_dir, own_pid)` on every path; `init` and `report` never create a lock, and the lock is never written into a generation directory
    - Print the outcome message by class: a stop says the run is stopped and resumable; a budget stop gives the used count, the cap and the `resume` hint; leave `STOP_REQUESTED` in place; create the `FileStopSignal` for the experiment and pass it into the `EvalContext`
    - Convert `cmd_run` and `cmd_resume` into `run_command` bodies; add `--dry-run` and `--runs-dir` to `eval-heldout`
    - _Requirements: 14.7, 20.6, 23.1, 23.5, 23.10, 23.11, 24.4, 25.1, 25.2, 25.4, 25.8, 25.9, 25.12, 25.15, 25.18, 25.19_

  - [ ]* 13.12 Write unit tests for `runctl`
    - File `tests/test_runctl.py`: acquire and release against live, dead and unparseable locks with an injected `is_alive` (existing lock bytes unchanged afterwards); concurrent acquire from several processes; `FileStopSignal` latching; `FakeStopSignal`; `interruptible_sleep` with a fake clock; `resolve_runs_dir` for relative, missing and file paths; `is_pid_alive` for the current pid and a freshly exited child
    - _Requirements: 25.1, 25.2, 25.3, 25.5, 25.6, 25.7, 25.8, 25.11, 25.13_

  - [ ]* 13.13 Write unit tests for the CLI exit codes and run control
    - File `tests/test_cli_runctl.py`: the exit-code table for each exception class, parser usage errors exiting with 1, `--generations` and `--max-runs` range errors, a startup refusal (stop file present, lock held, bad runs dir) leaving the experiment tree unchanged, lock removal on each outcome, `eval-heldout` keeping partial `heldout/results.jsonl` and writing no `summary.json` after a stop
    - _Requirements: 23.5, 23.10, 23.11, 25.2, 25.8, 25.15, 25.16, 25.18_

  - [ ]* 13.14 Write property test for stop behaviour
    - **Property 22: A stop never reserves after detection**
    - **Validates: Requirements 25.11, 25.12, 25.13**
    - File `tests/properties/test_p22_stop_no_reserve.py` (FakeRunner, `FakeStopSignal` triggered after the k-th reservation, launch or backoff wait; `max_examples=25`, `deadline=None`). The clause about mutator calls returning `fallback` with reason `stopped` is covered once task 15.2 exists, in tasks 15.6 and 15.8

  - [ ]* 13.15 Write property test for stop-then-resume
    - **Property 23: Stop-then-resume equals an uninterrupted run**
    - **Validates: Requirements 20.5, 25.12, 25.14, 25.17**
    - File `tests/properties/test_p23_stop_resume.py`; trigger the stop from inside the FakeRunner script at a drawn call index and at generation boundaries, resume any number of times, compare `population.json` bytes and check the commit order

  - [ ]* 13.16 Write property test for lock exclusivity and ownership
    - **Property 24: Lock exclusivity and ownership**
    - **Validates: Requirements 25.4, 25.6, 25.7, 25.8**
    - File `tests/properties/test_p24_lock.py` (threads, plus a small `multiprocessing` check)

  - [ ]* 13.17 Write property test for lock removal on every exit path
    - **Property 25: The lock is removed on every exit path**
    - **Validates: Requirements 25.8, 25.9, 25.10, 25.12**
    - File `tests/properties/test_p25_lock_removed.py` over commands and outcomes (success, `BudgetExceeded`, `StopRequested`, `PreflightError`, arbitrary exception, `KeyboardInterrupt`)

  - [ ]* 13.18 Write property test for the lock file round trip
    - **Property 26: `run.lock` parse round trip and totality**
    - **Validates: Requirements 25.5, 25.7, 25.10**
    - File `tests/properties/test_p26_lock_parse.py`

  - [ ]* 13.19 Write property test for interruptible sleep
    - **Property 27: `interruptible_sleep` reacts within the poll interval**
    - **Validates: Requirements 25.11**
    - File `tests/properties/test_p27_interruptible_sleep.py` on a fake clock

  - [ ]* 13.20 Write property test for the exit-code mapping
    - **Property 28: The exit-code mapping is total and consistent**
    - **Validates: Requirements 23.5, 23.10, 23.11, 25.12, 25.18**
    - File `tests/properties/test_p28_exit_codes.py`, including the first-observed-wins interleaving of a stop and a budget exhaustion and the stop-first rule inside a single `reserve`

  - [ ]* 13.21 Write property test for startup refusals
    - **Property 29: Startup refusals change nothing**
    - **Validates: Requirements 25.1, 25.2, 25.3, 25.6, 25.7, 25.15, 25.18**
    - File `tests/properties/test_p29_startup_refusals.py` comparing the experiment tree (paths and bytes) before and after each refusal

  - [ ] 13.22 Write the stop-and-resume subprocess integration test (required, no credits)
    - File `tests/integration/test_stop_resume_subprocess.py`: add a test-only dry-run delay knob (environment variable read by the dry-run FakeRunner script, no effect when unset) so a run is long enough to interrupt
    - Launch `python -m evosteer.cli run <exp> --dry-run --runs-dir <tmp>` as a real subprocess; wait until the first `results.jsonl` line appears; create `STOP_REQUESTED`; assert exit code 4, no `_COMPLETE` in the partial generation directory, no `run.lock`, and `STOP_REQUESTED` still present
    - Start a second concurrent `run` on the same experiment while the first runs and assert exit 1 with the first still holding the lock
    - Delete the stop file, run `resume --dry-run`-equivalent to the same target generation, and compare every `population.json` byte-for-byte with an uninterrupted dry run of the same seed and config in a separate runs dir
    - _Requirements: 20.5, 21.8, 23.10, 23.11, 25.4, 25.6, 25.8, 25.12, 25.15, 25.17_

- [x] 14. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 15. LLM-guided mutator (build step 5)
  - [x] 15.1 Implement mutator parsing and prompt building in `evosteer/mutator.py`
    - `summarize_failures(results, max_items, tail_chars)`, `build_mutator_prompt` (rule ids and full texts, failure summaries, schema with numeric limits, JSON-only instruction)
    - `extract_json_object` (strip ANSI, fenced blocks then raw text, first `raw_decode` dict with `rules`), `validate_mutator_payload` (total, never raises), `payload_to_genome` (`llm-<sha8>` ids, `keep_id` reuse)
    - _Requirements: 17.2, 17.3, 17.4, 17.5, 17.6, 17.7_

  - [x] 15.2 Implement `LlmMutator.mutate` in `evosteer/mutator.py`
    - Reserve budget (kind `mutator`) through `budget.reserve("mutator", gate=stop.check)`; on `StopRequested` return a structural fallback with reason `stopped` without reserving or launching; create an empty temp dir containing only `.kiro/agents/mutator.json`, run agent `mutator` through the Runner, write masked `transcripts/mutator-<n>.txt`, delete the temp dir
    - Fallbacks with reasons `mutator_harness_error`, `no_json`, `schema: ...`, `genome: ...`; source `llm` only on success; only `BudgetExceeded` escapes
    - _Requirements: 14.1, 14.2, 17.1, 17.8, 17.9, 17.10, 17.12, 18.4, 18.6, 24.2, 24.3, 25.12, 25.13_

  - [x] 15.3 Wire the mutator into the generation loop in `evosteer/cli.py`
    - Build failure summaries from the generation's Job_Results per parent, construct `LlmMutator` (FakeRunner with scripted JSON replies in dry run), record every Mutation_Outcome source and reason in `generation.json`, persist new rules as `pool_additions`
    - _Requirements: 3.4, 16.6, 17.3, 17.11, 21.1_

  - [x] 15.4 Write property test for mutator parsing
    - **Property 12: Mutator parsing is total and noise-tolerant**
    - **Validates: Requirements 17.4, 17.5**
    - File `tests/properties/test_p12_mutator_parse.py`

  - [x] 15.5 Write property test for failure summaries
    - **Property 21: Failure summaries are filtered and bounded**
    - **Validates: Requirements 17.3**
    - File `tests/properties/test_p21_failure_summaries.py`

  - [x] 15.6 Write property test for LLM mutation validity
    - **Property 13: LLM mutation always yields a valid genome**
    - **Validates: Requirements 17.6, 17.8, 17.10**
    - File `tests/properties/test_p13_llm_mutation.py` with scripted stdout (valid, malformed, schema-violating, empty, harness error)

  - [x] 15.7 Write property test for pool growth
    - **Property 18: Pool only grows**
    - **Validates: Requirements 15.10, 17.7**
    - File `tests/properties/test_p18_pool_grows.py`

  - [x] 15.8 Write unit tests for the mutator
    - File `tests/test_mutator.py`: each fallback reason (including `stopped` with no reservation and no runner call once the stop signal is set), unknown `keep_id`, rationale over 1000 chars, mutator workdir contents seen by FakeRunner, transcript numbering in breed order, temp dir deleted
    - _Requirements: 17.1, 17.6, 17.8, 17.12, 18.6_

  - [x] 15.9 Write opt-in real-Kiro mutator check
    - File `tests/integration/test_mutator_kiro.py`, marker `kiro`: one real mutator call on a small parent genome returns a payload that validates or a logged fallback reason
    - _Requirements: 17.1, 17.4, 17.10_

- [x] 16. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 17. Report, held-out evaluation and polish (build step 6)
  - [x] 17.1 Add two small held-out benchmark tasks
    - For example `tasks/roman-numerals/` and `tasks/word-freq/` with `split: heldout`, 5–15 hidden tests and `expected_tests`
    - _Requirements: 4.1, 19.3, 19.4_

  - [x] 17.2 Implement `evosteer/report.py`
    - `load_history` from completed generations, `plot_fitness` (best/median/mean over non-null means, Agg backend, y in [0, 1]), `steering_diff` (unified diff, empty when identical), `heldout_table` (mean, std to 3 decimals, n)
    - `write_report`: `report.md` with total runs, credit total only when credits were parsed, harness-error rate per genome (n/a for zero jobs), LLM mutation share (n/a without calls), held-out table or a "not run" statement; `best_steering.md`; `diff.patch`; all via `atomic_write` with masking
    - _Requirements: 22.1, 22.2, 22.3, 22.4, 22.5, 22.6, 22.7, 22.8, 22.9, 22.10, 22.11, 24.2_

  - [x] 17.3 Implement `cmd_report` and `cmd_eval_heldout` in `evosteer/cli.py`
    - `report`: exit 1 without a completed generation, leaving existing report files unchanged
    - `eval-heldout`: best genome from the last completed `generation.json`, baseline and hand-written (when configured) on all held-out tasks with `--repeats` or `heldout_repeats`; write `heldout/results.jsonl` and `heldout/summary.json`; exit 1 before any launch when no held-out task or no completed generation; `--dry-run` support
    - Run `eval-heldout` as a `run_command` body (task 13.11) with the same `EvalContext` and stop signal: it takes the lock, checks the stop file between jobs, keeps the partial `heldout/results.jsonl` on a stop or budget error, writes no `summary.json` in that case, and exits with code 4 for a stop
    - _Requirements: 19.3, 22.12, 23.6, 23.7, 23.8, 21.1, 25.4, 25.16, 25.19_

  - [x] 17.4 Implement the optional guard hook
    - Add `isolation.guard_hook` to `config.py`; when on, `LocalSandbox.create` writes `.kiro/guard.py` and adds a `PreToolUse` hook to the evaluated agent JSON that denies tool calls whose paths resolve outside the workspace or under `tests/`, without failing the run
    - _Requirements: 18.1, 18.7, 18.8_

  - [x] 17.5 Apply secret masking to every artifact writer and log handler
    - Install a logging filter that masks the key in console and file logs; route transcripts, results, cache entries, config snapshots, mutator prompts/outputs and report outputs through `mask_secret`; confirm no argv, Docker prefix or workspace file contains the key value
    - _Requirements: 24.2, 24.3_

  - [x] 17.6 Write unit tests for the report
    - File `tests/test_report.py`: best-genome selection by ranking, empty diff for identical steering, held-out table presence/absence, n/a cases, credit total omission, overwriting earlier report files
    - _Requirements: 22.2, 22.5, 22.6, 22.7, 22.9, 22.10, 22.11_

  - [x] 17.7 Write dry-run end-to-end integration test
    - File `tests/integration/test_dry_run_e2e.py`: `init` → `run --dry-run --generations 2` → `eval-heldout --dry-run` → `report` over the small benchmark tasks; assert every expected artifact exists and `report.md` renders
    - _Requirements: 21.8, 22.1, 23.6, 23.7_

  - [x] 17.8 Write secret-leak test
    - File `tests/integration/test_secret_masking.py`: set a fake `KIRO_API_KEY`, have FakeRunner echo it to stdout/stderr and the mutator reply, run a dry-run experiment and report, then assert no file under the run directory and no captured log line contains the value
    - _Requirements: 24.2, 24.3_

- [x] 18. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Tasks marked with `*` are optional and can be skipped for a faster MVP.
- Tasks 6.2, 8.5 and 15.9 need real kiro-cli and `KIRO_API_KEY`; run them with `pytest -m kiro`. Task 6.3 depends on what 6.2 observes. Task 8.5 is the feasibility gate: if hand-written steering does not beat baseline by more than the run-to-run spread, redesign the benchmark tasks before paying for evolution.
- Tasks 13.8 to 13.11 (run control) are required; their tests 13.12 to 13.21 are optional, but the subprocess stop-and-resume test 13.22 is required because the dashboard's stop depends on it. It runs offline.
- Tasks 13.1 to 13.3, 10.4 and 10.6 were completed before Requirement 25 was added; their amended text lists the extra work that tasks 13.8 to 13.11 deliver, so they stay checked and keep their numbers.
- Everything else runs offline through `FakeRunner` and `--dry-run`, which count against the budget guard but spend no credits.
- Property tests reference design property numbers; pure properties use `max_examples=200`, engine-level ones (4, 8, 9, 13, 14, 16, 17, 22, 23, 25) use `max_examples=25` and `deadline=None`.
- Each task references specific requirements for traceability; checkpoints give incremental validation points between build steps.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2", "2.1", "3.1"] },
    { "id": 2, "tasks": ["2.2", "2.3", "3.2", "4.1"] },
    { "id": 3, "tasks": ["3.3", "3.4", "3.5", "4.2", "5.1"] },
    { "id": 4, "tasks": ["3.6", "4.3", "5.2", "6.1"] },
    { "id": 5, "tasks": ["6.2"] },
    { "id": 6, "tasks": ["6.3"] },
    { "id": 7, "tasks": ["8.1", "8.2", "8.3"] },
    { "id": 8, "tasks": ["8.4", "8.6", "8.7"] },
    { "id": 9, "tasks": ["8.5", "8.8"] },
    { "id": 10, "tasks": ["10.1", "10.4"] },
    { "id": 11, "tasks": ["10.2", "10.3", "10.5"] },
    { "id": 12, "tasks": ["10.6"] },
    { "id": 13, "tasks": ["10.7", "10.8", "10.9", "10.10", "10.11", "10.12"] },
    { "id": 14, "tasks": ["12.1"] },
    { "id": 15, "tasks": ["12.2", "12.6"] },
    { "id": 16, "tasks": ["12.3", "12.4", "12.5"] },
    { "id": 17, "tasks": ["12.7", "12.8", "13.1", "13.8"] },
    { "id": 18, "tasks": ["13.2", "13.9", "13.12", "13.16", "13.18", "13.19"] },
    { "id": 19, "tasks": ["13.3", "13.14"] },
    { "id": 20, "tasks": ["13.4", "13.5", "13.6", "13.7", "13.10"] },
    { "id": 21, "tasks": ["13.11", "13.15"] },
    { "id": 22, "tasks": ["13.13", "13.17", "13.20", "13.21", "13.22"] },
    { "id": 23, "tasks": ["15.1"] },
    { "id": 24, "tasks": ["15.2", "15.4", "15.5"] },
    { "id": 25, "tasks": ["15.3", "15.6", "15.7", "15.8"] },
    { "id": 26, "tasks": ["15.9", "17.1", "17.2", "17.4"] },
    { "id": 27, "tasks": ["17.3", "17.6"] },
    { "id": 28, "tasks": ["17.5"] },
    { "id": 29, "tasks": ["17.7", "17.8"] }
  ]
}
```
