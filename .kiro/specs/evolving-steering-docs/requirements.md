# Requirements Document

## Introduction

Evolving Steering Docs is a Python orchestrator (package `evosteer`) that runs an evolutionary algorithm over Kiro steering files. A candidate steering file is a Genome: an ordered list of rule ids drawn from a Rule_Pool. The Orchestrator renders each Genome to `.kiro/steering/evolved.md`, places the file in a fresh copy of a small benchmark repository, runs kiro-cli headlessly with a fixed evaluated agent, then installs hidden tests and scores the result by pytest pass rate. Scores drive elite selection, crossover, structural mutation and LLM-guided mutation through a second custom agent.

These requirements are derived from the approved design document (`design.md`). They cover the ten modules (genome, tasks, sandbox, runner, scorer, evaluate, evolve, mutator, report, cli), workspace isolation and hidden-test handling, harness-error retry semantics, the result cache, racing, the hard budget, resume, offline dry runs with a FakeRunner, the configurable handling of the open questions (agent, model and engine flags; optional credit parsing; home isolation), and a cooperative run control interface (Requirement 25): the `--runs-dir` option, a Run_Lock that prevents two Orchestrator processes on one experiment, a Stop_Request file that stops a run gracefully with the Stop_Exit_Code 4, and a fixed table of exit codes. The companion training-progress-dashboard spec depends on this interface.

## Glossary

- **Orchestrator**: The `evosteer` Python package as a whole.
- **Genome_Module**: `genome.py`; owns Rule, Rule_Pool, Genome, validation, rendering and JSON serialization.
- **Rule**: One steering rule with a stable id, text, category and origin (`pool` or `llm`).
- **Rule_Pool**: The mapping from rule id to Rule, loaded from `rules.yaml` and extended by LLM-authored rules.
- **Genome**: An ordered tuple of rule ids plus provenance fields (`parents`, `origin`).
- **Genome_Id**: The SHA-256 content hash of a Genome's `rule_ids`.
- **Genome_Limits**: The bounds `min_rules` (default 1), `max_rules` (default 12), `max_rule_chars` (default 600) and `max_total_chars` (default 4000).
- **Valid_Genome**: A Genome for which `validate_genome` returns an empty list against a given Rule_Pool and Genome_Limits.
- **Baseline_Genome**: The control Genome with empty `rule_ids` and `origin == "baseline"`.
- **Hand_Written_Genome**: The control Genome built from the pool ids listed in the `hand_written` config field.
- **Rendered_Steering**: The markdown text written to `.kiro/steering/evolved.md` for one Genome.
- **Task_Loader**: `tasks.py`; loads benchmark Task directories.
- **Task**: One benchmark directory containing `prompt.md`, `repo_template/`, `tests/` and an optional `task.yaml`.
- **Hidden_Tests**: The contents of a Task's `tests/` directory.
- **Task_Hash**: The SHA-256 content hash over a Task's prompt, template tree, tests tree and `task.yaml`.
- **Sandbox**: `sandbox.py`; the protocol and implementations (`LocalSandbox`, `DockerSandbox`) that create, prepare and delete Workspaces.
- **Workspace**: A disposable temporary directory used as the agent's working directory for one attempt.
- **Runner**: `runner.py`; the protocol that launches an agent and returns a Run_Result.
- **KiroRunner**: The Runner implementation that invokes kiro-cli.
- **FakeRunner**: The Runner implementation that returns scripted outcomes without invoking kiro-cli.
- **Run_Result**: The record of one agent launch: ANSI-stripped stdout and stderr, exit code, seconds, timeout flag, optional credits and optional error type.
- **Runner_Fingerprint**: A hash of the Runner configuration fields that change agent behaviour (kiro-cli version, agent, model, engine flag).
- **Scorer**: `scorer.py`; runs Hidden_Tests with pytest and computes a score.
- **Harness_Error**: A job outcome caused by infrastructure rather than agent behaviour: agent timeout, throttling, nonzero kiro-cli exit, or pytest infrastructure failure.
- **Evaluator**: `evaluate.py`; schedules jobs in parallel, applies the Result_Cache, retries, Racing and the Budget_Guard.
- **Job**: One evaluation of a (Genome, Task, repeat index) triple.
- **Job_Key**: The tuple (Genome_Id, task id, Task_Hash, repeat index, Runner_Fingerprint) identifying a Job.
- **Job_Result**: The outcome record of a Job, including status, score, seconds, attempts, credits, transcript path and failure messages.
- **Fitness**: The aggregate of a Genome's Job_Results: mean of OK scores, OK sample count, standard deviation, Harness_Error count and racing elimination flag.
- **Result_Cache**: The persistent store of OK Job_Results in `runs/<experiment>/cache.jsonl`.
- **Racing**: The Evaluator mode that stops scheduling Genomes that cannot reach the elite set.
- **Budget_Guard**: The thread-safe counter that caps subprocess launches (and, optionally, parsed credits).
- **Evolver**: `evolve.py`; pure selection, crossover, mutation and breeding functions with an injected random number generator.
- **Mutator**: `mutator.py`; the LLM-guided mutation component that drives the mutator agent.
- **Mutation_Outcome**: The Mutator result: a Genome, new Rules, a source (`llm` or `fallback`) and a reason.
- **Failure_Summary**: A truncated summary of one low-scoring OK Job_Result passed to the Mutator prompt.
- **Reporter**: `report.py`; produces the fitness plot, steering diff and held-out table.
- **CLI**: `cli.py`; the command-line entry points `init`, `run`, `resume`, `report` and `eval-heldout`.
- **Runs_Directory**: The directory given by the `--runs-dir` option (default `runs`), which contains one Experiment_Directory per experiment.
- **Experiment_Directory**: The directory `<runs-dir>/<experiment>/` holding all persisted state of one experiment.
- **Generation_Directory**: The directory `runs/<experiment>/gen_NNN/` for one generation.
- **Experiment_Config**: The resolved contents of `experiment.yaml`.
- **Evaluated_Agent**: The custom agent configuration written to `.kiro/agents/evaluated.json` in each Workspace.
- **Mutator_Agent**: The custom agent configuration written to `.kiro/agents/mutator.json` in the mutator working directory.
- **Run_Lock**: The file `<exp>/run.lock` in the top level of the Experiment_Directory, created by exclusive creation by the `run`, `resume` and `eval-heldout` commands, containing a JSON object with `pid`, `started_at` and `command`, which prevents two Orchestrator processes on one experiment.
- **Live_Pid**: A process id that identifies a running operating-system process at the time of the check.
- **Stop_Request**: The file `<exp>/STOP_REQUESTED` in the top level of the Experiment_Directory, whose existence asks the Orchestrator to stop gracefully.
- **Stop_Exit_Code**: The CLI exit code 4, returned when a run, resume or held-out evaluation ends because of a Stop_Request.

## Requirements

### Requirement 1: Rule pool and genome representation

**User Story:** As an experimenter, I want steering candidates represented as ordered lists of rule ids from a validated pool, so that evolutionary operators work on stable genes and provenance stays traceable.

#### Acceptance Criteria

1. WHEN a valid `rules.yaml` is loaded, THE Genome_Module SHALL create a Rule_Pool that contains exactly one Rule per entry, where each Rule has the entry's id, text and category and has origin equal to `pool`.
2. IF a rule id in `rules.yaml` is duplicated or does not match `^[a-z0-9][a-z0-9-]{0,63}$`, THEN THE Genome_Module SHALL raise an error that names the offending id and SHALL return no Rule_Pool.
3. IF a rule text in `rules.yaml` is empty, is longer than `max_rule_chars` characters, contains a line that equals `---` after leading and trailing whitespace is stripped, or equals another rule text after whitespace normalization (leading and trailing whitespace removed and every run of whitespace collapsed to one space), THEN THE Genome_Module SHALL raise an error that names the offending id and SHALL return no Rule_Pool.
4. THE Genome_Module SHALL compute the Genome_Id as a 64-character lowercase hexadecimal SHA-256 hash of the Genome's ordered `rule_ids`, so that two Genomes with equal `rule_ids` in the same order have equal Genome_Ids, two Genomes whose `rule_ids` differ in content or order have different Genome_Ids, and changes to `parents` or `origin` leave the Genome_Id unchanged.
5. THE Genome_Module SHALL return an empty error list from `validate_genome` exactly when all five conditions hold: every rule id is in the Rule_Pool, no rule id repeats, the rule count is between `min_rules` and `max_rules` inclusive, every rule text is at most `max_rule_chars` characters, and the sum of the character lengths of all rule texts is at most `max_total_chars`.
6. WHEN `validate_genome` receives a Genome whose `origin` equals `baseline`, THE Genome_Module SHALL exempt that Genome from the `min_rules` bound only, and SHALL still apply the other four conditions of criterion 5; a Genome with empty `rule_ids` and any other `origin` SHALL receive an error for violating `min_rules`.
7. WHEN `validate_genome` receives any Genome, Rule_Pool and Genome_Limits, including Genomes with unknown ids, repeated ids, empty lists or over-long lists, THE Genome_Module SHALL return a list of error strings without raising an exception, containing at least one error string for each violated condition of criterion 5 and naming the offending rule id for unknown-id, repeated-id and per-rule-length violations.
8. THE Genome_Module SHALL provide a Baseline_Genome with empty `rule_ids` and `origin` equal to `baseline`.
9. WHERE the `hand_written` config field lists pool ids, THE Orchestrator SHALL build a Hand_Written_Genome whose `rule_ids` equal those ids in the listed order.
10. IF `rules.yaml` does not exist, cannot be parsed as YAML, is not a list of entries, contains zero entries, or contains an entry that lacks an id, text or category, THEN THE Genome_Module SHALL raise an error that identifies the file and, where one exists, the offending entry position or id, and SHALL return no Rule_Pool.
11. IF the `hand_written` config field lists an id that is not in the Rule_Pool, or the resulting Hand_Written_Genome is not a Valid_Genome, THEN THE Orchestrator SHALL reject the Experiment_Config with an error that names each offending id or violated condition, before any Job is launched.

