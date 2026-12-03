# Implementation Plan: Training Progress Dashboard

## Overview

The dashboard is built bottom-up in Python 3.11+, in the package `evosteer.dashboard`. The pure reader layer (`evosteer/dashboard/reader/`: parsing, cache, snapshot, status, aggregate, diff, heldout, warnings, transcript) comes first. It has no third-party imports and its tests run offline. After it come inline-SVG charts, view models, the stdlib HTTP server with path confinement and GET/HEAD-only handling, static CSS/JS, CLI wiring, the `dashboard` extras group, dry-run fixtures, live-server integration tests and the README.

Conventions follow the companion spec `evolving-steering-docs`:
- pytest, with the Hypothesis `dev`/`ci` profiles already registered in `tests/conftest.py`.
- One property per file, named `tests/properties/test_dash_pNN_<name>.py`. The `dash_` prefix avoids clashing with the companion `test_pNN_*.py` files. The number NN is the dashboard design property number.
- Dashboard unit and integration tests live in `tests/dashboard/`.
- Property tests use at least 100 examples (Requirement 15.11).
- The host is Windows. Tests that need symlinks must skip gracefully when symlink creation is not permitted.
- Properties 2, 3, 4, 7 and 8 import `evosteer.evolve` or `evosteer.genome`. The companion implementation may not exist yet, so those test modules MUST call `pytest.importorskip("evosteer.evolve")` and/or `pytest.importorskip("evosteer.genome")` at module top, before importing anything from them.
- No test may need `KIRO_API_KEY`, kiro-cli or network access (Requirement 15.10).
- The reader package must never import `evosteer.genome`, `evosteer.evolve`, the Runner, Sandbox, Evaluator or Budget_Guard classes, or any third-party module (Requirements 3.2, 15.1, 17.3).

Test sub-tasks are optional (`*`), except the read-only and path-confinement safety tests (12.3, 17.2) and the Control_Mode safety tests (26.1 to 26.4), which are required.

Tasks 20 to 29 add the opt-in Control_Mode (`--enable-control`, Requirement 18 and the amendments to Requirements 1, 2, 3, 15 and 17): the pure `control.py`, the `ProcessLauncher` boundary with a fake, `RunController`, lock-state-aware status, POST routes, CLI flags, UI, safety tests, integration tests and documentation. They follow the design's build order steps 7 to 11 and Properties 15 to 28 (`tests/properties/test_dash_pNN_*.py`). `control.py` and `run_controller.py` are built and tested against `FakeProcessLauncher` first. Only `process_launcher.py` may import `subprocess`.

## Tasks

- [x] 1. Package skeleton and project configuration
  - [x] 1.1 Create package skeleton, extras group and shared test strategies
    - Create `evosteer/dashboard/__init__.py` and `evosteer/dashboard/reader/__init__.py`. Add `static/` as package data.
    - Update `pyproject.toml`:
      - Extend `[tool.setuptools] packages` to include `evosteer.dashboard`, `evosteer.dashboard.reader` and `evosteer.dashboard.static`.
      - Add `[tool.setuptools.package-data]` for `static/*.css` and `static/*.js`.
      - Add an empty optional-dependency group `dashboard = []`, with a comment that the design adds no third-party dependency.
    - Create `tests/dashboard/__init__.py`.
    - Create `tests/dashboard_strategies.py` with Hypothesis strategies: `rule_pools`, `genomes_from`, `jsonl_texts`, `job_result_lists`, `populations_with_fitness` and `snapshot_fixtures` (hand-built Snapshots, no filesystem).
    - _Requirements: 15.1, 17.3, 17.5, 15.10_

- [x] 2. Reader: tolerant parsing
  - [x] 2.1 Implement `reader/parsing.py`
    - Implement `ParseWarning`, `JsonFileResult`, `JsonlResult`, `decode_text`, `read_file_bytes`, `parse_json_file`, `parse_jsonl_file` and `parse_jsonl_text`.
    - `decode_text` decodes UTF-8 with replacement, strips a BOM and normalises CRLF/CR to LF.
    - `read_file_bytes` retries once after 100 ms on `OSError`.
    - `parse_jsonl_text` never raises. Every non-empty line goes into exactly one of `records` or `skipped_lines` (1-based). Lines that are valid JSON but not objects are skipped. Warnings name the file and line.
    - Open files read-only only.
    - _Requirements: 3.1, 3.10, 4.5, 4.6, 4.7, 4.11, 4.12, 15.2, 15.8, 17.6, 17.8_
  - [x] 2.2 Write property test for JSONL parsing totality
    - File: `tests/properties/test_dash_p09_jsonl_total.py`
    - **Property 9: JSONL parsing is total and exhaustive**
    - **Validates: Requirements 15.8, 4.5, 4.6**
  - [x] 2.3 Write unit tests for parsing
    - File: `tests/dashboard/test_parsing.py`
    - Cover empty file, BOM, CRLF equals LF content, invalid UTF-8 replacement plus warning, truncated last line, bad middle line, non-object JSON line, missing file, and a retry-once on `OSError` (monkeypatched).
    - _Requirements: 4.5, 4.6, 4.7, 4.11, 4.12, 17.6, 17.8_
  - [x] 2.4 Write property test for results.jsonl serialization round trip
    - File: `tests/properties/test_dash_p05_results_roundtrip.py`
    - **Property 5: Snapshot JSON serialization round-trips**
    - **Validates: Requirements 15.5**

- [ ] 3. Reader: cache and snapshot
  - [x] 3.1 Implement `reader/cache.py`
    - Implement `FileStamp`, `ReaderCache`, `stat_or_none`, `cached_parse_json` and `cached_parse_jsonl`.
    - Reuse a cached parse only when both `(mtime_ns, size)` match. Otherwise reparse.
    - No module-level state.
    - _Requirements: 16.2, 16.3, 15.1_
  - [~] 3.2 Implement `reader/snapshot.py`
    - Implement frozen `GenerationData` and `Snapshot`, plus `discover_experiments` and `load_snapshot(exp_dir, *, cache, clock)`.
    - `discover_experiments` lists direct subdirectories that contain `config.json`. Order by `budget.json` mtime (or `config.json`) descending, then by name.
    - `load_snapshot`:
      - Walk `gen_NNN` numerically and detect `_COMPLETE`.
      - Read `population.json`, `generation.json` and `results.jsonl` through the cache.
      - Read `heldout/summary.json` and `heldout/results.jsonl`.
      - Fill `file_mtimes` from non-transcript files and `unreadable_files`.
      - Short-circuit to the cached snapshot when every stamp is unchanged.
      - Never open `transcripts/*`.
      - Ignore unknown fields.
    - _Requirements: 1.9, 3.10, 4.4, 4.7, 4.8, 4.10, 4.13, 15.2, 15.4, 16.1, 16.4, 16.5, 16.9_
  - [~] 3.3 Write property test for load idempotence
    - File: `tests/properties/test_dash_p10_load_idempotent.py`
    - **Property 10: Loading an unchanged directory twice is idempotent**
    - Build small directories under `tmp_path`.
    - **Validates: Requirements 15.9**
  - [~] 3.4 Write unit tests for cache and snapshot
    - File: `tests/dashboard/test_cache_snapshot.py`
    - Cover reuse on unchanged stamp, reparse on a size-only change, an Incomplete_Generation, a missing `budget.json`, experiment discovery order and ties, a truncated JSONL fixture, and that no transcript file is opened (monkeypatch `open` and assert).
    - _Requirements: 1.9, 4.8, 16.2, 16.3, 16.5_

