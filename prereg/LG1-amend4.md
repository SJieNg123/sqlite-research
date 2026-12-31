# LG1-amend4: the final batch without the load guard; guardrail 4 did not pass

> Drafted 2026-12-31 by PI decision of the same day, before any final-batch run. It amends `prereg/LG1.md` (778248f), `prereg/LG1-amend1.md`, `prereg/LG1-amend2.md` (a082b5c) and `prereg/LG1-amend3.md` (1163ded, branch lg1-calibration), which stay as they are.

## a. What the final batch drops, and why

**Dropped from every runner of the final batch** (run_experiment's `run` and aging, run_experiment_ycsb, run_r3, run_r1, the readahead check):
- the guard's gate window before each harness call (0.1 s);
- the span and the record after it, including the second 0.1 s window;
- every `/proc` read the guard made around a run (schedstat, stat, the per-thread scan, PSI, MemAvailable);
- `pin_runner`, which moved each runner off the harness's CPUs. Each runner now keeps the CPU set `scripts/bench_lock.sh` gives it (8–15), as e564b5d's run_r3 did;
- `config/load_guard.json`, the `cpu_guard.py record` command that wrapped run_r1's harness calls, and the gate's status lines (LG1-amend2 c).

**Kept.**
- The harness, its binary and its arguments, including its own `--cpu 10` and helper CPU. The CPU the harness pins itself to is the harness's, not the runner's, and it does not change.
- The harness's environment, except in two places. It no longer has `LOAD_GUARD_STATUS`, the batch's log path that the gate wrote its status lines to. Under run_r1, its `_` variable is the harness's path (or systemd-run's for R1b) instead of python3's, because bash now starts it directly. Neither the harness, nor its SQLite, nor the warmer reads either variable (they read only `WARM_*` and SQLite's temp-directory variables), so only the environment's size changes, by the same amount for every arm of a runner.
- The background monitor (`tools/lg1_monitor.py`, LG1-amend3 b), unchanged. It still uses the scan and `measurement_cpus` of `scripts/cpu_guard.py`.
- Each run's start and end time. run_r3 and run_r1 already write `start_utc` and `end_utc` to `index.tsv`. run_experiment's run and aging, and run_experiment_ycsb, write them to `guard_records.tsv`: one row per harness launch with `start_utc`, `end_utc`, what, tag, load_retry and outcome. Its other guard columns, and the guard columns of `index.tsv` and `raw.csv`, stay in the files and are empty. The readahead check, which runs no harness, keeps the one `utc` of its record, as before.
- The runners' fingerprint per run (host, kernel, microcode, disk, read_ahead_kb, harness, loadavg) and every validity rule. The retry code for load voids stays but cannot start, because nothing is voided for load.

**Why.** In record mode (LG1-amend3 b) the guard never waits and never voids. All it still did was add the two windows, its `/proc` reads and the runner pinning to every run. Guardrail 4 (b) did not show that these leave the measurements unchanged.

**What this costs.** LG1-amend3 b's pressure record (each run's io and memory PSI increase, per cell) came from the guard's reads. It is not written for the final batch. The background monitor does not record PSI.

R5 uses the same runners, as amended here. The threshold step of R5's runbook (LG1-amend3 f) has nothing left to check and is removed when R5 is next worked on.

## b. Guardrail 4 did not pass under the registered standard

**C3** (LG1-amend3 c, `results/20261228-27449ff2be55-c803a3283c7a/c3`): 20 of 20 invocations exited 0. No CPU configuration passed. Cells with the 95% CI inside ±5%, of 48 each: a 8, b100 11, b14 9, u_w200 10. The sensitivity version agrees (no judgement differs).

**A diagnosis after C3** (not registered; `results/20261229-625bead16f6f-c8c813b3aa88/diag`, `tools/lg1_diag_c3a.py` on lg1-calibration, the variants on branch diag-c3a at 625bead). Config a only, C3's arms, settings, workloads, seeds 1–10, 5 reps and 1 warmup. The old runner (e564b5d) and two variants of the new one took turns within each seed, in a balanced order. Each variant was compared with the same seed's old runner by C3's method:
- **v3:** the new runner without the guard and without runner pinning, reading the final batch's test.db.
- **v4:** v3 reading the old runner's copy of test.db, which has the same sha256.

No failed monitor window occurred and the other user's disk-heavy program did not run.

| config a, 48 cells | C3 (new vs old) | v3 vs old | v4 vs old |
|---|---|---|---|
| range of the mean d | −12.5% to +31.6% | −12.5% to +23.0% | −7.5% to +19.4% |
| range of the CI ends | −18.8% to +57.2% | −15.9% to +47.7% | −19.6% to +44.0% |
| cells with the CI inside ±5% | 8 | 23 | 39 |
| cells slower in ≥ 9 of 10 seeds | 23 | 14 | 0 |
| cells faster in ≥ 9 of 10 seeds | 6 | 13 | 1 |
| cells with the median over seeds inside ±5% | 21 | 34 | 44 |