### Requirement 2: Steering rendering and parsing

**User Story:** As an experimenter, I want each genome rendered to a deterministic steering file that can be parsed back, so that the evaluated agent always sees exactly the intended rules.

#### Acceptance Criteria

1. WHEN a Valid_Genome is rendered, THE Genome_Module SHALL produce Rendered_Steering whose first three lines are `---`, `inclusion: always` and `---`, followed by the heading line `# Project rules`, followed by exactly one top-level list item per rule in `rule_ids` order, with no other top-level list items.
2. WHEN a rule text spans multiple lines, THE Genome_Module SHALL place the first line of the rule text on the rule's list item line and indent every continuation line by two spaces under that list item, so that no continuation line starts a new top-level list item.
3. THE Genome_Module SHALL produce Rendered_Steering that uses only `\n` line endings (containing no `\r` characters) on every operating system, ends with exactly one trailing `\n`, and has identical bytes across repeated calls with identical Genome and Rule_Pool inputs.
4. WHEN `parse_rendered` receives Rendered_Steering, THE Genome_Module SHALL return the list of rule texts in rendered order, with the two-space continuation indentation removed and the front matter and heading excluded.
5. FOR ALL Valid_Genomes, including the Baseline_Genome and Genomes whose rule texts span multiple lines, rendering then parsing SHALL return a list equal to the rule texts of the Genome's `rule_ids` in order (round-trip property).
6. WHEN the Baseline_Genome is rendered, THE Genome_Module SHALL produce Rendered_Steering containing the front matter and heading from criterion 1 and zero list items, and `parse_rendered` SHALL return an empty list for that output.
7. IF `render_steering` receives a Genome containing a rule id that is not in the Rule_Pool, THEN THE Genome_Module SHALL raise an error naming the missing rule id and return no Rendered_Steering.
8. IF `parse_rendered` receives text that does not begin with the `---` / `inclusion: always` / `---` front matter, THEN THE Genome_Module SHALL raise an error indicating that the front matter is missing or malformed.

### Requirement 3: Genome and population serialization

**User Story:** As an experimenter, I want genomes and populations stored as plain JSON, so that runs can be inspected, resumed and reported with simple file reads.

#### Acceptance Criteria

1. WHEN a Genome is serialized, THE Genome_Module SHALL emit a JSON object containing exactly the fields `rule_ids` (list of rule id strings in Genome order), `parents` (list of Genome_Id strings), `origin` (string) and `genome_id` (the Genome_Id computed from `rule_ids`).
2. FOR ALL Valid_Genomes, serializing then deserializing SHALL produce a Genome equal in `rule_ids` (same order), `parents` and `origin`, with the same Genome_Id (round-trip property).
3. IF a deserialized Genome's stored `genome_id` differs from the Genome_Id computed from its `rule_ids`, THEN THE Genome_Module SHALL raise a load error naming both the stored and the computed Genome_Id, and SHALL return no Genome.
4. WHEN a population is saved, THE Orchestrator SHALL write `population.json` in the Generation_Directory containing the generation number (integer ≥ 0), the serialized Genomes in population order and the Rules added to the Rule_Pool by LLM mutation, each with its id, text, category and origin.
5. FOR ALL saved populations, loading `population.json` SHALL reproduce the saved Genomes in the same order and a Rule_Pool equal to the base Rule_Pool plus the saved Rule additions (round-trip property).
6. THE Orchestrator SHALL produce byte-identical `population.json` content when saving the same generation number, Genomes and Rule_Pool additions twice, on any operating system.
7. IF `population.json` is not valid JSON, lacks the generation number, Genome list or Rule addition list, contains a Genome missing any of `rule_ids`, `parents`, `origin` or `genome_id`, or contains a Genome whose rule id is absent from the loaded Rule_Pool, THEN THE Orchestrator SHALL raise a load error identifying the file and the offending entry, and SHALL return no partially loaded population.
8. IF a save of `population.json` is interrupted before completion, THEN THE Orchestrator SHALL leave on disk either the complete previous content of `population.json` or no file, and never a partially written file.

### Requirement 4: Benchmark task loading

**User Story:** As an experimenter, I want benchmark tasks loaded from a fixed directory layout with a content hash, so that edits to a task invalidate stale results.

#### Acceptance Criteria

1. WHEN a Task directory is loaded, THE Task_Loader SHALL set the Task id to the directory name, read `prompt.md` as UTF-8 text, locate `repo_template/` and `tests/`, and read `split`, `timeout_s`, `test_timeout_s` and `expected_tests` from `task.yaml` when `task.yaml` is present.
2. WHERE `task.yaml` is absent or omits `split`, `timeout_s`, `test_timeout_s` or `expected_tests`, THE Task_Loader SHALL use `train`, 600 seconds, 120 seconds and no expected test count respectively.
3. IF a Task directory lacks `prompt.md`, `repo_template/` or `tests/`, THEN THE Task_Loader SHALL reject the Task with an error naming the missing path and return no Task.
4. IF a Task's `repo_template/` contains a `tests` file or directory at its top level, THEN THE Task_Loader SHALL reject the Task with an error stating that the path collides with Hidden_Tests and return no Task.
5. THE Task_Loader SHALL compute the Task_Hash as a SHA-256 hash over the contents of `prompt.md`, the relative paths and file contents of the `repo_template/` tree, the relative paths and file contents of the `tests/` tree, and the contents of `task.yaml` when present.
6. WHEN any file in a Task directory is added, removed, renamed or changes content, THE Task_Loader SHALL compute a different Task_Hash.
7. WHEN the same unchanged Task directory is loaded more than once, on the same or a different operating system, THE Task_Loader SHALL compute an identical Task_Hash each time, independent of file system listing order and file modification times.
8. WHEN `load_tasks` is called with a split value, THE Task_Loader SHALL return only Tasks whose `split` equals that value, ordered by Task id.
9. WHEN `load_tasks` is called without a split value, THE Task_Loader SHALL return every Task in the tasks directory, ordered by Task id.
10. IF `task.yaml` is not valid YAML, sets `split` to a value other than `train` or `heldout`, sets `timeout_s` or `test_timeout_s` to anything other than an integer of at least 1, or sets `expected_tests` to anything other than an integer of at least 1, THEN THE Task_Loader SHALL reject the Task with an error naming the Task id and the offending field.

### Requirement 5: Workspace isolation and hidden tests

**User Story:** As an experimenter, I want each attempt to run in a disposable workspace that cannot see hidden tests or global steering, so that fitness reflects only the candidate steering.

#### Acceptance Criteria

1. WHEN a Workspace is created for an attempt, THE Sandbox SHALL copy every file of the Task's `repo_template/` into a new, empty temporary directory, write the Rendered_Steering byte-for-byte to `.kiro/steering/evolved.md`, and write the Evaluated_Agent to `.kiro/agents/evaluated.json`, without copying any file from the Task's `tests/` directory.
2. THE Sandbox SHALL keep every Hidden_Tests file absent from the Workspace from Workspace creation until the Runner has returned for the attempt, so that a file listing of the Workspace taken while the Runner is running contains no path from the Task's `tests/` directory.
3. WHEN the Runner has returned for an attempt that is not a Harness_Error, THE Sandbox SHALL copy the Hidden_Tests to the Workspace `tests/` directory, removing any files the agent created at that path first, so that after the copy the Workspace `tests/` tree contains exactly the Hidden_Tests files with byte-identical contents.
4. WHERE `isolate_home` is enabled, THE Sandbox SHALL set `HOME` and `USERPROFILE` in the agent environment to a per-attempt directory that is empty when the Runner starts and differs from the directory of every other attempt, and SHALL pass every other variable of the `env_passthrough`-filtered base environment (Requirement 6.5), including `KIRO_API_KEY`, through unchanged.
5. IF `isolate_home` is disabled, `~/.kiro/steering/` contains one or more files, and `allow_global_steering` is false, THEN THE Sandbox preflight check SHALL return an error naming the `~/.kiro/steering/` directory, and THE CLI SHALL exit with code 3 before any Job is launched.
6. WHEN the preflight check runs, THE Sandbox SHALL report the active isolation mode as one of: home isolation enabled, home isolation disabled, or Docker isolation.
7. WHEN an attempt ends by any path, including a normal finish, a Harness_Error, or an exception raised during the attempt, THE Sandbox SHALL delete the Workspace directory and its isolated home directory, retrying deletion once after clearing read-only attributes if the first deletion fails.
8. WHEN cleanup is called on an already deleted Workspace, THE Sandbox SHALL return without raising an exception.
9. WHERE `DockerSandbox` is configured, THE Sandbox SHALL prefix agent and pytest commands with `docker run --rm` using the configured image and network, the Workspace mounted at `/work` as the working directory, and `KIRO_API_KEY` passed through.
10. IF the Runner has returned for an attempt that is a Harness_Error, THEN THE Sandbox SHALL leave the Hidden_Tests uncopied into that Workspace, and the attempt SHALL not be scored.
11. IF `isolate_home` is disabled, `~/.kiro/steering/` contains one or more files, and `allow_global_steering` is true, THEN THE Sandbox preflight check SHALL return a warning naming the `~/.kiro/steering/` directory and no error.
12. WHILE two or more attempts run concurrently, THE Sandbox SHALL give each attempt a distinct Workspace directory, so that no file written in one Workspace appears in another.

