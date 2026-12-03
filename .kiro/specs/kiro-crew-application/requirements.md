# Requirements Document

## Introduction

EvoSteer is a Python package (`evosteer`) whose command-line script (`evosteer/cli.py`, entry point `evosteer = evosteer.cli:main`) runs an evolutionary search over Kiro steering documents. The script offers five subcommands: `init`, `run`, `resume`, `report` and `eval-heldout`. A human starts each subcommand in a terminal, waits for it to finish, and re-launches it after a budget stop or an interruption.

This feature rewrites that script as a Kiro Crew application. Kiro Crew is a persistent, local agent runtime (Gateway, agents, sessions, schedules, memory, dashboard, messaging channels). In the rewritten form, EvoSteer runs as a Crew agent (a "Crewmate") that exposes the evolutionary workflow as tools, runs generations unattended, resumes after Gateway restarts, reports progress to the Crew dashboard, and asks the user for approval at budget limits.

Assumptions made while writing this document (please confirm or correct):

- "The script" refers to `evosteer/cli.py` and the workflow it drives (`evolve.py`, `evaluate.py`, `runner.py`, `report.py`). The `evosteer.dashboard` package is a separate feature and is out of scope.
- "Kiro Crew application" means a Crew agent definition plus a Crew-callable tool server (MCP) that wraps the existing EvoSteer logic. It does not mean a fork or modification of the Kiro Crew product itself.
- The existing evolutionary logic (genome, evolve, scorer, sandbox, mutator) is reused unchanged. Only the orchestration and user-facing layer is rewritten.
- The existing `evosteer` command remains available as a thin compatibility layer.

## Glossary

- **EvoSteer_Core**: The existing Python modules that implement genomes, evolution, evaluation, scoring, sandboxing and reporting, excluding `cli.py`.
- **Crew_App**: The Kiro Crew application defined by this feature, made up of the EvoSteer_Agent, the Tool_Server and the Crew_App_Manifest.
- **EvoSteer_Agent**: The Kiro Crew agent configuration (JSON) that defines the model, system prompt and tool list used to operate EvoSteer.
- **Tool_Server**: The MCP server process, started by Kiro Crew, that exposes EvoSteer operations as callable tools.
- **Crew_App_Manifest**: The file set (agent JSON, MCP server entry, and install instructions) that registers the Crew_App with a Kiro Crew Gateway.
- **Gateway**: The Kiro Crew server process that hosts sessions, schedules, memory and the dashboard.
- **Experiment**: A directory under the runs directory containing `config.json`, `pool.json`, generation directories and `budget.json`.
- **Experiment_Config**: The `experiment.yaml` file that defines the parameters of an Experiment.
- **Generation**: One evaluate-select-breed cycle of an Experiment, complete when its `_COMPLETE` marker file exists.
- **Budget_Guard**: The existing component that counts Kiro runs against `budget_max_runs` and `budget_max_credits`.
- **Evolution_Job**: A long-running Tool_Server operation (`run`, `resume` or `eval-heldout`) that executes in the background and is identified by a job identifier.
- **Progress_Record**: A structured record of an Evolution_Job state (generation index, best fitness, budget used, status) written for the Crew dashboard.
- **Legacy_CLI**: The `evosteer` command-line entry point retained for compatibility.
- **Dry_Run**: An execution mode that uses fake runners and a deterministic scorer, requires no `KIRO_API_KEY` and makes no network calls.

## Requirements

### Requirement 1: Crew application packaging and registration

**User Story:** As a developer, I want EvoSteer packaged as a Kiro Crew application, so that I can install it into my Crew Gateway and operate it from Crew.

#### Acceptance Criteria

1. THE Crew_App_Manifest SHALL include an EvoSteer_Agent JSON file containing the fields `name`, `description`, `model`, `prompt` and `tools`.
2. THE Crew_App_Manifest SHALL include an MCP server entry that starts the Tool_Server with the Python interpreter of the installed `evosteer` package.
3. THE Crew_App SHALL provide an installation command that copies the EvoSteer_Agent file to the Kiro agents directory and registers the Tool_Server entry.
4. WHEN the installation command is run twice with the same inputs, THE Crew_App SHALL leave the Kiro agents directory and the MCP registration in the same state as after the first run.
5. WHEN the Tool_Server is started by the Gateway, THE Tool_Server SHALL respond to the MCP tool-listing request within 5 seconds.
6. IF the installed `evosteer` package version does not match the version declared in the Crew_App_Manifest, THEN THE installation command SHALL exit with a non-zero code and report both versions.

