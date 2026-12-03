# Requirements Document

## Introduction

EvoSteer currently refuses every non-dry run unless the `KIRO_API_KEY` environment variable is set (`run_preflight_checks` in `evosteer/service.py`, exit code 3). Users on the Kiro free tier cannot create API keys, but they can authenticate with `kiro-cli login` (browser or device code). After that login, `kiro-cli chat --no-interactive "say hi"` works without any key. This feature lets real (non-dry) experiments authenticate through the saved kiro-cli login session instead of `KIRO_API_KEY`, through both the Legacy_CLI and the Tool_Server (Crew_App).

Facts verified in this workspace while writing this document:
- `kiro-cli whoami` exists and prints the login state. With `-f json` it prints `{"accountType":"SocialGoogle","provider":"Google","email":"..."}`. It exits with code 0 when logged in. The exit code and output when logged out were NOT verified and must be confirmed during design.
- The saved session lives outside the home directory that the sandbox fakes: `%LOCALAPPDATA%\kiro-cli\data.sqlite3` (Windows). `~/.kiro` holds agents, settings, steering and Crew data.
- `RunnerConfig.env_passthrough` does not include `LOCALAPPDATA` or `APPDATA`, and `LocalSandbox` overrides `HOME` and `USERPROFILE` when `isolate_home` is true. Whether either of these hides the session from the `kiro-cli` child process is unverified (Q-series style open item, see Requirement 4).

Assumptions made while writing this document (please confirm or correct):
- Auth mode is selected by a new `runner.auth` field in the Experiment_Config with values `api_key`, `login` and `auto`. The default is `api_key`, so existing behavior is unchanged. In `auto`, the key is used when `KIRO_API_KEY` is set, otherwise the login session is used.
- The saved session is made available to isolated runs by passing through the minimum environment variables the `kiro-cli` binary needs to find its own data directory, not by copying the session database into each fake home. Copying is the fallback if the verification in Requirement 4 shows pass-through is insufficient.
- Login is verified at preflight with `kiro-cli whoami -f json`, which makes no model call and consumes no credits.
- The user logs in manually with `kiro-cli login`. EvoSteer never starts the login flow, never reads the session database contents, and never copies tokens into experiment artifacts.
- Docker isolation with login auth is out of scope. EvoSteer rejects that combination with a clear error.

## Glossary

- **EvoSteer**: The Python package `evosteer` that runs an evolutionary search over Kiro steering documents.
- **Legacy_CLI**: The `evosteer` command-line entry point (`evosteer/cli.py`).
- **Tool_Server**: The MCP server (`evosteer/mcp_server.py`) that exposes EvoSteer operations to Kiro Crew.
- **Crew_App**: The Kiro Crew application made of the EvoSteer agent and the Tool_Server.
- **Experiment_Config**: The `experiment.yaml` file that defines an experiment, including the `runner` and `isolation` sections.
- **Auth_Mode**: The value of `runner.auth`: `api_key`, `login` or `auto`.
- **Resolved_Auth_Mode**: The concrete mode (`api_key` or `login`) that EvoSteer uses for one run after applying `auto` selection.
- **Login_Session**: The credentials that `kiro-cli login` stores on the local machine for the current OS user.
- **Login_Probe**: The preflight command `kiro-cli whoami -f json`, run with the runner binary configured in `runner.binary`.
- **Preflight**: The checks in `run_preflight_checks` that run before a non-dry run, resume or held-out evaluation.
- **Sandbox**: The `LocalSandbox` or `DockerSandbox` that builds the workspace and environment for each Kiro run.
- **Fake_Home**: The temporary directory that `LocalSandbox` assigns to `HOME` and `USERPROFILE` when `isolation.isolate_home` is true.
- **Auth_Env_Vars**: The environment variable names that the `kiro-cli` binary needs to locate the Login_Session (to be fixed in design after verification, expected to include `LOCALAPPDATA` and `APPDATA` on Windows and `XDG_DATA_HOME` on Linux).
- **Global_Steering**: Files under the real `~/.kiro/steering` directory.
- **Dry_Run**: An execution mode that uses fake runners and a deterministic scorer, requires no credentials and makes no network calls.
- **Secret_Masker**: The existing `mask_secret` and `SecretMaskingFilter` utilities in `evosteer/util.py`.

## Requirements

### Requirement 1: Select the authentication mode

**User Story:** As a free-tier user, I want to choose how EvoSteer authenticates, so that I can run real experiments with my kiro-cli login instead of an API key.

#### Acceptance Criteria

