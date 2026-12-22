#!/usr/bin/env python3
"""Guardrail 4: two harness builds interleaved on the same day. Used for the R3 and the R5 harness changes.

Registered before the R3 run (CLAUDE.md, Measurement protocol; decided 2026-12-11):

  builds   old = benchmark_harness.c at a git revision, new = benchmark_harness.c at another
           (R3: old labelled v7 = 24e9496, unified_v7's batch code; new = HEAD).
           Both compiled here with the same sqlite3.c and gcc -O2; sha256 in env.txt. With
           --old-sha256 / --new-sha256 the script refuses when the binary it compiled hashes
           differently (gcc here is byte-deterministic for one source, whatever the directory).
  runs     seeds 1-10. Per seed four run_experiment.py invocations, the build chosen with
           EXPERIMENT_HARNESS, in the order old, new, new, old for odd seeds and new, old, old, new
           for even seeds. Each invocation: --db orig, workloads A,B,C, strategies 2d, 2e_K10,
           2f_slru, --pread-reps 1 --async-reps 3 --async-win-reps 3 --baseline-reps 3,
           --cpu 10, --discard-records; warmups dropped.
  cells    the 36 of scripts/r3_oldconfig_check.py: A,B,C x 2d,2e_K10,2f_slru x async,async_win
           x first_query_us, e2e_warm_us.
  measure  per cell and seed, d = median(new rows) / median(v7 rows) - 1, each median over
           both invocations of that build; per cell the mean of d over the 10 seeds and its
           95% percentile bootstrap CI (10,000 resamples of seeds). The rng seed is a required
           parameter of judge; the R3 run used 20261211.
  pass     every one of the 36 CIs lies inside [-5%, +5%]. Every cell is reported; a failing
           cell is reported and investigated, not rerun.

R3 (reproduces the registered run):
  scripts/bench_lock.sh python3 scripts/r3_binary_ab.py run --old 24e9496 --old-label v7 --new HEAD
  python3 scripts/r3_binary_ab.py judge <dir> --rng-seed 20261211

R5 (prereg/R5.md, old = the commit the final batch ran, new = the r5-impl commit):
  scripts/bench_lock.sh python3 scripts/r3_binary_ab.py run --old <final-batch commit> \\
      --old-sha256 <sha256 final batch recorded> --new <r5-impl commit> [--new-sha256 <sha256>]
  python3 scripts/r3_binary_ab.py judge <dir> --rng-seed <the seed registered for R5>

plan takes the same arguments as run, compiles nothing, and prints every invocation. In judge, the
first build line of env.txt is the old build, the second the new one, and d = new / old - 1.

run compiles both builds in a temporary directory. It refuses when a build does not have the
sha256 expected of it, and when the two builds are one binary. It makes
results/<date>-<commit>-<hash> only after that, so a refusal leaves nothing behind.
"""
import csv
import argparse
import datetime
import hashlib
import json
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = "pipeline/engine/benchmark_harness"
GCC = "gcc"
LABEL = re.compile(r"[A-Za-z0-9_]+")
SEEDS = range(1, 11)
CELLS = {"workloads": ["A", "B", "C"], "strategies": ["2d", "2e_K10", "2f_slru"], "arms": ["async", "async_win"],
         "metrics": ["first_query_us", "e2e_warm_us"]}
REPS = {"pread": 1, "async": 3, "async_win": 3, "baseline": 3}
MARGIN = 0.05
BOOT = 10000


def sh(*c):
    return subprocess.run(c, capture_output=True, text=True, cwd=ROOT).stdout.strip()


def build(out, name, rev, expect_sha=None):
    d = out / "build" / name
    d.mkdir(parents=True)
    (d / "benchmark_harness.c").write_text(sh("git", "show", f"{rev}:{SRC}/benchmark_harness.c") + "\n")
    subprocess.run([GCC, "-O2", f"-I{ROOT / SRC}", "-o", str(d / "benchmark_harness"), str(d / "benchmark_harness.c"),
                    str(ROOT / SRC / "sqlite3.c"), "-lpthread", "-ldl", "-lm"], check=True)
    got = hashlib.sha256((d / "benchmark_harness").read_bytes()).hexdigest()
    if expect_sha is not None and got != expect_sha:
        sys.exit(f"r3_binary_ab.py: build {name} at {rev} hashes {got}, expected {expect_sha}")
    return d / "benchmark_harness"


def order(seed, old, new):
    return [old, new, new, old] if seed % 2 else [new, old, old, new]


def invocations(out, old, new):
    """(seed, label, k, outdir, argv) of every run_experiment.py invocation, in run order."""
    for s in SEEDS:
        for k, n in enumerate(order(s, old, new)):
            d = out / f"seed{s:02d}" / f"{n}-{k}"
            yield s, n, k, d, ["python3", "run_experiment.py", "run", "--seed", str(s), "--outdir", str(d), "--discard-records",
                               "--cpu", "10", "--db", "orig", "--workload", ",".join(CELLS["workloads"]),
                               "--strategy", ",".join(CELLS["strategies"]), "--pread-reps", str(REPS["pread"]),
                               "--async-reps", str(REPS["async"]), "--async-win-reps", str(REPS["async_win"]),
                               "--baseline-reps", str(REPS["baseline"])]


def cmd_plan(a):
    print(f"build {a.old_label} rev={a.old} expect_sha256={a.old_sha256}\nbuild {a.new_label} rev={a.new} expect_sha256={a.new_sha256}")
    for s, n, k, d, cmd in invocations(Path("<out>"), a.old_label, a.new_label):
        print(f"seed {s} {n}-{k} EXPERIMENT_HARNESS=<out>/build/{n}/benchmark_harness {' '.join(cmd)}")


