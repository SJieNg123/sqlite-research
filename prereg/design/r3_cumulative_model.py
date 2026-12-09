"""Cumulative request latency over the first M queries, per strategy and dispatch mode.

Design-time model for prereg/drafts/R3.md. It reads the database bytes, the committed
traces and frozen unified_v7 plans, and unified_v7 timings (an existing batch). It reads
no data from the R3 batch, which does not exist yet.

Pages: each op is a rowid lookup in the items B-tree (root page 2); its path is page 1
(SQLite reads the header at every statement) plus root-to-leaf. A miss on page p makes
resident either p alone ("page") or the mmap read-around window of RA pages centred on p
("readaround", mm/filemap.c do_sync_mmap_readahead with read_ahead_kb=128). The
calibration table checks both against the major faults unified_v7 measured over the
whole 100,000-op trace. The page model overpredicts them about 18x and is kept only in
that table; curves and classes use the read-around model (decided from the calibration
table alone, before any class was printed).

Cost, per (workload, seed), all from unified_v7 medians of the same seed:
  c_warm   avg_us of Dump per-page (0 major faults over the run)
  F        first_query_us of Dump per-page - c_warm: the first op's fixed cost with every
           page resident (calibration 2 without it: Dump predicted 2 us, measured ~99 us)
  c_miss   (baseline first_query_us - c_warm - F) / baseline misses of op 1
  D(mode)  e2e_warm_us - first_query_us of the plan under that arm
  serial:  cum(M) = D + F + sum_{i<=M} (c_warm + c_miss * misses_i(plan resident at t0))
Known residual (calibration 2): one c_miss for every miss, although a miss whose read-around
window is mostly cached reads less; this overpredicts plans that leave one late miss (C).
  overlap: hints from a helper thread at t0, query starts at once. The model only brackets
           it: lower = plan resident at t0 with D = 0, upper = baseline curve.
  hybrid:  Skel per-page in the foreground, Dump minus Skel in the background. Lower =
           Skel serial cost with Dump resident at t0, upper = Skel serial curve.

Settings (Decision A): "harness" (mmap_size = file size, cache_size=0) uses the read-around
page model above. "sqlite_default" (mmap_size=0, cache_size=-2000) reads through pread;
prereg/design/r3_pread_probe.out measured that a pread miss reads that page only and that
the first op leaves pages 1..12 resident (model "head12", Jaccard >= 0.88 against mincore
at every grid M). The pager keeps every page the first 100 ops read. No sqlite_default
timing exists (Decision A runs that baseline only in the final batch), so it reuses the
harness costs with c_miss scaled by each of C_MISS_SCALE; a class is registered only when
every scale agrees.

Classes use the R2a rule: per M on the grid, R = cum(arm)/cum(ref) - 1 per seed; "increase"
if all 10 seeds > +MARGIN, "decrease" if all < -MARGIN, "within margin" if all |R| < MARGIN,
else "undetermined". A class is registered only when both bracket ends (and, for
sqlite_default, every c_miss scale) give the same class;
otherwise the cell is "undetermined (model)".

Usage: python3 -I prereg/design/r3_cumulative_model.py > prereg/design/r3_cumulative_model.out
"""
import bisect
import csv
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DB = ROOT / "pipeline/preparation/layout_rewriter/runs/test.db"
PAGE = 4096
ITEMS_ROOT = 2
RA = 32
MARGIN = 0.10
GRID = (1, 2, 5, 10, 20, 50, 100)
M_MAX = GRID[-1]
WORKLOADS = ("A", "B", "C")
SEEDS = range(1, 11)
PLANS = {"Skel": "2d", "Skel+10": "2e_K10", "Dump": "2f_slru"}
DUMP_N = {"A": "2f_top28", "B": "2f_top28", "C": "2f_top14"}
SERIAL = {"perpage": "async", "chunked": "async_win"}
C_MISS_SCALE = (0.5, 1.0, 2.0)
SETTINGS = {"harness": ("readaround", (1.0,)), "sqlite_default": ("head12", C_MISS_SCALE)}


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


def misses(paths, resident, model):
    resident, out = set(resident), []
    for pages in paths:
        n = 0
        for p in pages:
            if p in resident:
                continue
            n += 1
            if model == "readaround":
                resident.update(range(max(1, p - RA // 2), p + RA // 2))
            elif model == "head12" and p == 1:
                resident.update(range(1, 13))
            else:
                resident.add(p)
        out.append(n)
    return out


def plan_pages(w, s, stem):
    path = ROOT / f"results/unified_v7/seed{s:02d}/main/work/hotset_{w}_orig_{stem}.csv"
    return [int(r["page_number"]) for r in csv.DictReader(open(path))]


def v7_medians(s):
    cells = {}
    for r in csv.DictReader(open(ROOT / f"results/unified_v7/seed{s:02d}/main/raw.csv")):
        if r["warmup"] == "0":
            cells.setdefault((r["workload"], r["strategy"], r["arm"]), []).append(r)
    med = lambda rows, f: statistics.median(f(r) for r in rows)
    return {k: {"fq": med(v, lambda r: float(r["first_query_us"])),
                "D": med(v, lambda r: float(r["e2e_warm_us"]) - float(r["first_query_us"])),
                "avg": med(v, lambda r: float(r["avg_us"])),
                "majflt": med(v, lambda r: float(r["majflt"]))} for k, v in cells.items()}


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


def build_curves():
    """curves[w, seed, setting, c_miss scale][arm] = cum(1..M_MAX) in us, plus the two calibration tables."""
    tree = Tree(open(DB, "rb"))
    v7 = {s: v7_medians(s) for s in SEEDS}
    curves, calib, calib_fq = {}, [], []
    for w in WORKLOADS:
        for s in SEEDS:
            keys = [int(l.split()[1]) for l in open(ROOT / f"workloads/workload_{w.lower()}_{s}.txt")]
            paths_all = [tree.path(k) for k in keys]
            paths = paths_all[:M_MAX]
            stems = dict(PLANS, **{"Dump-N": DUMP_N[w]})
            plans = {lab: plan_pages(w, s, st) for lab, st in stems.items()}
            t = v7[s]
            base = t[(w, "baseline", "baseline")]
            c_warm = t[(w, "2f_slru", "async")]["avg"]
            F = t[(w, "2f_slru", "async")]["fq"] - c_warm
            for model in ("page", "readaround"):
                full = sum(misses(paths_all, [], model))
                calib.append((w, s, model, full, base["majflt"]))
            c_miss_h = (base["fq"] - c_warm - F) / misses(paths[:1], [], "readaround")[0]
            for lab, pages in plans.items():
                fq_pred = F + c_warm + c_miss_h * misses(paths[:1], pages, "readaround")[0]
                calib_fq.append((w, s, lab, fq_pred, t[(w, stems[lab], "async")]["fq"]))
            for setting, model, k in ((st, mo, k) for st, (mo, ks) in SETTINGS.items() for k in ks):
                c_miss = c_miss_h * k
                C = lambda D, res: curve(D + F, c_warm, c_miss, misses(paths, res, model))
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


def main():
    curves, calib, calib_fq = build_curves()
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
    refs = {"baseline": "baseline", "Skel serial-perpage": "Skel serial-perpage"}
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
                cells, xs = [], []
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


if __name__ == "__main__":
    main()
