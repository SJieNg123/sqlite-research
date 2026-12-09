#!/usr/bin/env python3
"""Calibration values from one run_calib.py results directory (prereg/drafts/R4-calib.md).

  python3 -I model/microbench/summarize.py results/<date>-<sha>-<hash> > <dir>/calibration.tsv

Validity per sample (an invalid sample is dropped and counted by reason):
  rc        the timed syscall or load reported no error
  cold      no page of the file was resident before the timed section
  cpu_max   the scope's cpu.max equals the registered value (b100, b14)
  fault     lmiss on mmap took exactly one major fault
  delivered dispatch: every hinted page became resident within 2 s

Values per cell, over valid samples:
  L_miss      median t_ns of lmiss, in us, per (storage, config)
  c_dispatch  median of t_ns / n, in us per call, per (storage, config, k); per page = / k
  fit         per (storage, config), least squares of the three per-call medians on k:
              per-call = a + b * k (a: fixed cost of a call, b: cost per page)
  95% CI      cluster bootstrap over rounds (rounds resampled with replacement, samples pooled,
              median), BOOT resamples. A cell meets the precision target when the half-width is
              at most 5% of the median; cells that miss it are reported as they are, with no
              added samples.
Mechanism columns (descriptive): resident pages in the 32-page window after an lmiss, the
share of samples throttled during the timed section, per-call time at each checkpoint j.
"""
import csv
import random
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_calib import DESIGN  # noqa: E402

BOOT = 10000
PRECISION = 0.05
rng = random.Random(DESIGN["seed"])


def invalid_reason(r):
    cfg = DESIGN["configs"][r["config"]]
    if int(r["rc"]) != 0:
        return "rc"
    if int(r["pre_resident"]) != 0:
        return "cold"
    if cfg["cpu_max"] and r["cpu_max"] != cfg["cpu_max"]:
        return "cpu_max"
    if r["quantity"] == "lmiss" and r["storage"] == "mmap" and int(r["majflt"]) != 1:
        return "fault"
    if r["quantity"] == "dispatch" and int(r["delivered"]) != int(r["n"]) * int(r["k"]):
        return "delivered"
    return None


def value_us(r):
    t = int(r["t_ns"]) / 1000
    return t if r["quantity"] == "lmiss" else t / int(r["n"])


def cluster_ci(by_round):
    rounds = list(by_round)
    meds = sorted(statistics.median([v for rr in rng.choices(rounds, k=len(rounds)) for v in by_round[rr]])
                  for _ in range(BOOT))
    return meds[int(0.025 * BOOT)], meds[int(0.975 * BOOT) - 1]


def main():
    d = Path(sys.argv[1])
    rows = list(csv.DictReader(open(d / "raw.csv")))
    cells, bad = {}, {}
    for r in rows:
        key = (r["quantity"], r["storage"], r["config"], int(r["k"]))
        why = invalid_reason(r)
        if why:
            bad.setdefault(key, {}).setdefault(why, 0)
            bad[key][why] += 1
        else:
            cells.setdefault(key, []).append(r)

    print("quantity\tstorage\tconfig\tk\tvalid\tinvalid (reason:count)\tmedian us\tCI lo\tCI hi\thw/median\t"
          "meets 5%\tp10\tp90\tthrottled share\twindow resident median\tper-call us at checkpoints j")
    medians = {}
    for key in sorted(set(cells) | set(bad)):
        q, st, cfg, k = key
        rs = cells.get(key, [])
        inv = ";".join(f"{w}:{n}" for w, n in sorted(bad.get(key, {}).items())) or "0"
        if not rs:
            print(f"{q}\t{st}\t{cfg}\t{k}\t0\t{inv}" + "\t" * 10)
            continue
        vals = [value_us(r) for r in rs]
        by_round = {}
        for r, v in zip(rs, vals):
            by_round.setdefault(r["round"], []).append(v)
        med = statistics.median(vals)
        lo, hi = cluster_ci(by_round)
        hw = (hi - lo) / 2 / med
        dec = statistics.quantiles(vals, n=10)
        thr = sum(int(r["timed_nr_throttled"]) > 0 for r in rs) / len(rs)
        win = statistics.median(int(r["post_window"]) for r in rs) if q == "lmiss" else ""
        cps = ""
        if q == "dispatch":
            per_j = {}
            for r in rs:
                for item in r["checkpoints"].split(";"):
                    j, ns = map(int, item.split(":"))
                    per_j.setdefault(j, []).append(ns / 1000 / j)
            cps = " ".join(f"{j}:{statistics.median(v):.2f}" for j, v in sorted(per_j.items()))
        medians[key] = med
        print(f"{q}\t{st}\t{cfg}\t{k}\t{len(rs)}\t{inv}\t{med:.3f}\t{lo:.3f}\t{hi:.3f}\t{hw:.3f}\t"
              f"{'yes' if hw <= PRECISION else 'no'}\t{dec[0]:.3f}\t{dec[-1]:.3f}\t{thr:.2f}\t{win}\t{cps}")

    print()
    print("# c_dispatch fit per (storage, config): per-call us = a + b * k over the cell medians")
    print("storage\tconfig\ta (us per call)\tb (us per page)")
    for st in DESIGN["storages"]:
        for cfg in sorted(DESIGN["configs"]):
            pts = [(k, medians[("dispatch", st, cfg, k)]) for k, _ in DESIGN["dispatch_kn"]
                   if ("dispatch", st, cfg, k) in medians]
            if len(pts) < 2:
                print(f"{st}\t{cfg}\t\t")
                continue
            mk = statistics.fmean(k for k, _ in pts)
            mv = statistics.fmean(v for _, v in pts)
            b = sum((k - mk) * (v - mv) for k, v in pts) / sum((k - mk) ** 2 for k, _ in pts)
            print(f"{st}\t{cfg}\t{mv - b * mk:.3f}\t{b:.4f}")


if __name__ == "__main__":
    main()