### Requirement 6: Kiro invocation

**User Story:** As an experimenter, I want kiro-cli invoked headlessly with pinned, configurable flags, so that runs are unattended, reproducible and adaptable to the actual CLI surface.

#### Acceptance Criteria

1. WHEN a command is built for a non-empty prompt, THE KiroRunner SHALL produce the argument list `[binary, "chat", engine_flag, "--no-interactive", *trust_flags, agent_flag, agent]`, followed by `model_flag model` only when `model` is non-null, followed by the output-format flags only when `output_format` is `stream-json`, followed by `extra_args` in configured order, followed by the prompt.
2. THE KiroRunner SHALL place the prompt as the last element of the argument list, exactly once, with the prompt text passed as a single unmodified element, and SHALL launch the subprocess without a shell so that shell metacharacters in the prompt are not interpreted.
3. WHEN the Experiment_Config is loaded, THE Orchestrator SHALL read `binary`, `engine_flag`, `agent_flag`, `model_flag`, `model`, `trust_flags`, `output_format`, `extra_args` and `env_passthrough` from the Experiment_Config, using the defaults `kiro-cli`, `--v3`, `--agent`, `--model`, null, (`--trust-all-tools`), `text`, () and (`KIRO_API_KEY`, `PATH`, `SYSTEMROOT`, `TEMP`, `TMP`) for omitted fields.
4. IF the configured `engine_flag` is empty, THEN THE Orchestrator SHALL reject the Experiment_Config with an error stating that the harness must be pinned, before any agent launch.
5. WHEN the agent environment is built, THE KiroRunner SHALL include exactly the variables named in `env_passthrough` that are set in the parent environment, plus the Sandbox overrides, and SHALL exclude every other parent environment variable.
6. IF an agent launch exceeds the Task's `timeout_s`, THEN THE KiroRunner SHALL kill the process tree, including child processes, and return a Run_Result with `timed_out` true, `code` null, and the stdout and stderr captured before the kill.
7. WHEN an agent process exits before the Task's `timeout_s`, THE KiroRunner SHALL return a Run_Result with `timed_out` false, `code` equal to the process exit code, and `seconds` equal to the wall-clock duration of the launch.
8. THE KiroRunner SHALL strip ANSI CSI and OSC escape sequences from stdout and stderr before returning a Run_Result, such that the returned text contains no `\x1b` escape sequences, stripping already stripped text returns it unchanged, and text without escape sequences is returned unchanged.
9. WHEN the KiroRunner starts, THE KiroRunner SHALL capture the `kiro-cli --version` output once and compute the Runner_Fingerprint from that output, the agent, the model and the engine flag, such that identical values give an identical Runner_Fingerprint and a change in any one of these values gives a different Runner_Fingerprint.
10. WHERE `output_format` is `stream-json`, THE KiroRunner SHALL set the Run_Result `error_type` to the `errorType` field of a `runError` record in stdout, and SHALL set `error_type` to null when stdout contains no `runError` record.
11. IF `build_command` receives an empty prompt, THEN THE KiroRunner SHALL raise an error indicating the prompt is empty without launching a subprocess.
12. IF the configured `binary` cannot be found or `kiro-cli --version` exits nonzero during the preflight check, THEN THE Orchestrator SHALL stop with an error naming the binary before any agent launch is counted by the Budget_Guard.
13. IF the configured `output_format` is a value other than `text` or `stream-json`, THEN THE Orchestrator SHALL reject the Experiment_Config with an error naming the invalid value.

### Requirement 7: Optional credit parsing

**User Story:** As an experimenter, I want credit usage parsed when the CLI exposes it and ignored otherwise, so that cost tracking works without depending on an undocumented output format.

#### Acceptance Criteria

1. WHERE `credit_regex` is configured, WHEN the ANSI-stripped stdout or stderr of a run contains a match for `credit_regex`, THE KiroRunner SHALL set the Run_Result `credits` to the numeric value of the first match, searching stdout before stderr and taking the first capture group when the pattern defines one, or the whole match otherwise.
2. WHERE `credit_regex` is configured, IF the run output contains no match for `credit_regex`, or the matched text cannot be parsed as a non-negative decimal number, THEN THE KiroRunner SHALL set the Run_Result `credits` to null without raising an exception and leave all other Run_Result fields unchanged.
3. WHERE `credit_regex` is not configured, THE KiroRunner SHALL set the Run_Result `credits` to null and SHALL NOT search the run output for credit values.
4. WHERE `budget_max_credits` is configured, WHEN the recorded credit total is greater than or equal to `budget_max_credits`, THE Budget_Guard SHALL raise `BudgetExceeded` on the next reservation and SHALL NOT launch the reserved subprocess.
5. IF `credit_regex` is configured and is not a valid regular expression, or `budget_max_credits` is configured with a value less than or equal to 0, THEN THE Orchestrator SHALL reject the Experiment_Config with an error naming the offending field before any subprocess is launched.
6. WHEN the Budget_Guard records the `credits` value of a Run_Result, THE Budget_Guard SHALL add the value to the credit total for every agent launch, including timed-out launches and other Harness_Error launches, and SHALL leave the credit total unchanged when the value is null.
7. WHEN the Budget_Guard state is persisted to `budget.json` and later reloaded on resume, THE Budget_Guard SHALL restore the same run count and credit total that were saved.

### Requirement 8: Run classification

**User Story:** As an experimenter, I want each agent run classified as completed or harness error, so that infrastructure failures are retried rather than scored.

#### Acceptance Criteria

1. IF a Run_Result has `timed_out` true, THEN THE Evaluator SHALL classify the run as a Harness_Error with reason `agent_timeout`, regardless of the Run_Result's exit code, `error_type` or stderr content.
2. IF a Run_Result has `timed_out` false and either has `error_type` equal to `ThrottlingException` or has stderr containing at least one of the case-sensitive substrings `ThrottlingException`, `THROTTLING`, `rate limit` or `429`, THEN THE Evaluator SHALL classify the run as a Harness_Error with reason `throttled`, regardless of the Run_Result's exit code.
3. IF a Run_Result has a nonzero exit code and is not classified as `agent_timeout` or `throttled`, THEN THE Evaluator SHALL classify the run as a Harness_Error with reason `exit_<code>`, where `<code>` is the decimal exit code (for example `exit_1` or `exit_3`).
4. WHEN a Run_Result has exit code 0, `timed_out` false, `error_type` not equal to `ThrottlingException`, and stderr containing none of the substrings listed in criterion 2, THE Evaluator SHALL classify the run as completed with an empty reason.
5. THE Evaluator SHALL check only the Run_Result's stderr and `error_type` for throttle markers, so a throttle substring that appears only in stdout SHALL NOT change the classification.
6. WHEN the Evaluator classifies any Run_Result, THE Evaluator SHALL return exactly one classification (completed or Harness_Error with one reason), SHALL NOT raise an exception, and SHALL return the same classification for identical Run_Result inputs.
7. WHEN a run is classified as completed, THE Evaluator SHALL install the Hidden_Tests in the Workspace and score the Workspace with the Scorer. IF a run is classified as a Harness_Error, THEN THE Evaluator SHALL record the attempt's Job_Result with status `harness_error` and the classification reason, and SHALL NOT install or run the Hidden_Tests for that attempt.

### Requirement 9: Test scoring

**User Story:** As an experimenter, I want hidden tests scored by pass fraction with infrastructure failures separated from agent failures, so that fitness is honest.

#### Acceptance Criteria

