#!/usr/bin/env python3
"""LG1 calibration, period 1 (prereg/LG1.md, "Calibration runs"): C1, C4, C5 and C6, record mode.

  python3 tools/lg1_period1.py plan FB
      print the invocations of period 1 in order, with their run counts; takes no lock
  BENCH_LOCK_WAIT=600 FB/scripts/bench_lock.sh python3 tools/lg1_period1.py run FB OUT
      run them under the one bench lock this process inherits

FB is the batch worktree at the build (its runners, binaries, databases and frozen hotsets). OUT
is a new directory outside it, so the batch worktree stays clean for the final batch.

The runners are the final batch's (FB/tools/final_batch_plan.py), launched the way
FB/scripts/final_batch.py launches them (launch: runner_env puts a runner that reads hotsets on the
frozen ones, and fd 9, the lock, is passed on), block by block in the final batch's registered
order (block_order), keeping only these invocations:
  C1  sNN/r3 for seeds 1-10, with --reps 2 (config/r3_dispatch.json adds 1 warmup)
  C4  the run_experiment invocations whose cells are lg1_c4's (whole invocations; same run count)
  C5  s01/aging, s02/aging
  C6  sNN/ycsb_YC for seeds 1-10
config/load_guard.json has "thresholds": null, so every runner's guard records and never voids.

Before the first run: every selected runner's dry run (final_batch.gate), then LG1's quiet-machine
conditions of version b (final_batch.quiet_conditions): if any fails, nothing runs. A file STOP in
OUT (the snapshot process writes it when a snapshot fails a condition) stops the period at the next
invocation boundary; LG1 then voids the period and keeps the directory. A runner that exits non-zero
stops the period too. DONE is written at the end, whatever the outcome.
"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

C4_FAMILIES = {"A": (1, 2), "K": (1, 2), "B": (1, 2), "C": (1,), "D": (1, 2), "E": tuple(range(1, 11)),
               "grace": (1,), "ram": (1,)}


def load(fb):
    sys.path[:0] = [str(fb / "scripts"), str(fb / "tools")]
    import final_batch as F
    import final_batch_plan as P
    return F, P


def period(P, plan):
    """[(seed, invocation, part)] in the order the period runs them."""
    picked = {}
    for i in plan:
        fams = {c.family for c in i.cells}
        if i.runner == "run_r3":
            picked[i.id] = ("C1", i._replace(argv=list(i.argv) + ["--reps", "2"]))
        elif i.runner == "run_experiment" and all(c.seed in C4_FAMILIES.get(c.family, ()) for c in i.cells):
            picked[i.id] = ("C4", i)
        elif i.runner == "run_experiment" and any(c.seed in C4_FAMILIES.get(c.family, ()) for c in i.cells):
            sys.exit(f"{i.id}: only part of its cells are lg1_c4's")
        elif i.runner == "aging" and i.block in (1, 2):
            picked[i.id] = ("C5", i)
        elif i.runner == "ycsb" and i.id.endswith("/ycsb_YC"):
            picked[i.id] = ("C6", i)
    c4 = sum(c.runs for part, i in picked.values() if part == "C4" for c in i.cells)
    if c4 != P.lg1_c4(plan)[0]:
        sys.exit(f"C4 has {c4} runs here, lg1_c4 says {P.lg1_c4(plan)[0]}")
    return [(s, picked[i.id][1], picked[i.id][0]) for s in P.SEEDS for i in P.block_order(plan, s) if i.id in picked]


def log(out, *fields):
    with open(out / "progress.tsv", "a") as f:
        f.write("\t".join([time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), *map(str, fields)]) + "\n")


class Batch:
    """What final_batch.gate needs of a batch: a directory and a log."""
    def __init__(self, out):
        self.dir, self.out = out, out

    def log(self, *fields):
        log(self.out, *fields)


def execute(F, out, steps, gate_invs, problems=()):
    """The run of a period, under the lock: checks, then each step in order. steps are
    (label, run) with run() -> rc. problems are reasons found before (each stops the start)."""
    out.mkdir(parents=True, exist_ok=False)
    here = Path(__file__).resolve().parent
    (out / "launcher.txt").write_text("".join(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n"
                                              for f in sorted(here.glob("lg1_*.py"))))
    try:
        log(out, "start", f"{len(steps)} invocations")
        bad = list(problems) + [f"caller environment: {', '.join(c)}" for c in [F.E.refused(os.environ)] if c]
        if bad:
            log(out, "not started", "; ".join(bad))
            return 1
        F.gate(gate_invs, Batch(out))
        failed, rec = F.quiet_conditions("b")
        (out / "quiet_start.json").write_text(json.dumps(dict(rec, failed=failed), indent=1) + "\n")
        if failed:
            log(out, "not started", "quiet conditions: " + "; ".join(failed))
            return 1
        log(out, "quiet ok", f"memavail_kb={rec['memavail_kb']}", f"other_users_share={rec['other_users_share']}")
        for n, (label, run) in enumerate(steps, 1):
            if (out / "STOP").exists():
                log(out, "stopped", (out / "STOP").read_text().strip())
                return 1
            log(out, "invocation start", n, label)
            rc = run()
            log(out, "invocation end", n, label, f"rc={rc}")
            if rc != 0:
                log(out, "stopped", f"{label} exited {rc}")
                return 1
        log(out, "period done")
        return 0
    finally:
        (out / "DONE").write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + "\n")


def new_runner(F, inv, out, logdir):
    """final_batch.launch, with the log directory it writes into made first."""
    def run():
        logdir.mkdir(parents=True, exist_ok=True)
        return F.launch(inv, out, logdir)
    return run


def require_lock(fb, prog):
    sys.path.insert(0, str(fb / "scripts"))
    import bench_lock_held
    bench_lock_held.require_bench_lock(prog)


def main():
    cmd, fb = sys.argv[1], Path(sys.argv[2]).resolve()
    F, P = load(fb)
    order = period(P, P.build())
    if cmd == "plan":
        for s, i, part in order:
            print(f"{part}\tseed{s:02d}\t{i.id}\t{sum(c.runs for c in i.cells)}\t{' '.join(i.argv)}")
        return 0
    out = Path(sys.argv[3]).resolve()
    if fb in out.parents:
        sys.exit(f"{out} is inside the batch worktree {fb}")
    require_lock(fb, "lg1_period1.py")
    steps = [(f"{part} {inv.id}", new_runner(F, inv, out / f"seed{s:02d}" / inv.outdir, out / f"seed{s:02d}" / "logs"))
             for s, inv, part in order]
    return execute(F, out, steps, [i for _s, i, _p in order])


if __name__ == "__main__":
    sys.exit(main())
