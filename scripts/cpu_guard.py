"""Foreign-load guard for the measurement CPUs (8-15), stdlib only.

scripts/bench_lock.sh pins every benchmark to CPUs 8-15, but it cannot keep another user's
process off them. This module checks for that before a run and records the machine's load
around it, so a run that shared the CPUs is voided or at least visible afterwards.

What counts as an offender (all five must hold, found by foreign()). The unit is a thread, read
from /proc/<pid>/task/<tid>/stat, because a process's own stat sums the CPU time of all its
threads but reports only the main thread's last CPU, so a busy worker on 8-15 would hide behind
a main thread elsewhere:
  - the thread exists in both of two scans, window_s apart;
  - its process's owner (st_uid of /proc/<pid>) is not our uid, so our own harness and shells never count;
  - it is not a kernel thread (flags & PF_KTHREAD), because per-CPU kernel workers run on every
    core and are not another user's load;
  - utime + stime grew by at least min_share of the window (default 5% of one CPU), so an idle
    daemon that woke once does not count. The clock-tick resolution is 1/CLK_TCK, so with the
    default 0.1 s window one tick (10% of the window) already passes;
  - its last CPU (the `processor` field) is in CPUS at the second scan, because only a thread
    that is running on 8-15 can disturb a pinned run. A thread pinned elsewhere is ignored.

Cost: gate() adds about window_s per poll and record() one more window_s, so about 2 * window_s
(0.2 s by default) per run, plus two /proc scans (a few ms each). Neither runs inside a timed
section: gate() runs before the run's first cache drop or harness launch, record() after it.
"""
import os
import pwd
import time
from dataclasses import dataclass, field
from pathlib import Path

# Must match CPUS=8-15 in scripts/bench_lock.sh (tests/test_cpu_guard.py checks it).
CPUS = tuple(range(8, 16))
PF_KTHREAD = 0x00200000
GUARD_FIELDS = ("load_before", "load_after", "cpu8_15_util_before", "cpu8_15_util_before_max",
                "cpu8_15_util_after", "cpu8_15_util_after_max", "foreign_wait_s")
CLK_TCK = os.sysconf("SC_CLK_TCK")
PROC = Path("/proc")


def _loadavg(proc):
    return " ".join((proc / "loadavg").read_text().split()[:3])


def snapshot(proc=PROC):
    """{"loadavg": "1m 5m 15m", "cpu": {n: (busy_ticks, total_ticks)}} for n in CPUS."""
    cpu = {}
    for line in (proc / "stat").read_text().splitlines():
        name, _, rest = line.partition(" ")
        if name.startswith("cpu") and name[3:].isdigit() and int(name[3:]) in CPUS:
            f = [int(x) for x in rest.split()[:8]]
            total = sum(f)
            cpu[int(name[3:])] = (total - f[3] - f[4], total)
    return {"loadavg": _loadavg(proc), "cpu": cpu}


def util(s0, s1):
    """(mean, max) busy fraction over CPUS between two snapshots, rounded to 3 decimals."""
    fr = []
    for n in CPUS:
        b0, t0 = s0["cpu"][n]
        b1, t1 = s1["cpu"][n]
        fr.append((b1 - b0) / (t1 - t0) if t1 > t0 else 0.0)
    return round(sum(fr) / len(fr), 3), round(max(fr), 3)


def _owner(piddir):
    return piddir.stat().st_uid


def _scan(proc, owner_of):
    """{(pid, tid): {uid, comm, flags, ticks, cpu}} for every thread under proc."""
    out = {}
    for d in proc.iterdir():
        if not d.name.isdigit():
            continue
        try:
            uid = owner_of(d)
            tasks = list((d / "task").iterdir())
        except OSError:
            continue
        for t in tasks:
            try:
                line = (t / "stat").read_text()
            except OSError:
                continue
            comm = line[line.index("(") + 1:line.rindex(")")]
            f = line[line.rindex(")") + 2:].split()
            out[(int(d.name), int(t.name))] = {"uid": uid, "comm": comm, "flags": int(f[6]),
                                               "ticks": int(f[11]) + int(f[12]), "cpu": int(f[36])}
    return out


def _user(uid):
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def foreign(window_s, proc=PROC, min_share=0.05, sleep=time.sleep, owner_of=_owner):
    """(offenders, s0, s1): other users' threads busy on CPUS during the window, with the
    two snapshots taken alongside the scans. offenders: [{pid, tid, user, comm, share, cpu}]."""
    me = os.getuid()
    a, s0 = _scan(proc, owner_of), snapshot(proc)
    sleep(window_s)
    b, s1 = _scan(proc, owner_of), snapshot(proc)
    offenders = []
    for (pid, tid), p in b.items():
        q = a.get((pid, tid))
        if q is None or p["uid"] == me or p["flags"] & PF_KTHREAD or p["cpu"] not in CPUS:
            continue
        share = (p["ticks"] - q["ticks"]) / (window_s * CLK_TCK)
        if share >= min_share:
            offenders.append({"pid": pid, "tid": tid, "user": _user(p["uid"]), "comm": p["comm"],
                              "share": round(share, 3), "cpu": p["cpu"]})
    return offenders, s0, s1


@dataclass
class Gate:
    clear: bool
    waited_s: float
    offenders: list = field(default_factory=list)
    before: tuple = ()   # (s0, s1) of the last window


def gate(max_wait_s=600, poll_s=5, window_s=0.1, proc=PROC, sleep=time.sleep,
         clock=time.monotonic, owner_of=_owner):
    """Poll foreign() until no offender is left (clear=True) or waiting poll_s more would pass
    max_wait_s (clear=False, with the last offenders). waited_s counts from the end of the
    first window, so a clear machine reports 0."""
    off, s0, s1 = foreign(window_s, proc, sleep=sleep, owner_of=owner_of)
    t0 = clock()
    while off and clock() - t0 + poll_s <= max_wait_s:
        sleep(poll_s)
        off, s0, s1 = foreign(window_s, proc, sleep=sleep, owner_of=owner_of)
    return Gate(not off, round(clock() - t0, 1), off, (s0, s1))


def record(g, proc=PROC, window_s=0.1, sleep=time.sleep):
    """Flat string fields for one run: the gate's last window as "before", a fresh window of
    window_s taken now as "after" (the run itself used CPUs 10 and 11, so its own span would
    read as load)."""
    s0 = snapshot(proc)
    sleep(window_s)
    s1 = snapshot(proc)
    (mb, xb), (ma, xa) = util(*g.before), util(s0, s1)
    return {"load_before": g.before[1]["loadavg"], "load_after": s1["loadavg"],
            "cpu8_15_util_before": f"{mb:.3f}", "cpu8_15_util_before_max": f"{xb:.3f}",
            "cpu8_15_util_after": f"{ma:.3f}", "cpu8_15_util_after_max": f"{xa:.3f}",
            "foreign_wait_s": f"{g.waited_s:.1f}"}
