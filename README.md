# EvoSteer

EvoSteer uses an evolutionary search to find a good Kiro steering document. Each candidate
(a *genome*) is an ordered list of rules taken from `rules.yaml`. EvoSteer writes a genome
into a task workspace as `.kiro/steering/*.md`, has `kiro-cli` solve the task, and scores
the result as the share of the task's hidden tests that pass. The best genomes breed the
next generation through crossover, mutation and, optionally, LLM rewrites based on failures.

EvoSteer runs as a **Kiro Crew app** (the `evosteer-agent` plus the `evosteer-tools` MCP
server) and as a command-line tool (`evosteer`). Both use the same experiment folders.

Contents:

1. [Requirements](#1-requirements)
2. [Download and install the app in Kiro Crew](#2-download-and-install-the-app-in-kiro-crew)
3. [Initialize: first-time setup](#3-initialize-first-time-setup)
4. [Add an experiment](#4-add-an-experiment)
5. [Dry runs](#5-dry-runs)
6. [Live runs](#6-live-runs)
7. [Monitor, cancel, resume and report](#7-monitor-cancel-resume-and-report)
8. [Use the evolved steering in real agents](#8-use-the-evolved-steering-in-real-agents)
9. [Parameter reference](#9-parameter-reference)
10. [Tuning: which parameters change the results](#10-tuning-which-parameters-change-the-results)
11. [Output files, exit codes and job states](#11-output-files-exit-codes-and-job-states)
12. [Unverified day-one values (Q1 to Q4)](#12-unverified-day-one-values-q1-to-q4)
13. [Troubleshooting and further docs](#13-troubleshooting-and-further-docs)

---

## 1. Requirements

| Need | For | Notes |
|---|---|---|
| Windows | Crew app | `platform.os` in `app.template.json` is `["windows"]`. Login-mode session lookup on Linux and macOS is unverified (`docs/kiro-cli-login-verification.md`) |
| Python 3.11 or newer | everything | The repo venv uses 3.12 |
| Git | download | |
| Kiro Crew Gateway | Crew app | Desktop app, or `kirocrew` from https://kiro.dev/docs/crew/installation/ |
| `kiro-cli` | live runs only | Logged in with `kiro-cli login`, or a `KIRO_API_KEY` |

Dry runs need no `kiro-cli`, no credentials and no network.

---

## 2. Download and install the app in Kiro Crew

Commands are for Git Bash from the repo root. In PowerShell, activate the venv with
`.venv\Scripts\Activate.ps1` instead of `source .venv/Scripts/activate`.

### 2.1 Download the code and install the Python package

```bash
git clone <repository-url> evosteer
cd evosteer
py -3.12 -m venv .venv
source .venv/Scripts/activate
pip install -e ".[dev]"      # ".[dev]" adds hypothesis for the test suite; "." is enough to run
```

Install with `-e` (editable). The Crew tool server runs this repo's code through the venv's
Python, and it finds `tasks/`, `demo/` and `rules.yaml` relative to the repo.

### 2.2 Render the Crew manifest

```bash
evosteer crew-manifest
```

This writes `app.json` from the committed `app.template.json` and replaces `{PYTHON}`
with the absolute path of the Python running the command, so run it with the venv active.
`app.json` is git-ignored because it holds a path specific to this machine.

| Option | Default | Meaning |
|---|---|---|
| `--template PATH` | `app.template.json` in the repo | Template to render |
| `--output PATH` | `app.json` next to the template | File to write |

### 2.3 Install, trust and enable the app

With the Gateway running:

```bash
kirocrew app install <path-to-repo>
kirocrew app enable evosteer
```

Or in the dashboard (http://localhost:5476): **Apps**, then **Install from local path**, then
**Enable**. Crew disables third-party apps until you trust them, so approve the trust prompt
when you enable the app, or turn on third-party apps under **Settings > Security**.

Crew can install some apps straight from a git URL (Crew 0.13 or later), but not this one:
the clone has no `app.json`, and the tool server needs the venv from step 2.1. Clone the
repo first and install from the local path.

### 2.4 Check the install

Start a chat with the `evosteer-agent` and send:

> Call experiment_status for an experiment named ping and show me the result.

The expected answer is an error saying `ping` doesn't exist, with `data.experiment_dir`
under `<repo>\runs`. That proves the agent can reach the tools. In the dashboard you
should also see:

- the agent `evosteer-agent`,
- the MCP server `evosteer-tools` with 10 tools: `demo`, `demo_status`, `init`, `run`,
  `resume`, `eval_heldout`, `job_status`, `cancel_job`, `experiment_status`, `report`,
- the cron `evosteer-nightly-resume`, paused.

If the agent says it has no EvoSteer tools, see [section 13](#13-troubleshooting-and-further-docs).

### 2.5 Update or remove the app

Crew copies the app on install. Which update step you need depends on what you changed:

| You changed | Do this |
|---|---|
| `agents/evosteer-agent.json`, `app.template.json` or the crons | `evosteer crew-manifest`, then `kirocrew app update evosteer` (or **Update** in the App Store) |
| Python code under `evosteer/` | Restart the Gateway so the tool server restarts. It runs the repo code through the editable install |
| Configs, tasks, `rules.yaml` | Nothing. They are read from the repo when an experiment is created |

To remove it: `kirocrew app uninstall evosteer`. Experiment data in `<repo>/runs` stays.

### 2.6 Without Crew (Kiro CLI or IDE only)

`evosteer crew-install` copies the agent file to `~/.kiro/agents/` and adds the
`evosteer-tools` entry to `~/.kiro/settings/mcp.json`. Running it twice changes nothing.
Options: `--manifest PATH`, `--agents-dir PATH`, `--mcp-config PATH`. It exits with code 1
if the package version differs from the manifest `version`, if a file is missing, or if
the MCP config is not valid JSON.

---

## 3. Initialize: first-time setup

### 3.1 Dry runs

No setup. Go to [section 5](#5-dry-runs).

### 3.2 Live runs: credentials

Pick one, as the **same OS user that runs the Gateway**. The tool server is a child of the
Gateway and inherits its user and environment.

**Login session (works on the free tier):**

```bash
kiro-cli login
kiro-cli whoami -f json     # must exit 0 and print JSON with accountType and provider
```

**API key:** set `KIRO_API_KEY` in the Gateway's environment before you start it. Never put
the key in a config file: `init` rejects a config that contains it.

Then choose how the experiment authenticates with `runner.auth` in its config:

| `runner.auth` | Behavior |
|---|---|
| `api_key` (default) | Uses `KIRO_API_KEY`. Preflight fails with exit code 3 if it is unset |
| `login` | Uses the `kiro-cli login` session. `KIRO_API_KEY` is not needed and is never passed to `kiro-cli` |
| `auto` | `api_key` when `KIRO_API_KEY` is set and non-empty, otherwise `login` |

Docker isolation (`isolation.docker: true`) works only with `api_key`.

Before a live run, preflight runs `kiro-cli whoami -f json` (no model call, no credits,
30 second timeout). It reports the resolved mode and the login provider, never the email.
A failed probe returns exit code 3 and starts nothing.

### 3.3 Server environment (optional)

The tool server reads these from its own environment (the Gateway's environment):

| Variable | Default | Meaning |
|---|---|---|
| `EVOSTEER_RUNS_DIR` | `<repo>/runs` | Where experiments are stored. Relative values resolve against the repo |
| `EVOSTEER_RUNS_DIRS` | none | Extra allowed parents for a tool's `runs_dir` argument, separated by `;` on Windows (`:` elsewhere). Any other `runs_dir` is refused |
| `EVOSTEER_MAX_RUNS_CEILING` | `1000` | Highest `max_runs` a tool call may request |
| `EVOSTEER_ALLOW_ANY_BINARY` | unset | `1` lets `runner.binary` be any program. Otherwise its file name must be `kiro-cli` (optionally `.exe`, `.cmd`, `.bat` or `.ps1`) |
| `KIRO_API_KEY` | unset | API key for `api_key` and `auto` auth. Never shown, logged or accepted as a tool parameter |
| `LOCALAPPDATA`, `APPDATA` | set by Windows | Where `kiro-cli` keeps its login session. Keep them in the environment |

The `evosteer` command line ignores the first four. It stores experiments in `./runs` (or
`--runs-dir`) and has no `max_runs` ceiling.

---

## 4. Add an experiment

An experiment is a folder `runs/<name>/` created by `init` from a config. `init` validates
the whole config, lists every problem at once, and creates nothing until the config is
valid. It refuses a name that already exists.

Names must match `[A-Za-z0-9._-]+`, can't be `.` or `..`, and can't end in `.`.

`init` freezes the resolved config into `runs/<name>/config.json`. Later edits to the YAML
don't change an existing experiment. To try different settings, create a new experiment.
Only `generations`, `max_runs` and held-out `repeats` can change per command.

### 4.1 From a config file (recommended)

1. Copy a starting point:

   | File | Starting point for |
   |---|---|
   | `experiment.yaml` | Full defaults with comments (8 genomes, 6 generations, 4 train tasks) |
   | `demo/dry.yaml` | Small dry setup (4 genomes, 3 generations) |
   | `demo/live.yaml` | Smallest live setup (2 genomes, 1 generation, 1 task, `auth: auto`) |

2. Relative paths in a config file resolve against **the file's own folder**. A copy in the
   repo root needs `tasks_dir: tasks` and `pool_path: rules.yaml`.
3. Set the fields you want from [section 9.2](#92-config-file-fields).
4. Create the experiment.

Example `my-medium.yaml` in the repo root:

```yaml
name: my-medium
seed: 7
tasks_dir: tasks
pool_path: rules.yaml
population_size: 6
elite_k: 2
generations: 4
repeats: 1
heldout_repeats: 2
p_crossover: 0.7
p_llm: 0.2
budget_max_runs: 110
hand_written: [test-first, run-after-edit, read-before-edit, small-diffs,
               preserve-behavior, follow-conventions, no-new-deps, check-cli-usage]
runner:
  auth: auto
isolation:
  isolate_home: true
```

From Crew (paths are relative to the repo root, or absolute):

> Init an experiment named med-live using config_path my-medium.yaml.

From a terminal:

```bash
evosteer init med-live --config my-medium.yaml
```

### 4.2 Inline config from Crew (`config_json`)

The agent has no shell and can't write files, so to create an experiment from chat with
settings no file has, pass the config inline. Relative paths resolve against the repo root.

> Init an experiment named quick4 with config_json {"name": "quick4", "seed": 3,
> "tasks_dir": "tasks", "pool_path": "rules.yaml", "population_size": 4, "elite_k": 2,
> "generations": 2, "budget_max_runs": 40, "runner": {"auth": "auto"}}

Omitted fields take the defaults in [section 9.2](#92-config-file-fields), which are not the
values in `experiment.yaml`. In particular `seed` is `0`, `hand_written` is empty, and
`elite_k` is `3`, so `population_size` must be at least 4 unless you set `elite_k`.

### 4.3 Add tasks

A task is a folder inside `tasks_dir`:

```text
tasks/<task-id>/
  prompt.md        what the agent is asked to do
  repo_template/   starting files copied into the workspace (must not contain tests/)
  tests/           hidden pytest tests, copied in only for scoring
  task.yaml        optional settings, see section 9.3
```

Every task with `split: train` is used for evolution, and every `split: heldout` task is used
only by `eval_heldout`. A task id can't be in both. Included tasks: train `csv-stats`,
`fizzbuzz-cli`, `slugify-lib`, `todo-json-store`; held-out `roman-numerals`, `word-freq`.
`demo/live-tasks/` holds only `fizzbuzz-cli`.

To use a subset, make a new folder with copies of the tasks you want and point `tasks_dir`
at it. Each train task adds `population_size × repeats` runs to generation 0. Editing a
task's files changes its content hash, so cached results for it are not reused.

### 4.4 Add rules

Genomes are built from the rule pool (`rules.yaml`, 18 rules):

```yaml
- id: test-first
  category: testing
  text: Before editing code, read the task and write or update a test ..., then make it pass.
```

Add entries with a unique `id`. Each rule's text must fit `limits.max_rule_chars`. Rules the
LLM mutator writes during a run are stored in the experiment (`pool_additions` in each
`gen_NNN/population.json`), not in `rules.yaml`.

---

## 5. Dry runs

A dry run swaps `kiro-cli` for a fake runner. A score is a hash of the steering text and
task id, so it checks the pipeline (config, tasks, breeding, budget, reports) and says
nothing about steering quality. Dry runs need no credentials, make no network calls and are
reproducible: the same seed and config give the same results.

Dry results are labelled as synthetic: `report.md` starts with a banner, and
`experiment_status` returns `dry_run: true`. An experiment holds dry or live results, never
both. A live run on a dry experiment, or the reverse, fails and tells you to create a new
experiment. Use two names, for example `med-dry` and `med-live`.

### From Crew

One-call demo, no setup (`demo/dry.yaml`: 4 genomes, 3 generations, 4 tasks, then
held-out eval and report):

> Run the dry demo.

Your own experiment:

> Init an experiment named med-dry using config_path my-medium.yaml.
> Run med-dry with dry_run true.
> Run eval_heldout for med-dry with dry_run true, then produce the report.

### From a terminal

```bash
evosteer init med-dry --config my-medium.yaml
evosteer run med-dry --dry-run
evosteer eval-heldout med-dry --dry-run
evosteer report med-dry
```

---

## 6. Live runs

Each evaluation launches `kiro-cli chat` in a temporary workspace and scores the result with
the task's hidden tests. Live runs spend credits. Do [section 3.2](#32-live-runs-credentials)
first.

The command EvoSteer runs is:

```text
<binary> chat <engine_flag> --no-interactive <trust_flags...> <agent_flag> evaluated
         [<model_flag> <model>] [stream-json flags] <extra_args...> "<task prompt>"
```

### From Crew

Smallest live check (`demo/live.yaml`: 2 genomes, 1 generation, `fizzbuzz-cli`,
2 runs, cap 4):

> Run the live demo.

Your own experiment:

> Init an experiment named med-live using config_path my-medium.yaml.
> Run med-live with dry_run false, max_runs 110.
> Run eval_heldout for med-live with repeats 2.

The agent relays the preflight warnings, including `AUTH: resolved mode is ...`.

### From a terminal

```bash
evosteer init med-live --config my-medium.yaml
evosteer run med-live --max-runs 110
evosteer eval-heldout med-live --repeats 2
evosteer report med-live
```

### Budget

`budget_max_runs` caps every `kiro-cli` launch in the experiment: evaluations, retries and
LLM mutator calls. The count is kept in `budget.json` and adds up across `run`, `resume`
and `eval_heldout`. At the cap the job stops with `budget_exhausted` (exit code 2) and keeps
finished generations. Raise the cap on the next call with `max_runs`. The agent asks you to
approve a new cap before it does this.

Approximate run count, with T train tasks, R = `repeats`, P = `population_size`,
E = `elite_k`:

```text
generation 0           P × T × R
each later generation  (P − E) × T × R          elites are cached, not re-run
mutator calls          about p_llm × (P − E) per generation after the first
eval_heldout           3 genomes × held-out tasks × heldout_repeats
                       (2 genomes when hand_written is empty)
```

Measured training runs (dry, seed 42):

| Size | P | E | generations | R | tasks | runs | Use |
|---|---|---|---|---|---|---|---|
| Smoke | 2 | 1 | 1 | 1 | `demo/live-tasks` (T=1) | 2 | First live check (the live demo) |
| Tiny | 2 | 1 | 2 | 1 | `demo/live-tasks` (T=1) | 3 | Checks breeding live |
| Small | 4 | 2 | 3 | 1 | `tasks` (T=4) | 36 | Dry demo size; short live run |
| Medium | 6 | 2 | 4 | 1 | `tasks` (T=4) | 80 | Real signal |
| Full | 8 | 3 | 6 | 1 | `tasks` (T=4) | 132 | `experiment.yaml` defaults |
| Noisy-task | 8 | 3 | 6 | 3 | `tasks` (T=4) | 399 | Repeats average out flaky runs |

Live runs add retries for throttled launches. Set `budget_max_runs` about 20 % above the
runs column, plus the `eval_heldout` runs if you'll run it.

If the login session expires mid-run, the job stops and keeps its finished generations.
Run `kiro-cli login`, then `resume`.

---

## 7. Monitor, cancel, resume and report

| Action | Crew prompt | Terminal |
|---|---|---|
| Status | `Show experiment_status for med-live.` | Read `runs/med-live/` (section 11) |
| Job state | `What is the status of job <id>?` | n/a. The CLI runs in the foreground |
| Cancel | `Cancel job <id>.` | Ctrl+C |
| Continue | `Resume med-live with generations 6.` | `evosteer resume med-live --generations 6` |
| Report | `Produce the report for med-live.` | `evosteer report med-live` |

- `run`, `resume` and `eval_heldout` start a background job and return a `job_id` at once.
  The agent polls `job_status` until the job reaches a terminal state.
- Only one job per experiment can run at a time, across processes. A second start names the
  running job.
- `run` always starts at generation 0 and reuses cached results. To continue, use `resume`,
  which starts at the first generation without a `_COMPLETE` marker.
- `generations` is the target total. `resume` with `generations 6` on an experiment that
  finished 4 runs generations 4 and 5.
- Cancel stops launching new runs, stops runs in progress, and ends the job as `cancelled`.
  Finished generations are kept.
- A job with no progress for 60 minutes shows `stalled: true` in `job_status`.
- When the tool server starts, it marks jobs left `running` by a dead process as `failed`
  with reason `interrupted`. Resume them.

**Scheduled resume.** The app ships the paused cron `evosteer-nightly-resume` (02:00 daily).
It resumes the experiment `nightly-demo` if it has generations left. Create an experiment
with that name and enable the cron in the dashboard. For another experiment, edit the cron
`message` in `app.template.json`, re-render and update the app.

---

## 8. Use the evolved steering in real agents

An experiment produces one steering file, `runs/<exp>/report/best_steering.md`. The
`report` step writes it from the top-ranked genome of the last completed generation. Elites
carry over unchanged, so this is the best genome the search has kept. The file has exactly
the bytes the evaluated agent loaded as `.kiro/steering/evolved.md` during scoring, so you
can use it as is. From the recorded live demo:

```markdown
---
inclusion: always
---
# Project rules
- Before finishing, run the complete existing test suite, not only the tests you added, and make sure nothing regressed.
- Run tests with pytest and read the failure output carefully before changing code in response.
- Re-read the task statement at the end and check each stated requirement against the final behaviour before stopping.
```

### 8.1 Check that the result is worth using

1. **It comes from a live run.** `report.md` must not start with the "Synthetic dry-run
   scores" banner, and `experiment_status` must return `dry_run: false`. A dry run picks
   its "best" steering by hashing the text, so that file says nothing about quality.
2. **It wins on held-out tasks.** Run `eval_heldout`, then `report`. In the "Held-out
   evaluation" table of `report.md`, compare `best` with `baseline` (no steering) and with
   `hand_written`. Use the file only if `best` beats `baseline` by more than the `Std`
   column. Training fitness alone rewards rules that happen to suit the training tasks.
3. **The agent really read it (Q4 in [section 12](#12-unverified-day-one-values-q1-to-q4)).**
   Until Q4 is confirmed, a high score may not be caused by the steering.

### 8.2 Get the file and the data behind it

| From | How |
|---|---|
| Kiro Crew | Ask `Produce the report for med-live, then show me best_steering.md from its report folder.` The `report` result gives `data.report_dir`, and the `evosteer-agent` reads the file with `fs_read`. The agent can't write files, so copy the file yourself, or ask an agent that has write tools |
| Terminal | `evosteer report med-live`, then open `runs/med-live/report/best_steering.md` |
| Crew memory | When an experiment finishes, the `evosteer-agent` saves an `evosteer_experiment_summary` record with `best_genome_id`, `best_fitness` and `rule_ids`. Later sessions can find it by searching memory |

Crew experiments are stored under `<repo>/runs` (or `EVOSTEER_RUNS_DIR`). Every tool result
gives the exact path in `data.experiment_dir`.

Where the rest of the steering data lives inside `runs/<exp>/`:

| Data | File |
|---|---|
| Ranking and fitness of every genome in a generation | `gen_NNN/generation.json`: `ranking` (best first), `best_genome_id`, `fitness` (mean, std, n, harness errors) |
| Rule ids of every genome, in order, with parents and origin | `gen_NNN/population.json`: `genomes` |
| Text of the rules from `rules.yaml` | `pool.json` |
| Text of rules written by the LLM mutator (`origin: llm`) | `gen_NNN/population.json`: `pool_additions` |
| Held-out scores per genome and per task | `heldout/summary.json`: `rows` |
| What the agent did in each run | `gen_NNN/transcripts/`, `heldout/transcripts/` |

Only the best genome is written out as a steering file. To use another genome, for example
the runner-up in `ranking`, build the file by hand in the same format: the three front-matter
lines, the line `# Project rules`, then one `- <rule text>` line per rule id, in the order
`population.json` lists them.

### 8.3 Put it where the agent loads it

Copy the file under a descriptive name, such as `evosteer.md`:

```bash
mkdir -p ~/code/myproject/.kiro/steering
cp runs/med-live/report/best_steering.md ~/code/myproject/.kiro/steering/evosteer.md
```

| Agent | Where the file goes | Notes |
|---|---|---|
| Kiro IDE, or the Kiro CLI default agent, for one project | `<project>/.kiro/steering/evosteer.md` | Loaded automatically in that workspace |
| Kiro IDE or CLI, all projects | `~/.kiro/steering/evosteer.md` | Global steering. Where it conflicts with a workspace file, the workspace file wins |
| Kiro CLI custom agent | `<project>/.kiro/steering/evosteer.md`, plus `"resources": ["file://.kiro/steering/**/*.md"]` in the agent JSON | Custom agents don't load steering unless `resources` lists it. This is the setup EvoSteer scores with (`evaluated_agent`), so the results transfer most directly |
| Kiro Crew sessions | `.kiro/steering/` of the project the Gateway launches from, or of the active project. Or put the file in a folder of its own and add that folder under **Additional steering** in a session folder's settings (absolute path, or starting with `~`) | Applies from the next session |
| Other agents | Remove the three front-matter lines and paste the rule list into the agent's instruction file, for example `AGENTS.md` | Kiro also reads `AGENTS.md`, always included, with no inclusion modes |

A custom Kiro CLI agent that loads the evolved steering, saved in `.kiro/agents/` or
`~/.kiro/agents/`:

```json
{
  "name": "coder",
  "description": "Coding agent with EvoSteer-evolved steering",
  "prompt": "You are working in a Python repository. Complete the task and run the code you write.",
  "tools": ["*"],
  "allowedTools": ["read"],
  "resources": ["file://.kiro/steering/**/*.md"]
}
```

`inclusion: always` loads the rules in every chat. To load them only while matching files are
in context, change the front matter to:

```yaml
---
inclusion: fileMatch
fileMatchPattern: "**/*.py"
---
```

EvoSteer scored the rules with `always`, so other modes are untested.

### 8.4 How far the result carries over

The score was measured under fixed conditions:
- **Agent:** the evaluated agent's fixed prompt.
- **Model:** `runner.model`, or the CLI default when it is `null`.
- **Work:** the tasks in `tasks_dir`. The included tasks are small Python repos tested with pytest.
- **Other steering:** none. `isolate_home` hides your global steering.

In a real project the rules sit next to your own steering and `AGENTS.md`, under a
different prompt and on different work. Expect the benefit to hold best on work like the
training tasks.

To test the evolved rules against the steering you use today:
1. Add your current rules to `rules.yaml`, one entry each.
2. List them in `hand_written`.
3. Point `tasks_dir` at tasks that resemble your work, with some marked `split: heldout`.
4. Run a live experiment and `eval_heldout`.

The held-out table then compares no steering, your current rules, and the evolved file
side by side.

---

## 9. Parameter reference

### 9.1 Tool and command parameters

Every tool returns `{"status", "error", "exit_code", "warnings", "data"}` with secrets masked.

| Tool | Parameters | CLI equivalent |
|---|---|---|
| `demo` | `mode` (`dry` or `live`), `wait_s` (0 to 600, default 100) | none |
| `demo_status` | `mode`, `wait_s` | none |
| `init` | `experiment`, `config_path` **or** `config_json`, `runs_dir` | `evosteer init <exp> --config FILE` |
| `run` | `experiment`, `generations`, `dry_run`, `max_runs`, `runs_dir` | `evosteer run <exp> [--generations N] [--max-runs N] [--dry-run]` |
| `resume` | same as `run` | `evosteer resume <exp> [--generations N] [--max-runs N] [--dry-run]` |
| `eval_heldout` | `experiment`, `repeats`, `dry_run`, `runs_dir` | `evosteer eval-heldout <exp> [--repeats N] [--dry-run]` |
| `job_status` | `job_id` | none |
| `cancel_job` | `job_id` | Ctrl+C |
| `experiment_status` | `experiment`, `runs_dir` | none |
| `report` | `experiment`, `runs_dir` | `evosteer report <exp>` |

| Parameter | Default | Meaning |
|---|---|---|
| `generations` | config `generations` | Target total generation count, at least 1 |
| `max_runs` | config `budget_max_runs` | Run cap for this call, at least 1. Runs already used still count. Tools also enforce `EVOSTEER_MAX_RUNS_CEILING` |
| `repeats` | config `heldout_repeats` | Repeats per held-out task, at least 1 |
| `dry_run` | `false` | Fake runner, no credentials, no credits |
| `runs_dir` | server default (section 3.3) | Experiment folder root. Leave it out unless you need another root |
| `wait_s` | `100` | How long `demo` and `demo_status` wait before returning. If `data.final` is false, call `demo_status` again |

The CLI takes `--runs-dir DIR` before the command, for example
`evosteer --runs-dir D:/exp run med-dry --dry-run`. CLI paths resolve against the current
directory. Tool paths resolve against the repo root.

### 9.2 Config file fields

Every field is optional except `name`. Unknown fields are rejected.

**Top level**

| Field | Default | Rule | Meaning |
|---|---|---|---|
| `name` | required | `[A-Za-z0-9._-]+` | Label stored in the snapshot. The experiment name comes from `init` |
| `seed` | `0` | integer | Seeds every random choice |
| `tasks_dir` | `tasks` | folder with at least 1 train task | Where the tasks are |
| `pool_path` | `rules.yaml` | readable rule pool | Rules genomes are built from |
| `population_size` | `8` | at least 2 | Genomes per generation |
| `elite_k` | `3` | 1 ≤ `elite_k` < `population_size` | Best genomes kept unchanged |
| `generations` | `6` | at least 1 | Default target generation count |
| `repeats` | `1` | at least 1 | Runs per genome per train task per generation |
| `heldout_repeats` | `3` | at least 1 | Runs per genome per held-out task |
| `p_crossover` | `0.7` | 0 to 1 | Chance a child mixes two parents |
| `p_llm` | `0.3` | 0 to 1 | Chance a child is rewritten by the mutator agent from failure evidence. Each call costs one run. `0` turns it off |
| `tournament_size` | `2` | at least 1 | Parents are picked by tournaments of this size. Higher favours the fittest |
| `hand_written` | `[]` | rule ids from the pool | Control genome, seeded into generation 0 and compared in `eval_heldout` |
| `budget_max_runs` | `300` | at least 1 | Run cap (section 6) |
| `budget_max_credits` | `null` | above 0, or null | Credit cap. Only works when `runner.credit_regex` reads credits (Q2) |

**`runner`** (changing any of these invalidates the cache, so everything runs again)

| Field | Default | Meaning |
|---|---|---|
| `auth` | `api_key` | `api_key`, `login` or `auto` (section 3.2) |
| `binary` | `kiro-cli` | Program to launch: a name on `PATH` or an absolute path |
| `engine_flag` | `--v3` | Pins the agent harness. Must not be empty (Q1) |
| `agent_flag` | `--agent` | Flag that selects the evaluated agent (Q1) |
| `model_flag` | `--model` | Flag used when `model` is set |
| `model` | `null` | Model id for the evaluated agent. `null` uses the CLI default |
| `trust_flags` | `[--trust-all-tools]` | Lets the headless agent use tools without prompting |
| `output_format` | `text` | `text` or `stream-json` |
| `extra_args` | `[]` | Extra arguments added to every `kiro-cli` call |
| `credit_regex` | `null` | Regex that reads per-run credits from the output (Q2) |
| `env_passthrough` | `[KIRO_API_KEY, PATH, SYSTEMROOT, TEMP, TMP]` | Variables passed to runs. Allowed names: `KIRO_API_KEY`, `PATH`, `SYSTEMROOT`, `TEMP`, `TMP`, `LOCALAPPDATA`, `APPDATA`, `HOME`, `USERPROFILE`, `PATHEXT`, `COMSPEC`, `WINDIR`, `LANG`, `LC_ALL`, `TZ`. Login mode adds `LOCALAPPDATA` and `APPDATA` and drops `KIRO_API_KEY` |

**`eval`**

| Field | Default | Meaning |
|---|---|---|
| `workers` | `2` | Runs in parallel. Drops automatically when most runs in a round are throttled |
| `max_retries` | `2` | Retries for throttled runs (0 to 10). Other failures run once. Each retry counts against the budget |
| `backoff_s` | `30.0` | Seconds to wait before a retry |
| `racing` | `true` | With `repeats` > 1, stop evaluating genomes that can no longer reach the top `elite_k` |
| `repeats`, `elite_k` | top-level values | Override the top-level values for evaluation and racing only. Usually leave them out |

**`isolation`**

| Field | Default | Meaning |
|---|---|---|
| `isolate_home` | `true` | Each run gets a temporary fake home, so your `~/.kiro/steering` can't leak in. In login mode only the session database is copied in, and it is deleted after the run |
| `allow_global_steering` | `false` | Skip the steering-leak check when `isolate_home` is off |
| `guard_hook` | `false` | Install a guard hook in the workspace |
| `docker` | `false` | Run inside a container. `api_key` auth only |
| `docker_image` | `""` | Image to use when `docker` is true |
| `docker_network` | `bridge` | Docker network |

Without Docker, runs use a local sandbox with `--trust-all-tools`, which is not a security
boundary. Preflight warns about this.

**`limits`**

| Field | Default | Meaning |
|---|---|---|
| `min_rules` | `1` | Fewest rules in a genome |
| `max_rules` | `12` | Most rules in a genome |
| `max_rule_chars` | `600` | Longest allowed rule text |
| `max_total_chars` | `4000` | Longest rendered steering file |

**Agents**

| Field | Rule | Meaning |
|---|---|---|
| `evaluated_agent` | Explicit `tools` list. `resources` must include `file://.kiro/steering/**/*.md` | Agent written into each task workspace. Its prompt is fixed, so only steering varies |
| `mutator_agent` | `tools` and `allowedTools` may contain only `read` | Agent that rewrites rules for `p_llm` |

Change the agents only to measure a different agent setup.

### 9.3 `task.yaml` fields

| Field | Default | Meaning |
|---|---|---|
| `split` | `train` | `train` (evolution) or `heldout` (`eval_heldout` only) |
| `timeout_s` | `600` | Time limit for one agent run (included tasks: 180) |
| `test_timeout_s` | `120` | Time limit for the hidden tests (included tasks: 60) |
| `expected_tests` | none | Expected test count, checked when scoring |

---

## 10. Tuning: which parameters change the results

| To get | Change | Cost |
|---|---|---|
| A wider search, more varied genomes | Raise `population_size` | `P × T × R` more runs in generation 0, `(P − E) × T × R` per later generation |
| More improvement over time | Raise `generations`, or `resume` with a higher target | `(P − E) × T × R` per generation |
| Faster convergence on the current best | Raise `elite_k` or `tournament_size` | Less exploration. Higher `elite_k` also lowers runs per generation |
| More exploration | Lower `elite_k` or `tournament_size`, raise `p_crossover` | More runs per generation with a lower `elite_k` |
| Rules rewritten from real failures | Raise `p_llm` (live only gives real rewrites) | One run per mutator call |
| Less noise from flaky agent runs | Raise `repeats` and keep `eval.racing: true` | Up to `R` times the runs. Racing claws some back |
| A more reliable held-out comparison | Raise `heldout_repeats`, add held-out tasks | 3 genomes × tasks × repeats |
| Steering for a different kind of work | New `tasks_dir` and a matching rule pool | Depends on the task count |
| Shorter or longer steering files | `limits.max_rules`, `limits.max_total_chars` | None |
| A different evaluated model | `runner.model` | Cache is invalidated, so everything runs again |
| A different starting population | `seed` | None |
| A baseline to beat | `hand_written` | One extra genome in generation 0 |
| Faster wall-clock time | `eval.workers` (watch for throttling) | Same runs. Results don't change |

A run's score is the share of the task's hidden tests that pass. A genome's fitness is the
mean over its runs, across tasks and repeats. Runs that end in a harness error (timeout,
pytest crash) are counted separately and left out of the mean. With only a few easy tasks,
most genomes tie at 1.0. More or harder tasks spread the scores out.

---

## 11. Output files, exit codes and job states

```text
runs/<exp>/
  config.json        resolved config snapshot, written by init
  pool.json          snapshot of the rule pool (rules.yaml) taken by init
  budget.json        runs used, credits, and whether the experiment is dry
  cache.jsonl        cached evaluation results
  progress.jsonl     one line per generation start and end
  jobs.json          job records from the Crew tool server
  run.lock           present while a process runs the experiment
  gen_000/ ...       population.json (genomes and mutator-written rules), results.jsonl,
                     generation.json (fitness and ranking), transcripts/, _COMPLETE when finished
  heldout/           summary.json, results.jsonl, transcripts/
  report/            report.md, fitness.png, best_steering.md, diff.patch
```

`best_steering.md` is the evolved steering file (see [section 8](#8-use-the-evolved-steering-in-real-agents)).
`diff.patch` compares it with the empty baseline. `runs/` is git-ignored, so copy results you
want to keep into `docs/evidence/`.

| Exit code | Meaning | Job state |
|---|---|---|
| 0 | Success | `succeeded` |
| 1 | Error: bad config, missing experiment, dry/live mix, a step failed | `failed` |
| 2 | Budget exhausted | `budget_exhausted` |
| 3 | Preflight failed: no key in `api_key` mode, login probe failed, `kiro-cli` missing, Docker with login, steering leak | `failed` |
| n/a | Cancelled by `cancel_job` or Ctrl+C | `cancelled` |

---

## 12. Unverified day-one values (Q1 to Q4)

These `experiment.yaml` values are design defaults. The recorded live demo in
`docs/evidence/demo-live-20261203-155358/` ran 2 genomes to a score of 1.0 with them, in
login mode under `isolate_home: true`. That shows `kiro-cli` accepts the flags and
authenticates under a fake home, but it doesn't settle Q2 or Q4.

| Id | Value | Open question |
|---|---|---|
| Q1 | `engine_flag: "--v3"`, `agent_flag: "--agent"`, `model_flag: "--model"` | Flag names come from the Kiro headless docs. Check `kiro-cli chat --help` |
| Q2 | `credit_regex: null`, `budget_max_credits: null` | Unknown whether `kiro-cli` prints per-run credits. Only `budget_max_runs` guards spending |
| Q3 | `isolate_home: true` | Whether `kiro-cli` authenticates with only `KIRO_API_KEY` under a fake home. If not, set `isolate_home: false` and use Docker, or move `~/.kiro/steering` aside |
| Q4 | Evaluated agent lists the steering glob in `resources` | Whether the agent really loads the workspace steering. Confirm with a canary rule |

To check them with an API key, set `KIRO_API_KEY` and run `pytest -m kiro`
(`tests/integration/test_dayone_kiro.py`).

---

## 13. Troubleshooting and further docs

| Symptom | Fix |
|---|---|
| Agent says it has no EvoSteer tools | The agent's `tools` must contain `@evosteer:evosteer-tools`. Update the app and check `~/.kiro/agents/evosteer--evosteer-agent.json` |
| MCP server failed or disconnected | Run `<repo>/.venv/Scripts/python.exe -m evosteer.mcp_server` by hand and read the error. It waits silently on stdin when healthy (Ctrl+C to stop) |
| Edits have no effect | See the table in section 2.5 |
| `init` says the config file isn't found | Tool paths resolve against the repo root. Use a repo-relative or absolute path |
| Live run fails with exit code 3 | Read each error line. As the Gateway's OS user run `kiro-cli login` and `kiro-cli whoami -f json`, then restart the Gateway |
| "has dry-run (synthetic) results" | Create a new experiment for the live run |
| Job stuck `running` after a crash | Restart the Gateway (the job becomes `failed: interrupted`), then `resume` |

Run the tests with `python -m pytest -q`. `pytest -m kiro` adds the real `kiro-cli` checks.

Other documents:

- `GETTING_STARTED_CREW.md`: step-by-step Crew setup with failure-path checks
- `DEMO.md`: Crew prompts for the dry and live demos
- `USAGE.md`: the earlier usage guide (this README supersedes it where they differ)
- `docs/kiro-cli-login-verification.md`: how `kiro-cli` finds the login session
- `IMPROVEMENTS.md`: open work items
