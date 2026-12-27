# LG1-amend2: pausing instead of voiding a period, a denser quiet check, an unlimited gate wait, and the durations

> Drafted 2026-12-27. It amends `prereg/LG1.md` (registered in 778248f) and `prereg/LG1-amend1.md` (registered in e0d7cfc), which stay as they are. No calibration period has succeeded so far:
> - attempt 1 of period 1 (2026-12-22) made no run, because the quiet-machine conditions failed at its start;
> - attempt 2 (2026-12-26, `results/20261226-1f1b4ce49413-9b932632def6/period1-try2`) ran 33 of its 49 invocations, and then a snapshot found other users using 3.249 of one CPU on the measurement CPUs, so the period was void under LG1.
>
> This amendment changes only the procedure. The rule for the thresholds, the validation, the positive controls and guardrail 4 do not change.

## a. Calibration: a failed check voids the invocations it overlaps, not the period

**What LG1 says.**
- "If any condition fails, the calibration of **that period** is void (the directory is kept, append-only) and reruns in another quiet period."
- "The calibration may be split into at most two periods."

**The amended procedure.**
1. The conditions at the start of a period do not change. If one fails, nothing runs.
2. During a period, a failed check (b below) no longer voids the period. The launcher finishes the invocation that is running, stops at the next invocation boundary, and voids every invocation that overlaps the interval from the last passing check to the failing one.
   - In practice the launcher judges each invocation when it ends. It waits until a check has started after the invocation's end, so every check that overlaps the invocation has been written. The invocation is valid only when passing checks cover it from its start to its end without a gap.
3. The launcher then pauses until the checks have passed for 10 minutes in a row. It then runs the voided invocation again, with the same arguments, and goes on in the registered order.
   - The 10 minutes are the latest checks before the rerun. They may lie partly inside the voided invocation, after the failing check. If the failing check was early in a long invocation, the rerun can therefore start without a further wait.
4. A gap in the checks counts as a failed check. A gap is a time that no check covers, for example because the check process stopped, even for less than a second.
5. What a void invocation wrote is kept. It moves to `OUT/void/<k>/` at the same relative path (`OUT/voids.tsv` lists each move: time, k, invocation, reason, its start and end, what moved). The rerun writes to the original path.
6. The thresholds and the validation use only invocations that were not voided. `tools/lg1_thresholds.py` leaves out everything under `OUT/void/`.
7. The limit of two periods is removed. A period may pause any number of times.
8. Every pause and every rerun is recorded in `OUT/progress.tsv`: `invocation void` with the reason, `paused`, `resumed` with the length of the pause, and `invocation ok` for each invocation that counts.
9. A file `OUT/STOP` still stops the period, at the next invocation boundary or during a pause. A runner that exits non-zero still stops the period.
10. A period that stopped is not used. This covers STOP, a runner that exited non-zero, and a launcher that died. `tools/lg1_thresholds.py` reads a period only when its `progress.tsv` says `period done`, because a stopped period may hold an invocation that was never judged. The directory is kept, and the period runs again in a new directory.

**What follows from it.**
- Guardrail 4 (C3) keeps its alternating order of old and new runner. A pause can separate the two runs of a pair in time, but they stay in the same period.
- The calibration still splits into period 1 (C1, C4, C5, C6) and period 2 (C2, C3, C7), as in LG1 and LG1-amend1, because each is longer than one night (d below).

## b. The quiet-machine check: every 5 s, and every process that is not sjie's

**What LG1 says (version b).** "At every snapshot, a 10 s measurement with the guard's per-thread scan shows the other users' threads on the 16 measurement CPUs using less than 5% of one CPU in total." The snapshots are taken every 10 minutes.

**Why it needs amending.** In attempt 2, from 14:50:53Z to 14:52:01Z, something kept all 32 logical CPUs busy in user mode for about 68 s:
- the guard's records show `cpu_util` 1.000 on the runner's CPUs and loadavg up to 22;
- sysstat shows 11.2% user time on every CPU for that 10-minute interval, which is about 67 s at full load.

