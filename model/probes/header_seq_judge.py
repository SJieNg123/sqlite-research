#!/usr/bin/env python3
"""Judge the held-out header probe (prereg/drafts/R4-calib.md part C) against the header rule.

Written and committed before the probe runs. The rule under test is kernel_misses of
model/probes/header_ra_posthoc.py at 5a550b4, written from part B's data, carried over a sequence
of queries by keeping its resident set and its page-2 mark from one query to the next:
  a miss on page 1 (header pread) makes pages 1-4 resident, or page 1 alone when any of 2-4 is
  hinted; when none of 2-4 is hinted, the next access to page 2 adds 5-12; any other miss makes
  the 32 pages from max(1, p-16) resident.
Each query's path is the distinct pages of its observed accesses, in order.

Gates (the verdict is withheld when one fails, and the failure is reported):
  D  the data is the registered design: the cells of raw.csv and of cells.csv are exactly those of
     header_seq_probe.cells() (1,170), each with queries 1..M once; part B's raw.csv holds exactly
     the cells of header_ra_probe.cells() (1,980); so the held-out pairs are all of them. Added
     before any part C data existed, after interrogate showed an empty or partial directory passed.
  Z  no page of the private copy was resident after the reset, in every part C cell and every row
     of the part B directory given (when it records it): amendment 3, after a part B rerun's first
     cell found the copy's last-written pages still resident
  E  kernel_seq on one query equals kernel_misses on every cell of part B (the rule is the frozen one)
  V0 the pages resident in 1-64 before the first query are exactly the hinted pages in 1-64
  R  query 1 of every (workload, seed, plan) also probed in part B has B's perpage access sequence
     (the multi-query mode of readaround_probe did not change what query 1 does)
Held-out pairs: (cell, query) for queries 2..M of every plan, and query 1 of the plans part B did
not probe (leaf_freq_K10, leaf_rand_K10). Query 1 of the other plans is in sample and only listed.
Verdict: "passed" if the rule's cold-read count equals the observed one in every held-out pair;
otherwise "not passed". Either way, also listed: mismatches by (workload, plan, query range, sign),
repetitions that differ, and per cell the cumulative cold reads over queries 1..M for M in r3's
grid, for this rule and for r3's readaround, as the largest absolute difference from observed.
No rule is changed and judged again on this data.
Fallback, registered before the run (prereg/drafts/R4-calib.md part C): if the verdict is not
"passed", cold_reads() for the mmap setting keeps r3's readaround. Its error rate is reported
here either way: the share of (cell, query) pairs whose predicted cold count differs from the
observed one, on part B (query 1) and on part C (held-out pairs, and in-sample pairs).

  python3 -I model/probes/header_seq_judge.py results/<date>-<sha>-hdrseq-<hash> results/<B dir>
Prints the report and writes it to judge.txt in the first directory.
"""
import collections
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from header_ra_judge import accesses, misses, ranges  # noqa: E402
from header_ra_posthoc import RA, kernel_misses  # noqa: E402
from header_ra_probe import cells as b_cells  # noqa: E402
from header_ra_probe import plans as b_plans  # noqa: E402
from header_seq_probe import DESIGN, all_plans  # noqa: E402
from header_seq_probe import cells as c_cells  # noqa: E402

GRID = (1, 2, 5, 10, 20, 50, 100)
B_ONLY_HELD_OUT = {"leaf_freq_K10", "leaf_rand_K10"}


def kernel_seq(paths, H):
    res, marked, out = set(H), False, []
    for path in paths:
        n = 0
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
        out.append(n)
    return out


def path_of(acc_str):
    return list(dict.fromkeys(p for _, p, _ in accesses(acc_str)))


