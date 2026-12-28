#!/usr/bin/env python3
"""LG1 period 2's two reports (prereg/LG1.md, "The smoke run" and "Guardrail 4").

  python3 tools/lg1_reports.py smoke PERIOD2_DIR        -> PERIOD2_DIR/smoke_report.tsv
  python3 tools/lg1_reports.py guardrail4 PERIOD2_DIR   -> PERIOD2_DIR/guardrail4_cells.tsv, guardrail4_report.tsv

smoke (PERIOD2_DIR/c2/seedNN, run_r3 output): per CPU configuration and arm, only: valid and void
counts, the void reasons, and the helper's wake-up delay after t0 (us; helper_wake of the run's
dispatch_ns line, which is relative to t0), as median, min and max over the runs that logged it.
For u_w200 also the idle before the request as the harness logged it (post_spin_wait_ms, the
configured sleep: the harness does not time it) and the cpu.max values it read. No latency or dT.
Each run counts once, with its last completed attempt; warmups are included.

guardrail4 (PERIOD2_DIR/c3/{old,new}/seedNN, run_r3 output): for each cell (CPU configuration,
setting, workload, arm) and M in {1, 100}, per seed d = median(new cum(M)) / median(old cum(M)) - 1,
each median over that runner's valid measured reps (warmups dropped, the last completed attempt of
each run); per cell the mean of d over the seeds and its 95% percentile bootstrap CI: 10,000
resamples of seeds with random.Random(20261211), cells in sorted order, lo = the 250th and hi = the
9,750th of the sorted means. Pass: every CI inside [-5%, +5%]. This is scripts/r3_binary_ab.py's
standard, which LG1 names. Both runners must have run one harness build (the harness column of
their index.tsv), as LG1 requires, or nothing is written. guardrail4_report.tsv holds only, per CPU configuration, the range of
the mean d and of the CI ends, and whether every cell passes (LG1: no arm-to-arm comparison);
guardrail4_cells.tsv holds each cell's mean d and CI. cum(M) is t_end_ns of the M-th row of the
run's timeline.csv; the ratio is all that is written.

LG1-amend3 d, the sensitivity version, side by side: the same computation with a fresh
random.Random(20261211), keeping only the runs that passing windows of PERIOD2_DIR/monitor.tsv cover
from start_utc to end_utc + 1 s without a gap (tools/lg1_period1.py verdict; index.tsv's times are
whole seconds). -> guardrail4_cells_sensitivity.tsv, guardrail4_report_sensitivity.tsv, and
guardrail4_excluded.tsv (per runner, setting, configuration and arm: the valid measured runs, how
many the version leaves out, and their share). A run in the monitor's last window counts as covered
when that window passes. In the sensitivity version a cell left with fewer than SENS_MIN_SEEDS (5) seeds
of both runners gets no CI and "n/a"; the main version stops on a cell with none, writing nothing, as it always did. The judgement is
the main version's: the exit code and the printed rows are its. guardrail4_versions.tsv gives both
versions' verdicts and whether they differ.
"""
import calendar
import csv
import math
import random
import re
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lg1_period1 as P1  # noqa: E402

MARGIN = 0.05
BOOT = 10000
BOOT_SEED = 20261211
GUARD_M = (1, 100)
SENS_MIN_SEEDS = 5   # LG1-amend3 d: fewer seeds of both runners than half of the 10 gives no value


def runs(d):
    """[(row, attempt directory)] of the last completed attempt of each run under one run_r3 output."""
    last = {}
    with open(d / "index.tsv", newline="") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            last[row["run"]] = row
    return [(row, d / "runs" / row["run"] / f"attempt-{row['attempt']}") for row in last.values()]


def log_value(attempt, pattern):
    for log in sorted(attempt.glob("run-*.log")):
        m = re.search(pattern, log.read_text())
        if m:
            return m.group(1)
    return None