1. THE Experiment_Config SHALL accept a `runner.auth` field with the values `api_key`, `login` and `auto`.
2. WHERE the `runner.auth` field is absent, THE EvoSteer SHALL use the Auth_Mode `api_key`.
3. WHEN the Auth_Mode is `auto` and the `KIRO_API_KEY` environment variable is set to a non-empty value, THE EvoSteer SHALL set the Resolved_Auth_Mode to `api_key`.
4. WHEN the Auth_Mode is `auto` and the `KIRO_API_KEY` environment variable is unset or empty, THE EvoSteer SHALL set the Resolved_Auth_Mode to `login`.
5. IF the `runner.auth` field holds a value other than `api_key`, `login` or `auto`, THEN THE EvoSteer SHALL reject the Experiment_Config with a message that lists the three valid values and exit with code 1.
6. WHEN the Legacy_CLI `run`, `resume` or `eval-heldout` subcommand starts a non-dry execution, THE Legacy_CLI SHALL print the Resolved_Auth_Mode in the Preflight output.
7. WHEN the Tool_Server starts a non-dry `run`, `resume` or `eval_heldout` job, THE Tool_Server SHALL include the Resolved_Auth_Mode in the job start result.

### Requirement 2: Preserve existing behavior

**User Story:** As an existing user, I want API-key and dry-run behavior to stay exactly as it is, so that this feature does not break my current workflow.

#### Acceptance Criteria

1. WHILE the Resolved_Auth_Mode is `api_key`, THE EvoSteer SHALL fail Preflight with exit code 3 when `KIRO_API_KEY` is unset, with the same message as before this feature.
2. WHILE the Resolved_Auth_Mode is `api_key`, THE EvoSteer SHALL build the subprocess environment with the same allow-list as before this feature.
3. WHEN a Dry_Run starts, THE EvoSteer SHALL skip the Login_Probe, the API-key check and all credential checks, regardless of the Auth_Mode.
4. THE EvoSteer SHALL continue to reject `KIRO_API_KEY` as a field in Experiment_Config files.
5. THE Experiment_Config SHALL NOT accept any field that holds a token, password or session file content.

### Requirement 3: Verify the login session at Preflight

**User Story:** As a user, I want EvoSteer to tell me before spending any budget when I am not logged in, so that I can fix it with one command.

#### Acceptance Criteria

1. WHILE the Resolved_Auth_Mode is `login`, WHEN Preflight runs for a non-dry execution, THE EvoSteer SHALL run the Login_Probe with a timeout of 30 seconds.
2. WHEN the Login_Probe exits with code 0 and prints valid JSON, THE EvoSteer SHALL treat the Login_Session as valid and record the `provider` field in the Preflight output.
3. IF the Login_Probe exits with a non-zero code, prints output that is not valid JSON, or times out, THEN THE EvoSteer SHALL fail Preflight with exit code 3 and a message that tells the user to run `kiro-cli login`.
4. IF the `kiro-cli` binary cannot be started, THEN THE EvoSteer SHALL fail Preflight with exit code 3 and report the binary path from `runner.binary`.
5. WHILE the Resolved_Auth_Mode is `login`, THE EvoSteer SHALL NOT require `KIRO_API_KEY` to be set.
6. THE EvoSteer SHALL run the Login_Probe with the same environment and Sandbox home settings that the experiment Kiro runs use, so that a passing probe predicts a passing run.
7. THE Login_Probe SHALL NOT start a model call and SHALL NOT consume Kiro credits.
8. THE EvoSteer SHALL omit the `email` field of the Login_Probe output from logs, job records and Preflight output.

### Requirement 4: Make the login session available to isolated runs

**User Story:** As a user who keeps home isolation on, I want each sandboxed Kiro run to see my login, so that runs authenticate without exposing my real home directory.

#### Acceptance Criteria

1. WHILE the Resolved_Auth_Mode is `login`, THE Sandbox SHALL pass the Auth_Env_Vars that are set in the parent environment to every `kiro-cli` subprocess, in addition to the existing allow-listed variables.
2. WHILE the Resolved_Auth_Mode is `login` and `isolation.isolate_home` is true, THE Sandbox SHALL continue to set `HOME` and `USERPROFILE` to the Fake_Home.
3. WHILE the Resolved_Auth_Mode is `login` and `isolation.isolate_home` is true, THE `kiro-cli chat --no-interactive` subprocess SHALL authenticate successfully using the Login_Session.
4. IF the verification in Requirement 5 shows that Auth_Env_Vars pass-through is insufficient to authenticate inside the Fake_Home, THEN THE Sandbox SHALL copy only the kiro-cli authentication data files named in the design into the Fake_Home before each run.
5. WHEN the Sandbox copies authentication data files into a Fake_Home, THE Sandbox SHALL delete the Fake_Home, including the copied files, when the run finishes, fails or is cancelled.
6. THE Sandbox SHALL NOT write any Login_Session file, token or Auth_Env_Vars value into experiment directories, transcripts, `config.json`, `budget.json` or job records.
7. WHILE the Resolved_Auth_Mode is `login`, THE Sandbox SHALL leave `KIRO_API_KEY` out of the subprocess environment.
8. WHERE `isolation.docker` is true and the Resolved_Auth_Mode is `login`, THE EvoSteer SHALL reject the configuration at Preflight with exit code 3 and a message that Docker isolation supports only the `api_key` mode.