1. WHEN a Workspace is scored, THE Scorer SHALL run `python -m pytest tests -q -p no:cacheprovider --junitxml=<workspace>/.eval/junit.xml` from the Workspace root, through the Sandbox command prefix and Sandbox environment, with a timeout equal to the Task's `test_timeout_s` (default 120 seconds).
2. WHEN a Workspace is scored, THE Scorer SHALL delete any `.eval/junit.xml` file already present in the Workspace before launching pytest, so that only a JUnit XML file produced by the current pytest run is parsed.
3. WHEN pytest exits with any code other than 3 or 4 (including 0, 1, 2 for collection errors and 5 for no tests collected) and a parseable JUnit XML file is present, THE Scorer SHALL return an OK status with `passed`, `failed` (JUnit failures plus JUnit errors), `skipped`, `total` and `score` taken from the JUnit XML and criterion 5.
4. IF pytest exits with code 3 or 4, produces no JUnit XML file, produces JUnit XML that cannot be parsed, or runs longer than `test_timeout_s`, THEN THE Scorer SHALL return a Harness_Error status with a null score and a non-empty reason identifying the cause (`pytest_exit_<code>` for exit code 3 or 4 or a missing file, `junit_unparseable` for unparseable XML, `pytest_timeout` for a timeout).
5. THE Scorer SHALL compute `total` as `max(passed + failed + skipped, expected_tests or 0)` and `score` as `passed / total`, using 0.0 when `total` is 0, so that skipped tests and tests missing relative to `expected_tests` count as not passed.
6. WHEN the Scorer returns an OK status, THE Scorer SHALL return a score between 0.0 and 1.0 inclusive, equal to 1.0 only when `passed` equals `total` and `total` is greater than 0.
7. IF pytest collects zero tests, the JUnit XML is parseable, and `expected_tests` is set to a value greater than 0, THEN THE Scorer SHALL return an OK status with score 0.0 and `total` equal to `expected_tests`, and SHALL NOT classify the result as a Harness_Error.
8. WHEN the JUnit XML reports one or more failed or errored tests, THE Scorer SHALL include in the score result at most 20 failure messages, one per failed or errored test in JUnit order, each truncated to at most 500 characters.
9. WHEN the JUnit XML reports no failed or errored tests, THE Scorer SHALL return an empty failure message list.

### Requirement 10: Harness-error retry semantics

**User Story:** As an experimenter, I want harness errors retried with backoff and then excluded from fitness, so that timeouts and crashes do not masquerade as zero scores.

#### Acceptance Criteria

1. IF a Job attempt ends in a Harness_Error (from run classification or from the Scorer) and the number of retries already made for that Job is less than `max_retries` (an integer from 0 to 10, default 2), THEN THE Evaluator SHALL retry the whole Job in a newly created Workspace with a new agent run, so that a Job makes at most `max_retries + 1` attempts.
2. WHEN the Evaluator starts any Job attempt, including a retry, THE Evaluator SHALL reserve one run from the Budget_Guard before launching the agent, and IF the reservation raises `BudgetExceeded`, THEN THE Evaluator SHALL stop retrying that Job without launching the agent.
3. WHEN the Evaluator waits after failed attempt number `attempt` (0-based) before the next retry, THE Evaluator SHALL wait `backoff_s * 2**attempt` seconds (with `backoff_s` a non-negative number, default 30.0) plus a jitter value in the range 0 to `backoff_s` seconds, drawn from a random number generator seeded by the Job_Key, so that the same Job_Key and attempt always produce the same wait.
4. WHEN a Job attempt ends with OK status, THE Evaluator SHALL stop retrying that Job, record the Job_Result with OK status and `attempts` equal to the number of attempts made, and store the Job_Result in the Result_Cache.
5. IF the final allowed attempt of a Job ends in a Harness_Error, THEN THE Evaluator SHALL record the Job_Result with Harness_Error status, a null score, `attempts` equal to `max_retries + 1`, and the reason of the last attempt, and SHALL NOT store that Job_Result in the Result_Cache.
6. THE Evaluator SHALL compute Fitness `mean` as the arithmetic mean of the scores of OK Job_Results only, set `mean` to null when a Genome has no OK Job_Result, and set `harness_errors` to the count of that Genome's Job_Results with Harness_Error status.
7. WHEN more than half of the Jobs completed in a racing round have a final reason of `throttled`, THE Evaluator SHALL set the effective concurrency for the remaining Jobs of the current generation to half the current effective concurrency rounded down, with a minimum of 1, and log a message stating the old and new concurrency.
8. IF a racing round contains at least one Job and every Job_Result in that round has Harness_Error status with the same reason, THEN THE Evaluator SHALL abort the generation with a diagnostic naming that reason, persist the Job_Results recorded so far, and not mark the generation as complete.

### Requirement 11: Evaluation job lifecycle and parallelism

**User Story:** As an experimenter, I want jobs scheduled in parallel with clean workspaces and saved transcripts, so that evaluation is fast enough and every run is auditable.

#### Acceptance Criteria

1. WHEN a Job attempt finishes by any path (OK, Harness_Error, or a raised exception including `BudgetExceeded`), THE Evaluator SHALL delete the attempt's Workspace before the next attempt of that Job starts and before the Job_Result is returned or the exception propagates.
2. WHEN an agent launch returns, THE Evaluator SHALL save a transcript file named `<digest>-a<attempt>.txt` in the `transcripts/` subdirectory of the current Generation_Directory, where `<digest>` is the Job_Key digest (SHA-256 of the canonical Job_Key) and `<attempt>` is the 0-based attempt number, so that retries of the same Job never overwrite each other's transcripts. The file SHALL contain a header with the command arguments, exit code and elapsed seconds, followed by the ANSI-stripped stdout and stderr of the Run_Result.
3. WHEN a Job_Result is recorded, THE Evaluator SHALL set its transcript path to the `<digest>-a<attempt>.txt` transcript file of the Job's last attempt, relative to the Generation_Directory, and the referenced file SHALL exist.
4. WHEN a population is evaluated, THE Evaluator SHALL evaluate each distinct Genome_Id once, regardless of how many Genomes in the population share that Genome_Id, and return exactly one Fitness per distinct Genome_Id.
5. WHILE one `evaluate` call is running, THE Evaluator SHALL execute each (Genome_Id, Task, repeat index) triple at most once, where retries of a Harness_Error count as attempts of that single execution.
6. THE Evaluator SHALL run Jobs on a thread pool with `workers` threads, defaulting to 2, and SHALL never have more than `workers` Jobs (or the halved effective concurrency from Requirement 10) running at the same time.
7. IF the configured `workers` value is less than 1 or not an integer, THEN THE Orchestrator SHALL reject the Experiment_Config with an error naming the `workers` field before any Job is scheduled.
8. WHEN a Job finishes, including a Job served from the Result_Cache, THE Evaluator SHALL append exactly one line to `results.jsonl` in the Generation_Directory containing the Job_Key, Job_Key digest, status, score, seconds, attempts, credits, transcript path, failure messages, reason and a `cached` flag that is true only for Result_Cache hits.
9. WHILE multiple worker threads append to `results.jsonl` concurrently, THE Evaluator SHALL write each Job_Result as one complete, independently parseable JSON line with no interleaving of content from other lines.

### Requirement 12: Result caching

**User Story:** As an experimenter, I want completed results cached by content, so that elites and identical genomes are never paid for twice.

#### Acceptance Criteria

1. THE Evaluator SHALL compute the Job_Key digest as the SHA-256 of the UTF-8 encoded canonical JSON of the Job_Key with sorted keys and compact separators, expressed as a 64-character lowercase hexadecimal string.
2. WHEN any single Job_Key field (Genome_Id, task id, Task_Hash, repeat index or Runner_Fingerprint) changes while the other four fields stay the same, THE Evaluator SHALL compute a different digest, and WHEN all five fields are equal, THE Evaluator SHALL compute an identical digest.
3. WHEN the Result_Cache holds a Job_Result for a Job_Key, THE Evaluator SHALL return the cached Job_Result with zero Budget_Guard reservations, zero Runner launches and zero Workspace creations for that Job, and SHALL append the Job_Result to `results.jsonl` with the `cached` flag set to true.
4. WHEN a Job_Result has OK status, THE Evaluator SHALL append the Job_Result to the Result_Cache before the Job returns, so that a subsequent lookup with the same Job_Key in the same or a later run returns that Job_Result.
5. IF a Job_Result has Harness_Error status, THEN THE Evaluator SHALL leave the Result_Cache unchanged for that Job_Key, so that a later evaluation of the same Job_Key reserves budget and launches the Runner again.
6. WHEN the Evaluator starts for a generation or for a resumed run, THE Result_Cache SHALL load every complete entry from `cache.jsonl` in the Experiment_Directory, so that OK Job_Results from all earlier generations and runs are returned as cache hits.
7. IF the last line of `cache.jsonl` is truncated or cannot be parsed as JSON, THEN THE Result_Cache SHALL skip that line, emit a warning naming the file, and load all other entries.
8. WHILE several worker threads store OK Job_Results at the same time, THE Result_Cache SHALL write each Job_Result as one complete line of `cache.jsonl` that is not interleaved with any other entry.

### Requirement 13: Racing

**User Story:** As an experimenter, I want candidates that cannot reach the elite set dropped early, so that evaluation spend concentrates on contenders.

#### Acceptance Criteria

