> **DRAFT. Not registered.** Once registered, it is saved as `prereg/LG1-amend1.md` and committed before any calibration data exists. After that it is never modified.

# LG1-amend1: fallback (ii)'s data, C3's run count, and u_w200's idle time

> Drafted 2026-12-23. It amends `prereg/LG1.md` (registered in 778248f), which stays as it is. Every point below was found while the calibration's tools were written, before any calibration run. The one attempt at period 1 (2026-12-22) made no run, because the quiet-machine conditions failed at its start.

## a. Fallback (ii): where the 0.3 s gate windows come from

**What LG1 says.** "If P4's gate is not 20/20, the gate window grows to 0.3 s (cost about +0.2 s per run). Calibration and validation repeat on the calibration data with `a_m,gate` recomputed, and the positive controls run again."

**Why it needs amending.** Every gate window of the calibration data is 0.1 s long. There are no 0.3 s windows from which to recompute `a_m,gate`.

**The amended procedure.** It applies only when C7 gives P4's gate below 20/20 on some CPU and every other count of C7 is full.

1. **In the same window as C7**, rerun part of C1 in record mode with a gate window of 0.3 s:
   - `scripts/run_r3.py run --seeds N --reps 2` for **seeds 1, 2, 3, 4 and 5**, every configuration, setting, workload and arm, as in C1.
   - The window is set by a commit that changes only `window_s` in `config/load_guard.json`, to 0.3, with `"thresholds": null`. The harness and every other file stay as in the build.
   - 5 × 1,152 = 5,760 runs. Estimated time: about 3.0 h. That is half of C1's 5.4 h plus 0.2 s per run, and it is an estimate, not a measurement.
2. **The halves.** The rerun's runs split by rep parity, as in LG1 ("Halves"): odd reps form the calibration half, even reps and the warmups (rep 0) the validation half.
3. **Recompute `a_m,gate`** for each measure with LG1's rule (step 3, then steps 4 and 5) from the gate windows of the rerun's calibration half only. `a_m,span` and `b_m` stay as computed from the two periods.
4. **Validate** with LG1's standard on the rerun's validation half. A run is a false positive when its 0.3 s gate window is over the new `a_m,gate`, or when its span is over `a_m,span + b_m × T`. Every arm's false-positive rate must be ≤ 0.5%.
5. **Run C7 again** with the 0.3 s window and the new `a_m,gate`.
6. **Hand over to the PI.** This happens if step 4 or step 5 fails, or if the rerun cannot finish in that window. In that case the thresholds are not used.

**Why seeds 1–5.** They are the fewest that meet the minimum counts that bear on this step:

| count | per seed | seeds 1–5 | minimum |
|---|---|---|---|
| gate windows per (run_r3, CPU configuration, setting) in the calibration half: 16 arms × 3 workloads × 1 odd rep | 48 | 240 | 200 |
| runs per arm in the validation half: 4 configurations × 2 settings × 3 workloads × 2 even reps (warmup included) | 48 | 240 | 200 |

Four seeds would give 192 of each. LG1's other minimum, at least 200 runs per arm in the calibration half, would need 9 seeds (24 per seed). It is not applied here: this step recomputes only `a_m,gate`, which is pooled over every run and is not set per arm.

**If fallback (ii) is taken.** The final batch runs with `window_s` 0.3 and the recomputed `a_m,gate`. Each run costs about 0.2 s more.

**A limit of this step.** The rerun is of run_r3 only, while LG1 computes `a_m,gate` pooled over every runner. The false-positive rate of the new `a_m,gate` on run_experiment, aging and YCSB is therefore not validated. If it is high there, the effect is voids and retries, not wrong data: a run voided for load is retried (LG1, "The final batch's void rate and retries"), and the final batch reports the void rate of every runner and arm as LG1 requires.

## b. C3's run count

**What LG1 says.** "4 configurations × 2 settings × 3 workloads × 4 arms × seeds 1–10 × 5 reps × old and new runner = 9,600 runs; the new runner's 4,800 go into the halves by rep parity", with an estimated 4.1 h.

**The correction.** `scripts/run_r3.py` adds 1 warmup to each cell's 5 reps, so each runner makes 6 runs per cell. C3 is therefore **11,520 runs** with the warmups, 5,760 per runner. The design does not change: 5 measured reps per cell, the new runner's runs (warmups included) split by rep parity, and guardrail 4's measure uses the reps without the warmups.

**The estimates.** C3: about 4.9 h, which is 4.1 h × 11,520 / 9,600. Period 2 (C2, C3 and C7): about 5.8 h. Both are estimates, not measurements. Period 2 does not include fallback (ii)'s rerun, which adds about 3.3 h if it is needed: 3.0 h for the rerun and 0.3 h for C7 again.

## c. u_w200's idle time in the smoke report

**What LG1 says.** "For u_w200 it also gives the actual idle time and cpu.max, which should show no quota."

**The correction.** The harness does not measure the idle time. It sleeps for the configured `--post-spin-wait-ms` (200 ms for u_w200) and logs that configured value (`post_spin_wait_ms=200` on its `dispatch` line). The smoke report therefore lists the configured value and says that it is the configured value, not a measured one. cpu.max is reported as the harness read it.