### Requirement 5: Verify the authentication approach on this machine

**User Story:** As a maintainer, I want the open assumptions about kiro-cli session lookup checked and recorded, so that the implementation relies on observed behavior.

#### Acceptance Criteria

1. THE EvoSteer repository SHALL include a documented manual verification procedure that runs `kiro-cli chat --no-interactive "say hi"` with `HOME` and `USERPROFILE` set to an empty temporary directory and with only the allow-listed environment variables.
2. THE verification procedure SHALL record the exit code and output of `kiro-cli whoami -f json` for the logged-in state and for the logged-out state.
3. THE verification procedure SHALL record which environment variables the `kiro-cli` binary needs to find the Login_Session on Windows, and on Linux or macOS where the maintainer has access to such a machine.
4. THE EvoSteer SHALL define the Auth_Env_Vars list in a single named constant that cites the verification result in a code comment.

### Requirement 6: Keep Global_Steering out of evaluations

**User Story:** As a researcher, I want my personal steering files excluded from every evaluated candidate, so that fitness scores reflect only the evolved rules.

#### Acceptance Criteria

1. WHILE the Resolved_Auth_Mode is `login` and `isolation.isolate_home` is true, THE Sandbox SHALL expose no file from the real `~/.kiro/steering` directory to the Kiro run.
2. WHILE the Resolved_Auth_Mode is `login`, THE Sandbox SHALL NOT copy any file from the real `~/.kiro` directory into the Fake_Home, other than files named in the design as authentication data.
3. WHILE the Resolved_Auth_Mode is `login` and `isolation.isolate_home` is false, THE EvoSteer SHALL apply the existing leak check, so that Preflight fails with exit code 3 when the real `~/.kiro/steering` directory contains files and `allow_global_steering` is false.
4. WHEN the Resolved_Auth_Mode is `login` and `isolation.isolate_home` is true, THE EvoSteer SHALL report in the Preflight output that the Fake_Home hides Global_Steering.

### Requirement 7: Authenticate through the Tool_Server and Crew_App

**User Story:** As a Crew user, I want the Crew_App tools to use my login session, so that I can run experiments from Crew without an API key.

#### Acceptance Criteria

1. WHEN the Tool_Server handles `run`, `resume` or `eval_heldout` for a non-dry execution, THE Tool_Server SHALL apply the same Auth_Mode selection, Login_Probe and Auth_Env_Vars rules as the Legacy_CLI.
2. IF the Login_Probe fails, THEN THE Tool_Server SHALL return an error result that contains the Preflight failure message and the instruction `kiro-cli login`, and SHALL NOT start a background job.
3. THE Tool_Server SHALL NOT accept any tool parameter that selects the Auth_Mode or carries a credential.
4. THE Tool_Server SHALL read the Auth_Mode only from the Experiment_Config and the process environment.
5. WHEN the Tool_Server process inherits a different OS user or a different environment than the user who ran `kiro-cli login`, THE Tool_Server SHALL report the failed Login_Probe in the same error format as Requirement 7.2.
6. THE Tool_Server SHALL pass every result through the Secret_Masker before returning it.

### Requirement 8: Operational behavior of login-authenticated runs

**User Story:** As a free-tier user, I want long runs to stop cleanly when the session expires or credits run out, so that I do not lose experiment progress.

#### Acceptance Criteria

1. IF a Kiro run in the `login` mode fails with an authentication error, THEN THE EvoSteer SHALL stop the experiment, mark the run as interrupted, keep all completed generations and report that the user must run `kiro-cli login` and then `resume`.
2. WHILE the Resolved_Auth_Mode is `login`, THE Budget_Guard SHALL continue to enforce `budget_max_runs` and `budget_max_credits` with the same semantics as in the `api_key` mode.
3. WHEN the user runs `resume` after a successful `kiro-cli login`, THE EvoSteer SHALL continue from the last complete generation without re-running completed generations.
4. IF a Kiro run in the `login` mode fails because credits are exhausted, THEN THE EvoSteer SHALL stop the experiment with the same behavior as a budget stop.

### Requirement 9: Documentation

**User Story:** As a new free-tier user, I want clear instructions, so that I can get from install to a first real run without an API key.

#### Acceptance Criteria

1. THE README.md SHALL describe the three Auth_Modes, the default, and the commands `kiro-cli login`, `kiro-cli whoami` and `evosteer run` for the login flow.
2. THE GETTING_STARTED_CREW.md SHALL describe how to run the Crew_App with the Login_Session, including that the Gateway must run as the same OS user that ran `kiro-cli login`.
3. THE README.md SHALL state that Docker isolation supports only the `api_key` mode.
4. THE README.md SHALL list the troubleshooting steps for a failed Login_Probe.
