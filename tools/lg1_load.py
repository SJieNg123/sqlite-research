#!/usr/bin/env python3
"""The loads of LG1's positive controls (prereg/LG1.md, "Positive controls"). Harmless: each one
only burns CPU, on the CPU it is given, for less than 10 s, and then exits.

  python3 tools/lg1_load.py KIND CPU SECONDS

  procs2ms   P1: short processes back to back, each busy 2 ms and exiting (about 100% of one CPU)
  hog        P2: one thread that never sleeps (about 100% of one CPU)
  mover      P3: one thread that moves to the next of CPUs 8-15 and 24-31 every 5 ms (CPU is ignored)
  procs1in10 P4: one short process busy 1 ms in every 10 ms (about 10% of one CPU)
"""
import os
import sys
import time

MAX_S = 10.0
MOVER_CPUS = (*range(8, 16), *range(24, 32))


def busy(seconds):
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        pass


def child_busy(seconds):
    pid = os.fork()
    if pid == 0:
        try:
            busy(seconds)
        finally:
            os._exit(0)
    os.waitpid(pid, 0)


def run(kind, cpu, seconds):
    if not 0 < seconds < MAX_S:
        raise SystemExit(f"lg1_load.py: {seconds} s is not under {MAX_S} s")
    if kind != "mover":
        os.sched_setaffinity(0, {cpu})
    end = time.perf_counter() + seconds
    if kind == "procs2ms":
        while time.perf_counter() < end:
            child_busy(0.002)
    elif kind == "hog":
        busy(seconds)
    elif kind == "mover":
        k = 0
        while time.perf_counter() < end:
            os.sched_setaffinity(0, {MOVER_CPUS[k % len(MOVER_CPUS)]})
            busy(min(0.005, max(0.0, end - time.perf_counter())))
            k += 1
    elif kind == "procs1in10":
        nxt = time.perf_counter()
        while nxt < end:
            child_busy(0.001)
            nxt += 0.010
            time.sleep(max(0.0, nxt - time.perf_counter()))
    else:
        raise SystemExit(f"lg1_load.py: unknown load {kind}")


if __name__ == "__main__":
    run(sys.argv[1], int(sys.argv[2]), float(sys.argv[3]))