Neither snapshot saw it, because both fell outside those 68 s (14:46:40Z and 14:56:50Z). The cause was not found: no timer or cron entry matches it, no process from that time was still running, and sjie cannot read the system journal.

**The amended check.**
- **Who counts.** Every thread that is not sjie's, root included and any uid. A thread is sjie's when its process, or one of the process's ancestors, belongs to uid 2003. So `sudo drop-caches`, which the harness starts, is sjie's.
- **Kernel threads do not count; they are recorded apart.** These are kthreadd (pid 2) and its children. The reason is that the work our runs make the kernel do lands there, and LG1 already counts that work in the residuals.
- **The condition.** Those threads, on the 16 measurement CPUs, use less than 5% of one CPU in total over each window.
- **How it is measured.** A sample is taken every 5 s, back to back. Each window runs from one sample to the next, so the windows leave no gap. A window passes only when both of these measures are below 5% of one CPU:
  - **The per-thread share.** The guard's per-thread scan (`scripts/cpu_guard.py` `_scan`) is part of each sample. A foreign thread counts when its last CPU at either scan is a measurement CPU. A thread that started inside the window counts with all its CPU time.
  - **A lower bound.** It covers what the scan cannot see: a process that exits before the next scan, and a thread that runs on the 16 CPUs between scans but sits elsewhere at both. The bound is the busy time of the 16 CPUs, minus:
    - the kernel threads' time there;
    - the CPU time of the launcher's slice (`user@2003.service/app.slice`, from its `cpu.stat`, which includes processes that have exited). The launcher runs in a scope there (`systemd-run --user --scope`), and so do the scopes that configurations b100 and b14 and the RAM pressure runs start;
    - the time of sjie's other threads that the scan saw on the 16 CPUs.
  - The busy time is measured twice, and the bound is the smaller of the two:
    - from `/proc/stat` (user, nice, system and steal; not idle, iowait, irq or softirq). Its 10 ms ticks count a task under a CPU quota high: under b14's quota, 1,250–1,280 ms against 709–726 ms of real CPU time;
    - from `/proc/schedstat` (field 7, in ns). It counts a task that keeps its CPU late.
  - Why the bound exists. The adversarial review found that 14 short processes used 86% of one CPU while the per-thread share read 0.4%. A second round found two problems with a first version of the bound, and both are fixed:
    - the `/proc/stat` overcount under b14's quota pushed our own runs over 5%;
    - subtracting all of sjie's CPU time let sjie's short commands on CPUs 0–7 hide foreign load.
  - Checked on this host on 2026-12-27 with the real monitor:
    - idle: −0.003 to +0.003;
    - a b14 quota load of two busy threads in the slice: +0.0001 to +0.0023, while `/proc/stat` alone read 0.048 to 0.054;
    - a load that keeps its CPU for 0.4 s in every 0.66 s, in the slice: −0.023 to −0.003;
    - short processes on CPU 8 outside the slice, standing in for foreign ones: 0.91 to 0.96, and the windows failed.
- **Where it runs.** `tools/lg1_monitor.py`, pinned to CPUs 0–7, writes one row per window to `OUT/monitor.tsv`. The launcher judges each invocation from these rows. Each row has the window, the per-thread share, the bound (and its two versions), the kernel threads' share, and the heaviest foreign threads. The rows name no user: each thread is written only as its category (root, system, other user), its command name and its share. Control characters in a command name are replaced, so that a row stays one line.
- **The launcher's scope.** The launcher must run in a scope under `user@2003.service/app.slice`; otherwise it starts nothing. That slice has the same CPU, memory and pids settings as the session scope it ran in before (no limit, weight 100), so the runs see the same environment.
- **A window longer than 10 s counts as a failed check.** This catches a monitor that stalled, for example under memory pressure, because the 5% would otherwise be averaged over a longer time.
- **The 10-minute snapshots are still taken and recorded** (`tools/lg1_snapshots.py`), but they no longer stop anything.
- **Scope.** This check applies to the calibration. The final batch's quiet check at the start of each block (`scripts/final_batch.py` `wait_quiet`, version b) does not change. During the final batch, load is caught run by run by the guard, which is then in enforce mode.

