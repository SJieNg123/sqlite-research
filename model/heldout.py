"""Held-out predictions for review item #4 (prereg/R4.md; notes/costmodel-spec.md v16, sections 6 and 7).

Writes predictions/heldout.json (one record per held-out configuration) and predictions/summary.txt.
Every number comes from model/costmodel.py at r4-costmodel 0713f04; this file only enumerates the
configurations prereg/R4.md lists, composes the hybrid plan from the model's own pieces, and
aggregates seeds, regions and crossovers by the rules R4 registers.

Single-part plans (serial, lead) are checked to come out of compose_ws / compose_lambda bit for bit
equal to costmodel.predict_dT / predict_lambda; the run stops if one differs.

Usage: python3 -I model/heldout.py
"""
import json
import math
import statistics
import sys
from collections import Counter
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import costmodel as cm  # noqa: E402

OUT = cm.ROOT / "predictions"
PREREG_COMMIT = "9bff33811d3fa2e8807160ab7c0c480051b4f426"

SETTINGS = {"harness": "mmap", "sqlite_default": "pread"}
WS_CONFIGS = {"a": "u", "b100": "b100", "b14": "b14", "u_w200": "u_w200"}
WS_M = (1, 2, 5, 10, 20, 50, 100)
WS_LEADS_US = (0, 40, 200, 2000, 5000)
LAMBDA_M = (1, 10, 100)
LAMBDA_LEADS = (0, 0.5, 1, 2)
LAMBDA_STORAGES = ("squashfs", "tmp")
LAMBDA_MEMORY = (128, 256)

# notes/lambda-lmiss-input.md (main 2d3300a), prereg/R4.md "Lambda 的 L_miss". us.
LAMBDA_L_MISS = {("squashfs", 128): {"block": (900.0, 19000.0)},
                 ("squashfs", 256): {},
                 ("tmp", 128): {}, ("tmp", 256): {}}
L_MISS_GAP = {("squashfs", 256): "L_miss: 256 MB later-miss median is unpublished (notes/lambda-lmiss-input.md); "
                                 "no stand-in (prereg/R4.md)",
              ("tmp", 128): "L_miss: no published input for ext4 /tmp (the probe was squashfs pread); no stand-in "
                            "(prereg/R4.md)",
              ("tmp", 256): "L_miss: no published input for ext4 /tmp (the probe was squashfs pread); no stand-in "
                            "(prereg/R4.md)"}
# t_deliver's lower end only: the first-miss median is published for every memory size.
T_DELIVER_L_MISS_LO = {("squashfs", 256): {"block": 900.0}}

STEMS = {"Skel": "2d", "Skel+10": "2e_K10", "Dump": "2f_slru"}
FAMILY = {"Skel": "small set", "Skel+10": "small set", "Dump-N": "small set", "Dump": "bulk"}
FORM_ARM = {"perpage": "async", "chunked": "async_win"}
SERIAL, INTERVAL = 1.0, (0.0, 1.0)


class Plan:
    def __init__(self, name, fg=None, fg_hint=None, bg=None, bg_hint=None, lead=None):
        self.name, self.fg, self.fg_hint, self.bg, self.bg_hint, self.lead = name, fg, fg_hint, bg, bg_hint, lead
        self.family = FAMILY["Dump" if "Dump" in (fg, bg) or bg == "Dump-Skel" else (fg or bg)]

    def fields(self):
        return {"name": self.name, "fg": self.fg, "fg_hint": self.fg_hint, "bg": self.bg,
                "bg_hint": self.bg_hint, "bg_lead": self.lead}

    def parts(self, pages):
        """(pages, model arm, share of s) per part: fg is serial, bg is overlapped (spec section 2)."""
        out = []
        if self.fg:
            out.append((pages[self.fg], FORM_ARM[self.fg_hint], SERIAL))
        if self.bg:
            out.append((pages[self.bg], FORM_ARM[self.bg_hint], INTERVAL))
        return out

    def c_init_key(self):
        if self.fg and self.bg:
            return None
        return (self.fg or self.bg), (self.fg_hint or self.bg_hint)


