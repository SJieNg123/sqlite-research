"""scripts/bench_lock_held.py says "held" only to a process that bench_lock.sh started.

Every case uses a private BENCH_LOCK_FILE, so the real bench lock is never taken.
Run: python3 -m unittest tests.test_bench_lock_held
"""
import fcntl
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECK = [sys.executable, str(ROOT / "scripts/bench_lock_held.py")]
LOCK = str(ROOT / "scripts/bench_lock.sh")


class BenchLockHeld(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.lock = os.path.join(self.dir.name, "bench.lock")
        self.env = dict(os.environ, BENCH_LOCK_FILE=self.lock)

    def tearDown(self):
        self.dir.cleanup()

    def rc(self, cmd):
        """Inside bench_lock.sh's CPU set, so only the lock decides."""
        return subprocess.run(["taskset", "-c", "8-15"] + cmd, env=self.env, capture_output=True).returncode

    def hold_elsewhere(self):
        fd = os.open(self.lock, os.O_WRONLY | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(os.close, fd)

    def test_held_when_started_by_bench_lock(self):
        self.assertEqual(self.rc([LOCK] + CHECK), 0)

    def test_not_held_without_fd_9(self):
        Path(self.lock).touch()
        self.assertEqual(self.rc(CHECK), 1)

    def test_not_held_when_fd_9_is_another_file(self):
        Path(self.lock).touch()
        other = os.path.join(self.dir.name, "other")
        self.assertEqual(self.rc(["bash", "-c", f'exec 9>"{other}"; exec "$@"', "_"] + CHECK), 1)

    def test_not_held_when_fd_9_is_opened_by_hand_on_a_free_lock(self):
        """No taskset -c 8-15 ran here: opening the lock file is not holding the lock."""
        Path(self.lock).touch()
        self.assertEqual(self.rc(["bash", "-c", 'exec 9>"$BENCH_LOCK_FILE"; exec "$@"', "_"] + CHECK), 1)

    def test_not_held_with_another_kind_of_lock_on_fd_9(self):
        Path(self.lock).touch()
        own = {"shared flock": 'exec 9>"$BENCH_LOCK_FILE"; flock -s 9; exec "$@"',
               "POSIX lock": 'exec 9>"$BENCH_LOCK_FILE"; exec python3 -c "import fcntl, os, sys; '
                             'fcntl.lockf(9, fcntl.LOCK_EX); os.execvp(sys.argv[1], sys.argv[1:])" "$@"'}
        for kind, script in own.items():
            with self.subTest(kind=kind):
                self.assertEqual(self.rc(["bash", "-c", script, "_"] + CHECK), 1)

    def test_not_held_when_bench_lock_holds_another_lock_file(self):
        other = os.path.join(self.dir.name, "other.lock")
        cmd = [LOCK, "env", f"BENCH_LOCK_FILE={self.lock}"] + CHECK
        Path(self.lock).touch()
        self.assertEqual(subprocess.run(cmd, env=dict(self.env, BENCH_LOCK_FILE=other), capture_output=True).returncode, 1)

    def test_the_check_takes_no_lock(self):
        Path(self.lock).touch()
        r = subprocess.run(["bash", "-c", 'exec 9>"$BENCH_LOCK_FILE"; "$@"; exec "$0" --status', LOCK] + CHECK,
                           env=self.env, capture_output=True, text=True)
        self.assertEqual(r.stdout.splitlines()[0], "free")
        self.assertEqual(r.returncode, 0)

    def test_not_held_when_another_process_holds_it(self):
        self.hold_elsewhere()
        self.assertEqual(self.rc(["bash", "-c", 'exec 9>"$BENCH_LOCK_FILE"; exec "$@"', "_"] + CHECK), 1)
        self.assertEqual(self.rc(["taskset", "-c", "8-15"] + CHECK), 1)

    def test_status_says_held_in_the_same_case(self):
        """The hole this module closes: --status cannot tell the holder from anyone else."""
        self.hold_elsewhere()
        self.assertEqual(self.rc([LOCK, "--status"]), 1)

    def test_refused_when_started_outside_bench_locks_cpu_set(self):
        hand = ["bash", "-c", 'exec 9>"$BENCH_LOCK_FILE"; flock -n 9 || exit 99; exec "$@"', "_"]
        for name, prefix in {"bench_lock.sh, then a wider taskset": [LOCK, "taskset", "-c", "0-15"],
                             "a hand-taken lock on every CPU": ["taskset", "-c", "0-15"] + hand}.items():
            with self.subTest(case=name):
                r = subprocess.run(prefix + CHECK, env=self.env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 1)
                self.assertIn("outside bench_lock.sh's CPUs", r.stderr)

    def test_a_hand_taken_lock_inside_the_cpu_set_cannot_be_told_from_bench_lock(self):
        """The documented limit: the same fd 9 lock and the same mask are all userspace can see."""
        hand = ["bash", "-c", 'exec 9>"$BENCH_LOCK_FILE"; flock -n 9 || exit 99; exec "$@"', "_"]
        self.assertEqual(self.rc(hand + CHECK), 0)

    def test_require_exits_with_the_reason(self):
        Path(self.lock).touch()
        r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                            "from bench_lock_held import require_bench_lock; require_bench_lock('probe')",
                            str(ROOT / "scripts")], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("probe: this process does not hold the bench lock", r.stderr)


if __name__ == "__main__":
    unittest.main()