- [ ] 4. Reader: run status
  - [~] 4.1 Implement `reader/status.py`
    - Implement `complete_generation_count`, `current_generation_index`, `derive_run_status(snapshot, *, now_ns, stall_threshold_s=120.0)`, `BudgetView` and `budget_view`.
    - Priority order: not_started, complete, running, budget_stopped, stalled.
    - Compute credit totals only when some Job_Result has non-null `credits`.
    - Set a 90% near-cap flag. Treat a missing `budget.json` as used = 0 with a note flag.
    - Return config errors for missing `generations` or `budget_max_runs` instead of raising.
    - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8, 2.9, 2.10, 2.11, 2.12, 2.13, 2.14_
  - [~] 4.2 Write unit tests for status derivation
    - File: `tests/dashboard/test_status.py`
    - Cover the fixtures not_started, running, budget_stopped, stalled and complete. Complete takes priority over an idle run and over an exhausted budget.
    - Cover the 120 s boundary, missing config fields, and the 90% budget warning.
    - _Requirements: 2.2, 2.3, 2.4, 2.5, 2.6, 2.12, 2.13, 2.14, 15.10_

- [ ] 5. Reader: aggregation
  - [~] 5.1 Implement fitness series and `best_genome` in `reader/aggregate.py`
    - Implement `FitnessPoint`, `fitness_series` (Complete_Generations only; population std; std 0.0 for a single value), `best_so_far_regressions` and `best_genome`.
    - `best_genome` ranks by mean descending, then total rule text length ascending, then genome_id ascending. It uses the highest Complete_Generation and returns None when no genome has a non-null mean.
    - The ranking key must have the same shape as `evosteer.evolve` but must not import it.
    - _Requirements: 4.9, 5.1, 5.2, 5.3, 5.6, 5.7, 5.8, 5.9, 15.7_
  - [~] 5.2 Add heatmap to `reader/aggregate.py`
    - Implement `HeatmapCell`, `Heatmap` and `build_heatmap(results, row_order)`.
    - Task ids sort byte-wise. A cell's mean uses OK scores only. Mark harness-error-only cells.
    - Count cached results per cell.
    - Compute column means and counts (`n/a` when the count is 0).
    - Flag too-easy (≥ 0.95) and too-hard (≤ 0.05) columns.
    - _Requirements: 8.1, 8.2, 8.3, 8.4, 8.5, 8.7, 8.8, 8.9, 8.11, 15.6_
  - [~] 5.3 Add lineage to `reader/aggregate.py`
    - Implement `LineageNode`, `LineageGraph`, `build_lineage`, `ancestor_path` and `descendants_of`.
    - One node per distinct genome id, placed at its first generation, with later generations listed.
    - Placeholder parents for ids not in any population.
    - DFS back-edge removal for cycles, with the dropped edges recorded.
    - A default cap of 200 nodes: Best_Genome ancestors plus the latest generation.
    - _Requirements: 9.1, 9.3, 9.4, 9.7, 9.8, 9.9, 9.10_
  - [~] 5.4 Add rule statistics and mutator/harness aggregates to `reader/aggregate.py`
    - Implement `RuleStat` and `rule_statistics`:
      - Use each genome once with its latest Fitness.
      - Exclude the baseline and null fitness.
      - Return `n/a` when a group has fewer than 2 genomes.
      - Compute quartile shares with ceil(N/4), by the best-genome ranking.
    - Add helpers:
      - Mutation outcome shares, fallback reason grouping by `schema:` and `genome:` prefix, and the LLM-rule list from `pool_additions`.
      - Harness counts by status and reason, throttled share, per-genome harness rate, fresh vs cached counts, and average attempts.
      - Origin-by-generation summary.
    - _Requirements: 9.6, 10.1, 10.2, 10.3, 10.4, 10.8, 10.9, 10.10, 11.1, 11.2, 11.3, 11.6, 11.8, 11.9, 12.1, 12.2, 12.3, 12.4, 12.9, 12.10, 12.11_
  - [~] 5.5 Write property test for best-genome selection
    - File: `tests/properties/test_dash_p07_best_genome.py`
    - Call `pytest.importorskip("evosteer.evolve")` at module top.
    - **Property 7: Best_Genome selection matches the Evolver's own ranking**
    - **Validates: Requirements 15.7**
  - [~] 5.6 Write property test for heatmap bounds and harness-error invariance
    - File: `tests/properties/test_dash_p06_heatmap.py`
    - **Property 6: Heatmap cells are bounded and harness-error-invariant**
    - **Validates: Requirements 15.6, 8.2**
  - [~] 5.7 Write property test for lineage acyclicity
    - File: `tests/properties/test_dash_p11_lineage_acyclic.py`
    - **Property 11: Lineage graphs are always acyclic**
    - **Validates: Requirements 9.8, 9.10**
  - [~] 5.8 Write property test for rule statistics
    - File: `tests/properties/test_dash_p14_rule_stats.py`
    - **Property 14: Rule-with/without statistics use each genome exactly once**
    - **Validates: Requirements 12.2, 12.3**
  - [~] 5.9 Write unit tests for aggregates
    - File: `tests/dashboard/test_aggregate.py`
    - Cover the fitness regression marker, a single-genome std of 0.000, an all-null generation, and heatmap markers.
    - Cover a lineage with a self-cycle, a missing parent and an elite across three generations.
    - Cover rule stats with fewer than 8 and fewer than 2 qualifying genomes, and fallback reason grouping.
    - _Requirements: 5.2, 5.6, 5.7, 8.3, 8.4, 9.7, 9.8, 9.10, 10.3, 12.3, 12.8_

- [ ] 6. Reader: rendering and diffs
  - [x] 6.1 Implement `reader/diff.py`
    - Implement `render_steering_from_pool` (returns None if a rule id is missing), `parse_rendered` and `unified_diff` (labelled with 8-char ids, empty result for identical texts).
    - The rendered format is front matter `---`, `inclusion: always`, `---`, `# Project rules`, one bullet per rule, and continuation lines indented by 2 spaces.
    - Do not import `evosteer.genome`.
    - _Requirements: 7.2, 7.3, 7.4, 7.6, 7.7, 7.11, 7.12_
  - [x] 6.2 Write property test for render/parse round trip
    - File: `tests/properties/test_dash_p01_render_roundtrip.py`
    - **Property 1: Rendering round-trips through the dashboard's own renderer**
    - **Validates: Requirements 7.11**
  - [~] 6.3 Write property test for structural-mutation fixtures
    - File: `tests/properties/test_dash_p02_mutation_fixtures.py`
    - Call `pytest.importorskip("evosteer.evolve")` and `pytest.importorskip("evosteer.genome")` at module top.
    - **Property 2: Structural-mutation fixtures stay valid**
    - **Validates: Requirements 15.5**
  - [~] 6.4 Write property test for crossover fixtures
    - File: `tests/properties/test_dash_p03_crossover_fixtures.py`
    - Call `pytest.importorskip("evosteer.evolve")` and `pytest.importorskip("evosteer.genome")` at module top.
    - **Property 3: Crossover-built fixtures only reference parent genes**
    - **Validates: Requirements 15.6**
  - [x] 6.5 Write unit tests for diff
    - File: `tests/dashboard/test_diff.py`
    - Cover a multi-line rule round trip, identical texts, a missing rule id returning None, and `+`/`-` prefixes.
    - _Requirements: 7.3, 7.6, 7.11, 7.12_
  - [~] 6.6 Write property test for seeded fixture determinism
    - File: `tests/properties/test_dash_p08_seeded_fixtures.py`
    - Call `pytest.importorskip("evosteer.evolve")` at module top.
    - **Property 8: Seeded fixture construction is deterministic**
    - **Validates: Requirements 15.8**

