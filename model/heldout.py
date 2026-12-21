"""Held-out predictions for review item #4 (prereg/R4.md as amended by prereg/R4-amend1.md;
notes/costmodel-spec.md v18, sections 5 to 7).

Writes predictions/heldout.json (one record per held-out configuration) and predictions/summary.txt.
Every cost comes from model/costmodel.py (r4-costmodel 0d997ad) and its calibrations; this file
enumerates the configurations R4 lists, composes the hybrid plan from the model's own pieces, maps
the published Lambda L_miss per invocation (L_first for the first cold block event, L_later after;
spec v18 section 5), and aggregates seeds, regions and crossovers by the registered rules.

Checks that stop the run if they fail:
  - every single-part plan on the workstation equals costmodel.predict_dT bit for bit;
  - every single-part plan on Lambda /tmp equals costmodel.predict_lambda bit for bit;
  - every single-part plan on Lambda squashfs, costed with L_first = L_later = one point value,
    equals predict_lambda with that value as the block L_miss (relative 1e-9), so the first/later
    split counts the same events as the model.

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
PREREG = {"prereg/R4.md": "9bff33811d3fa2e8807160ab7c0c480051b4f426",
          "prereg/R4-amend1.md": "a4ab08f5c18ed0ab76bc4486f3bbf09d103f21f7"}

SETTINGS = {"harness": "mmap", "sqlite_default": "pread"}
WS_CONFIGS = {"a": "u", "b100": "b100", "b14": "b14", "u_w200": "u_w200"}
WS_M = (1, 2, 5, 10, 20, 50, 100)
WS_LEADS_US = (0, 40, 200, 2000, 5000)
LAMBDA_M = (1, 10, 100)
LAMBDA_LEADS = (0, 0.5, 1, 2)
LAMBDA_STORAGES = ("squashfs", "tmp")
LAMBDA_MEMORY = (128, 256)

# notes/lambda-lmiss-input.md (main ad4c7f3); spec v18 section 5; prereg/R4-amend1.md 修訂 b. us.
L_FIRST = 900.0
L_LATER_128 = 19000.0
SQUASHFS_L = {128: {"L_first": (L_FIRST, L_FIRST), "L_later": (L_LATER_128, L_LATER_128)},
              256: {"L_first": (L_FIRST, L_FIRST), "L_later": (L_FIRST, L_LATER_128)}}
TMP_KINDS = ("page", "hdr4", "hdr1")


def tmp_l_miss(cal):
    """/tmp: every cold read event in [workstation pread L_miss in configuration u, 128 MB L_later]."""
    lo = cal.median[cm.L_MISS["page"], "pread", "u", 1]
    return {kind: (lo, L_LATER_128) for kind in TMP_KINDS}


STEMS = {"Skel": "2d", "Skel+10": "2e_K10", "Dump": "2f_slru"}
FAMILY = {"Skel": "small set", "Skel+10": "small set", "Dump-N": "small set", "Dump": "bulk"}
FORM_ARM = {"perpage": "async", "chunked": "async_win"}
SERIAL, INTERVAL = 1.0, (0.0, 1.0)
REQUEST_PATH, INTERVAL_ONLY = "request path", "interval only"


class Plan:
    def __init__(self, name, fg=None, fg_hint=None, bg=None, bg_hint=None, lead=None):
        self.name, self.fg, self.fg_hint, self.bg, self.bg_hint, self.lead = name, fg, fg_hint, bg, bg_hint, lead
        self.family = FAMILY["Dump" if "Dump" in (fg, bg) or bg == "Dump-Skel" else (fg or bg)]
        # prereg/R4-amend1.md 修訂 a: serial plans are on the request path; overlap, lead, hybrid are not.
        self.role = REQUEST_PATH if bg is None else INTERVAL_ONLY

    def fields(self):
        return {"name": self.name, "fg": self.fg, "fg_hint": self.fg_hint, "bg": self.bg,
                "bg_hint": self.bg_hint, "bg_lead": self.lead}

    def parts(self, pages):
        """(pages, model arm, share of s) per part, in sending order: fg is serial, bg is overlapped."""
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
    """predict_dT for a plan of one or more parts, each (pages, arm, share); output format as predict_dT
    (0d997ad: a configuration that sleeps first gets the header ends of amendment 9, HDR1_SLEEP_ENDS)."""
    rule = cm.STORAGE_RULE[storage]
    ds = [(cm.deliver(cal, pages, arm, storage, config), share) for pages, arm, share in parts]
    resident = frozenset().union(*(d.resident for d, _ in ds))
    K = cm.event_kinds(cm.cold_reads(rule, cm.STORAGES[storage].init_pages, paths))
    K.subtract(cm.event_kinds(cm.cold_reads(rule, resident, paths)))
    headers = ("hdr1",) if cm.CONFIGS[config] == "busy" else tuple(cm.HDR1_SLEEP_ENDS)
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
    point = interval = header_ends = None
    missing = []
    if pred.point is not None:
        point = pred.point
    elif pred.interval is not None and None not in pred.interval:
        interval = tuple(sorted(pred.interval))
    if sleep and not isinstance(parts[-1][2], tuple) and pred.interval is not None:
        header_ends = dict(zip(cm.HDR1_SLEEP_ENDS, pred.interval))
    if point is None and interval is None:
        if sleep and K["hdr1"] != 0:
            missing.append(f"an amendment 9 header outcome is not calibrated in {storage} {config}")
        else:
            missing.append("a calibration cell the prediction needs is missing")
    return {"point": point, "interval": interval, "header_ends": header_ends, "missing": missing,
            "t_deliver": None if None in costs else sum(costs)}


# ---- Lambda --------------------------------------------------------------------------------------

def _lambda_parts(parts, st, hint):
    info = []
    for pages, arm, share in parts:
        method, form, mode = cm.ARMS[arm]
        if method != "hint":
            raise ValueError(f"{arm}: delivery by synchronous reads is not modelled on Lambda")
        ranges = cm.hint_ranges(pages, form, cm.WARM_CHUNK_PAGES)
        longest = max((k for _, k in ranges), default=0)
        if longest > hint.full_up_to:
            raise cm.NotCalibrated(f"a hint call of k = {longest} pages on Lambda: only {hint.full_up_to} measured")
        info.append((pages, ranges, mode, share))
    return info


def _orders(info, st):
    """Sending orders to cost: on squashfs two parts that share a block decompress it once, in whichever
    part sends first, so both orders count (R4-amend1 修訂 b, as in fdf8442)."""
    if len(info) == 1 or not st.sync_hints:
        return [list(range(len(info)))]
    return [list(range(len(info))), list(reversed(range(len(info))))]


def _sync_events(info, order, st):
    sync, done = [None] * len(info), list(st.init_pages)
    for i in order:
        sync[i] = cm.sync_hint_events(st.rule, info[i][0], done) if st.sync_hints else []
        done += list(info[i][0])
    return sync


def _first_holders(info, sync, order, n_query, serial):
    """Which event is the invocation's first cold block (R4-amend1 修訂 b): a part index or 'query'.
    Serial plans: the earliest on the request path. Overlap, lead and hybrid: every possibility."""
    with_events = [i for i in order if sync[i]]
    if serial:
        return [with_events[0]] if with_events else (["query"] if n_query else [None])
    holders = with_events + (["query"] if n_query else [])
    return holders or [None]


def _bounds(cal, coefficient, read_storage, l_miss_kinds, split):
    """(low, high, reasons) of sum of coefficient * parameter: each parameter takes the end its
    coefficient's sign selects, as predict_lambda does."""
    low = high = 0.0
    missing = []
    for (name, key), a in coefficient.items():
        if a == 0:
            continue
        if name in ("L_first", "L_later"):
            ends, reason = split[name], None
        else:
            ends, reason = cm.lambda_parameter(cal, name, key, read_storage, l_miss_kinds)
        if ends is None:
            missing.append(reason)
            continue
        low += a * ends[a < 0]
        high += a * ends[a > 0]
    return low, high, missing