def serial_plans(labels):
    return [Plan(f"{lab} serial-perpage", fg=lab, fg_hint="perpage") for lab in labels] + \
           [Plan("Dump serial-chunked", fg="Dump", fg_hint="chunked"),
            Plan("Dump hybrid", fg="Skel", fg_hint="perpage", bg="Dump-Skel", bg_hint="chunked", lead=0)]


def lead_plans(leads, fmt):
    return [Plan(f"{lab} lead@{fmt(x)}", bg=lab, bg_hint="chunked", lead=fmt(x))
            for lab in ("Dump", "Skel") for x in leads]


LAMBDA_PLANS = serial_plans(("Skel", "Skel+10", "Dump-N", "Dump")) + \
    lead_plans(LAMBDA_LEADS, lambda x: f"{x:g}*t_deliver")
WS_PLANS = serial_plans(("Skel", "Skel+10", "Dump")) + lead_plans(WS_LEADS_US, lambda x: f"{x}us")
assert len(LAMBDA_PLANS) == 14 and len(WS_PLANS) == 15


def seed_pages(w, s):
    pages = {lab: cm.plan_pages(w, s, stem) for lab, stem in STEMS.items()}
    pages["Dump-N"] = cm.plan_pages(w, s, cm.DUMP_N[w])
    pages["Dump-Skel"] = sorted(set(pages["Dump"]) - set(pages["Skel"]))
    return pages


# ---- workstation ---------------------------------------------------------------------------------

def compose_ws(cal, paths, parts, storage, config):
    """predict_dT for a plan of one or more parts, each (pages, arm, share); output format as predict_dT."""
    rule = cm.STORAGE_RULE[storage]
    ds = [(cm.deliver(cal, pages, arm, storage, config), share) for pages, arm, share in parts]
    resident = frozenset().union(*(d.resident for d, _ in ds))
    K = cm.event_kinds(cm.cold_reads(rule, cm.STORAGES[storage].init_pages, paths))
    K.subtract(cm.event_kinds(cm.cold_reads(rule, resident, paths)))
    headers = ("hdr1",) if cm.CONFIGS[config] == "busy" else ("hdr1", "hdr4")
    costs = [d.cost for d, _ in ds]

    def D(shares):
        return None if None in costs else sum(c * x for c, x in zip(costs, shares))
    ends = tuple(cm._dT(cal, K, D(shs), storage, config, h, 1.0)
                 for shs in product(*(cm._shares(sh) for _, sh in ds)) for h in headers)
    if all(not isinstance(sh, tuple) for _, sh in ds):
        return cm.Prediction(ends[0], None) if len(ends) == 1 else cm.Prediction(None, ends), K, costs
    return cm.Prediction(None, (None, None) if None in ends else (min(ends), max(ends))), K, costs


def ws_seed(cal, paths, plan, pages, storage, config):
    parts = plan.parts(pages)
    pred, K, costs = compose_ws(cal, paths, parts, storage, config)
    if len(parts) == 1:
        ref = cm.predict_dT(cal, paths, parts[0][0], parts[0][1], storage, config, s=parts[0][2])
        if ref != pred:
            raise AssertionError(f"compose_ws differs from predict_dT: {plan.name} {storage} {config}: {pred} {ref}")
    sleep = cm.CONFIGS[config] == "sleep"
    missing = []
    header_ends = None
    point = interval = None
    if pred.point is not None:
        point = pred.point
    elif pred.interval is not None and None not in pred.interval:
        interval = tuple(sorted(pred.interval))
    if sleep and not isinstance(parts[-1][2], tuple) and pred.interval is not None:
        header_ends = {"page1_only": pred.interval[0], "pages1_to_4": pred.interval[1]}
    if point is None and interval is None:
        if sleep and K["hdr1"] != 0:
            missing.append(f"L_hdr,1 is not calibrated in sleep configuration {config} (spec section 3; "
                           "Decisions 5: calibrations are not rerun)")
        else:
            missing.append("a calibration cell the prediction needs is missing")
    t_deliver = None if None in costs else sum(costs)
    return {"point": point, "interval": interval, "header_ends": header_ends, "missing": missing,
            "t_deliver": t_deliver}