- [ ] 7. Reader: held-out comparison and warnings
  - [~] 7.1 Implement `reader/heldout.py`
    - Implement `HeldoutRow`, `HeldoutView` and `build_heldout_view(snapshot)`:
      - Rows for the baseline, the hand-written genome (when configured) and the recorded best.
      - Nulls as `n/a` with notes.
      - Missing baseline or hand-written row notes.
      - A recorded-best vs current-best mismatch note.
      - The held-out run count as the number of records with `cached` false, or `n/a`.
      - The held-out heatmap via `build_heatmap`.
    - _Requirements: 13.1, 13.3, 13.4, 13.12, 13.13, 13.14, 13.15, 13.16_
  - [~] 7.2 Implement `reader/warnings.py`
    - Implement `Warning_` and `collect_warnings(snapshot, heldout)`.
    - Cover:
      - Best-so-far regression.
      - Held-out best ≤ baseline.
      - Noise overlap (0 < difference < larger std).
      - `n` < 3, for held-out rows and for training fitness.
      - Best ≤ hand-written.
      - Overfitting gap > 0.15.
      - Training best ≤ baseline.
      - Throttling above 50%.
      - Harness rate above 20%.
      - All jobs failed with the same reason.
      - Mutator fallback majority (llm share < 50% and total ≥ 10).
    - Incomplete generations are excluded from the mutator warning and labelled `in progress` where required.
    - _Requirements: 5.7, 10.7, 11.4, 11.5, 11.7, 11.10, 11.11, 13.5, 13.6, 13.7, 13.8, 13.9, 13.10, 13.11_
  - [~] 7.3 Write unit tests for held-out and warnings
    - File: `tests/dashboard/test_warnings.py`
    - Cover each warning at its boundary (equal means, difference equal to std, n = 2 and 3, gap 0.15 and 0.151), null-value omissions, a missing baseline row, and the empty-warnings case.
    - _Requirements: 13.5, 13.6, 13.7, 13.9, 13.13, 13.15, 13.16, 11.4, 11.5_

- [~] 8. Checkpoint - Reader layer
  - Ensure all tests pass offline, ask the user if questions arise.
  - Check that nothing under `evosteer/dashboard/reader/` imports a third-party module or `evosteer.genome`/`evosteer.evolve`.

- [ ] 9. Inline SVG charts
  - [~] 9.1 Implement fitness line/band SVG in `charts.py`
    - Implement `line_and_band_svg(points, *, baseline, ...)`:
      - Three distinguishable series (best, median, mean), an integer x axis, a y axis from 0.0 to 1.0, and a spread band or table.
      - A baseline reference line spanning the full x axis.
      - Regression markers.
      - Numeric values as `<text>` or `<title>` hover content.
      - `html.escape` on every label.
    - _Requirements: 5.1, 5.2, 5.4, 5.5, 5.7, 3.8_
  - [~] 9.2 Add heatmap, lineage and bar/interval SVG to `charts.py`
    - Implement `heatmap_svg` (printed value or marker in every cell, a legend with both end values), `lineage_svg` and `bar_interval_svg`.
      - `lineage_svg`: one column per generation, origin symbol plus text, ancestor/descendant highlight beyond colour, `unavailable` placeholders.
      - `bar_interval_svg`: mean ± 1 std on a 0–1 y axis.
    - Escape all artifact-derived strings.
    - _Requirements: 8.2, 8.3, 8.4, 8.10, 9.1, 9.2, 9.3, 9.7, 13.2, 3.8_
  - [~] 9.3 Write unit tests for charts
    - File: `tests/dashboard/test_charts.py`
    - Assert each SVG parses with `xml.etree.ElementTree`, contains the expected `<text>` values, and escapes `<script>` in labels.
    - _Requirements: 3.8, 5.1, 8.10, 9.2_

- [x] 10. Transcript reader
  - [x] 10.1 Implement `reader/transcript.py`
    - Implement `read_transcript_window(path, *, head=102_400, tail=102_400)`.
      - Files up to 204,800 bytes are returned whole; larger files return head and tail plus `omitted_bytes`.
      - Decode with replacement.
      - Handle missing, unreadable and empty files.
    - Add header/body splitting for transcripts that have a header.
    - Add a case-insensitive search match count and highlight spans (search text 1–200 characters).
    - Add sibling attempt listing `<digest>-a<attempt>.txt` in ascending attempt order.
    - Do not modify the Mask_String.
    - _Requirements: 14.1, 14.3, 14.4, 14.5, 14.6, 14.7, 14.11, 14.13, 16.6, 16.7, 16.8, 3.7_
  - [x] 10.2 Write property test for transcript windowing
    - File: `tests/properties/test_dash_p12_transcript_window.py`
    - Cover sizes head+tail-1, head+tail and head+tail+1.
    - **Property 12: Transcript windowing preserves total byte accounting**
    - **Validates: Requirements 14.4, 16.7**

- [ ] 11. View models
  - [~] 11.1 Implement overview, population and genome-detail views in `views.py`
    - Implement `OverviewView`, `PopulationRow`, `PopulationView` and `GenomeDetailView`, with `build_overview_view`, `build_population_view` and `build_genome_detail_view`.
    - Population table: sort with null last in both directions, AND-combined filters, elite flag (None when g+1 is unavailable), best/baseline/hand-written labels, `unknown rule` markers, and `in progress` labels.
    - Genome detail: rendered steering, baseline/parent/hand-written diffs, job result table, and a `.md` download name.
    - Overview: the summary warnings panel.
    - Views do no I/O and take only a Snapshot plus request parameters.
    - _Requirements: 2.1, 4.8, 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 6.7, 6.8, 6.10, 6.11, 6.12, 6.13, 7.1, 7.2, 7.3, 7.4, 7.5, 7.7, 7.8, 7.9, 7.10, 7.12, 13.11, 16.9_
  - [~] 11.2 Add heatmap, lineage, mutator and harness views to `views.py`
    - Implement `build_heatmap_view` (population or fitness ordering, cell detail, `in progress` label, no-results message), `build_lineage_view` (focus genome, show-all, best-genome control, summary table), `build_mutator_view` and `build_harness_view`.
    - _Requirements: 8.6, 8.7, 8.9, 8.12, 9.1, 9.5, 9.6, 9.9, 10.1, 10.2, 10.3, 10.5, 10.6, 10.10, 11.1, 11.2, 11.3, 11.10, 11.11_
  - [~] 11.3 Add rule-insight, held-out and transcript views to `views.py`
    - Implement `build_rule_insight_view` (sort control with `n/a` last in both directions, tie-break by rule id, association note, fewer-than-8-genomes note, `LLM-authored` label, rule detail list), `build_heldout_view` and `build_transcript_view`.
    - Transcript view:
      - Job_Result metadata with `n/a` for null fields.
      - Failure messages shown in full.
      - Missing, empty and no-transcript notes.
      - Sibling attempts.
    - Escape all artifact strings.
    - _Requirements: 12.5, 12.6, 12.7, 12.8, 12.9, 13.1, 13.4, 14.2, 14.3, 14.6, 14.7, 14.9, 14.12, 14.13, 3.8_
  - [~] 11.4 Write property test for elites in the next generation
    - File: `tests/properties/test_dash_p04_elites_in_next_gen.py`
    - Call `pytest.importorskip("evosteer.evolve")` at module top.
    - **Property 4: Elites always appear in the next generation's population view**
    - **Validates: Requirements 6.3, 15.7**
  - [~] 11.5 Write unit tests for views
    - File: `tests/dashboard/test_views.py`
    - Cover sort and filter with a null mean, elite None vs yes/no, unknown rule handling, diff presence and absence, rule sort `n/a` placement, and HTML-escaped transcript and rule text.
    - _Requirements: 3.8, 6.5, 6.7, 6.12, 7.12, 12.6_

