> **DRAFT. Not registered.** Once registered, it is saved as `prereg/LG1.md` and committed before the calibration runs. After that it is never modified; a change goes into a new file with the reason.

# LG1: calibrating the load guard's thresholds, positive controls, and the guardrail 4 re-run

> Drafted 2026-12-20. Code: main's `scripts/cpu_guard.py` (load guard v2 plus the runner pinning); `config/load_guard.json` is in record mode (`"thresholds": null`) during calibration.

## Questions

1. On a quiet machine, how much residual busy time do the 16 measurement logical CPUs (8–15 and their SMT siblings 24–31) carry? Residual means busy time minus what our own processes and their waited-for children used. It comes from the kernel work the runs trigger and from the guard's own scans. The answer fixes the limits of the two measures.
2. Do those limits catch real load (positive controls) without voiding runs on a quiet machine (false positives)?
3. With the gate on, in the same position as in the final batch, does the old configuration give the same results (guardrail 4)?

## What is measured

Each run records two residuals, each = Σ busy time over the 16 CPUs − (`getrusage` SELF + CHILDREN), over two kinds of window:

- `rq`: `/proc/schedstat` field 7, in ns. It is exact across context switches, but a task that keeps the CPU shows up in jumps, up to about 190 ms late (`scripts/probe_schedstat.out`).
- `stat`: busy ticks from `/proc/stat` (10 ms), excluding idle and iowait. It catches a task that never gives up the CPU.

Window kinds:
- the gate window: 0.1 s before each run, with the runner pinned to the 16 CPUs minus the harness's CPUs and their siblings (on this host {8, 9, 12, 13, 14, 15});
- the span: from the end of the gate window until everything the run launched has exited.

For cadence and cadence_ycsb, the span also subtracts the background warmer's time: over the span, each live process in the warmer's process group contributes the change in `/proc/<pid>/schedstat` field 1 (ns), and `sh` contributes the change in its cutime+cstime (children reaped by `sh` go into cutime, at 10 ms precision; checked on this host, `probe_task_schedstat.out`).

## Quiet-machine conditions (the whole machine; all must hold)

- Before the start, every 10 minutes, and after the end, record:
  - `ps -eo user,pid,psr,pcpu,etime,comm --sort=-pcpu`;
  - `/proc/loadavg`;
  - `who`.
- The ps snapshots show no process of a human user other than sjie (uid ≥ 1000 and not 2003). System daemons (uid < 1000) are recorded but allowed.
- `who` shows no other user logged in.
- The 1-minute loadavg is below 1.0 at the start.
- During the calibration, sjie runs no other benchmark, build, test or subagent. The bench lock is held by the calibration the whole time.
- If any snapshot fails these conditions, the **whole** calibration is void (the directory is kept, append-only) and reruns in another quiet period. The results are not used.

## Calibration runs (all through `scripts/bench_lock.sh`, in record mode)

| runner | runs | arms covered |
|---|---|---|
| run_r3 | all 4 CPU configurations × 16 arms × 2 settings × 3 workloads × seeds 1–10 × (1 warmup + 2 reps) = 11,520 | all |
| run_r3 smoke | `--configs b100,b14,u_w200 --arms "Dump lead L=0us,Skel lead L=0us,Dump hybrid"`, full grid = 5,940 | the smoke run (see below) |
| run_experiment `run` | [to be filled before registration: the command, all strategies and baseline, 3 workloads, enough reps that each arm has ≥ 400 runs] | every strategy arm |
| run_experiment_ycsb `run` | [to be filled before registration: the same standard] | every YCSB arm |
| cadence, cadence_ycsb | [to be filled before registration: the default cadences, warmer on, ≥ 400 probes per cadence] | every cadence |
| churn / aging | [to be filled before registration: ≥ 400 runs per arm] | run_one / run_baseline through churn |