# ---- Lambda --------------------------------------------------------------------------------------

def compose_lambda(cal, paths, parts, storage, read_storage, l_miss, hint=cm.LAMBDA_HINT):
    """predict_lambda for a plan of one or more parts, each (pages, arm, share). On squashfs a block that
    two parts both hint is decompressed once; which part pays it depends on which sends first, so both
    orders are costed and the interval is the union (prereg/R4.md hybrid; audit row heldout-hybrid)."""
    st = cm.lambda_storage(storage, read_storage)
    l_miss = {kind: cm._ends(v) for kind, v in l_miss.items()}
    info = []
    for pages, arm, share in parts:
        method, form, mode = cm.ARMS[arm]
        if method != "hint":
            raise ValueError(arm)
        ranges = cm.hint_ranges(pages, form, cm.WARM_CHUNK_PAGES)
        if max((k for _, k in ranges), default=0) > hint.full_up_to:
            raise cm.NotCalibrated(f"hint longer than {hint.full_up_to} pages")
        info.append((pages, ranges, mode, share))
    all_pages = frozenset(p for pages, *_ in info for p in pages)
    resident = all_pages | frozenset(st.init_pages)
    K = cm.event_kinds(cm.cold_reads(st.rule, st.init_pages, paths))
    K.subtract(cm.event_kinds(cm.cold_reads(st.rule, resident, paths)))
    block_is_calibrated = any((cm.C_WARM["block"], read_storage, c, 1) in cal.median for c in cm.LAMBDA_CONFIGS)
    c_warm = dict(cm.C_WARM, block=cm.C_WARM["block" if block_is_calibrated else "page"])
    orders = [list(range(len(info)))] if len(info) == 1 or not st.sync_hints else \
        [list(range(len(info))), list(reversed(range(len(info))))]
    lows, highs, missing = [], [], []
    for order in orders:
        sync, done = [None] * len(info), list(st.init_pages)
        for i in order:
            sync[i] = cm.sync_hint_events(st.rule, info[i][0], done) if st.sync_hints else []
            done += list(info[i][0])
        for shares in product(*(cm._shares(sh) for *_, sh in info)):
            coefficient = Counter()
            for kind, n in K.items():
                coefficient["L_miss", kind] += n
                coefficient["c_warm", c_warm[kind]] -= n
            for (pages, ranges, mode, _), share, events in zip(info, shares, sync):
                coefficient["c_fixed", mode] -= share
                for _, k in ranges:
                    coefficient["c_dispatch", k] -= share
                for e in events:
                    coefficient["L_miss", e.kind] -= share
            low = high = 0.0
            for (name, key), a in coefficient.items():
                if a == 0:
                    continue
                ends, reason = cm.lambda_parameter(cal, name, key, read_storage, l_miss)
                if ends is None:
                    if reason not in missing:
                        missing.append(reason)
                    continue
                low += a * ends[a < 0]
                high += a * ends[a > 0]
            lows.append(low)
            highs.append(high)
    if missing:
        return cm.Prediction(None, (None, None), tuple(missing))
    return cm.Prediction(None, (min(lows), max(highs)))