def compose_lambda(cal, paths, parts, storage, read_storage, l_miss_kinds, split=None, hint=cm.LAMBDA_HINT):
    """dT interval on Lambda for a plan of one or more parts.

    split None: L_miss per event kind from l_miss_kinds, exactly as predict_lambda.
    split {"L_first": (lo, hi), "L_later": (lo, hi)} (squashfs): the invocation's first cold block event
    costs L_first, every later one L_later (spec v18 section 5)."""
    st = cm.lambda_storage(storage, read_storage)
    l_miss_kinds = {kind: cm._ends(v) for kind, v in l_miss_kinds.items()}
    info = _lambda_parts(parts, st, hint)
    serial = all(not isinstance(sh, tuple) for *_, sh in info)
    resident = frozenset(p for pages, *_ in info for p in pages) | frozenset(st.init_pages)
    base_events = cm.cold_reads(st.rule, st.init_pages, paths)
    plan_events = cm.cold_reads(st.rule, resident, paths)
    K = cm.event_kinds(base_events)
    K.subtract(cm.event_kinds(plan_events))
    n_base, n_query = sum(map(len, base_events)), sum(map(len, plan_events))
    block_is_calibrated = any((cm.C_WARM["block"], read_storage, c, 1) in cal.median for c in cm.LAMBDA_CONFIGS)
    c_warm = dict(cm.C_WARM, block=cm.C_WARM["block" if block_is_calibrated else "page"])
    lows, highs, missing = [], [], []
    for order in _orders(info, st):
        sync = _sync_events(info, order, st)
        holders = _first_holders(info, sync, order, n_query, serial) if split else [None]
        for holder in holders:
            for shares in product(*(cm._shares(sh) for *_, sh in info)):
                coefficient = Counter()
                for kind, n in K.items():
                    if not split:
                        coefficient["L_miss", kind] += n
                    coefficient["c_warm", c_warm[kind]] -= n
                for (pages, ranges, mode, _), share in zip(info, shares):
                    coefficient["c_fixed", mode] -= share
                    for _, k in ranges:
                        coefficient["c_dispatch", k] -= share
                if not split:
                    for events, share in zip(sync, shares):
                        for e in events:
                            coefficient["L_miss", e.kind] -= share
                else:
                    if n_base:
                        coefficient["L_first", "block"] += 1
                        coefficient["L_later", "block"] += n_base - 1
                    for i, (events, share) in enumerate(zip(sync, shares)):
                        first = 1 if holder == i and events else 0
                        coefficient["L_first", "block"] -= share * first
                        coefficient["L_later", "block"] -= share * (len(events) - first)
                    first = 1 if holder == "query" and n_query else 0
                    coefficient["L_first", "block"] -= first
                    coefficient["L_later", "block"] -= n_query - first
                low, high, why = _bounds(cal, coefficient, read_storage, l_miss_kinds, split)
                missing += [m for m in why if m not in missing]
                lows.append(low)
                highs.append(high)
    if missing:
        return cm.Prediction(None, (None, None), tuple(missing))
    return cm.Prediction(None, (min(lows), max(highs)))


