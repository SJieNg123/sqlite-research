#!/usr/bin/env python3
"""LG1-amend2 b: the quiet-machine check every 5 s, for one calibration period.

  python3 tools/lg1_monitor.py FB OUT

It pins itself to CPUs 0-7 and samples every WINDOW_S, back to back: each window runs from one
sample to the next, and the next window starts at the sample the last one ended with, so the
windows cover the period without a gap. A sample is /proc/stat, the CPU time of sjie's cgroup
(user-2003.slice cpu.stat) and the guard's per-thread scan (FB/scripts/cpu_guard.py _scan). For each
window it appends a row to OUT/monitor.tsv:

  t0, t1     the start of the first sample and the end of the second (epoch s)
  share      CPU time, as a fraction of one CPU over the window, of the "foreign" threads the scan
             saw whose last CPU at either scan is one of the 16 measurement CPUs
  ok         1 when share < MAX_SHARE (5% of one CPU) and bound < MAX_SHARE, else 0
  kernel     the same share for kernel threads, recorded only
  bound      a lower bound on the foreign share that also sees what the scan cannot (a process
             that exits before the next scan, or that runs on the 16 CPUs between scans and sits
             elsewhere at both): the busy time of the 16 CPUs in /proc/stat (user, nice, system,
             steal; not idle, iowait, irq, softirq), minus the kernel threads' time there, minus all
             of sjie's CPU time except what the scan saw sjie's threads use off the 16 CPUs
  top        the foreign threads, heaviest first: "<category>:<comm>:<share>", at most 5

Who is foreign. Every thread that is not sjie's: any uid, root included. A thread is sjie's when its
process or one of its ancestors belongs to uid 2003 (so `sudo drop-caches`, which the harness starts,
is sjie's). Kernel threads (kthreadd, pid 2, and its children) are not foreign: the work our runs
make the kernel do lands there, and LG1 counts it in the residuals. A thread that started after the
first scan counts with all its CPU time. category is "root", "system" (uid < 1000) or "other user":
no user name is written, and a comm's control characters, tabs and ";" become spaces.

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
HEAD = ("t0", "t1", "share", "ok", "kernel", "bound", "top")
BUSY_FIELDS = (0, 1, 2, 7)   # /proc/stat user, nice, system, steal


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


def busy_s(stat_text, cpus, clk_tck):
    """Busy seconds of the cpus in a /proc/stat text: user, nice, system and steal."""
    total = 0
    for line in stat_text.splitlines():
        f = line.split()
        if f and f[0].startswith("cpu") and f[0] != "cpu" and int(f[0][3:]) in cpus:
            total += sum(int(f[1 + k]) for k in BUSY_FIELDS)
    return total / clk_tck


def own_off_s(a, b, cpus, clk_tck, own_uid=OWN_UID):
    """CPU seconds of sjie's threads that the scans saw off the cpus at both scans."""
    kinds = classify({**a, **b}, own_uid)
    used = 0
    for key, t in b.items():
        q = a.get(key)
        if kinds.get(key[0]) == "own" and t["cpu"] not in cpus and (q is None or q["cpu"] not in cpus):
            used += t["ticks"] - (q["ticks"] if q else 0)
    return used / clk_tck


def bound(busy, own_cgroup, own_off, kernel_share, T_s):
    """The lower bound on the foreign share: busy seconds of the 16 CPUs minus the kernel threads'
    and minus sjie's CPU seconds that may have been on them."""
    return (busy - kernel_share * T_s - (own_cgroup - own_off)) / T_s


def clean(comm):
    return "".join(" " if ord(ch) < 32 or ch in ";\x7f" else ch for ch in comm)


def row(t0, t1, share, kernel, low, foreign):
    top = ";".join(f"{c}:{clean(comm)}:{s:.3f}" for c, comm, s in foreign[:5])
    ok = share < MAX_SHARE and low < MAX_SHARE
    return f"{t0:.3f}\t{t1:.3f}\t{share:.4f}\t{int(ok)}\t{kernel:.4f}\t{low:.4f}\t{top}\n"


def cgroup_usage_s(uid):
    with open(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/cpu.stat") as f:
        return int(f.readline().split()[1]) / 1e6


def sample(G):
    t = time.time()
    stat = Path("/proc/stat").read_text()
    used = cgroup_usage_s(OWN_UID)
    return t, stat, used, G._scan(G.PROC), time.time()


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
    a = sample(G)
    while True:
        time.sleep(max(0.0, a[0] + WINDOW_S - time.time()))
        b = sample(G)
        T = b[4] - a[0]
        share, kernel, foreign = window(a[3], b[3], cpus, T, G.CLK_TCK)
        low = bound(busy_s(b[1], cpus, G.CLK_TCK) - busy_s(a[1], cpus, G.CLK_TCK), b[2] - a[2],
                    own_off_s(a[3], b[3], cpus, G.CLK_TCK), kernel, T)
        with open(log, "a") as f:
            f.write(row(a[0], b[4], share, kernel, low, foreign))
        if (out / "DONE").exists():
            return 0
        a = b


if __name__ == "__main__":
    sys.exit(main())
