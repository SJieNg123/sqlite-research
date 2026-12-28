# LG1-amend3: no threshold calibration; C3 and the final batch in record mode, with a sensitivity version

> Drafted and registered 2026-12-29, by PI decision of the same day. It amends `prereg/LG1.md` (778248f), `prereg/LG1-amend1.md` and `prereg/LG1-amend2.md` (a082b5c), which stay as they are. No C3 or final-batch run exists when this is registered.

## a. What is not run

**Not run:**
- calibration period 1 (C1, C4, C5, C6);
- the positive controls (C7);
- the smoke run (C2).

**What follows from it:**
- No thresholds are computed and none are validated (LG1, "Rule for the thresholds" and "Validation").
- `config/load_guard.json` keeps `"thresholds": null`.
- Fallback (ii) (LG1-amend1 a) cannot arise.
- `notes/lg1-thresholds.md` is not written. The guardrail 4 report (c below) is written instead.

**Why:**
1. **The review does not ask for the calibration.**
2. **The quiet condition never held on this shared machine.** Each of the three attempts at period 1 either never started, was void, or did not finish:
   - 2026-12-22, build d915a7f: it never started, because the quiet-machine conditions failed at its start (LG1-amend1, header).
   - 2026-12-26, build 1f1b4ce (`period1-try2`): it was stopped by snapshot 46, which showed other users at 3.249 of one CPU on the measurement CPUs. It is void (LG1-amend2 e).
   - 2026-12-27, build 27449ff, under LG1-amend2: C1 s08/r3 exited 1 at 2026-12-28T13:58:08Z, and the period stopped there. A stopped period is not used (LG1-amend2 a).

   No data from these attempts goes into any analysis. The wall times of attempt 2 were used only for the durations in LG1-amend2 d.
3. **A same-day A/B without the guard already passed.** On 2026-12-11, the same-day A/B comparison under the registered standard (`scripts/r3_binary_ab.py`, 6d7759b) had the paired-ratio 95% CI inside ±5% in all 36 cells (`results/20261211-6d7759bde2c7-4ff28f1d6853`, prereg/R3.md).

## b. The guard and the monitor record only; no quiet condition is required

**The guard.**
- C3's new runner and every runner of the final batch run in record mode (`"thresholds": null`).
- In record mode the guard never finds a gate window or a span over a limit (`scripts/cpu_guard.py` `gate_over` and `span_over`). So the gate never waits, and no run is voided `load_before` or `load_during`.
- Without load voids, LG1's retries ("The final batch's void rate and retries") never start.
- LG1-amend2 c's unlimited wait and status lines stay in the code. In record mode they never fire.
- The "arms too far apart" rule depends on load-void rates. Those are 0 here, so it gives no judgement either way. The void-rate report is still written, for all void reasons.
- Every other validity rule of every runner (cold, hints, lead, oracle and the rest) is unchanged. So is the handling of a harness that fails (rc ≠ 0).

**No quiet condition.**
- The final batch runs with `scripts/final_batch.py run --quiet-check off`, which `batch.json` records. This replaces LG1-amend2 b's "Scope" paragraph, which kept version b at each block's start.
- C3's launcher still records the version-b quiet check at its start (`quiet_start.json`), but the result stops nothing.
- The 10-minute snapshots (`tools/lg1_snapshots.py`) are not required.

**LG1-amend2 a no longer applies.** No invocation of C3 or of the final batch is judged by the monitor. None is moved to `void/`, paused or run again because of a check.

**The monitor runs in the background.**
- `tools/lg1_monitor.py` keeps LG1-amend2 b's definitions: the 5 s windows, who is foreign, and the two measures with their 5% limit. A **failed window** is a window with `ok` = 0, or one longer than 10 s.
- It runs through C3 and through the final batch and writes `monitor.tsv`. Its windows serve only the sensitivity version (d).
- C3's launcher does not start unless the monitor is writing. If the monitor stops later, nothing else stops. The runs it no longer covers are left out of the sensitivity version.
- For the final batch, the monitor writes to a directory outside the batch worktree.

**Unchanged.** C3's launcher and the final batch both run in a scope under `user@2003.service/app.slice` (LG1-amend2 b and c2). sjie's own commands stay on CPUs 0–7.

**Disclosure.** Other users' load on this shared machine is neither prevented nor removed from the main analysis. The paper says so, and it gives the sensitivity version (d).

**The pressure record.** LG1's io baseline (the 99th percentile per cell) came from C1–C6, which are not run. So the report after the final batch has no baseline. Instead it gives:
- per (runner, setting, CPU configuration, arm), the median, 99th percentile and maximum of each run's increase in io and memory PSI total;
- the runs whose memory PSI total increased, with the RAM pressure runs (`--mem-limit`) listed apart.

It is still a record only and never voids a run.

## c. C3 (guardrail 4) runs as LG1 designed it

- **Design.** Unchanged from LG1 ("Guardrail 4") and LG1-amend1 b, with nothing reduced:
  - the 4 CPU configurations × 2 settings × 3 workloads;
  - the arms baseline, Skel serial-perpage, Dump serial-chunked and Dump lead L=2000us;
  - seeds 1–10, 5 reps and 1 warmup per cell and runner, 11,520 runs in all.