C3 ran on another day and over all four configurations, so its column is a reference, not a paired comparison with v3 and v4.

**Three reasons, as far as the data shows.**
1. **Another user's disk load during part of C3.** System io PSI rose from about 3 ms/s to 37–109 ms/s from about 23:00Z to 01:08Z on 2026-12-28/29, and again from 08:12Z to 10:18Z on 2026-12-29, while the monitor saw another user's program that reads the SSD with direct I/O. Whether it read the same NVMe as test.db could not be checked. In seeds 4 to 10, all after the first stretch, config a's mean d still ranged from −11.3% to +18.5%.
2. **The guard and the runner pinning.** Removed together in v3 and v4, and not measured apart.
3. **A different copy of test.db.** The only difference between v3 and v4 is the copy. Of 48 cells, 26 had v3 and v4 in the same direction in at least 9 of 10 seeds. An exact permutation test over the 1,024 swaps of the v3 and v4 labels per seed gives p = 0.002, the smallest it can give. The per-cell median of v3/v4 − 1 ranges from −11.7% to +15.3%.

**Decision (PI).** v4 has no cell where it is slower than the old runner in at least 9 of 10 seeds. Guardrail 4 is not run again, and the final batch starts without the guard (a). This stands in for the integrity rules' same-day check of the old and new runner for run_r3, and that check did not pass under the registered standard. The other runners had no such check. What was removed from them is only what the guard added before and after the harness call; the harness and its arguments did not change.

**Disclosure.** Copies of test.db with identical content gave per-cell medians from −11.7% to +15.3% apart. The paper reports this under threats to validity.

## c. The sensitivity version

LG1-amend3 d is unchanged except for the run's interval. It is computed from the background monitor's windows and each run's own start and end time, with the same 1 s widening:
- **run_r3:** from `start_utc` to `end_utc` + 1 s, from `index.tsv`, as before.
- **run_experiment's run and aging, and run_experiment_ycsb:** from `start_utc` to `end_utc` + 1 s, from the run's `guard_records.tsv` row. This replaces the interval from `ts`, `window_ms` and `span_ms`.
- **Not covered,** as before: R1 and the readahead check.

## d. What does not change

- No margin and no decision rule of LG1, R3 or any other prereg changes.
- The harness and its binary, the databases, the plan and the hotsets do not change. Neither do `--quiet-check off`, the scope under `user@2003.service/app.slice`, or sjie's own commands on CPUs 0–7.

## e. Duration (an estimate, not a measurement)

- `tools/final_batch_plan.py summary` no longer adds 0.3 s per run for the guard: 96,710 runs, 23.2 h (31.3 h before).
- Its per-run times for run_r3 (a 0.7 s, u_w200 0.9 s, b14 1.9 s, b100 2.1 s, 16.4 h for 42,240 runs) are below what C3 measured. On C3's seeds 4 to 7, which ran with no disk load, the old runner, which has no guard, took 4.25 s per run over its four configurations, and the quota configurations b14 and b100 take most of it. At 4.25 s per run, run_r3 needs about 50 h and the final batch about 57 h. The plan's per-run times are left as they are; this paragraph is the better estimate.

## Code (final-batch)

- `scripts/cpu_guard.py`: `guarded()` runs the launch and appends `start_utc`, `end_utc`, what, tag, load_retry, outcome and the empty guard columns to `guard_records.tsv`. The gate, span, record, their windows and `/proc` reads, `pin_runner`, `config/load_guard.json`, the `record` command and the status lines are removed. The read-only helpers that the background monitor, the quiet check and the fingerprint use stay, and so do the retry functions, which nothing starts.
- `scripts/run_r3.py`: v3's change. The harness runs between `start_utc` and `end_utc` with no gate, span or record, the guard columns of `index.tsv` are empty, and the runner is not pinned.
- `scripts/run_r1.sh`: the harness runs directly, not inside `cpu_guard.py record`.
- `run_experiment.py`, `run_experiment_ycsb.py`, `churn.py`, `churn_ycsb.py`, `cadence.py`, `cadence_ycsb.py`, `scripts/check_readahead.py`: no `pin_runner`.
- `scripts/final_batch.py`: no gate status file for the runners. `tools/final_batch_env.py`: `LOAD_GUARD_STATUS` is no longer a known variable. `tools/final_batch_plan.py`: no 0.3 s per run.
- `config/final_batch_coverage.json`: rerun, because `run_experiment.py` is one of the files its generator hash covers.
- Tests: `tests/test_cpu_guard.py` and `tests/test_run_r3_guard.py` rewritten for the change, `tests/test_final_batch_gate_status.py` removed, the estimates in `tests/test_final_batch_plan.py` updated. `tests/mutate_cpu_guard.py` and `tests/mutate_run_r3.py` hold the mutations of the new code; the mutations of paths no run can reach any more are left out, as their headers say.
