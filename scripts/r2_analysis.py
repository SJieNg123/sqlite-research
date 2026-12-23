#!/usr/bin/env python3
"""R2a and R2b's registered analysis (prereg/R2a.md, prereg/R2b.md): verdicts, void rates, the pairs
an interruption split, the H-sync mechanism check, the block-count conversion, the registered
direction predictions and the descriptive secondary outputs.

  python3 -I scripts/r2_analysis.py RESULTS_DIR [--bundle BUNDLE.json]

RESULTS_DIR holds the batch as deployment/lambda/r2/RUNBOOK-r2.md copies it back: schedule.json
(driver.py schedule) and r2.jsonl (driver.py run). BUNDLE.json is the bundle the functions ran
(unzip -p r2.zip bundle.json); by default deployment/lambda/r2/make_bundle.py builds it from HEAD,
and either way its sha256 must equal every record's bundle_sha256. Output: RESULTS_DIR/analysis/.

Followed, rule by rule (R2a unless named):
  pairs     a pair is the two points of one pair_id (driver.py schedule): its baseline point and
            its arm point. Storage package is R2a, tmp is R2b; memory is the function's.
  validity  a point is valid when driver.py's row says valid (measured_valid, REPORT Init
            Duration, no retry). An invalid point voids its whole pair. A scheduled point with
            no row is void ("not run"); void points are not rerun (样本、執行與有效性).
  R(M)      (T_M(arm) - T_M(baseline)) / T_M(baseline), T_M = the record's t_end_us[M-1], M in
            {1, 10, 100} (指標).
  aggregate per instance (seed) the median of its valid pairs' R (3 reps); the mean over instances,
            equal weight (指標).
  CI        95% percentile bootstrap over instances, 10,000 resamples, random.Random(20261221)
            fresh for every cell, lo = the 250th and hi = the 9,750th sorted mean (the repository's
            tools/stats_uncertainty.py convention, with R2's seed).
  verdict   per (storage, workload, arm, memory, pragma, M): lower CI hi < -0.10, higher CI lo >
            +0.10, equivalent CI inside (-0.10, +0.10), undetermined otherwise; each L of a lead
            arm is an arm (判定規則).
  void rate per (storage, arm): void pairs / scheduled pairs. Above 20% the arm gives no verdict, only
            a description (样本、執行與有效性).
  R2b init  R2b at a memory size is void when the copy to /tmp exceeded the init limit (R2b,
            額外的有效性條件): more than 20% of that memory's /tmp points without Init Duration.
  split     pairs whose two points' utc_start are more than SPLIT_GAP_S apart are counted as split
            by an interruption, and listed (样本、執行與有效性). They are used as any pair.
  H-sync    package, M = 1, per (memory, pragma): c_q = median over valid baseline points of
            query_step_us[0] / the baseline first query's cold blocks; c_d = median over valid
            Skel, Skel+10, Dump-N and Dump serial-perpage points of fg_deliver_us / the plan's cold
            delivery blocks; seeds with 0 blocks are left out; c_d / c_q >= 0.5 holds, <= 0.1 does
            not hold, otherwise undetermined (預測, 機制假設 H-sync). The block counts are
            prereg/design/r2_block_model.py's, per seed, at 128 KB, from BUNDLE.json.
  blocks    package: per cell the median over valid pairs of request_read_bytes(arm) -
            request_read_bytes(baseline), divided by the largest and by the smallest compressed
            block fsdiag measured (the first_read_bytes of its /var/task probes above 4 KiB) for
            the range of extra blocks decompressed; next to the model's median
            total(arm) - total(baseline) for the serial-perpage arms (指標, 機制檢查).
  predicted R2a: prereg/design/r2_block_model.out's "registered" rows for the four serial-perpage
            arms at M = 1, every memory and pragma (increase -> higher, within margin ->
            equivalent). R2b: A and B, Skel and Skel+10 serial-perpage lower, Dump serial-perpage
            higher, M = 1, every memory and pragma. Agreement: match, mismatch, undetermined (the
            measured verdict), not judged (void rate), or no prediction.
  #4        predictions/heldout.json's Lambda dT (point or interval, us) next to each non-lead cell,
            not judged here (#4's own prereg judges it). Lead arms are named by L in ms here and by
            a multiple of t_deliver there, so they are not paired.
  secondary per cell, descriptive: median client_rtt_us and REPORT Duration differences, the median
            T_M difference as a share of the baseline median client_rtt_us; Init Duration (median,
            min, max) per point label; lead arms' median lead_actual_us next to L; c_init's three
            parts (bundle_read_us, bundle_parse_us, hint_build_us) as medians.

Choices the registrations leave open, made here and registered in prereg/R2R3-analysis.md:
  - an instance with no valid pair in a cell is left out and n_instances says so; a cell with fewer
    than MIN_INSTANCES (8) instances gives no verdict, as in R3 and R5.
  - SPLIT_GAP_S = 120: one point's update, waiter, init (at most 10 s, lead included) and invoke
    take well under that, so a longer gap means the driver stopped in between.
  - R2b's init limit counts as exceeded at a memory size when more than INIT_VOID_MAX (20%) of that
    memory's scheduled /tmp points have a row without REPORT's Init Duration (on-demand init over
    10 s is not reported as Init Duration). Below that, such a point voids only itself and its pair,
    by the validity rule.
"""
import argparse
import hashlib
import json
import random
import re
import statistics
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARGIN = 0.10
M_GRID = (1, 10, 100)
BOOT_N, BOOT_SEED, ALPHA = 10000, 20261221, 0.05
VOID_RATE_MAX = 0.20
MIN_INSTANCES = 8
INIT_VOID_MAX = 0.20
SPLIT_GAP_S = 120
HSYNC_HOLDS, HSYNC_FAILS = 0.5, 0.1
SERIAL = {"Skel serial-perpage": "Skel", "Skel+10 serial-perpage": "Skel+10", "Dump-N serial-perpage": "Dump-N",
          "Dump serial-perpage": "Dump"}