### Requirement 2: Tool exposure of EvoSteer operations

**User Story:** As a Crew user, I want each EvoSteer operation callable as a Crew tool, so that I can drive experiments by chatting with the agent.

#### Acceptance Criteria

1. THE Tool_Server SHALL expose one tool for each of the operations `init`, `run`, `resume`, `report` and `eval-heldout`.
2. THE Tool_Server SHALL expose a read-only tool that returns the status of an Experiment, including completed Generation count, best fitness so far and Budget_Guard usage.
3. THE Tool_Server SHALL declare for every tool a JSON Schema for its input parameters, with the same parameter names and value constraints as the corresponding Legacy_CLI subcommand.
4. WHEN a tool is called with an experiment name that does not match the pattern `[A-Za-z0-9._-]+` or is `.` or `..`, THE Tool_Server SHALL return a tool error that names the invalid value.
5. WHEN a tool is called with parameters that violate its JSON Schema, THE Tool_Server SHALL return a tool error that lists each violated constraint.
6. WHEN the `init` tool is called for an Experiment whose `config.json` already exists, THE Tool_Server SHALL return a tool error and leave the existing Experiment files unchanged.
7. THE Tool_Server SHALL return the result of every tool call as structured JSON containing a `status` field and, on failure, an `error` field and an `exit_code` field using the exit-code values defined by the Legacy_CLI (1 for error, 2 for budget exhausted, 3 for preflight failure).

### Requirement 3: Unattended background execution of long-running work

**User Story:** As a Crew user, I want generation runs to execute in the background, so that I can leave long experiments running while I do other work.

#### Acceptance Criteria

1. WHEN the `run`, `resume` or `eval-heldout` tool is called, THE Tool_Server SHALL start an Evolution_Job and return its job identifier within 2 seconds, without waiting for the job to finish.
2. THE Tool_Server SHALL expose a tool that returns the state of an Evolution_Job by job identifier, with the state being one of `queued`, `running`, `succeeded`, `failed`, `budget_exhausted` or `cancelled`.
3. THE Tool_Server SHALL expose a tool that cancels a running Evolution_Job.
4. WHEN an Evolution_Job is cancelled, THE Tool_Server SHALL stop launching new Kiro runs, wait for in-flight runs to finish, persist Budget_Guard state, and set the job state to `cancelled`.
5. IF a second Evolution_Job is requested for an Experiment that already has a running Evolution_Job, THEN THE Tool_Server SHALL reject the request with an error that includes the identifier of the running job.
6. WHILE an Evolution_Job is running, THE Tool_Server SHALL write a Progress_Record at the start and the end of every Generation.
7. IF the Tool_Server process terminates while an Evolution_Job is running, THEN THE Tool_Server SHALL mark that job `failed` with reason `interrupted` on its next start.

### Requirement 4: Durable state and restart recovery

**User Story:** As a Crew user, I want experiments to survive Gateway and machine restarts, so that no completed generation or spent budget is lost.

#### Acceptance Criteria

1. THE Crew_App SHALL store Experiment state in the same on-disk layout as the Legacy_CLI (`config.json`, `pool.json`, `budget.json`, `cache.jsonl`, `gen_NNN/population.json`, `gen_NNN/generation.json`, `gen_NNN/_COMPLETE`).
2. WHEN a Generation finishes, THE Tool_Server SHALL write the `_COMPLETE` marker as the last file for that Generation.
3. WHEN the `resume` tool is called, THE Tool_Server SHALL continue from the first Generation that has no `_COMPLETE` marker.
4. WHEN an Experiment created by the Legacy_CLI is passed to any Tool_Server tool, THE Tool_Server SHALL operate on it without conversion.
5. WHEN an Experiment created by the Tool_Server is passed to any Legacy_CLI subcommand, THE Legacy_CLI SHALL operate on it without conversion.
6. WHEN the same inputs, seed and Dry_Run mode are used, THE Crew_App SHALL produce Experiments whose `gen_NNN/generation.json` files are byte-identical to those produced by the Legacy_CLI.
7. WHEN the Gateway restarts while an Evolution_Job was in state `running`, THE Crew_App SHALL expose the Experiment as resumable and report the Generation at which work will continue.

