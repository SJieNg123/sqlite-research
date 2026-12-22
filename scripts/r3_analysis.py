#!/usr/bin/env python3
"""R3's registered analysis: verdicts, swap points and the comparison with the predictions.

Written to prereg/drafts/R3.md as of 4eabb69 (R3 is a draft until it is registered as prereg/R3.md;
check this file against the registered text before the first real run). Sections followed:
指標, 判定規則, and the validity rules of 樣本、執行與有效性 as scripts/run_r3.py records them.

Input: the manifest's `r3` directory, one scripts/run_r3.py output directory per seed (seedNN/, the
final batch's view) or a single one. With no `r3` entry nothing is read or written and the exit
code is 0. The grid comes from config/r3_dispatch.json, and every output directory must carry a
byte-identical copy of it. Every scheduled run must have a completed attempt; a run counts when its
last completed attempt has rc 0 and valid 1. Warmup reps are never read.

  cum(M)    t_end of the M-th query in timeline.csv, from t0, in microseconds
  R(M)      per (setting, CPU configuration, workload, arm, ref): each instance's median over its
            valid reps of cum_arm(M) and of cum_ref(M), their ratio minus 1, the mean over
            instances. ref is baseline or `Skel serial-perpage`.
  CI        95% percentile bootstrap over instances, 10,000 resamples (tools/stats_uncertainty.py's
            bootstrap_ci: random.Random(42), the same draws for every cell)
  verdict   lower: CI upper < -0.10; higher: CI lower > +0.10; equivalent: CI inside (-0.10, +0.10);
            undetermined otherwise. On the grid M of m_grid.
  M*        the smallest grid M such that it and every larger grid M are `lower`; else ">100"
  predicted predictions/heldout.json (workstation records): dT, a point or an interval, converted
            with R_pred(P vs Q, M) = (dT(Q, M) - dT(P, M)) / T~_Q(M), dT(baseline) = 0, T~_Q(M) the
            measured cum_Q(M): the median over instances of each instance's rep median. Both ends
            of an interval are converted; R_pred < -0.10 lower, > +0.10 higher, |R_pred| < 0.10
            equivalent; ends in different classes give "undetermined (model)".
  agreement match, mismatch, undetermined (the measured verdict is), or no prediction

Choices the draft leaves open, made here: an instance without a valid rep of the arm or the ref is
left out of that pair and n_instances says so; a pair with fewer than two instances has no verdict;
T~_Q is the median over instances as above; an R_pred of exactly +-0.10 is in no class.
Not written here (the draft calls them descriptive): the mechanism checks, the throttling
counts of configuration b, the b against u_w200 difference, and the swap-point figure.

Output: <r3 directory>/analysis/{verdicts,swap_points,void_rates,curves}.tsv and
paper/tables/r3_macros.tex. curves.tsv holds the point estimate of R for every M from 1 to
timeline_ops. void_rates.tsv has the void runs per cell with their reasons and the median actual lead.

Usage: python3 -I scripts/r3_analysis.py
"""
import csv
import json
import os
import random
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "paper/tables/r3_macros.tex"
sys.path.insert(0, str(ROOT / "tools"))
import results_manifest  # noqa: E402

MARGIN = 0.10
REFS = ("baseline", "Skel serial-perpage")
BOOT_N, BOOT_SEED, ALPHA = 10000, 42, 0.05
SETTING_NAME = {"harness": "Harness", "sqlite_default": "Default"}
CONFIG_NAME = {"a": "A", "b100": "BHundred", "b14": "BFourteen", "u_w200": "UWait"}
WORKLOAD_NAME = {"A": "Zipf", "B": "Uniform", "C": "Tail"}
ARM_NAME = {"baseline": "Baseline", "Skel serial-perpage": "SkelPerPage", "Skel+10 serial-perpage": "SkelTenPerPage",
            "Dump serial-perpage": "DumpPerPage", "Dump serial-chunked": "DumpChunked", "Dump hybrid": "DumpHybrid"}
LEAD_NAME = {0: "Zero", 40: "Forty", 200: "TwoHundred", 2000: "TwoThousand", 5000: "FiveThousand"}
REF_NAME = {"baseline": "Baseline", "Skel serial-perpage": "Skel"}


