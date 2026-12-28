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
conditions of version b (final_batch.quiet_conditions): if any fails, nothing runs. Then it waits for
tools/lg1_monitor.py's windows (OUT/monitor.tsv, one every 5 s); without them nothing runs. It
must itself run in a scope under user@2003.service/app.slice (systemd-run --user --scope), whose
CPU time the monitor takes as the period's own; otherwise nothing runs.

LG1-amend2 a. After each invocation the launcher waits for the window that covers its end and
judges it: it is valid when passing windows cover it from start to end without a gap. Otherwise it
is void: its output directory and log files move to OUT/void/<k>/ (nothing is deleted; OUT/voids.tsv
says what moved and why), the launcher pauses until the last 10 minutes of windows all passed, and
then runs that invocation again. There is no limit on pauses. A file STOP in OUT stops the period at
the next invocation boundary, or during a pause. A runner that exits non-zero stops the period too.
DONE is written at the end, whatever the outcome.
"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

GAP_S = 0.0        # the monitor's windows overlap by a scan; a start later than the last end is a gap
MAX_WINDOW_S = 10  # a window longer than this (the monitor stalled) spreads its load thin: a failed check
SLICE = "/user.slice/user-2003.slice/user@2003.service/app.slice/"   # tools/lg1_monitor.py LAUNCHER_SLICE
STALE_S = 30       # no window ending in the last STALE_S: the monitor is not running
CLEAR_S = 600      # LG1-amend2 a: 10 minutes of passing windows before an invocation runs again
POLL_S = 5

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


def windows(out):
    """[(t0, t1, ok)] from OUT/monitor.tsv; a last line still being written is left out."""
    try:
        text = (out / "monitor.tsv").read_text()
    except FileNotFoundError:
        return []
    rows = [line.split("\t") for line in text.split("\n")[1:-1]]
    return [(float(r[0]), float(r[1]), r[3] == "1") for r in rows]


