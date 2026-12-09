"""Does the init-L grid bracket every plan's send time? (prereg/drafts/R3.md, init-L arms)

The helper sends `bg` with chunked hints, so a plan's send time d is unified_v7's chunked
dispatch, e2e_warm_us - first_query_us under async_win (deliver plus the page-list parse,
the same work the helper does). Per (plan, workload) it takes each seed's median over reps,
then the min and max over seeds.

A grid covers a plan when it has a lead L with 0 < L < d_min (the helper is still sending
when the request starts) and a lead L > d_max (sending finished before the request). L = 0
is in every grid as the overlap arm, so it is not counted as the lower side. The current grid
is the union of the per-plan grids, run for every plan.

Usage: python3 -I prereg/design/r3_lead_grid.py > prereg/design/r3_lead_grid.out
"""
import csv
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SEEDS = range(1, 11)
WORKLOADS = ("A", "B", "C")
PLANS = {"Dump": "2f_slru", "Skel": "2d"}
UNION_MS = (0.04, 0.2, 2, 5)
GRIDS_MS = {"proposed 2026-12-09 (one grid for every plan)": {"Dump": (2, 5, 10), "Skel": (2, 5, 10)},
            "per plan 2026-12-10 (superseded)": {"Dump": (0.2, 2, 5), "Skel": (0.04, 0.2)},
            "union 2026-12-10 (current: every plan, so each L compares all plans)": {"Dump": UNION_MS, "Skel": UNION_MS}}


def send_times_us():
    out = {}
    for s in SEEDS:
        cells = {}
        for r in csv.DictReader(open(ROOT / f"results/unified_v7/seed{s:02d}/main/raw.csv")):
            if r["warmup"] == "0" and r["arm"] == "async_win" and r["strategy"] in PLANS.values():
                d = float(r["e2e_warm_us"]) - float(r["first_query_us"])
                cells.setdefault((r["workload"], r["strategy"]), []).append(d)
        for k, v in cells.items():
            out.setdefault(k, []).append(statistics.median(v))
    return out


def main():
    d = send_times_us()
    print("# chunked send time d (us): per-seed median over reps, then min/median/max over 10 seeds")
    print("plan\tworkload\td_min\td_med\td_max")
    for plan, stem in PLANS.items():
        for w in WORKLOADS:
            v = d[w, stem]
            print(f"{plan}\t{w}\t{min(v):.0f}\t{statistics.median(v):.0f}\t{max(v):.0f}")
    for name, grid in GRIDS_MS.items():
        print()
        print(f"# grid {name}: " + "; ".join(f"{p} L in {{0}} + {{{', '.join(f'{g:g}' for g in g_)}}} ms"
                                             for p, g_ in grid.items()))
        print("plan\tworkload\tL below d_min (excluding 0)\tL above d_max\tcovered")
        bad = 0
        for plan, stem in PLANS.items():
            for w in WORKLOADS:
                lo, hi = min(d[w, stem]) / 1000, max(d[w, stem]) / 1000
                below = [g for g in grid[plan] if 0 < g < lo]
                above = [g for g in grid[plan] if g > hi]
                ok = bool(below and above)
                bad += not ok
                fmt = lambda xs: ",".join(f"{x:g}" for x in xs) or "none"
                print(f"{plan}\t{w}\t{fmt(below)}\t{fmt(above)}\t{'yes' if ok else 'NO'}")
        print(f"# {name}: {'every plan covered' if bad == 0 else f'{bad} (plan, workload) cells not covered'}")


if __name__ == "__main__":
    main()
