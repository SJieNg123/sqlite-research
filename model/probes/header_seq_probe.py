#!/usr/bin/env python3
"""Held-out check of the header cold-read rule (prereg/drafts/R4-calib.md part C; spec section 3).

Records, for the first M queries of every workload instance run in order on one handle, which
pages SQLite finds resident at each access and which are cold, under no hints and under every
frozen unified_v7 plan of that instance plus layers_5 and layers_92. Residency and cold-read
events only; it times nothing. The rule under test and its judgement are in header_seq_judge.py.

  header_seq_probe.py plan     print the cells and their count; runs nothing
  scripts/bench_lock.sh python3 -I model/probes/header_seq_probe.py run
                               probe every cell; refuses unless this process holds the bench lock,
                               on a dirty tree, with a stale binary, or when the results directory
                               already exists
The binary is header_ra_probe.py's (build there).
"""
import argparse
import csv
import datetime
import glob
import hashlib
import json
import os
import random
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from header_ra_probe import (BIN, BUILD, DB, DB_SHA256_PREFIX, ROOT, SRC, WARMER,  # noqa: E402
                             layers, private_copy, refuse_warm_env)
from run_calib import BENCH_CPUS, holds_bench_lock, sh  # noqa: E402

DESIGN = {
    "workloads": ["A", "B", "C", "C_hit"],
    "seeds": list(range(1, 11)),
    "M": 100,
    "layers": [5, 92],
    "deliveries": ["perpage"],
    "reps": 3,
    "seed": 20261211,
}


def config_hash():
    return hashlib.sha256(json.dumps(DESIGN, sort_keys=True).encode()).hexdigest()[:8]


def first_ids(w, s, m):
    out = []
    for line in open(ROOT / f"workloads/workload_{w.lower()}_{s}.txt"):
        parts = line.split()
        if not parts or parts[0].startswith("#"):
            continue
        if parts[0] != "read":
            sys.exit(f"header_seq_probe: workload {w} seed {s} op {len(out) + 1} is {parts[0]}, not read")
        out.append(int(parts[1]))
        if len(out) == m:
            return out
    sys.exit(f"header_seq_probe: workload {w} seed {s} has fewer than {m} ops")


def all_plans(w, s):
    """{label: pages}: every frozen unified_v7 plan of this instance, plus layers."""
    out = {}
    for f in sorted(glob.glob(str(ROOT / f"results/unified_v7/seed{s:02d}/*/work/hotset_{w}_orig_*.csv"))):
        stem = re.search(rf"hotset_{w}_orig_(.+)\.csv$", f).group(1)
        out.setdefault(stem, [int(r["page_number"]) for r in csv.DictReader(open(f))])
    for n in DESIGN["layers"]:
        out[f"layers_{n}"] = layers(n)
    return out


def cells():
    """[(w, s, label, pages or None, delivery or None, rep)] in a seeded shuffled order."""
    out = []
    for w in DESIGN["workloads"]:
        for s in DESIGN["seeds"]:
            for rep in range(1, DESIGN["reps"] + 1):
                out.append((w, s, "baseline", None, None, rep))
                for label, pages in all_plans(w, s).items():
                    for d in DESIGN["deliveries"]:
                        out.append((w, s, label, pages, d, rep))
    random.Random(DESIGN["seed"]).shuffle(out)
    return out


def cmd_plan(_):
    cs = cells()
    by = {}
    for w, _, label, _, d, _ in cs:
        by[(w, label, d)] = by.get((w, label, d), 0) + 1
    print("workload\tplan\tdelivery\tcells (seeds x reps)")
    for k in sorted(by, key=lambda k: (k[0], k[1], k[2] or "")):
        print(f"{k[0]}\t{k[1]}\t{k[2] or '-'}\t{by[k]}")
    print(f"# {len(cs)} cells x {DESIGN['M']} queries; config hash {config_hash()}")


def parse(text):
    """[(op, id, accesses, cold_pages, rows, majflt)], before_1_64, after, resident_after_reset."""
    ops = []
    for block in re.split(r"^op (?=\d+ id=)", text, flags=re.M)[1:]:
        head = re.match(r"(\d+) id=(-?\d+)", block)
        done = re.search(r"^op_done rc=(\d+) rows=(\d+) majflt=(\d+)", block, re.M)
        if done is None or done[1] != "101":
            raise ValueError(f"op {head[1]} did not finish with SQLITE_DONE")
        acc = [(m[0], int(m[1]), int(m[2])) for m in
               re.findall(r"^access (\w+) page=(\d+) off=\d+ len=\d+ resident_before=(-?\d+)$", block, re.M)]
        seen, cold = set(), []
        for _, p, r in acc:
            if p not in seen and r == 0:
                cold.append(p)
            seen.add(p)
        ops.append((int(head[1]), int(head[2]), " ".join(f"{o[0]}{p}:{r}" for o, p, r in acc),
                    " ".join(map(str, cold)), int(done[2]), int(done[3])))
    before = re.search(r"^resident_1_64_before_query(.*)$", text, re.M).group(1).strip()
    after = re.search(r"^resident_after_query(.*)$", text, re.M).group(1).strip()
    reset = int(re.search(r"resident_after_reset=(\d+)", text)[1])
    return ops, before, after, reset