- [ ] 12. HTTP server with confinement
  - [~] 12.1 Implement `server.py` core
    - Implement `confine(base, *parts)` (join, resolve symlinks, then `relative_to` check; returns None on escape or `OSError`).
    - Implement `DashboardHTTPServer(ThreadingHTTPServer)` (per-experiment `ReaderCache` dict) and `Handler`. `Handler` implements only `do_GET` and `do_HEAD`. Any other method returns 405 with `Allow: GET, HEAD` before routing.
    - 404 pages never echo a resolved outside path.
    - Add `serve(runs_dir, *, host, port, refresh_interval_s)`.
    - Assets come from `importlib.resources` through an allow-list of filenames.
    - The server never reads `KIRO_API_KEY`, never writes files, and never launches a subprocess.
    - _Requirements: 1.13, 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.9, 14.10, 17.2_
  - [~] 12.2 Implement `pages.py`, `api.py` and the route table
    - Routes:
      - `/` (experiment list; "no experiment found" message naming the Runs_Directory).
      - `/experiment/<name>/` (tabbed shell).
      - `/api/experiment/<name>/snapshot?tab=&gen=` (JSON fragment).
      - `/experiment/<name>/transcript?gen=&path=` (confined to `gen_NNN/transcripts`; mutator transcripts too).
      - Transcript download of the full file.
      - `/static/dashboard.css` and `/static/dashboard.js`.
    - A removed experiment shows the "no longer available" message.
    - The render uses one Snapshot per request and opens no experiment file outside `load_snapshot` and the transcript reader.
    - Escape every artifact string with `html.escape(..., quote=True)`.
    - If a refresh fails, the API returns an error flag so the client keeps the last data.
    - _Requirements: 1.9, 1.10, 1.11, 1.12, 1.13, 3.5, 3.8, 4.13, 14.4, 14.8, 14.10, 16.8, 16.9_
  - [~] 12.3 Write required safety tests for confinement and read-only handling
    - File: `tests/dashboard/test_server_safety.py`, plus `tests/properties/test_dash_p13_confine.py`.
    - This task is required, not optional.
    - **Property 13: Path confinement rejects every escape shape**
    - Cover `..` segments, absolute paths, and a symlink pointing outside. The symlink case uses `pytest.skip` when symlink creation raises `OSError`/`NotImplementedError`.
    - Cover that POST/PUT/DELETE/PATCH return 405 with `Allow: GET, HEAD` and leave a fixture directory byte-identical.
    - Cover that no 404 body contains the outside path.
    - **Validates: Requirements 3.3, 3.4, 3.5, 14.10**

- [ ] 13. Static assets
  - [x] 13.1 Write `static/dashboard.css`
    - Layout without horizontal page scroll at widths 1024–3840 px.
    - Monospace, horizontally scrollable, whitespace-preserving transcript block.
    - Warning styles with a symbol and text in addition to colour.
    - Diff `+`/`-` readable without colour.
    - No external fonts or images.
    - _Requirements: 14.8, 17.2, 17.9, 13.5_
  - [~] 13.2 Write `static/dashboard.js`
    - Polling with `fetch` on the Refresh_Interval, with pause/resume and a refresh-now control (immediate reload within 2 s, even when paused).
    - Patch DOM nodes by id, preserving selected experiment, generation, genome, tab, scroll, sort and filter inputs.
    - Keep the last data and show a warning when a fetch fails.
    - Set artifact-derived strings through `textContent` or pre-escaped server fragments only.
    - Client-side sort, filter and cell selection.
    - Transcript search highlight and match count.
    - No external requests.
    - _Requirements: 4.1, 4.2, 4.4, 4.13, 6.6, 6.7, 14.5, 17.2, 3.8_

- [ ] 14. CLI wiring
  - [~] 14.1 Implement `evosteer/dashboard/cli.py` and `__main__.py`
    - Implement `build_arg_parser`, `main(argv)` and `check_dashboard_extras()`.
    - `check_dashboard_extras` returns the names of missing declared packages. Currently it returns `[]`. If it is non-empty, print the names and `pip install .[dashboard]`, then exit 1.
    - `--port` defaults to 8501 and must be an integer from 1 to 65535.
    - `--host` defaults to 127.0.0.1.
    - `--refresh` defaults to 5 and must be an integer from 1 to 3600.
    - Validate all arguments before binding.
    - A missing or non-directory `<runs-dir>` prints an error naming the path to stderr and exits 1. A missing argument prints usage to stderr and exits non-zero.
    - A port in use prints an error naming the port to stderr and exits 1.
    - On success, print one line containing the full URL to stdout.
    - _Requirements: 1.1, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 4.2, 4.3, 17.4_
  - [~] 14.2 Add the `evosteer dashboard` subcommand
    - Add `register_dashboard_subcommand(subparsers)` to `evosteer/dashboard/cli.py`.
    - Call it from `evosteer/cli.py` `main` (create the hook minimally if `evosteer/cli.py` does not exist yet, or extend the existing subparsers).
    - The subcommand takes a required positional `<runs-dir>` and the same `--port`, `--host` and `--refresh` options, with identical behaviour and exit codes.
    - _Requirements: 1.2, 1.8_
  - [~] 14.3 Write unit tests for the CLI
    - File: `tests/dashboard/test_cli.py`
    - Cover invalid port (0, 65536, "abc"), invalid refresh (0, 3601), a missing runs-dir, an omitted runs-dir, a port in use (bind a socket first), the empty extras check, and defaults.
    - _Requirements: 1.3, 1.5, 1.6, 1.7, 1.8, 4.3, 17.4_

- [~] 15. Checkpoint - Server and CLI
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 16. Fixtures
  - [~] 16.1 Write hand-built experiment directory fixture builders
    - File: `tests/dashboard/fixtures.py` (with a `tests/dashboard/conftest.py` exposing them as pytest fixtures).
    - Builders for the four scenarios of Requirement 15.10:
      - A truncated last JSONL line.
      - An Incomplete_Generation.
      - A `budget_stopped` state.
      - A complete run with a held-out directory.
    - Each builder writes under `tmp_path` and optionally sets file mtimes.
    - A scalable builder for 20 generations × 12 genomes × 6 tasks × 3 repeats.
    - _Requirements: 15.10, 16.1_
  - [~] 16.2 Add the dry-run fixture
    - In `tests/dashboard/conftest.py`, add a session fixture that runs `python -m evosteer.cli run <exp> --dry-run` (2 tasks, 2 generations) through `subprocess` into a temp Runs_Directory.
    - Call `pytest.importorskip("evosteer.cli")` and skip when the `--dry-run` option is unavailable.
    - The fixture must not need `KIRO_API_KEY` or kiro-cli.
    - _Requirements: 15.3, 15.10_

