#!/usr/bin/env python3
"""Guardrail 4 check for the R3 harness change: rerun an old configuration, compare with unified_v7.

  python3 scripts/r3_oldconfig_check.py selftest       recompute v7's per-seed effects from v7's raw.csv
  scripts/bench_lock.sh python3 scripts/r3_oldconfig_check.py run
  python3 scripts/r3_oldconfig_check.py compare <dir>  compare a run with v7's 95% CIs

The run is unified_v7 family A narrowed to CELLS, through run_experiment.py with the current
harness and no dispatch flag (the old path), all 10 seeds, fewer reps (REPS). Differences from
v7 that the check accepts: --cpu 10 (v7 used the default 2, outside bench_lock's mask), fewer
reps, and the R1 and R3 harness changes, which are what it checks.

Effect, as in results/unified_v7/uncertainty.csv: per seed, median of the metric over the
strategy's rows / median over the same seed's baseline rows - 1, in percent (warmups out).
Registered before the run: a cell passes when the mean over the 10 seeds of the rerun's
per-seed effect lies inside v7's 95% CI for that (workload, strategy, arm, metric). Every cell
is reported; a cell outside its CI is investigated and reported, not rerun.
"""
import csv
import datetime
import hashlib
import json
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
V7 = ROOT / "results/unified_v7"
SEEDS = range(1, 11)
CELLS = {"workloads": ["A", "B", "C"], "strategies": ["2d", "2e_K10", "2f_slru"], "arms": ["async", "async_win"],
         "metrics": ["first_query_us", "e2e_warm_us"]}
REPS = {"pread": 1, "async": 3, "async_win": 3, "baseline": 5}


def effects(raw_by_seed):
    """{(w, strategy, arm, metric): {seed: effect %}} from {seed: rows of a raw.csv}."""
    out = {}
    for seed, rows in raw_by_seed.items():
        cells = {}
        for r in rows:
            if r["warmup"] == "0":
                cells.setdefault((r["workload"], r["strategy"], r["arm"]), []).append(r)
        for w in CELLS["workloads"]:
            base = cells.get((w, "baseline", "baseline"), [])
            for s in CELLS["strategies"]:
                for a in CELLS["arms"]:
                    rows = cells.get((w, s, a), [])
                    for m in CELLS["metrics"]:
                        if rows and base:
                            med = lambda rr: statistics.median(float(x[m]) for x in rr)
                            out.setdefault((w, s, a, m), {})[seed] = (med(rows) / med(base) - 1) * 100
    return out


def v7_ci():
    return {(r["workload"], r["strategy"], r["arm"], r["metric"]): r
            for r in csv.DictReader(open(V7 / "uncertainty.csv")) if r["db"] == "orig"}


def load(d):
    return {s: list(csv.DictReader(open(d / f"seed{s:02d}" / "raw.csv"))) for s in SEEDS if (d / f"seed{s:02d}" / "raw.csv").exists()}


def cmd_selftest():
    eff, ci = effects({s: list(csv.DictReader(open(V7 / f"seed{s:02d}/main/raw.csv"))) for s in SEEDS}), v7_ci()
    bad = 0
    for k, per in sorted(eff.items()):
        want = dict(x.split("=") for x in ci[k]["per_seed"].split(";"))
        got = {f"seed{s:02d}": f"{v:.1f}" for s, v in per.items()}
        same = all(abs(float(got[s]) - float(want[s])) <= 0.1 for s in want)
        bad += not same
        if not same:
            print("MISMATCH", k, got, want)
    print(f"selftest: {len(eff)} cells, {bad} differ from v7's per_seed by more than 0.1 point")
    return 1 if bad else 0


def cmd_run():
    sys.path.insert(0, str(ROOT / "scripts"))
    from bench_lock_held import require_bench_lock
    require_bench_lock("r3_oldconfig_check.py")
    sh = lambda *c: subprocess.run(c, capture_output=True, text=True, cwd=ROOT).stdout.strip()
    if sh("git", "status", "--porcelain", "--untracked-files=no"):
        sys.exit("r3_oldconfig_check.py: tracked files have uncommitted changes")
    h = hashlib.sha256(json.dumps([CELLS, REPS], sort_keys=True).encode()).hexdigest()[:12]
    out = ROOT / "results" / f"{datetime.date.today():%Y%m%d}-{sh('git', 'rev-parse', '--short=12', 'HEAD')}-{h}"
    out.mkdir(parents=True, exist_ok=False)
    (out / "env.txt").write_text(f"git={sh('git', 'rev-parse', 'HEAD')}\ncells={json.dumps(CELLS)}\nreps={json.dumps(REPS)}\n"
                                 f"start_utc={datetime.datetime.now(datetime.timezone.utc):%FT%TZ}\n"
                                 f"load={Path('/proc/loadavg').read_text().strip()}\n")
    for s in SEEDS:
        cmd = ["python3", "run_experiment.py", "run", "--seed", str(s), "--outdir", str(out / f"seed{s:02d}"),
               "--discard-records", "--cpu", "10", "--db", "orig",
               "--workload", ",".join(CELLS["workloads"]), "--strategy", ",".join(CELLS["strategies"]),
               "--pread-reps", str(REPS["pread"]), "--async-reps", str(REPS["async"]),
               "--async-win-reps", str(REPS["async_win"]), "--baseline-reps", str(REPS["baseline"])]
        print(f"seed {s}: {' '.join(cmd)}", flush=True)
        with open(out / f"seed{s:02d}.log", "w") as log:
            # pass_fds: run_experiment.py checks that it holds the bench lock through the inherited fd 9
            if subprocess.run(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, pass_fds=(9,)).returncode:
                sys.exit(f"r3_oldconfig_check.py: seed {s} failed; see {out}/seed{s:02d}.log")
    with open(out / "env.txt", "a") as f:
        f.write(f"end_utc={datetime.datetime.now(datetime.timezone.utc):%FT%TZ}\n")
    print(f"done: {out}")


def cmd_compare(d):
    eff, ci = effects(load(Path(d))), v7_ci()
    print("workload\tstrategy\tarm\tmetric\tn_seeds\trerun_mean_pct\tv7_mean_pct\tv7_ci\tinside")
    inside = 0
    for k in sorted(eff):
        per, c = eff[k], ci[k]
        m = statistics.fmean(per.values())
        ok = float(c["ci_lo"]) <= m <= float(c["ci_hi"])
        inside += ok
        print(f"{k[0]}\t{k[1]}\t{k[2]}\t{k[3]}\t{len(per)}\t{m:+.1f}\t{float(c['mean_pct']):+.1f}\t"
              f"[{float(c['ci_lo']):+.1f}, {float(c['ci_hi']):+.1f}]\t{'yes' if ok else 'NO'}")
    print(f"# {inside}/{len(eff)} cells inside v7's 95% CI")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "selftest":
        sys.exit(cmd_selftest())
    if cmd == "run":
        sys.exit(cmd_run())
    if cmd == "compare" and len(sys.argv) == 3:
        sys.exit(cmd_compare(sys.argv[2]))
    sys.exit(__doc__)