def cmd_run(_):
    if os.sched_getaffinity(0) != BENCH_CPUS:
        sys.exit("header_seq_probe: CPU mask is not 8-15; run under scripts/bench_lock.sh")
    refuse_warm_env("header_seq_probe")
    if not holds_bench_lock():
        sys.exit("header_seq_probe: this process does not hold the bench lock; run under scripts/bench_lock.sh")
    if sh("git", "status", "--porcelain", "--untracked-files=no"):
        sys.exit("header_seq_probe: the working tree has uncommitted changes")
    if not BIN.exists() or BIN.stat().st_mtime < SRC.stat().st_mtime:
        sys.exit("header_seq_probe: the probe binary is missing or older than its source; run header_ra_probe.py build")
    db_sha = hashlib.sha256(DB.read_bytes()).hexdigest()
    if not db_sha.startswith(DB_SHA256_PREFIX):
        sys.exit(f"header_seq_probe: {DB} sha256 {db_sha[:8]} is not {DB_SHA256_PREFIX}")
    day = datetime.date.today().isoformat()
    out = ROOT / "results" / f"{day}-{sh('git', 'rev-parse', '--short=7', 'HEAD')}-hdrseq-{config_hash()}"
    out.mkdir(parents=True, exist_ok=False)
    copy = BUILD / "copy.db"
    private_copy(DB, copy)
    lists = BUILD / "lists"
    lists.mkdir(exist_ok=True)
    (out / "env.txt").write_text("".join(f"{k}={v}\n" for k, v in {
        "date_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "git_sha": sh("git", "rev-parse", "HEAD"), "config_hash": config_hash(),
        "design": json.dumps(DESIGN, sort_keys=True), "db_sha256": db_sha,
        "probe_c_sha256": hashlib.sha256(SRC.read_bytes()).hexdigest(),
        "warmer_bin_sha256": hashlib.sha256(WARMER.read_bytes()).hexdigest(),
        "copy_fs": sh("findmnt", "-no", "SOURCE,FSTYPE", "-T", str(copy)),
        "read_ahead_kb": Path("/sys/block/nvme1n1/queue/read_ahead_kb").read_text().strip(),
        "kernel": os.uname().release, "reset": "per file on the private copy (madvise + POSIX_FADV_DONTNEED)",
    }.items()))
    env = dict(os.environ, PROBE_WARMER=str(WARMER))
    idsf = lists / "ids.txt"
    with open(out / "raw.csv", "w", newline="") as f, open(out / "cells.csv", "w", newline="") as g:
        wr = csv.writer(f)
        wr.writerow(["workload", "seed", "plan", "delivery", "rep", "op", "id", "accesses", "cold_pages",
                     "cold_events", "rows", "majflt"])
        wc = csv.writer(g)
        wc.writerow(["workload", "seed", "plan", "delivery", "rep", "before_1_64", "after", "resident_after_reset"])
        for i, (w, s, label, pages, d, rep) in enumerate(cells()):
            idsf.write_text("".join(f"{x}\n" for x in first_ids(w, s, DESIGN["M"])))
            args = [str(BIN), str(copy), f"@{idsf}", label]
            if pages is not None:
                lp = lists / "plan.csv"
                with open(lp, "w") as lf:
                    lf.write("page_number,file_offset\n" + "".join(f"{p},{(p - 1) * 4096}\n" for p in sorted(pages)))
                args += [str(lp), d]
            r = subprocess.run(args, capture_output=True, text=True, env=env)
            if r.returncode != 0:
                sys.exit(f"header_seq_probe: cell {i} {w} {s} {label} {d} failed: {r.stderr.strip()}")
            ops, before, after, reset = parse(r.stdout)
            if len(ops) != DESIGN["M"]:
                sys.exit(f"header_seq_probe: cell {i} {w} {s} {label}: {len(ops)} ops, not {DESIGN['M']}")
            for op, qid, acc, cold, rows, majflt in ops:
                wr.writerow([w, s, label, d or "", rep, op, qid, acc, cold, len(cold.split()), rows, majflt])
            wc.writerow([w, s, label, d or "", rep, before, after, reset])
    copy.unlink()
    print(f"done: {out.relative_to(ROOT)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("plan", cmd_plan), ("run", cmd_run)):
        sub.add_parser(name).set_defaults(fn=fn)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