- [ ] 17. Integration tests
  - [~] 17.1 Write a live-server integration test over `http.client`
    - File: `tests/dashboard/test_integration_server.py`
    - Start `DashboardHTTPServer` on port 0 in a thread, using each fixture of task 16.
    - Fetch every route with `http.client`. Assert 200/404/405, no traceback text in any HTML, and escaped markup in a fixture containing `<script>` in rule text.
    - Cover that the dry-run experiment (skipped if unavailable) loads with no parse warnings and renders every view.
    - Cover that a removed `config.json` gives the "no longer available" message.
    - Cover that a transcript over 204,800 bytes shows head, tail and the omitted-byte marker.
    - _Requirements: 1.1, 1.9, 1.10, 1.11, 1.12, 1.13, 3.3, 3.8, 4.8, 14.4, 15.3, 17.2_
  - [~] 17.2 Write required read-only integration test
    - File: `tests/dashboard/test_integration_readonly.py`
    - This task is required, not optional.
    - Hash and mtime every file in a fixture Runs_Directory, tour all routes through a live server, and assert nothing changed and no new files appeared in the Runs_Directory or the repository.
    - Assert `os.environ` is unchanged.
    - Run a variant with the directory made read-only (`chmod`), skipped on Windows when not enforceable.
    - Assert that the `dashboard` and `reader` source files contain no `KIRO_API_KEY` reference and no import of `subprocess`, or of the Runner, Sandbox, Evaluator or Budget_Guard.
    - _Requirements: 3.1, 3.2, 3.6, 3.9_
  - [~] 17.3 Write performance test
    - File: `tests/dashboard/test_performance.py`, marked `slow`.
    - Using the scalable fixture (4,320 Job_Results), assert a cold `load_snapshot` takes at most 2 s and an unchanged reload at most 0.5 s.
    - Assert that no transcript is read while loading.
    - _Requirements: 16.1, 16.4, 16.5_
  - [~] 17.4 Write portability test
    - File: `tests/dashboard/test_portability.py`
    - Load a fixture whose Runs_Directory path contains a space and a non-ASCII character, and assert the same content as an ASCII path.
    - Load a fixture with CRLF line endings, a BOM and invalid UTF-8, and assert the same parsed content plus the named warning.
    - _Requirements: 17.1, 17.6, 17.7, 17.8_

- [ ] 18. Documentation
  - [~] 18.1 Add a Dashboard section to `README.md`
    - Cover the launch commands (`python -m evosteer.dashboard <runs-dir>` and `evosteer dashboard <runs-dir>`), the options with defaults, and the read-only guarantee.
    - Cover the `pip install .[dashboard]` extras group (currently empty), the offline guarantee, how to produce a dry-run experiment for a credit-free demo, and the held-out `eval-heldout` command.
    - _Requirements: 1.1, 1.2, 13.4, 17.3, 17.5_

- [~] 19. Checkpoint - Read-only dashboard complete
  - Ensure all tests pass, ask the user if questions arise.
  - The read-only Dashboard is shippable at this point. Tasks 20 to 28 add the opt-in Control_Mode.

- [ ] 20. Control_Mode: pure `control.py` module
  - [x] 20.1 Implement `evosteer/dashboard/control.py`
    - Zero I/O: no network, subprocess, file, environment or clock access. Every fact (pid liveness, creation time, now) is an argument. No imports from `reader`, `server`, `run_controller` or `process_launcher`.
    - Implement `InvalidExperimentName`, `InvalidField`, `validate_experiment_name` (one round of percent-decoding already applied by the caller; rejects empty, over 128 characters, separators, NUL/control characters, `.`, `..`, a leading `-`, and names that are not in the injected runs-dir listing), `check_origin_host`, `check_token` (`hmac.compare_digest`, exactly one header value), `RunLock`, `format_run_lock`, `parse_run_lock` (never raises), `lock_liveness` (`absent`/`live`/`stale`/`unparseable`; stale when creation time differs from `started_at` by more than 5 s), `build_orchestrator_argv` (fixed interpreter/module/subcommand prefix, then `--runs-dir <absolute path>`, then the experiment name as one element, `--dry-run` at most once, `--max-runs`/`--generations` pairs for resume only; raises `InvalidField` and builds nothing on invalid input), `FIELD_SPECS`, `validate_fields`, `remaining_runs`, `Rejection`, `ControlState`, `check_preconditions`, `AuditRecord`, `audit_record` and `mask_control_log` (masks `KIRO_API_KEY=` and `KIRO_API_KEY:` values before any escaping).
    - `check_preconditions` implements, in the design's priority order, the start, resume, eval-heldout, stop, force-stop and remove-stale-lock preconditions, the `confirm_remaining` and `confirm_experiment` checks, the per-experiment and cross-experiment concurrency limits, and the stale/unparseable lock block.
    - _Requirements: 15.12, 15.15, 15.16, 15.17, 18.4, 18.5, 18.6, 18.7, 18.8, 18.9, 18.10, 18.11, 18.13, 18.17, 18.18, 18.21, 18.22, 18.23, 18.26, 18.27, 18.30, 18.32, 18.35, 18.40, 18.41_
  - [-] 20.2 Write property test for argv construction
    - File: `tests/properties/test_dash_p15_argv.py`
    - **Property 15: Orchestrator argv construction is always well-formed and injection-safe**
    - **Validates: Requirements 18.23, 18.26, 15.15**
  - [-] 20.3 Write property test for experiment-name validation
    - File: `tests/properties/test_dash_p16_experiment_name.py`
    - **Property 16: Experiment-name validation rejects every escape shape**
    - **Validates: Requirements 18.7**
  - [-] 20.4 Write property test for Origin/Host checking
    - File: `tests/properties/test_dash_p17_origin_host.py`
    - **Property 17: Origin/Host checking accepts only the three loopback forms with the matching port**
    - **Validates: Requirements 18.6, 15.17**
  - [-] 20.5 Write property test for token checking
    - File: `tests/properties/test_dash_p18_token.py`
    - **Property 18: Token checking is constant in its accept/reject semantics regardless of header multiplicity**
    - **Validates: Requirements 18.5, 15.17**
  - [-] 20.6 Write property test for remaining-run confirmation
    - File: `tests/properties/test_dash_p19_remaining.py`
    - **Property 19: Remaining-run confirmation logic matches the displayed count exactly**
    - **Validates: Requirements 18.9**
  - [~] 20.7 Write property test for field validation
    - File: `tests/properties/test_dash_p20_fields.py`
    - **Property 20: Field validation is total and range-exact**
    - **Validates: Requirements 18.10**
  - [~] 20.8 Write property test for Run_Lock parsing
    - File: `tests/properties/test_dash_p21_run_lock.py`
    - **Property 21: Run_Lock parsing is total and round-trips**
    - **Validates: Requirements 18.16, 15.16**
  - [~] 20.9 Write property test for lock liveness
    - File: `tests/properties/test_dash_p22_lock_liveness.py`
    - **Property 22: Lock-liveness classification is a total function of its explicit inputs**
    - **Validates: Requirements 2.16, 2.17, 18.40, 18.41**
  - [~] 20.10 Write property test for preconditions
    - File: `tests/properties/test_dash_p23_preconditions.py`
    - **Property 23: Preconditions never allow a launch when a live, stale, or unparseable lock already blocks it**
    - **Validates: Requirements 18.8, 18.11, 18.21, 18.30, 18.35, 18.40**
  - [~] 20.11 Write property test for control-log masking
    - File: `tests/properties/test_dash_p26_mask_log.py`
    - **Property 26: Control-log masking never leaves unmasked key material and always runs before escaping**
    - **Validates: Requirements 18.27**
  - [x] 20.12 Write unit tests for `control.py`
    - File: `tests/dashboard/test_control.py`
    - Cover each rejection path of Requirement 15.14 at the pure-function level: missing, duplicate and wrong token; foreign, `null` and duplicate Origin; DNS-rebound Host; invalid names; live, stale and unparseable lock; `confirm_remaining` missing, non-integer, mismatched and zero remaining; force-stop before the timeout, with a wrong `confirm_experiment` and without a recorded launch; stop with no run; unknown and out-of-range fields; exceeded concurrency; `eval-heldout` with no Complete_Generation.
    - _Requirements: 15.14, 18.5, 18.6, 18.7, 18.9, 18.10, 18.13, 18.17, 18.18, 18.30, 18.35, 18.40_