class Stop(Exception):
    pass


def expand_arms(cfg):
    """Arm names as scripts/run_r3.py expands them, with each one's macro name."""
    out = {}
    for a in cfg["arms"]:
        lead = a.get("bg_lead_us", 0)
        if isinstance(lead, str):
            for L in cfg[lead]:
                out[f"{a['name']} L={L}us"] = a["name"].replace(" lead", "Lead") + LEAD_NAME[L]
        else:
            out[a["name"]] = ARM_NAME[a["name"]]
    return out


# ------------------------------------------------------------------------------- reading
def outdirs(res):
    res = Path(res)
    dirs = sorted(p for p in res.glob("seed[0-9][0-9]") if (p / "index.tsv").exists()) or ([res] if (res / "index.tsv").exists() else [])
    if not dirs:
        raise Stop(f"{res} holds no run_r3.py output (no index.tsv)")
    return dirs


def read_runs(res, cfg, config_bytes):
    """{(setting, config, workload, arm, seed, rep): the last completed attempt's index row, with
    its attempt directory under "dir"}, for every scheduled measured run."""
    last = {}
    for d in outdirs(res):
        if (d / "r3_dispatch.json").read_bytes() != config_bytes:
            raise Stop(f"{d}/r3_dispatch.json is not config/r3_dispatch.json; the runs were made with another configuration")
        with open(d / "index.tsv", newline="") as f:
            for row in csv.DictReader(f, delimiter="\t"):
                if row["warmup"] == "1":
                    continue
                key = (row["setting"], row["config"], row["w"], row["arm"], int(row["seed"]), int(row["rep"]))
                last[key] = dict(row, dir=d / "runs" / row["run"] / f"attempt-{row['attempt']}")
    arms = expand_arms(cfg)
    want = {(st, c, w, a, s, rep) for st in cfg["settings"] for c in cfg["cpu_configs"] for w in cfg["workloads"]
            for a in arms for s in cfg["seeds"] for rep in range(cfg["warmup_reps"], cfg["warmup_reps"] + cfg["reps"])}
    if set(last) != want:
        missing, extra = sorted(want - set(last)), sorted(set(last) - want)
        raise Stop(f"{res}: {len(missing)} scheduled run(s) have no completed attempt and {len(extra)} run(s) are outside "
                   f"the configured grid, e.g. {(missing or extra)[0]}")
    return last


def is_valid(row):
    return row["rc"] == "0" and row["valid"] == "1"


def cum_us(attempt, ops):
    """[cum(1), ..., cum(ops)] in microseconds."""
    with open(attempt / "timeline.csv", newline="") as f:
        t = [int(r["t_end_ns"]) / 1000 for r in csv.DictReader(f)]
    if len(t) < ops:
        raise Stop(f"{attempt}/timeline.csv has {len(t)} rows, fewer than {ops}, in a run recorded as valid")
    return t[:ops]


def instance_medians(runs, ops):
    """{(setting, config, workload, arm): {seed: [median over valid reps of cum(M), M = 1..ops]}}."""
    reps = defaultdict(lambda: defaultdict(list))
    for (st, c, w, a, seed, _rep), row in runs.items():
        if is_valid(row):
            reps[(st, c, w, a)][seed].append(cum_us(row["dir"], ops))
    return {cell: {seed: [statistics.median(col) for col in zip(*rs)] for seed, rs in seeds.items()} for cell, seeds in reps.items()}


# ------------------------------------------------------------------------------- statistics
_draws = {}


def bootstrap_ci(values):
    """tools/stats_uncertainty.py bootstrap_ci, with its draws kept per sample size."""
    k = len(values)
    if k not in _draws:
        rng = random.Random(BOOT_SEED)
        _draws[k] = [[rng.randrange(k) for _ in range(k)] for _ in range(BOOT_N)]
    means = sorted(sum(values[i] for i in idx) / k for idx in _draws[k])
    return means[int((ALPHA / 2) * BOOT_N)], means[int((1 - ALPHA / 2) * BOOT_N)]


def verdict(lo, hi):
    if hi < -MARGIN:
        return "lower"
    if lo > MARGIN:
        return "higher"
    if -MARGIN < lo and hi < MARGIN:
        return "equivalent"
    return "undetermined"


