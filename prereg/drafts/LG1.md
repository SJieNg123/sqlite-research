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

Every runner in the final batch runs its warmer as a waited-for child. The harness runs the delivery script with `fork` and `execv` and then `waitpid`s it (`benchmark_harness.c` 1024–1038), and the script runs the warmer in the foreground. So the warmer's time enters our `RUSAGE_CHILDREN` when the harness is waited for, and nothing else has to be subtracted. (cadence and cadence_ycsb have a background warmer, but they are not in the final batch.)

Each run also records, before and after, `/proc/pressure/{cpu,io,memory}` and MemAvailable (see "Pressure record").

## Quiet-machine conditions

This machine is shared. The os26-* accounts run PrairieLearn node/esbuild services that stay up for days and land on CPUs 12 and 13, and about 20 users are logged in. "No other user on the whole machine" cannot hold, so the conditions come in two versions.

**Which version applies.** Before the calibration starts, read `/sys/fs/cgroup/user.slice/user-<uid>.slice/cpuset.cpus.effective` for every other logged-in user, and get the administrator to confirm in writing that the restriction stays until the final batch ends.
- If every other user reads `0-7,16-23` and the confirmation exists, version a applies; otherwise version b.
- The output records the version, the values read and the confirmation text.
- The version is fixed before the calibration starts. The calibration and the final batch use the same version.

**Version a (preferred).** The administrator restricts the other users to CPUs 0–7 and 16–23 for the calibration and the final batch. Condition: in every snapshot, no process of another user (uid ≥ 1000 and not 2003) has its `psr` on one of the 16 measurement CPUs.

**Version b (fallback).** If the administrator does not restrict them, the other users' load is part of the background.
- Condition: at every snapshot, a 10 s measurement with the guard's per-thread scan shows the other users' threads on the 16 measurement CPUs using less than 5% of one CPU in total.
- The residuals the calibration measures then include this background, and so do the thresholds.
- The paper states that the thresholds were measured on a shared machine.

**Conditions for both versions:**
- **MemAvailable ≥ 16 GiB at the start.** The reasons:
  - one run touches at most about 0.5 GiB: the 103 MB database, the harness and the runner;
  - this host has MemTotal 59.2 GiB, and the kernel's high watermarks sum to 187 MiB (`/proc/zoneinfo`), so 16 GiB is about 85 times that and keeps reclaim (kswapd) far away the whole time;
  - about 6.9 GiB of swap is already in use, so this host has been under memory pressure before; the 16 GiB floor keeps the other users' services from pushing out our database pages if they grow during the calibration.
  
  On 2026-12-21 MemAvailable read 28.1 GiB.
- **No memory or I/O pressure at the start.** The avg10 of both `some` and `full` in `/proc/pressure/memory` and `/proc/pressure/io` is 0.00.
- **Nothing else from sjie.** During the calibration, sjie runs no other benchmark, build, test or subagent.
- **The lock is held throughout.** The bench lock is held by the calibration the whole time. Long batches start with `BENCH_LOCK_WAIT` (`flock -w`), so a run queues behind a holder instead of failing.

**Recorded only, not conditions:** `ps -eo user,pid,psr,pcpu,etime,comm --sort=-pcpu` (the whole machine), `/proc/loadavg` and `who`. They are taken before the start, every 10 minutes, and after the end.

If any condition fails, the calibration of **that period** is void (the directory is kept, append-only) and reruns in another quiet period.

**At most two quiet periods.** The calibration may be split into at most two periods. Each must meet the conditions above on its own and is recorded on its own. The two periods' data are merged before the thresholds and the validation are computed.

## Runners of the final batch (this calibration covers exactly these)

This list traces the results main.tex reads now back to the runners that produced them (traced 2026-12-21). The generators read unified_v7; `results/RESULT_PROVENANCE.md` still says v6 and is stale.