def cmd_run(a):
    sys.path.insert(0, str(ROOT / "scripts"))
    from bench_lock_held import require_bench_lock
    require_bench_lock("r3_binary_ab.py")
    if sh("git", "status", "--porcelain", "--untracked-files=no"):
        sys.exit("r3_binary_ab.py: tracked files have uncommitted changes")
    h = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]
    out = ROOT / "results" / f"{datetime.date.today():%Y%m%d}-{sh('git', 'rev-parse', '--short=12', 'HEAD')}-{h}"
    revs = {a.old_label: a.old, a.new_label: a.new}
    with tempfile.TemporaryDirectory() as tmp:      # results/ gets a directory only once both builds are accepted
        built = {a.old_label: build(Path(tmp), a.old_label, a.old, a.old_sha256), a.new_label: build(Path(tmp), a.new_label, a.new, a.new_sha256)}
        digest = {hashlib.sha256(b.read_bytes()).hexdigest() for b in built.values()}
        if len(digest) == 1:
            sys.exit(f"r3_binary_ab.py: the old build at {a.old} and the new build at {a.new} are the same binary "
                     f"(sha256 {digest.pop()}), so the run would compare a build with itself")
        out.mkdir(parents=True, exist_ok=False)
        shutil.copytree(Path(tmp) / "build", out / "build")
    bins = {n: out / "build" / n / "benchmark_harness" for n in revs}
    with open(out / "env.txt", "w") as f:
        f.write(f"git={sh('git', 'rev-parse', 'HEAD')}\ncells={json.dumps(CELLS)}\nreps={json.dumps(REPS)}\nmargin={MARGIN}\n"
                f"start_utc={datetime.datetime.now(datetime.timezone.utc):%FT%TZ}\nload={Path('/proc/loadavg').read_text().strip()}\n")
        for n, b in bins.items():
            f.write(f"build {n} rev={revs[n]} sha256={hashlib.sha256(b.read_bytes()).hexdigest()}\n")
    for s, n, k, d, cmd in invocations(out, a.old_label, a.new_label):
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


def cmd_judge(d, rng_seed):
    d = Path(d)
    sha = {line.split()[1]: line.split("sha256=")[1].strip()[:16] for line in open(d / "env.txt") if line.startswith("build ")}
    old, new = list(sha)
    rows = {}
    for s in SEEDS:
        for k, n in enumerate(order(s, old, new)):
            for r in csv.DictReader(open(d / f"seed{s:02d}" / f"{n}-{k}" / "raw.csv")):
                if r["warmup"] != "0":
                    continue
                if r["harness"] != sha[n]:
                    sys.exit(f"seed {s} {n}-{k}: row ran harness {r['harness']}, expected {sha[n]}")
                rows.setdefault((s, n, r["workload"], r["strategy"], r["arm"]), []).append(r)
    rng = random.Random(rng_seed)
    print("workload\tstrategy\tarm\tmetric\tmean d\tCI lo\tCI hi\tinside +-5%")
    passed = total = 0
    for w in CELLS["workloads"]:
        for st in CELLS["strategies"]:
            for a in CELLS["arms"]:
                for m in CELLS["metrics"]:
                    med = lambda n, s: statistics.median(float(r[m]) for r in rows[(s, n, w, st, a)])
                    ds = [med(new, s) / med(old, s) - 1 for s in SEEDS]
                    boots = sorted(statistics.fmean(rng.choices(ds, k=len(ds))) for _ in range(BOOT))
                    lo, hi = boots[int(0.025 * BOOT)], boots[int(0.975 * BOOT) - 1]
                    ok = -MARGIN <= lo and hi <= MARGIN
                    passed += ok
                    total += 1
                    print(f"{w}\t{st}\t{a}\t{m}\t{statistics.fmean(ds) * 100:+.2f}%\t{lo * 100:+.2f}%\t{hi * 100:+.2f}%\t{'yes' if ok else 'NO'}")
    print(f"# {passed}/{total} cells inside +-{MARGIN * 100:.0f}%: guardrail 4 {'PASSES' if passed == total else 'FAILS'}")
    return 0 if passed == total else 1


def label(x):
    if not LABEL.fullmatch(x):
        raise argparse.ArgumentTypeError(f"label {x!r} must match [A-Za-z0-9_]+")
    return x


def sha256_hex(x):
    if not re.fullmatch(r"[0-9a-fA-F]{64}", x):
        raise argparse.ArgumentTypeError(f"{x!r} is not a sha256: it must be 64 hex characters")
    return x.lower()


def parse(argv):
    p = argparse.ArgumentParser(prog="r3_binary_ab.py", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("run", "plan"):
        q = sub.add_parser(name)
        q.add_argument("--old", required=True, help="git revision of the old benchmark_harness.c")
        q.add_argument("--new", required=True, help="git revision of the new benchmark_harness.c")
        q.add_argument("--old-label", type=label, default="old")
        q.add_argument("--new-label", type=label, default="new")
        q.add_argument("--old-sha256", type=sha256_hex, help="refuse unless the compiled old binary has this sha256")
        q.add_argument("--new-sha256", type=sha256_hex, help="refuse unless the compiled new binary has this sha256")
    q = sub.add_parser("judge")
    q.add_argument("dir")
    q.add_argument("--rng-seed", type=int, required=True, help="bootstrap rng seed (R3 used 20261211)")
    a = p.parse_args(argv)
    if a.cmd != "judge" and a.old_label == a.new_label:
        p.error("--old-label and --new-label must differ")
    return a


if __name__ == "__main__":
    a = parse(sys.argv[1:])
    sys.exit({"run": lambda: cmd_run(a), "plan": lambda: cmd_plan(a), "judge": lambda: cmd_judge(a.dir, a.rng_seed)}[a.cmd]())
