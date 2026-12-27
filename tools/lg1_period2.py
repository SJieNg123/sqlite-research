#!/usr/bin/env python3
"""LG1 calibration, period 2 (prereg/LG1.md): C2 (the smoke run) and C3 (guardrail 4), record mode.

  python3 tools/lg1_period2.py plan FB OLD
      print the invocations in order; takes no lock
  BENCH_LOCK_WAIT=600 FB/scripts/bench_lock.sh python3 tools/lg1_period2.py run FB OLD OUT
      run them under the one bench lock this process inherits

FB is the batch worktree at the build. OLD is a worktree of commit e564b5d (run_r3.py before the
guard and the runner pinning), with FB's harness binary copied in (cp) and test.db checked out. OUT
is a new directory outside FB.

  C2  s01/r3 and s02/r3 with --configs b100,b14,u_w200 --arms "Dump lead L=0us,Skel lead L=0us,Dump hybrid"
      (config/r3_dispatch.json's reps: 10 and 1 warmup) -> OUT/c2/seedNN
  C3  for each seed 1-10, the old and the new run_r3.py with the four arms of LG1's guardrail 4 over
      every configuration and setting, --reps C3_REPS; odd seeds run old then new, even seeds new
      then old -> OUT/c3/old/seedNN, OUT/c3/new/seedNN
The new runner is launched as scripts/final_batch.py launches it (frozen hotsets, fd 9). The old
one runs in OLD with the caller's environment and fd 9; it reads its page lists from the
unified_v7 sets of its own checkout, as it always did.

Before the first run: OLD is at e564b5d with no tracked change, its harness binary and test.db
have FB's sha256; the caller's environment passes tools/final_batch_env.py; every new-runner dry
run passes; LG1's quiet-machine conditions of version b hold; tools/lg1_monitor.py is writing its
windows. Each invocation is judged, voided and run again as in tools/lg1_period1.py (LG1-amend2 a).
STOP in OUT stops the period at the next invocation boundary; DONE is written at the end.

C3_REPS is 5, LG1's "5 reps each" (run_r3 adds 1 warmup, so 6 runs per cell and runner). LG1's
count of 9,600 runs for C3 does not include the warmups.
"""
import hashlib
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lg1_period1 as P1  # noqa: E402

OLD_COMMIT = "e564b5d"
C2_ARGS = ["--configs", "b100,b14,u_w200", "--arms", "Dump lead L=0us,Skel lead L=0us,Dump hybrid"]
C3_ARMS = "baseline,Skel serial-perpage,Dump serial-chunked,Dump lead L=2000us"
C3_REPS = 5
SEEDS = range(1, 11)
BH = "pipeline/engine/benchmark_harness/benchmark_harness"
DB = "pipeline/preparation/layout_rewriter/runs/test.db"


def r3_argv(seed, extra):
    return ["python3", "scripts/run_r3.py", "run", "--seeds", str(seed), "--outdir", "{out}", *extra]


def period(P, plan):
    """[(part, seed, runner, argv)]: runner is "new" (an invocation of FB's plan) or "old"."""
    r3 = {i.block: i for i in plan if i.runner == "run_r3"}
    steps = [("C2", s, "new", r3[s]._replace(argv=r3_argv(s, C2_ARGS))) for s in (1, 2)]
    c3 = ["--arms", C3_ARMS, "--reps", str(C3_REPS)]
    for s in SEEDS:
        pair = [("C3", s, "old", r3_argv(s, c3)), ("C3", s, "new", r3[s]._replace(argv=r3_argv(s, c3)))]
        steps += pair if s % 2 else pair[::-1]
    return steps


def outdir(out, part, seed, runner):
    return out / ("c2" if part == "C2" else f"c3/{runner}") / f"seed{seed:02d}"


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def old_problems(fb, old):
    """Why OLD is not the guardrail-4 runner this period needs; empty when it is."""
    git = lambda *a: subprocess.run(["git", "-C", str(old), *a], capture_output=True, text=True).stdout.strip()  # noqa: E731
    out = []
    full = subprocess.run(["git", "-C", str(fb), "rev-parse", OLD_COMMIT], capture_output=True, text=True).stdout.strip()
    if git("rev-parse", "HEAD") != full:
        out.append(f"{old} is not at {OLD_COMMIT}")
    if git("status", "--porcelain", "--untracked-files=no"):
        out.append(f"{old} has tracked changes")
    for f in (BH, DB):
        if not (old / f).is_file() or sha256(old / f) != sha256(fb / f):
            out.append(f"{old / f} is not FB's {f}")
    return out


def launch_old(old, argv, out, logdir):
    env = {k: v for k, v in os.environ.items() if not k.startswith("FROZEN_HOTSETS") and k != "EXPERIMENT_ROOT"}
    out.parent.mkdir(parents=True, exist_ok=True)
    logdir.mkdir(parents=True, exist_ok=True)
    stem = logdir / f"old_{out.name}"
    with open(f"{stem}.out", "w") as o, open(f"{stem}.err", "w") as e:
        p = subprocess.Popen([a.replace("{out}", str(out)) for a in argv], cwd=old, env=env, stdout=o, stderr=e, pass_fds=(9,))
        try:
            return p.wait()
        except BaseException:
            p.terminate()
            p.wait()
            raise


def steps_of(F, fb, old, out, steps):
    run = []
    for part, s, runner, x in steps:
        d = outdir(out, part, s, runner)
        label = f"{part} seed{s:02d} {runner}"
        if runner == "old":
            stem = out / "logs" / f"old_{d.name}"
            run.append((label, lambda x=x, d=d: launch_old(old, x, d, out / "logs"), [d, Path(f"{stem}.out"), Path(f"{stem}.err")]))
        else:
            logs = out / "logs" / f"{part.lower()}_{runner}_seed{s:02d}"
            run.append((label, P1.new_runner(F, x, d, logs), [d, logs]))
    return run


def main():
    cmd, fb, old = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
    F, P = P1.load(fb)
    steps = period(P, P.build())
    if cmd == "plan":
        for part, s, runner, x in steps:
            argv = x if runner == "old" else x.argv
            print(f"{part}\tseed{s:02d}\t{runner}\t{' '.join(argv)}")
        return 0
    out = Path(sys.argv[4]).resolve()
    if fb in out.parents or old in out.parents:
        sys.exit(f"{out} is inside a worktree")
    P1.require_lock(fb, "lg1_period2.py")
    gate_invs = sorted({x.id: x for _p, _s, r, x in steps if r == "new"}.values(), key=lambda i: i.id)
    return P1.execute(F, out, steps_of(F, fb, old, out, steps), gate_invs, old_problems(fb, old))


if __name__ == "__main__":
    sys.exit(main())
