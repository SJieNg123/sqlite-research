#!/usr/bin/env python3
"""Diagnose the guardrail-4 rerun (results/20261211-83a4135bdeb2-34459d1a7c0a): only the miss-bound
quantities moved (baseline first query ~0.63x of unified_v7), the CPU-bound ones did not.
Either the harness changed cold reads (R1's 7c78b7f adds O_DIRECT reads of interior pages
before the reset; R3 adds nothing on the old path) or the machine's I/O changed since v7.

It runs run_experiment's baseline command (same flags, --cpu 10) on workload A, seeds 1-10,
REPS reps, with three harness builds interleaved in a seeded order per (seed, rep):
  v7     benchmark_harness.c at 24e9496 (unified_v7's batch code)
  preR3  at 970a046 (R1 present, R3 absent)
  head   the current build
If v7's build is as fast as head's today, the change is the machine's, not the code's.

  scripts/bench_lock.sh python3 scripts/r3_io_drift_diag.py run
  python3 scripts/r3_io_drift_diag.py report <dir>
"""
import csv
import datetime
import hashlib
import random
import re
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = "pipeline/engine/benchmark_harness"
BUILDS = {"v7": "24e9496", "preR3": "970a046", "head": None}
REPS = 3
DB = ROOT / "pipeline/preparation/layout_rewriter/runs/test.db"


def sh(*c):
    return subprocess.run(c, capture_output=True, text=True, cwd=ROOT).stdout.strip()


def build(out, name, rev):
    if rev is None:
        return ROOT / SRC / "benchmark_harness"
    d = out / "build" / name
    d.mkdir(parents=True)
    (d / "benchmark_harness.c").write_text(sh("git", "show", f"{rev}:{SRC}/benchmark_harness.c") + "\n")
    subprocess.run(["gcc", "-O2", f"-I{ROOT / SRC}", "-o", str(d / "benchmark_harness"), str(d / "benchmark_harness.c"),
                    str(ROOT / SRC / "sqlite3.c"), "-lpthread", "-ldl", "-lm"], check=True)
    return d / "benchmark_harness"


def cmd_run():
    sys.path.insert(0, str(ROOT / "scripts"))
    from bench_lock_held import require_bench_lock
    require_bench_lock("r3_io_drift_diag.py")
    if sh("git", "status", "--porcelain", "--untracked-files=no"):
        sys.exit("r3_io_drift_diag.py: tracked files have uncommitted changes")
    h = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]
    out = ROOT / "results" / f"{datetime.date.today():%Y%m%d}-{sh('git', 'rev-parse', '--short=12', 'HEAD')}-{h}"
    out.mkdir(parents=True, exist_ok=False)
    bins = {n: build(out, n, rev) for n, rev in BUILDS.items()}
    with open(out / "env.txt", "w") as f:
        f.write(f"git={sh('git', 'rev-parse', 'HEAD')}\nstart_utc={datetime.datetime.now(datetime.timezone.utc):%FT%TZ}\n"
                f"load={Path('/proc/loadavg').read_text().strip()}\n")
        for n, b in bins.items():
            f.write(f"build {n} rev={BUILDS[n] or 'HEAD'} sha256={hashlib.sha256(b.read_bytes()).hexdigest()}\n")
    rng = random.Random(20261211)
    rows = []
    for seed in range(1, 11):
        for rep in range(REPS):
            order = list(bins)
            rng.shuffle(order)
            for n in order:
                with tempfile.TemporaryDirectory(dir="/dev/shm") as tmp:
                    cmd = [str(bins[n]), "--db", str(DB), "--workload", str(ROOT / f"workloads/workload_a_{seed}.txt"),
                           "--output", f"{tmp}/ops.csv", "--record-dir", tmp, "--cold-advice", "dontneed",
                           "--drop-caches-script", "/usr/local/sbin/drop-caches", "--readonly", "--require-read-first",
                           "--warm-cpu-ms", "10", "--cpu", "10",
                           "--verify-hotset", str(ROOT / f"results/unified_v7/seed{seed:02d}/main/work/hotset_A_orig_2d.csv")]
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
                    txt = r.stderr + r.stdout
                    g = lambda pat: (re.search(pat, txt) or [None, ""])[1]
                    rows.append(dict(seed=seed, rep=rep, build=n, rc=r.returncode,
                                     first_query_us=g(r"first_query_latency_us=([\d.]+)"),
                                     cold_pct=g(r"verify_cold_pct=([\d.]+)"),
                                     avg_us=g(r"avg_latency_us=([\d.]+)"), majflt=g(r"total_majflt=(\d+)")))
                print(f"seed {seed} rep {rep} {n}: fq={rows[-1]['first_query_us']} rc={r.returncode}", flush=True)
    with open(out / "raw.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    with open(out / "env.txt", "a") as f:
        f.write(f"end_utc={datetime.datetime.now(datetime.timezone.utc):%FT%TZ}\n")
    print(f"done: {out}")


def cmd_report(d):
    rows = [r for r in csv.DictReader(open(Path(d) / "raw.csv")) if r["rc"] == "0" and r["cold_pct"] == "0.0"]
    v7 = {s: statistics.median(float(r["first_query_us"]) for r in csv.DictReader(open(ROOT / f"results/unified_v7/seed{s:02d}/main/raw.csv"))
                               if r["workload"] == "A" and r["strategy"] == "baseline" and r["warmup"] == "0") for s in range(1, 11)}
    print("build\tvalid runs\tmedian over seeds of per-seed median first_query_us\tsame for avg_us\tmedian total_majflt")
    for n in BUILDS:
        rr = [r for r in rows if r["build"] == n]
        per = [statistics.median(float(r["first_query_us"]) for r in rr if int(r["seed"]) == s) for s in range(1, 11)]
        avg = [statistics.median(float(r["avg_us"]) for r in rr if int(r["seed"]) == s) for s in range(1, 11)]
        print(f"{n}\t{len(rr)}\t{statistics.median(per):.1f}\t{statistics.median(avg):.3f}\t{statistics.median(int(r['majflt']) for r in rr)}")
    print(f"unified_v7 (2026-10-08)\t-\t{statistics.median(v7.values()):.1f}\t-\t-")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "run":
        sys.exit(cmd_run())
    if len(sys.argv) == 3 and sys.argv[1] == "report":
        sys.exit(cmd_report(sys.argv[2]))
    sys.exit(__doc__)