- [ ] 21. Control_Mode: `process_launcher.py`
  - [x] 21.1 Define the `ProcessLauncher` Protocol and `FakeProcessLauncher`
    - File: `evosteer/dashboard/process_launcher.py`
    - Protocol methods: `launch`, `is_alive`, `creation_time`, `kill_tree`, `exit_code`.
    - `FakeProcessLauncher` records launches (argv, cwd, detached) and kills, returns incrementing fake pids, lets tests set liveness, creation time and exit codes, and starts no process.
    - _Requirements: 15.13, 17.11_
  - [x] 21.2 Implement `OsProcessLauncher`
    - This is the only module allowed to import `subprocess`. Launch without a shell, with stdin closed and stdout/stderr appended to the Control_Log.
    - Windows: `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`, `taskkill /T /F /PID <pid>` as an argument list. POSIX: `start_new_session=True`, `os.killpg(pid, SIGKILL)`.
    - `is_alive` and `creation_time` use the standard library only (ctypes on Windows, `/proc` on Linux). `creation_time` returns None when unavailable. `exit_code` is tracked for processes this launcher started.
    - _Requirements: 17.10, 17.11, 18.19, 18.23, 18.24, 18.41_
  - [~] 21.3 Write unit tests for the launcher
    - File: `tests/dashboard/test_process_launcher.py`
    - `FakeProcessLauncher` bookkeeping tests.
    - A platform-guarded test that launches a harmless `python -c "import time; time.sleep(60)"` child through `OsProcessLauncher`, checks `is_alive`, kills the tree and checks it is dead. Skip with `pytest.skip` where launching or killing is not permitted. Never start kiro-cli or the Orchestrator.
    - Assert the Windows kill argv list and the POSIX launch arguments without needing a long-lived target.
    - _Requirements: 15.13, 17.11, 18.19, 18.24_

- [ ] 22. Control_Mode: `run_controller.py`
  - [x] 22.1 Implement `RunController` core
    - File: `evosteer/dashboard/run_controller.py`
    - Per-experiment `threading.Lock` created lazily, so identical concurrent requests for one experiment serialise.
    - `perform(action, experiment, fields, *, headers)` sequence: append `pending` to `control_audit.jsonl` (append mode only, one `write()` per line) → re-read `run.lock`, `STOP_REQUESTED` and live/launched pid sets → `control.check_preconditions` → side effect → append the final outcome. A failed `pending` append returns 500 and does nothing. A failed final append still reports the action and surfaces the Audit_Log error. A `rejected` record that cannot be written does not change the rejection response.
    - `start`, `resume`, `eval-heldout`: delete a leftover Stop_Request when no live lock exists (500 if deletion fails), build argv with `control.build_orchestrator_argv`, launch through the injected `ProcessLauncher` with `control.log` as the log, record `launched {pid}`. A launcher error or unopenable Control_Log gives 500, leaves `run.lock` unchanged and records `failed`.
    - Registry of launched pids per experiment. `control_log_tail` applies `control.mask_control_log`. `shutdown()` only reports still-running launched processes and never signals them.
    - _Requirements: 3.11, 18.4, 18.8, 18.9, 18.11, 18.16, 18.21, 18.23, 18.24, 18.26, 18.30, 18.31, 18.32, 18.33, 18.34, 18.35, 18.36, 18.37, 18.39, 18.40_
  - [~] 22.2 Add stop, force-stop, stale-lock removal and exit-code handling to `run_controller.py`
    - `stop`: exclusive create (`open(path, "x")`) of `STOP_REQUESTED` when a live lock exists. An existing file is left unchanged and returns success. No live lock gives 409. A create failure gives 500 and is audited.
    - `force-stop`: only when the stop timeout has elapsed (from the Stop_Request mtime), `confirm_experiment` matches and the Audit_Log has a `launched` record for the lock pid. Otherwise 409 naming the failing condition; a missing launch record yields the "stop manually" message. Kill through `kill_tree`; if the kill fails and the pid is still live, return 500 and leave the Stop_Request and `run.lock` unchanged.
    - `remove-stale-lock`: re-read the lock at request time; delete it only if it is still stale, `confirm_experiment` matches and the Audit_Log has a `launched` record for that pid. Otherwise 409 or the "remove manually" message.
    - Exit-code interpretation: 2 = budget, 3 = preflight failure (message naming `KIRO_API_KEY` plus the last 20 masked Control_Log lines), 4 = stop. Exit code unavailable for processes launched before this Dashboard started.
    - _Requirements: 18.12, 18.13, 18.14, 18.15, 18.17, 18.18, 18.19, 18.20, 18.22, 18.25, 18.28, 18.29_
  - [~] 22.3 Write property test for concurrent identical starts
    - File: `tests/properties/test_dash_p24_concurrent_start.py`
    - **Property 24: Exactly one of N concurrent identical start requests launches a process**
    - **Validates: Requirements 18.39, 18.21, 18.30**
  - [~] 22.4 Write property test for the Audit_Log
    - File: `tests/properties/test_dash_p25_audit_log.py`
    - **Property 25: The Audit_Log is append-only and always records pending before the terminal outcome**
    - **Validates: Requirements 18.32, 18.34**
  - [~] 22.5 Write property test for shutdown
    - File: `tests/properties/test_dash_p27_shutdown.py`
    - **Property 27: Shutdown never signals a launched process**
    - **Validates: Requirements 18.31**
  - [~] 22.6 Write unit tests for `RunController`
    - File: `tests/dashboard/test_run_controller.py`, using `FakeProcessLauncher` only.
    - Cover the stop/force-stop/remove-stale-lock flows, Stop_Request exclusive create, a Stop_Request deleted before relaunch, launcher failure, Audit_Log write failures, the concurrency limit across experiments, exit codes 2/3/4 and an unknown exit code.
    - _Requirements: 15.14, 18.12, 18.13, 18.16, 18.17, 18.18, 18.19, 18.22, 18.25, 18.33, 18.37, 18.40_

