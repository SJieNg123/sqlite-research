> **DRAFT. Not registered.** Register it as `prereg/LG1.md` and commit it before the calibration runs. After that, do not modify it.

# LG1: calibrating the load guard's thresholds

> Drafted 2026-12-20. Code: `scripts/cpu_guard.py` (branch load-guard), `config/load_guard.json` (`"thresholds": null` = record mode).

## Question (just this one)

On a quiet machine, how much residual busy time do the 16 measurement logical CPUs (8–15 and their SMT siblings 24–31) carry? This is busy time not counted in our own process or its children: kworker, softirq, RCU, and other kernel work the run triggers. The answer sets the limits `a + b·T` for the two measures (`rq` = /proc/schedstat field 7, `stat` = /proc/stat busy ticks). After that, the guard voids a run only for load beyond the harness's own background.

## Quiet-machine conditions (checked before and during the calibration; all of them must hold)

- Before the start, the 1-minute loadavg is below 1.0, and `ps` shows no other benchmark or build. Record `ps -eo user,pid,psr,pcpu,comm --sort=-pcpu | head -30`.
- In every gate window and span, the explanation list (busy threads not ours, on the 16 CPUs) is empty, except kernel threads.
- During the run, this session starts no subagent, test or build.
- If any condition fails, the calibration result is not used. The directory is kept (append-only), and the calibration reruns later.

## Calibration runs (all in record mode, through scripts/bench_lock.sh)

- run_r3: `run_r3.py run --seeds 1 --reps 1`. That covers all 4 CPU configurations, 16 arms, 2 settings and 3 workloads, plus warmup: 768 runs.
- run_experiment: `run_experiment.py run` on one workload instance per workload, 1 rep, every strategy and baseline. This covers the drop-cache and warmer paths that run_r3 does not take.
- Output goes to `results/<date>-<sha>-<config hash>-lg1/` (tracked; this is calibration data and holds no held-out latency). Only the guard fields are analysed.

## Rule for the thresholds (registered before the data)

For each measure m in {rq, stat}, over every gate window and every span in the calibration:

1. b_m = 2 × the 99th percentile of residual_during / T over spans with T ≥ 0.5 s. If no span has T ≥ 0.5 s, b_m = 0.
2. a_m = 2 × max(residual − b_m · T) over all windows and spans, and at least 10 ms for stat (one tick).
3. Round a_m up to 1 ms and b_m up to 1 ms/s.

Report the void rate these limits would have given on the calibration data itself. By construction it is 0; anything else is a bug.

## Positive control (after the thresholds, before they are used)

With the thresholds in enforce mode, two short harmless loads run, each under 10 s:
- a stream of short processes (each under 50 ms) pinned to CPU 26;
- one busy loop that never sleeps, pinned to CPU 9.

Both must make gate() not clear, and both must give load_during when they start during a run. If either is missed, the thresholds are not used, and the result goes back to the PI.

## Known limits (stated before the data)

- cadence's background warmer is started with Popen and never waited for, so its CPU time is not in RUSAGE_CHILDREN and reads as load. This calibration does not cover cadence. Before cadence runs in enforce mode, either the warmer's time is subtracted or cadence stays in record mode. That needs a separate decision.
- Each gate window sleeps 1 ms after its /proc scan (`SETTLE_S`), so the scan's own CPU time reaches the schedstat counter before the window starts. The calibration measures the guard as shipped, settle sleep included.

## Threshold shape: decide before registering

The second interrogate round measured these on the live host, with example limits a = 20 ms and b = 50 ms/s. They are design notes, not results of this calibration.

- **The gate's 0.1 s window admits light, steady load up to about a.** With the limit a + b × 0.1, a stream of short processes at about 19% of one CPU on CPU 26 passed 3 out of 3 gates (rq 18-20 ms against 25 ms). A 1 s span over the same load was over its limit, but a run shorter than about 0.13 s would count. On an idle machine, the gate windows read rq 0.2-4 ms and stat about −0.5 ms (one tick = 10 ms). So a small a for rq would catch such a stream, while stat needs at least one tick.
  - Options: (i) apply the rule above to the gate windows and the spans separately, so each gets its own a; (ii) lengthen the gate window, which costs about window_s per run; (iii) accept it, since the span catches the load for runs longer than about 0.2 s.
- **A long span admits about b × T of load.** In a 4 s span, a 0.1 s burst stayed under the limit (rq 135 ms against 222 ms) and a 0.2 s burst went over it. If any burst inside a run should void it, b must come from the quiet-machine spans alone. The rule above already does that, at 2 × the 99th percentile.
- **systemd --user scope overhead.** The b100 and b14 configurations launch the harness through `systemd-run --user --scope`. That makes systemd --user and pid 1 spend about 3-4 ms per run on the measurement CPUs, outside our waited-for children. The calibration runs all four CPU configurations, so this overhead is part of the measured background.

## Output

`notes/lg1-thresholds.md`: the quiet-machine records, the distribution of each measure (windows and spans), the computed a_m and b_m, the void rate on the calibration data, and the positive-control result. The thresholds go into `config/load_guard.json`, committed before the smoke run and the final batch.