BLOCK_MODEL_OUT = ROOT / "prereg/design/r2_block_model.out"
FSDIAG = [ROOT / f"results/20261207-ccf5b168b104-56693e0f7336/fsdiag_m{m}.json" for m in (128, 256)]
R2B_PREDICTED = {("A", "Skel serial-perpage"): "lower", ("A", "Skel+10 serial-perpage"): "lower",
                 ("A", "Dump serial-perpage"): "higher", ("B", "Skel serial-perpage"): "lower",
                 ("B", "Skel+10 serial-perpage"): "lower", ("B", "Dump serial-perpage"): "higher"}
MODEL_CLASS = {"increase": "higher", "decrease": "lower", "within margin": "equivalent"}


class Stop(Exception):
    pass


# ------------------------------------------------------------------------------ reading
def memory(function):
    return int(re.search(r"-m(\d+)$", function).group(1))


def read_rows(res):
    sched = json.loads((res / "schedule.json").read_text())
    rows = {}
    with open(res / "r2.jsonl") as f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            r = json.loads(line)
            pid = r["point"]["point_id"]
            if pid in rows:
                raise Stop(f"r2.jsonl line {n}: point {pid} appears twice")
            rows[pid] = r
    want = {e["point"]["point_id"] for e in sched["points"]}
    extra = set(rows) - want
    if extra:
        raise Stop(f"{len(extra)} row(s) of r2.jsonl are not in schedule.json, e.g. {sorted(extra)[0]}")
    codes = {r.get("code_sha256") for r in rows.values()}
    if len(codes) > 1:
        raise Stop(f"the rows ran {len(codes)} code builds: {sorted(map(str, codes))}")
    return sched, rows


def point_void_reasons(row):
    if row is None:
        return ["not run"]
    if row.get("valid"):
        return []
    rec = row.get("record")
    out = []
    if not isinstance(rec, dict):
        out.append("no record")
    elif not rec.get("measured_valid"):
        out.append("measured_valid false" + (f" ({rec['error']})" if rec.get("error") else ""))
    if "init_duration" not in row:
        out.append("no Init Duration")
    if row.get("retry_attempts", 0):
        out.append("retried")
    return out or ["invalid"]