- [ ] 23. Control_Mode: reader and status integration
  - [~] 23.1 Add `stop_request` to the Snapshot
    - Add frozen `StopRequestInfo(exists, mtime_ns)` to `reader/snapshot.py` and a `stop_request` field on `Snapshot`.
    - `load_snapshot` `stat()`s `STOP_REQUESTED` with the same mtime/size cache discipline. The reader never writes it and never imports `control` or `process_launcher`.
    - _Requirements: 2.4, 18.14, 18.15, 15.4_
  - [~] 23.2 Add `lock_state` and the Stopped_Outcome to `derive_run_status`
    - In `reader/status.py`, extend `derive_run_status` with a required keyword `lock_state` (`absent`/`live`/`stale`/`unparseable`) and return `RunStatus | "stopped"`.
    - A live lock gives `running` (also with no `population.json`), unless the generation cap is already met (`complete`). Stale and unparseable locks are treated as no lock. `stopped` applies when a Stop_Request exists, no live lock exists and Complete_Generations < configured `generations`, taking priority over the `stalled`, `budget_stopped` and mtime-based `running` branches. `complete` still wins.
    - Update existing callers (views, `build_overview_view`) to pass `lock_state="absent"` when none is supplied. Do not edit completed tests; new cases go in 23.5.
    - _Requirements: 2.2, 2.3, 2.4, 2.15, 2.16, 2.17, 2.18, 18.15_
  - [~] 23.3 Add `compute_lock_state` and the stale-lock note
    - In `run_controller.py`, add `compute_lock_state(lock_text, *, process_launcher, now)`, which calls `control.parse_run_lock` and `control.lock_liveness` with `is_alive` and `creation_time` from the launcher.
    - In `views.py`, pass `lock_state` into the overview and show a note naming the recorded `pid` for a stale lock and a warning naming `run.lock` for an unparseable one. In read-only mode, the server computes `lock_state` with a read-only launcher that only queries liveness, never launches or kills.
    - _Requirements: 2.15, 2.16, 2.17, 2.18, 18.40, 18.41_
  - [~] 23.4 Add control-related warnings to `reader/warnings.py`
    - Add warnings for a stale or unparseable `run.lock` and for a Stop_Request that has outlived the stop timeout while the lock is live (shown only when a timeout is passed in). Do not change existing warning predicates.
    - _Requirements: 2.16, 2.17, 18.17_
  - [~] 23.5 Write unit tests for control-aware status
    - File: `tests/dashboard/test_status_control.py`
    - Cover live lock with zero population, live lock with the cap met, stale and unparseable lock ignored, `stopped` with and without a live lock, `stopped` pre-empting `stalled` and `budget_stopped`, `complete` winning over `stopped`, and a Snapshot with and without `STOP_REQUESTED`.
    - _Requirements: 2.15, 2.16, 2.17, 18.15_

- [ ] 24. Control_Mode: server routes and CLI
  - [~] 24.1 Add `do_POST` on Control_Routes to `server.py`
    - Route regex `/control/<name>/(start|resume|stop|force-stop|eval-heldout|remove-stale-lock)`. Check order: Origin/Host (403, before reading the body) → token (403, audited) → experiment name (404, no audit record) → body size (413 above 4,096 bytes) → fields (422) → `RunController.perform` (409/500/200).
    - POST on any non-Control_Route path, or any Control_Route while Control_Mode is disabled: 405 with `Allow: GET, HEAD` and no file write. Other methods on a Control_Route: 405 with `Allow: POST`. `Allow: GET, HEAD` on every other route.
    - The `ProcessLauncher` is injected through a constructor seam so tests use `FakeProcessLauncher`.
    - _Requirements: 3.3, 3.11, 3.12, 3.13, 3.14, 18.1, 18.4, 18.5, 18.6, 18.7, 18.10_
  - [~] 24.2 Add the Control_Token meta tag, banner and headers
    - Generate the token with `secrets.token_urlsafe(32)` at server start, in memory only. Embed `<meta name="control-token">` only in GET HTML pages whose Host check passes, never in POST responses or the control-log tail. Send no `Access-Control-Allow-Origin` header on any response.
    - Render the control banner (run control enabled, actions can spend credits) on every page while Control_Mode is enabled, and disabled controls plus the `--enable-control` note while it is not.
    - _Requirements: 18.1, 18.2, 18.3, 18.38_
  - [~] 24.3 Add control CLI flags on both entry points
    - In `cli.py`, add `--enable-control`, `--max-concurrent-runs` (1–16, default 1) and `--stop-timeout` (1–3600, default 60) to `build_arg_parser`. The `evosteer dashboard` subcommand uses the same parser.
    - Errors to stderr with exit 1 and no listener: `--enable-control` with a non-loopback host (`127.0.0.1`, `::1`, `localhost`, case-insensitive), `--max-concurrent-runs` or `--stop-timeout` without `--enable-control`, or out of range.
    - The URL line printed at startup also states `control enabled` or `control disabled`.
    - _Requirements: 1.1, 1.14, 1.15, 1.16, 1.17_
  - [~] 24.4 Implement shutdown behaviour
    - On Ctrl+C or normal exit, print to stdout each still-running `(pid, experiment)` launched by this Dashboard and state that they keep running. Send no signal and call no `kill_tree`.
    - _Requirements: 18.31_

- [ ] 25. Control_Mode: UI
  - [~] 25.1 Add `ControlPanelView` and `build_control_panel_view` to `views.py`
    - Fields as in the design: lock state and pid, stop-requested flag and age in whole seconds (rounded down), force-stop enabled and countdown (rounded up), Stopped_Outcome flag, `budget_max_runs` cap, used, remaining, `population_size`, configured `generations`, launched exit code and whether it is known, last result message.
    - The remaining count uses `control.remaining_runs`.
    - _Requirements: 18.9, 18.14, 18.15, 18.17, 18.29_
  - [~] 25.2 Render the control panel in `pages.py` and `api.py`
    - Panel with start, resume, stop, force-stop, eval-heldout and remove-stale-lock controls. Confirmation dialog showing cap, used, remaining, `population_size` and `generations`, with `confirm_remaining` pre-filled and a dry-run checkbox. `stop requested` indicator with age. Force-stop disabled with countdown, and a typed `confirm_experiment` field. `remove-stale-lock` shown only for a stale lock. `stopped` outcome with a resume call to action.
    - Run_Status `running` immediately after an accepted start or resume, and `held-out evaluation running` for eval-heldout. Exit code display, preflight-failure message with the last 20 masked Control_Log lines, and the 200-line masked Control_Log tail (masked, then escaped; note when absent). Action result messages naming action, experiment and status or reason.
    - The control panel appears in the polling fragment so it refreshes every Refresh_Interval.
    - _Requirements: 18.9, 18.14, 18.15, 18.17, 18.20, 18.22, 18.25, 18.27, 18.28, 18.29, 3.14_
  - [~] 25.3 Extend `static/dashboard.js` and `static/dashboard.css`
    - JS: read the token from the meta tag and send it as `X-Control-Token` on `fetch` POSTs (same-origin only, JSON body), dialog handling, countdown, show action messages. Set strings through `textContent` only. No external requests.
    - CSS: banner, dialog, disabled-control and `stop requested` styles, readable without colour.
    - _Requirements: 17.2, 18.3, 18.38, 3.8_

