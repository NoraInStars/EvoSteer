# Getting EvoSteer running in Kiro Crew

Written for Windows with Git Bash, repo at `<repo>` (your clone).
Phases A to D need no API key and no credits. Phase E (real runs) uses your `kiro-cli login` session.

Status of each claim: steps marked **(verified)** were run on this machine. Steps marked **(docs)** come from the
Kiro Crew documentation and have not been run here. Steps marked **(untested)** are my best reading and may need fixing.

---

## Phase A. Check EvoSteer on its own (no Crew)

Goal: prove the Python side works before adding Crew.

1. Open Git Bash in the repo root and activate the venv **(verified: the venv exists with evosteer and mcp installed)**:
   ```bash
   source .venv/Scripts/activate
   ```
2. Run the test suite. It takes about 4 minutes. Expect `412 passed, 7 skipped` **(verified)**:
   ```bash
   python -m pytest -q
   ```
   Skip this if you are in a hurry. `python -m pytest tests/test_cli.py -q` takes seconds.
3. Run a dry experiment from the terminal. Dry runs use fake runners and make no network calls:
   ```bash
   evosteer init demo --config experiment.yaml
   evosteer run demo --dry-run
   evosteer eval-heldout demo --dry-run
   evosteer report demo
   ```
   Expected: a `runs/demo/` folder with `config.json`, `progress.jsonl`, and `gen_000` onward, plus a report folder.
   If `init` says the experiment exists, pick another name or delete `runs/demo`.
4. Start the tool server by hand, only to confirm it loads **(verified: all ten tools list)**:
   ```bash
   python -m evosteer.mcp_server
   ```
   It sits silent, waiting on stdin. Press Ctrl+C. Any traceback here is a bug to fix before going further.

## Phase B. Install Kiro Crew

`kirocrew` is not on this machine's PATH yet. `kiro-cli` is installed at `C:\Users\carla\AppData\Local\Kiro-Cli`.

