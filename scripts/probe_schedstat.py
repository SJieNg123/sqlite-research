#!/usr/bin/env python3
"""Check /proc/schedstat's per-CPU run-time field on this host: present, unit, update precision.

  scripts/bench_lock.sh python3 -I scripts/probe_schedstat.py [CPU]   (default CPU 9)

Field 7 of a `cpuN` line (version 15-17) is documented as the time tasks spent running on that CPU,
in ns. It is accumulated in sched_info_depart, that is when a task leaves the CPU. So a task that
keeps the CPU without a switch may not show up until it leaves. This probe pins one child to CPU
and runs three phases of 1 s each:

- idle (the child sleeps);
- continuous (a busy loop with no sleep, so no voluntary switch);
- duty (busy 5 ms, sleep 5 ms).

Every 50 ms it reads field 7 of that CPU and the busy ticks of /proc/stat for it. For each phase
it prints the increase of both against the elapsed wall time, and the largest single 50 ms step,
which shows whether field 7 grows while the task runs or only in jumps when it leaves.
"""
import os
import sys
import time

CPU = int(sys.argv[1]) if len(sys.argv) > 1 else 9
TCK = os.sysconf("SC_CLK_TCK")


def rq_ns(cpu):
    for line in open("/proc/schedstat"):
        if line.startswith(f"cpu{cpu} "):
            return int(line.split()[7])


def stat_busy_ns(cpu):
    for line in open("/proc/stat"):
        if line.startswith(f"cpu{cpu} "):
            f = [int(x) for x in line.split()[1:9]]
            return (sum(f) - f[3] - f[4]) * 1_000_000_000 // TCK


def child(phase, seconds):
    os.sched_setaffinity(0, {CPU})
    end = time.monotonic() + seconds
    if phase == "idle":
        time.sleep(seconds)
    elif phase == "continuous":
        while time.monotonic() < end:
            pass
    else:
        while time.monotonic() < end:
            t = time.monotonic() + 0.005
            while time.monotonic() < t:
                pass
            time.sleep(0.005)
    os._exit(0)


def phase(name, seconds=1.0, step=0.05):
    pid = os.fork()
    if pid == 0:
        child(name, seconds)
    t0, r0, s0 = time.monotonic(), rq_ns(CPU), stat_busy_ns(CPU)
    samples = [(t0, r0, s0)]
    while time.monotonic() - t0 < seconds + 0.1:
        time.sleep(step)
        samples.append((time.monotonic(), rq_ns(CPU), stat_busy_ns(CPU)))
    os.waitpid(pid, 0)
    t1, r1, s1 = time.monotonic(), rq_ns(CPU), stat_busy_ns(CPU)
    steps = [(b[1] - a[1]) / 1e6 for a, b in zip(samples, samples[1:])]
    print(f"{name:10} wall {(t1 - t0) * 1e3:7.1f} ms | schedstat field 7 +{(r1 - r0) / 1e6:8.1f} ms | "
          f"/proc/stat busy +{(s1 - s0) / 1e6:7.1f} ms | largest 50 ms step of field 7 {max(steps):7.1f} ms | "
          f"steps with zero increase {sum(1 for x in steps if x == 0)}/{len(steps)}")


def main():
    head = open("/proc/schedstat").read().splitlines()
    print(head[0], "|", f"cpu{CPU} fields:", len(next(l for l in head if l.startswith(f'cpu{CPU} ')).split()) - 1,
          "| kernel", os.uname().release, "| CLK_TCK", TCK)
    for name in ("idle", "continuous", "duty"):
        phase(name)


if __name__ == "__main__":
    main()
