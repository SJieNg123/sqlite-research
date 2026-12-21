#!/usr/bin/env python3
"""Guardrail 4 for the R3 harness change: old and new harness builds interleaved on the same day.

Registered before the run (CLAUDE.md, Measurement protocol; decided 2026-12-11):

  builds   v7  = benchmark_harness.c at 24e9496 (unified_v7's batch code)
           new = benchmark_harness.c at HEAD
           both compiled here with the same sqlite3.c and gcc -O2; sha256 in env.txt.
  runs     seeds 1-10. Per seed four run_experiment.py invocations, the build chosen with
           EXPERIMENT_HARNESS, in the order v7, new, new, v7 for odd seeds and new, v7, v7, new
           for even seeds. Each invocation: --db orig, workloads A,B,C, strategies 2d, 2e_K10,
           2f_slru, --pread-reps 1 --async-reps 3 --async-win-reps 3 --baseline-reps 3,
           --cpu 10, --discard-records; warmups dropped.
  cells    the 36 of scripts/r3_oldconfig_check.py: A,B,C x 2d,2e_K10,2f_slru x async,async_win
           x first_query_us, e2e_warm_us.
  measure  per cell and seed, d = median(new rows) / median(v7 rows) - 1, each median over
           both invocations of that build; per cell the mean of d over the 10 seeds and its
           95% percentile bootstrap CI (10,000 resamples of seeds, rng seed 20261211).
  pass     every one of the 36 CIs lies inside [-5%, +5%]. Every cell is reported; a failing
           cell is reported and investigated, not rerun.

  scripts/bench_lock.sh python3 scripts/r3_binary_ab.py run
  python3 scripts/r3_binary_ab.py judge <dir>
"""
import csv
import datetime
import hashlib
import json
import os
import random
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = "pipeline/engine/benchmark_harness"
REVS = {"v7": "24e9496", "new": "HEAD"}
SEEDS = range(1, 11)
CELLS = {"workloads": ["A", "B", "C"], "strategies": ["2d", "2e_K10", "2f_slru"], "arms": ["async", "async_win"],
         "metrics": ["first_query_us", "e2e_warm_us"]}
REPS = {"pread": 1, "async": 3, "async_win": 3, "baseline": 3}
MARGIN = 0.05
BOOT = 10000


def sh(*c):
    return subprocess.run(c, capture_output=True, text=True, cwd=ROOT).stdout.strip()


def build(out, name, rev):
    d = out / "build" / name
    d.mkdir(parents=True)
    (d / "benchmark_harness.c").write_text(sh("git", "show", f"{rev}:{SRC}/benchmark_harness.c") + "\n")
    subprocess.run(["gcc", "-O2", f"-I{ROOT / SRC}", "-o", str(d / "benchmark_harness"), str(d / "benchmark_harness.c"),
                    str(ROOT / SRC / "sqlite3.c"), "-lpthread", "-ldl", "-lm"], check=True)
    return d / "benchmark_harness"


def order(seed):
    return ["v7", "new", "new", "v7"] if seed % 2 else ["new", "v7", "v7", "new"]