Pick one route **(docs: https://kiro.dev/docs/crew/installation/)**:

**Route 1, desktop app (simplest).** Download the signed Windows installer from the Crew install page. It bundles a
Gateway and a copy of Kiro CLI, and guides device-code sign-in. Use the app's own terminal or the install folder to
find the `kirocrew` command. If it isn't on PATH, use the app's dashboard instead of the CLI for Phase C.

**Route 2, source install (gives you the CLI).** Use a separate venv from evosteer's. Needs Python 3.12 and Node 22+:
```powershell
git clone https://github.com/kirodotdev/KiroCrew
cd KiroCrew
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -e . tzdata
kirocrew setup
kirocrew doctor
python -m kiro_crew gateway
```
- `kirocrew setup` is an interactive wizard (data dir, agent, credentials).
- `kirocrew doctor` should report that `kiro-cli` is found and signed in. Fix whatever it flags first.
- On Windows the docs launch the Gateway with `python -m kiro_crew gateway`. The `kirocrew gateway` form may also work.
- The dashboard is at http://localhost:5476.

Keep the Gateway running in its own terminal for the rest of the guide.

## Phase C. Install and enable the EvoSteer app

The repo commits `app.template.json`. `evosteer crew-manifest` renders it into `app.json`, which is git-ignored and specific to this machine. The result:
- the MCP server command is the absolute path to `.venv/Scripts/python.exe` in this repo (filled in by `evosteer crew-manifest`),
- `platform.os` is `["windows"]`,
- the `ui` and `backend` blocks are removed (saved in `app.dashboard-blocks.json`),
- the agent uses model `auto` and tools `@kirocrew-core`, `@evosteer:evosteer-tools`, `fs_read`. Crew installs app MCP servers as
  `<app>:<server>`, so the reference must be `@evosteer:evosteer-tools`. Plain `@evosteer-tools` matches nothing,
  and the agent then runs with no EvoSteer tools.

Steps **(docs)**:

1. In a new terminal (with Crew's venv active if you used Route 2), render the manifest first, then install:
   ```bash
   cd <repo> && source .venv/Scripts/activate && evosteer crew-manifest
   kirocrew app install <repo>
   ```
   Or use the dashboard: App Store, then install from a local path. If install rejects the manifest, the message
   should name the field. Copy it exactly.
2. Trust the app. Enable refuses third-party apps until trusted. Either approve the prompt when enabling from the
   App Store, or turn on Settings, Security, Third-party apps.
3. Enable it:
   ```bash
   kirocrew app enable evosteer
   ```
4. Confirm in the dashboard:
   - an agent named `evosteer-agent` exists,
   - an MCP server named `evosteer-tools` is connected with 10 tools: `demo`, `demo_status`, `init`, `run`, `resume`, `eval_heldout`,
     `job_status`, `cancel_job`, `experiment_status`, `report`,
   - the cron `evosteer-nightly-resume` exists and is paused.

Important: Crew copies the app on install. After changing `app.json` or the agent file, use the app's Update action
in the App Store (or reinstall) so the installed copy refreshes.

## Phase D. Dry-run through the agent

1. In the dashboard start a chat with `evosteer-agent`.
2. Send these one at a time, waiting for each answer:
   1. `Init an experiment named crewdemo using config_path experiment.yaml.`
      The agent searches memory first, per its prompt. That is expected.
      The tool server resolves relative paths against the project root (this repo), not its working directory.
      Crew starts the server in a different working directory for each task, so cwd-relative paths would break.
   2. `Run crewdemo with dry_run true.`  It should return a job id immediately.
   3. `What is the status of that job?` Repeat until the state is `succeeded`.
   4. `Show experiment_status for crewdemo.`
   5. `Run eval_heldout for crewdemo with dry_run true, then produce the report.`
3. Check on disk: `runs/crewdemo/progress.jsonl` has records, and `runs/crewdemo/jobs.json` lists your jobs.
   Experiments go to `<repo>/runs` by default. Set `EVOSTEER_RUNS_DIR` to override. Every tool result includes `data.runs_dir` and `data.experiment_dir` with the absolute paths.
4. Try failure paths, which should return clean errors rather than crashes:
   - `Run crewdemo twice quickly`. The second call should name the running job id.
   - `Init crewdemo again`. It should refuse and leave files unchanged.
   - `Run crewdemo with max_runs 0`. It should say the minimum is 1.
   - `Cancel the job` while one is running (use a larger `generations` value to give yourself time).

If every step in D passes, the Crew integration works.


## Phase E. Real runs with your kiro-cli login (no API key)

Non-dry runs need credentials. The free tier can't create `KIRO_API_KEY` keys, so EvoSteer can use the session that
`kiro-cli login` saves. Dry runs (Phases A to D) never check credentials.

1. Log in once, as the OS user that will run the Gateway, and confirm it:
   ```bash
   kiro-cli login
   kiro-cli whoami -f json
   ```
   A logged-in session exits 0 and prints JSON with `accountType` and `provider`. A logged-out one exits 1 and prints
   `{"account":null}`.
2. Set the auth mode in `experiment.yaml` under `runner`:
   ```yaml
   runner:
     auth: login   # or: auto
   ```
   - `api_key` (default): needs `KIRO_API_KEY`, as before.
   - `login`: uses the kiro-cli login session and does not need `KIRO_API_KEY`.
   - `auto`: uses the API key when `KIRO_API_KEY` is set and non-empty, otherwise the login session.

   Docker isolation (`isolation.docker: true`) works only with `api_key`. With `login` (or `auto` resolving to
   `login`), preflight fails with exit code 3.
3. Start the Gateway as the same OS user that ran `kiro-cli login`, from that user's terminal:
   ```bash
   python -m kiro_crew gateway
   ```
   The session is stored per OS user (on Windows under `%LOCALAPPDATA%\kiro-cli`). The EvoSteer tool server is a child
   of the Gateway and inherits its user and environment. If the Gateway runs as a different user, such as a service
   account, it can't see your session and the login probe fails.
4. From the `evosteer-agent` chat, ask for a real run, for example
   `Run crewdemo with dry_run false, generations 1, max_runs 4.`
   The `run` tool takes only `experiment`, `generations`, `dry_run`, `max_runs` and `runs_dir`. Set
   `population_size: 2` in `experiment.yaml` before `init`.
   The preflight warnings show the resolved mode (`AUTH: resolved mode is login`) and the login provider. The account
   email is never shown or logged.

How it works: before a non-dry run, preflight runs `kiro-cli whoami -f json`. This makes no model call and uses no
credits. If the probe fails, the tool returns an error telling you to run `kiro-cli login`, and no background job
starts. A probe fails on a non-zero exit, `{"account":null}`, invalid JSON, a 30 second timeout, or a `kiro-cli`
binary that can't be launched. With home isolation on, EvoSteer copies only `AppData\Local\kiro-cli\data.sqlite3`
into each temporary fake home and deletes it when the run ends. Your real `~/.kiro/steering` stays hidden from
evaluated candidates.

If the session expires mid-run, the experiment stops and keeps its completed generations. Run `kiro-cli login`, then
ask the agent to `resume` the experiment.

The experiment config still carries unverified guesses (Q1 to Q4 in `README.md`): the `--v3`, `--agent` and `--model`
flag names, credit parsing, and whether the evaluated agent loads steering files. Confirm them with one small real
run (`generations: 1`, `population_size: 2`, `budget_max_runs: 4`) and check `kiro-cli chat --help`.

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `kirocrew: command not found` | Crew installed in a venv that isn't active, or desktop-only install | Activate Crew's venv, or use the dashboard App Store |
| Install rejects `app.json` | Manifest field problem | Read the error, fix the named field, reinstall |
| Enable refused | App not trusted | Approve the trust prompt or enable third-party apps in Settings, Security |
| Agent can't see evosteer tools | `tools` entry doesn't match the installed server name `evosteer:evosteer-tools` | Use `@evosteer:evosteer-tools` in `agents/evosteer-agent.json`, Update the app, and check `~/.kiro/agents/evosteer--evosteer-agent.json` |
| MCP server shows failed or disconnected | Wrong venv path, or `mcp` not installed there | Run `<repo>/.venv/Scripts/python.exe -m evosteer.mcp_server` by hand and read the error |
| Edits to the repo have no effect | Crew runs an installed copy | Use Update in the App Store |
| `runs/` or report files missing from a Crew task folder (`plan_plan_*`) | Experiments live in `<repo>/runs` (or `EVOSTEER_RUNS_DIR`), not the task's working directory. Older server versions wrote cwd-relative `runs/` into whichever task folder started them | Look at `data.experiment_dir` in any tool result, or in `<repo>/runs`. Search old task folders for `runs/<experiment>` to find runs from before the fix |
| Agent reports a task done but there are no results | The session had no evosteer-tools, or it didn't wait for the job | Attach the MCP server to that agent, then check `job_status` and `experiment_status` |
| `config.json` or file not found in `init` | Relative paths resolve against the repo root | Give a path relative to the repo, or an absolute path |
| Job stuck as `running` after a crash | Process died | Restart the server. Startup marks it `failed: interrupted`. Then `resume` |
| `pip check` conflicts mention pydantic or starlette | `mcp` upgraded shared packages in the global environment | Work only inside `.venv` |
| Real run exit code 3 | `KIRO_API_KEY` unset (`api_key` mode), `kiro-cli` missing, failed login probe, or steering leak check | Read each error line. See Phase E |
| Error says to run `kiro-cli login` | No valid session for the OS user running the Gateway | As that user, run `kiro-cli login` and `kiro-cli whoami -f json`, then restart the Gateway |

## What is still unverified

- Crew's exact format for tool references in agent files.
- The dashboard page (needs a React rebuild) and the in-process route hook. Both were removed from `app.json`.
- Everything in Phase E.
