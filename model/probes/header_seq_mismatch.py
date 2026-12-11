"""Part C held-out mismatches, described only (user 2026-12-11: no verdict, no rule change).

For every held-out (cell, query) pair where the frozen kernel rule's cold-read count differs from the
observed count, compares the pages: which pages the rule calls cold that were resident, and which
were cold that the rule calls resident. Reports how those pairs and pages spread over query position,
plan, workload, seed, repetition, and page range (header range 1-4, its async readahead 5-12, the
rest of the first 64 pages, the rest of the file), and each page's distance from the nearest earlier
cold read of the same cell.

    python3 -I model/probes/header_seq_mismatch.py results/<C dir>   # writes <C dir>/mismatch.txt
"""

import collections
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from header_ra_judge import accesses  # noqa: E402
from header_ra_posthoc import RA  # noqa: E402
from header_seq_judge import B_ONLY_HELD_OUT, kernel_seq, path_of  # noqa: E402
from header_seq_probe import all_plans  # noqa: E402


def kernel_cold_pages(paths, H):
    """kernel_seq with the same state changes, returning the set of pages it calls cold per query."""
    res, marked, out = set(H), False, []
    for path in paths:
        cold = []
        for p in path:
            if p in res:
                if p == 2 and marked:
                    res.update(range(5, 13))
                    marked = False
                continue
            cold.append(p)
            if p == 1:
                if H & {2, 3, 4}:
                    res.add(1)
                else:
                    res.update(range(1, 5))
                    marked = True
            else:
                start = max(1, p - RA // 2)
                res.update(range(start, start + RA))
        out.append(cold)
    return out


def observed_cold(acc):
    first = {}
    for _, p, r in accesses(acc):
        first.setdefault(p, r)
    return [p for p, r in first.items() if r == 0]


def page_range(p):
    return "1-4" if p <= 4 else "5-12" if p <= 12 else "13-64" if p <= 64 else ">64"


def family(plan):
    return plan.split("_")[0] if not plan.startswith(("leaf_", "layers_")) else plan.rsplit("_", 1)[0]


def qbin(i):
    return "2-10" if i <= 10 else f"{(i - 1) // 10 * 10 + 1}-{(i - 1) // 10 * 10 + 10}"


def main():
    d = Path(sys.argv[1])
    rows = list(csv.DictReader(open(d / "raw.csv")))
    pc, by_cell = {}, collections.defaultdict(list)
    for r in rows:
        by_cell[(r["workload"], int(r["seed"]), r["plan"], r["delivery"], r["rep"])].append(r)

    held = collections.Counter()
    pairs, pages = [], []
    for (w, s, plan, dl, rep), ops in sorted(by_cell.items()):
        ops.sort(key=lambda r: int(r["op"]))
        if (w, s) not in pc:
            pc[(w, s)] = all_plans(w, s)
        H = set() if plan == "baseline" else set(pc[(w, s)][plan])
        paths = [path_of(r["accesses"]) for r in ops]
        pred = kernel_cold_pages(paths, H)
        assert [len(x) for x in pred] == kernel_seq(paths, H)
        earlier_cold = []
        for i, (r, pr) in enumerate(zip(ops, pred), start=1):
            ob = observed_cold(r["accesses"])
            assert len(ob) == int(r["cold_events"])
            if i >= 2 or plan in B_ONLY_HELD_OUT:
                held[(w, plan, qbin(i) if i >= 2 else "1")] += 1
                if len(pr) != len(ob):
                    sign = "above" if len(pr) > len(ob) else "below"
                    pairs.append((w, s, plan, rep, i, sign))
                    for p in set(pr) ^ set(ob):
                        near = min(earlier_cold, key=lambda q: abs(p - q)) if earlier_cold else None
                        pages.append((w, s, plan, rep, i, p, "rule cold, observed resident" if p in pr
                                      else "observed cold, rule resident", None if near is None else p - near))
            earlier_cold += ob

    out = []
    say = out.append
    n_held = sum(held.values())
    say(f"{d.name}: {len(pairs)} of {n_held} held-out pairs whose count differs (rule above observed "
        f"{sum(x[5] == 'above' for x in pairs)}, below {sum(x[5] == 'below' for x in pairs)}); "
        f"{len(pages)} pages differ in them. Described only: no verdict, no rule change.")

    def table(title, keyf, denom=None):
        say(f"\n{title}")
        c = collections.Counter(keyf(x) for x in pairs)
        for k, v in sorted(c.items(), key=lambda kv: (-kv[1], str(kv[0]))):
            say(f"   {k}: {v}" + (f" of {denom(k)} held-out pairs" if denom else ""))

    qtot = collections.Counter()
    for (w, plan, q), v in held.items():
        qtot[q] += v
    table("pairs by query position", lambda x: qbin(x[4]) if x[4] >= 2 else "1", lambda k: qtot[k])
    ptot = collections.Counter()
    for (w, plan, q), v in held.items():
        ptot[plan] += v
    table("pairs by plan", lambda x: x[2], lambda k: ptot[k])
    ftot = collections.Counter()
    for k, v in ptot.items():
        ftot[family(k)] += v
    table("pairs by plan family", lambda x: family(x[2]), lambda k: ftot[k])
    table("pairs by workload and sign", lambda x: (x[0], x[5]))
    table("pairs by (workload, seed)", lambda x: (x[0], x[1]))
    cells = collections.Counter((x[0], x[1], x[2]) for x in pairs)
    reps = {k: len({x[3] for x in pairs if (x[0], x[1], x[2]) == k}) for k in cells}
    say(f"\n(workload, seed, plan) with a mismatch: {len(cells)}; in how many of the 3 repetitions: "
        + ", ".join(f"{n}: {sum(v == n for v in reps.values())}" for n in (1, 2, 3)))
    for k, v in sorted(cells.items(), key=lambda kv: (-kv[1], kv[0])):
        say(f"   {k}: {v} pairs, {reps[k]} repetitions")

    say("\ndiffering pages by page range and direction")
    c = collections.Counter((page_range(x[5]), x[6]) for x in pages)
    for k, v in sorted(c.items()):
        say(f"   {k}: {v}")
    say("\ndiffering pages in the header range 1-12, by page")
    c = collections.Counter((x[5], x[6]) for x in pages if x[5] <= 12)
    for k, v in sorted(c.items()):
        say(f"   page {k[0]} {k[1]}: {v}")
    say("\ndiffering pages: distance from the nearest earlier cold read of the same cell (page - that page), "
        "binned by 16 pages")
    c = collections.Counter((x[6], "none earlier" if x[7] is None else (x[7] // 16) * 16) for x in pages)
    for k, v in sorted(c.items(), key=lambda kv: (kv[0][0], str(kv[0][1]))):
        say(f"   {k[0]}, [{k[1]}, {k[1] + 16 if k[1] != 'none earlier' else ''}): {v}"
            if k[1] != "none earlier" else f"   {k[0]}, none earlier: {v}")
    say("\nper (workload, seed): query positions and pages that differ, plans affected of the seed's plans")
    allp = collections.defaultdict(set)
    for (w, s, plan, dl, rep) in by_cell:
        allp[(w, s)].add(plan)
    ws = collections.defaultdict(lambda: (set(), set(), set()))
    for w, s, plan, rep, i, p, _, _ in pages:
        q, pg, pl = ws[(w, s)]
        q.add(i), pg.add(p), pl.add(plan)
    for k, (q, pg, pl) in sorted(ws.items()):
        say(f"   {k}: queries {sorted(q)}, pages {sorted(pg)}, {len(pl)} of {len(allp[k])} plans")
    text = "\n".join(out) + "\n"
    print(text, end="")
    (d / "mismatch.txt").write_text(text)


if __name__ == "__main__":
    main()
