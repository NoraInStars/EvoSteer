# EvoSteer improvement tasks

Source: Independent code review and project review, with key claims checked against the code and runs/ data. Created 2026-12-03.

Each task can be fixed on its own, as one change with its own tests. Mark progress by editing the **Status** line of a task.

## Conventions for every task

- Each task is meant to be fixed on its own, as one change with its own tests.
- Run the full suite after each task: source .venv/Scripts/activate && python -m pytest -q -p no:cacheprovider
- Don't change existing test assertions unless the task changes the behaviour they test, and say so.
- No task may spend credits or call `kiro-cli chat` in tests. Use the fake runner or the fake kiro-cli from IMP-13.
- After a task changes app.json, agents/ or evosteer/mcp_server.py, update the EvoSteer app in Crew and restart the Gateway.

## Overview

| Order | ID | Title | Priority | Category | Effort | Status | Verified |
|---|---|---|---|---|---|---|---|
| 1 | [IMP-12](#imp-12-put-the-project-under-git-with-a-gitignore) | Put the project under git with a .gitignore | high | repo-hygiene | S | open | yes |
| 2 | [IMP-02](#imp-02-stop-the-agent-from-tampering-with-scoring) | Stop the agent from tampering with scoring | high | scoring-integrity | M | open | yes |
| 3 | [IMP-04](#imp-04-make-jsonl-files-survive-a-crash-mid-write) | Make JSONL files survive a crash mid-write | high | robustness | S | open | yes |
| 4 | [IMP-03](#imp-03-validate-tool-server-inputs-that-control-what-runs-and-what-it-costs) | Validate tool-server inputs that control what runs and what it costs | high | security | M | open | yes |
| 5 | [IMP-06](#imp-06-retry-only-failures-that-a-retry-can-fix) | Retry only failures that a retry can fix | medium | robustness | S | open | yes |
| 6 | [IMP-05](#imp-05-make-cancellation-take-effect-within-a-generation) | Make cancellation take effect within a generation | high | robustness | M | open | yes |
| 7 | [IMP-13](#imp-13-test-the-live-path-offline-with-a-fake-kiro-cli) | Test the live path offline with a fake kiro-cli | medium | testing | M | open | yes |
| 8 | [IMP-07](#imp-07-prevent-two-processes-from-running-the-same-experiment) | Prevent two processes from running the same experiment | medium | robustness | M | open | yes |
| 9 | [IMP-08](#imp-08-keep-the-tool-server-responsive-during-slow-tools) | Keep the tool server responsive during slow tools | medium | performance | S | open | no |
| 10 | [IMP-09](#imp-09-label-dry-run-results-as-synthetic-and-keep-them-apart-from-live-data) | Label dry-run results as synthetic and keep them apart from live data | medium | experiment-design | S | open | yes |
| 11 | [IMP-11](#imp-11-stop-reporting-healthy-long-jobs-as-stalled) | Stop reporting healthy long jobs as stalled | medium | robustness | S | open | yes |
| 12 | [IMP-10](#imp-10-remove-machine-specific-absolute-paths) | Remove machine-specific absolute paths | medium | portability | M | open | yes |
| 13 | [IMP-15](#imp-15-sort-dependencies-and-pin-the-scoring-toolchain) | Sort dependencies and pin the scoring toolchain | low | packaging | S | open | yes |
| 14 | [IMP-14](#imp-14-fix-stale-and-duplicated-documentation) | Fix stale and duplicated documentation | low | docs | M | open | yes |
| 15 | [IMP-01](#imp-01-make-the-benchmark-able-to-tell-good-steering-from-bad) | Make the benchmark able to tell good steering from bad | high | experiment-design | L | open | yes |

Effort: S is under an hour, M is a few hours, L is a day or more. Verified means the problem was confirmed in the code or run data, not only reported by a reviewer.

## Tasks

### IMP-01 Make the benchmark able to tell good steering from bad

- **Status:** open
- **Priority:** high, **effort:** L, **category:** experiment-design
- **Verified:** yes
- **Depends on:** nothing
- **Files:** `tasks/`, `evosteer/report.py`, `evosteer/service.py`, `experiment.yaml`, `demo/*.yaml`, `USAGE.md`

**Problem.** There are 4 small, fully specified train tasks and 2 held-out tasks, with repeats: 1 in training. A capable agent scores close to 100 % with no steering, so the search mostly selects on noise and the held-out comparison can't show a difference.

**Consequence.** The project can't show that evolved steering helps. Baseline, hand-written and best genomes score the same.

**Evidence**

- runs/demo-live-20261203-155358/gen_000/generation.json: both genomes have mean 1.0 (n=1)
- tasks/*/task.yaml: 4 train tasks, 2 held-out tasks
- experiment.yaml: repeats: 1, heldout_repeats: 3

**Fix**

1. Add tasks with headroom: underspecified prompts, existing code to change without breaking it, hidden edge cases, repos with a README or conventions that the steering could point to.
2. Raise the held-out set to at least 8 tasks, and keep train and held-out task ids separate.
3. Use repeats >= 3 in training, or re-evaluate only the elites with more repeats.
4. Report per-genome mean ± std, plus the per-task paired difference from the baseline, and state 'no significant difference' when the intervals overlap.
5. Add a random-genome control to eval_heldout next to baseline and hand-written.

**Done when**

- [ ] A live run of the empty baseline scores clearly below 1.0 on average across train tasks (target: mean <= 0.8).
- [ ] report.md shows mean ± std per genome and paired per-task differences from the baseline.
- [ ] eval_heldout covers at least 8 held-out tasks and includes a random-genome control.
- [ ] A new test checks that every task's stub template scores 0 (see IMP-13 notes).

**Notes.** This is design work, not a code fix. Measure baseline difficulty with a few live runs before tuning the search. Keep demo/live-tasks small so the live demo stays cheap.

### IMP-02 Stop the agent from tampering with scoring

- **Status:** open
- **Priority:** high, **effort:** M, **category:** scoring-integrity
- **Verified:** yes
- **Depends on:** nothing
- **Files:** `evosteer/scorer.py`, `evosteer/sandbox.py`, `tests/test_scorer.py`

**Problem.** After the agent run, only tests/ is replaced with the hidden tests. The scorer then runs `pytest tests` inside the workspace the agent wrote to, so a conftest.py, pytest.ini, setup.cfg, pyproject.toml, sitecustomize.py or .pth file from the agent is honoured.

**Consequence.** An agent running with --trust-all-tools can force tests to pass. The search rewards any steering that leads to it, so the evolved rules can learn to cheat.

**Evidence**

- evosteer/scorer.py:78-90: cmd is [python, -m, pytest, tests, -q, -p, no:cacheprovider, --junitxml=...] run in the workspace
- evosteer/evaluate.py:380-382: install_hidden_tests, then the scorer, in the same workspace
- isolation.guard_hook defaults to false (evosteer/sandbox.py:28)

**Fix**

1. Before scoring, delete conftest.py, pytest.ini, tox.ini, setup.cfg, pyproject.toml [tool.pytest] sections, sitecustomize.py, usercustomize.py and *.pth files anywhere in the workspace. Alternatively, copy only the task's source paths into a fresh scoring folder next to the hidden tests.
2. Run pytest with --noconftest, -c <scorer-owned ini outside the workspace>, --rootdir=<workspace>, and the interpreter with -I (isolated mode) or PYTHONNOUSERSITE=1.
3. Record in the ScoreResult when tampering files were found and removed, so it shows in transcripts and the report.

**Done when**

- [ ] New test: a fake agent that writes a conftest.py forcing every test to pass scores 0 on a stub task.
- [ ] New test: the same for pytest.ini with addopts that deselect all tests, and for sitecustomize.py.
- [ ] Existing scorer tests pass unchanged.
- [ ] The fizzbuzz reference solution in tests/integration/test_loop_offline.py still scores 1.0.

**Notes.** Check the Docker path as well: the scorer uses the sandbox command prefix and runs `python` inside the container.

### IMP-03 Validate tool-server inputs that control what runs and what it costs

- **Status:** open
- **Priority:** high, **effort:** M, **category:** security
- **Verified:** yes
- **Depends on:** nothing
- **Files:** `evosteer/config.py`, `evosteer/mcp_server.py`, `tests/`

**Problem.** Tool callers can set runner.binary, extra_args, trust_flags and env_passthrough through init(config_json) without validation. run and resume accept any max_runs >= 1 with no upper bound. runs_dir accepts any path.

**Consequence.** A tool call can run an arbitrary program with KIRO_API_KEY in its environment, raise the spending cap without approval, or write experiment folders anywhere. A string env_passthrough is iterated per character.

**Evidence**

- evosteer/config.py: no check on runner.binary, extra_args, trust_flags or env_passthrough
- evosteer/config.py:121-123 (_section): only lists are turned into tuples; a string is kept as-is
- evosteer/mcp_server.py: _check_max_runs only enforces max_runs >= 1
- evosteer/mcp_server.py: _anchored / _runs_dir accept any absolute path
- evosteer/dashboard/control.py:210 bounds max_runs at 100000; the tool server doesn't

**Fix**

1. In parse_config: require binary to be a bare program name or an absolute path to an existing file named kiro-cli(.exe/.cmd). Require extra_args, trust_flags and env_passthrough to be lists of strings. Reject env_passthrough entries outside an allow-list (KIRO_API_KEY, PATH, SYSTEMROOT, TEMP, TMP, LOCALAPPDATA, APPDATA, HOME, USERPROFILE).
2. In the tool server: reject max_runs above the experiment's budget_max_runs unless an explicit allow flag is set in the server environment (for example EVOSTEER_ALLOW_RAISE_BUDGET=1). Keep the agent's approval rule as the user-facing path.
3. Constrain runs_dir to the default runs root: resolve it and require it to be inside that root, or inside an allow-list from EVOSTEER_RUNS_DIRS.
4. Decide whether config_json may override runner and isolation at all. If not, reject those sections for tool-originated configs.

**Done when**

- [ ] New tests: config_json with runner.binary='calc.exe', a string env_passthrough, or an env_passthrough entry outside the allow-list is rejected with a field-named error and creates nothing.
- [ ] New test: run with max_runs above budget_max_runs returns an error when the allow flag is unset.
- [ ] New test: runs_dir outside the root is rejected.
- [ ] Existing demo, init and run tests pass.

**Notes.** Keep the CLI permissive where a local user runs it directly, or apply the same rules there and document them in USAGE.md section 7.2.

### IMP-04 Make JSONL files survive a crash mid-write

- **Status:** open
- **Priority:** high, **effort:** S, **category:** robustness
- **Verified:** yes
- **Depends on:** nothing
- **Files:** `evosteer/util.py`, `evosteer/evaluate.py`, `tests/test_util.py`

**Problem.** append_jsonl doesn't check whether the file already ends with a newline, so after a kill mid-write the next record is glued onto the broken line. read_jsonl only tolerates an unparseable last line and raises on any other.

**Consequence.** After a hard kill, resume fails with a raw JSONDecodeError from cache.jsonl, and the experiment can't continue until the file is edited by hand.

**Evidence**

- evosteer/util.py:52-64 (append_jsonl): opens 'ab' and writes the line without a newline guard
- evosteer/util.py:68-84 (read_jsonl): raises on a bad line that isn't the last
- evosteer/evaluate.py:156-159 (JsonlCache.__init__) calls read_jsonl; service.py doesn't catch the error

**Fix**

1. In append_jsonl, under the lock: if the file is non-empty and its last byte isn't b'\n', write b'\n' first.
2. Add a tolerant mode to read_jsonl (skip and log unparseable lines with their line number), and use it in JsonlCache and the result readers.
3. In JsonlCache, also skip records that fail JobResult.from_dict, with a warning.

**Done when**

- [ ] New test: write two records, truncate the file mid-way through the second, append a third; read_jsonl in tolerant mode returns records 1 and 3.
- [ ] New test: a resume on an experiment whose cache.jsonl has a corrupt middle line succeeds and logs a warning.
- [ ] Existing util and evaluate tests pass.

**Notes.** progress.jsonl and results.jsonl use the same helper, so they benefit too.

### IMP-05 Make cancellation take effect within a generation

- **Status:** open
- **Priority:** high, **effort:** M, **category:** robustness
- **Verified:** yes
- **Depends on:** nothing
- **Files:** `evosteer/evaluate.py`, `evosteer/runner.py`, `evosteer/service.py`, `evosteer/jobs.py`

**Problem.** should_cancel is checked only between generations. evaluate() and run_job never see it, retry backoff uses a plain sleep, and the thread pool waits for every running kiro-cli process to finish.

**Consequence.** cancel_job and Ctrl+C do nothing for the rest of the generation. A live generation can take hours (population × tasks × repeats × timeout × retries).

**Evidence**

- evosteer/evaluate.py: no reference to should_cancel
- evosteer/service.py: the only should_cancel() check is in the generation loop
- evosteer/evaluate.py:401-402: ctx.sleep(waits[attempt]) between retries

**Fix**

1. Pass should_cancel (or a threading.Event) into EvalContext.
2. Check it before each budget reserve and before each retry, and replace the backoff sleep with Event.wait(timeout).
3. Have KiroRunner.run poll the event while the process runs and call _kill_tree when it is set.
4. Raise a dedicated Cancelled exception from evaluate(), and map it to the cancelled job state without writing _COMPLETE for the partial generation.

**Done when**

- [ ] New test with a slow fake runner (each run sleeps 5 s, 8 jobs, 2 workers): cancel_job during generation 0 moves the job to cancelled within 10 s.
- [ ] The cancelled generation has no _COMPLETE marker, and resume reruns it.
- [ ] No kiro-cli child process is left running (check via the fake runner's recorded kills).

**Notes.** Results of jobs that finished before the cancel stay in cache.jsonl, so resume doesn't pay for them again.

### IMP-06 Retry only failures that a retry can fix

- **Status:** open
- **Priority:** medium, **effort:** S, **category:** robustness
- **Verified:** yes
- **Depends on:** nothing
- **Files:** `evosteer/evaluate.py`, `evosteer/config.py`, `USAGE.md`

**Problem.** run_job retries every non-OK outcome, including agent_timeout, auth_failed and non-zero exits. The backoff sleep holds the worker slot.

**Consequence.** A task that times out costs up to 1 + max_retries runs (3 by default) and the matching time. An auth failure is retried before the generation aborts.

**Evidence**

- evosteer/evaluate.py:360-402: the loop retries on any status other than OK
- evosteer/runner.py: classify_run returns throttled, auth_failed, agent_timeout and exit_N

**Fix**

1. Retry only when the reason is throttled (and optionally a configurable list, for example eval.retry_on: [throttled]).
2. Treat auth_failed as fatal for the job, so the round aborts with GenerationAborted('auth_failed') right away.
3. Release the worker slot during the backoff wait, or move the wait outside the slot.

**Done when**

- [ ] New tests: a fake runner that times out is launched once. A throttled run is retried up to max_retries. auth_failed is launched once and aborts the generation.
- [ ] budget.json used counts match the launch counts in those tests.
- [ ] USAGE.md section 7.3 describes which failures are retried.

**Notes.** If you add eval.retry_on, it changes the cache fingerprint only if it is part of the runner settings. Keep it in eval so existing caches stay valid.

### IMP-07 Prevent two processes from running the same experiment

- **Status:** open
- **Priority:** medium, **effort:** M, **category:** robustness
- **Verified:** yes
- **Depends on:** nothing
- **Files:** `evosteer/service.py`, `evosteer/jobs.py`, `evosteer/dashboard/control.py`, `evosteer/dashboard/run_controller.py`

**Problem.** JobManager only checks its own in-memory jobs. The CLI, a second tool server and the dashboard don't share a lock. The dashboard reads run.lock and writes STOP_REQUESTED, but the run code never writes the lock or reads the stop file.

**Consequence.** Two runs on one experiment overwrite each other's budget.json, gen_* folders and jobs.json, so spending is undercounted and the cap fails. The dashboard's normal stop does nothing; only force-stop works.

**Evidence**

- evosteer/jobs.py:174-210 (start): checks running_job_for in memory only
- grep for run.lock / STOP_REQUESTED outside evosteer/dashboard/ finds nothing
- evosteer/evaluate.py:179-235 (BudgetGuard): loads used once and rewrites absolute counts

**Fix**

1. Add an exclusive per-experiment lock file (run.lock with pid and process start time), taken at the start of run_experiment, resume_experiment and eval_heldout and released in finally. Use os.open with O_CREAT|O_EXCL, and treat a lock whose pid is dead as stale.
2. Use the same lock format the dashboard already reads (evosteer/dashboard/run_controller.py, control.py).
3. Treat the existence of STOP_REQUESTED as an extra should_cancel source, and remove it when the run ends.

**Done when**

- [ ] New test: a second run on a locked experiment fails at once with an error naming the holder pid, and no files change.
- [ ] New test: a stale lock (dead pid) is replaced.
- [ ] New test: creating STOP_REQUESTED stops a dry run at the next generation boundary (or sooner with IMP-05).
- [ ] Dashboard lock_state reports present while a run is active.

**Notes.** IMP-05 makes the stop file act within a generation. Without it, it acts at the next boundary, which is still an improvement.

### IMP-08 Keep the tool server responsive during slow tools

- **Status:** open
- **Priority:** medium, **effort:** S, **category:** performance
- **Verified:** no, confirm first
- **Depends on:** nothing
- **Files:** `evosteer/mcp_server.py`, `tests/test_mcp_server_report_stdio.py`

**Problem.** FastMCP runs synchronous tools on the event loop. run, resume, eval_heldout and init run preflight (kiro-cli --version and the login probe, up to 30 s each), and report renders a matplotlib figure, all while blocking the loop.

**Consequence.** job_status, cancel_job and demo_status calls wait until the slow tool returns.

**Evidence**

- evosteer/mcp_server.py: init, report, experiment_status, run, resume, eval_heldout, job_status and cancel_job are plain def
- Review finding: the installed FastMCP calls sync tools directly without to_thread (not re-checked)

**Fix**

1. Make the slow tools async and run their bodies with await asyncio.to_thread(...).
2. Keep job_status and cancel_job cheap and synchronous, or make them async too.
3. Check that matplotlib is still preloaded at startup (preload_native_modules), because importing it in a worker thread while stdin is being read hangs on Windows.

**Done when**

- [ ] New stdio test: while a report or run start is in progress, a job_status call returns within 2 s.
- [ ] tests/test_mcp_server_report_stdio.py still passes.
- [ ] Tool parameter lists stay the same (tests/test_mcp_server_auth.py).

**Notes.** Confirm the FastMCP behaviour first: add a timing probe like the report stdio test.

### IMP-09 Label dry-run results as synthetic and keep them apart from live data

- **Status:** open
- **Priority:** medium, **effort:** S, **category:** experiment-design
- **Verified:** yes
- **Depends on:** nothing
- **Files:** `evosteer/service.py`, `evosteer/report.py`, `evosteer/mcp_server.py`, `agents/evosteer-agent.json`

**Problem.** Dry-run scores are a hash of the steering text, but reports and tool results present 'best fitness' like a real measurement. Dry and live runs on the same experiment share budget.json, gen_* folders and _COMPLETE markers.

**Consequence.** A dry demo can be mistaken for evidence. A live resume can continue from a population evolved on fake scores.

**Evidence**

- evosteer/service.py: dry_run_score = sha256(task_id + steering) % 101 / 100
- evosteer/service.py: run and resume use the same exp_dir files whether or not dry_run is set

**Fix**

1. Record dry_run in generation.json, heldout/summary.json and budget.json, and in experiment_status and demo results.
2. Put a 'Synthetic dry-run scores, not evidence' banner at the top of report.md for dry experiments.
3. Refuse a live run or resume on an experiment that has dry generations, and the reverse, with an error suggesting a new experiment name.
4. Tell the agent prompt to say 'synthetic' when relaying dry results.

**Done when**

- [ ] New test: the dry demo's report.md starts with the banner, and experiment_status returns dry_run: true.
- [ ] New test: resume with dry_run=false on a dry experiment fails with a clear error and writes nothing.
- [ ] Existing dry-run tests pass.

### IMP-10 Remove machine-specific absolute paths

- **Status:** open
- **Priority:** medium, **effort:** M, **category:** portability
- **Verified:** yes
- **Depends on:** nothing
- **Files:** `app.json`, `evosteer/crew_install.py`, `DEMO.md`, `GETTING_STARTED_CREW.md`, `USAGE.md`, `README.md`

**Problem.** app.json hard-codes D:/coding-and-modeling-stuff/.../.venv/Scripts/python.exe and EVOSTEER_RUNS_DIR, and platform.os is windows only. The same path appears in DEMO.md, GETTING_STARTED_CREW.md and USAGE.md.

**Consequence.** The app only installs on this machine at this path.

**Evidence**

- app.json: mcpServers.evosteer-tools.command and env.EVOSTEER_RUNS_DIR
- evosteer/crew_install.py: supports a {PYTHON} placeholder (PYTHON_PLACEHOLDER)

**Fix**

1. Commit app.json with placeholders ({PYTHON}, {PROJECT_ROOT}) and have crew-install fill them in, or generate an app.local.json for Crew's App Store install.
2. The server already defaults to <project>/runs, so EVOSTEER_RUNS_DIR can be dropped from the committed manifest.
3. Replace absolute paths in the docs with <repo>.
4. Add linux and macos to platform.os once the login lookup there is verified (docs/kiro-cli-login-verification.md).

**Done when**

- [ ] app.json contains no absolute path.
- [ ] New test: crew-install on a temp copy of the repo writes a manifest whose command points to that copy's interpreter.
- [ ] Installing via the documented route on this machine still works (manual check).

**Notes.** Check how Crew's App Store install treats the manifest. If it copies app.json verbatim, the placeholder route needs crew-install or a generated file.

### IMP-11 Stop reporting healthy long jobs as stalled

- **Status:** open
- **Priority:** medium, **effort:** S, **category:** robustness
- **Verified:** yes
- **Depends on:** nothing
- **Files:** `evosteer/evaluate.py`, `evosteer/service.py`, `evosteer/jobs.py`

**Problem.** Progress records are written only at generation start and end, and the stall threshold is a fixed 1 hour.

**Consequence.** A long live generation is flagged stalled while it is still working, which can lead the agent or user to cancel it.

**Evidence**

- evosteer/jobs.py:36 (DEFAULT_STALL_THRESHOLD_S)
- evosteer/service.py: progress writer called at generation start and end only

**Fix**

1. Emit a progress heartbeat after each job finishes (from run_job or the evaluate round loop) through the existing progress writer.
2. Optionally derive the threshold from max task timeout × (1 + max_retries) with a floor of 1 hour.

**Done when**

- [ ] New test: with a fake clock and per-job heartbeats, a generation longer than the threshold is not stalled while jobs keep finishing.
- [ ] New test: a job with no heartbeat for longer than the threshold is stalled.
- [ ] progress.jsonl format stays backward compatible (new record kind, old readers ignore it).

**Notes.** _last_progress re-reads the whole progress.jsonl on every status call. With per-job heartbeats, read only the tail.

### IMP-12 Put the project under git with a .gitignore

- **Status:** open
- **Priority:** high, **effort:** S, **category:** repo-hygiene
- **Verified:** yes
- **Depends on:** nothing
- **Files:** `.gitignore`

**Problem.** The folder isn't a git repository, and there is no .gitignore. .venv/, .hypothesis/, .pytest_cache/, evosteer.egg-info/, __pycache__/ and runs/ sit next to the source.

**Consequence.** No history, no way to review or revert a change, and a first commit would pick up generated files and run data.

**Evidence**

- git status: not a git repository

**Fix**

1. Add .gitignore: .venv/, .hypothesis/, .pytest_cache/, *.egg-info/, __pycache__/, runs/, dashboard/node_modules/, .tmp_*.
2. git init, then commit the source, tests, tasks, demo, docs and manifests.
3. Decide whether to keep runs/demo-live-* as evidence. If so, copy it to docs/evidence/ rather than un-ignoring runs/.

**Done when**

- [ ] git status is clean after the first commit.
- [ ] git ls-files contains no .venv, .hypothesis, __pycache__, egg-info or runs entries.
- [ ] The full test suite passes from a fresh clone after creating the venv and running pip install -e .

**Notes.** Do this first, so every later task is a reviewable commit.

### IMP-13 Test the live path offline with a fake kiro-cli

- **Status:** open
- **Priority:** medium, **effort:** M, **category:** testing
- **Verified:** yes
- **Depends on:** nothing
- **Files:** `tests/fakes/`, `tests/integration/`, `tests/conftest.py`

**Problem.** The real KiroRunner path (command building, subprocess, kill on timeout, exit codes, retries, login probe, home isolation) is only covered by unit tests or by kiro-marked tests that skip unless KIRO_API_KEY is set. The skip ignores login mode.

**Consequence.** Regressions in the live path show up only when someone spends credits.

**Evidence**

- tests/conftest.py: kiro tests skip when KIRO_API_KEY is unset
- Full suite: 9 skipped, all real-CLI tests

**Fix**

1. Add tests/fakes/fake_kiro_cli.py that implements --version, whoami -f json, and chat with the flags EvoSteer passes. Its behaviour (write a solution, sleep, exit 1, print a throttle or auth error) is controlled by an environment variable.
2. Point runner.binary at a small wrapper (a .cmd on Windows) and run service.run_experiment with dry_run=False end to end.
3. Cover: success, timeout (kill tree), throttled then success, auth failure (abort with kiro-cli login message), budget exhaustion, and home isolation (the fake checks that USERPROFILE is the fake home and only data.sqlite3 was copied).
4. Change the kiro skip so the real-CLI tests also run when EVOSTEER_LIVE=1 is set or when kiro-cli whoami succeeds.

**Done when**

- [ ] New end-to-end tests pass offline in under 60 s total.
- [ ] Each listed scenario has a test.
- [ ] With EVOSTEER_LIVE=1 and a login session, the kiro-marked tests run instead of skipping.

**Notes.** Add a parametrized test over tasks/* checking that each stub template scores 0 and that the collected test count equals expected_tests. IMP-01 needs this when adding tasks.

### IMP-14 Fix stale and duplicated documentation

- **Status:** open
- **Priority:** low, **effort:** M, **category:** docs
- **Verified:** yes
- **Depends on:** nothing
- **Files:** `README.md`, `USAGE.md`, `DEMO.md`, `GETTING_STARTED_CREW.md`, `experiment.yaml`, `docs/`

**Problem.** Q1–Q4 are marked unverified in four files, but a live demo has run (runs/demo-live-20261203-155358). Install, demo and tool reference text is repeated across README.md, USAGE.md, DEMO.md and GETTING_STARTED_CREW.md. The USAGE.md run-count table is hand-measured and will drift. Onboarding lacks pip install -e ., the Python version, kiro-cli install and how to run the tests.

**Consequence.** Readers get contradictory status and have to update the same facts in several places.

**Evidence**

- experiment.yaml:1-7, README.md (Q1-Q4 section), USAGE.md section 12, GETTING_STARTED_CREW.md
- USAGE.md section 2 table; the Noisy-task row (399 runs) exceeds the default budget_max_runs of 300 without saying so

**Fix**

1. Record what the live demo confirmed in docs/kiro-cli-login-verification.md (or a new docs/day-one-findings.md), including whether the Q4 CANARY check was done, and link to it from the other files.
2. Make README.md a short entry point (what it is, install, a dry run, links). Keep the tool reference only in USAGE.md and Crew onboarding only in GETTING_STARTED_CREW.md.
3. Add a test that runs each size preset dry and checks the USAGE.md table, or generate the table from a script.
4. Add the missing onboarding steps, and note the Noisy-task budget.

**Done when**

- [ ] Each fact (tool parameters, install steps, Q1-Q4 status) appears in one file, and others link to it.
- [ ] The run-count table is checked by a test or generated.
- [ ] A new reader can go from a fresh clone to a passing dry run using README.md alone.

**Notes.** Do this after the code tasks that change behaviour (IMP-03, IMP-06, IMP-09, IMP-10) so the docs are written once.

### IMP-15 Sort dependencies and pin the scoring toolchain

- **Status:** open
- **Priority:** low, **effort:** S, **category:** packaging
- **Verified:** yes
- **Depends on:** nothing
- **Files:** `pyproject.toml`, `evosteer/scorer.py`

**Problem.** pyproject.toml lists hypothesis (test-only) as a runtime dependency. pytest, which does the scoring, is unpinned, and so are pyyaml and matplotlib. The static assets are listed under both evosteer.dashboard and evosteer.dashboard.static in package-data.

**Consequence.** Different machines can score the same solution differently, and installs pull in test tools.

**Evidence**

- pyproject.toml [project] dependencies: pytest, hypothesis, pyyaml, matplotlib with no versions; only mcp is bounded
- pyproject.toml [tool.setuptools.package-data]: static/*.css and *.js listed twice
- The empty dashboard extra is intentional (commented in pyproject.toml), so leave it

**Fix**

1. Move hypothesis to a dev extra. Keep pytest as a runtime dependency because the scorer needs it, and pin a compatible range (for example pytest>=8,<9).
2. Add lower bounds for pyyaml and matplotlib, or move matplotlib to a plot extra and make the report skip fitness.png when it is missing.
3. Keep one package-data entry for the static assets, and check that the built wheel still contains them.

**Done when**

- [ ] pip install -e . in a fresh venv installs no hypothesis. pip install -e .[dev] makes the test suite pass.
- [ ] pip check reports no conflicts.
- [ ] The scorer records the pytest version in each transcript or result.