1. WHEN a population is evaluated, THE Evaluator SHALL deduplicate Genomes by Genome_Id and schedule Jobs in `repeats` rounds numbered 0 to `repeats - 1`, where round r contains exactly one Job per (surviving Genome, Task) pair with repeat index r, and round r+1 starts only after every Job of round r has produced a Job_Result.
2. THE Evaluator SHALL compute a Genome's racing lower bound as the sum of the Genome's OK scores divided by `|tasks| * repeats`, and its upper bound as that sum plus the number of the Genome's unrun or Harness_Error samples (each counted as 1.0), divided by `|tasks| * repeats`, so that both bounds lie in [0.0, 1.0] and the lower bound never exceeds the upper bound.
3. WHERE `racing` is enabled, WHEN round r completes with r less than `repeats - 1`, THE Evaluator SHALL compute bounds only for the Genomes still scheduled and SHALL stop scheduling every such Genome whose upper bound is strictly less than the k-th highest lower bound among them, where k is `elite_k`, keeping any Genome whose upper bound equals that value.
4. WHILE Racing is active, THE Evaluator SHALL keep at least `min(elite_k, number of distinct Genomes)` Genomes scheduled, and SHALL drop no Genome in a round where the number of scheduled Genomes is less than or equal to `elite_k`.
5. WHEN a Genome is dropped by Racing, THE Evaluator SHALL set the Genome's Fitness `eliminated` flag to true, SHALL compute the Genome's remaining Fitness fields from the Job_Results collected before the drop, and SHALL schedule no further Jobs for that Genome in the current evaluation.
6. IF `racing` is disabled or `repeats` equals 1, THEN THE Evaluator SHALL run every (Genome, Task, repeat index) Job for every distinct Genome and SHALL set the `eliminated` flag to false in every returned Fitness.
7. WHEN an evaluation finishes, THE Evaluator SHALL return exactly one Fitness per distinct Genome_Id in the population, with the `eliminated` flag set to false for every Genome that was still scheduled after the last round, and with no (Genome_Id, Task, repeat index) triple executed more than once.

### Requirement 14: Budget guard

**User Story:** As an experimenter, I want a hard cap on subprocess launches, so that a run cannot exceed the credits I allotted.

#### Acceptance Criteria

1. THE Evaluator and THE Mutator SHALL call `BudgetGuard.reserve` exactly once before every agent or mutator subprocess launch, including each retry attempt, with kind `agent` for Evaluator launches and kind `mutator` for Mutator launches.
2. IF `BudgetGuard.reserve` raises `BudgetExceeded`, THEN THE Evaluator and THE Mutator SHALL launch no subprocess and create no Workspace for that attempt.
3. IF a reservation would make the used count exceed `max_runs` (the `budget_max_runs` Experiment_Config value, default 300), THEN THE Budget_Guard SHALL raise `BudgetExceeded` and leave both the used count and the credit total unchanged, so that a reservation succeeds while the used count is below `max_runs` and fails once the used count equals `max_runs`.
4. WHILE multiple threads reserve concurrently, THE Budget_Guard SHALL grant at most `max_runs` successful reservations in total, and the used count SHALL equal the number of successful reservations.
5. WHEN a reservation succeeds, THE Budget_Guard SHALL persist the used count and credit total to `budget.json` in the Experiment_Directory before the corresponding subprocess launch, and WHEN a Run_Result with null `credits` is recorded, THE Budget_Guard SHALL leave the credit total unchanged.
6. WHEN `BudgetExceeded` is raised by the Evaluator during a generation, THE Orchestrator SHALL schedule no further Jobs, let Jobs whose subprocess has already launched finish, persist all completed Job_Results (including Result_Cache entries for OK Job_Results) and `budget.json`, and omit the `_COMPLETE` marker for that generation.
7. WHEN `BudgetExceeded` ends a run, THE CLI SHALL exit with code 2 and print a message stating the used count, the `max_runs` cap and that the run is resumable with `resume`.
8. WHEN a run starts without an existing `budget.json` in the Experiment_Directory, THE Budget_Guard SHALL start with a used count of 0 and a credit total of 0.
9. IF `BudgetExceeded` is raised during a Mutator call, THEN THE Orchestrator SHALL continue the run without exiting, and only a `BudgetExceeded` raised by the Evaluator SHALL end the run.

### Requirement 15: Evolutionary operators

**User Story:** As an experimenter, I want selection, crossover and structural mutation implemented as pure, seeded functions, so that the search is reproducible and every candidate is valid.

#### Acceptance Criteria

1. WHEN the initial population is created with `population_size` N (N ≥ 2) and a list of configured seed Genomes, THE Evolver SHALL return exactly N Genomes that are each a Valid_Genome against the given Rule_Pool and Genome_Limits, with every configured seed Genome present in the returned list in configured order.
2. THE Evolver SHALL return a ranking that contains each input Genome exactly once, ordered by Fitness mean descending, with unevaluated or null-mean Genomes placed after all Genomes that have a numeric mean, then by total rule text length ascending, then by Genome_Id ascending (lexicographic).
3. WHEN elites are selected with `elite_k` K, THE Evolver SHALL return the first K Genomes of the ranking that have distinct Genome_Ids, every one of which is a member of the input population, or every distinct Genome of the population in ranking order if the population contains fewer than K distinct Genome_Ids.
4. WHEN two Valid_Genomes are crossed over, THE Evolver SHALL return a Valid_Genome with `origin` equal to `crossover`, `parents` equal to the two parents' Genome_Ids, and rule ids that are a duplicate-free subset of the union of both parents' rule ids.
5. WHEN a Valid_Genome is structurally mutated, THE Evolver SHALL apply exactly one operator chosen from the legal subset, where `add` is legal only if the Genome has fewer than `max_rules` rules and an unused Rule_Pool rule fits within `max_total_chars`, `remove` is legal only if the Genome has more than `min_rules` rules, `swap` is legal only if an unused Rule_Pool rule fits within `max_total_chars` after the replacement, and `move` is legal only if the Genome has at least 2 rules, and SHALL return a Valid_Genome with `origin` equal to `mutation` whose rule ids are all in the Rule_Pool and whose rule count differs from the parent's by at most 1.
6. IF no structural mutation operator is legal for a Genome, THEN THE Evolver SHALL return a Genome with `rule_ids` identical to the parent's `rule_ids` and `origin` equal to `mutation`, without raising an error.
7. THE Evolver SHALL draw all randomness from the injected random number generator, and THE Evolver SHALL derive each generation's random number generator from the SHA-256 of `"<seed>:<generation>"`, so that two calls with the same seed and generation produce identical random sequences.
8. WHEN `breed` is called twice with the same seed, inputs and a deterministic Mutator, THE Evolver SHALL return identical children (same `rule_ids`, `parents` and `origin`, in the same order) and identical Rule_Pools.
9. WHEN `breed` selects LLM-guided mutation for a child, THE Evolver SHALL pass the Mutator a random number generator derived from exactly one draw of the main generator, and IF the Mutator is absent or raises a budget-exceeded error, THEN THE Evolver SHALL produce that child by structural mutation with `origin` equal to `fallback` and continue breeding without raising, so that the number of main-generator draws per child is independent of the Mutator outcome.
10. WHEN `breed` returns, THE Evolver SHALL return a Rule_Pool that contains every entry of the input Rule_Pool unchanged, plus any Rules added by the Mutator.
11. WHEN `breed` is called with `n_children` C (C ≥ 0), THE Evolver SHALL return exactly C children, each a Valid_Genome against the returned Rule_Pool and Genome_Limits, where each child is produced by crossover with probability `p_crossover` (otherwise from a single parent) and then mutated by the Mutator with probability `p_llm` (otherwise by structural mutation).
12. WHEN a tournament of `tournament_size` S is run, THE Evolver SHALL draw S Genomes from the input population using the injected random number generator and return the drawn Genome that ranks first under the ranking order of criterion 2.

### Requirement 16: Generation loop and persistence

**User Story:** As an experimenter, I want each generation's population, results and summary written atomically, so that runs survive crashes and elitism is guaranteed.

#### Acceptance Criteria

1. WHEN generation g completes breeding, THE Orchestrator SHALL form the population of generation g + 1 by placing the `elite_k` elites of generation g first, in elite rank order, followed by the `population_size - elite_k` children in the order breeding returned them. It SHALL then remove duplicate Genome_Ids, keeping the first occurrence.
2. WHEN duplicate removal leaves fewer than `population_size` Genomes, THE Orchestrator SHALL append structural mutants until the population holds exactly `population_size` Genomes. Each appended mutant SHALL be a Valid_Genome against the current Rule_Pool and Genome_Limits, and its Genome_Id SHALL differ from every Genome_Id already in the population.
3. IF the Orchestrator cannot produce enough distinct Valid_Genomes to fill the population to `population_size`, THEN THE Orchestrator SHALL stop the run with an error identifying generation g + 1. It SHALL write neither `population.json` for generation g + 1 nor the `_COMPLETE` marker for generation g, and it SHALL leave all previously written files unchanged.
4. WHEN `population.json` is saved, THE Orchestrator SHALL write exactly `population_size` Genomes. Every written Genome SHALL be a Valid_Genome against the Rule_Pool in effect for that generation, and no two written Genomes SHALL share a Genome_Id.
5. WHEN generation g completes, THE Orchestrator SHALL include the Genome_Id of every elite of generation g in the population of generation g + 1.
6. WHEN generation g completes, THE Orchestrator SHALL write `generation.json` to the Generation_Directory of generation g. The file SHALL contain the Fitness of every Genome evaluated in generation g, the Genome_Id with the highest Fitness mean, every Mutation_Outcome produced while breeding generation g, and the cumulative count of subprocess launches recorded by the Budget_Guard.
7. WHEN generation g completes, THE Orchestrator SHALL write `generation.json` for generation g and `population.json` for generation g + 1 before writing the `_COMPLETE` marker. The `_COMPLETE` marker SHALL be the last file written for generation g.
8. IF the Budget_Guard raises a budget-exceeded error during generation g, THEN THE Orchestrator SHALL persist the Job_Results that completed and the current budget counters. It SHALL NOT write the `_COMPLETE` marker for generation g, and it SHALL exit with an error indicating that the budget was exhausted.
9. THE Orchestrator SHALL write every JSON file by first writing a temporary file in the same directory as the target and then replacing the target with `os.replace`. If the process stops before `os.replace` returns, the target file SHALL keep its previous contents, or SHALL stay absent if it did not exist.
10. THE Orchestrator SHALL append to JSONL files while holding a process-local lock. Each append SHALL write exactly one complete JSON record terminated by a single newline, so that records appended concurrently by Evaluator worker threads never interleave within a line.
11. WHERE the Orchestrator runs with a FakeRunner whose score is a pure function of Genome content, THE Orchestrator SHALL produce a best training Fitness for generation g + 1 that is greater than or equal to the best training Fitness of generation g, for every generation g in the run. Best training Fitness is the highest Fitness mean among the Genomes of a generation.

