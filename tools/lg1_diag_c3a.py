#!/usr/bin/env python3
"""Diagnosis after C3 (SJ 2026-12-30; not a registered check): why the new runner is slower than the
old one in guardrail 4. Config a only, the four arms of C3, both settings, the three workloads,
seeds 1-10, 5 reps and 1 warmup, as C3. Three runners take turns within each seed:
  old  e564b5d's run_r3.py in OLD, launched as tools/lg1_period2.py launches it
  v3   DIAG's run_r3.py (branch diag-c3a: no cpu_guard gate, span or record, no runner pinning),
       launched as scripts/final_batch.py launches it, reading FB's harness, test.db and workloads
  v4   v3 reading OLD's copy of test.db
The order of the three in a seed is ORDERS[seed - 1]: seeds 1-6 run the six orders (each runner
in each position twice and after each other runner as often), seeds 7-10 one more Latin square
and one order. Each variant is compared with the same seed's old runner as tools/lg1_reports.py
guardrail4 compares new with old (d, its bootstrap, the +-5% rule).

  python3 tools/lg1_diag_c3a.py plan FB OLD DIAG
  BENCH_LOCK_WAIT=600 FB/scripts/bench_lock.sh python3 tools/lg1_diag_c3a.py run FB OLD DIAG OUT
  python3 tools/lg1_diag_c3a.py report OUT

run writes OUT/c3/{old,v3,v4}/seedNN and the files of tools/lg1_period1.py execute (record mode:
nothing is judged or run again; a runner that exits non-zero stops it). report writes
OUT/diag_report.tsv: per variant, the range of the cells' mean d and of their CI ends, the cells
whose CI is inside +-5%, the cells where the variant is slower in at least 9 of 10 seeds (and
faster in at least 9), and the cells whose median d over the seeds is inside +-5%.
"""
import random
import statistics
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lg1_period1 as P1  # noqa: E402
import lg1_period2 as P2  # noqa: E402
import lg1_reports as LR  # noqa: E402

DIAG_BRANCH = "diag-c3a"
EXTRA = ["--configs", "a", "--arms", P2.C3_ARMS, "--reps", str(P2.C3_REPS)]
RUNNERS = ("old", "v3", "v4")
ORDERS = [("old", "v3", "v4"), ("v3", "v4", "old"), ("v4", "old", "v3"),
          ("old", "v4", "v3"), ("v4", "v3", "old"), ("v3", "old", "v4"),
          ("old", "v3", "v4"), ("v3", "v4", "old"), ("v4", "old", "v3"),
          ("old", "v4", "v3")]


def steps(F, P, fb, old, out):
    r3 = {i.block: i for i in P.build() if i.runner == "run_r3"}
    run = []
    for s in P2.SEEDS:
        for runner in ORDERS[s - 1]:
            d = out / "c3" / runner / f"seed{s:02d}"
            label = f"diag seed{s:02d} {runner}"
            argv = P2.r3_argv(s, EXTRA)
            if runner == "old":
                stem = out / "logs" / f"old_{d.name}"
                run.append((label, lambda x=argv, d=d: P2.launch_old(old, x, d, out / "logs"),
                            [d, Path(f"{stem}.out"), Path(f"{stem}.err")]))
                continue
            env = (("DIAG_RES_ROOT", str(fb)),) + ((("DIAG_DB", str(old / P2.DB)),) if runner == "v4" else ())
            inv = r3[s]._replace(argv=argv, env=env)
            logs = out / "logs" / f"{runner}_seed{s:02d}"
            run.append((label, P1.new_runner(F, inv, d, logs), [d, logs]))
    return run


def diag_problems(fb, diag):
    git = lambda c, *a: subprocess.run(["git", "-C", str(c), *a], capture_output=True, text=True).stdout.strip()  # noqa: E731
    out = []
    if git(diag, "rev-parse", "--abbrev-ref", "HEAD") != DIAG_BRANCH:
        out.append(f"{diag} is not on {DIAG_BRANCH}")
    for c in (fb, diag):
        if git(c, "status", "--porcelain", "--untracked-files=no"):
            out.append(f"{c} has tracked changes")
    if not (diag / P2.BH).is_file() or P2.sha256(diag / P2.BH) != P2.sha256(fb / P2.BH):
        out.append(f"{diag / P2.BH} is not FB's harness")
    if subprocess.run(["pgrep", "-x", "mvr-cli"], capture_output=True).returncode == 0:
        out.append("mvr-cli is running")
    return out


def report(out):
    old = LR.medians(out, "old")
    rows = [("variant", "cells", "mean_d_min", "mean_d_max", "ci_lo_min", "ci_hi_max", "cells_ci_inside",
             "cells_slower_ge9of10", "cells_faster_ge9of10", "cells_median_inside")]
    for v in RUNNERS[1:]:
        new = LR.medians(out, v)
        if set(new) != set(old):
            raise SystemExit(f"{v} and old have different cells: {sorted(set(new) ^ set(old))[:3]}")
        rng = random.Random(LR.BOOT_SEED)
        cells = []
        for key in sorted(new):
            seeds = sorted(set(new[key]) & set(old[key]))
            ds = [new[key][s] / old[key][s] - 1 for s in seeds]
            boots = sorted(statistics.fmean(rng.choices(ds, k=len(ds))) for _ in range(LR.BOOT))
            lo, hi = boots[int(0.025 * LR.BOOT)], boots[int(0.975 * LR.BOOT) - 1]
            cells.append((statistics.fmean(ds), lo, hi, ds))
        rows.append((v, len(cells), *(f"{x:.6f}" for x in (min(c[0] for c in cells), max(c[0] for c in cells),
                                                            min(c[1] for c in cells), max(c[2] for c in cells))),
                     sum(LR.inside(c[1], c[2]) for c in cells),
                     sum(sum(d > 0 for d in c[3]) >= 9 for c in cells),
                     sum(sum(d < 0 for d in c[3]) >= 9 for c in cells),
                     sum(abs(statistics.median(c[3])) <= LR.MARGIN for c in cells)))
    LR.write(out / "diag_report.tsv", rows)
    return rows


def main():
    cmd = sys.argv[1]
    if cmd == "report":
        for r in report(Path(sys.argv[2]).resolve()):
            print("\t".join(map(str, r)))
        return 0
    fb, old, diag = (Path(a).resolve() for a in sys.argv[2:5])
    F, P = P1.load(diag)
    run = steps(F, P, fb, old, Path(sys.argv[5]).resolve() if cmd == "run" else Path("/nonexistent"))
    if cmd == "plan":
        for label, _r, _p in run:
            print(label)
        return 0
    out = Path(sys.argv[5]).resolve()
    if any(w in out.parents for w in (fb, old, diag)):
        sys.exit(f"{out} is inside a worktree")
    P1.require_lock(fb, "lg1_diag_c3a.py")
    gate_invs = sorted({i.id: i for i in (P.build()) if i.runner == "run_r3"}.values(), key=lambda i: i.id)
    gate_invs = [i._replace(env=(("DIAG_RES_ROOT", str(fb)),)) for i in gate_invs]
    return P1.execute(F, out, run, gate_invs, P2.old_problems(fb, old) + P2.legacy_lock_problems() + diag_problems(fb, diag),
                      judged=False)


if __name__ == "__main__":
    sys.exit(main())
