"""Apply each mutation of the bench lock's path (a default that follows XDG_RUNTIME_DIR or the
repo, the legacy lock not taken, dropped, not waited for or required when its directory is gone,
--status without it or reading /proc/locks line by line, a held check whose path differs from bench_lock.sh's), run the lock tests,
restore. Every mutation must make a test fail, and the tests must pass without one. No mutation
here makes a test take a real lock.
Run from the repo root: python3 -I tests/mutate_bench_lock_path.py [name-prefix ...]"""
import os
import subprocess
import sys

SH = "scripts/bench_lock.sh"
HELD = "scripts/bench_lock_held.py"
LOCK = 'LOCK="${BENCH_LOCK_FILE:-$LOCK_DEFAULT}"'
TAKE = '[ -z "$LEGACY" ] || take 8 "$LEGACY"'
PARSED = 're.search(r"^LOCK_DEFAULT=(\\S+)$", BENCH_LOCK_SH.read_text(), re.M)[1]'
MUT = {
    "the default follows XDG_RUNTIME_DIR":
        (SH, "LOCK_DEFAULT=/run/lock/sqlite-research-bench.lock\n",
         'LOCK_DEFAULT="${XDG_RUNTIME_DIR:-/run/lock}/sqlite-research-bench.lock"\n'),
    "the lock follows XDG_RUNTIME_DIR before the default":
        (SH, LOCK, 'LOCK="${BENCH_LOCK_FILE:-${XDG_RUNTIME_DIR:+$XDG_RUNTIME_DIR/sqlite-research-bench.lock}}"\n'
                   'LOCK="${LOCK:-$LOCK_DEFAULT}"'),
    "the lock is in the worktree": (SH, LOCK, 'LOCK="${BENCH_LOCK_FILE:-$(dirname "$0")/sqlite-research-bench.lock}"'),
    "the legacy lock is not taken": (SH, TAKE + "\n", ""),
    "the legacy lock is released before the command":
        (SH, 'exec taskset -c "$CPUS" "$@"', 'exec 8>&-\nexec taskset -c "$CPUS" "$@"'),
    "the legacy lock never waits": (SH, TAKE, '[ -z "$LEGACY" ] || flock -n 8 || exit 75'),
    "the legacy path ignores XDG_RUNTIME_DIR":
        (SH, "${XDG_RUNTIME_DIR:-/tmp}/sqlite-research-bench.lock", "/tmp/sqlite-research-bench.lock"),
    "a missing runtime directory refuses every run":
        (SH, '[ "$LEGACY" != "$LOCK" ] && [ -d "${LEGACY%/*}" ] || LEGACY=', '[ "$LEGACY" != "$LOCK" ] || LEGACY='),
    "--status omits the legacy lock": (SH, 'for f in "$LOCK" ${LEGACY:+"$LEGACY"}; do', 'for f in "$LOCK"; do'),
    "--status reads /proc/locks line by line":
        (SH, 'done <<<"$(cat /proc/locks)"', 'done < /proc/locks'),
    "the held check follows XDG_RUNTIME_DIR":
        (HELD, PARSED, 'os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "sqlite-research-bench.lock")'),
    "the held check hardcodes the path": (HELD, PARSED, '"/run/lock/sqlite-research-bench.lock"'),
}
SUITE = ["-m", "unittest", "tests.test_bench_lock_path", "tests.test_bench_lock_status", "tests.test_bench_lock_held"]


def tests():
    return subprocess.run([sys.executable] + SUITE, capture_output=True, text=True,
                          env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))


def main():
    only = sys.argv[1:]
    if tests().returncode != 0:
        sys.exit("the tests fail without any mutation, so a failure under a mutation would prove nothing")
    missed = ran = 0
    for name, (path, old, new) in MUT.items():
        if only and not name.startswith(tuple(only)):
            continue
        orig = open(path).read()
        assert orig.count(old) == 1, (name, old, orig.count(old))
        try:
            open(path, "w").write(orig.replace(old, new))
            r = tests()
        finally:
            open(path, "w").write(orig)
        tail = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else ""
        ran += 1
        missed += r.returncode == 0
        print(f"{'MISSED' if r.returncode == 0 else 'caught'}  {name}: {tail}")
    print(f"{ran - missed} caught, {missed} missed")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