### Requirement 17: LLM-guided mutation

**User Story:** As an experimenter, I want an LLM agent to rewrite rules using failure evidence, with strict validation and a structural fallback, so that guided search never produces an invalid candidate.

#### Acceptance Criteria

1. WHEN the Mutator runs, THE Mutator SHALL launch the Mutator_Agent through the Runner with agent name `mutator`, in a new empty temporary directory that contains only `.kiro/agents/mutator.json` and no Task files, Hidden_Tests or Workspace contents.
2. WHEN the Mutator builds a prompt, THE Mutator SHALL include the full text of every parent rule together with its rule id, every Failure_Summary passed in, the output schema with the numeric values of `max_rules` and `max_rule_chars` from the active Genome_Limits, and an instruction to reply with a single JSON object only.
3. WHEN Failure_Summaries are built from a set of Job_Results, THE Mutator SHALL include only Job_Results with status OK and a score below 1.0, keep at most `max_items` summaries ordered by ascending score, and truncate each transcript to its last `tail_chars` characters; IF no Job_Result qualifies, THEN THE Mutator SHALL produce an empty list of Failure_Summaries without raising an exception.
4. WHEN mutator output contains ANSI escape sequences, prose before or after the JSON, or fenced `json` blocks, THE Mutator SHALL strip the ANSI escape sequences and return the first JSON object, in order of appearance in the text, that decodes successfully and contains a `rules` key; IF no such object exists, THEN `extract_json_object` SHALL return None.
5. WHEN `extract_json_object` receives any string, including an empty string, or `validate_mutator_payload` receives any object, including None, non-dict values and dicts with wrong field types, THE Mutator SHALL return a result without raising an exception, where `validate_mutator_payload` returns an empty list for an accepted payload and a non-empty list of error descriptions for a rejected payload.
6. THE Mutator SHALL accept a payload only when `rules` is a list of 1 to `max_rules` entries, each entry has a string `text` of 1 to `max_rule_chars` characters and a `keep_id` that is either null or a rule id present in the parent Genome's `rule_ids`, and the optional `rationale` is a string of at most 1000 characters; THE Mutator SHALL reject any payload that violates one or more of these conditions.
7. WHEN a payload rule has a null `keep_id`, THE Mutator SHALL create a Rule with id `llm-` followed by the first 8 lowercase hex characters of the SHA-256 of the rule text and `origin` equal to `llm`, and WHEN a payload rule has a non-null `keep_id`, THE Mutator SHALL reuse the existing parent Rule with that id unchanged.
8. IF the mutator run is a Harness_Error, the output contains no JSON object with a `rules` key, the payload fails validation, or the resulting Genome is not a Valid_Genome, THEN THE Mutator SHALL return a structural mutant of the parent with source `fallback`, a non-empty reason identifying which of these four failures occurred, and a Rule_Pool to which no rules from that payload have been added.
9. IF `BudgetExceeded` is raised during a Mutator call, THEN THE Evolver SHALL catch it and use a structural mutant of the child with source `fallback` and reason `budget`, and THE Mutator SHALL not raise any exception type other than `BudgetExceeded` to its caller.
10. THE Mutator SHALL return a Genome that is a Valid_Genome against the returned Rule_Pool, with source `llm` only when the payload passed validation and the resulting Genome is a Valid_Genome, and with source `fallback` in every other case.
11. WHEN a generation completes, THE Orchestrator SHALL record the source and reason of every Mutation_Outcome produced in that generation in that generation's `generation.json`, with one entry per Mutator call.
12. WHEN a mutator run finishes, whether successful or a Harness_Error, THE Mutator SHALL write the mutator stdout and stderr to `transcripts/mutator-<n>.txt` in the current Generation_Directory, where `<n>` is a per-generation sequence number starting at 0 and assigned to Mutator calls in breed order, and SHALL delete the temporary mutator directory.

### Requirement 18: Agent configurations

**User Story:** As an experimenter, I want the evaluated and mutator agents defined with fixed, explicit configurations, so that only the steering varies between candidates.

#### Acceptance Criteria

1. WHEN the Sandbox creates a Workspace for a Job, THE Orchestrator SHALL write the Evaluated_Agent configuration from the Experiment_Config `evaluated_agent` field to `.kiro/agents/evaluated.json` in that Workspace, with byte-identical content for every Genome, Task and repeat index within one experiment.
2. THE Orchestrator SHALL include `file://.kiro/steering/**/*.md` in the Evaluated_Agent `resources` list, so that the Rendered_Steering at `.kiro/steering/evolved.md` is the only Workspace file that differs between candidates of the same Task.
3. IF the Evaluated_Agent or Mutator_Agent configuration has no `tools` key, or its `tools` value is not a list, THEN THE Orchestrator SHALL reject the Experiment_Config with an error naming the agent (`evaluated_agent` or `mutator_agent`) before creating any Workspace or launching any kiro-cli subprocess.
4. THE Orchestrator SHALL configure the Mutator_Agent with only read-only tools, defined as `tools` and `allowedTools` lists that contain no entry other than `read`.
5. IF the Mutator_Agent configuration `tools` or `allowedTools` list contains any entry other than `read`, THEN THE Orchestrator SHALL reject the Experiment_Config with an error naming `mutator_agent` and the offending entry, before launching any kiro-cli subprocess.
6. WHEN the Mutator launches the Mutator_Agent, THE Orchestrator SHALL run it in a newly created working directory that contains only `.kiro/agents/mutator.json`, with no Task files, Hidden_Tests or Workspace files.
7. WHERE `isolation.guard_hook` is enabled, THE Orchestrator SHALL add a `PreToolUse` hook to the Evaluated_Agent that denies every tool call referencing a path that resolves outside the Workspace root or under the Workspace `tests/` directory.
8. WHERE `isolation.guard_hook` is enabled, IF the guard hook denies a tool call, THEN THE Orchestrator SHALL leave the denied operation unexecuted and let the agent run continue, without counting the denial as a Harness_Error.

### Requirement 19: Experiment configuration

**User Story:** As an experimenter, I want the experiment configuration validated and snapshotted at init, so that misconfiguration fails fast and every run is reproducible.

#### Acceptance Criteria

1. IF `elite_k` is below 1 or not less than `population_size`, `p_llm` or `p_crossover` is below 0 or above 1, `repeats` is below 1, or `budget_max_runs` is below 1, THEN THE Orchestrator SHALL reject the Experiment_Config with an error message naming every field that violates its bound, and THE CLI SHALL exit with code 1 without creating or modifying any file in the Experiment_Directory.
2. IF the Task set loaded from `tasks_dir` contains zero Tasks in the `train` split, THEN THE Orchestrator SHALL reject the Experiment_Config with an error message indicating that no `train` Task exists, and THE CLI SHALL exit with code 1 without creating or modifying any file in the Experiment_Directory.
3. IF `eval-heldout` is requested and the Task set contains zero Tasks in the `heldout` split, THEN THE CLI SHALL exit with code 1 and an error message indicating that no `heldout` Task exists, before launching any subprocess or reserving any Budget_Guard capacity.
4. IF one or more task ids appear in both the `train` and `heldout` splits, THEN THE Orchestrator SHALL reject the Experiment_Config with an error message listing every overlapping task id, and THE CLI SHALL exit with code 1 without creating or modifying any file in the Experiment_Directory.
5. WHEN `init` runs with an Experiment_Config that passes all validation rules, THE CLI SHALL write to the Experiment_Directory `<runs-dir>/<experiment>/` (Requirement 25 criterion 1) a `config.json` snapshot of the resolved Experiment_Config including all defaulted fields, a `pool.json` snapshot of the base Rule_Pool loaded from `pool_path`, and `gen_000/population.json` holding exactly `population_size` distinct Valid_Genomes, and SHALL exit with code 0.
6. IF `runner.engine_flag` is set to an empty value, or the Evaluated_Agent or Mutator_Agent configuration lacks an explicit `tools` list, THEN THE Orchestrator SHALL reject the Experiment_Config with an error message naming the offending field, and THE CLI SHALL exit with code 1 without creating or modifying any file in the Experiment_Directory. An absent `runner.engine_flag` SHALL take the default from Requirement 6.3.
7. IF `init` runs for an experiment whose Experiment_Directory already contains a `config.json`, THEN THE CLI SHALL exit with code 1 and an error message indicating that the experiment already exists, leaving every existing file in the Experiment_Directory unchanged.