def pairs(sched, rows):
    """[{pair_id, storage, function, memory, workload, seed, arm, pragma, rep, base, arm_row, void}]"""
    by_pair = defaultdict(list)
    for e in sched["points"]:
        by_pair[e["pair_id"]].append(e)
    out = []
    for pid, es in by_pair.items():
        if len(es) != 2:
            raise Stop(f"pair {pid} has {len(es)} scheduled points")
        base = next(e for e in es if e["point"]["label"] == "baseline")
        arm = next(e for e in es if e["point"]["label"] != "baseline")
        rb, ra = rows.get(base["point"]["point_id"]), rows.get(arm["point"]["point_id"])
        p = arm["point"]
        out.append({"pair_id": pid, "storage": p["storage"], "function": arm["function"], "memory": memory(arm["function"]),
                    "workload": p["workload"], "seed": int(p["seed"]), "arm": p["label"], "pragma": p["pragmas"],
                    "rep": int(pid.rsplit("|", 1)[1]), "base": rb, "arm_row": ra,
                    "void": point_void_reasons(rb) + point_void_reasons(ra)})
    return out


def check_bundle(rows, bundle_bytes):
    sha = hashlib.sha256(bundle_bytes).hexdigest()
    seen = {r["record"].get("bundle_sha256") for r in rows.values() if isinstance(r.get("record"), dict)} - {None}
    if seen and seen != {sha}:
        raise Stop(f"the records name bundle(s) {sorted(seen)}, not {sha}")
    return sha


# ------------------------------------------------------------------------------ statistics
def bootstrap_ci(values):
    k = len(values)
    rng = random.Random(BOOT_SEED)
    means = sorted(sum(values[rng.randrange(k)] for _ in range(k)) / k for _ in range(BOOT_N))
    return means[int((ALPHA / 2) * BOOT_N)], means[int((1 - ALPHA / 2) * BOOT_N)]


def verdict(lo, hi):
    if hi < -MARGIN:
        return "lower"
    if lo > MARGIN:
        return "higher"
    if -MARGIN < lo and hi < MARGIN:
        return "equivalent"
    return "undetermined"


def T(row, m):
    return row["record"]["t_end_us"][m - 1]


def R(p, m):
    return (T(p["arm_row"], m) - T(p["base"], m)) / T(p["base"], m)


def cell_key(p):
    return (p["storage"], p["workload"], p["arm"], p["memory"], p["pragma"])


def cells(prs):
    out = defaultdict(list)
    for p in prs:
        out[cell_key(p)].append(p)
    return out


def instance_values(ps, f):
    """[median over the instance's valid pairs of f(pair)] in seed order."""
    by_seed = defaultdict(list)
    for p in ps:
        if not p["void"]:
            by_seed[p["seed"]].append(f(p))
    return [statistics.median(v) for _s, v in sorted(by_seed.items())]


# ------------------------------------------------------------------------------ the rules
def void_rates(prs):
    """{(storage, arm): (scheduled, void, Counter of reasons)}."""
    out = defaultdict(lambda: [0, 0, Counter()])
    for p in prs:
        x = out[(p["storage"], p["arm"])]
        x[0] += 1
        if p["void"]:
            x[1] += 1
            x[2].update(set(p["void"]))
    return {k: tuple(v) for k, v in out.items()}


def r2b_init_limit(rows, sched):
    """{memory: (scheduled /tmp points, those whose row lacks Init Duration, void)}: R2b at a memory
    size is void when the share is above INIT_VOID_MAX."""
    n, missing = Counter(), Counter()
    for e in sched["points"]:
        if e["point"]["storage"] != "tmp":
            continue
        m = memory(e["function"])
        n[m] += 1
        r = rows.get(e["point"]["point_id"])
        if r is not None and "init_duration" not in r:
            missing[m] += 1
    return {m: (n[m], missing[m], missing[m] / n[m] > INIT_VOID_MAX) for m in sorted(n)}


def split_pairs(prs):
    out = []
    for p in prs:
        if p["base"] is None or p["arm_row"] is None:
            continue
        t = sorted(_utc(r["utc_start"]) for r in (p["base"], p["arm_row"]))
        if t[1] - t[0] > SPLIT_GAP_S:
            out.append((p["pair_id"], t[1] - t[0]))
    return out


