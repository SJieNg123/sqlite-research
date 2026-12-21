#!/usr/bin/env python3
"""Does this process hold the bench lock that scripts/bench_lock.sh took for it?

scripts/bench_lock.sh opens the lock file on fd 9, takes flock on it and execs the command,
so the command and its children inherit fd 9 with the lock. `bench_lock.sh --status` cannot
answer this question: it says "held" when any process holds the lock, so a command started
with only `taskset -c 8-15` passes it while another benchmark runs, and a check followed by a
separate run is not atomic. Here the lock counts as held only when fd 9 is the lock file and
the kernel lists an exclusive FLOCK on that fd's open file description (the "lock:" lines of
/proc/self/fdinfo/9). flock belongs to the open file description, so the lines are there for
bench_lock.sh's fd 9 and its children, and absent for a fd 9 the caller opened itself, whether
the lock is free or held by someone else. The check reads only; it never takes the lock.
The lock file is bench_lock.sh's LOCK_DEFAULT line (BENCH_LOCK_FILE in tests), read from that
script by lock_path, so the two cannot name different files. The legacy lock bench_lock.sh also
holds on fd 8 is for older copies of the script and does not count here.

require_bench_lock and the command line also refuse a process that started outside bench_lock.sh's
CPU set (the CPUS= line of scripts/bench_lock.sh, read by lock_cpus; cpu_guard.measurement_cpus
reads the same line). That catches `bench_lock.sh taskset -c 0-15 cmd` and a lock taken by hand
(`exec 9>lock; flock -n 9; cmd`) without bench_lock.sh's taskset. A lock taken by hand inside
`taskset -c 8-15` cannot be told apart from bench_lock.sh: userspace sees the same lock on fd 9 and
the same mask, and no check here tries to.

fd 9 must reach the process. bash passes it on to every command; a Python launcher does not, since
subprocess closes every fd above 2 by default (close_fds=True), so it must pass
pass_fds=(9,) as cpu_guard.py record does. A runner started without fd 9 is refused.

  from bench_lock_held import require_bench_lock; require_bench_lock("my_probe.py")
  python3 scripts/bench_lock_held.py        exit 0 if held through fd 9 inside the CPU set, else 1
"""
import os
import re
import sys
from pathlib import Path

LOCK_FD = 9
BENCH_LOCK_SH = Path(__file__).resolve().parent / "bench_lock.sh"


def cpu_list(text):
    """"8-15" or "8,24" -> [8, ..., 15] or [8, 24]."""
    out = []
    for part in text.strip().split(","):
        lo, _, hi = part.partition("-")
        out.extend(range(int(lo), int(hi or lo) + 1))
    return out


def lock_cpus(lock_sh=BENCH_LOCK_SH):
    """The CPUs bench_lock.sh's taskset gives a benchmark: its CPUS= line (8-15)."""
    return frozenset(cpu_list(re.search(r"^CPUS=(\S+)$", Path(lock_sh).read_text(), re.M)[1]))


def lock_path():
    """The path bench_lock.sh locks on fd 9: BENCH_LOCK_FILE, else its LOCK_DEFAULT= line."""
    return os.environ.get("BENCH_LOCK_FILE") or re.search(r"^LOCK_DEFAULT=(\S+)$", BENCH_LOCK_SH.read_text(), re.M)[1]


def holds_bench_lock(fd=LOCK_FD):
    try:
        mine, lock = os.fstat(fd), os.stat(lock_path())
    except OSError:
        return False
    if (mine.st_dev, mine.st_ino) != (lock.st_dev, lock.st_ino):
        return False
    try:
        with open(f"/proc/self/fdinfo/{fd}") as f:
            locks = [line.split() for line in f if line.startswith("lock:")]
    except OSError:
        return False
    return any(len(l) > 4 and l[2] == "FLOCK" and l[4] == "WRITE" for l in locks)


def refusal(start_cpus=None):
    """Why this process may not measure, or None. start_cpus is the mask the process started with;
    by default its mask now, which is the same for a caller that has not changed its affinity."""
    if not holds_bench_lock():
        return f"this process does not hold the bench lock ({lock_path()} on fd {LOCK_FD})"
    start = frozenset(os.sched_getaffinity(0) if start_cpus is None else start_cpus)
    allowed = lock_cpus()
    if not start <= allowed:
        return (f"this process started on CPUs {sorted(start)}, outside bench_lock.sh's CPUs {sorted(allowed)}")
    return None


def require_bench_lock(prog, start_cpus=None):
    reason = refusal(start_cpus)
    if reason:
        sys.exit(f"{prog}: {reason}; run it as scripts/bench_lock.sh <command>")


if __name__ == "__main__":
    reason = refusal()
    if reason:
        print(f"bench_lock_held: {reason}", file=sys.stderr)
    sys.exit(1 if reason else 0)
