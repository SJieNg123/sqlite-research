# LG1: thresholds, validation and records

The output of the LG1 calibration (`prereg/LG1.md`, "Output"). It is filled in period by period. Build: 1f1b4ce, which is d915a7f with `scripts/cpu_guard.py` in LG1 shape (i); the harness is byte-identical (sha256 `77e4e937…`). Raw data: a results directory of build 1f1b4ce. `results/20261222-d915a7f64553-5808f8f3b4c3/` holds only the attempt at d915a7f that did not start.

## Quiet-machine version: b

The calibration and the final batch use version b (`prereg/LG1.md`, "Which version applies"). The version is fixed before the calibration starts.

**How it was checked, and how this differs from LG1.** LG1 says to read `/sys/fs/cgroup/user.slice/user-<uid>.slice/cpuset.cpus.effective` for every other logged-in user. That file does not exist on this host: `user.slice` does not enable the cpuset controller (`cgroup.subtree_control` is `cpu memory pids`). The check therefore used two other sources:

- `Cpus_allowed_list` in `/proc/<pid>/status` of every process with uid ≥ 1000 and uid ≠ 2003. All 388 such processes (uids 1001, 1010, 1012–1020 and three high uids) read `0-31`.
- `systemctl show user-<uid>.slice -p AllowedCPUs -p EffectiveCPUs`. Both are empty for every user slice, 1001 included.

So no other user is restricted to CPUs 0–7 and 16–23. The full output, taken 2026-12-22T16:14:25Z before the calibration started, is `version_check.txt` in the raw data directory.

**The administrator's reply.** SJ relayed that the administrator said to just run, and that the administrator has not restricted the other users' CPUs. SJ will add the original text here.

**What version b means for the thresholds.** The other users' load on the 16 measurement CPUs is part of the background the calibration measures, and so of the thresholds. The paper states that the thresholds were measured on a shared machine.

## Period 1

Runs C1, C4, C5 and C6 (`prereg/LG1.md`, "Calibration runs"), 22,568 runs:

| item | invocations | runs |
|---|---|---|
| C1 | `sNN/r3` with `--reps 2`, seeds 1–10 | 11,520 |
| C4 | the 27 run_experiment invocations whose cells are `lg1_c4`'s | 7,178 |
| C5 | `s01/aging`, `s02/aging` | 1,320 |
| C6 | `sNN/ycsb_YC`, seeds 1–10 | 2,550 |

- **How it runs.** `tools/lg1_period1.py` runs them in the final batch's registered block order, the way `scripts/final_batch.py` launches a runner (frozen hotsets, the inherited lock), under one `scripts/bench_lock.sh` call. The guard is in record mode. `tools/lg1_snapshots.py` takes the snapshots, pinned to CPUs 0–7 and 16–23.
- **Before the start.** The harness was built at d915a7f with run_r1.sh's command; a second build is byte-identical (sha256 `77e4e937…`), and so is a build at 1f1b4ce. The three databases match `config/final_batch_databases.json`. They were prepared with `notes/final-batch-runbook.md`: typeaware built, the 1 GB file copied with `cp`.
- **C7 is in period 2.** LG1 computes the thresholds only after the two periods' data are merged, and C2 and C3 run in period 2. So the thresholds do not exist at the end of period 1, and C7 moves to the end of period 2 ("Calibration runs").
