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

  from bench_lock_held import require_bench_lock; require_bench_lock("my_probe.py")
  python3 scripts/bench_lock_held.py        exit 0 if held through fd 9, else 1 (for shell)
"""
import os
import sys

LOCK_FD = 9


def lock_path():
    """The path scripts/bench_lock.sh locks (same defaults)."""
    return os.environ.get("BENCH_LOCK_FILE") or os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/tmp",
                                                             "sqlite-research-bench.lock")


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
    return any(len(l) > 6 and l[2] == "FLOCK" and l[4] == "WRITE" and l[6].endswith(f":{mine.st_ino}")
               for l in locks)


def require_bench_lock(prog):
    if not holds_bench_lock():
        sys.exit(f"{prog}: this process does not hold the bench lock ({lock_path()} on fd {LOCK_FD}); "
                 f"run it as scripts/bench_lock.sh <command>")


if __name__ == "__main__":
    held = holds_bench_lock()
    if not held:
        print(f"bench_lock_held: no ({lock_path()} on fd {LOCK_FD})", file=sys.stderr)
    sys.exit(0 if held else 1)
