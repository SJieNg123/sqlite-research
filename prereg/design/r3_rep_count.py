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

Second part, instances: which R3 decision cells the decision rule (|R| < 0.10) would leave
"undetermined" for a given number of workload instances n and reps r. Each R3 cell with a
point prediction (the four serial arms, against baseline and against Skel serial-perpage,
both settings at c_miss scale 1, every grid M) takes its effect and its between-instance
variance from r3_cumulative_model's per-seed R(M), and its within-seed variance from v7 at
M = 1 (no v7 data at M > 1 or for sqlite_default; within moves hw by <= 0.006 anyway). The
CI is mean +- 1.96 sqrt(between + within(r)) / sqrt(n), classified with R3's rule. A first
table compares the model's between-seed spread at M = 1 with v7's, the check on the proxy.
The model underestimates it in the Skel cells, so a second variant ("calibrated") multiplies
the model's between at every M by v7/model at M = 1 for that (workload, reference, arm), when
that ratio is above 1; it never shrinks the model's spread.
Overlap, hybrid and lead-time arms have no point prediction and are not counted.

Usage: python3 -I prereg/design/r3_rep_count.py > prereg/design/r3_rep_count.out
"""
import csv
import importlib.util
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
    print()
    instances(data)


MARGIN = 0.10
DESIGNS = ((10, 10), (20, 5))
SERIAL_ARMS = {"Skel serial-perpage": "Skel per-page", "Skel+10 serial-perpage": "Skel+10 per-page",
               "Dump serial-perpage": "Dump per-page", "Dump serial-chunked": "Dump chunked"}
REFS = {"baseline": ("baseline", "baseline"), "Skel serial-perpage": ARMS["Skel per-page"]}


def cumulative_model():
    path = Path(__file__).with_name("r3_cumulative_model.py")
    spec = importlib.util.spec_from_file_location("r3_cumulative_model", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def classify_ci(lo, hi):
    if hi < -MARGIN:
        return "decrease"
    if lo > MARGIN:
        return "increase"
    if -MARGIN < lo and hi < MARGIN:
        return "within margin"
    return "undetermined"


def instances(data):
    model = cumulative_model()
    curves = model.build_curves()[0]
    reps = sorted({r for _, r in DESIGNS} | {10})
    within, v7_between = {}, {}
    for w in model.WORKLOADS:
        for ref, ref_key in REFS.items():
            b = {s: data[s, w, *ref_key] for s in SEEDS}
            for arm, v7_arm in SERIAL_ARMS.items():
                if arm == ref:
                    continue
                a = {s: data[s, w, *ARMS[v7_arm]] for s in SEEDS}
                wv = {r: statistics.fmean(within_var(a[s], b[s], r) for s in SEEDS) for r in reps}
                within[w, ref, arm] = wv
                v7_between[w, ref, arm] = max(0.0, statistics.variance([per_seed_r(a[s], b[s]) for s in SEEDS]) - wv[10])

    cells = []
    for setting in model.SETTINGS:
        for (w, ref, arm), wv in within.items():
            for m in model.GRID:
                rs = [curves[w, s, setting, 1.0][arm][m - 1] / curves[w, s, setting, 1.0][ref][m - 1] - 1 for s in SEEDS]
                cells.append((setting, w, ref, arm, m, statistics.fmean(rs), statistics.variance(rs), wv))
    model_m1 = {(c[1], c[2], c[3]): c[6] for c in cells if c[0] == "harness" and c[4] == 1}
    inflate = {k: max(1.0, v7_between[k] / v) if v > 0 else 1.0 for k, v in model_m1.items()}
    variants = {"model": lambda c: c[6], "calibrated": lambda c: c[6] * inflate[c[1], c[2], c[3]]}

    print("# proxy check, harness, M = 1: between-seed sd of R, model (per-seed R from r3_cumulative_model) vs v7 (measured)")
    print("workload\treference\tarm\tmodel mean R\tv7 mean R\tmodel sd\tv7 between sd")
    for setting, w, ref, arm, m, mean, between, wv in cells:
        if setting == "harness" and m == 1:
            v7_mean = statistics.fmean(per_seed_r(data[s, w, *ARMS[SERIAL_ARMS[arm]]], data[s, w, *REFS[ref]]) for s in SEEDS)
            print(f"{w}\t{ref}\t{arm}\t{mean:+.3f}\t{v7_mean:+.3f}\t{math.sqrt(between):.3f}\t{math.sqrt(v7_between[w, ref, arm]):.3f}")

    hw = lambda c, var, n, r: 1.96 * math.sqrt(variants[var](c) + c[7][r]) / math.sqrt(n)
    cls = {(v, d): [classify_ci(c[5] - hw(c, v, *d), c[5] + hw(c, v, *d)) for c in cells]
           for v in variants for d in DESIGNS}
    print()
    print("# R3 cells left 'undetermined' by the decision rule, by between-seed variant and design (n instances, r reps)")
    print("setting\tcells\t" + "\t".join(f"{v}: n={n} r={r}" for v in variants for n, r in DESIGNS))
    for setting in model.SETTINGS:
        idx = [i for i, c in enumerate(cells) if c[0] == setting]
        print(f"{setting}\t{len(idx)}\t" + "\t".join(str(sum(cls[k][i] == "undetermined" for i in idx)) for k in cls))
    print(f"total\t{len(cells)}\t" + "\t".join(str(cls[k].count("undetermined")) for k in cls))
    print("# counts are per CPU configuration: the model has no CPU configuration, so a, b100 and b14 get the same counts")

    print()
    d0, d1 = DESIGNS
    print(f"# cells undetermined at n={d0[0]} r={d0[1]} under either variant: mean R, then per variant hw at both designs and the class at n={d1[0]} r={d1[1]}")
    print("setting\tworkload\treference\tarm\tM\tmean R\t" + "\t".join(
        f"{v}: hw n={d0[0]} r={d0[1]}\t{v}: hw n={d1[0]} r={d1[1]}\t{v}: class n={d1[0]} r={d1[1]}" for v in variants))
    for i, c in enumerate(cells):
        if any(cls[v, d0][i] == "undetermined" for v in variants):
            print(f"{c[0]}\t{c[1]}\t{c[2]}\t{c[3]}\t{c[4]}\t{c[5]:+.3f}\t" + "\t".join(
                f"{hw(c, v, *d0):.3f}\t{hw(c, v, *d1):.3f}\t{cls[v, d1][i]}" for v in variants))

if __name__ == "__main__":
    main()