> 待決定：cadence、cadence_ycsb、churn、churn_ycsb 的 harness CPU 寫死在 2（`_Args.cpu = 2`），在 bench_lock 的 8–15 遮罩下 `cpu_flag(2)` 直接結束，目前根本跑不起來（aging 已改成 CPU 10）。它們若要進 final batch，先改成 CPU 10 並過護欄第 4 條，再納入本校準；若不進 final batch，就從本校準的表格刪掉。

- **Minimum sample counts:** for each (runner, CPU configuration, setting), the calibration half must have at least 200 gate windows and at least 200 spans. For each arm, both the calibration half and the validation half must have at least 200 runs.
- **Split into halves:**
  - run_r3 and the smoke run: odd reps (and odd-numbered warmups) form the calibration half, even ones the validation half;
  - the other runners: odd or even by their own rep number.
  
  The split is fixed before the data.
- Only the guard fields are analysed. No latency, dT or arm-to-arm comparison is read or reported from these runs.

## Rule for the thresholds (shape (i): gate windows and spans each get their own a)

For each measure m ∈ {rq, stat}, using only the calibration half:

1. `b_m` = 2 × the 99th percentile of residual / T over all spans with T ≥ 0.5 s. If there are fewer than 200 such spans, `b_m` = 0.
2. `a_m,span` = 2 × the maximum over all spans of (residual − b_m × T).
3. `a_m,gate` = 2 × the maximum over all gate windows of the residual.
4. For stat, each `a` is at least 10 ms (one tick).
5. Round every `a` up to 1 ms and `b` up to 1 ms/s.

The limits are:
- gate window: residual > `a_m,gate` (T is fixed at 0.1 s);
- span: residual > `a_m,span + b_m × T`.

Either measure over its limit counts as load. The thresholds are pooled across runners. For cadence and cadence_ycsb, the warmer is subtracted first, and then they get their own thresholds by the same rule.

## Validation (the thresholds applied back to the validation half)

- A false positive is a run whose gate window, or whose span, is over its limit.
- For every arm (and for cadence, every cadence), the false-positive rate on the validation half must be **below 0.5%** (with 200 runs, that means at most 0). If any arm fails, **the rule fails**: the thresholds are not used, and the result goes back to the PI.
- For cadence and cadence_ycsb, if after subtracting the warmer they still exceed 0.5%, they **stay in record mode** in the final batch (records only, no voids), and the paper says so. The other runners are not affected.

## Positive controls (after validation passes, with the thresholds in enforce mode)

Every load is started by a harmless script and lasts under 10 s. CPUs tested: CPU 10 (the harness query CPU), CPU 26 (its SMT sibling) and CPU 13 (a measurement core away from the harness).

| | load | CPU | gate must | span must |
|---|---|---|---|---|
| P1 | stream of short processes, each busy 2 ms and exiting, back to back, about 100% of one CPU | 10, 26, 13 | not clear, 20/20 per CPU | be over, 20/20 per CPU |
| P2 | one thread that never sleeps (a hog), about 100% of one CPU | 10, 26, 13 | not clear, 20/20 per CPU | be over, 20/20 per CPU |
| P3 | one thread that moves every 5 ms across 8–15 and 24–31 | all 16 | not clear, 20/20 | be over, 20/20 |
| P4 | steady stream of short processes, busy 1 ms in every 10 ms, about 10% of one CPU | 10, 26 | not clear, 20/20 per CPU | be over, 20/20 per CPU (span 1 s) |

- **The gate:** gate() is called while the load runs.
- **The span:** a span of 1.0 s starts with the gate clear. The load starts 0.2 s into it and lasts until its end. The span stands in for the run with a child that sleeps 1 s, and once per CPU with a real `run_r3.py` baseline run (configuration a, harness setting, workload A, seed 1). That run must be voided `load_during`.
- **Fallback (ii):** if P4's gate is not 20/20, the gate window grows to 0.3 s (cost about +0.2 s per run). Calibration and validation repeat on the calibration data with `a_m,gate` recomputed, and the positive controls run again. If it still fails, the result goes back to the PI.
- If any of P1–P3 fails, the thresholds are not used, and the result goes back to the PI.

