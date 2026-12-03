# EvoSteer

Evolutionary search over Kiro steering documents.

- `USAGE.md`: how to size dry and live runs, plus every config field, CLI flag, tool and environment variable.
- `DEMO.md`: one-line Crew prompts for the dry and live demos.

## Authentication (`runner.auth`)

Non-dry runs need credentials. Choose how with the `runner.auth` field in `experiment.yaml`:

| Auth_Mode | Behavior |
|---|---|
| `api_key` (default) | Uses the `KIRO_API_KEY` environment variable. Preflight fails with exit code 3 if it is unset. This is the behavior when `runner.auth` is absent. |
| `login` | Uses the session saved by `kiro-cli login`. `KIRO_API_KEY` is not required and is never passed to `kiro-cli`. |
| `auto` | Uses `api_key` when `KIRO_API_KEY` is set and non-empty, otherwise `login`. |

Any other value is rejected with a message listing the three valid values. Dry runs skip all credential checks in every mode.

### Running with a `kiro-cli` login (no API key)

Free-tier users cannot create API keys but can log in:

```bash
kiro-cli login        # browser or device code, run once as the OS user that will run EvoSteer
kiro-cli whoami       # confirm the session is valid
```

Then set `runner.auth: login` (or `auto` with `KIRO_API_KEY` unset) in `experiment.yaml` and run:

```bash
evosteer run demo
```

Before spending any budget, Preflight runs `kiro-cli whoami -f json` (30 second timeout, no model call, no credits) using the same environment and isolated home as the experiment runs. The Preflight output shows the resolved mode and the login provider. It never prints your email. With `isolation.isolate_home: true`, the fake home hides your global `~/.kiro/steering`.

If the session expires mid-run, EvoSteer stops, keeps all completed generations and tells you to run `kiro-cli login` and then `evosteer resume <experiment>`. The same rules apply to the Crew_App tools. The Gateway must run as the same OS user that ran `kiro-cli login`. How `kiro-cli` finds the session on this machine is recorded in [docs/kiro-cli-login-verification.md](docs/kiro-cli-login-verification.md).

### Docker isolation supports only `api_key`

With `isolation.docker: true`, the `login` mode is rejected at Preflight with exit code 3. Use `api_key` with Docker, or set `isolation.docker: false`. `auto` with no `KIRO_API_KEY` resolves to `login` and is rejected the same way.

### Troubleshooting a failed login probe

Preflight exits with code 3 when the probe fails. Work through these steps:

1. Run `kiro-cli login`, then `kiro-cli whoami -f json`. It must exit with code 0 and print JSON.
2. Check that `runner.binary` points to the `kiro-cli` you logged in with. "cannot launch" errors mean the binary path is wrong or not on `PATH`.
3. Run EvoSteer (or the Crew Gateway and Tool_Server) as the same OS user that ran `kiro-cli login`. A different user or a service account has no saved session.
4. Make sure the process environment keeps the variables `kiro-cli` uses to find its data directory (`LOCALAPPDATA` and `APPDATA` on Windows). Do not clear them in a wrapper script.
5. A timeout means `kiro-cli whoami` took over 30 seconds. Check your network and retry.
6. If the output is not valid JSON, update `kiro-cli` and retry.
7. If `isolation.docker` is true, switch to `api_key` (see above).
8. If it still fails, follow [docs/kiro-cli-login-verification.md](docs/kiro-cli-login-verification.md) to check that `kiro-cli` authenticates under an isolated home on your machine.

## Crew_App (Kiro Crew application)

EvoSteer also runs as a Kiro Crew application: an agent (`agents/evosteer-agent.json`) plus an MCP tool server (`python -m evosteer.mcp_server`, registered as `evosteer-tools`). The committed manifest is `app.template.json`; run `evosteer crew-manifest` after cloning to render the git-ignored `app.json` for this machine, then `kirocrew app install <repo>`. The `evosteer` command keeps working and shares the same on-disk experiment layout.

### 1. Install the manifest

From the repository root, with the `evosteer` package installed in the Python you want Crew to use:

```bash
evosteer crew-install
```

This copies the agent file to `~/.kiro/agents/` and upserts the `mcpServers["evosteer-tools"]` entry in `~/.kiro/settings/mcp.json`. The `{PYTHON}` placeholder in the manifest (`app.json`, or `app.template.json` when `app.json` is not rendered yet) is replaced with the interpreter running the command. Running it twice leaves both locations unchanged.

Overrides:

| Option | Default | Meaning |
|---|---|---|
| `--manifest PATH` | `app.json` next to the package | Manifest to install |
| `--agents-dir PATH` | `~/.kiro/agents` | Where the agent JSON is copied |
| `--mcp-config PATH` | `~/.kiro/settings/mcp.json` | MCP registration file to update |

