#!/usr/bin/env python3
"""LG1-amend2 b: the quiet-machine check every 5 s, for one calibration period.

  python3 tools/lg1_monitor.py FB OUT

It pins itself to CPUs 0-7 and takes the guard's per-thread scan (FB/scripts/cpu_guard.py _scan)
back to back, one every WINDOW_S. Each pair of scans is one window; the next window starts at the
scan the last one ended with, so the windows cover the period without a gap. For each window it
appends a row to OUT/monitor.tsv:

  t0, t1     the start of the first scan and the end of the second (epoch s): the window covers both
  share      CPU time, as a fraction of one CPU over the window, of the "foreign" threads whose
             last CPU at either scan is one of the 16 measurement CPUs
  ok         1 when share < MAX_SHARE (5% of one CPU), else 0
  kernel     the same share for kernel threads, recorded only
  top        the foreign threads, heaviest first: "<category>:<comm>:<share>", at most 5

Who is foreign. Every thread that is not sjie's: any uid, root included. A thread is sjie's when its
process or one of its ancestors belongs to uid 2003 (so `sudo drop-caches`, which the harness starts,
is sjie's). Kernel threads (kthreadd, pid 2, and its children) are not foreign: the work our runs
make the kernel do lands there, and LG1 counts it in the residuals. A thread that started after the
first scan counts with all its CPU time. A thread that started and ended inside one window is not
seen. category is "root", "system" (uid < 1000) or "other user": no user name is written.

It stops after the first window that ends once OUT/DONE exists. OUT/monitor.tsv is what
tools/lg1_period1.py judges each invocation by (prereg/LG1-amend2.md).
"""
import os
import sys
import time
from pathlib import Path

WINDOW_S = 5.0
MAX_SHARE = 0.05
OWN_UID = 2003
MONITOR_CPUS = set(range(8))
HEAD = ("t0", "t1", "share", "ok", "kernel", "top")


def category(uid):
    return "root" if uid == 0 else "system" if uid < 1000 else "other user"


def classify(scan, own_uid=OWN_UID):
    """{pid: "own" | "kernel" | "foreign"} for every process in the scan (a dict of _scan's): the
    first of the process and its ancestors that is a kernel thread or sjie's decides; neither is foreign."""
    proc = {pid: (t["uid"], t["ppid"]) for (pid, _tid), t in scan.items()}
    out = {}
    for pid in proc:
        path, p = [], pid
        while True:
            if p in out:
                verdict = out[p]
                break
            if p not in proc or p in path:
                verdict = "foreign"
                break
            path.append(p)
            uid, ppid = proc[p]
            if p == 2 or ppid == 2:
                verdict = "kernel"
                break
            if uid == own_uid:
                verdict = "own"
                break
            p = ppid
        for q in path:
            out[q] = verdict
    return out


def window(a, b, cpus, T_s, clk_tck, own_uid=OWN_UID):
    """(foreign share, kernel share, [(category, comm, share)] foreign heaviest first) between two scans."""
    kinds = classify({**a, **b}, own_uid)
    shares = {"foreign": [], "kernel": []}
    for key, t in b.items():
        q = a.get(key)
        used = t["ticks"] - (q["ticks"] if q else 0)
        if used <= 0 or not (t["cpu"] in cpus or (q is not None and q["cpu"] in cpus)):
            continue
        kind = kinds.get(key[0], "foreign")
        if kind in shares:
            shares[kind].append((category(t["uid"]), t["comm"], used / (T_s * clk_tck)))
    foreign = sorted(shares["foreign"], key=lambda x: -x[2])
    return sum(s for *_x, s in foreign), sum(s for *_x, s in shares["kernel"]), foreign


def row(t0, t1, share, kernel, foreign):
    top = ";".join(f"{c}:{comm.replace(chr(9), ' ').replace(';', ',')}:{s:.3f}" for c, comm, s in foreign[:5])
    return f"{t0:.3f}\t{t1:.3f}\t{share:.4f}\t{int(share < MAX_SHARE)}\t{kernel:.4f}\t{top}\n"


def main():
    fb, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    os.sched_setaffinity(0, MONITOR_CPUS)
    sys.path[:0] = [str(fb / "scripts")]
    import cpu_guard as G
    cpus = set(G.measurement_cpus())
    while not out.is_dir():
        time.sleep(1)
    log = out / "monitor.tsv"
    if not log.exists():
        log.write_text("\t".join(HEAD) + "\n")
    t0 = time.time()
    a = G._scan(G.PROC)
    while True:
        time.sleep(max(0.0, t0 + WINDOW_S - time.time()))
        t_mid = time.time()
        b = G._scan(G.PROC)
        t1 = time.time()
        share, kernel, foreign = window(a, b, cpus, t1 - t0, G.CLK_TCK)
        with open(log, "a") as f:
            f.write(row(t0, t1, share, kernel, foreign))
        if (out / "DONE").exists():
            return 0
        a, t0 = b, t_mid


if __name__ == "__main__":
    sys.exit(main())
