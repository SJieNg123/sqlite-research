"""Freeze everything the R2 handler selects from into one JSON bundle.

Plans are the committed unified_v7 hotsets, under the paper's Table 2 labels.
The first query of each (workload, seed) is the first op of its committed trace,
with the oracle digest computed here by the same oracle.py the handler uses.
queries holds the first QUERIES_MAX ops of each trace the same way, for the M axis
(R3 plan points run the first M of them in one invocation); every one must be a read.
Every source file's sha256 is recorded, so a bundle names exactly what it froze.
It refuses a database other than the pinned one, any input that differs from
HEAD, and any plan offset outside the database.

cold_sentinel_offset is the last index-leaf page in no plan. Every workload is a
rowid point read and never touches an index B-tree, so the handler can probe it
to see whether a /tmp copy is cold without warming anything a request reads.

Usage: python3 -I deployment/lambda/r2/make_bundle.py <out.json>
"""
import csv
import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "deployment/openwhisk/action"))
import oracle  # noqa: E402

DB = ROOT / "pipeline/preparation/layout_rewriter/runs/test.db"
DB_SHA256 = "2504a6b15f4b202b11234549ab1d46e22eb808e0b03a5731236083122237fdd1"
CLASSIFY = ROOT / "pipeline/preparation/layout_rewriter/runs/classify_before.csv"
WORKLOADS = ("A", "B", "C")
SEEDS = range(1, 11)
# Table 2 label -> unified_v7 hotset stem. Dump-N is the matched budget of Skel+10:
# 28 pages on the 100K workloads, 14 on Tail-Mixed (tools/matched_budget.py).
STEMS = {"Skel": "2d", "Skel+10": "2e_K10", "Dump": "2f_slru"}
DUMP_N = {"A": "2f_top28", "B": "2f_top28", "C": "2f_top14"}
QUERIES_MAX = 100   # the largest M of R2a (M in {1, 10, 100})


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def plan(w, seed, stem, sources):
    path = ROOT / f"results/unified_v7/seed{seed:02d}/main/work/hotset_{w}_orig_{stem}.csv"
    rel = str(path.relative_to(ROOT))
    sources[rel] = sha256(path)
    offsets = [int(r["file_offset"]) for r in csv.DictReader(open(path))]
    size = DB.stat().st_size
    if any(o % 4096 or not 0 <= o < size for o in offsets) or len(set(offsets)) != len(offsets):
        raise SystemExit(f"{rel}: offsets not unique 4 KB pages inside the database")
    return {"stem": stem, "source": rel, "offsets": offsets}


def first_op(w, seed, conn, sources):
    path = ROOT / f"workloads/workload_{w.lower()}_{seed}.txt"
    rel = str(path.relative_to(ROOT))
    sources[rel] = sha256(path)
    with open(path) as f:
        op, key = f.readline().split()
    if op != "read":
        raise SystemExit(f"{rel}: first op is {op}, not read")
    hit, digest = oracle.digest_payload(*oracle.run_read_payload(conn, int(key)))
    return {"key": int(key), "expected_hit": hit, "expected_digest": digest}


def first_ops(w, seed, conn, n):
    """The first n ops of the trace with their oracle digests (the trace is already in sources)."""
    path = ROOT / f"workloads/workload_{w.lower()}_{seed}.txt"
    out = []
    with open(path) as f:
        for line in f:
            op, key = line.split()[:2]
            if op != "read":
                raise SystemExit(f"{path.relative_to(ROOT)}: op {len(out) + 1} is {op}, not read")
            hit, digest = oracle.digest_payload(*oracle.run_read_payload(conn, int(key)))
            out.append({"key": int(key), "expected_hit": hit, "expected_digest": digest})
            if len(out) == n:
                return out
    raise SystemExit(f"{path.relative_to(ROOT)}: fewer than {n} ops")


def main(out):
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()
    db_sha = sha256(DB)
    if db_sha != DB_SHA256:
        raise SystemExit(f"{DB} sha256 {db_sha} is not the pinned {DB_SHA256}")
    sources = {str(CLASSIFY.relative_to(ROOT)): sha256(CLASSIFY)}
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    plans, first, queries = {}, {}, {}
    for w in WORKLOADS:
        plans[w], first[w], queries[w] = {}, {}, {}
        for s in SEEDS:
            stems = dict(STEMS, **{"Dump-N": DUMP_N[w]})
            plans[w][str(s)] = {label: plan(w, s, stem, sources) for label, stem in stems.items()}
            first[w][str(s)] = first_op(w, s, conn, sources)
            queries[w][str(s)] = first_ops(w, s, conn, QUERIES_MAX)
            if queries[w][str(s)][0] != first[w][str(s)]:
                raise SystemExit(f"{w}/{s}: queries[0] differs from first_query")
    in_plans = {o for w in plans.values() for s in w.values() for p in s.values() for o in p["offsets"]}
    sentinel = max(int(r["file_offset"]) for r in csv.DictReader(open(CLASSIFY))
                   if r["page_type"] == "leaf_index" and int(r["file_offset"]) not in in_plans)
    dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--", str(DB), *sources],
                           capture_output=True, text=True, check=True).stdout
    if dirty:
        raise SystemExit(f"inputs differ from HEAD:\n{dirty}")
    bundle = {"schema": 3, "repository_head": head, "cold_sentinel_offset": sentinel,
              "db": {"source": str(DB.relative_to(ROOT)), "sha256": db_sha,
                     "size": DB.stat().st_size},
              "labels": ["baseline", "Skel", "Skel+10", "Dump-N", "Dump"],
              "plans": plans, "first_query": first, "queries": queries, "sources": sources}
    with open(out, "w") as f:
        json.dump(bundle, f, indent=1, sort_keys=True)
    print(f"wrote {out}: {len(sources)} sources, db {bundle['db']['sha256'][:12]}")


if __name__ == "__main__":
    main(sys.argv[1])