def _utc(s):
    import calendar
    import time
    return calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ"))


def judge(prs, sched, rows):
    rates = void_rates(prs)
    init_limit = r2b_init_limit(rows, sched)
    out = []
    for key, ps in sorted(cells(prs).items()):
        storage, w, arm, mem, prag = key
        sched_n, void_n, _why = rates[(storage, arm)]
        blocked = ("void rate" if void_n / sched_n > VOID_RATE_MAX else
                   "R2b init limit" if storage == "tmp" and init_limit[mem][2] else None)
        for m in M_GRID:
            vals = instance_values(ps, lambda p, m=m: R(p, m))
            mean = statistics.fmean(vals) if vals else None
            if blocked:
                lo = hi = None
                v = f"not judged ({blocked})"
            elif len(vals) < MIN_INSTANCES:
                lo = hi = None
                v = "no verdict"
            else:
                lo, hi = bootstrap_ci(vals)
                v = verdict(lo, hi)
            out.append({"storage": storage, "workload": w, "arm": arm, "memory": mem, "pragma": prag, "M": m,
                        "n_instances": len(vals), "R_mean": mean, "ci_low": lo, "ci_high": hi, "verdict": v})
    return out


def registered_predictions(model_out=BLOCK_MODEL_OUT):
    """{("package"|"tmp", workload, arm): class} at M = 1, every memory and pragma."""
    out = {}
    for line in model_out.read_text().splitlines():
        f = line.split("\t")
        if f[0] == "registered":
            arm = next(a for a, s in SERIAL.items() if s == f[3])
            if f[5] in MODEL_CLASS:
                out[("package", f[2], arm)] = MODEL_CLASS[f[5]]
    out.update({("tmp", w, a): c for (w, a), c in R2B_PREDICTED.items()})
    return out


def agreement(row, pred):
    p = pred.get((row["storage"], row["workload"], row["arm"])) if row["M"] == 1 else None
    if p is None:
        return None, "no prediction"
    v = row["verdict"]
    if v.startswith("not judged"):
        return p, "not judged"
    if v in ("undetermined", "no verdict"):
        return p, "undetermined"
    return p, "match" if v == p else "mismatch"


# ------------------------------------------------------------------------------ the mechanism checks
def model_blocks(bundle, db=None):
    """{(workload, seed, label): (delivery blocks, first-query blocks)} at 128 KB, per seed, with
    prereg/design/r2_block_model.py's own functions."""
    sys.path.insert(0, str(ROOT / "prereg/design"))
    import r2_block_model as BM
    shift = BM.BLOCK_SHIFTS[BM.MEASURED]
    out = {}
    with open(db or BM.DB, "rb") as f:
        for w in ("A", "B", "C"):
            for s in map(str, range(1, 11)):
                pages = BM.path(f, bundle["first_query"][w][s]["key"])
                cached = BM.blocks([0], shift)
                for label in bundle["labels"]:
                    plan = [] if label == "baseline" else bundle["plans"][w][s][label]["offsets"]
                    deliver = BM.blocks(plan, shift) - cached
                    query = BM.blocks([(p - 1) * BM.PAGE for p in pages], shift) - cached - deliver
                    out[(w, int(s), label)] = (len(deliver), len(query))
    return out


def hsync(prs, blocks):
    """[{memory, pragma, c_q, c_d, ratio, verdict, n_q, n_d}] for package, M = 1."""
    q, d = defaultdict(list), defaultdict(list)
    for p in prs:
        if p["void"] or p["storage"] != "package":
            continue
        key = (p["memory"], p["pragma"])
        nq = blocks[(p["workload"], p["seed"], "baseline")][1]
        if nq:
            q[key].append(p["base"]["record"]["query_step_us"][0] / nq)
        label = SERIAL.get(p["arm"])
        if label:
            nd = blocks[(p["workload"], p["seed"], label)][0]
            if nd:
                d[key].append(p["arm_row"]["record"]["fg_deliver_us"] / nd)
    out = []
    for key in sorted(set(q) | set(d)):
        cq = statistics.median(q[key]) if q[key] else None
        cd = statistics.median(d[key]) if d[key] else None
        ratio = cd / cq if cq and cd is not None else None
        v = ("no data" if ratio is None else "H-sync holds" if ratio >= HSYNC_HOLDS else
             "H-sync does not hold" if ratio <= HSYNC_FAILS else "undetermined")
        out.append({"memory": key[0], "pragma": key[1], "c_q_us_per_block": cq, "c_d_us_per_block": cd, "ratio": ratio,
                    "verdict": v, "n_q": len(q[key]), "n_d": len(d[key])})
    return out


