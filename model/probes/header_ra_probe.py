#!/usr/bin/env python3
"""Systematic header-readahead probe (prereg/drafts/R4-calib.md, part B; spec section 3).

Records, for the first query of every workload instance, which pages SQLite finds resident
at each access and which are cold, under no hints and under every frozen unified_v7 plan that
hints any of pages 1-12, plus layers_5 and layers_92. Residency and cold-read events only; it
times nothing.

  header_ra_probe.py build     compile readaround_probe against the harness's sqlite3.c
  header_ra_probe.py plan      print the cells and their count; runs nothing
  scripts/bench_lock.sh python3 -I model/probes/header_ra_probe.py run
                               probe every cell; refuses unless this process holds the bench lock,
                               on a dirty tree, with a stale binary, or when the results directory
                               already exists

Plans are read as cold_reads() reads them (prereg/design/r3_cumulative_model.py plan_pages):
results/unified_v7/seed<s>/<family>/work/hotset_<W>_orig_<stem>.csv. layers_<N> has no
per-seed file; it is the first N interior pages in file-offset order of classify_before.csv,
the rule of run_experiment.select_pages. That function is not imported, because its
load_classify resolves a pointer to an absolute path of another machine.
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
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "model/microbench"))
from run_calib import BENCH_CPUS, holds_bench_lock, sh  # noqa: E402

SRC = HERE / "readaround_probe.c"
SQLITE = ROOT / "pipeline/engine/benchmark_harness"
BUILD = ROOT / "model/microbench/build/probe"
BIN = BUILD / "probe"
DB = ROOT / "pipeline/preparation/layout_rewriter/runs/test.db"
DB_SHA256_PREFIX = "2504a6b1"
WARMER = ROOT / "pipeline/engine/prefetch_warmer/src/warmer"
CLASSIFY = ROOT / "pipeline/preparation/layout_rewriter/runs/classify_before.csv"
HEAD = set(range(1, 13))

DESIGN = {
    "workloads": ["A", "B", "C", "C_hit"],
    "seeds": list(range(1, 11)),
    "layers": [5, 92],
    "deliveries": ["perpage", "coalesce"],
    "reps": 3,
    "seed": 20261210,
}


def config_hash():
    return hashlib.sha256(json.dumps(DESIGN, sort_keys=True).encode()).hexdigest()[:8]


def layers(n):
    rows = csv.DictReader(open(CLASSIFY))
    interior = sorted((int(r["file_offset"]), int(r["page_number"])) for r in rows if r["page_type"].startswith("interior"))
    return sorted(pn for _, pn in interior[:n])


def first_id(w, s):
    for line in open(ROOT / f"workloads/workload_{w.lower()}_{s}.txt"):
        parts = line.split()
        if parts and not parts[0].startswith("#"):
            if parts[0] != "read":
                sys.exit(f"header_ra_probe: workload {w} seed {s} starts with {parts[0]}, not read")
            return int(parts[1])
    sys.exit(f"header_ra_probe: workload {w} seed {s} is empty")


def plans(w, s):
    """{label: pages} for every plan of this instance that hints a page in 1-12, plus layers."""
    out = {}
    for f in sorted(glob.glob(str(ROOT / f"results/unified_v7/seed{s:02d}/*/work/hotset_{w}_orig_*.csv"))):
        stem = re.search(rf"hotset_{w}_orig_(.+)\.csv$", f).group(1)
        pages = [int(r["page_number"]) for r in csv.DictReader(open(f))]
        if HEAD & set(pages):
            out.setdefault(stem, pages)
    for n in DESIGN["layers"]:
        out[f"layers_{n}"] = layers(n)
    return out


def cells():
    """[(w, s, id, label, pages or None, delivery or None, rep)] in a seeded shuffled order."""
    out = []
    for w in DESIGN["workloads"]:
        for s in DESIGN["seeds"]:
            qid = first_id(w, s)
            for rep in range(1, DESIGN["reps"] + 1):
                out.append((w, s, qid, "baseline", None, None, rep))
                for label, pages in plans(w, s).items():
                    for d in DESIGN["deliveries"]:
                        out.append((w, s, qid, label, pages, d, rep))
    random.Random(DESIGN["seed"]).shuffle(out)
    return out


def private_copy(src, dst):
    """Copy the DB and fsync the copy, so that no page of it is dirty when the first cell resets
    it (POSIX_FADV_DONTNEED leaves dirty pages resident; amendment 3)."""
    shutil.copyfile(src, dst)
    fd = os.open(dst, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def refuse_warm_env(prog):
    warm = sorted(k for k in os.environ if k.startswith("WARM_"))
    if warm:
        sys.exit(f"{prog}: the environment sets {', '.join(warm)}; unset them (the probe clears them too)")


def cmd_build(_):
    BUILD.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cc", "-O2", "-Wall", "-Wextra", f"-I{SQLITE}", "-o", str(BIN), str(SRC),
                    str(SQLITE / "sqlite3.c"), "-lpthread", "-ldl", "-lm"], check=True)
    print(f"built {BIN.relative_to(ROOT)}")


def cmd_plan(_):
    cs = cells()
    by = {}
    for w, s, _, label, _, d, _ in cs:
        by[(w, label, d)] = by.get((w, label, d), 0) + 1
    print("workload\tplan\tdelivery\tcells (seeds x reps)")
    for k in sorted(by, key=lambda k: (k[0], k[1], k[2] or "")):
        print(f"{k[0]}\t{k[1]}\t{k[2] or '-'}\t{by[k]}")
    print(f"# {len(cs)} cells; config hash {config_hash()}")


def parse(text):
    """The probe's output: residency before the query, the access sequence, majflt, residency after.
    step_rc 101 (SQLITE_DONE) is a lookup of a key above max(id): workload C's high-key reads, whose
    first op is such a key in seeds 3, 4, 8, 9 and 10. It walks root to leaf like any lookup."""
    step = re.search(r"^step_rc=(\d+) majflt=(\d+)", text, re.M)
    if step is None or step[1] not in ("100", "101"):
        raise ValueError(f"the query did not finish with SQLITE_ROW or SQLITE_DONE: {step and step[0]}")
    accesses = [(m[0], int(m[1]), int(m[2])) for m in
                re.findall(r"^access (\w+) page=(\d+) off=\d+ len=\d+ resident_before=(-?\d+)$", text, re.M)]
    seen, cold = set(), []
    for _, p, r in accesses:
        if p not in seen and r == 0:
            cold.append(p)
        seen.add(p)
    return {
        "resident_after_reset": int(re.search(r"resident_after_reset=(\d+)", text)[1]),
        "before_1_64": re.search(r"^resident_1_64_before_query(.*)$", text, re.M).group(1).strip(),
        "accesses": " ".join(f"{op[0]}{p}:{r}" for op, p, r in accesses),
        "cold_pages": " ".join(map(str, cold)),
        "cold_events": len(cold),
        "step_rc": int(step[1]),
        "majflt": int(step[2]),
        "after": re.search(r"^resident_after_query(.*)$", text, re.M).group(1).strip(),
    }


def cmd_run(_):
    if os.sched_getaffinity(0) != BENCH_CPUS:
        sys.exit("header_ra_probe: CPU mask is not 8-15; run under scripts/bench_lock.sh")
    refuse_warm_env("header_ra_probe")
    if not holds_bench_lock():
        sys.exit("header_ra_probe: this process does not hold the bench lock; run under scripts/bench_lock.sh")
    if sh("git", "status", "--porcelain", "--untracked-files=no"):
        sys.exit("header_ra_probe: the working tree has uncommitted changes")
    if not BIN.exists() or BIN.stat().st_mtime < SRC.stat().st_mtime:
        sys.exit("header_ra_probe: the probe binary is missing or older than its source; run build")
    db_sha = hashlib.sha256(DB.read_bytes()).hexdigest()
    if not db_sha.startswith(DB_SHA256_PREFIX):
        sys.exit(f"header_ra_probe: {DB} sha256 {db_sha[:8]} is not {DB_SHA256_PREFIX}")
    day = datetime.date.today().isoformat()
    out = ROOT / "results" / f"{day}-{sh('git', 'rev-parse', '--short=7', 'HEAD')}-hdrprobe-{config_hash()}"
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
    fields = ["workload", "seed", "id", "plan", "delivery", "rep", "hinted_head", "before_1_64",
              "accesses", "cold_pages", "cold_events", "step_rc", "majflt", "after", "resident_after_reset"]
    env = dict(os.environ, PROBE_WARMER=str(WARMER))
    with open(out / "raw.csv", "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=fields)
        wr.writeheader()
        for i, (w, s, qid, label, pages, d, rep) in enumerate(cells()):
            args = [str(BIN), str(copy), str(qid), label]
            if pages is not None:
                lp = lists / "plan.csv"
                with open(lp, "w") as lf:
                    lf.write("page_number,file_offset\n" + "".join(f"{p},{(p - 1) * 4096}\n" for p in sorted(pages)))
                args += [str(lp), d]
            r = subprocess.run(args, capture_output=True, text=True, env=env)
            if r.returncode != 0:
                sys.exit(f"header_ra_probe: cell {i} {w} {s} {label} {d} failed: {r.stderr.strip()}")
            row = dict(workload=w, seed=s, id=qid, plan=label, delivery=d or "", rep=rep,
                       hinted_head=" ".join(map(str, sorted(HEAD & set(pages or [])))), **parse(r.stdout))
            wr.writerow(row)
    copy.unlink()
    print(f"done: {out.relative_to(ROOT)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("build", cmd_build), ("plan", cmd_plan), ("run", cmd_run)):
        sub.add_parser(name).set_defaults(fn=fn)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