**Limits of the check.**
- A short process of sjie's outside the launcher's slice that runs on the 16 CPUs counts as foreign in the bound, which can void an invocation. This errs toward voiding, not toward accepting load. sjie's own commands during a period therefore run on CPUs 0–7 (`taskset -c 0-7`).
- The bound counts a foreign task that keeps a CPU late in schedstat, and the smaller of the two measures may then lag by up to about 190 ms (`scripts/probe_schedstat.out`), or 4% of one CPU in one window. Such a task is long-lived, so the per-thread share sees it.
- A root process that a process of sjie's started counts as foreign when that parent has exited and the process was re-parented to a process that is not sjie's.

## c. The final batch: load_before waits without a limit

**What LG1 and the guard say.** The gate polls every `poll_s` (5 s) for at most `max_wait_s` (600 s). After that the run is void `load_before` and is retried, at most 3 times (LG1, "The final batch's void rate and retries").

**The amended rule.**
- `max_wait_s` becomes `null` in `config/load_guard.json`, and the guard reads `null` as no limit. The gate polls until it clears.
- While it waits, the runner waits, and so does the whole batch, since the runs are serial under the one bench lock.
- No run is voided `load_before`, and no retry is used for it.
- `load_during` is unchanged: the run is void and retried, as in LG1.
- The report of the final batch lists the total time spent waiting in the gate and the number of waits, per runner. These come from `waited_s` in every record; a wait is a record with `waited_s` > 0.

**The batch says that it is waiting.**
- While the gate waits, it writes one line to the batch's status file, `log.tsv` in the batch directory. It writes one when the wait starts and one every 5 minutes. It writes a last one when the wait ends (`gate clear`), when a finite `max_wait_s` gives up (`gate gave up`), or when an exception interrupts the wait (`gate interrupted`).
- Each line has:
  - the time;
  - `since`, the time the wait started;
  - `waited_s`, how long it has waited;
  - the load: the last gate window's two residuals (`rq_ms`, `stat_ms`) and the five busiest threads on the 16 CPUs (pid, category, command, share, CPU);
  - the runner's pid.
- The line names no user. Each thread is written as its category: own, root, system or other user. A command name's control characters, tabs, `;` and `:` become spaces, so that each event stays one line.
- The same line also goes to the runner's stderr log. An operator can therefore tell a batch that waits from one that hangs.
- If the status file cannot be written, the gate only warns on stderr and goes on. The line is for the operator and does not change the run.
- A runner killed by a signal (SIGTERM, SIGKILL) writes no last line.
- `scripts/final_batch.py` passes the file to each runner in `LOAD_GUARD_STATUS`. A caller's own value of that variable never reaches a runner.
- The calibration's runners get no such file and never wait (record mode).

## c2. The final batch starts the way the calibration does

The final batch is started inside a scope under `user@2003.service/app.slice` (`systemd-run --user --scope`), as the calibration's launcher is (b above). The runs therefore have the same execution environment in both: the same cgroup position, with no CPU, memory or pids limit, and weight 100. The start command in `notes/window-plan.md` says so.

In record mode, during the calibration, the gate never waits, so this change has no effect on the calibration's runs.

## d. The durations, from what attempt 2 measured

**What LG1 and LG1-amend1 estimated.** Period 1 about 7.8 h, period 2 about 5.8 h, and the final batch 31.3 h (`tools/final_batch_plan.py summary`).

**What attempt 2 measured.** Only wall times and guard fields were used, never a latency or a dT. The tools are `tools/lg1_c1_wall.py` and `tools/lg1_reestimate.py`, and their outputs are committed in `period1-try2/`. C1's seeds 1–4 took 67.4 to 71.8 minutes each, against about 32 minutes estimated.