def lambda_t_deliver(cal, parts, storage, read_storage, l_miss):
    """D(P) at s = 1 as an interval: c_fixed + sum of c_dispatch(k) + U_sync * L_miss, every part sent.
    Every coefficient is positive, so each end takes the same end of every parameter. An end with a
    parameter that has no value there is None."""
    st = cm.lambda_storage(storage, read_storage)
    coefficient, done = Counter(), list(st.init_pages)
    for pages, arm, _ in parts:
        _, form, mode = cm.ARMS[arm]
        coefficient["c_fixed", mode] += 1
        for _, k in cm.hint_ranges(pages, form, cm.WARM_CHUNK_PAGES):
            coefficient["c_dispatch", k] += 1
        if st.sync_hints:
            for e in cm.sync_hint_events(st.rule, pages, done):
                coefficient["L_miss", e.kind] += 1
        done += list(pages)
    ends = []
    for side, lm in ((0, l_miss[0]), (1, l_miss[1])):
        total = 0.0
        for (name, key), a in coefficient.items():
            v, _ = cm.lambda_parameter(cal, name, key, read_storage, {k: cm._ends(x) for k, x in lm.items()})
            if v is None:
                total = None
                break
            total += a * v[side]
        ends.append(total)
    return tuple(ends), coefficient["L_miss", "block"]


def lambda_seed(cal, paths, plan, pages, storage, memory, read_storage):
    l_miss = LAMBDA_L_MISS[storage, memory]
    parts = plan.parts(pages)
    pred = compose_lambda(cal, paths, parts, storage, read_storage, l_miss)
    if len(parts) == 1:
        ref = cm.predict_lambda(cal, paths, parts[0][0], parts[0][1], storage, read_storage, l_miss,
                                cm.LAMBDA_HINT, s=parts[0][2])
        if ref != pred:
            raise AssertionError(f"compose_lambda differs from predict_lambda: {plan.name} {storage}: {pred} {ref}")
    missing = list(pred.missing)
    if missing and (storage, memory) in L_MISS_GAP and any(m.startswith("L_miss") for m in missing):
        missing = [L_MISS_GAP[storage, memory] if m.startswith("L_miss") else m for m in missing]
    interval = None if None in pred.interval else tuple(pred.interval)
    lo_lm = T_DELIVER_L_MISS_LO.get((storage, memory), {k: v[0] for k, v in l_miss.items()})
    hi_lm = {k: v[1] for k, v in l_miss.items()}
    t_deliver, u_sync = lambda_t_deliver(cal, parts, storage, read_storage, (lo_lm, hi_lm))
    return {"point": None, "interval": interval, "header_ends": None, "missing": missing,
            "t_deliver": t_deliver, "u_sync": u_sync}


# ---- aggregation, region, crossover -------------------------------------------------------------

def r3(x):
    return None if x is None else round(x, 3)


def aggregate(seeds):
    """Mean over seeds (prereg/R4.md 聚合): a point if every seed has one, an interval if every seed
    has one; otherwise null."""
    agg = {"point": None, "interval": None}
    if all(v["point"] is not None for v in seeds):
        agg["point"] = statistics.fmean(v["point"] for v in seeds)
    elif all(v["interval"] is not None for v in seeds):
        agg["interval"] = (statistics.fmean(v["interval"][0] for v in seeds),
                           statistics.fmean(v["interval"][1] for v in seeds))
    he = [v["header_ends"] for v in seeds]
    if all(h is not None for h in he):
        agg["header_ends"] = {side: (None if any(h[side] is None for h in he) else
                                     r3(statistics.fmean(h[side] for h in he))) for side in he[0]}
    missing = []
    for v in seeds:
        for m in v["missing"]:
            if m not in missing:
                missing.append(m)
    nnull = sum(v["point"] is None and v["interval"] is None for v in seeds)
    if nnull and nnull < len(seeds):
        missing.append(f"{nnull} of {len(seeds)} seeds have no prediction")
    agg["missing"] = missing
    return agg


def t_deliver_agg(seeds):
    vals = [v["t_deliver"] for v in seeds]
    if isinstance(vals[0], tuple):
        lo = [v[0] for v in vals]
        hi = [v[1] for v in vals]
        mean = lambda xs: None if None in xs else r3(statistics.fmean(xs))
        return {"mean": [mean(lo), mean(hi)],
                "seed_min": None if None in lo else r3(min(lo)),
                "seed_max": None if None in hi else r3(max(hi)), "unit": "us"}
    if None in vals:
        return None
    return {"mean": r3(statistics.fmean(vals)), "seed_min": r3(min(vals)), "seed_max": r3(max(vals)), "unit": "us"}


