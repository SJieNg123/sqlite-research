#!/usr/bin/env python3
"""Post-hoc description of the header-readahead probe (written after reading its judge.txt).

Not a test of anything registered: H1-H3 were judged by header_ra_judge.py, committed before the
run. This script only describes what the judge left open, on the same data:

1. Cells whose hints in pages 1-4 are exactly {2}: are pages 3-4 resident after the query, against
   whether any access after the header pread was cold.
2. A candidate cold_reads() rule read off the observations ("kernel"), counted against observed
   cold events next to r3's "readaround": a miss on page 1 (header pread) makes pages 1-4 resident,
   or page 1 alone when any of 2-4 is hinted; when none of 2-4 is hinted, the first access to page
   2 adds 5-12 (async readahead); any other miss makes the 32 pages from max(1, p-16) resident
   (mm/filemap.c do_sync_mmap_readahead: ra->start = max(0, index - ra_pages/2)). It is fitted in
   sample and would need a held-out check before cold_reads() uses it.

  python3 -I model/probes/header_ra_posthoc.py results/<date>-<sha>-hdrprobe-<hash>
Prints the description and writes it to posthoc.txt in that directory.
"""
import collections
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from header_ra_judge import accesses, misses, ranges  # noqa: E402
from header_ra_probe import plans  # noqa: E402

RA = 32


def kernel_misses(path, H):
    res, n, marked = set(H), 0, False
    for p in path:
        if p in res:
            if p == 2 and marked:
                res.update(range(5, 13))
                marked = False
            continue
        n += 1
        if p == 1:
            if H & {2, 3, 4}:
                res.add(1)
            else:
                res.update(range(1, 5))
                marked = True
        else:
            start = max(1, p - RA // 2)
            res.update(range(start, start + RA))
    return n


def main():
    d = Path(sys.argv[1])
    rows = list(csv.DictReader(open(d / "raw.csv")))
    pc, t34, match, diff = {}, collections.Counter(), collections.Counter(), collections.Counter()
    for r in rows:
        w, s = r["workload"], int(r["seed"])
        if (w, s) not in pc:
            pc[(w, s)] = plans(w, s)
        H = set() if r["plan"] == "baseline" else set(pc[(w, s)][r["plan"]])
        acc = accesses(r["accesses"])
        if H & {1, 2, 3, 4} == {2}:
            later_cold = any(x == 0 for _, _, x in acc[2:])
            t34[("pages 3-4 resident after" if ranges(r["after"]) & {3, 4} else "pages 3-4 not resident after",
                 "a cold access after the header pread" if later_cold else "no cold access after the header pread")] += 1
        path = list(dict.fromkeys(p for _, p, _ in acc))
        obs = int(r["cold_events"])
        for name, pred in (("kernel", kernel_misses(path, H)), ("readaround", misses([path], H, "readaround")[0])):
            if pred == obs:
                match[name] += 1
            else:
                diff[(name, w, s, r["plan"], pred, obs)] += 1
    out = [f"{d.name}: {len(rows)} cells (post-hoc, in sample)",
           "1. hints in pages 1-4 exactly {2}:"]
    out += [f"   {n} cells: {a}, {b}" for (a, b), n in sorted(t34.items())]
    out.append("2. first-op cold events, rule prediction equal to observed:")
    for name in ("kernel", "readaround"):
        out.append(f"   {name}: {match[name]}/{len(rows)}")
        for (n_, w, s, plan, pred, obs), n in sorted(diff.items()):
            if n_ == name:
                out.append(f"     {w} seed {s} {plan}: predicted {pred}, observed {obs} ({n} cells)")
    text = "\n".join(out) + "\n"
    print(text, end="")
    (d / "posthoc.txt").write_text(text)


if __name__ == "__main__":
    main()