The cause is the harness time of configurations b100 and b14:

| configuration | harness (span), measured | LG1's harness estimate | per run, measured | LG1's per-run estimate |
|---|---|---|---|---|
| a | 0.43 s | 0.17 s | 0.66 s | 1.0 s |
| u_w200 | 0.64 s | 0.4 s | 0.87 s | 1.2 s |
| b100 | 6.04 s | 1.60 s | 6.27 s | 2.4 s |
| b14 | 6.56 s | 1.40 s | 6.78 s | 2.2 s |

- The guard's two windows take 0.20 s per run. The runner and the guard's scans together take 0.02–0.03 s, where LG1 estimated 0.5 s plus 0.3 s.
- Every arm of b100 and b14 takes 5.95–6.6 s. That fits a's harness time of 0.43 s stretched by the 7% CPU quota (0.43 / 0.07 ≈ 6.1 s). This is an inference.
- The functional checks that LG1's estimate came from had 1 s resolution, only workload A, and 0 to 20 runs per arm. Why their harness times were shorter was not determined.

**The amended durations.** None of these includes pauses.

| | measured basis | duration |
|---|---|---|
| period 1: C1, C4, C5, C6 | C1 11.7 h, C4 2.6 h, C5 0.3 h, C6 0.7 h | about 15.3 h |
| period 2: C2, C3, C7 | C2 1.5 h, C3 11.4 h (new runner 5.8 h, old runner without the guard 5.5 h), C7 0.3 h (not measured; LG1's estimate) | about 13.2 h |
| fallback (ii), if it is needed | LG1-amend1 a's 5,760 runs with the 0.3 s window | about 6.2 h more, plus C7 again |
| the final batch | run_r3 42.8 h, run_experiment's families 10.8 h, aging 1.5 h, YCSB 2.1 h, the rest 0.1 h | about 57.2 h |

## e. Disclosure

- The guard fields of attempt 2 (`period1-try2`) have been looked at:
  - the 52 run_experiment rows with residuals above 6 s, from 16:30Z to 16:49Z, after another user's processes started;
  - the 14 C1 rows from about 14:50Z (b above).
- Attempt 2 is void, and none of its data is used for the thresholds or the validation.
- Its wall times are used only for the durations in d.
- This amendment changes only the procedure. It does not change the rule for the thresholds, the validation, or any margin.

## Code

- **lg1-calibration:**
  - `tools/lg1_monitor.py` (new);
  - `tools/lg1_period1.py` and `tools/lg1_period2.py`: the judging of each invocation, the void move, the pause and the rerun;
  - `tools/lg1_snapshots.py`: record only;
  - `tools/lg1_thresholds.py`: it leaves out `void/` and refuses a period without `period done`;
  - `tools/lg1_guard_summary.py`: it leaves out `void/`;
  - `tools/lg1_c1_wall.py` and `tools/lg1_reestimate.py` (new);
  - tests in `tests/test_lg1_periods.py`, `tests/test_lg1_monitor.py` and `tests/test_lg1_thresholds.py`.
- **main (the build that the calibration and the final batch run):**
  - `scripts/cpu_guard.py` reads `max_wait_s: null` as no limit, and `config/load_guard.json` sets it;
  - the gate's status lines (`scripts/cpu_guard.py`), and `scripts/final_batch.py` passing `LOAD_GUARD_STATUS`, which is classed in `tools/final_batch_env.py`;
  - tests and mutations in `tests/test_cpu_guard.py`, `tests/mutate_cpu_guard.py` and `tests/test_final_batch_gate_status.py`.
- **The commits.**
  - main (fast-forwarded from 1f1b4ce): ddc0e9e (`max_wait_s` null), 73d9ef4 (the gate's status lines), 27449ff (their review fixes). The build is **27449ff**, the same harness binary as 1f1b4ce.
  - lg1-calibration: a428daa (the durations), 8b0b632 (the monitor and the void, pause and rerun), 77b4b8d and 0406a8f (the review fixes).
