#!/usr/bin/env python3
"""Judge the header-readahead probe's raw.csv against H1-H3 of prereg/drafts/R4-calib.md part B.

Written and committed before the probe ran; the rules below are read off H1-H3 as worded there.
Pages 1-12 are the head. H is the plan's hinted page set (empty for baseline).

Case by the hints in pages 1-4:
  N  (no hint in 1-4)       H1: the header pread (first access) is cold; pages 2-4 are resident
                            at their accesses. H2: every access to 5-12 after the first access to
                            page 2 is resident, and 1-12 are resident after the query.
  T  (1 not hinted, m = the smallest hinted page in 2-4)
                            H1: the header pread is cold. H3: pages 2..m-1 are resident at their
                            accesses; the first access to a head page above m that is not hinted
                            is cold (no readahead past m, no async readahead of 5-12).
  O  (page 1 hinted)        H3: the header pread is resident; the first access to a head page not
                            hinted is cold (no readahead at all).
Accesses are checked in order up to and including the first one predicted cold after the header
pread: a cold mmap fault has its own read-around, about which H1-H3 say nothing.
H3_after (cases T and O, only when no access to pages 2-28 was a cold mmap fault, whose 32-page
read-around could reach page 12): the head pages resident after the query are exactly the hinted
ones, page 1, the accessed ones, and in case T pages 2..m-1.

V0 (validity, not a hypothesis): the pages resident in 1-64 before the query are exactly the
hinted pages in 1-64.

Also listed, as the draft asks: for each cold_reads() rule of prereg/design/r3_cumulative_model.py
at r3-overlap (page, readaround, head12), the cells whose predicted miss count for the first op
equals the observed cold events. The path is the distinct pages in the observed access order
(page 1, then root to leaf), which is the B-tree path r3's Tree.path walks; misses() is copied.

  python3 -I model/probes/header_ra_judge.py results/<date>-<sha>-hdrprobe-<hash>
Prints the report and writes it to judge.txt in that directory.
"""
import collections
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from header_ra_probe import plans  # noqa: E402

HEAD = range(1, 13)
RA = 32


def ranges(s):
    out = set()
    for r in s.split():
        a, b = r.split("-")
        out.update(range(int(a), int(b) + 1))
    return out


def accesses(s):
    """'r1:0 r1:1 f2:1 ...' -> [(op, page, resident_before)]"""
    out = []
    for a in s.split():
        p, r = a[1:].split(":")
        out.append((a[0], int(p), int(r)))
    return out


def case(H):
    if 1 in H:
        return "O", None
    hit = sorted(H & {2, 3, 4})
    return ("T", hit[0]) if hit else ("N", None)


def judge(row, H):
    """{hypothesis: (ok, why)} for the hypotheses this cell tests."""
    acc = accesses(row["accesses"])
    c, m = case(H)
    out = {}
    op, p, r = acc[0]
    if (op, p) != ("r", 1):
        return {"V1": (False, f"first access is {op}{p}, not the header pread of page 1")}
    want = 1 if c == "O" else 0
    out["H3" if c == "O" else "H1"] = (r == want, f"header pread resident_before={r}, predicted {want}")

    seen_2 = False
    for op, p, r in acc[1:]:
        if p not in HEAD:
            continue
        if c == "N":
            if p in (1, 2, 3, 4):
                key, want = "H1", 1
            elif seen_2:
                key, want = "H2", 1
            else:
                key, want = None, None
        else:
            resident = p in H or p == 1 or (c == "T" and p < m)
            key, want = "H3", (1 if resident else 0)
        if p == 2:
            seen_2 = True
        if key:
            out.setdefault(key, (True, ""))
            if r != want and out[key][0]:
                out[key] = (False, f"{op}{p} resident_before={r}, predicted {want}")
            if want == 0:
                break
    after = ranges(row["after"]) & set(HEAD)
    if c == "N":
        missing = sorted(set(HEAD) - after)
        ok, why = out.get("H2", (True, ""))
        out["H2"] = (ok and not missing, why if not ok else (f"after query, head pages {missing} not resident" if missing else "1-12 resident after"))
    elif not any(r == 0 and 2 <= p <= 28 for _, p, r in acc[1:]):
        want = (H | {1} | {p for _, p, _ in acc} | (set(range(2, m)) if c == "T" else set())) & set(HEAD)
        if after != want:
            out["H3_after"] = (False, f"head resident after {sorted(after)}, predicted {sorted(want)}")
        else:
            out["H3_after"] = (True, "")
    return out