- **The two runners.** The old runner is `run_r3.py` at e564b5d, in its own worktree. The new runner is the build's `run_r3.py` in record mode. They alternate per seed: odd seeds run old then new, even seeds new then old. Both use the same harness binary and the same database.
- **Measure, margin and report.** Unchanged:
  - cum(M) at M = 1 and 100;
  - per cell, the paired ratio new / old, the median over reps within each seed, then a bootstrap over the 10 seeds for a 95% CI;
  - it passes when every cell's CI lies inside ±5%;
  - the report gives only the range of paired ratios per CPU configuration, and whether it passes (`tools/lg1_reports.py guardrail4`).
- **No halves.** With no thresholds to compute, the new runner's runs are not split into calibration and validation halves.
- **Order and decision.** C3 runs first.
  - If it passes, the final batch starts with no further decision.
  - If any cell's CI lies outside ±5%, or C3 does not finish (a runner exits non-zero, or STOP), the work stops there and the result goes to the PI. The final batch does not start.
- **Duration.** About 11.4 h: the new runner 5.8 h and the old runner 5.5 h (LG1-amend2 d). This is an estimate, not a measurement.

## d. A registered sensitivity version

**The main analysis.**
- It uses every run that is valid under its own runner's rules.
- This is every registered analysis as it stands: C3's guardrail 4, and the final batch's analyses (R3's judgements and the decision rule, and every table, figure and number that the final batch feeds).
- Every judgement, and every number in `main.tex`, comes from the main analysis.

**The sensitivity version.**
- It is the same analysis, with the same steps, bootstrap and seeds, computed once more without every run that a failed monitor window touches.
- Concretely, a run is left out unless passing windows cover its whole interval with no gap (`tools/lg1_period1.py` `verdict`). A run is therefore also left out when:
  - a failed window overlaps it;
  - it falls into a gap between windows;
  - it ran after the monitor's last window.

  A run inside the monitor's last window is covered when that window passes.
- **A run's interval.** The recorded times have 1 s resolution, so each interval is widened to err toward leaving a run out:
  - **run_r3, both runners:** from `start_utc` to `end_utc` + 1 s, from `index.tsv`.
  - **run_experiment's run and aging, and run_experiment_ycsb:** from the run's `guard_records.tsv` row, from `ts` − (`window_ms` + `span_ms`) / 1000 − 1 s to `ts` + 1 s. `ts` is written once the span has ended.
- **Not covered.** R1's macros are counts and settings, which CPU load does not affect (LG1), and the readahead mechanism check is a page count. Neither has a sensitivity version.

**How both are reported.**
- The two versions are written side by side.
- For each analysis, the report also gives the number and share of runs the sensitivity version leaves out, per (runner, setting, CPU configuration, arm).
- Where a judgement would come out differently in the sensitivity version, the report says so. The judgement is still the main version's.
- In the sensitivity version, a cell gets no value ("n/a") when it keeps fewer than half of the seeds it has in the main version. Its CI would rest on too few seeds. For C3 that is fewer than 5 seeds with valid runs of both runners.

For C3, `tools/lg1_reports.py guardrail4` writes both versions:
- `guardrail4_report.tsv` and `guardrail4_report_sensitivity.tsv`;
- the cells of each;
- `guardrail4_excluded.tsv`;
- `guardrail4_versions.tsv`, which gives both verdicts and whether they differ.

Its exit code is the main version's. The final batch's analyses get the same version before any of them is run on final-batch data.

## e. What does not change

- No margin and no decision rule of LG1, R3 or any other prereg changes. This amendment adds only the sensitivity version.
- No runner and no harness changes, and neither does anything in the build (27449ff, the final-batch worktree) or in `config/load_guard.json`.

## f. Later, not now

R5's runbook has a step that checks the thresholds. That step is removed when R5 is next worked on.

## Code (lg1-calibration)

- `tools/lg1_period1.py`: `execute(..., judged=False)` records the quiet check without stopping on it, and judges, voids and reruns no invocation. It still needs the scope, the monitor, the dry runs and a clean environment, and it still stops on STOP or rc ≠ 0.
- `tools/lg1_period2.py`: runs C3 only (no C2), with `judged=False`.
- `tools/lg1_reports.py guardrail4`: the sensitivity version (d). The main version writes byte-for-byte what it wrote before. Where it used to stop with an error and write nothing (a cell with no seed that has valid runs of both runners), it still stops and writes nothing.
- Tests in `tests/test_lg1_periods.py` and `tests/test_lg1_reports.py`.
- Review (guardrail 4 of the integrity rules): four adversarial reviewers (opus, fable, sonnet, haiku) ran against the code and this text before registration. Every finding they proved was fixed before this was committed:
  - the excluded counts per (runner, setting, CPU configuration, arm), with their share;
  - the main version stopping again on a cell with no common seed;
  - a run in the monitor's last window counting as covered;
  - a torn monitor row read as a gap;
  - the versions file;
  - the 5-seed minimum.
- `notes/window-plan.md`: the C3 and final-batch commands under this amendment.

The final batch needs no code change. `--quiet-check off` already exists, and record mode is the current `config/load_guard.json`.