def ends_of(agg):
    if agg["point"] is not None:
        return agg["point"], agg["point"]
    if agg["interval"] is not None:
        return agg["interval"]
    return None


def best_region(cell):
    """cell: [(family, (lo, hi) or None)]. prereg/R4.md 最佳區域: dominance of family ranges."""
    lo, hi = {"no-prefetch": 0.0}, {"no-prefetch": 0.0}
    for fam, e in cell:
        a, b = e if e is not None else (-math.inf, math.inf)
        lo[fam] = max(lo.get(fam, -math.inf), a)
        hi[fam] = max(hi.get(fam, -math.inf), b)
    for f in lo:
        if all(lo[f] > hi[g] for g in lo if g != f):
            return f, [f]
    top = max(lo.values())
    return "undetermined (model)", sorted(f for f in lo if hi[f] >= top)


def crossover(series, grid):
    """series: per M of the grid, (lo, hi) or None. Smallest M from which the value is > 0 at it and every
    larger grid M; '>max' if none. A point gives one value, an interval early (hi) and late (lo)."""
    if any(e is None for e in series):
        return None

    def first(vals):
        m = None
        for M, v in reversed(list(zip(grid, vals))):
            if v > 0:
                m = M
            else:
                break
        return m if m is not None else f">{grid[-1]}"
    lows, highs = [e[0] for e in series], [e[1] for e in series]
    if lows == highs:
        return first(lows)
    return {"early": first(highs), "late": first(lows)}


# ---- enumeration --------------------------------------------------------------------------------

def run():
    tree = cm.Tree(open(cm.DB, "rb"))
    paths = {(w, s): cm.trace_paths(tree, w, s, limit=max(WS_M)) for w in cm.WORKLOADS for s in cm.SEEDS}
    pages = {(w, s): seed_pages(w, s) for w in cm.WORKLOADS for s in cm.SEEDS}
    records = []

    ws_cal = cm.load_calibration(cm.CALIBRATION_A)
    for setting, storage in SETTINGS.items():
        for cfg, config in WS_CONFIGS.items():
            for w in cm.WORKLOADS:
                group = "T2-a" if cfg == "a" else "T2-sleep"
                cell = {}
                for plan in WS_PLANS:
                    for M in WS_M:
                        seeds = [ws_seed(ws_cal, paths[w, s][:M], plan, pages[w, s], storage, config) for s in cm.SEEDS]
                        cell[plan, M] = seeds
                records += finish(cell, WS_PLANS, WS_M, lambda plan, M: {
                    "config_id": f"ws/{cfg}/{setting}/{w}/{plan.name}/M{M}", "tier": 2, "group": group,
                    "platform": "workstation", "storage": storage, "setting": setting, "read_path": storage,
                    "cpu_config": cfg, "calibration_config": config, "workload": w})

    lam_cal = cm.load_lambda_calibration()
    for storage in LAMBDA_STORAGES:
        for memory in LAMBDA_MEMORY:
            group = {"squashfs": f"T1-sq{memory}", "tmp": "T1-tmp"}[storage]
            for setting, read_storage in SETTINGS.items():
                for w in cm.WORKLOADS:
                    cell = {}
                    for plan in LAMBDA_PLANS:
                        for M in LAMBDA_M:
                            cell[plan, M] = [lambda_seed(lam_cal, paths[w, s][:M], plan, pages[w, s], storage, memory,
                                                         read_storage) for s in cm.SEEDS]
                    records += finish(cell, LAMBDA_PLANS, LAMBDA_M, lambda plan, M: {
                        "config_id": f"lambda/{storage}/m{memory}/{setting}/{w}/{plan.name}/M{M}", "tier": 1,
                        "group": group, "platform": "lambda", "storage": storage, "setting": setting,
                        "read_path": read_storage, "memory_mb": memory, "workload": w,
                        "c_init": c_init(lam_cal, plan)})
    return records