### Requirement 5: Budget governance with user approval

**User Story:** As a cost-conscious user, I want the agent to stop at budget limits and ask me before spending more, so that experiments cannot overspend unattended.

#### Acceptance Criteria

1. THE Budget_Guard SHALL continue to enforce `budget_max_runs` and `budget_max_credits` for every Evolution_Job started through the Tool_Server.
2. WHEN the Budget_Guard is exhausted during an Evolution_Job, THE Tool_Server SHALL set the job state to `budget_exhausted`, persist Budget_Guard state, and report runs used and the configured cap.
3. WHEN an Evolution_Job reaches `budget_exhausted`, THE EvoSteer_Agent SHALL ask the user whether to raise the cap and SHALL NOT call `resume` with a higher `max_runs` until the user approves a specific value.
4. IF a tool call supplies `max_runs` lower than 1, THEN THE Tool_Server SHALL return a tool error stating that `max_runs` must be at least 1.
5. WHEN an Evolution_Job is started in a Crew session in non-Dry_Run mode, THE Tool_Server SHALL report in its response the remaining run budget (cap minus used).

### Requirement 6: Preflight, secrets and sandbox safety

**User Story:** As a security-conscious user, I want the application to keep the existing isolation and secret handling, so that moving to Crew does not leak credentials or weaken sandboxing.

#### Acceptance Criteria

1. WHEN a non-Dry_Run Evolution_Job is requested, THE Tool_Server SHALL verify that `KIRO_API_KEY` is set, that `kiro-cli` resolves and runs `--version`, and that the isolation leak check passes, before starting the job.
2. IF any preflight check fails, THEN THE Tool_Server SHALL not start the job and SHALL return exit code 3 with one line per failed check.
3. THE Tool_Server SHALL mask the value of `KIRO_API_KEY` in all tool results, Progress_Records, log files and error messages.
4. THE Tool_Server SHALL read `KIRO_API_KEY` only from its process environment and SHALL NOT accept it as a tool parameter.
5. WHILE the Experiment_Config specifies a local sandbox with the `--trust-all-tools` flag, THE Tool_Server SHALL include a warning in the result of every job-starting tool call that the local sandbox is not a security boundary.
6. THE EvoSteer_Agent SHALL restrict its tool list to the Tool_Server tools and read-only file access, and SHALL exclude shell execution.

### Requirement 7: Experiment configuration parsing and printing

**User Story:** As a developer, I want experiment configuration read and written consistently, so that experiments created in either interface behave identically.

#### Acceptance Criteria

1. WHEN a valid `experiment.yaml` is supplied, THE Config_Parser SHALL parse it into an Experiment_Config object.
2. IF an `experiment.yaml` is invalid, THEN THE Config_Parser SHALL return an error naming the offending field.
3. THE Config_Printer SHALL serialize an Experiment_Config object into the `config.json` snapshot format.
4. FOR ALL valid Experiment_Config objects, serializing then parsing then serializing SHALL produce an equivalent object (round-trip property).
5. THE `init` tool SHALL accept an Experiment_Config either as a path to an `experiment.yaml` file or as an inline JSON object, and SHALL produce the same Experiment for equivalent inputs.

### Requirement 8: Progress reporting to the Crew dashboard and channels

**User Story:** As a Crew user, I want to see experiment progress in the Crew dashboard and in my messaging channel, so that I do not need to poll the terminal.

#### Acceptance Criteria

1. THE Progress_Record SHALL contain the Experiment name, job identifier, job state, current Generation index, target Generation count, best genome fitness, Budget_Guard runs used and runs cap, and an ISO 8601 UTC timestamp.
2. WHEN a Generation completes, THE Tool_Server SHALL append a Progress_Record to an append-only file at `<runs-dir>/<experiment>/progress.jsonl`.
3. WHEN an Evolution_Job reaches a terminal state (`succeeded`, `failed`, `budget_exhausted` or `cancelled`), THE EvoSteer_Agent SHALL send a notification to the Crew session that started the job, containing the final state and the best fitness.
4. THE Crew_App SHALL provide a dashboard page definition for Kiro Crew's Dynamic Dashboard that displays fitness per Generation and Budget_Guard usage using only values read from `progress.jsonl` and `generation.json` files.
5. IF a value needed by the dashboard page is missing from the Experiment files, THEN THE dashboard page SHALL display a dash for that value instead of 0.
6. WHEN the `report` tool is called, THE Tool_Server SHALL generate the same plots and diffs as the Legacy_CLI `report` subcommand and return the output directory path.