def ratios(med, cell, arm, ref, m):
    """[R of each instance that has both the arm and the ref], in seed order."""
    a, r = med.get(cell + (arm,), {}), med.get(cell + (ref,), {})
    return [a[s][m - 1] / r[s][m - 1] - 1 for s in sorted(set(a) & set(r))]


def swap_point(verdicts, grid):
    """The smallest grid M from which every grid M is `lower`, or ">100"."""
    star = None
    for m in sorted(grid, reverse=True):
        if verdicts[m] != "lower":
            break
        star = m
    return str(star) if star is not None else ">100"


# ------------------------------------------------------------------------------- predictions
def load_predictions(path):
    """{(setting, config, workload, arm, M): (dT low, dT high)} of the workstation records."""
    try:
        records = json.loads(Path(path).read_text())["records"]
    except FileNotFoundError:
        raise Stop(f"{path} is missing: R3 is judged against the committed predictions (branch r4-predictions)") from None
    out = {}
    for r in records:
        if r["platform"] != "workstation":
            continue
        if r["dT_point"] is not None:
            dt = (r["dT_point"], r["dT_point"])
        elif r["dT_interval"] is not None:
            dt = tuple(r["dT_interval"])
        else:
            continue
        out[(r["setting"], r["cpu_config"], r["workload"], r["plan"]["name"].replace(" lead@", " lead L="), r["M"])] = dt
    return out


def predicted(pred, med, cell, arm, ref, m):
    """(R_pred low, R_pred high, class), or (None, None, "no prediction")."""
    p = pred.get(cell + (arm, m))
    q = (0.0, 0.0) if ref == "baseline" else pred.get(cell + (ref, m))
    ref_cum = [seed[m - 1] for seed in med.get(cell + (ref,), {}).values()]
    if p is None or q is None or not ref_cum:
        return None, None, "no prediction"
    t = statistics.median(ref_cum)
    lo, hi = (q[0] - p[1]) / t, (q[1] - p[0]) / t
    classes = {"lower" if r < -MARGIN else "higher" if r > MARGIN else "equivalent" if abs(r) < MARGIN else "edge" for r in (lo, hi)}
    cls = classes.pop() if len(classes) == 1 else "undetermined (model)"
    return lo, hi, "undetermined (model)" if cls == "edge" else cls


def agreement(measured, pred_class):
    if pred_class in ("no prediction", "undetermined (model)"):
        return pred_class
    if measured in ("undetermined", "no verdict"):
        return "undetermined"
    return "match" if measured == pred_class else "mismatch"


# ------------------------------------------------------------------------------- the analysis
def analyse(res, root):
    config_bytes = (Path(root) / "config/r3_dispatch.json").read_bytes()
    cfg = json.loads(config_bytes)
    arms, grid, ops = expand_arms(cfg), cfg["m_grid"], cfg["timeline_ops"]
    runs = read_runs(res, cfg, config_bytes)
    med = instance_medians(runs, ops)
    pred = load_predictions(Path(root) / "predictions/heldout.json")
    rows, swaps, curves = [], [], []
    for st in cfg["settings"]:
        for c in cfg["cpu_configs"]:
            for w in cfg["workloads"]:
                cell = (st, c, w)
                for ref in REFS:
                    for arm in arms:
                        if arm in ("baseline", ref):
                            continue
                        by_m = {}
                        for m in grid:
                            rs = ratios(med, cell, arm, ref, m)
                            if len(rs) < 2:
                                mean, lo, hi, v = (sum(rs) / len(rs) if rs else None), None, None, "no verdict"
                            else:
                                mean, (lo, hi) = sum(rs) / len(rs), bootstrap_ci(rs)
                                v = verdict(lo, hi)
                            plo, phi, pcls = predicted(pred, med, cell, arm, ref, m)
                            by_m[m] = v
                            rows.append((st, c, w, arm, ref, m, len(rs), mean, lo, hi, v, plo, phi, pcls, agreement(v, pcls)))
                        swaps.append((st, c, w, arm, ref, swap_point(by_m, grid)))
                        for m in range(1, ops + 1):
                            rs = ratios(med, cell, arm, ref, m)
                            curves.append((st, c, w, arm, ref, m, len(rs), sum(rs) / len(rs) if rs else None))
    voids = []
    for st in cfg["settings"]:
        for c in cfg["cpu_configs"]:
            for w in cfg["workloads"]:
                for arm in arms:
                    mine = [row for (s2, c2, w2, a2, _s, _r), row in sorted(runs.items()) if (s2, c2, w2, a2) == (st, c, w, arm)]
                    bad = [row for row in mine if not is_valid(row)]
                    why = Counter(r for row in bad for r in ((row["void_reasons"] or "rc").split(",")))
                    leads = [float(row["lead_actual_us"]) for row in mine if is_valid(row) and row["lead_actual_us"] not in ("", None)]
                    voids.append((st, c, w, arm, len(mine), len(bad), ";".join(f"{k}={n}" for k, n in sorted(why.items())),
                                  statistics.median(leads) if leads else None))
    return cfg, arms, rows, swaps, curves, voids