def lambda_t_deliver(cal, parts, storage, read_storage, split, hint=cm.LAMBDA_HINT):
    """D(P) at s = 1, every part sent (R4-amend1 修訂 b, t_deliver): c_fixed + sum c_dispatch(k) + the
    synchronously decompressed blocks' L. Serial plans: the delivery's first block costs L_first.
    Overlap, lead, hybrid: also the attribution where every delivered block costs L_later; union."""
    st = cm.lambda_storage(storage, read_storage)
    info = _lambda_parts(parts, st, hint)
    serial = all(not isinstance(sh, tuple) for *_, sh in info)
    lows, highs = [], []
    for order in _orders(info, st):
        sync = _sync_events(info, order, st)
        with_events = [i for i in order if sync[i]]
        holders = (with_events[:1] or [None]) if serial else with_events + [None]
        for holder in holders:
            coefficient = Counter()
            for (pages, ranges, mode, _), events, i in zip(info, sync, range(len(info))):
                coefficient["c_fixed", mode] += 1
                for _, k in ranges:
                    coefficient["c_dispatch", k] += 1
                first = 1 if holder == i and events else 0
                coefficient["L_first", "block"] += first
                coefficient["L_later", "block"] += len(events) - first
            low, high, why = _bounds(cal, coefficient, read_storage, {}, split or {})
            if why:
                return None
            lows.append(low)
            highs.append(high)
    return min(lows), max(highs)


def lambda_seed(cal, paths, plan, pages, storage, memory, read_storage, tmp_l):
    parts = plan.parts(pages)
    if storage == "squashfs":
        split = SQUASHFS_L[memory]
        pred = compose_lambda(cal, paths, parts, storage, read_storage, {}, split)
        if len(parts) == 1:
            check_split_counts(cal, paths, parts[0], read_storage, plan)
    else:
        split = None
        pred = compose_lambda(cal, paths, parts, storage, read_storage, tmp_l)
        if len(parts) == 1:
            ref = cm.predict_lambda(cal, paths, parts[0][0], parts[0][1], storage, read_storage, tmp_l,
                                    cm.LAMBDA_HINT, s=parts[0][2])
            if ref != pred:
                raise AssertionError(f"compose_lambda differs from predict_lambda: {plan.name} tmp: {pred} {ref}")
    interval = None if None in pred.interval else tuple(pred.interval)
    return {"point": None, "interval": interval, "header_ends": None, "missing": list(pred.missing),
            "t_deliver": lambda_t_deliver(cal, parts, storage, read_storage, split)}