def c_init(cal, plan):
    key = plan.c_init_key()
    if key is None:
        return {"interval": None, "reason": "hybrid (two hint lists) is not calibrated as a combination"}
    v, why = cm.lambda_c_init(cal, *key)
    return {"interval": None if v is None else [r3(v[0]), r3(v[1])], "reason": why, "key": list(key), "unit": "us"}


def finish(cell, plans, grid, head):
    aggs = {k: aggregate(v) for k, v in cell.items()}
    regions = {M: best_region([(p.family, ends_of(aggs[p, M])) for p in plans]) for M in grid}
    out = []
    for plan in plans:
        xo = crossover([ends_of(aggs[plan, M]) for M in grid], grid)
        for M in grid:
            a, seeds = aggs[plan, M], cell[plan, M]
            rec = head(plan, M)
            rec.update({
                "plan": plan.fields(), "family": plan.family, "M": M,
                "dT_point": r3(a["point"]),
                "dT_interval": None if a["interval"] is None else [r3(a["interval"][0]), r3(a["interval"][1])],
                "best_region": regions[M][0], "best_region_candidates": regions[M][1],
                "crossover_M": xo,
                "t_deliver": t_deliver_agg(seeds),
                "missing": a["missing"],
                "per_seed": [r3(v["point"]) if v["point"] is not None else
                             (None if v["interval"] is None else [r3(v["interval"][0]), r3(v["interval"][1])])
                             for v in seeds],
                "unit": "us"})
            if "header_ends" in a:
                rec["header_ends"] = a["header_ends"]
            out.append(rec)
    return out


META = {
    "prereg": f"prereg/R4.md ({PREREG_COMMIT})",
    "generator": "model/heldout.py (committed with this file)",
    "model": "model/costmodel.py at r4-costmodel 0713f046514396388df6fa250c59a4cc570c3e6e",
    "inputs": {
        "notes/costmodel-spec.md v16 (main)": "0dafea5949e2b16e3b716a0f8646fa60ee5e84cd",
        "CLAUDE.md Decisions (main)": "581b56145db8362315e62a26dde2024f452b808c",
        "notes/lambda-lmiss-input.md (main)": "2d3300a14ba906da293b3fa9e9a83e81f5d60e11",
        "calibration A results/2026-12-11-46e7a4a-235199cd": "707e73e35cf87ae7d18f654478f7fc14c3b322ab",
        "amendment 6 results/2026-12-13-053827e-219acba9": "16bd022587f36df1db4655d5f1461fb01cca46ff",
        "amendment 7 results/2026-12-18-0a4d402-d6786cb9": "7634453c8f11893449498fb3082d7c379632b3c3",
        "amendment 8 results/2026-12-18-5c9fb41-23daead3": "db75d4db46b732d278bbb387320dcec91a7f72b1",
        "prereg/drafts/R3.md (r3-overlap)": "01774f322741046bd8c2beeec640be88917466a0",
        "config/r3_dispatch.json (r3-overlap)": "88bdb5cc2b9d940171e2c3d81f69c71124a38f19",
        "prereg/drafts/R2a.md, R2b.md (r2-lambda)": "abbbe00f7805d21cc1cd39cdf4cafa28b7d70b0c"},
    "lambda_l_miss_us": {f"{st}/m{m}": {k: list(v) for k, v in lm.items()} or None
                         for (st, m), lm in LAMBDA_L_MISS.items()},
    "units": "microseconds; dT = T_baseline - T_plan, > 0 means the plan helps",
    "aggregation": "mean over seeds 1-10 of per-seed predictions (prereg/R4.md)",
    "workstation_calibration": "calibration A; configuration a uses calibration u",
    "lambda_calibration": "calibration A + amendments 6, 7, 8; c_warm, c_dispatch, c_fixed over u, b100, b14",
}