def fmt(x):
    return "" if x is None else f"{x:.6f}" if isinstance(x, float) else str(x)


def write_tsv(path, header, rows):
    with open(path, "w") as f:
        f.write("\t".join(header) + "\n")
        f.writelines("\t".join(fmt(x) for x in row) + "\n" for row in rows)


def macros(arms, rows, swaps, voids):
    runs, void = sum(v[4] for v in voids), sum(v[5] for v in voids)
    out = {"RThreeRuns": f"{runs:,}".replace(",", "{,}"), "RThreeVoidRuns": f"{void:,}".replace(",", "{,}"),
           "RThreeVoidPct": f"{100 * void / runs:.1f}"}
    for k, name in (("lower", "Lower"), ("higher", "Higher"), ("equivalent", "Equivalent"), ("undetermined", "Undetermined"), ("no verdict", "NoVerdict")):
        out[f"RThreeVerdict{name}"] = str(sum(r[10] == k for r in rows))
    for k, name in (("match", "Match"), ("mismatch", "Mismatch"), ("undetermined", "Undetermined"),
                    ("undetermined (model)", "ModelUndetermined"), ("no prediction", "None")):
        out[f"RThreePred{name}"] = str(sum(r[14] == k for r in rows))
    for st, c, w, arm, ref, star in swaps:
        name = f"RThreeSwap{SETTING_NAME[st]}{CONFIG_NAME[c]}{WORKLOAD_NAME[w]}{arms[arm]}Vs{REF_NAME[ref]}"
        out[name] = "$>$100" if star == ">100" else star
    return out


def main(root=None, out=None):
    root = Path(root or ROOT)
    if "r3" not in results_manifest.load(root):
        print("r3_analysis.py: the manifest has no `r3` entry (the final batch has not run); nothing read, nothing written")
        return 0
    res = results_manifest.dir("r3", root)
    try:
        cfg, arms, rows, swaps, curves, voids = analyse(res, root)
    except Stop as e:
        sys.exit(f"r3_analysis.py: {e}")
    cell = ("setting", "cpu_config", "workload", "arm")
    os.makedirs(res / "analysis", exist_ok=True)
    write_tsv(res / "analysis/verdicts.tsv", cell + ("ref", "M", "n_instances", "R_mean", "ci_low", "ci_high", "verdict",
                                                     "R_pred_low", "R_pred_high", "predicted", "agreement"), rows)
    write_tsv(res / "analysis/swap_points.tsv", cell + ("ref", "M_star"), swaps)
    write_tsv(res / "analysis/curves.tsv", cell + ("ref", "M", "n_instances", "R_mean"), curves)
    write_tsv(res / "analysis/void_rates.tsv", cell + ("runs", "void", "void_reasons", "lead_actual_us_median"), voids)
    lines = [f"% Generated by scripts/r3_analysis.py from {res.relative_to(root / 'results').as_posix()} "
             f"({len(cfg['seeds'])} instances, {cfg['reps']} reps). Do not edit."]
    lines += [f"\\newcommand{{\\{k}}}{{{v}}}" for k, v in sorted(macros(arms, rows, swaps, voids).items())]
    Path(out or OUT).write_text("\n".join(lines) + "\n")
    print(f"r3_analysis.py: {len(rows)} verdicts, {len(swaps)} swap points; {res / 'analysis'} and {out or OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
