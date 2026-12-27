#!/usr/bin/env python3
"""Wall time per run of LG1's C1 (run_r3), per CPU configuration, from guard fields and start times only.

  python3 tools/lg1_c1_wall.py PERIOD_DIR

Reads PERIOD_DIR/seedNN/r3/index.tsv (start_utc, span_ms, window_ms) and PERIOD_DIR/progress.tsv.
No latency or dT column is read. Per configuration:
  harness   span_ms, the harness from launch to the exit of everything it started
  guard     2 x window_ms, the gate window and record()'s after window
  step      start of a run to the start of the next one in the same invocation (index.tsv's 1 s
            resolution, so a mean over many runs); the runner and the guard's /proc scans are
            step - harness - guard
  LG1       the estimate in prereg/LG1.md ("How the times were estimated")
"""
import csv
import datetime
import statistics
import sys
from collections import defaultdict
from pathlib import Path

LG1_HARNESS_S = {"a": 0.17, "u_w200": 0.4, "b14": 1.40, "b100": 1.60}
LG1_RUN_S = {"a": 1.0, "u_w200": 1.2, "b14": 2.2, "b100": 2.4}


def epoch(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def invocation_walls(progress):
    """{label: seconds} of the invocations that count: a void one (LG1-amend2 a) gives way to its rerun."""
    started, walls = {}, {}
    for line in Path(progress).read_text().splitlines():
        f = line.split("\t")
        if f[1] == "invocation start":
            started[f[3]] = epoch(f[0])
        elif f[1] == "invocation end":
            walls[f[3]] = epoch(f[0]) - started[f[3]]
        elif f[1] == "invocation void":
            walls.pop(f[3], None)
    return walls


def c1_rows(period):
    """{config: {"span": [s], "guard": [s], "step": [s]}} over every seed's index.tsv."""
    out = defaultdict(lambda: defaultdict(list))
    for idx in sorted(Path(period).glob("seed[0-9][0-9]/r3/index.tsv")):
        rows = list(csv.DictReader(open(idx, newline=""), delimiter="\t"))
        for r, nxt in zip(rows, rows[1:] + [None]):
            g = out[r["config"]]
            g["span"].append(float(r["span_ms"]) / 1e3)
            g["guard"].append(2 * float(r["window_ms"]) / 1e3)
            if nxt:
                g["step"].append(epoch(nxt["start_utc"]) - epoch(r["start_utc"]))
    return out


def main(period):
    w = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
    w.writerow(("config", "runs", "harness_mean_s", "harness_p50_s", "guard_windows_s", "runner_and_scans_s",
                "step_mean_s", "lg1_harness_s", "lg1_run_s"))
    for c, g in sorted(c1_rows(period).items()):
        h, gd, st = statistics.mean(g["span"]), statistics.mean(g["guard"]), statistics.mean(g["step"])
        w.writerow((c, len(g["span"]), f"{h:.2f}", f"{statistics.median(g['span']):.2f}", f"{gd:.2f}",
                    f"{st - h - gd:.2f}", f"{st:.2f}", LG1_HARNESS_S.get(c, ""), LG1_RUN_S.get(c, "")))
    sys.stdout.write("\n")
    w.writerow(("invocation", "runs", "wall_min", "per_run_s"))
    walls = invocation_walls(Path(period) / "progress.tsv")
    for idx in sorted(Path(period).glob("seed[0-9][0-9]/r3/index.tsv")):
        label = f"C1 s{idx.parts[-3][-2:]}/r3"
        runs = sum(1 for _ in open(idx)) - 1
        if label in walls:
            w.writerow((label, runs, f"{walls[label] / 60:.1f}", f"{walls[label] / runs:.2f}"))


if __name__ == "__main__":
    main(sys.argv[1])