| # | runner | feeds in main.tex | guard path |
|---|---|---|---|
| 1 | `run_experiment.py run`, family A (`main/`), seeds 1–10 | §1 `fig:headline` (seed 1); §5 `fig:reversal`, `fig:boundary`; §3 `tab:strategies`; §6.1 `tab:matched` and its text; §6.2 `tab:ablation`; most text numbers in §2 and §5–§8 | run_one / run_baseline |
| 2 | `run`, family B (`lp/`), seeds 1–10 | §2.4 L166 (delivery of lp_shuf / lp_sorted) | run_one |
| 3 | `run`, family C (`layout/`: ta and 1gb; vacuum is read by no generator), seeds 1–10 | §7.3 Database Size, §7.5 Physical Layout, L395, L405, L452 | run_one / run_baseline |
| 4 | `run`, family D (`top15/`), seeds 1–10 | §6.1 `tab:matched` (C_hit's 2f_top15) | run_one |
| 5 | `run`, family E (`whole/`), seeds 1–10 | §5 `fig:reversal` (whole_file) and the whole_file text | run_one |
| 6 | `run`, grace check, 3 invocations (`--deliver-sleep-ms 0/5/20`), seed 1 | §2.4 L170 | run_one |
| 7 | `run`, RAM pressure, 5 invocations (`--mem-limit none/16M/12M/8M/6M`), seed 1 | §7.2 `fig:ram` | run_one / run_baseline, harness inside `systemd-run --user --scope` |
| 8 | `run_experiment.py aging` (`churn.py`), seeds 1–10 | §7.4 Hotspot Drift (L401) | run_one / run_baseline |
| 9 | `run_r3.py run` | R3's crossover figures and judgements (new) | run_attempt |
| 10 | `run_experiment_ycsb.py` (native head-to-head: YC, YCu, YCh01) | the workstation column (R_ws) of §7.6 `tab:portability` and `fig:portability` | run_one / run_baseline |

Also in the final batch, but **not** in this calibration (PI decisions of 2026-12-21):
- **R1** (`scripts/run_r1.sh`) reruns on the final build. Its macros (`paper/tables/r1_macros.tex`) are counts and settings, which CPU load does not affect, so the guard only records for it: it never voids or waits. If a final-batch macro differs from the current value, that is reported before the paper changes.
- **The readahead(2) mechanism check** replaces the §3 L206 pilot (`tools/pilot_whole_file_delivery.c`). It makes one call and counts with mincore how many pages arrived. Record only.

R_ws may no longer cite older directories (`chit_headtohead`, `ablation_comp_v2`, `c_hit_v2`, `learned_10fold`, `seeds`, `unified_v2`). Every cell of `tab:portability` and `fig:portability` is mapped to a final-batch runner and arm. The mapping is done: `notes/final-batch-design.md` ("R_ws (the portability table and figure): what the final batch can produce") gives 51 of the 55 workstation cells to final-batch runners. The 4 cells that no runner can produce (C and C_hit × 2e_K40 and 2e_K92) are reported, not changed.

cadence, cadence_ycsb, churn and churn_ycsb are not in the paper, not in the final batch and not in this calibration.

## Calibration runs (all through `scripts/bench_lock.sh`, in record mode)

| item | runner | content | estimated time |
|---|---|---|---|
| C1 | run_r3 | 4 CPU configurations × 16 arms × 2 settings × 3 workloads × seeds 1–10 × (1 warmup + 2 reps) = 11,520 runs | 5.4 h |
| C2 | run_r3 smoke | `--configs b100,b14,u_w200 --arms "Dump lead L=0us,Skel lead L=0us,Dump hybrid" --seeds 1,2` = 3 configurations × 3 arms × 2 settings × 3 workloads × 2 seeds × 11 = 1,188 runs | 0.6 h |
| C3 | run_r3 (guardrail 4, below) | 4 configurations × 2 settings × 3 workloads × 4 arms × seeds 1–10 × 5 reps × old and new runner = 9,600 runs; the new runner's 4,800 go into the halves by rep parity | 4.1 h |
| C4 | run_experiment `run` | the final batch's scope (no family C vacuum, no async_bulk in families A and D): families A and K (C and C_hit × 2e_K40, 2e_K92) seeds 1–2, family C (ta, 1gb) seed 1, families B and D seeds 1–2, family E seeds 1–10, grace check ×3, RAM pressure ×5; 7,376 runs (`tools/final_batch_plan.py`, `lg1_c4`) | 1.5 h |
| C5 | run_experiment `aging` | seeds 1–2, about 1,320 runs | 0.2 h |
| C6 | run_experiment_ycsb | native head-to-head YC (one of the three workloads; YCSB's arms are pooled across workloads), all seeds, about 2,550 runs | 0.7 h |
| C7 | positive controls | P1–P4 | 0.3 h |
| | | **total** | **about 12.8 h** |

How the times were estimated (an estimate, not a measurement):
- **run_r3.**
  - Harness time per run comes from the lead_checked batch of functional checks (`~/verify-runs/sqlite-research/r3-functional*`, 2026-12-11, 1 s resolution, mean with the top and bottom 10% trimmed): a 0.17 s, b14 1.40 s, b100 1.60 s. u_w200 has no data; it is estimated as a plus the 200 ms idle, about 0.4 s.
  - Each run adds about 0.5 s of runner overhead (that batch's directory wall time divided by runs: 0.67–0.91 s) and about 0.3 s for the guard (gate 0.18 s plus the after window 0.10 s).
  - That gives about a 1.0 s, u_w200 1.2 s, b14 2.2 s and b100 2.4 s. The old runner has no guard, so 0.3 s less each.
  - The interrupted smoke directory was not read, not even its timestamps.
- **run_experiment:** unified_v7's raw.csv `ts` gives 0.37–0.44 s per row; plus 0.3 s for the guard, about 0.72 s.
- **aging:** aging_v2's driver.log, 28 minutes for 10 seeds and about 6,600 runs, 0.25 s each, plus 0.3 s for the guard.
- **YCSB:** the log time spans of the three native head-to-head directories, about 0.73 s per row, plus 0.3 s for the guard.

The total is longer than one night, so it splits into two quiet periods under the rule above:
- period 1 runs C1, C4, C5, C6 and C7 (about 8.1 h);
- period 2 runs C2 and C3 (about 4.8 h).

The positive controls (C7) can run only after the thresholds exist. If the two periods' data have not been merged by the end of period 1, C7 moves to the end of period 2.

- **Minimum sample counts:**
  - each (runner, CPU configuration, setting) needs at least 200 gate windows and 200 spans in the calibration half;
  - each arm needs at least 200 runs in both the calibration half and the validation half.
  
  What counts as an arm:
  - for run_experiment, a delivery method (baseline, async, async_win, pread, populate, and RAM pressure's mem-limit runs; async_bulk is not in the final batch), pooled across families;
  - for aging, each of its three strategies;
  - for YCSB, each of its delivery methods.
- **Halves:** run_r3 (the smoke run and guardrail 4's new-runner runs included) splits by rep parity: odd reps (and odd warmups) form the calibration half, even ones the validation half. The other runners split by the parity of their own rep numbers. The split is fixed before the data.
- Only the guard fields (residuals, PSI, MemAvailable) are analysed. No latency, dT or arm-to-arm comparison is read or reported from these runs.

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

Either measure over its limit counts as load. The thresholds are pooled across runners.

## Validation (the thresholds applied back to the validation half)

- A false positive is a run whose gate window, or whose span, is over its limit.
- For every arm, the false-positive rate on the validation half must be **≤ 0.5%** (with 200 runs, that allows at most 1). If any arm fails, **the rule fails**: the thresholds are not used, and the result goes back to the PI.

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

- It is the run_r3 smoke above: b100, b14 and u_w200 × Dump lead L=0us, Skel lead L=0us and Dump hybrid, seeds 1–2. It runs after the final predictions 17927e6.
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

- **What counts as a load void.** The harness exited with rc = 0, the run was voided, and every void reason is `load_before` or `load_during`. A run voided for load and another reason at once (cold, hints, lead, oracle and so on) is not a load void, and it is not retried, as before.
- **Retries.** Every runner in the final batch that can void gets them: run_r3, run_experiment's run and aging, and run_experiment_ycsb.
  - A load void is retried in a later pass of the same batch, the same way R3 reruns runs. aging has no pass structure, so it retries inside the same rep, right after the gate clears.
  - Each run gets at most 3 retries. Only completed load-void attempts count toward that limit. The 4th completed load-void attempt makes the run void for good.
  - An interrupted attempt (one that never wrote its record) does not count. run_r3 renames its directory from `attempt-<n>` to `interrupted-<n>` (nothing is deleted), and every rename is written to `<outdir>/renames.tsv`: time, run, old name, new name, reason.
  - A run whose harness failed (rc ≠ 0) keeps the old behaviour. It does not count toward the load limit, and a manual rerun tries it again, with no cap.
  - The record has a `load_retry` column: the number of earlier completed load-void attempts.
  - At the end of each invocation, the runner lists the runs that are void for good for load and the runs that are still unfinished (their harness failed). If any run in the schedule is unfinished, the invocation exits non-zero.
  - aging's output gives the number of valid reps behind each value (`n_valid`), so "void for good" can be told apart from "valid on the 4th attempt".
- **Not covered.** cadence and cadence_ycsb are not in the final batch. They record and can void, but they do not retry.
- **Report:** per (setting, CPU configuration, arm):
  - the void rate for load voids (before and after retries) and for all voids;
  - the number of attempts with rc ≠ 0 (harness failures), and of runs still unfinished at the end;
  - the number of interrupted attempts (from `renames.tsv`).
- **Arms too far apart (fixed in advance):** within a (setting, CPU configuration), an arm whose load-void rate (before retries) is more than 2× the rate across all arms of that cell **and** more than 1 percentage point above it. Then that (setting, CPU configuration) gives no judgement in R3. It is reported as is and goes to the PI.

## Pressure record (recorded only, never voids)

- **What is recorded.** Each run records, before and after, `/proc/pressure/{cpu,io,memory}` (`some` and `full`, each with avg10 and total, total in µs) and MemAvailable.
  - "Before" is the sample at the span start.
  - "After" is the sample taken once all of the run's processes have exited.
- **Where it goes.** Every run that launched the harness writes one row to `guard_records.tsv`, whether it was valid, voided `load_during`, or failed. The row has the run's tag, outcome, `load_retry` and every guard field. run_r3 also writes one `index.tsv` row per attempt. Runs voided `load_before` never launched, so they appear only in `load_void.tsv`.
- **A baseline, because the run's own reads raise io PSI.** On this host, 8 MB of O_DIRECT reads raised the io PSI total by 2.9–6.0 ms, against 0 for an idle control of the same length. Our own cold reads therefore show up in io PSI.
  - This calibration (C1–C6) also records each run's PSI increase, by (runner, CPU configuration, setting, arm).
  - The 99th percentile of the io total increase per (runner, CPU configuration, setting, arm) is the baseline.
  - Memory PSI should be 0 on a quiet machine, so its baseline is 0. The RAM pressure runs are the exception and get their own baseline.
- **The report after the final batch.**
  - The runs whose io total increase is above the baseline of their own cell.
  - The runs whose memory total increased at all. The RAM pressure runs (`--mem-limit`) create memory pressure in their own cgroup, and the global `/proc/pressure/memory` includes it, so for them the comparison is against their own baseline.
  - Each run with its increase, plus counts per (runner, setting, CPU configuration, arm).

## Known limits (stated before the data)

- **A child that changes its own affinity.** The guard checks only the runner process. If a child we start sets its affinity outside the 16 CPUs, its time is still subtracted from the busy time of the 16 CPUs and offsets real load. In the current runners every child inherits the runner's affinity, and the harness `--cpu` is checked to be inside the mask, so this cannot happen. A future change that makes a child pin itself elsewhere would need a per-child check.
- **The window shape.** The gate window lasts 0.1 s (0.3 s under fallback (ii)), so load lighter than `a_m,gate` / 0.1 s, or shorter than the window, may not be detected. Over a long span, load below `b_m × T` is tolerated. P4 sets the lower bound that must be detected.
- **systemd scope.** b100 and b14 launch the harness through `systemd-run --user --scope`. systemd --user and pid 1 then use about 3–4 ms per run on the 16 CPUs, outside our waited-for children. The calibration includes these two configurations, so this overhead is part of the background.
- **The final batch's integrity checks guard against accidents, not tampering.** The entry script (`scripts/final_batch.py`) checks the frozen hotsets, the tracked and untracked files, the stat of every tracked file and binary at both ends of a block, the databases, the caller's environment and interpreters, and the sealed attempts. These checks catch accidents and careless operation: a variable left in the shell, a global git setting, a stray file, a rebuild or `git checkout` during a block, an interrupted finalize, another session hard-linking a database. They do not catch deliberate tampering with git internals, such as hooks or filters in `.git/config` or `info/attributes`. The PI set this boundary on 2026-12-22. `notes/final-batch-design.md` ("What the checks defend against") describes the checks.
- **A shared machine (version b).** If the administrator does not restrict the other users, their load on the 16 CPUs is part of the thresholds. The thresholds then only cover interference beyond the background measured during calibration, and the paper says so.

## Output

- `notes/lg1-thresholds.md`:
  - the quiet-machine version used (a or b), the cpuset values read and the administrator's confirmation, and the quiet-machine records of each period;
  - the distributions (gate windows and spans, per measure, per runner and configuration);
  - `a` and `b`;
  - the validation false-positive rate per arm;
  - the positive control results;
  - whether fallback (ii) was used;
  - the smoke report;
  - the guardrail 4 ratio ranges;
  - the PSI and MemAvailable distributions of the calibration runs.
- The thresholds go into `config/load_guard.json`, committed before the final batch.