def cmd_run():
    sys.path.insert(0, str(ROOT / "scripts"))
    from bench_lock_held import require_bench_lock
    require_bench_lock("r3_binary_ab.py")
    if sh("git", "status", "--porcelain", "--untracked-files=no"):
        sys.exit("r3_binary_ab.py: tracked files have uncommitted changes")
    h = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]
    out = ROOT / "results" / f"{datetime.date.today():%Y%m%d}-{sh('git', 'rev-parse', '--short=12', 'HEAD')}-{h}"
    out.mkdir(parents=True, exist_ok=False)
    bins = {n: build(out, n, rev) for n, rev in REVS.items()}
    with open(out / "env.txt", "w") as f:
        f.write(f"git={sh('git', 'rev-parse', 'HEAD')}\ncells={json.dumps(CELLS)}\nreps={json.dumps(REPS)}\nmargin={MARGIN}\n"
                f"start_utc={datetime.datetime.now(datetime.timezone.utc):%FT%TZ}\nload={Path('/proc/loadavg').read_text().strip()}\n")
        for n, b in bins.items():
            f.write(f"build {n} rev={REVS[n]} sha256={hashlib.sha256(b.read_bytes()).hexdigest()}\n")
    for s in SEEDS:
        for k, n in enumerate(order(s)):
            d = out / f"seed{s:02d}" / f"{n}-{k}"
            cmd = ["python3", "run_experiment.py", "run", "--seed", str(s), "--outdir", str(d), "--discard-records",
                   "--cpu", "10", "--db", "orig", "--workload", ",".join(CELLS["workloads"]),
                   "--strategy", ",".join(CELLS["strategies"]), "--pread-reps", str(REPS["pread"]),
                   "--async-reps", str(REPS["async"]), "--async-win-reps", str(REPS["async_win"]),
                   "--baseline-reps", str(REPS["baseline"])]
            print(f"seed {s} {n}-{k}", flush=True)
            d.mkdir(parents=True)
            with open(d / "run.log", "w") as log:
                rc = subprocess.run(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, pass_fds=(9,),
                                    env=dict(os.environ, EXPERIMENT_HARNESS=str(bins[n]))).returncode
            if rc:
                sys.exit(f"r3_binary_ab.py: seed {s} {n}-{k} failed; see {d}/run.log")
    with open(out / "env.txt", "a") as f:
        f.write(f"end_utc={datetime.datetime.now(datetime.timezone.utc):%FT%TZ}\n")
    print(f"done: {out}")


def cmd_judge(d):
    d = Path(d)
    sha = {line.split()[1]: line.split("sha256=")[1].strip()[:16] for line in open(d / "env.txt") if line.startswith("build ")}
    rows = {}
    for s in SEEDS:
        for k, n in enumerate(order(s)):
            for r in csv.DictReader(open(d / f"seed{s:02d}" / f"{n}-{k}" / "raw.csv")):
                if r["warmup"] != "0":
                    continue
                if r["harness"] != sha[n]:
                    sys.exit(f"seed {s} {n}-{k}: row ran harness {r['harness']}, expected {sha[n]}")
                rows.setdefault((s, n, r["workload"], r["strategy"], r["arm"]), []).append(r)
    rng = random.Random(20261211)
    print("workload\tstrategy\tarm\tmetric\tmean d\tCI lo\tCI hi\tinside +-5%")
    passed = total = 0
    for w in CELLS["workloads"]:
        for st in CELLS["strategies"]:
            for a in CELLS["arms"]:
                for m in CELLS["metrics"]:
                    med = lambda n, s: statistics.median(float(r[m]) for r in rows[(s, n, w, st, a)])
                    ds = [med("new", s) / med("v7", s) - 1 for s in SEEDS]
                    boots = sorted(statistics.fmean(rng.choices(ds, k=len(ds))) for _ in range(BOOT))
                    lo, hi = boots[int(0.025 * BOOT)], boots[int(0.975 * BOOT) - 1]
                    ok = -MARGIN <= lo and hi <= MARGIN
                    passed += ok
                    total += 1
                    print(f"{w}\t{st}\t{a}\t{m}\t{statistics.fmean(ds) * 100:+.2f}%\t{lo * 100:+.2f}%\t{hi * 100:+.2f}%\t{'yes' if ok else 'NO'}")
    print(f"# {passed}/{total} cells inside +-{MARGIN * 100:.0f}%: guardrail 4 {'PASSES' if passed == total else 'FAILS'}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "run":
        sys.exit(cmd_run())
    if len(sys.argv) == 3 and sys.argv[1] == "judge":
        sys.exit(cmd_judge(sys.argv[2]))
    sys.exit(__doc__)
