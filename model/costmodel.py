"""Predictive cost model for cold-start prefetch (notes/costmodel-spec.md, review item #4).

Data shapes:
  path         pages one rowid lookup reads: page 1 (header), then root-to-leaf from page 2
  plan         the pages a strategy hints, as frozen in a unified_v7 hotset file
  Event        one cold read on the request path: (kind, unit); kind is hdr4, hdr1, page or block
  RULES        what one cold read makes resident, per storage type
  Calibration  medians keyed (quantity, storage, config, k) and c_fixed keyed (warmer mode, config)
  CONFIGS      CPU configuration -> whether the core is busy or asleep before the first query

Subcommands:
  r3        design-time report of prereg/design/r3_cumulative_model.py (spec section 8)
  r2        design-time report of prereg/design/r2_block_model.py (spec section 8)
  insample  spec model with calibration A against unified_v7, an in-sample diagnostic (section 4)

Usage: python3 -I model/costmodel.py {r3,r2,insample}
"""
import bisect
import csv
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Callable, Iterable, NamedTuple, Optional

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "pipeline/preparation/layout_rewriter/runs/test.db"
V7 = ROOT / "results/unified_v7"
CALIBRATION_A = ROOT / "results/2026-12-11-46e7a4a-235199cd/calibration.tsv"
PAGE = 4096
ITEMS_ROOT = 2
RA = 32
SEEDS = range(1, 11)


class Event(NamedTuple):
    kind: str
    unit: int


class Rule(NamedTuple):
    unit: Callable[[int], int]
    fill: Callable[[int], Iterable[int]]
    kind: Callable[[int, set], str]


def _page_kind(p, resident):
    if p != 1:
        return "page"
    return "hdr1" if 2 in resident else "hdr4"


def _page_rule(fill):
    return Rule(lambda p: p, fill, _page_kind)


def _block_rule(shift):
    return Rule(lambda p: (p - 1) * PAGE >> shift, lambda b: (b,), lambda b, resident: "block")


