"""Known limit of the mmap fallback rule (readaround, r3's 32-page window) on part C, described only.

Counts the (cell, query) pairs where readaround's cold-read count differs from the observed one, by
workload, query position, sign and page range, and the error the rule makes in K = baseline cold reads
- plan cold reads, cumulative over queries 1..M, for every plan cell against the same repetition of
the seed's baseline. No verdict, no rule change (user 2026-12-11).

    python3 -I model/probes/readaround_limits.py results/<C dir>    # writes <C dir>/readaround_limits.txt
"""
import collections
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from header_ra_judge import misses  # noqa: E402
from header_ra_posthoc import RA  # noqa: E402
from header_seq_judge import B_ONLY_HELD_OUT, GRID, path_of  # noqa: E402
from header_seq_mismatch import observed_cold  # noqa: E402
from header_seq_probe import all_plans  # noqa: E402


def readaround_cold_pages(paths, H):
    """misses(paths, H, "readaround") with the pages it calls cold per query."""
    res, out = set(H), []
    for path in paths:
        cold = []
        for p in path:
            if p in res:
                continue
            cold.append(p)
            res.update(range(max(1, p - RA // 2), p + RA // 2))
        out.append(cold)
    return out


def qpos(i):
    return "query 1" if i == 1 else "queries 2-10" if i <= 10 else "queries 11-29" if i < 30 else "queries 30-100"


def main():
    d = Path(sys.argv[1])
    by, pc = collections.defaultdict(list), {}
    for r in csv.DictReader(open(d / "raw.csv")):
        by[(r["workload"], int(r["seed"]), r["plan"], r["delivery"], r["rep"])].append(r)
    groups = {"held-out": collections.Counter(), "in-sample": collections.Counter()}
    n = collections.Counter()
    cum = {}
    for (w, s, plan, dl, rep), ops in sorted(by.items()):
        ops.sort(key=lambda r: int(r["op"]))
        if (w, s) not in pc:
            pc[(w, s)] = all_plans(w, s)
        H = set() if plan == "baseline" else set(pc[(w, s)][plan])
        paths = [path_of(r["accesses"]) for r in ops]
        pred = readaround_cold_pages(paths, H)
        assert [len(x) for x in pred] == misses(paths, H, "readaround")
        c, acc = 0, {}
        for i, (r, pr) in enumerate(zip(ops, pred), start=1):
            ob = observed_cold(r["accesses"])
            part = "held-out" if i >= 2 or plan in B_ONLY_HELD_OUT else "in-sample"
            n[part] += 1
            if len(pr) != len(ob):
                diff = set(pr) ^ set(ob)
                groups[part][(w, qpos(i), "rule above observed" if len(pr) > len(ob) else "rule below observed",
                              "pages 1-12" if max(diff) <= 12 else "pages > 12")] += 1
            c += len(pr) - len(ob)
            if i in GRID:
                acc[i] = c
        cum[(w, s, plan, rep)] = acc

    out = []
    say = out.append
    for part in ("held-out", "in-sample"):
        tot = sum(groups[part].values())
        say(f"{part}: {tot}/{n[part]} pairs ({tot / n[part]:.2%}) where readaround's cold-read count differs")
        for k, v in sorted(groups[part].items()):
            say(f"   {k[0]}, {k[1]}, {k[2]}, differing pages in {k[3]}: {v}")
    say("\nerror in K = (baseline - plan) cold reads over queries 1..M, rule minus observed, per plan cell vs the "
        "same repetition of its baseline (> 0: K too large, the saving overestimated; < 0: underestimated)")
    plans = [k for k in cum if k[2] != "baseline"]
    for M in GRID:
        c = collections.Counter()
        for w, s, plan, rep in plans:
            e = cum[(w, s, "baseline", rep)][M] - cum[(w, s, plan, rep)][M]
            if e:
                c[(w, e)] += 1
        exact = len(plans) - sum(c.values())
        say(f"   M={M}: exact {exact}/{len(plans)}; " + (", ".join(f"{w} {e:+d}: {v}" for (w, e), v in sorted(c.items()))
                                                     or "no errors"))
    text = "\n".join(out) + "\n"
    print(text, end="")
    (d / "readaround_limits.txt").write_text(text)


if __name__ == "__main__":
    main()
