# EvoSteer usage guide

How to run dry and live experiments of any size, and every setting EvoSteer exposes.
Everything here matches the code in `evosteer/` as of this version.

- **Dry run:** uses a fake runner. No `kiro-cli` calls, no credentials, no credits. Scores
  are a hash of the steering text, so dry runs check the plumbing, not real quality.
- **Live run:** each evaluation launches `kiro-cli chat` on a real task and scores it with
  that task's hidden tests. It needs a login session or `KIRO_API_KEY`, and spends credits.

Contents:
1. [Quick start](#1-quick-start)
2. [Choosing a size](#2-choosing-a-size)
3. [Making your own experiment config](#3-making-your-own-experiment-config)
4. [Running from Kiro Crew](#4-running-from-kiro-crew)
5. [Running from the command line](#5-running-from-the-command-line)
6. [Budget and cost](#6-budget-and-cost)
7. [Config reference](#7-config-reference)
8. [Tasks and the rule pool](#8-tasks-and-the-rule-pool)
9. [Environment variables](#9-environment-variables)
10. [Output files](#10-output-files)
11. [Exit codes and job states](#11-exit-codes-and-job-states)
12. [Known limits](#12-known-limits)

---

## 1. Quick start

### From Kiro Crew (no setup)

Start a new task with `evosteer-agent`:

| Prompt | What happens |
|---|---|
| `Run the dry demo.` | `demo/dry.yaml`: 4 genomes, 3 generations, 4 train tasks, held-out eval, report. Free. |
| `Run the live demo.` | `demo/live.yaml`: 2 genomes, 1 generation, 1 task, 2 real runs (cap 4), report. |

Each call creates a fresh experiment `demo-<mode>-<UTC timestamp>`. See `DEMO.md`.

### From a terminal (Git Bash, repo root)

```bash
source .venv/Scripts/activate
evosteer init mydry --config demo/dry.yaml
evosteer run mydry --dry-run
evosteer eval-heldout mydry --dry-run
evosteer report mydry
```

For a live run, drop `--dry-run` and make sure you are logged in (`kiro-cli whoami -f json`).

---

## 2. Choosing a size

The size of a run is set by these config fields:

| Field | Effect |
|---|---|
| `population_size` | Genomes evaluated per generation |
| `generations` | Number of generations (`gen_000` … `gen_<n-1>`) |
| `elite_k` | Best genomes carried unchanged into the next generation |
| `repeats` | Times each genome runs each train task per generation |
| `tasks_dir` | Which tasks exist. Every `split: train` task is used for training |
| `heldout_repeats` | Repeats per task in `eval-heldout` |
| `budget_max_runs` | Hard cap on `kiro-cli` launches for the experiment |

### Suggested sizes

The "runs" column is the training run count measured in a dry run of each size (seed 42,
other settings from `experiment.yaml`). T is the number of train tasks: 4 in `tasks/`
and 1 in `demo/live-tasks/`.

| Size | `population_size` | `elite_k` | `generations` | `repeats` | tasks | runs | Use |
|---|---|---|---|---|---|---|---|
| Smoke | 2 | 1 | 1 | 1 | `demo/live-tasks` (T=1) | 2 | First live check (= live demo) |
| Tiny | 2 | 1 | 2 | 1 | `demo/live-tasks` (T=1) | 3 | Checks that breeding works live |
| Small | 4 | 2 | 3 | 1 | `tasks` (T=4) | 36 | Dry demo size; a short live run |
| Medium | 6 | 2 | 4 | 1 | `tasks` (T=4) | 80 | Real signal, under an hour of agent time |
| Full | 8 | 3 | 6 | 1 | `tasks` (T=4) | 132 | `experiment.yaml` defaults |
| Noisy-task | 8 | 3 | 6 | 3 | `tasks` (T=4) | 399 | Repeats average out flaky results |

Live runs use the same number of evaluations. They add retries for throttled or failed
launches, plus LLM mutator calls (about `p_llm` × (`population_size` − `elite_k`) per
generation after the first). Set `budget_max_runs` about 20 % above the runs column, plus
`eval-heldout` if you'll run it. A dry run can use any size for free. Dry runs of the
Full size finish in seconds.

### Picking dry or live

| You want to | Use |
|---|---|
| Check config, tasks and the Crew integration | dry |
| Demo the evolution loop and reports | dry |
| Measure whether steering rules help a real agent | live |
| Find out how long one real run takes | live, Smoke size |

The same config works for both. Dry or live is chosen when you run (`--dry-run` /
`dry_run: true`), not in the config file.

---

## 3. Making your own experiment config

1. Copy a starting point into the repo root (or anywhere):
   - `demo/live.yaml`: smallest live setup, `runner.auth: auto`
   - `demo/dry.yaml`: small dry setup
   - `experiment.yaml`: full defaults with comments
2. Fix the relative paths. They resolve against **the config file's folder**. A copy in the
   repo root needs `tasks_dir: tasks` (or `demo/live-tasks`) and `pool_path: rules.yaml`.
3. Set the size fields from [section 2](#2-choosing-a-size) and `budget_max_runs`.
4. For live runs, set `runner.auth` (see [7.2](#72-runner)).
5. Create the experiment under a new name. `init` refuses a name that already exists.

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

`init` validates the whole file. It lists every problem at once (exit code 1) and creates
nothing until the config is valid.

`init` copies the resolved config into `runs/<experiment>/config.json`. Later edits to the
YAML file don't affect an existing experiment. To change settings, create a new experiment.
`--generations` and `--max-runs` / `max_runs` can still be set per command.

---

## 4. Running from Kiro Crew

The `evosteer-agent` turns plain requests into tool calls. Give config paths relative to the
repo root or as absolute paths. The server resolves them against the repo, not the Crew
task folder.

### Typical prompts

```text
Init an experiment named exp-med using config_path my-medium.yaml.
Run exp-med with dry_run true.
Run exp-med with dry_run false, max_runs 110.
Resume exp-med with generations 6.
Run eval_heldout for exp-med with repeats 2.
Show experiment_status for exp-med.
Produce the report for exp-med.
Cancel job <job id>.
```

Run a dry and a live version of the same config under two names, for example
`exp-med-dry` and `exp-med-live`.

### Tools and parameters

| Tool | Parameters | Notes |
|---|---|---|
| `demo` | `mode` (`dry`/`live`), `wait_s` (0–600, default 100) | Fresh experiment, runs, waits, returns final result |
| `demo_status` | `mode`, `wait_s` | Result of the newest demo of that mode, no ids needed |
| `init` | `experiment`, `config_path` **or** `config_json`, `runs_dir` | Prefer `config_path` (see [12](#12-known-limits)) |
| `run` | `experiment`, `generations`, `dry_run`, `max_runs`, `runs_dir` | Background job from generation 0 |
| `resume` | `experiment`, `generations`, `dry_run`, `max_runs`, `runs_dir` | Continues after the last completed generation |
| `eval_heldout` | `experiment`, `repeats`, `dry_run`, `runs_dir` | Baseline vs hand-written vs best, on held-out tasks |
| `job_status` | `job_id` | `queued`, `running`, `succeeded`, `failed`, `budget_exhausted`, `cancelled`, plus `stalled` |
| `cancel_job` | `job_id` | Stops at the next generation boundary |
| `experiment_status` | `experiment`, `runs_dir` | Generations done, best fitness, runs used and cap |
| `report` | `experiment`, `runs_dir` | Writes the report folder |

- `generations` is the **target total**, not "this many more". `resume` with `generations 6`
  on an experiment that finished 4 runs generations 4 and 5.
- `max_runs` overrides `budget_max_runs` for that call. Runs already used still count.
- The job-starting tools return at once with a `job_id`. The agent then polls `job_status`.
- Only one job per experiment at a time. A second start names the running job.

### Scheduled resume

`app.json` defines the paused cron `evosteer-nightly-resume` (02:00 daily). It resumes
`nightly-demo` if generations remain. To use it, create an experiment named `nightly-demo`
and enable the cron in the Crew dashboard. For a different experiment, edit the cron
`message` and update the app.

---

## 5. Running from the command line

Run from the repo root with the venv active. The CLI resolves paths against the
**current directory**, and its default runs folder is `./runs`.

```text
evosteer [--runs-dir DIR] init         <exp> --config <file.yaml>
evosteer [--runs-dir DIR] run          <exp> [--generations N] [--max-runs N] [--dry-run]
evosteer [--runs-dir DIR] resume       <exp> [--generations N] [--max-runs N] [--dry-run]
evosteer [--runs-dir DIR] eval-heldout <exp> [--repeats N] [--dry-run]
evosteer [--runs-dir DIR] report       <exp>
evosteer crew-manifest [--template app.template.json] [--output app.json]
evosteer crew-install [--manifest app.json] [--agents-dir DIR] [--mcp-config FILE]
```

Examples:

```bash
# Same config, dry and live, side by side
evosteer init med-dry  --config my-medium.yaml
evosteer init med-live --config my-medium.yaml
evosteer run med-dry --dry-run
evosteer run med-live --max-runs 110

# Grow an experiment: 4 generations, then extend to 8 with a bigger cap
evosteer run grow --generations 4
evosteer resume grow --generations 8 --max-runs 250

# Use the same runs folder as Crew
evosteer --runs-dir "<repo>/runs" run med-dry --dry-run
```

Ctrl+C stops after the current generation. Completed generations are kept, so use
`resume` to continue.

---

## 6. Budget and cost

`budget_max_runs` counts every `kiro-cli` launch: evaluation runs, retries and LLM mutator
calls. It is stored in `runs/<exp>/budget.json` and adds up across `run`, `resume` and
`eval-heldout`. At the cap the job stops with `budget_exhausted` (exit code 2). Raise the
cap with `resume … --max-runs N`.

Approximate run count, with T train tasks and R = `repeats`:

```text
generation 0          : population_size × T × R
each later generation : (population_size − elite_k) × T × R      (elites are cached)
mutator calls         : about p_llm × (population_size − elite_k) per new generation
eval-heldout          : 3 genomes × held-out tasks × heldout_repeats
                        (2 genomes when hand_written is empty)
```

- **Caching:** results are cached by genome, task content, repeat and runner settings
  (`cache.jsonl`). A genome that survives is not re-run. A change to the task files or to
  the runner settings makes everything run again.
- **Racing** (`eval.racing: true`, only with `repeats > 1`): genomes that can no longer reach
  the top `elite_k` stop early, which saves runs.
- **Credits:** set `budget_max_credits` only once `runner.credit_regex` correctly reads
  credits from `kiro-cli` output (unverified, Q2 in `README.md`).

Time per live run depends on the task. `timeout_s` caps each run (fizzbuzz: 180 s), and
`eval.workers` runs that many in parallel.

---

## 7. Config reference

All fields are optional except `name`. Unknown fields inside sections are rejected.
`KIRO_API_KEY` can never be put in a config file.

### 7.1 Top level

| Field | Default | Rule | Meaning |
|---|---|---|---|
| `name` | required | `[A-Za-z0-9._-]+` | Label stored in the snapshot. The experiment name comes from `init` |
| `seed` | `0` | integer | Seeds every random choice. Same seed and config give the same dry run |
| `tasks_dir` | `tasks` | existing folder with ≥ 1 train task | Task folders |
| `pool_path` | `rules.yaml` | readable rule pool | Rules genomes are built from |
| `population_size` | `8` | ≥ 2 | Genomes per generation |
| `elite_k` | `3` | 1 ≤ k < population_size | Survivors kept unchanged |
| `generations` | `6` | ≥ 1 | Default target generation count |
| `repeats` | `1` | ≥ 1 | Runs per genome per train task |
| `heldout_repeats` | `3` | ≥ 1 | Runs per genome per held-out task |
| `p_crossover` | `0.7` | 0–1 | Chance a child mixes two parents |
| `p_llm` | `0.3` | 0–1 | Chance a child is rewritten by the LLM mutator (costs a run, live only). `0` disables it |
| `tournament_size` | `2` | ≥ 1 | Parent selection pressure. Higher favours the fittest |
| `hand_written` | `[]` | rule ids from the pool | Control genome. Seeded into generation 0 and compared in `eval-heldout` |
| `budget_max_runs` | `300` | ≥ 1 | Launch cap (section 6) |
| `budget_max_credits` | `null` | > 0 or null | Credit cap. Needs `credit_regex` |

### 7.2 `runner`

| Field | Default | Meaning |
|---|---|---|
| `auth` | `api_key` | `api_key`: needs `KIRO_API_KEY`. `login`: uses the `kiro-cli login` session. `auto`: the key when set, otherwise login. Docker isolation works only with `api_key` |
| `binary` | `kiro-cli` | Program to launch, a name on PATH or a full path |
| `engine_flag` | `--v3` | Pins the harness. Must not be empty (unverified, Q1) |
| `agent_flag` | `--agent` | Flag that selects the evaluated agent (unverified, Q1) |
| `model_flag` | `--model` | Flag used when `model` is set |
| `model` | `null` | Model id. `null` uses the CLI default |
| `trust_flags` | `[--trust-all-tools]` | Lets the headless agent use tools without prompting |
| `output_format` | `text` | `text` or `stream-json` |
| `extra_args` | `[]` | Extra arguments appended to every `kiro-cli` call |
| `credit_regex` | `null` | Regex that pulls per-run credits from output (unverified, Q2) |
| `env_passthrough` | `[KIRO_API_KEY, PATH, SYSTEMROOT, TEMP, TMP]` | Environment variables passed to runs. Login mode also passes `LOCALAPPDATA` and `APPDATA` and always drops `KIRO_API_KEY` |

Changing any runner field changes the cache key, so the experiment runs everything again.

### 7.3 `eval`

| Field | Default | Meaning |
|---|---|---|
| `workers` | `2` | Parallel runs |
| `max_retries` | `2` | Retries for throttled or harness failures (0–10). Each retry counts against the budget |
| `backoff_s` | `30.0` | Wait before a retry, in seconds |
| `racing` | `true` | Drop hopeless genomes early when `repeats > 1` |
| `repeats`, `elite_k` | top-level values | Default to the top-level `repeats` and `elite_k`. Values set here override them for evaluation and racing. Usually leave them out |

### 7.4 `isolation`

| Field | Default | Meaning |
|---|---|---|
| `isolate_home` | `true` | Each run gets a temporary fake home, so your `~/.kiro/steering` can't leak in. In login mode only the session database is copied in, and it is deleted after the run |
| `allow_global_steering` | `false` | Skip the steering-leak check when `isolate_home` is off |
| `guard_hook` | `false` | Install a guard hook in the workspace |
| `docker` | `false` | Run in a container. `api_key` auth only |
| `docker_image` | `""` | Image when `docker: true` |
| `docker_network` | `bridge` | Docker network |

Without Docker, runs use a local sandbox with `--trust-all-tools`, which is not a security
boundary. Preflight warns about this.

### 7.5 `limits`

| Field | Default | Meaning |
|---|---|---|
| `min_rules` | `1` | Fewest rules in a genome |
| `max_rules` | `12` | Most rules in a genome |
| `max_rule_chars` | `600` | Longest allowed rule text |
| `max_total_chars` | `4000` | Longest rendered steering file |

### 7.6 Agents

- **`evaluated_agent`:** the agent definition written into each task workspace. It must
  have an explicit `tools` list, and `resources` must include
  `file://.kiro/steering/**/*.md`. The default prompt is fixed, so only the steering
  varies between genomes.
- **`mutator_agent`:** the agent that rewrites rules. `tools` and `allowedTools` may only
  contain `read`.

Change them only to test a different agent setup, since that changes what is being measured.

---

## 8. Tasks and the rule pool

### Tasks (`tasks_dir/<task-id>/`)

```text
prompt.md        what the agent is asked to do
repo_template/   starting files copied into the workspace
tests/           hidden tests, copied in only for scoring
task.yaml        optional settings
```

`task.yaml` fields:

| Field | Default | Meaning |
|---|---|---|
| `split` | `train` | `train` (used for evolution) or `heldout` (used only by `eval-heldout`) |
| `timeout_s` | `600` | Limit for one agent run |
| `test_timeout_s` | `120` | Limit for the hidden tests |
| `expected_tests` | none | Expected test count, checked when scoring |

Included tasks: train `csv-stats`, `fizzbuzz-cli`, `slugify-lib`, `todo-json-store`;
held-out `roman-numerals`, `word-freq`. `demo/live-tasks/` holds a copy of `fizzbuzz-cli` only.

To change the task set, make a new folder with copies of the task folders you want and
point `tasks_dir` at it. Fewer train tasks means fewer runs per generation. A task id
can't be both train and held-out.

### Rule pool (`rules.yaml`)

```yaml
- id: test-first
  category: testing
  text: Before editing code, ... then make it pass.
```

Genomes are ordered lists of rule ids from this pool. Rules must fit `limits`. The LLM
mutator can create new rules during a live run. They are recorded in the experiment, not
added to `rules.yaml`.

---

## 9. Environment variables

| Variable | Read by | Meaning |
|---|---|---|
| `EVOSTEER_RUNS_DIR` | Crew tool server | Default runs folder. Unset by default. Without it the server uses `<repo>/runs` |
| `KIRO_API_KEY` | `api_key` / `auto` auth | API key. Environment only. Never shown, logged or accepted as a parameter |
| `LOCALAPPDATA`, `APPDATA` | login auth | Where `kiro-cli` keeps its session (Windows). Passed to runs automatically |

---

## 10. Output files

```text
runs/<exp>/
  config.json        resolved config snapshot (from init)
  pool.json          rule pool snapshot
  budget.json        runs used and credits
  cache.jsonl        cached evaluation results
  progress.jsonl     one line per generation start and end
  jobs.json          Crew job records
  gen_000/ ...       per generation: population.json, results.jsonl,
                     generation.json (fitness summary), transcripts/, _COMPLETE
  heldout/           summary.json, results.jsonl, transcripts/
  report/            report.md, fitness.png, best_steering.md, diff.patch
```

`_COMPLETE` marks a finished generation. `resume` continues after the highest one.
`best_steering.md` is the evolved steering file, and `diff.patch` compares it with the
empty baseline.

---

## 11. Exit codes and job states

| Exit code | Meaning | Job state |
|---|---|---|
| 0 | Success | `succeeded` |
| 1 | Error (bad config, missing experiment, a step failed) | `failed` |
| 2 | Budget exhausted | `budget_exhausted` |
| 3 | Preflight failed: no key in `api_key` mode, login check failed, `kiro-cli` missing, Docker with login, steering leak | `failed` |
| n/a | Cancelled by `cancel_job` or Ctrl+C | `cancelled` |

When a login session expires mid-run, the job stops and keeps its completed generations.
The message says to run `kiro-cli login`, then `resume`.

---

## 12. Known limits

- **Unverified `kiro-cli` details:** Q1–Q4 in `README.md`. These are the `--v3`, `--agent`
  and `--model` flags, credit parsing, and whether the evaluated agent loads the steering
  files. Run the Smoke size live once and check `kiro-cli chat --help` before a big run.
- **`init` with `config_json`:** relative paths in an inline config resolve against the
  tool server's working directory, which under Crew is the task folder. Use `config_path`,
  or absolute paths inside `config_json`.
- **Demo sizes:** the `demo` tool always uses `demo/dry.yaml` and `demo/live.yaml`. To change
  the demo size, edit those files. For other sizes, use `init` and `run` with your own config.
- **Experiment names:** on Windows, avoid names that end in `.`, because Windows drops a
  trailing dot from folder names.
- **Linux and macOS:** login-mode session lookup (`XDG_DATA_HOME`) is unverified. See
  `docs/kiro-cli-login-verification.md`.