### Requirement 20: Resume

**User Story:** As an experimenter, I want to resume an interrupted or budget-capped run, so that completed work is reused and the result equals an uninterrupted run.

#### Acceptance Criteria

1. WHEN `resume` runs, THE CLI SHALL start from generation n + 1, where n is the highest-numbered Generation_Directory containing a `_COMPLETE` marker, or from generation 0 if no Generation_Directory contains a `_COMPLETE` marker. A Generation_Directory without a `_COMPLETE` marker counts as incomplete, whatever other files it holds.
2. WHEN `resume` runs, THE Orchestrator SHALL rebuild the Rule_Pool from the base pool snapshot (`pool.json`) plus the `pool_additions` recorded in each `population.json` from generation 0 up to and including the starting generation. Each rebuilt Rule SHALL have the same id, text, category and origin as when it was first recorded.
3. WHEN `resume` runs with `--max-runs`, THE Budget_Guard SHALL continue counting from the `used` value stored in `budget.json` and enforce the new `--max-runs` value as the cap on total subprocess launches across the original run and all resumes. Without `--max-runs`, THE Budget_Guard SHALL keep the previously recorded cap.
4. IF the last line of a JSONL file in the Experiment_Directory (`cache.jsonl` or a `results.jsonl`) cannot be parsed as a complete JSON record, THEN THE Orchestrator SHALL skip that line, keep all earlier lines, log a warning naming the file, and continue the resume.
5. WHILE the FakeRunner is deterministic, THE Orchestrator SHALL produce byte-identical `population.json` files for every generation 0 to G when it runs G generations straight through and when it runs j generations (0 < j < G) followed by `resume` to G, using the same seed and Experiment_Config. The same SHALL hold when the run is stopped by a Stop_Request after j generations, the Stop_Request file is deleted and `resume` continues to G (Requirement 25 criterion 17).
6. IF `resume` is invoked for an Experiment_Directory that does not exist, or whose starting generation has no `population.json`, THEN THE CLI SHALL exit with code 1 and an error message naming the missing item. IF the stored `used` value is already greater than or equal to the cap in effect, THEN THE CLI SHALL exit with code 2 and an error message stating that the budget is exhausted. In both cases THE CLI SHALL launch no subprocesses and leave every existing file in the Experiment_Directory unchanged.
7. WHEN `resume` re-evaluates a generation that has no `_COMPLETE` marker, THE Evaluator SHALL take OK Job_Results whose Job_Key is already in the Result_Cache from the cache without launching a subprocess or incrementing the Budget_Guard count. It SHALL launch subprocesses only for Jobs that are missing from the Result_Cache or that previously ended in a Harness_Error.
8. WHEN `resume` runs and every generation up to the requested target already has a `_COMPLETE` marker, THE CLI SHALL exit with code 0 and a message stating that no generations remain, launching no subprocesses.
9. WHEN `resume` or `run` runs without `--generations`, THE CLI SHALL use the `generations` value from the `config.json` snapshot as the target generation count. WHEN `resume` or `run` runs with `--generations`, THE CLI SHALL use that value as the target generation count (Requirement 25 criterion 18).

### Requirement 21: Dry run and FakeRunner

**User Story:** As a developer, I want the whole engine runnable offline with scripted results, so that I can test it without spending credits.

#### Acceptance Criteria

1. WHERE `--dry-run` is given to the `run` or `eval-heldout` command, THE CLI SHALL use the FakeRunner for every Evaluated_Agent and Mutator_Agent launch, start zero kiro-cli processes, and skip the `KIRO_API_KEY` presence check and the kiro-cli resolvability check while still running the global-steering leak check.
2. WHEN the FakeRunner is called with a working directory, prompt and agent name, THE FakeRunner SHALL invoke its script once with those three values and write each scripted file into the working directory at its relative path, creating missing parent directories and overwriting any existing file at that path.
3. WHEN the FakeRunner finishes applying a scripted outcome, THE FakeRunner SHALL return a Run_Result whose stdout, stderr, exit code and timeout flag equal the scripted values, whose credits are absent, and whose seconds value is greater than or equal to 0.
4. WHEN the FakeRunner is called, THE FakeRunner SHALL append exactly one call record, in call order, containing the working directory file listing as relative paths captured before any scripted files are written, the prompt, and the agent name.
5. THE FakeRunner SHALL report the Runner_Fingerprint `fake-v1`, so that Job_Keys produced under the FakeRunner differ from Job_Keys produced under the KiroRunner for the same Genome, Task and repeat index.
6. IF a scripted file path is absolute or resolves outside the working directory, THEN THE FakeRunner SHALL raise an error that names the offending path, write none of that outcome's files, and append no call record.
7. WHILE `--dry-run` is active, THE Budget_Guard SHALL count each FakeRunner call as one subprocess launch against `max_runs`, so that the hard-cap and resume behaviour match a non-dry run.
8. WHILE `--dry-run` is active, THE Orchestrator SHALL write the same Experiment_Directory artifacts as a non-dry run (`population.json`, `results.jsonl`, `generation.json`, transcripts and the `_COMPLETE` marker for each finished generation).

### Requirement 22: Reporting

**User Story:** As an experimenter, I want a report with a fitness plot, a steering diff and held-out results, so that I can judge whether evolution helped.

#### Acceptance Criteria

1. WHEN `report` runs and the Experiment_Directory contains at least one Generation_Directory with a `_COMPLETE` marker, THE Reporter SHALL write `report.md`, `fitness.png`, `best_steering.md` and `diff.patch` to `runs/<experiment>/report/`, creating the directory when it does not exist and replacing any files of the same names from an earlier `report` run.
2. THE Reporter SHALL select as the best Genome the first Genome in the ranking (Requirement 15.2) of the Fitness values recorded in `generation.json` of the highest-numbered Generation_Directory that has a `_COMPLETE` marker, which is the last generation that was scored; the ranking orders by Fitness mean descending, then by total rule text length ascending, then by Genome_Id ascending.
3. THE Reporter SHALL write `best_steering.md` with content identical to the Rendered_Steering of the best Genome.
4. THE Reporter SHALL plot best, median and mean training Fitness per generation in `fitness.png`, with one data point per series for each Generation_Directory that has a `_COMPLETE` marker, the generation number on the x axis, and Fitness from 0.0 to 1.0 on the y axis. Each statistic is computed only over Genomes in that generation whose Fitness mean is not empty.
5. THE Reporter SHALL write `diff.patch` as a unified diff from the Baseline_Genome Rendered_Steering to the best Genome Rendered_Steering. The file SHALL be empty when the two Rendered_Steering texts are identical.
6. WHEN held-out results exist in `runs/<experiment>/heldout/`, THE Reporter SHALL include in `report.md` a table with one row each for the Baseline_Genome, the Hand_Written_Genome (only when the `hand_written` config field is non-empty) and the best Genome. Each row SHALL show the mean, the standard deviation (both rounded to 3 decimal places) and the OK sample count from the held-out Fitness.
7. IF no held-out results exist in `runs/<experiment>/heldout/`, THEN THE Reporter SHALL omit the held-out table and SHALL include a statement in `report.md` that held-out evaluation has not been run, while still writing the other three output files.
8. THE Reporter SHALL include in `report.md` the total run count, equal to the number of subprocess launches recorded by the Budget_Guard for the experiment.
9. IF at least one credit value was parsed during the experiment, THEN THE Reporter SHALL include in `report.md` the sum of all parsed credits. Otherwise THE Reporter SHALL omit the credit total.
10. THE Reporter SHALL include in `report.md` the Harness_Error rate per Genome, computed as Harness_Error count divided by (OK sample count + Harness_Error count) and shown as a percentage. Genomes with zero recorded Jobs SHALL be shown as not applicable.
11. THE Reporter SHALL include in `report.md` the share of Mutator calls with source `llm`, computed as the number of Mutation_Outcomes with source `llm` divided by the total number of Mutation_Outcomes across all completed generations and shown as a percentage. The share SHALL be shown as not applicable when no Mutator calls occurred.
12. IF the Experiment_Directory does not exist or contains no Generation_Directory with a `_COMPLETE` marker, THEN THE CLI SHALL exit with code 1 and an error message indicating that no completed generation is available to report, and SHALL leave any existing files in `runs/<experiment>/report/` unchanged.

### Requirement 23: Command-line interface

**User Story:** As an experimenter, I want clear commands and exit codes, so that I can script runs and tell budget stops from failures.

#### Acceptance Criteria