### Requirement 9: Scheduling and monitoring

**User Story:** As a Crew user, I want to schedule recurring evolution runs and health checks, so that experiments advance and stalls are noticed without manual effort.

#### Acceptance Criteria

1. THE EvoSteer_Agent SHALL support being invoked by a Kiro Crew schedule with a prompt that names an Experiment and an action (`resume` or `status`).
2. WHEN a scheduled invocation requests `resume` for an Experiment that has no remaining incomplete Generations, THE EvoSteer_Agent SHALL report that nothing remains to do and SHALL NOT start an Evolution_Job.
3. WHEN a scheduled invocation requests `status`, THE EvoSteer_Agent SHALL return a one-paragraph summary using only the read-only status tool.
4. IF an Evolution_Job has shown no new Progress_Record for longer than a configurable stall threshold (default 60 minutes), THEN THE Tool_Server SHALL report the job as stalled in its status result.

### Requirement 10: Memory and learning of experiment outcomes

**User Story:** As a Crew user, I want the agent to remember what worked across experiments, so that later experiments start from accumulated knowledge.

#### Acceptance Criteria

1. WHEN an Experiment finishes its final Generation, THE EvoSteer_Agent SHALL save to Crew memory a summary containing the Experiment name, the best genome identifier, its fitness, and the rule identifiers it contains.
2. WHEN the user requests a new Experiment, THE EvoSteer_Agent SHALL search Crew memory for earlier Experiment summaries and present the three most relevant ones to the user before calling `init`.
3. WHEN the `eval-heldout` tool completes, THE EvoSteer_Agent SHALL save the held-out mean fitness of the `baseline`, `hand_written` and `best` genomes to Crew memory.

### Requirement 11: Dry-run and offline operation

**User Story:** As a developer, I want to exercise the whole Crew application without credentials, so that I can develop and test it offline.

#### Acceptance Criteria

1. WHERE the `dry_run` parameter is true, THE Tool_Server SHALL execute the tool using fake runners and the deterministic dry-run scorer.
2. WHERE the `dry_run` parameter is true, THE Tool_Server SHALL skip the `KIRO_API_KEY` and `kiro-cli` preflight checks.
3. WHERE the `dry_run` parameter is true, THE Tool_Server SHALL make zero network calls and increment no Budget_Guard counter beyond the counts the Legacy_CLI dry run produces.
4. FOR ALL seeds and valid Experiment_Config objects, running the same Dry_Run twice SHALL produce identical `generation.json` content (determinism property).

### Requirement 12: Legacy CLI compatibility and code structure

**User Story:** As a maintainer, I want one implementation of the workflow behind both interfaces, so that behavior does not diverge.

#### Acceptance Criteria

1. THE Legacy_CLI SHALL keep the subcommands `init`, `run`, `resume`, `report` and `eval-heldout` with their current options and exit codes.
2. THE Tool_Server and THE Legacy_CLI SHALL call the same service-layer functions for `init`, `run`, `resume`, `report` and `eval-heldout`.
3. THE service-layer functions SHALL accept explicit parameters and return result objects, and SHALL NOT read `sys.argv`, write to `sys.stdout` or call `sys.exit`.
4. WHEN the existing automated test suite in `tests/` is run after the rewrite, THE test suite SHALL pass without changes to assertions about Legacy_CLI behavior.
5. THE Crew_App SHALL add no third-party runtime dependency beyond the MCP server library and those already declared in `pyproject.toml`.

### Requirement 13: Documentation

**User Story:** As a new user, I want clear setup instructions, so that I can run EvoSteer under Kiro Crew in under 15 minutes.

#### Acceptance Criteria

1. THE Crew_App SHALL include a README section listing the steps to install the Crew_App_Manifest, start the Gateway, and run a Dry_Run experiment end to end.
2. THE Crew_App SHALL document every tool with its parameters, result fields and error codes.
3. THE Crew_App SHALL document which `experiment.yaml` day-one values (Q1 to Q4) remain unverified and need `KIRO_API_KEY` to confirm.