def summary(records):
    lines = ["# predictions/heldout.json summary (generated by model/heldout.py)", ""]
    groups = ("T1-sq128", "T1-sq256", "T1-tmp", "T2-a", "T2-sleep")
    lines.append("group\trecords\tdT point\tdT interval\tdT null\tcells\tregion determined\tregions (count)")
    for g in groups:
        rs = [r for r in records if r["group"] == g]
        cells = {}
        for r in rs:
            cells[r["config_id"].rsplit("/", 2)[0] + f"/M{r['M']}"] = r["best_region"]
        det = Counter(v for v in cells.values())
        lines.append(f"{g}\t{len(rs)}\t{sum(r['dT_point'] is not None for r in rs)}\t"
                     f"{sum(r['dT_interval'] is not None for r in rs)}\t"
                     f"{sum(r['dT_point'] is None and r['dT_interval'] is None for r in rs)}\t{len(cells)}\t"
                     f"{len(cells) - det['undetermined (model)']}\t"
                     + ", ".join(f"{k} {v}" for k, v in sorted(det.items())))
    lines += ["", "# best region per cell; row = platform/storage-or-config/setting/workload, '?(...)' = undetermined (model) with its candidates"]
    for g in groups:
        rs = [r for r in records if r["group"] == g]
        keys = sorted({r["config_id"].rsplit("/", 2)[0] for r in rs})
        grid = sorted({r["M"] for r in rs})
        lines.append(f"## {g}")
        for k in keys:
            row = {}
            for r in rs:
                if r["config_id"].rsplit("/", 2)[0] == k:
                    row[r["M"]] = r["best_region"] if r["best_region"] != "undetermined (model)" else \
                        "?(" + "|".join(r["best_region_candidates"]) + ")"
            lines.append(f"{k}\t" + "\t".join(f"M{M}={row[M]}" for M in grid))
    lines += ["", "# dT per plan, seed mean (us): point, or [lo, hi]; '-' = null. Lambda M=1,10,100; workstation M=1,10,100"]
    for g in groups:
        lines.append(f"## {g}")
        rs = [r for r in records if r["group"] == g and r["M"] in (1, 10, 100)]
        by = {}
        for r in rs:
            by.setdefault(r["config_id"].rsplit("/", 1)[0], {})[r["M"]] = r
        for k, row in by.items():
            def f(r):
                if r["dT_point"] is not None:
                    return f"{r['dT_point']:.0f}"
                if r["dT_interval"] is not None:
                    return f"[{r['dT_interval'][0]:.0f},{r['dT_interval'][1]:.0f}]"
                return "-"
            lines.append(f"{k}\t" + "\t".join(f"M{M}={f(row[M])}" for M in (1, 10, 100))
                         + f"\tM*={json.dumps(row[1]['crossover_M'])}")
    lines += ["", "# t_deliver (us, seed mean; Lambda [lo, hi]) per plan, for R2's Lambda L grid (M-independent)"]
    seen = set()
    for r in records:
        if r["platform"] != "lambda" or r["setting"] != "harness" or r["M"] != 1:
            continue
        k = (r["storage"], r["memory_mb"], r["workload"], r["plan"]["name"])
        if k in seen:
            continue
        seen.add(k)
        td = r["t_deliver"]
        lines.append(f"{r['storage']}/m{r['memory_mb']}/{r['workload']}/{r['plan']['name']}\t{td['mean']}"
                     f"\tseed range [{td['seed_min']}, {td['seed_max']}]")
    lines += ["", "# null reasons (records)"]
    reasons = Counter(m for r in records for m in r["missing"])
    for m, n in reasons.most_common():
        lines.append(f"{n}\t{m}")
    return "\n".join(lines) + "\n"


def main():
    records = run()
    assert len(records) == 3528, len(records)
    assert len({r["config_id"] for r in records}) == len(records)
    OUT.mkdir(exist_ok=True)
    (OUT / "heldout.json").write_text(json.dumps({"meta": META, "records": records}, indent=1, ensure_ascii=False) + "\n")
    (OUT / "summary.txt").write_text(summary(records))
    print(f"{len(records)} records written to {OUT / 'heldout.json'}")


if __name__ == "__main__":
    main()