def utc(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def verdict(ws, s, e):
    """None until a window starts at or after e (every window that overlaps [s, e] is then
    written); "" when passing windows cover [s, e] without a gap; otherwise why the invocation that
    ran from s to e is void."""
    if not ws or ws[-1][0] < e:
        return None
    cover = [w for w in ws if w[1] >= s and w[0] <= e]
    if not cover or cover[0][0] > s:
        return f"no check covers its start {utc(s)}"
    end = None
    for t0, t1, ok in cover:
        if end is not None and t0 > end + GAP_S:
            return f"no check from {utc(end)} to {utc(t0)}"
        if not ok:
            return f"a check failed, {utc(t0)} to {utc(t1)}"
        if t1 - t0 > MAX_WINDOW_S:
            return f"a check took {t1 - t0:.0f} s, {utc(t0)} to {utc(t1)}"
        end = t1 if end is None else max(end, t1)
    if end < e:
        return f"no check from {utc(end)} to {utc(e)}"
    return ""


def clear_for(ws, now):
    """How long the latest windows have all passed, back to back up to now; 0 if the monitor is stale."""
    if not ws or ws[-1][1] < now - STALE_S or not ws[-1][2]:
        return 0.0
    start = ws[-1][0]
    if ws[-1][1] - ws[-1][0] > MAX_WINDOW_S:
        return 0.0
    for t0, t1, ok in reversed(ws[:-1]):
        if not ok or t1 < start - GAP_S or t1 - t0 > MAX_WINDOW_S:
            break
        start = t0
    return ws[-1][1] - start


def judge(out, s, e, clock, sleep):
    while True:
        ws = windows(out)
        v = verdict(ws, s, e)
        if v is not None:
            return v
        if not ws or clock() - ws[-1][1] > STALE_S:
            return f"the monitor wrote no window after {utc(ws[-1][1]) if ws else 'the start'}"
        sleep(1)


def void(out, k, paths):
    """Move what a void invocation wrote to OUT/void/<k>/, at the same relative path."""
    moved = []
    for p in map(Path, paths):
        rel = p.relative_to(out)
        if p.exists():
            dest = out / "void" / str(k) / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.rename(p, dest)
            moved.append(str(rel))
    return moved


def pause(out, clock, sleep):
    """Until the last CLEAR_S of windows all passed: True, or False when STOP appears."""
    t = clock()
    log(out, "paused", f"until {CLEAR_S} s of passing checks")
    while clear_for(windows(out), clock()) < CLEAR_S:
        if (out / "STOP").exists():
            return False
        sleep(POLL_S)
    log(out, "resumed", f"paused {clock() - t:.0f} s")
    return True


def own_cgroup():
    return Path("/proc/self/cgroup").read_text().strip().split("::", 1)[-1]


def execute(F, out, steps, gate_invs, problems=(), clock=time.time, sleep=time.sleep, cgroup=own_cgroup,
            judged=True):
    """The run of a period, under the lock: checks, then each step in order, each judged by the
    monitor's windows and run again after a pause when void. steps are (label, run, paths) with
    run() -> rc and paths what it writes, inside out. problems are reasons found before (each
    stops the start). judged=False is LG1-amend3 b: the quiet conditions are recorded and do not
    stop the start, and no step is judged, voided or run again; the monitor must still be writing."""
    out.mkdir(parents=True, exist_ok=False)
    here = Path(__file__).resolve().parent
    (out / "launcher.txt").write_text("".join(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n"
                                              for f in sorted(here.glob("lg1_*.py"))))
    try:
        log(out, "start", f"{len(steps)} invocations")
        bad = list(problems) + [f"caller environment: {', '.join(c)}" for c in [F.E.refused(os.environ)] if c]
        if not (cgroup() + "/").startswith(SLICE):
            bad.append(f"the launcher runs in {cgroup()}, not in a scope under {SLICE} (systemd-run --user --scope)")
        if bad:
            log(out, "not started", "; ".join(bad))
            return 1
        F.gate(gate_invs, Batch(out))
        failed, rec = F.quiet_conditions("b")
        (out / "quiet_start.json").write_text(json.dumps(dict(rec, failed=failed), indent=1) + "\n")
        if failed and judged:
            log(out, "not started", "quiet conditions: " + "; ".join(failed))
            return 1
        log(out, "quiet ok" if not failed else "quiet recorded", *failed, f"memavail_kb={rec['memavail_kb']}", f"other_users_share={rec['other_users_share']}")
        t = clock()
        while not (windows(out) and windows(out)[-1][1] >= t):
            if clock() - t > STALE_S:
                log(out, "not started", "no window from tools/lg1_monitor.py")
                return 1
            sleep(1)
        n, voids = 0, 0
        while n < len(steps):
            label, run, paths = steps[n]
            if (out / "STOP").exists():
                log(out, "stopped", (out / "STOP").read_text().strip())
                return 1
            log(out, "invocation start", n + 1, label)
            s = clock()
            rc = run()
            e = clock()
            log(out, "invocation end", n + 1, label, f"rc={rc}")
            if rc != 0:
                log(out, "stopped", f"{label} exited {rc}")
                return 1
            why = judge(out, s, e, clock, sleep) if judged else ""
            if not why:
                log(out, "invocation ok", n + 1, label)
                n += 1
                continue
            voids += 1
            moved = void(out, voids, paths)
            log(out, "invocation void", n + 1, label, why)
            with open(out / "voids.tsv", "a") as f:
                f.write("\t".join([utc(clock()), str(voids), str(n + 1), label, why, utc(s), utc(e), ",".join(moved)]) + "\n")
            if not pause(out, clock, sleep):
                log(out, "stopped", (out / "STOP").read_text().strip())
                return 1
        log(out, "period done", f"{voids} void invocations rerun")
        return 0
    finally:
        (out / "DONE").write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + "\n")


def new_runner(F, inv, out, logdir):
    """final_batch.launch, with the log directory it writes into made first."""
    def run():
        logdir.mkdir(parents=True, exist_ok=True)
        return F.launch(inv, out, logdir)
    return run


def steps_of(F, order, out):
    """(label, run, paths) per invocation; paths are what final_batch.launch writes: the output
    directory and the two log files named after the invocation."""
    steps = []
    for s, inv, part in order:
        d, logs = out / f"seed{s:02d}" / inv.outdir, out / f"seed{s:02d}" / "logs"
        stem = logs / inv.id.replace("/", "_")
        steps.append((f"{part} {inv.id}", new_runner(F, inv, d, logs), [d, Path(f"{stem}.out"), Path(f"{stem}.err")]))
    return steps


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
    return execute(F, out, steps_of(F, order, out), [i for _s, i, _p in order])


if __name__ == "__main__":
    sys.exit(main())