RULES = {
    "page": _page_rule(lambda p: (p,)),
    "readaround": _page_rule(lambda p: range(max(1, p - RA // 2), p + RA // 2)),
    "head12": _page_rule(lambda p: range(1, 13) if p == 1 else (p,)),
    "block128k": _block_rule(17),
    "block1m": _block_rule(20),
}
STORAGE_RULE = {"mmap": "readaround", "pread": "head12"}


def cold_reads(rule, resident, paths):
    """Cold read events of each query in turn, given the pages resident before the first."""
    unit, fill, kind = RULES[rule]
    resident, out = {unit(p) for p in resident}, []
    for pages in paths:
        events = []
        for p in pages:
            u = unit(p)
            if u in resident:
                continue
            events.append(Event(kind(u, resident), u))
            resident.update(fill(u))
        out.append(events)
    return out


def cold_counts(rule, resident, paths):
    return [len(q) for q in cold_reads(rule, resident, paths)]


def varint(b, i):
    v = 0
    for k in range(9):
        c = b[i + k]
        if k == 8:
            return (v << 8) | c
        v = (v << 7) | (c & 0x7F)
        if c < 0x80:
            return v


class Tree:
    def __init__(self, f):
        self.f, self.nodes, self.paths = f, {}, {}

    def node(self, p):
        """(keys, children, rightmost) of an interior page, or None for a leaf."""
        if p not in self.nodes:
            self.f.seek((p - 1) * PAGE)
            d = self.f.read(PAGE)
            if d[0] == 0x0D:
                self.nodes[p] = None
            elif d[0] != 0x05:
                raise ValueError(f"page {p} is type {d[0]:#x}, not a table B-tree page")
            else:
                ptrs = [int.from_bytes(d[12 + 2 * c:14 + 2 * c], "big")
                        for c in range(int.from_bytes(d[3:5], "big"))]
                self.nodes[p] = ([varint(d, q + 4) for q in ptrs],
                                 [int.from_bytes(d[q:q + 4], "big") for q in ptrs],
                                 int.from_bytes(d[8:12], "big"))
        return self.nodes[p]

    def path(self, rowid):
        if rowid not in self.paths:
            pages, p = [1], ITEMS_ROOT
            while (n := self.node(p)) is not None:
                pages.append(p)
                i = bisect.bisect_left(n[0], rowid)
                p = n[1][i] if i < len(n[0]) else n[2]
            self.paths[rowid] = pages + [p]
        return self.paths[rowid]


def trace_paths(tree, w, s, limit=None):
    with open(ROOT / f"workloads/workload_{w.lower()}_{s}.txt") as f:
        lines = f if limit is None else [next(f) for _ in range(limit)]
        return [tree.path(int(l.split()[1])) for l in lines]


def hotset_file(w, s, stem):
    return V7 / f"seed{s:02d}/main/work/hotset_{w}_orig_{stem}.csv"


def plan_pages(w, s, stem):
    pages = []
    with open(hotset_file(w, s, stem)) as f:
        for r in csv.DictReader(f):
            p = int(r["page_number"])
            if int(r["file_offset"]) != (p - 1) * PAGE:
                raise ValueError(f"{f.name}: page {p} at offset {r['file_offset']}")
            pages.append(p)
    return pages


def v7_rows(s):
    """Timed (non-warmup) rows of one seed's main family, by (workload, strategy, arm)."""
    cells = {}
    with open(V7 / f"seed{s:02d}/main/raw.csv") as f:
        for r in csv.DictReader(f):
            if r["warmup"] == "0":
                cells.setdefault((r["workload"], r["strategy"], r["arm"]), []).append(r)
    return cells


class Calibration(NamedTuple):
    median: dict
    c_fixed: dict


def load_calibration(path):
    """Medians of calibration.tsv; None where the cell has no median. L_hdr,1 is calibrated only
    for configurations busy up to the first query (spec section 3, from probe D); in the
    configurations that sleep first it is not calibrated yet (user decision 2026-12-11, pending
    the PI on configuration b), so those cells are None whatever the file holds."""
    median, c_fixed, section = {}, {}, "main"
    for line in Path(path).read_text().splitlines():
        f = line.split("\t")
        if line.startswith("#") or not line.strip():
            section = ("c_fixed" if line.startswith("# c_fixed per") else
                       "main" if line.startswith("# raw.csv") else "other")
        elif section == "main" and f[0] != "quantity":
            median[f[0], f[1], f[2], int(f[3])] = float(f[6]) if f[6] not in ("", "n/a") else None
        elif section == "c_fixed" and f[0] != "mode":
            c_fixed[f[0], f[1]] = float(f[2])
    for (q, storage, config, k) in list(median):
        if q == L_MISS["hdr1"] and CONFIGS[config] == "sleep":
            median[q, storage, config, k] = None
    return Calibration(median, c_fixed)


CONFIGS = {"u": "busy", "u_w100": "sleep", "u_w200": "sleep", "b100": "sleep", "b14": "sleep"}
L_MISS = {"page": "lmiss", "hdr4": "lmiss_hdr4", "hdr1": "lmiss_hdr1"}
C_WARM = {"page": "warm_page", "hdr4": "warm_hdr", "hdr1": "warm_hdr"}
DISPATCH_K = (1, 8, 32)
WARM_CHUNK_PAGES = 32
DELIVERY = ("perpage", "coalesce")


def hint_calls(pages, mode):
    """Pages covered by each hint call, as warmer.c issues them."""
    pages = sorted(set(pages))
    if mode == "perpage":
        return [1] * len(pages)
    if mode != "coalesce":
        raise ValueError(f"unknown delivery mode {mode!r}")
    runs = []
    for p in pages:
        if runs and p == runs[-1][1] + 1:
            runs[-1][1] = p
        else:
            runs.append([p, p])
    calls = []
    for lo, hi in runs:
        n = hi - lo + 1
        calls += [WARM_CHUNK_PAGES] * (n // WARM_CHUNK_PAGES) + [n % WARM_CHUNK_PAGES] * (n % WARM_CHUNK_PAGES > 0)
    return calls


def c_dispatch(cal, k, storage, config):
    if not DISPATCH_K[0] <= k <= DISPATCH_K[-1]:
        raise ValueError(f"c_dispatch is calibrated for k in {DISPATCH_K[0]}..{DISPATCH_K[-1]}, not {k}")
    hi = next(x for x in DISPATCH_K if x >= k)
    lo = max(x for x in DISPATCH_K if x <= k)
    a, b = (cal.median["dispatch", storage, config, x] for x in (lo, hi))
    if a is None or b is None:
        return None
    return a if lo == hi else a + (b - a) * (k - lo) / (hi - lo)


def delivery_cost(cal, pages, mode, storage, config):
    """D(P) on the workstation (U_sync = 0); None when a needed cell is not calibrated."""
    costs = [c_dispatch(cal, k, storage, config) for k in hint_calls(pages, mode)]
    fixed = cal.c_fixed.get((mode, config))
    if fixed is None or None in costs:
        return None
    return fixed + sum(costs)


def event_kinds(events_per_query):
    return Counter(e.kind for q in events_per_query for e in q)


def _dT(cal, K, D, storage, config, hdr1_as, s):
    if D is None:
        return None
    total = -s * D
    for kind, n in K.items():
        if n == 0:
            continue
        cost_kind = hdr1_as if kind == "hdr1" else kind
        l_miss = cal.median.get((L_MISS[cost_kind], storage, config, 1))
        warm = cal.median.get((C_WARM[cost_kind], storage, config, 1))
        if l_miss is None or warm is None:
            return None
        total += n * (l_miss - warm)
    return total


class Prediction(NamedTuple):
    point: Optional[float]
    interval: Optional[tuple]


def predict_dT(cal, baseline_events, plan_events, pages, mode, storage, config, s=1.0):
    """dT = sum over kinds of K_kind * (L_kind - c_warm_kind) - s * D (spec section 2).

    A busy configuration gets a point. A configuration that sleeps before the first query
    gets an interval (hdr1 events costed as hdr1, as hdr4) and no point (spec section 3).
    None marks a value whose calibration cell is missing; no other configuration's value
    stands in for it (spec section 4).
    """
    K = event_kinds(baseline_events)
    K.subtract(event_kinds(plan_events))
    D = delivery_cost(cal, pages, mode, storage, config)
    if CONFIGS[config] == "busy":
        return Prediction(_dT(cal, K, D, storage, config, "hdr1", s), None)
    return Prediction(None, tuple(_dT(cal, K, D, storage, config, h, s) for h in ("hdr1", "hdr4")))


# Design-time (r3) cost source: c_warm, F, c_miss and D(mode) are unified_v7 medians of the
# same seed. In-sample, kept only to reproduce the registered R3 design report; predictions
# use predict_dT with calibration A.

MARGIN = 0.10
GRID = (1, 2, 5, 10, 20, 50, 100)
M_MAX = GRID[-1]
WORKLOADS = ("A", "B", "C")
PLANS = {"Skel": "2d", "Skel+10": "2e_K10", "Dump": "2f_slru"}
DUMP_N = {"A": "2f_top28", "B": "2f_top28", "C": "2f_top14"}
SERIAL = {"perpage": "async", "chunked": "async_win"}
C_MISS_SCALE = (0.5, 1.0, 2.0)
SETTINGS = {"harness": ("readaround", (1.0,)), "sqlite_default": ("head12", C_MISS_SCALE)}


def v7_medians(s):
    med = lambda rows, f: statistics.median(f(r) for r in rows)
    return {k: {"fq": med(v, lambda r: float(r["first_query_us"])),
                "D": med(v, lambda r: float(r["e2e_warm_us"]) - float(r["first_query_us"])),
                "avg": med(v, lambda r: float(r["avg_us"])),
                "majflt": med(v, lambda r: float(r["majflt"]))} for k, v in v7_rows(s).items()}


def curve(D, c_warm, c_miss, miss):
    out, t = [], D
    for m in miss:
        t += c_warm + c_miss * m
        out.append(t)
    return out


def classify(rs):
    if min(rs) > MARGIN:
        return "increase"
    if max(rs) < -MARGIN:
        return "decrease"
    if max(abs(r) for r in rs) < MARGIN:
        return "within margin"
    return "undetermined"


def crossover(arm, ref):
    """Smallest M from which arm < ref at every M' <= M_MAX; None if never."""
    m = None
    for i in range(len(arm) - 1, -1, -1):
        if arm[i] < ref[i]:
            m = i + 1
        else:
            break
    return m


def r3_curves():
    """curves[w, seed, setting, c_miss scale][arm] = cum(1..M_MAX) in us, plus the two calibration tables."""
    tree = Tree(open(DB, "rb"))
    v7 = {s: v7_medians(s) for s in SEEDS}
    curves, calib, calib_fq = {}, [], []
    for w in WORKLOADS:
        for s in SEEDS:
            paths_all = trace_paths(tree, w, s)
            paths = paths_all[:M_MAX]
            stems = dict(PLANS, **{"Dump-N": DUMP_N[w]})
            plans = {lab: plan_pages(w, s, st) for lab, st in stems.items()}
            t = v7[s]
            base = t[(w, "baseline", "baseline")]
            c_warm = t[(w, "2f_slru", "async")]["avg"]
            F = t[(w, "2f_slru", "async")]["fq"] - c_warm
            for model in ("page", "readaround"):
                full = sum(cold_counts(model, [], paths_all))
                calib.append((w, s, model, full, base["majflt"]))
            c_miss_h = (base["fq"] - c_warm - F) / cold_counts("readaround", [], paths[:1])[0]
            for lab, pages in plans.items():
                fq_pred = F + c_warm + c_miss_h * cold_counts("readaround", pages, paths[:1])[0]
                calib_fq.append((w, s, lab, fq_pred, t[(w, stems[lab], "async")]["fq"]))
            for setting, model, k in ((st, mo, k) for st, (mo, ks) in SETTINGS.items() for k in ks):
                c_miss = c_miss_h * k
                C = lambda D, res: curve(D + F, c_warm, c_miss, cold_counts(model, res, paths))
                cv = {"baseline": C(0.0, [])}
                for lab, pages in plans.items():
                    for mode, arm in SERIAL.items():
                        cv[f"{lab} serial-{mode}"] = C(t[(w, stems[lab], arm)]["D"], pages)
                    cv[f"{lab} overlap@lo"] = C(0.0, pages)
                    cv[f"{lab} overlap@hi"] = cv["baseline"]
                skel_D = t[(w, "2d", "async")]["D"]
                cv["Dump hybrid@lo"] = C(skel_D, plans["Dump"] + plans["Skel"])
                cv["Dump hybrid@hi"] = cv["Skel serial-perpage"]
                curves[w, s, setting, k] = cv
    return curves, calib, calib_fq


def report_r3():
    curves, calib, calib_fq = r3_curves()
    print("# calibration: major faults over the whole 100,000-op trace, model vs unified_v7 baseline median")
    print("workload\tmodel\tpredicted(min/med/max)\tmeasured(min/med/max)")
    for w in WORKLOADS:
        for model in ("page", "readaround"):
            rows = [c for c in calib if c[0] == w and c[2] == model]
            f = lambda v: f"{min(v):.0f}/{statistics.median(v):.0f}/{max(v):.0f}"
            print(f"{w}\t{model}\t{f([r[3] for r in rows])}\t{f([r[4] for r in rows])}")

    print()
    print("# calibration 2: first-query latency (us) of each plan under per-page delivery, model vs unified_v7")
    print("workload\tplan\tpredicted(min/med/max)\tmeasured(min/med/max)\tmedian |pred/meas - 1|")
    for w in WORKLOADS:
        for lab in ("Skel", "Skel+10", "Dump-N", "Dump"):
            rows = [c for c in calib_fq if c[0] == w and c[2] == lab]
            f = lambda v: f"{min(v):.0f}/{statistics.median(v):.0f}/{max(v):.0f}"
            err = statistics.median(abs(r[3] / r[4] - 1) for r in rows)
            print(f"{w}\t{lab}\t{f([r[3] for r in rows])}\t{f([r[4] for r in rows])}\t{err:.2f}")

    arms = [a for a in curves["A", 1, "harness", 1.0] if not a.endswith("@hi") and a != "baseline"]
    refs = ("baseline", "Skel serial-perpage")
    print()
    print("# cumulative latency (us), median over seeds, c_miss scale 1")
    print("setting\tworkload\tarm\t" + "\t".join(f"M={m}" for m in GRID))
    for setting in SETTINGS:
        for w in WORKLOADS:
            cv1 = curves[w, 1, setting, 1.0]
            for a in ["baseline"] + [x for x in cv1 if x != "baseline"]:
                vals = [statistics.median(curves[w, s, setting, 1.0][a][m - 1] for s in SEEDS) for m in GRID]
                print(f"{setting}\t{w}\t{a}\t" + "\t".join(f"{v:.0f}" for v in vals))

    print()
    print("# registered classes (R vs reference, all 10 seeds, margin 0.10)")
    print("setting\tworkload\treference\tarm\t" + "\t".join(f"M={m}" for m in GRID)
          + "\tcrossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends)")
    for setting, scales, w in ((st, ks, w) for st, (_, ks) in SETTINGS.items() for w in WORKLOADS):
        for ref in refs:
            for a in arms:
                name = a.removesuffix("@lo")
                if name.startswith("Skel serial-perpage") and ref != "baseline":
                    continue
                ends = [a, a.replace("@lo", "@hi")] if a.endswith("@lo") else [a]
                cells = []
                for m in GRID:
                    cls = {classify([curves[w, s, setting, k][e][m - 1] / curves[w, s, setting, k][ref][m - 1] - 1
                                     for s in SEEDS])
                           for k in scales for e in ends}
                    cells.append(cls.pop() if len(cls) == 1 else "undetermined (model)")
                fx = lambda x: ">100" if x is None else str(x)
                spans = []
                for e in ends:
                    xs = sorted((crossover(curves[w, s, setting, k][e], curves[w, s, setting, k][ref])
                                 for k in scales for s in SEEDS), key=lambda x: M_MAX + 1 if x is None else x)
                    spans.append(f"{fx(xs[0])}/{fx(xs[len(xs) // 2])}/{fx(xs[-1])}")
                xr = spans[0] if len(spans) == 1 else f"bracket lo {spans[0]}, hi {spans[1]}"
                print(f"{setting}\t{w}\t{ref}\t{name}\t" + "\t".join(cells) + f"\t{xr}")


# Design-time (r2) block model: every cold block on the request path costs the same; the
# handle's open during init has already read page 1's block.

R2_BLOCKS = {"1MB": "block1m", "128KB": "block128k"}
R2_MEASURED = "128KB"
R2_LABELS = ("baseline", "Skel", "Skel+10", "Dump-N", "Dump")


def report_r2():
    tree = Tree(open(DB, "rb"))
    print("block\tworkload\tlabel\tdelivery_blocks(min/med/max)\tquery_blocks(min/med/max)\ttotal(min/med/max)\tpath_depth")
    totals = {}
    for name, rule in R2_BLOCKS.items():
        unit = RULES[rule].unit
        for w in WORKLOADS:
            stems = dict(PLANS, **{"Dump-N": DUMP_N[w]})
            for label in R2_LABELS:
                d, q, t, depth = [], [], [], set()
                for s in SEEDS:
                    first = trace_paths(tree, w, s, limit=1)
                    depth.add(len(first[0]) - 1)
                    plan = [] if label == "baseline" else plan_pages(w, s, stems[label])
                    deliver = {unit(p) for p in plan} - {unit(1)}
                    query = cold_counts(rule, [1] + plan, first)[0]
                    d.append(len(deliver)), q.append(query), t.append(len(deliver) + query)
                fmt = lambda v: f"{min(v)}/{statistics.median(v)}/{max(v)}"
                print(f"{name}\t{w}\t{label}\t{fmt(d)}\t{fmt(q)}\t{fmt(t)}\t{sorted(depth)}")
                totals[name, w, label] = t
    print()
    print("prediction\tblock\tworkload\tlabel\tR_pred(min/med/max)\tclass")
    for name in R2_BLOCKS:
        for w in WORKLOADS:
            for label in R2_LABELS[1:]:
                r = [s / b - 1 for s, b in zip(totals[name, w, label], totals[name, w, "baseline"])]
                tag = "registered" if name == R2_MEASURED else "reference"
                print(f"{tag}\t{name}\t{w}\t{label}\t{min(r):.2f}/{statistics.median(r):.2f}/{max(r):.2f}\t{classify(r)}")


INSAMPLE_WORKLOADS = ("A", "B", "C", "C_hit")
INSAMPLE_ARMS = {"async": "perpage", "async_win": "coalesce"}
INSAMPLE_NOT_MODELLED = {"pread": "synchronous oracle, not a hint",
                         "async_bulk": "one call per run, k > 32 is not calibrated"}
INSAMPLE_STORAGE, INSAMPLE_CONFIG, INSAMPLE_M = "mmap", "u", 1


def insample_rows(cal):
    """Per (workload, strategy, arm): per-seed (predicted dT, measured dT), or the reason there is none."""
    tree, rule = Tree(open(DB, "rb")), STORAGE_RULE[INSAMPLE_STORAGE]
    rows, skipped = {}, {}
    for s in SEEDS:
        cells = v7_rows(s)
        e2e = lambda key: statistics.median(float(r["e2e_warm_us"]) for r in cells[key])
        for w in INSAMPLE_WORKLOADS:
            paths = trace_paths(tree, w, s, limit=INSAMPLE_M)
            base_events = cold_reads(rule, [], paths)
            for (cw, strategy, arm) in sorted(cells):
                if cw != w or strategy == "baseline":
                    continue
                if arm in INSAMPLE_NOT_MODELLED:
                    skipped[w, strategy, arm] = INSAMPLE_NOT_MODELLED[arm]
                    continue
                if not hotset_file(w, s, strategy).exists():
                    skipped[w, strategy, arm] = "plan page set not committed under results/unified_v7"
                    continue
                pages = plan_pages(w, s, strategy)
                pred = predict_dT(cal, base_events, cold_reads(rule, pages, paths), pages,
                                  INSAMPLE_ARMS[arm], INSAMPLE_STORAGE, INSAMPLE_CONFIG).point
                meas = e2e((w, "baseline", "baseline")) - e2e((w, strategy, arm))
                rows.setdefault((w, strategy, arm), []).append((pred, meas))
    return rows, skipped


def report_insample():
    rows, skipped = insample_rows(load_calibration(CALIBRATION_A))
    sign = lambda x: (x > 0) - (x < 0)
    print("# IN-SAMPLE DIAGNOSTIC (spec section 4). Not used to fit or adjust any value.")
    print("# Calibration A was measured 2026-12-10/11; unified_v7 ran 2026-10-08. This machine is known to")
    print("# drift between batches (CLAUDE.md), so the two sides were not measured in the same machine state.")
    print(f"# Model: spec section 2 with calibration A ({CALIBRATION_A.relative_to(ROOT)}),")
    print(f"# storage {INSAMPLE_STORAGE} (rule {STORAGE_RULE[INSAMPLE_STORAGE]}), configuration {INSAMPLE_CONFIG}, "
          f"M = {INSAMPLE_M}, s = 1.")
    print("# Measured dT per seed = median e2e_warm_us of baseline - median e2e_warm_us of the arm (timed reps).")
    print("# dT in us, medians over seeds; error = predicted - measured per seed; sign = seeds where both agree.")
    print("workload\tstrategy\tarm\tseeds\tpredicted dT\tmeasured dT\tmedian signed error\tsign agreement")
    agree_all = agree_seeds = seeds = 0
    for (w, strategy, arm), pairs in sorted(rows.items(), key=lambda kv: (INSAMPLE_WORKLOADS.index(kv[0][0]), kv[0][1:])):
        if any(p is None for p, _ in pairs):
            skipped[w, strategy, arm] = "a calibration cell the prediction needs is not calibrated"
            continue
        agree = sum(sign(p) == sign(m) for p, m in pairs)
        agree_all += agree == len(pairs)
        agree_seeds += agree
        seeds += len(pairs)
        med = lambda v: f"{statistics.median(v):.1f}"
        print(f"{w}\t{strategy}\t{arm}\t{len(pairs)}\t{med([p for p, _ in pairs])}\t{med([m for _, m in pairs])}"
              f"\t{med([p - m for p, m in pairs])}\t{agree}/{len(pairs)}")
    compared = len(rows) - sum(k in skipped for k in rows)
    print()
    print("# summary (counts only)")
    print(f"cells compared\t{compared}")
    print(f"cells where every seed agrees in sign\t{agree_all}")
    print(f"seed-level sign agreements\t{agree_seeds}/{seeds}")
    print(f"cells not modelled\t{len(skipped)}")
    print()
    print("# not modelled")
    print("reason\tarm\tworkload\tstrategies")
    groups = {}
    for (w, strategy, arm), reason in skipped.items():
        groups.setdefault((reason, arm, w), []).append(strategy)
    for (reason, arm, w), strategies in sorted(groups.items()):
        print(f"{reason}\t{arm}\t{w}\t{' '.join(sorted(strategies))}")


REPORTS = {"r3": report_r3, "r2": report_r2, "insample": report_insample}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in REPORTS:
        sys.exit(f"usage: python3 -I model/costmodel.py {{{','.join(REPORTS)}}}")
    REPORTS[sys.argv[1]]()