- [ ] 26. Control_Mode: required safety tests
  - [~] 26.1 Write required test: default mode answers every POST with 405 and writes nothing
    - Files: `tests/dashboard/test_control_disabled.py` and `tests/properties/test_dash_p28_control_disabled.py`.
    - This task is required, not optional.
    - **Property 28: Control_Mode disabled rejects every POST with no file write**
    - Over generated Control_Route paths and bodies, assert 405 with `Allow: GET, HEAD`, an unchanged `(mtime, size)` tree and zero launcher calls. Assert the page has no token meta tag.
    - **Validates: Requirements 18.1, 3.1, 3.2, 3.3**
  - [~] 26.2 Write required test: Control_Mode rejections have the right status and zero launches
    - File: `tests/dashboard/test_control_rejections.py`, live server with `FakeProcessLauncher`.
    - This task is required, not optional.
    - Cover missing, duplicate and wrong token (403); missing, `null`, foreign Origin and wrong Host (403, and no Audit_Log line); invalid experiment name and unknown action (404, no Audit_Log line); oversized body (413); invalid field (422); stale and live lock (409). Assert zero `launch` calls and that no `Access-Control-Allow-Origin` header ever appears.
    - _Requirements: 18.3, 18.4, 18.5, 18.6, 18.7, 18.10, 18.21, 18.40_
  - [~] 26.3 Write required test: double submit launches once and shutdown never kills
    - File: `tests/dashboard/test_control_concurrency_shutdown.py`.
    - This task is required, not optional.
    - Send N identical concurrent `start` requests: exactly one 200 with a pid, N−1 are 409, and exactly one `launch` call. After launching, call `shutdown()` and assert zero `kill_tree` calls and a printed message naming each pid and experiment.
    - _Requirements: 18.21, 18.30, 18.31, 18.39_
  - [~] 26.4 Write required test: no test starts a real Orchestrator, and the source guard allows only the launcher to import `subprocess`
    - File: `tests/dashboard/test_no_real_process.py`.
    - This task is required, not optional.
    - Assert that `subprocess` is imported only in `process_launcher.py` within `evosteer/dashboard/`, that `reader/` and `control.py` import neither `subprocess` nor any third-party module, and that no `KIRO_API_KEY` is read. Add a pytest fixture, in `tests/dashboard/conftest.py`, that fails any test other than the explicit smoke test of task 27.2 if `OsProcessLauncher.launch` is called with an argv that runs `evosteer.cli`.
    - Task 17.2's source scan applies to `reader/` and to the read-only modules. Scope its `subprocess` check accordingly, since `process_launcher.py` legitimately imports it.
    - _Requirements: 3.2, 3.13, 15.13, 15.14, 17.3, 17.10_

- [ ] 27. Control_Mode: integration tests
  - [~] 27.1 Write live-server Control_Mode integration test with the fake launcher
    - File: `tests/dashboard/test_integration_control.py`
    - Start `DashboardHTTPServer` with `--enable-control` semantics on port 0 and `FakeProcessLauncher`. Using `http.client`, read the token from the GET page and drive start → stop → force-stop (after the timeout, using an injected clock) → remove-stale-lock → resume, plus eval-heldout, asserting statuses, the `pending`/final Audit_Log lines, the Control_Log tail (masked) and the displayed `running`, `stopped` and exit-code states.
    - _Requirements: 15.14, 18.2, 18.3, 18.4, 18.12, 18.14, 18.15, 18.17, 18.18, 18.20, 18.22, 18.28, 18.29, 18.32, 18.36, 17.11_
  - [~] 27.2 Write optional end-to-end smoke test with a real Orchestrator
    - File: `tests/dashboard/test_smoke_control_e2e.py`, marked `slow`.
    - Skip with `pytest.importorskip("evosteer.cli")` and a feature check that the CLI accepts `--runs-dir` on `run`/`resume`/`eval-heldout`, `--dry-run` on `eval-heldout`, writes `run.lock` and honours `STOP_REQUESTED` (probe `--help` output).
    - Start the Dashboard with `OsProcessLauncher` over a temp Runs_Directory, launch `evosteer run --dry-run` on a tiny 2-task config through the control route, request stop, wait for exit code 4 and the `stopped` outcome, then resume and wait for completion. This test never needs `KIRO_API_KEY` or kiro-cli.
    - _Requirements: 18.12, 18.15, 18.16, 18.23, 18.24, 18.28, 18.29, 17.11_

- [ ] 28. Documentation for Control_Mode
  - [~] 28.1 Extend the Dashboard section of `README.md`
    - Document `--enable-control`, `--max-concurrent-runs` and `--stop-timeout`, the six Control_Actions and the confirmation fields.
    - Security notes: loopback-only binding is enforced, the per-process Control_Token and the Origin/Host checks, no CORS headers, `confirm_remaining`/`confirm_experiment` confirmations, the append-only `control_audit.jsonl`, the masked `control.log`, and that `KIRO_API_KEY` must be set in the shell that launched the Dashboard.
    - Orchestrator interface the Dashboard relies on: `--runs-dir`, `--dry-run` on `eval-heldout`, `run.lock` JSON with `pid` and `started_at`, `STOP_REQUESTED` checked between jobs, exit codes 2 (budget), 3 (preflight), 4 (stop). Note the known pid-reuse limit.
    - _Requirements: 1.14, 1.15, 1.16, 18.2, 18.3, 18.6, 18.9, 18.25, 18.27, 18.31, 18.32_

- [~] 29. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Control_Mode (tasks 20 to 28) depends on the `evolving-steering-docs` tasks 13.8 to 13.22 for the real Orchestrator behaviour (`--runs-dir`, `run.lock`, `STOP_REQUESTED`, exit codes 2/3/4). It is fully testable first with `FakeProcessLauncher` and no Orchestrator. Only the optional smoke test 27.2 needs the real Orchestrator, and it skips when run control is missing.
- The Control_Mode safety tests 26.1 to 26.4 are required. No test starts kiro-cli or a real Orchestrator except the optional, `slow`-marked smoke test 27.2.
- Tasks 23.x only add sub-tasks to the status and warnings work of tasks 4 and 7. They change `derive_run_status`'s signature, so 23.2 updates its callers.
- Task 19 is the checkpoint for the read-only Dashboard. Task 29 is the final checkpoint.
- Tasks marked with `*` are optional and can be skipped for a faster MVP. The exceptions are 12.3 and 17.2, which verify read-only and path-confinement safety and are required.
- Each task references the granular requirement clauses it implements.
- Property tests carry the design property number in the file name (`test_dash_pNN_*`) and in a docstring tag.
- Property tests for Properties 2, 3, 4, 7 and 8 use `pytest.importorskip` so the suite passes before the `evolving-steering-docs` implementation lands.
- Checkpoints ensure incremental validation.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["2.1", "6.1", "10.1", "13.1", "20.1", "21.1"] },
    { "id": 2, "tasks": ["2.2", "2.3", "2.4", "3.1", "6.2", "6.3", "6.4", "6.5", "10.2", "20.2", "20.3", "20.4", "20.5", "20.6", "20.7", "20.8", "20.9", "20.10", "20.11", "20.12", "21.2", "22.1"] },
    { "id": 3, "tasks": ["3.2", "21.3", "22.2"] },
    { "id": 4, "tasks": ["3.3", "3.4", "4.1", "5.1", "22.3", "22.4", "22.5", "22.6", "23.1"] },
    { "id": 5, "tasks": ["4.2", "5.2", "5.5", "6.6", "7.1", "9.1", "23.2", "23.3"] },
    { "id": 6, "tasks": ["5.3", "5.6"] },
    { "id": 7, "tasks": ["5.4", "5.7", "9.2"] },
    { "id": 8, "tasks": ["5.8", "5.9", "7.2", "9.3"] },
    { "id": 9, "tasks": ["7.3", "11.1", "23.4"] },
    { "id": 10, "tasks": ["11.2"] },
    { "id": 11, "tasks": ["11.3"] },
    { "id": 12, "tasks": ["11.4", "11.5", "12.1"] },
    { "id": 13, "tasks": ["12.2"] },
    { "id": 14, "tasks": ["12.3", "13.2", "14.1", "16.1", "23.5", "24.1", "25.1"] },
    { "id": 15, "tasks": ["14.2", "14.3", "16.2", "24.2"] },
    { "id": 16, "tasks": ["17.1", "17.2", "17.3", "17.4", "18.1", "24.3", "25.2", "26.1", "26.2"] },
    { "id": 17, "tasks": ["24.4", "25.3"] },
    { "id": 18, "tasks": ["26.3", "26.4", "27.1", "27.2", "28.1"] }
  ]
}
```