The command exits with code 1 and prints an error if the installed package version differs from the `version` in `app.json` (both versions are reported), if the manifest or agent file is missing, or if the MCP config is not valid JSON.

### 2. Start the Gateway

Start your Kiro Crew Gateway as described in the Kiro Crew documentation (this repository does not wrap that command). The Gateway launches the Tool_Server over stdio when a session uses the `evosteer-agent`. On startup the Tool_Server marks any job left `running` by a dead process as `failed` with reason `interrupted`.

### 3. Run a dry-run experiment end to end

A dry run uses fake runners and a deterministic scorer. It needs no `KIRO_API_KEY` and no `kiro-cli`, and makes no network calls.

In a session with `evosteer-agent`, ask for the following, or call the tools directly:

1. `init` with `experiment: "demo"` and `config_path: "experiment.yaml"`.
2. `run` with `experiment: "demo"`, `dry_run: true`. It returns a `job_id` immediately.
3. `job_status` with that `job_id` until `state` is `succeeded`.
4. `experiment_status` for `demo` to see generations, best fitness and budget.
5. `eval_heldout` with `dry_run: true`, then `report`.

The same flow from a terminal with the legacy command:

```bash
evosteer init demo --config experiment.yaml
evosteer run demo --dry-run
evosteer eval-heldout demo --dry-run
evosteer report demo
```

Progress is appended to `runs/<experiment>/progress.jsonl` at the start and end of each generation. Other files written by the Tool_Server: `jobs.json` (job records).

### Tool reference

Every tool returns the same envelope:

```json
{"status": "ok" | "error", "error": null | "message", "exit_code": 0, "warnings": [], "data": {}}
```

All strings are passed through secret masking, so the value of `KIRO_API_KEY` never appears in a result. The key is read only from the Tool_Server process environment and is never a tool parameter.

Exit codes (same as the legacy CLI): `0` success, `1` error, `2` budget exhausted, `3` preflight failure.

Shared parameters:

- `experiment` (string, required): name matching `[A-Za-z0-9._-]+`, not `.` or `..`. An invalid name returns `status: "error"`, `exit_code: 1`, with the value named in `error`.
- `runs_dir` (string, optional): directory holding experiment directories. Default: the `EVOSTEER_RUNS_DIR` environment variable when set, else `<project root>/runs`. Relative paths here and in `init`'s `config_path` resolve against the project root, not the server's working directory, because Crew starts the server in a different working directory per task. Every `init`, `run`, `resume`, `eval_heldout`, `experiment_status` and `report` result includes `data.runs_dir` and `data.experiment_dir` as absolute paths. The `evosteer` CLI still resolves paths against the current directory.
- `dry_run` (boolean, default `false`): use fake runner, no Kiro runs, skip the `KIRO_API_KEY` and `kiro-cli` preflight checks.

Parameters that violate the tool's JSON Schema (wrong type, missing required) are rejected by the MCP layer before the tool runs.

#### `demo`

- Parameters: `mode`, either `"dry"` or `"live"`. `wait_s` (int, 0 to 600, default 100): how long to wait for the job.
- Needs no setup. Each call creates a fresh experiment `demo-<mode>-<UTC timestamp>` from `demo/<mode>.yaml` and runs one background job, `action: "demo"`. `dry` runs 3 generations, held-out evaluation and the report with no credits. `live` runs 1 generation of 2 genomes on one task with real `kiro-cli` runs (2 runs, cap 4, `runner.auth: auto`), then the report.
- For `live`, preflight runs before the experiment is created, so a failed login check returns exit code `3` and creates nothing.
- Waits without blocking the server, then returns `experiment`, `experiment_dir`, `job_id`, `state`, `final`, `generations_completed`, `best_fitness`, `budget_used`, `budget_cap` and `report_dir`. When `final` is `false`, `next_step` says to call `demo_status`. See `DEMO.md` for the Crew task prompts.

#### `demo_status`

- Parameters: `mode`, and `wait_s` as for `demo`.
- Finds the newest `demo-<mode>-*` experiment, waits for its job, and returns the same fields as `demo`. It needs no job id or experiment name, so a later Crew step can get the result without a handoff. After a server restart it reads the state from `jobs.json`.

#### `init`
Create an experiment directory.

- Parameters: `experiment`, `config_path` (path to `experiment.yaml`), `config_json` (inline config object), `runs_dir`. Provide exactly one of `config_path` and `config_json`.
- `data` on success: `exp_dir` (string), `population_size` (int).
- Errors (`exit_code` 1): invalid name; neither or both config sources given (`provide exactly one of config_path or config_json`); invalid config (error names the offending field); experiment already exists (existing files are left unchanged).

#### `run`
Start a background job that runs generations from generation 0.

