"""How many reps per (seed, arm) does R3 need for a target CI half-width? (prereg/drafts/R3.md)

Uses unified_v7's variance (10 reps per seed in the async arms) as a proxy: R = e2e_warm(arm) /
e2e_warm(baseline) - 1 at M = 1, the only M v7 measured. R3's cum(M) at larger M, the
overlap, hybrid and init arms, and CPU configuration b have no v7 data, so this is a design
estimate, to be replaced by the harness smoke run.

R3's CI is a percentile bootstrap over the 10 seeds of per-seed R, each from medians over r
reps. Reps shrink only the within-seed part, so the half-width is split in two:
  within(r)  per seed, the variance of R when r reps are drawn with replacement from v7's 10
             (RESAMPLES draws), averaged over seeds;
  between    the variance of the per-seed R that more reps cannot remove:
             var over seeds of v7's R (r = 10) - within(10), floored at 0;
  hw(r)      = 1.96 * sqrt(between + within(r)) / sqrt(10).
The check column runs the actual percentile bootstrap on v7's r = 10 values, to show how
close the normal approximation is. "floor" is hw at r -> infinity: no rep count goes below it.

Usage: python3 -I prereg/design/r3_rep_count.py > prereg/design/r3_rep_count.out
"""
import csv
import math
import random
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SEEDS = range(1, 11)
WORKLOADS = ("A", "B", "C")
ARMS = {"Skel per-page": ("2d", "async"), "Skel+10 per-page": ("2e_K10", "async"),
        "Dump per-page": ("2f_slru", "async"), "Dump chunked": ("2f_slru", "async_win")}
REPS = (3, 5, 10, 15, 20, 30, 40)
TARGETS = (0.10, 0.05, 0.03)
RESAMPLES = 400
BOOT = 4000
rng = random.Random(20261210)


def rows():
    out = {}
    for s in SEEDS:
        for r in csv.DictReader(open(ROOT / f"results/unified_v7/seed{s:02d}/main/raw.csv")):
            if r["warmup"] == "0":
                out.setdefault((s, r["workload"], r["strategy"], r["arm"]), []).append(float(r["e2e_warm_us"]))
    return out


def per_seed_r(a, b):
    return statistics.median(a) / statistics.median(b) - 1


def within_var(a, b, r):
    xs = [per_seed_r(rng.choices(a, k=r), rng.choices(b, k=r)) for _ in range(RESAMPLES)]
    return statistics.pvariance(xs)


def boot_hw(rs):
    means = sorted(statistics.fmean(rng.choices(rs, k=len(rs))) for _ in range(BOOT))
    return (means[int(0.975 * BOOT)] - means[int(0.025 * BOOT)]) / 2


def main():
    data = rows()
    n = len(SEEDS)
    print("# CI half-width of mean R over 10 seeds, by reps per seed (design estimate from unified_v7, M = 1)")
    print("workload\tarm\tmean_R\tcheck: bootstrap hw at r=10\tmodel hw at r=10\tfloor\t"
          + "\t".join(f"hw r={r}" for r in REPS) + "\t" + "\t".join(f"min r for hw<={t:g}" for t in TARGETS))
    need = {t: [] for t in TARGETS}
    for w in WORKLOADS:
        base = {s: data[s, w, "baseline", "baseline"] for s in SEEDS}
        for name, (stem, arm) in ARMS.items():
            a = {s: data[s, w, stem, arm] for s in SEEDS}
            rs = [per_seed_r(a[s], base[s]) for s in SEEDS]
            wv = {r: statistics.fmean(within_var(a[s], base[s], r) for s in SEEDS) for r in REPS}
            between = max(0.0, statistics.variance(rs) - wv[10])
            hw = {r: 1.96 * math.sqrt(between + wv[r]) / math.sqrt(n) for r in REPS}
            floor = 1.96 * math.sqrt(between) / math.sqrt(n)
            mins = []
            for t in TARGETS:
                ok = [r for r in REPS if hw[r] <= t]
                mins.append(str(ok[0]) if ok else f">{REPS[-1]}" + (" (floor above target)" if floor > t else ""))
                need[t].append(ok[0] if ok else None)
            print(f"{w}\t{name}\t{statistics.fmean(rs):+.3f}\t{boot_hw(rs):.3f}\t{hw[10]:.3f}\t{floor:.3f}\t"
                  + "\t".join(f"{hw[r]:.3f}" for r in REPS) + "\t" + "\t".join(mins))
    print()
    for t in TARGETS:
        v = need[t]
        worst = "unreachable in some cell" if None in v else str(max(v))
        print(f"# target hw <= {t:g}: reps needed in the worst cell = {worst}")


if __name__ == "__main__":
    main()