CHECK_L = 5000.0


def check_split_counts(cal, paths, part, read_storage, plan):
    """With L_first = L_later = one value, the split must give predict_lambda's dT for that value."""
    one = {"L_first": (CHECK_L, CHECK_L), "L_later": (CHECK_L, CHECK_L)}
    mine = compose_lambda(cal, paths, [part], "squashfs", read_storage, {}, one)
    ref = cm.predict_lambda(cal, paths, part[0], part[1], "squashfs", read_storage, {"block": CHECK_L},
                            cm.LAMBDA_HINT, s=part[2])
    if mine.missing or ref.missing or any(abs(a - b) > 1e-9 * max(1.0, abs(b))
                                          for a, b in zip(mine.interval, ref.interval)):
        raise AssertionError(f"L_first/L_later split miscounts: {plan.name} squashfs: {mine} {ref}")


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
        missing += [m for m in v["missing"] if m not in missing]
    nnull = sum(v["point"] is None and v["interval"] is None for v in seeds)
    if nnull and nnull < len(seeds):
        missing.append(f"{nnull} of {len(seeds)} seeds have no prediction")
    agg["missing"] = missing
    return agg


def t_deliver_agg(seeds):
    vals = [v["t_deliver"] for v in seeds]
    if any(v is None for v in vals):
        return None
    if isinstance(vals[0], tuple):
        lo, hi = [v[0] for v in vals], [v[1] for v in vals]
        return {"mean": [r3(statistics.fmean(lo)), r3(statistics.fmean(hi))],
                "seed_min": r3(min(lo)), "seed_max": r3(max(hi)), "unit": "us"}
    return {"mean": r3(statistics.fmean(vals)), "seed_min": r3(min(vals)), "seed_max": r3(max(vals)), "unit": "us"}


def ends_of(agg):
    if agg["point"] is not None:
        return agg["point"], agg["point"]
    if agg["interval"] is not None:
        return agg["interval"]
    return None


def best_region(cell):
    """cell: [(family, (lo, hi) or None)] of the request-path plans. prereg/R4.md 最佳區域 (dominance
    of family ranges), with the candidates of R4-amend1 修訂 a."""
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
    """Smallest grid M from which dT > 0 at it and every larger grid M; '>max' if none. A point gives
    one value, an interval early (upper end) and late (lower end). None if any M has no prediction."""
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

    ws_cal = cm.load_workstation_calibration()
    for setting, storage in SETTINGS.items():
        for cfg, config in WS_CONFIGS.items():
            for w in cm.WORKLOADS:
                group = "T2-a" if cfg == "a" else "T2-sleep"
                cell = {(plan, M): [ws_seed(ws_cal, paths[w, s][:M], plan, pages[w, s], storage, config)
                                    for s in cm.SEEDS] for plan in WS_PLANS for M in WS_M}
                records += finish(cell, WS_PLANS, WS_M, lambda plan, M: {
                    "config_id": f"ws/{cfg}/{setting}/{w}/{plan.name}/M{M}", "tier": 2, "group": group,
                    "platform": "workstation", "storage": storage, "setting": setting, "read_path": storage,
                    "cpu_config": cfg, "calibration_config": config, "workload": w})

    lam_cal = cm.load_lambda_calibration()
    tmp_l = tmp_l_miss(lam_cal)
    for storage in LAMBDA_STORAGES:
        for memory in LAMBDA_MEMORY:
            group = {"squashfs": f"T1-sq{memory}", "tmp": "T1-tmp"}[storage]
            for setting, read_storage in SETTINGS.items():
                for w in cm.WORKLOADS:
                    cell = {(plan, M): [lambda_seed(lam_cal, paths[w, s][:M], plan, pages[w, s], storage, memory,
                                                    read_storage, tmp_l) for s in cm.SEEDS]
                            for plan in LAMBDA_PLANS for M in LAMBDA_M}
                    records += finish(cell, LAMBDA_PLANS, LAMBDA_M, lambda plan, M: {
                        "config_id": f"lambda/{storage}/m{memory}/{setting}/{w}/{plan.name}/M{M}", "tier": 1,
                        "group": group, "platform": "lambda", "storage": storage, "setting": setting,
                        "read_path": read_storage, "memory_mb": memory, "workload": w,
                        "c_init": c_init(lam_cal, plan)})
    return records, tmp_l