def smoke(p2):
    cells = defaultdict(lambda: {"valid": 0, "void": 0, "reasons": defaultdict(int), "wake_us": [], "idle_ms": set(), "cpu_max": set()})
    for d in sorted((p2 / "c2").glob("seed[0-9][0-9]")):
        for row, a in runs(d):
            c = cells[(row["config"], row["arm"])]
            ok = row["rc"] == "0" and row["valid"] == "1"
            c["valid" if ok else "void"] += 1
            for r in (row["void_reasons"] or ("rc" if not ok else "")).split(","):
                if r:
                    c["reasons"][r] += 1
            wake = log_value(a, r"helper_wake=(-?\d+)")
            if wake is not None:
                c["wake_us"].append(int(wake) / 1000)
            if row["config"] == "u_w200":
                idle = log_value(a, r"post_spin_wait_ms=(\d+)")
                cm = log_value(a, r"dispatch_cpu_stat M=\d+ .*?cpu_max=(\S*)")
                c["idle_ms"].add(idle if idle is not None else "?")
                c["cpu_max"].add(cm if cm else "(none)")
    out = [("config", "arm", "valid", "void", "void_reasons", "wake_us_median", "wake_us_min", "wake_us_max", "configured_idle_ms_not_measured", "cpu_max")]
    for (config, arm), c in sorted(cells.items()):
        w = c["wake_us"]
        out.append((config, arm, c["valid"], c["void"], ";".join(f"{k}={n}" for k, n in sorted(c["reasons"].items())),
                    *([f"{x:.1f}" for x in (statistics.median(w), min(w), max(w))] if w else ["", "", ""]),
                    ",".join(sorted(c["idle_ms"])), ",".join(sorted(c["cpu_max"]))))
    write(p2 / "smoke_report.tsv", out)
    return out


def cum(attempt, m):
    with open(attempt / "timeline.csv", newline="") as f:
        rows = list(csv.DictReader(f))
    if len(rows) < m:
        raise SystemExit(f"{attempt}/timeline.csv has {len(rows)} rows, fewer than {m}")
    return int(rows[m - 1]["t_end_ns"])


def medians(p2, runner, keep=lambda row: True):
    """{(config, setting, workload, arm, M): {seed: median cum(M)}} of one runner's valid measured reps
    that keep(row) accepts."""
    reps = defaultdict(lambda: defaultdict(list))
    for d in sorted((p2 / "c3" / runner).glob("seed[0-9][0-9]")):
        for row, a in runs(d):
            if row["warmup"] != "0" or row["rc"] != "0" or row["valid"] != "1" or not keep(row):
                continue
            for m in GUARD_M:
                reps[(row["config"], row["setting"], row["w"], row["arm"], m)][int(row["seed"])].append(cum(a, m))
    return {k: {s: statistics.median(v) for s, v in seeds.items()} for k, seeds in reps.items()}


def inside(lo, hi):
    """scripts/r3_binary_ab.py's pass test: the CI inside [-MARGIN, +MARGIN], ends included."""
    return -MARGIN <= lo and hi <= MARGIN


def harnesses(p2):
    return {row["harness"] for runner in ("new", "old") for d in sorted((p2 / "c3" / runner).glob("seed[0-9][0-9]"))
            for row, _a in runs(d)}


def guardrail4(p2):
    h = harnesses(p2)
    if len(h) != 1:
        raise SystemExit(f"the two runners ran {len(h)} harness builds ({sorted(h)}); LG1 needs one")
    new, old = medians(p2, "new"), medians(p2, "old")
    if set(new) != set(old):
        raise SystemExit(f"the two runners' cells differ: {sorted(set(new) ^ set(old))[:3]}")
    report = judge(p2, new, old, sorted(new), "")
    ws = windows(p2) + [(math.inf, math.inf, True)]   # verdict waits for a window after the run; the monitor has ended
    keep = lambda row: P1.verdict(ws, utc_s(row["start_utc"]), utc_s(row["end_utc"]) + 1) == ""  # noqa: E731
    sens = judge(p2, medians(p2, "new", keep), medians(p2, "old", keep), sorted(new), "_sensitivity")
    write(p2 / "guardrail4_versions.tsv", [("version", "passes"), ("main", report[-1][-1]), ("sensitivity", sens[-1][-1]),
                                           ("judgements_differ", "yes" if report[-1][-1] != sens[-1][-1] else "no")])
    excluded = [("runner", "setting", "config", "arm", "valid_measured_runs", "left_out", "share_left_out")]
    for runner in ("new", "old"):
        n = defaultdict(lambda: [0, 0])
        for d in sorted((p2 / "c3" / runner).glob("seed[0-9][0-9]")):
            for row, _a in runs(d):
                if row["warmup"] == "0" and row["rc"] == "0" and row["valid"] == "1":
                    k = (row["setting"], row["config"], row["arm"])
                    n[k][0] += 1
                    n[k][1] += not keep(row)
        excluded += [(runner, *k, v, x, f"{x / v:.4f}") for k, (v, x) in sorted(n.items())]
    write(p2 / "guardrail4_excluded.tsv", excluded)
    return report


