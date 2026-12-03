# EvoSteer demo for Kiro Crew

Every task below works on its own. None of them depends on an earlier task, and they can
run in any order, as often as you like. Each `demo` call creates a fresh experiment named
`demo-<mode>-<UTC timestamp>` from a config bundled in `demo/`.

A demo is one tool call. `demo` starts the job, waits for it (up to 100 s per call) and
returns the final state, generations, best fitness, runs used and report folder together.
The planner therefore has nothing to split into start, poll and status steps. If the job
outlasts the wait, or a later step needs the result, `demo_status` with the same mode finds
the newest demo by itself. No step needs a job id handed over from an earlier step, so none
has to pause and ask you for one.

## One-time setup (before the demo, not a task)

1. Install or update the EvoSteer app in Crew (App Store, Update), then restart the Gateway.
2. For the live demo only: as the OS user that runs the Gateway, run `kiro-cli login` and
   check it with `kiro-cli whoami -f json`. Or set `KIRO_API_KEY` in the Gateway's
   environment. The live config uses `runner.auth: auto`, which takes the key when it's set
   and the login session otherwise.

## Tasks

Start each one as a new task with the `evosteer-agent`.

### 1. Tools check (instant, free)
> Call experiment_status for an experiment named ping and show me the result.

Expected: an error saying `ping` doesn't exist, with `data.experiment_dir` under
`D:\coding-and-modeling-stuff\python\hackathons\selfTraining\runs`. If the agent says it
has no evosteer tools, the app isn't attached. See the troubleshooting section in
`GETTING_STARTED_CREW.md`.

### 2. Dry demo (about a minute, free)
> Run the dry demo.

What it does: 3 generations of 4 genomes on the 4 training tasks with a fake runner, then a
held-out evaluation (baseline vs hand-written vs best), then the report.
Expected: final state `succeeded`, 3 generations, a best fitness, and a report folder with
`report.md`, `fitness.png`, `best_steering.md` and `diff.patch`.

### 3. Live demo (a few minutes, spends credits)
> Run the live demo.

What it does: 1 generation of 2 genomes (the hand-written control and one random genome) on
one task (`fizzbuzz-cli`), using real `kiro-cli` runs. That is 2 runs, capped at 4. No
mutator model calls, then the report.
Expected: warnings include `AUTH: resolved mode is login` (or `api_key`) and the login
provider, then final state `succeeded` with 2 runs used of 4.
If the login check fails, the tool returns an error telling you to run `kiro-cli login`,
and nothing is created.

### 4. Both, back to back
> Run the dry demo, then the live demo, and compare the two results.

## Where the results are

`D:\coding-and-modeling-stuff\python\hackathons\selfTraining\runs\demo-<mode>-<timestamp>\`
(set by `EVOSTEER_RUNS_DIR` in `app.json`). The report is in its `report\` folder. Every
tool result also gives the path in `data.experiment_dir`.

## Changing the demo

Edit `demo/dry.yaml` or `demo/live.yaml`. The live tasks are in `demo/live-tasks/`. Add a
task folder there to make the live demo bigger, and raise `budget_max_runs` to at least
`population_size × number of train tasks`.