def main():
    d, bdir = Path(sys.argv[1]), Path(sys.argv[2])
    lines = []
    say = lines.append

    # E: the sequence form reduces to the frozen rule on part B's cells.
    b_rows = list(csv.DictReader(open(bdir / "raw.csv")))
    bpc, e_bad, b_acc = {}, 0, {}
    for r in b_rows:
        w, s = r["workload"], int(r["seed"])
        if (w, s) not in bpc:
            bpc[(w, s)] = b_plans(w, s)
        H = set() if r["plan"] == "baseline" else set(bpc[(w, s)][r["plan"]])
        path = path_of(r["accesses"])
        e_bad += kernel_seq([path], H)[0] != kernel_misses(path, H)
        if r["delivery"] in ("", "perpage"):
            b_acc.setdefault((w, s, r["plan"]), set()).add(r["accesses"])

    b_ra_bad = sum(misses([path_of(r["accesses"])], set() if r["plan"] == "baseline"
                          else set(bpc[(r["workload"], int(r["seed"]))][r["plan"]]), "readaround")[0]
                   != int(r["cold_events"]) for r in b_rows)
    rows = list(csv.DictReader(open(d / "raw.csv")))
    cells = list(csv.DictReader(open(d / "cells.csv")))
    pc = {}

    def H_of(w, s, plan):
        if (w, s) not in pc:
            pc[(w, s)] = all_plans(w, s)
        return set() if plan == "baseline" else set(pc[(w, s)][plan])

    v0_bad = [c for c in cells
              if ranges(c["before_1_64"]) != {p for p in H_of(c["workload"], int(c["seed"]), c["plan"]) if p <= 64}]

    by_cell = collections.defaultdict(list)
    for r in rows:
        by_cell[(r["workload"], int(r["seed"]), r["plan"], r["delivery"], r["rep"])].append(r)
    r_bad, held, held_ok, ins, ins_ok = [], 0, 0, 0, 0
    ra_held_bad = ra_ins_bad = 0
    mism = collections.Counter()
    cum_diff = {"kernel": [], "readaround": []}
    reps = collections.defaultdict(set)
    for (w, s, plan, dl, rep), ops in sorted(by_cell.items()):
        ops.sort(key=lambda r: int(r["op"]))
        H = H_of(w, s, plan)
        paths = [path_of(r["accesses"]) for r in ops]
        obs = [int(r["cold_events"]) for r in ops]
        pred = {"kernel": kernel_seq(paths, H), "readaround": misses(paths, H, "readaround")}
        reps[(w, s, plan, dl)].add(tuple(r["accesses"] for r in ops))
        if (w, s, plan) in b_acc and ops[0]["accesses"] not in b_acc[(w, s, plan)]:
            r_bad.append((w, s, plan, rep, ops[0]["accesses"], sorted(b_acc[(w, s, plan)])))
        for i, (p_, o_) in enumerate(zip(pred["kernel"], obs), start=1):
            ra_wrong = pred["readaround"][i - 1] != o_
            if i >= 2 or plan in B_ONLY_HELD_OUT:
                ra_held_bad += ra_wrong
                held += 1
                held_ok += p_ == o_
                if p_ != o_:
                    rng = "query 1" if i == 1 else ("queries 2-10" if i <= 10 else "queries 11-100")
                    mism[(w, plan, rng, "rule above observed" if p_ > o_ else "rule below observed")] += 1
            else:
                ra_ins_bad += ra_wrong
                ins += 1
                ins_ok += p_ == o_
        for name in pred:
            cum_diff[name].append(max(abs(sum(pred[name][:m]) - sum(obs[:m])) for m in GRID if m <= len(obs)))

    def key(w, s, plan, dl, rep):
        return (w, int(s), plan, dl or "", int(rep))
    want_c = collections.Counter(key(w, s, label, dl, rep) for w, s, label, _, dl, rep in c_cells())
    got_raw = collections.Counter(key(*k) for k in by_cell)
    got_cells = collections.Counter(key(c["workload"], c["seed"], c["plan"], c["delivery"], c["rep"]) for c in cells)
    bad_ops = [k for k, ops in by_cell.items() if sorted(int(r["op"]) for r in ops) != list(range(1, DESIGN["M"] + 1))]
    want_b = collections.Counter((w, s, label, dl or "", rep) for w, s, _, label, _, dl, rep in b_cells())
    got_b = collections.Counter((r["workload"], int(r["seed"]), r["plan"], r["delivery"], int(r["rep"])) for r in b_rows)
    d_problems = []
    if got_raw != want_c:
        d_problems.append(f"raw.csv cells: {sum(got_raw.values())} present, {sum((want_c - got_raw).values())} missing, "
                          f"{sum((got_raw - want_c).values())} not in the design")
    if got_cells != want_c:
        d_problems.append(f"cells.csv rows: {sum(got_cells.values())} present, {sum((want_c - got_cells).values())} missing, "
                          f"{sum((got_cells - want_c).values())} not in the design")
    if bad_ops:
        d_problems.append(f"{len(bad_ops)} cells without queries 1..{DESIGN['M']} exactly once")
    if got_b != want_b:
        d_problems.append(f"part B raw.csv: {sum(got_b.values())} rows, design {sum(want_b.values())}")
    z_c = [c for c in cells if int(c.get("resident_after_reset") or 0) != 0]
    z_b = [r for r in b_rows if "resident_after_reset" in r and int(r["resident_after_reset"]) != 0]
    z_known = bool(cells) and "resident_after_reset" in cells[0]
    gates = {"D": not d_problems, "Z": z_known and not z_c and not z_b, "E": e_bad == 0, "V0": not v0_bad,
             "R": not r_bad}
    say(f"{d.name}: {len(by_cell)} cells, {len(rows)} (cell, query) pairs; part B from {bdir.name}")
    say(f"D  data is the registered design ({sum(want_c.values())} cells x {DESIGN['M']} queries, part B "
        f"{sum(want_b.values())} cells): {'yes' if not d_problems else 'no'}")
    for msg in d_problems:
        say(f"   D fail: {msg}")
    say(f"Z  whole file cold after the reset: part C {len(cells) - len(z_c)}/{len(cells)} cells"
        + ("" if z_known else " (cells.csv has no resident_after_reset column)")
        + (f"; part B {len(b_rows) - len(z_b)}/{len(b_rows)} rows" if b_rows and "resident_after_reset" in b_rows[0]
           else "; part B directory does not record it"))
    for c in z_c[:10]:
        say(f"   Z fail {c['workload']} seed {c['seed']} {c['plan']} rep {c['rep']}: {c['resident_after_reset']} pages")
    say(f"E  kernel_seq equals kernel_misses on part B: {len(b_rows) - e_bad}/{len(b_rows)}")
    say(f"V0 hinted pages resident before query 1: {len(cells) - len(v0_bad)}/{len(cells)}")
    for c in v0_bad[:10]:
        say(f"   V0 fail {c['workload']} seed {c['seed']} {c['plan']} rep {c['rep']}: {c['before_1_64']}")
    in_b = sum((k[0], k[1], k[2]) in b_acc for k in by_cell)
    say(f"R  query 1 access sequence as in part B: {in_b - len(r_bad)}/{in_b} cells whose plan B also probed")
    for w, s, plan, rep, a, b in r_bad[:10]:
        say(f"   R fail {w} seed {s} {plan} rep {rep}: {a} | B: {b}")
    say(f"held-out pairs where the rule's cold reads equal observed: {held_ok}/{held}")
    say(f"in-sample pairs (query 1 of plans probed in B), listed only: {ins_ok}/{ins}")
    if all(gates.values()):
        say(f"VERDICT: {'passed' if held_ok == held else 'not passed'}")
    else:
        say(f"VERDICT: withheld, gate(s) failed: {', '.join(k for k, v in gates.items() if not v)}")
    def rate(bad, n):
        return f"{bad}/{n} ({bad / n:.2%})" if n else f"{bad}/0"
    say("fallback readaround, error rate (pairs whose predicted cold count differs from observed): "
        f"part B {rate(b_ra_bad, len(b_rows))}; part C held-out {rate(ra_held_bad, held)}, in-sample {rate(ra_ins_bad, ins)}")
    say("mismatches (held-out), by workload, plan, query range, sign:")
    for (w, plan, rng, sign), n in sorted(mism.items(), key=lambda x: (-x[1], x[0])):
        say(f"   {w} {plan} {rng}: {sign}, {n} pairs")
    bad = [k for k, v in sorted(reps.items()) if len(v) > 1]
    say(f"repetitions that differ (any query's access sequence): {len(bad)}/{len(reps)} (workload, seed, plan, delivery)")
    for k in bad[:20]:
        say(f"   {k}")
    for name in ("kernel", "readaround"):
        c = collections.Counter(cum_diff[name])
        say(f"cumulative cold reads over queries 1..M (M in {GRID}), largest |predicted - observed| per cell, {name}: "
            + ", ".join(f"{k}: {v} cells" for k, v in sorted(c.items())))
    text = "\n".join(lines) + "\n"
    print(text, end="")
    (d / "judge.txt").write_text(text)


if __name__ == "__main__":
    main()