def windows(p2):
    """lg1_period1.windows, skipping a row that is not a whole window (a monitor killed mid-write and
    started again): the skipped row leaves a gap, so the runs under it are left out."""
    try:
        text = (p2 / "monitor.tsv").read_text()
    except FileNotFoundError:
        return []
    out = []
    for line in text.split("\n")[1:-1]:
        r = line.split("\t")
        try:
            out.append((float(r[0]), float(r[1]), r[3] == "1"))
        except (IndexError, ValueError):
            continue
    return out


def utc_s(text):
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


def judge(p2, new, old, keys, suffix):
    rng = random.Random(BOOT_SEED)
    cells = [("config", "setting", "workload", "arm", "M", "seeds", "mean_d", "ci_lo", "ci_hi", "inside")]
    per_config = defaultdict(list)
    for key in keys:
        seeds = sorted(set(new.get(key, {})) & set(old.get(key, {})))
        if not seeds and not suffix:
            raise SystemExit(f"{key}: no seed has valid runs of both runners")
        if suffix and len(seeds) < SENS_MIN_SEEDS:
            cells.append((*key, len(seeds), "", "", "", "n/a"))
            per_config[key[0]].append(None)
            continue
        ds = [new[key][s] / old[key][s] - 1 for s in seeds]
        boots = sorted(statistics.fmean(rng.choices(ds, k=len(ds))) for _ in range(BOOT))
        lo, hi = boots[int(0.025 * BOOT)], boots[int(0.975 * BOOT) - 1]
        ok = inside(lo, hi)
        cells.append((*key, len(seeds), f"{statistics.fmean(ds):.6f}", f"{lo:.6f}", f"{hi:.6f}", "yes" if ok else "no"))
        per_config[key[0]].append((statistics.fmean(ds), lo, hi, ok))
    report = [("config", "cells", "mean_d_min", "mean_d_max", "ci_lo_min", "ci_hi_max", "passes")]
    for config, all_xs in sorted(per_config.items()):
        xs = [x for x in all_xs if x]
        rng_cols = (f"{min(x[0] for x in xs):.6f}", f"{max(x[0] for x in xs):.6f}",
                    f"{min(x[1] for x in xs):.6f}", f"{max(x[2] for x in xs):.6f}") if xs else ("", "", "", "")
        report.append((config, len(xs), *rng_cols, passes(all_xs)))
    report.append(("all", sum(len([x for x in xs if x]) for xs in per_config.values()), "", "", "", "",
                   passes([x for xs in per_config.values() for x in xs])))
    write(p2 / f"guardrail4_cells{suffix}.tsv", cells)
    write(p2 / f"guardrail4_report{suffix}.tsv", report)
    return report


def passes(xs):
    """"yes" when every cell's CI is inside, "no" when one is outside, "n/a" when none is outside
    but a cell has no CI (only in the sensitivity version: the main version stops on such a cell)."""
    if any(x and not x[3] for x in xs):
        return "no"
    return "n/a" if any(x is None for x in xs) else "yes"


def write(path, rows):
    with open(path, "w", newline="") as f:
        csv.writer(f, delimiter="\t", lineterminator="\n").writerows(rows)


def main(argv=None):
    argv = argv or sys.argv[1:]
    p2 = Path(argv[1])
    rows = {"smoke": smoke, "guardrail4": guardrail4}[argv[0]](p2)
    for r in rows:
        print("\t".join(map(str, r)))
    return 0 if argv[0] == "smoke" or rows[-1][-1] == "yes" else 1


if __name__ == "__main__":
    sys.exit(main())