## The smoke run (in the same quiet period)

- It is the run_r3 smoke above: b100, b14 and u_w200 × Dump lead L=0us, Skel lead L=0us and Dump hybrid. It runs after the final predictions 17927e6.
- The report gives only these, per configuration and arm: valid and void counts, void reasons, and the wake-up delay after t0 (µs). For u_w200 it also gives the actual idle time and cpu.max, which should show no quota.
- No latency or dT is reported. The interrupted smoke directory from before 17927e6 is not used.

## Guardrail 4: re-running the old configuration with the gate on

- **Same day, interleaved:**
  - old runner: run_r3.py at e564b5d, before the guard;
  - new runner: main plus run_r3 with the guard and pinning, in record mode.
  
  They run alternately in the same quiet period. Same harness binary, same database.
- **Cells:** the 4 CPU configurations × 2 settings × 3 workloads, seeds 1–10, 5 reps each, for these arms:
  - baseline;
  - Skel serial-perpage;
  - Dump serial-chunked;
  - Dump lead L=2000us.
- **Measure:** cum(M) at M = 1 and M = 100. For each cell, the paired ratio new / old: first the median of reps within each seed, then a bootstrap over the 10 seeds for a 95% CI.
- **Registered margin:** the 95% CI of every cell's paired ratio lies inside ±5% (the same standard as `scripts/r3_binary_ab.py`, 6d7759b).
- **Report:** only the range of paired ratios (min to max of the point estimates and of the CI ends) per CPU configuration (a, b100, b14, u_w200), and whether it passes. No arm-to-arm comparison.

## The final batch's void rate and retries

- **Retries:** a run voided `load_before` or `load_during` is retried in a later pass of the same batch. This is the same rerun mechanism R3 uses for runs whose harness failed (rc ≠ 0): attempts are numbered `attempt-N`. Each run gets at most 3 retries (4 attempts in all); after that it is void for good. Voids for other reasons (cold, hints, lead, oracle and so on) are not retried, as before.
- **Report:** the void rate per (setting, CPU configuration, arm), for load voids (before and after retries) and for all voids.
- **Arms too far apart (fixed in advance):** within a (setting, CPU configuration), an arm whose load-void rate (before retries) is more than 2× the rate across all arms of that cell **and** more than 1 percentage point above it. Then that (setting, CPU configuration) gives no judgement in R3. It is reported as is and goes to the PI.

## Known limits (stated before the data)

- **A child that changes its own affinity.** The guard checks only the runner process. If a child we start sets its affinity outside the 16 CPUs, its time is still subtracted from the busy time of the 16 CPUs and offsets real load. In the current runners every child inherits the runner's affinity, and the harness `--cpu` is checked to be inside the mask, so this cannot happen. A future change that makes a child pin itself elsewhere would need a per-child check.
- **The window shape.** The gate window lasts 0.1 s (0.3 s under fallback (ii)), so load lighter than `a_m,gate` / 0.1 s, or shorter than the window, may not be detected. Over a long span, load below `b_m × T` is tolerated. P4 sets the lower bound that must be detected.
- **systemd scope.** b100 and b14 launch the harness through `systemd-run --user --scope`. systemd --user and pid 1 then use about 3–4 ms per run on the 16 CPUs, outside our waited-for children. The calibration includes these two configurations, so this overhead is part of the background.

## Output

- `notes/lg1-thresholds.md`:
  - the quiet-machine records;
  - the distributions (gate windows and spans, per measure, per runner and configuration);
  - `a` and `b`;
  - the validation false-positive rate per arm;
  - the positive control results;
  - whether fallback (ii) was used;
  - the smoke report;
  - the guardrail 4 ratio ranges.
- The thresholds go into `config/load_guard.json`, committed before the final batch.
