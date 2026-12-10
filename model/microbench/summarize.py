#!/usr/bin/env python3
"""Calibration values from one run_calib.py results directory (prereg/drafts/R4-calib.md).

  python3 -I model/microbench/summarize.py results/<date>-<sha>-<hash> > <dir>/calibration.tsv

Validity per sample (an invalid sample is dropped and counted by reason):
  rc        the timed syscall or load reported no error
  cold      no page of the file was resident before the timed section
  cpu_max   the scope's cpu.max equals the registered value (b100, b14)
  fault     lmiss on mmap took exactly one major fault
  window    lmiss on pread left exactly one page of its 32-page window resident
  delivered dispatch and cfixed: every hinted page became resident within 2 s
  list_cold cfixed: no page of the page list was resident before the warmer ran
  warmed    cfixed: the warmer reported warmed_pages = n

Values per cell, over valid samples:
  L_miss      median t_ns of lmiss, in us, per (storage, config)
  L_hdr       median t_ns of lmiss_hdr (SQLite's 16-byte header pread), in us, per (storage, config)
  c_dispatch  median of t_ns / n, in us per call, per (storage, config, k); per page = / k
  fit         per (storage, config), least squares of the three per-call medians on k:
              per-call = a + b * k (a: fixed cost of a call, b: cost per page)
  c_fixed     per (warmer mode, config), least squares of the median parse_us + deliver_us at
              each list size N: send(N) = c_fixed + slope * N; c_fixed is the intercept
  95% CI      cluster bootstrap over rounds (rounds resampled with replacement, samples pooled,
              median), BOOT resamples. A cell meets the precision target when the half-width is
              at most 5% of the median; cells that miss it are reported as they are, with no
              added samples.
Mechanism columns (descriptive): resident pages in the 32-page window after an lmiss (pages
1-32 after an lmiss_hdr), the share of samples throttled during the timed section, per-call
time at each checkpoint j, the median scaling_cur_freq after the spin, before and after the
timed section, and the median idle time before the timed section.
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
    if r["quantity"] == "lmiss" and r["storage"] == "pread" and int(r["post_window"]) != 1:
        return "window"
    if r["quantity"] in ("dispatch", "cfixed") and int(r["delivered"]) != int(r["n"]) * int(r["k"]):
        return "delivered"
    if r["quantity"] == "cfixed" and int(r["list_resident"]) != 0:
        return "list_cold"
    if r["quantity"] == "cfixed" and int(r["w_warmed"]) != int(r["n"]):
        return "warmed"
    return None


def size(r):
    """The cell's size axis: k pages per hint for dispatch, list size N for cfixed, else 1."""
    return int(r["n"]) if r["quantity"] == "cfixed" else int(r["k"])


def value_us(r):
    t = int(r["t_ns"]) / 1000
    return t / int(r["n"]) if r["quantity"] == "dispatch" else t


def fit(pts):
    """Least squares v = a + b * x over [(x, v)]; (a, b)."""
    mx = statistics.fmean(x for x, _ in pts)
    mv = statistics.fmean(v for _, v in pts)
    b = sum((x - mx) * (v - mv) for x, v in pts) / sum((x - mx) ** 2 for x, _ in pts)
    return mv - b * mx, b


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
        key = (r["quantity"], r["storage"], r["config"], size(r))
        why = invalid_reason(r)
        if why:
            bad.setdefault(key, {}).setdefault(why, 0)
            bad[key][why] += 1
        else:
            cells.setdefault(key, []).append(r)

    print("quantity\tstorage\tconfig\tk or N\tvalid\tinvalid (reason:count)\tmedian us\tCI lo\tCI hi\t"
          "hw/median\tmeets 5%\tp10\tp90\tthrottled share\twindow resident median\t"
          "MHz after spin\tMHz before timed\tMHz after timed\tidle ms\tper-call us at checkpoints j")
    medians = {}
    for key in sorted(set(cells) | set(bad)):
        q, st, cfg, k = key
        rs = cells.get(key, [])
        inv = ";".join(f"{w}:{n}" for w, n in sorted(bad.get(key, {}).items())) or "0"
        if not rs:
            print(f"{q}\t{st}\t{cfg}\t{k}\t0\t{inv}" + "\t" * 14)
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
        win = statistics.median(int(r["post_window"]) for r in rs) if q in ("lmiss", "lmiss_hdr") else ""
        mhz = [statistics.median(int(r[c]) for r in rs) / 1000
               for c in ("freq_spin_khz", "freq_pre_khz", "freq_post_khz")]
        idle = statistics.median(float(r["idle_us"]) for r in rs) / 1000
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
              f"{'yes' if hw <= PRECISION else 'no'}\t{dec[0]:.3f}\t{dec[-1]:.3f}\t{thr:.2f}\t{win}\t"
              f"{mhz[0]:.0f}\t{mhz[1]:.0f}\t{mhz[2]:.0f}\t{idle:.1f}\t{cps}")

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
            a, b = fit(pts)
            print(f"{st}\t{cfg}\t{a:.3f}\t{b:.4f}")

    print()
    print("# c_fixed per (warmer mode, config): send us (parse + deliver) = c_fixed + slope * N over the cell medians")
    print("mode\tconfig\tc_fixed (us)\tslope (us per page)\tmedian parse_us at each N")
    for mode in DESIGN["cfixed_modes"]:
        for cfg in sorted(DESIGN["configs"]):
            keys = [("cfixed", mode, cfg, n) for n in DESIGN["cfixed_n"] if ("cfixed", mode, cfg, n) in medians]
            if len(keys) < 2:
                print(f"{mode}\t{cfg}\t\t\t")
                continue
            a, b = fit([(k[3], medians[k]) for k in keys])
            parse = " ".join(f"{k[3]}:{statistics.median(float(r['w_parse_us']) for r in cells[k]):.2f}" for k in keys)
            print(f"{mode}\t{cfg}\t{a:.3f}\t{b:.4f}\t{parse}")


if __name__ == "__main__":
    main()