def c_init(cal, plan):
    key = plan.c_init_key()
    if key is None:
        return {"interval": None, "reason": "hybrid (two hint lists) is not calibrated as a combination"}
    v, why = cm.lambda_c_init(cal, *key)
    return {"interval": None if v is None else [r3(v[0]), r3(v[1])], "reason": why, "key": list(key), "unit": "us"}


def finish(cell, plans, grid, head):
    aggs = {k: aggregate(v) for k, v in cell.items()}
    path_plans = [p for p in plans if p.role == REQUEST_PATH]
    regions = {M: best_region([(p.family, ends_of(aggs[p, M])) for p in path_plans]) for M in grid}
    out = []
    for plan in plans:
        xo = crossover([ends_of(aggs[plan, M]) for M in grid], grid) if plan.role == REQUEST_PATH else None
        for M in grid:
            a, seeds = aggs[plan, M], cell[plan, M]
            rec = head(plan, M)
            rec.update({
                "plan": plan.fields(), "family": plan.family, "role": plan.role, "M": M,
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


def meta(tmp_l):
    return {
        "prereg": PREREG,
        "supersedes": {"fdf8442d9aef20a023485c6cdfa745cfdc9baf7e": "predictions of prereg/R4.md before "
                       "R4-amend1; superseded before any held-out data existed (R4-amend1)"},
        "generator": "model/heldout.py (committed with this file)",
        "model": f"model/costmodel.py at r4-costmodel {INPUTS['model/costmodel.py (r4-costmodel)']}",
        "inputs": INPUTS,
        "lambda_l_miss_us": {
            "squashfs/m128": {"L_first": L_FIRST, "L_later": L_LATER_128},
            "squashfs/m256": {"L_first": L_FIRST, "L_later": [L_FIRST, L_LATER_128]},
            "tmp/m128 and tmp/m256": {k: list(v) for k, v in tmp_l.items()}},
        "first_event_rule": "serial plans: earliest cold block event on the request path; overlap, lead, "
                            "hybrid: union over every attribution (R4-amend1 修訂 b)",
        "best_region": "request-path plans only (no-prefetch, serial per-page, serial chunked); overlap, lead "
                       "and hybrid have role 'interval only', no region and no crossover (R4-amend1 修訂 a)",
        "units": "microseconds; dT = T_baseline - T_plan, > 0 means the plan helps",
        "aggregation": "mean over seeds 1-10 of per-seed predictions (prereg/R4.md)",
        "workstation_calibration": "calibration A + amendment 9 (load_workstation_calibration); "
                                   "configuration a uses calibration u",
        "lambda_calibration": "calibration A + amendments 6, 7, 8; c_warm, c_dispatch, c_fixed over u, b100, b14",
    }


INPUTS = {
    "notes/costmodel-spec.md v18 (main)": "d99daa5406912093fad6353c781bdca1b6e454f8",
    "notes/lambda-lmiss-input.md (main)": "ad4c7f360c733b33f373be57a94aa338ba03a002",
    "CLAUDE.md Decisions (main)": "581b56145db8362315e62a26dde2024f452b808c",
    "model/costmodel.py (r4-costmodel)": "0d997ad8ab3576194dcf5e688da34b3f13698d6f",
    "calibration A results/2026-12-11-46e7a4a-235199cd": "707e73e35cf87ae7d18f654478f7fc14c3b322ab",
    "amendment 6 results/2026-12-13-053827e-219acba9": "16bd022587f36df1db4655d5f1461fb01cca46ff",
    "amendment 7 results/2026-12-18-0a4d402-d6786cb9": "7634453c8f11893449498fb3082d7c379632b3c3",
    "amendment 8 results/2026-12-18-5c9fb41-23daead3": "db75d4db46b732d278bbb387320dcec91a7f72b1",
    "amendment 9 results/2026-12-19-57dee0e-e523dd4d": "ba1035b57751ba48af3abbccd5e474f0b0ec11f1",
    "prereg/drafts/R3.md (r3-overlap)": "01774f322741046bd8c2beeec640be88917466a0",
    "config/r3_dispatch.json (r3-overlap), sha256[:12] 74e8a77ed1bb": "cc622e8dd14050f6c0d4e144334f1d465b257429",
    "prereg/drafts/R2a.md, R2b.md (r2-lambda)": "abbbe00f7805d21cc1cd39cdf4cafa28b7d70b0c",
}

GROUPS = ("T1-sq128", "T1-sq256", "T1-tmp", "T2-a", "T2-sleep")


def summary(records):
    lines = ["# predictions/heldout.json summary (generated by model/heldout.py; prereg/R4.md + R4-amend1.md)", ""]
    lines.append("group\trecords\trequest-path records\tinterval-only records\tdT point\tdT interval\tdT null"
                 "\tcells\tregion determined\tregions (count)")
    for g in GROUPS:
        rs = [r for r in records if r["group"] == g]
        cells = {r["config_id"].rsplit("/", 2)[0] + f"/M{r['M']}": r["best_region"] for r in rs}
        det = Counter(cells.values())
        lines.append(f"{g}\t{len(rs)}\t{sum(r['role'] == REQUEST_PATH for r in rs)}\t"
                     f"{sum(r['role'] == INTERVAL_ONLY for r in rs)}\t"
                     f"{sum(r['dT_point'] is not None for r in rs)}\t{sum(r['dT_interval'] is not None for r in rs)}\t"
                     f"{sum(r['dT_point'] is None and r['dT_interval'] is None for r in rs)}\t{len(cells)}\t"
                     f"{len(cells) - det['undetermined (model)']}\t"
                     + ", ".join(f"{k} {v}" for k, v in sorted(det.items())))
    lines += ["", "# best region per cell (request-path plans); row = platform/storage-or-config/setting/workload,"
                  " '?(...)' = undetermined (model) with its candidates"]
    for g in GROUPS:
        rs = [r for r in records if r["group"] == g]
        grid = sorted({r["M"] for r in rs})
        rows = {}
        for r in rs:
            rows.setdefault(r["config_id"].rsplit("/", 2)[0], {})[r["M"]] = \
                r["best_region"] if r["best_region"] != "undetermined (model)" else \
                "?(" + "|".join(r["best_region_candidates"]) + ")"
        lines.append(f"## {g}")
        for k in sorted(rows):
            lines.append(f"{k}\t" + "\t".join(f"M{M}={rows[k][M]}" for M in grid))
    lines += ["", "# dT per plan, seed mean (us): point, or [lo, hi]; '-' = null; M = 1, 10, 100"]
    for g in GROUPS:
        lines.append(f"## {g}")
        by = {}
        for r in records:
            if r["group"] == g and r["M"] in (1, 10, 100):
                by.setdefault(r["config_id"].rsplit("/", 1)[0], {})[r["M"]] = r

        def f(r):
            if r["dT_point"] is not None:
                return f"{r['dT_point']:.0f}"
            if r["dT_interval"] is not None:
                return f"[{r['dT_interval'][0]:.0f},{r['dT_interval'][1]:.0f}]"
            return "-"
        for k, row in by.items():
            lines.append(f"{k}\t" + "\t".join(f"M{M}={f(row[M])}" for M in (1, 10, 100))
                         + f"\t{row[1]['role']}\tM*={json.dumps(row[1]['crossover_M'])}")
    lines += ["", "# t_deliver (us, seed mean; Lambda [lo, hi]; seed range) per plan, for R2's Lambda L grid"]
    seen = set()
    for r in records:
        k = (r["storage"], r.get("memory_mb"), r["workload"], r["plan"]["name"])
        if r["platform"] != "lambda" or r["setting"] != "harness" or r["M"] != 1 or k in seen:
            continue
        seen.add(k)
        td = r["t_deliver"]
        lines.append(f"{r['storage']}/m{r['memory_mb']}/{r['workload']}/{r['plan']['name']}\t"
                     + (f"{td['mean']}\tseed range [{td['seed_min']}, {td['seed_max']}]" if td else "-"))
    lines += ["", "# null reasons (records)"]
    for m, n in Counter(m for r in records for m in r["missing"]).most_common():
        lines.append(f"{n}\t{m}")
    if not any(r["missing"] for r in records):
        lines.append("none")
    return "\n".join(lines) + "\n"


def main():
    records, tmp_l = run()
    assert len(records) == 3528, len(records)
    assert len({r["config_id"] for r in records}) == len(records)
    OUT.mkdir(exist_ok=True)
    (OUT / "heldout.json").write_text(json.dumps({"meta": meta(tmp_l), "records": records}, indent=1,
                                                 ensure_ascii=False) + "\n")
    (OUT / "summary.txt").write_text(summary(records))
    print(f"{len(records)} records written to {OUT / 'heldout.json'}")


if __name__ == "__main__":
    main()