def compressed_block_bytes(fsdiag=FSDIAG):
    vals = []
    for path in fsdiag:
        for probe in json.loads(Path(path).read_text())["var_task"]["span"]:
            if probe["first_read_bytes"] > 4096:
                vals.append(probe["first_read_bytes"])
    return min(vals), max(vals)


def block_conversion(prs, blocks, sizes):
    small, large = sizes
    out = []
    for key, ps in sorted(cells(prs).items()):
        storage, w, arm, mem, prag = key
        if storage != "package":
            continue
        diffs = [p["arm_row"]["record"]["request_read_bytes"] - p["base"]["record"]["request_read_bytes"]
                 for p in ps if not p["void"] and p["arm_row"]["record"].get("request_read_bytes") is not None
                 and p["base"]["record"].get("request_read_bytes") is not None]
        label = SERIAL.get(arm)
        model = (statistics.median(sum(blocks[(w, s, label)]) - sum(blocks[(w, s, "baseline")]) for s in range(1, 11))
                 if label else None)
        med = statistics.median(diffs) if diffs else None
        out.append({"workload": w, "arm": arm, "memory": mem, "pragma": prag, "pairs": len(diffs), "read_bytes_diff_median": med,
                    "extra_blocks_low": None if med is None else med / large,
                    "extra_blocks_high": None if med is None else med / small, "model_extra_blocks_median": model})
    return out


# ------------------------------------------------------------------------------ descriptive
def heldout(path=ROOT / "predictions/heldout.json"):
    out = {}
    for r in json.loads(Path(path).read_text())["records"]:
        if r["platform"] == "lambda":
            storage = {"squashfs": "package", "tmp": "tmp"}[r["storage"]]
            out[(storage, r["workload"], r["plan"]["name"], int(r["memory_mb"]), r["setting"], int(r["M"]))] = (r["dT_point"], r["dT_interval"])
    return out


def secondary(prs):
    out = []
    for key, ps in sorted(cells(prs).items()):
        ok = [p for p in ps if not p["void"]]
        if not ok:
            continue
        rtt = statistics.median(p["base"]["client_rtt_us"] for p in ok)
        row = {"storage": key[0], "workload": key[1], "arm": key[2], "memory": key[3], "pragma": key[4], "pairs": len(ok),
               "client_rtt_diff_us_median": statistics.median(p["arm_row"]["client_rtt_us"] - p["base"]["client_rtt_us"] for p in ok),
               "duration_diff_ms_median": _median_or_none([p["arm_row"].get("duration"), p["base"].get("duration")] for p in ok),
               "baseline_client_rtt_us_median": rtt}
        for m in M_GRID:
            row[f"T{m}_diff_us_median"] = statistics.median(T(p["arm_row"], m) - T(p["base"], m) for p in ok)
            row[f"T{m}_diff_share_of_rtt"] = row[f"T{m}_diff_us_median"] / rtt
        leads = [p["arm_row"]["record"].get("lead_actual_us") for p in ok if "lead@" in p["arm"]]
        leads = [x for x in leads if x is not None]
        row["lead_actual_us_median"] = statistics.median(leads) if leads else None
        row["lead_registered_us"] = round(float(key[2].split("lead@")[1].rstrip("ms")) * 1000) if "lead@" in key[2] else None
        for part in ("bundle_read_us", "bundle_parse_us", "hint_build_us"):
            vals = [p["arm_row"]["record"].get(part) for p in ok if p["arm_row"]["record"].get(part) is not None]
            row[f"{part}_median"] = statistics.median(vals) if vals else None
        out.append(row)
    return out


def _median_or_none(pairs_):
    d = [a - b for a, b in pairs_ if a is not None and b is not None]
    return statistics.median(d) if d else None


