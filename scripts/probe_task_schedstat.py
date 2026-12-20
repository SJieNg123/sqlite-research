#!/usr/bin/env python3
"""Check /proc/<pid>/schedstat on this host: fields, unit, whether it grows while the task runs,
and whether a reaped child's time reaches its parent's schedstat or only its cutime.

  scripts/bench_lock.sh python3 -I scripts/probe_task_schedstat.py
"""
import os
import subprocess
import time

TCK = os.sysconf("SC_CLK_TCK")


def sched(pid):
    return [int(x) for x in open(f"/proc/{pid}/schedstat").read().split()]


def cutime(pid):
    f = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()
    return (int(f[13]) + int(f[14])) * 1000 // TCK   # cutime + cstime, ms


busy = "import os,time\nos.sched_setaffinity(0,{9})\nt=time.monotonic()\nwhile time.monotonic()-t<0.5: pass\n" \
       "e=time.monotonic()+0.5\nwhile time.monotonic()<e:\n  s=time.monotonic()+0.005\n  while time.monotonic()<s: pass\n  time.sleep(0.005)\n"
p = subprocess.Popen(["python3", "-c", busy])
samples = []
t0 = time.monotonic()
while p.poll() is None:
    try:
        samples.append((time.monotonic() - t0, sched(p.pid)[0]))
    except (OSError, IndexError):
        break
    time.sleep(0.05)
steps = [(b[1] - a[1]) / 1e6 for a, b in zip(samples, samples[1:])]
print("fields per /proc/<pid>/schedstat line:", len(open("/proc/self/schedstat").read().split()))
print(f"child sum_exec_runtime at last sample: {samples[-1][1] / 1e6:.1f} ms after {samples[-1][0] * 1e3:.0f} ms wall "
      f"(expected about 500 ms busy + about 250 ms of the duty part by then)")
print(f"50 ms steps during the continuous part: {[round(x, 1) for x in steps[:9]]}")
print(f"50 ms steps during the duty part: {[round(x, 1) for x in steps[10:19]]}")

# reaped child: does it show in the parent's schedstat or in its cutime?
sh = subprocess.Popen(["sh", "-c", "python3 -c 'import time\nt=time.monotonic()\nwhile time.monotonic()-t<0.3: pass'; sleep 0.5"])
time.sleep(0.1)
s0, c0 = sched(sh.pid)[0], cutime(sh.pid)
time.sleep(0.5)
s1, c1 = sched(sh.pid)[0], cutime(sh.pid)
sh.wait()
print(f"sh parent after its 0.3 s child was reaped: own schedstat +{(s1 - s0) / 1e6:.1f} ms, cutime+cstime +{c1 - c0} ms")