- Parameters: `experiment`, `generations` (int, target generation count, default from config), `dry_run`, `max_runs` (int >= 1, run budget cap, default from config `budget_max_runs`), `runs_dir`.
- `data` on success: `job_id`, `experiment`, `action` (`"run"`), `remaining_runs` (cap minus used; only when `dry_run` is false).
- `warnings`: preflight notes, plus a warning that the local sandbox is not a security boundary when the config uses a local sandbox with `--trust-all-tools`.
- Errors: `exit_code` 1 for an invalid name, `max_runs` below 1 (`max_runs must be at least 1, got N`), an unreadable or missing experiment, or a second job for an experiment that already has an active job (the message includes the running job id). `exit_code` 3 when a non-dry-run preflight fails; `error` has one line per failed check (`KIRO_API_KEY` set, `kiro-cli --version`, isolation leak check) and no job starts.
- Budget exhaustion happens inside the job, not at start. It shows up as `state: "budget_exhausted"` in `job_status`.

#### `resume`
Start a background job that continues after the last completed generation (the first generation without a `_COMPLETE` marker).

- Parameters: same as `run`.
- `data` on success: `job_id`, `experiment`, `action` (`"resume"`), `resume_generation` (int, generation where work continues), `remaining_runs` (non-dry-run only).
- Errors: same as `run`. If no generations remain the job finishes as `succeeded` without doing work.

#### `eval_heldout`
Start a background held-out evaluation of the baseline, hand-written and best genomes.

- Parameters: `experiment`, `repeats` (int, repeats per task, default from config `heldout_repeats`), `dry_run`, `runs_dir`.
- `data` on success: `job_id`, `experiment`, `action` (`"eval-heldout"`).
- Errors and warnings: same as `run`, except there is no `max_runs` parameter.

#### `job_status`
State of a job.

- Parameters: `job_id` (string, required).
- `data`: `job_id`, `experiment`, `action`, `state` (`queued`, `running`, `succeeded`, `failed`, `budget_exhausted` or `cancelled`), `pid`, `started_at`, `last_progress_at` (null before the first record), `reason` (for example `interrupted` or an error summary on `failed`), `stalled` (true when an active job has had no progress record for longer than the stall threshold, 60 minutes by default). For finished `run` and `resume` jobs, `resume_generation` is also present.
- Errors (`exit_code` 1): `unknown job id '<id>'`.

#### `cancel_job`
Request cancellation. The job stops launching new runs and ends at the next generation boundary with state `cancelled`.

- Parameters: `job_id` (string, required).
- `data` on success: `job_id`, `cancel_requested` (true).
- Errors (`exit_code` 1): unknown job id; job is not running and cannot be cancelled.

#### `experiment_status`
Read-only summary of an experiment.

- Parameters: `experiment`, `runs_dir`.
- `data`: `experiment`, `generations_completed`, `target_generations`, `best_fitness` (null until a generation completes), `best_genome_id`, `budget_used`, `budget_cap`, `remaining_runs`.
- Errors (`exit_code` 1): invalid name, experiment not found, invalid config.

#### `report`
Write plots and diffs, the same output as `evosteer report`.

- Parameters: `experiment`, `runs_dir`.
- `data` on success: `report_dir` (output directory path).
- Errors (`exit_code` 1): invalid name, experiment not found, report generation failure.

### Unverified day-one values (Q1 to Q4)

The values below in `experiment.yaml` are design defaults. They have not been confirmed because the day-one checks need a real `KIRO_API_KEY`. Until they are confirmed, non-dry-run experiments may fail or score incorrectly. Dry runs are not affected.

| Id | Value in `experiment.yaml` | Open question |
|---|---|---|
| Q1 | `runner.engine_flag: "--v3"`, `runner.agent_flag: "--agent"`, `runner.model_flag: "--model"` | Flag names come from the Kiro headless docs and are not confirmed. |
| Q2 | `runner.credit_regex: null`, `budget_max_credits: null` | Unknown whether `kiro-cli` prints per-run credits. Credit parsing is off, so only the run-count budget (`budget_max_runs`) guards spending. |
| Q3 | `isolation.isolate_home: true` | Unknown whether `kiro-cli` authenticates with only `KIRO_API_KEY` under a fake `HOME`/`USERPROFILE`. If not, set `isolate_home: false` and use Docker (`docker: true`, `docker_image`) or move `~/.kiro/steering` aside. |
| Q4 | Evaluated agent lists the steering glob in `resources` | Unknown whether a custom agent auto-loads workspace steering. Confirm with a CANARY rule. |

To confirm them, set `KIRO_API_KEY` and run `pytest -m kiro` (tests in `tests/integration/test_dayone_kiro.py`). Then update `experiment.yaml` and the `RunnerConfig` defaults in `evosteer/runner.py` if they differ.