def misses(paths, resident, model):
    """prereg/design/r3_cumulative_model.py misses() at r3-overlap, unchanged."""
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


def main():
    d = Path(sys.argv[1])
    rows = list(csv.DictReader(open(d / "raw.csv")))
    plan_cache = {}
    lines = []
    say = lines.append

    v0_bad, per_h, fails, rules = [], collections.defaultdict(lambda: [0, 0]), collections.defaultdict(list), collections.Counter()
    by_case = collections.Counter()
    reps = collections.defaultdict(set)
    rule_miss = collections.defaultdict(list)
    for row in rows:
        w, s = row["workload"], int(row["seed"])
        if (w, s) not in plan_cache:
            plan_cache[(w, s)] = plans(w, s)
        H = set() if row["plan"] == "baseline" else set(plan_cache[(w, s)][row["plan"]])
        key = (w, row["plan"], row["delivery"] or "-")
        c, m = case(H)
        by_case[(c, m)] += 1
        if ranges(row["before_1_64"]) != {p for p in H if p <= 64}:
            v0_bad.append((key, s, row["rep"], row["before_1_64"]))
        for h, (ok, why) in sorted(judge(row, H).items()):
            per_h[h][0] += 1
            if ok:
                per_h[h][1] += 1
            else:
                fails[(h, key)].append(f"seed {s} rep {row['rep']} id {row['id']}: {why}")
        reps[(key, s)].add((row["accesses"], " ".join(map(str, sorted(ranges(row["after"]) & set(HEAD))))))
        path = list(dict.fromkeys(p for _, p, _ in accesses(row["accesses"])))
        for model in ("page", "readaround", "head12"):
            pred = misses([path], H, model)[0]
            if pred == int(row["cold_events"]):
                rules[model] += 1
            else:
                rule_miss[model].append((key, s, pred, int(row["cold_events"])))

    say(f"{d.name}: {len(rows)} cells")
    say("cases (by hints in pages 1-4): " + ", ".join(f"{c}{'' if m is None else ' m=' + str(m)}: {n}" for (c, m), n in sorted(by_case.items(), key=str)))
    say(f"V0 hinted pages resident before the query: {len(rows) - len(v0_bad)}/{len(rows)}")
    for k, s, rep, b in v0_bad[:20]:
        say(f"  V0 fail {k} seed {s} rep {rep}: before {b}")
    for h in sorted(per_h):
        n, ok = per_h[h]
        say(f"{h}: {ok}/{n} cells consistent")
    for (h, k), msgs in sorted(fails.items()):
        say(f"  {h} not consistent, workload {k[0]} plan {k[1]} delivery {k[2]}: {len(msgs)} cells")
        for msg in msgs[:3]:
            say(f"    {msg}")
    bad = [(k, s, len(v)) for (k, s), v in sorted(reps.items()) if len(v) > 1]
    say(f"repetitions that differ (access sequence or head residency after): {len(bad)}/{len(reps)} (workload, plan, delivery, seed)")
    for k, s, n in bad[:30]:
        say(f"  {k[0]} {k[1]} {k[2]} seed {s}: {n} distinct outcomes over 3 reps")
    say("cold_reads() rules, first-op miss count equal to observed cold events:")
    for model in ("page", "readaround", "head12"):
        say(f"  {model}: {rules[model]}/{len(rows)}")
        diff = collections.Counter((k, pred, obs) for k, _, pred, obs in rule_miss[model])
        for (k, pred, obs), n in sorted(diff.items(), key=lambda x: (-x[1], str(x[0])))[:8]:
            say(f"    {k[0]} {k[1]} {k[2]}: predicted {pred}, observed {obs} ({n} cells)")
    text = "\n".join(lines) + "\n"
    print(text, end="")
    (d / "judge.txt").write_text(text)


if __name__ == "__main__":
    main()