1. THE CLI SHALL provide the commands `init`, `run`, `resume`, `report` and `eval-heldout`, each taking the experiment name as a required positional argument and the option `--runs-dir <path>` (Requirement 25), which together identify the Experiment_Directory `<runs-dir>/<experiment>/`.
2. WHEN a command completes all of its work without raising an error, THE CLI SHALL exit with code 0.
3. IF the Budget_Guard refuses a reservation because `budget_max_runs` (or `budget_max_credits`, when credit parsing is active) would be exceeded, THEN THE CLI SHALL let in-flight Jobs finish, persist their Job_Results and the budget counters to the Experiment_Directory, leave the partial generation without a `_COMPLETE` marker, and exit with code 2.
4. IF `KIRO_API_KEY` is missing outside a dry run, kiro-cli is not found outside a dry run, or the Sandbox preflight check returns an error, THEN THE CLI SHALL print a message naming each failed check to stderr and exit with code 3 before any Budget_Guard reservation is made and before any subprocess is launched.
5. IF a command fails for a reason other than budget exhaustion, preflight failure or a Stop_Request, including an invalid Experiment_Config, an unknown command, invalid arguments or a missing Experiment_Directory, THEN THE CLI SHALL print an error message identifying the cause to stderr and exit with code 1.
6. WHEN `eval-heldout` runs, THE CLI SHALL evaluate the Baseline_Genome, the Hand_Written_Genome (only when `hand_written` is non-empty) and the best Genome as defined in Requirement 22.2 (the first Genome in the ranking of the Fitness recorded in `generation.json` of the highest-numbered Generation_Directory that contains `_COMPLETE`), on every Task with split `heldout`, using the `--repeats` value if given and otherwise `heldout_repeats` (default 3, minimum 1).
7. WHEN `eval-heldout` finishes evaluating all Jobs, THE CLI SHALL write one Job_Result per line to `heldout/results.jsonl` and one Fitness entry per evaluated Genome to `heldout/summary.json` inside the Experiment_Directory.
8. IF `eval-heldout` runs and the Experiment_Config lists zero `heldout` Tasks or no Generation_Directory contains `_COMPLETE`, THEN THE CLI SHALL exit with code 1 without launching any subprocess and without writing `heldout/results.jsonl` or `heldout/summary.json`.
9. WHILE the CLI runs with `LocalSandbox` and `--trust-all-tools`, THE CLI SHALL print to stderr, once per command invocation and before the first agent launch, a warning that the local sandbox is not a security boundary.
10. THE CLI SHALL use exactly these exit codes: 0 for success, 1 for any other error, 2 for budget exceeded, 3 for preflight failure and 4 (Stop_Exit_Code) for a stop caused by a Stop_Request.
11. WHEN a command ends because of a Stop_Request, THE CLI SHALL exit with the Stop_Exit_Code 4 and SHALL print a message stating that the run is stopped and resumable (Requirement 25 criterion 12).

### Requirement 24: Secret handling

**User Story:** As an experimenter, I want the API key kept out of every artifact, so that sharing run directories does not leak credentials.

#### Acceptance Criteria

1. THE Orchestrator SHALL read `KIRO_API_KEY` only from the process environment and SHALL NOT read it from Experiment_Config, `rules.yaml`, `task.yaml` or any other file.
2. WHILE `KIRO_API_KEY` is set to a non-empty value, WHEN the Orchestrator writes any file under the Experiment_Directory (including transcripts, Run_Result stdout and stderr, Job_Results, Result_Cache entries, config snapshots, Mutator prompts and Mutator outputs, and Reporter outputs) or emits a log line to the console or a log file, THE Orchestrator SHALL replace every occurrence of the `KIRO_API_KEY` value with one fixed mask string that is the same in every artifact and does not contain the key value.
3. WHEN the KiroRunner or the Mutator launches a kiro-cli subprocess, THE Orchestrator SHALL pass `KIRO_API_KEY` to the subprocess only through the environment built from `env_passthrough`, and SHALL NOT put the key value in the subprocess argument list, in the DockerSandbox command prefix, or in any file written to a Workspace or to the mutator working directory.
4. IF Experiment_Config contains a field named `KIRO_API_KEY`, THEN THE CLI SHALL exit with code 3 before any budget reservation, print an error stating that the key must be supplied through the process environment, and SHALL NOT write the field's value to any artifact.

### Requirement 25: Cooperative run control interface

**User Story:** As an experimenter or a tool that supervises runs (such as the training-progress-dashboard), I want a runs directory option, a run lock and a stop file, so that I can locate experiments, prevent two processes on one experiment and stop a run gracefully without losing completed work.

#### Acceptance Criteria

1. THE CLI SHALL accept the option `--runs-dir <path>` with the default `runs` on the commands `init`, `run`, `resume`, `report` and `eval-heldout`, SHALL set the Experiment_Directory to `<runs-dir>/<experiment>`, and SHALL resolve a relative `<path>` against the current working directory of the CLI process.
2. IF a command other than `init` receives a `--runs-dir` value that does not exist or is not a directory, THEN THE CLI SHALL print an error naming the path to stderr, exit with code 1 and create or modify no file.
3. WHEN `init` receives a `--runs-dir` value that does not exist, THE CLI SHALL create that directory and continue, and IF the value exists and is not a directory, THEN THE CLI SHALL exit with code 1 without creating or modifying any file.
4. WHEN `run`, `resume` or `eval-heldout` has passed argument validation, Experiment_Config validation, the Runs_Directory check and the Stop_Request check of criterion 15, THE Orchestrator SHALL create the Run_Lock by exclusive creation before it makes any Budget_Guard reservation and before it launches any subprocess, including the `kiro-cli --version` preflight check.
5. THE Orchestrator SHALL write the Run_Lock as a JSON object with exactly the fields `pid` (integer process id of the Orchestrator process), `started_at` (ISO-8601 UTC string) and `command` (one of `run`, `resume`, `eval-heldout`), and SHALL write it atomically, so that a reader sees either no file or the complete content.
6. IF a Run_Lock exists whose `pid` is a Live_Pid, THEN THE CLI SHALL exit with code 1 with a message naming that `pid` and the `started_at` value, and SHALL create, modify and delete no file.
7. IF a Run_Lock exists whose `pid` is not a Live_Pid, or the Run_Lock cannot be parsed (empty, not valid JSON or without a `pid`), THEN THE CLI SHALL exit with code 1 with a message naming the file and stating that the lock must be removed (through the Dashboard or manually) before the command can run, SHALL NOT remove the Run_Lock, and SHALL create, modify and delete no other file.
8. WHEN `run`, `resume` or `eval-heldout` ends by any path (success, budget exit, stop, preflight failure, error or `KeyboardInterrupt`), THE Orchestrator SHALL remove the Run_Lock in a `finally` block, and SHALL remove a Run_Lock only if its `pid` equals the process id of the current process.
9. WHEN `run` or `eval-heldout` runs with `--dry-run`, THE Orchestrator SHALL create and remove the Run_Lock under criteria 4 to 8, and THE CLI SHALL NOT create a Run_Lock for `init` or `report`.
10. THE Orchestrator SHALL write the Run_Lock only in the top level of the Experiment_Directory, SHALL NOT write it in any Generation_Directory, SHALL NOT include it in `cache.jsonl`, `population.json` or any other artifact, and SHALL NOT store any environment variable value in it (Requirement 24).
11. THE Orchestrator SHALL check for the Stop_Request before every Budget_Guard reservation (agent and mutator launches), before starting each generation, and before each retry backoff wait, and WHILE it waits for a retry backoff, THE Orchestrator SHALL detect a Stop_Request that appears and end the wait within 1 second of the file appearing.
12. WHEN the Orchestrator detects a Stop_Request, THE Orchestrator SHALL schedule no further Jobs, let Jobs whose subprocess has already launched finish, persist their Job_Results, the Result_Cache entries of OK Job_Results and `budget.json`, omit the `_COMPLETE` marker for the partial generation, remove the Run_Lock under criterion 8, leave the Stop_Request file in place, print a message stating that the run is stopped and resumable, and exit with the Stop_Exit_Code 4.
13. THE Orchestrator SHALL honour every Budget_Guard reservation made before it detects a Stop_Request and SHALL make no reservation after it detects the Stop_Request.
14. WHEN a Stop_Request is detected while no generation is in progress (between generations, after the `_COMPLETE` marker of the previous generation was written), THE Orchestrator SHALL exit with the Stop_Exit_Code 4 without writing any further file other than the removal of the Run_Lock.
15. IF a Stop_Request exists when `run`, `resume` or `eval-heldout` starts, THEN THE CLI SHALL exit with code 1 with a message naming the Stop_Request file, and SHALL create, modify and delete no file, so that the caller deletes the Stop_Request before launching the command again.
16. WHEN `eval-heldout` detects a Stop_Request under criteria 11 and 12, THE Orchestrator SHALL stop between Jobs, keep the partial `heldout/results.jsonl`, write no `heldout/summary.json`, and exit with the Stop_Exit_Code 4.
17. WHILE the FakeRunner is deterministic, WHEN a run stopped by a Stop_Request is resumed with `resume` after the Stop_Request file is deleted, THE Orchestrator SHALL produce `population.json` files byte-identical to those of an uninterrupted run with the same seed and Experiment_Config.
18. THE CLI SHALL accept `--max-runs` (Requirement 20.3) and `--generations` on both `run` and `resume`, with `--generations` an integer from 1 to 1000, and IF `--generations` or `--max-runs` is not an integer in its accepted range, THEN THE CLI SHALL print an error naming the option to stderr and exit with code 1 without creating or modifying any file.
19. THE CLI SHALL accept `--dry-run` and `--runs-dir` on `eval-heldout` (Requirement 21.1).