def init_durations(rows, sched):
    by = defaultdict(list)
    for e in sched["points"]:
        r = rows.get(e["point"]["point_id"])
        if r is not None and r.get("valid") and "init_duration" in r:
            p = e["point"]
            by[(p["storage"], memory(e["function"]), p["pragmas"], p["label"])].append(r["init_duration"])
    return [{"storage": k[0], "memory": k[1], "pragma": k[2], "label": k[3], "points": len(v),
             "init_ms_median": statistics.median(v), "init_ms_min": min(v), "init_ms_max": max(v)} for k, v in sorted(by.items())]


# ------------------------------------------------------------------------------ main
def analyse(res, bundle_bytes):
    sched, rows = read_rows(res)
    sha = check_bundle(rows, bundle_bytes)
    bundle = json.loads(bundle_bytes)
    prs = pairs(sched, rows)
    verdicts = judge(prs, sched, rows)
    pred, h4 = registered_predictions(), heldout()
    for v in verdicts:
        v["predicted"], v["agreement"] = agreement(v, pred)
        v["dT4_point"], v["dT4_interval"] = (h4.get((v["storage"], v["workload"], v["arm"], v["memory"], v["pragma"], v["M"]), (None, None))
                                             if "lead@" not in v["arm"] else (None, None))
    blocks = model_blocks(bundle)
    rates = void_rates(prs)
    return {"bundle_sha256": sha, "verdicts": verdicts,
            "void_rates": [{"storage": s, "arm": a, "scheduled": n, "void": v, "rate": v / n,
                            "reasons": dict(sorted(why.items())), "judged": v / n <= VOID_RATE_MAX}
                           for (s, a), (n, v, why) in sorted(rates.items())],
            "r2b_init_limit": {m: {"tmp_points": n, "without_init_duration": k, "void": v}
                               for m, (n, k, v) in r2b_init_limit(rows, sched).items()},
            "split_pairs": split_pairs(prs), "hsync": hsync(prs, blocks),
            "compressed_block_bytes": compressed_block_bytes(),
            "blocks": block_conversion(prs, blocks, compressed_block_bytes()),
            "secondary": secondary(prs), "init_durations": init_durations(rows, sched)}


def write_tsv(path, rows):
    if not rows:
        path.write_text("")
        return
    keys = list(rows[0])
    fmt = lambda x: "" if x is None else f"{x:.6f}" if isinstance(x, float) else json.dumps(x) if isinstance(x, (list, dict)) else str(x)  # noqa: E731
    path.write_text("\t".join(keys) + "\n" + "".join("\t".join(fmt(r[k]) for k in keys) + "\n" for r in rows))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("results")
    ap.add_argument("--bundle")
    a = ap.parse_args(argv)
    res = Path(a.results)
    if a.bundle:
        bundle_bytes = Path(a.bundle).read_bytes()
    else:
        with tempfile.NamedTemporaryFile(suffix=".json") as t:
            subprocess.run([sys.executable, "-I", str(ROOT / "deployment/lambda/r2/make_bundle.py"), t.name], check=True, capture_output=True)
            bundle_bytes = Path(t.name).read_bytes()
    try:
        out = analyse(res, bundle_bytes)
    except Stop as e:
        sys.exit(f"r2_analysis.py: {e}")
    d = res / "analysis"
    d.mkdir(exist_ok=True)
    for name in ("verdicts", "void_rates", "hsync", "blocks", "secondary", "init_durations"):
        write_tsv(d / f"{name}.tsv", out[name])
    write_tsv(d / "split_pairs.tsv", [{"pair_id": p, "gap_s": g} for p, g in out["split_pairs"]])
    (d / "summary.json").write_text(json.dumps({k: out[k] for k in ("bundle_sha256", "r2b_init_limit", "compressed_block_bytes")}
                                               | {"split_pairs": len(out["split_pairs"]),
                                                  "verdicts": dict(Counter(v["verdict"] for v in out["verdicts"])),
                                                  "agreement": dict(Counter(v["agreement"] for v in out["verdicts"]))}, indent=1) + "\n")
    print(f"r2_analysis.py: {len(out['verdicts'])} verdicts, {len(out['split_pairs'])} split pairs -> {d}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
