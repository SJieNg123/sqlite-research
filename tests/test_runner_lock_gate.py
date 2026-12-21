"""Every measuring subcommand of the runners stops unless bench_lock.sh started it.

For each entry point, five cases on a private BENCH_LOCK_FILE (the real lock is never taken):
  plain          no bench_lock.sh, no fd 9                          -> stops at the lock check
  taskset        taskset -c 8-15 only (what --status used to pass)  -> stops
  hand-opened    fd 9 is the free lock file, opened by the caller    -> stops
  other holder   another process holds the lock; fd 9 is the lock
                 file but opened by the caller                      -> stops
  bench_lock     started by scripts/bench_lock.sh                   -> passes the check
In the passing case --outdir lies under a regular file, so the first mkdir after the check
fails: the check is passed and nothing is measured. run takes --cpu 10, since its default CPU 2 is
outside bench_lock.sh's CPU set and stops right after the lock check. --regen-hotsets --yes has no such early
failure after the check (it pins the environment next), so only its three stopping cases run.
Run: python3 -m unittest tests.test_runner_lock_gate
"""
import fcntl
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = str(ROOT / "scripts/bench_lock.sh")
GATE = "does not hold the bench lock"
ENTRIES = {
    "run": ("run_experiment.py", ["run", "--workload", "A", "--db", "orig", "--strategy", "2d", "--cpu", "10"]),
    "churn": ("run_experiment.py", ["churn", "--workload", "A", "--db", "orig"]),
    "aging": ("run_experiment.py", ["aging", "--workload", "YD", "--db", "orig"]),
    "cadence": ("run_experiment.py", ["cadence", "--workload", "A", "--db", "orig"]),
    "ycsb run": ("run_experiment_ycsb.py", ["run", "--workload", "YC", "--db", "orig", "--strategy", "2d", "--cpu", "10"]),
    "ycsb churn": ("run_experiment_ycsb.py", ["churn", "--workload", "YC", "--db", "orig"]),
    "ycsb aging": ("run_experiment_ycsb.py", ["aging", "--workload", "YD", "--db", "orig"]),
    "ycsb cadence": ("run_experiment_ycsb.py", ["cadence", "--workload", "YC", "--db", "orig"]),
}
REGEN = {
    "regen --yes": ("run_experiment.py", ["run", "--regen-hotsets", "--yes", "--workload", "A", "--db", "orig"]),
    "ycsb regen --yes": ("run_experiment_ycsb.py", ["run", "--regen-hotsets", "--yes", "--workload", "YC", "--db", "orig"]),
}


class RunnerLockGate(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.lock = os.path.join(d.name, "bench.lock")
        Path(self.lock).touch()
        blocker = os.path.join(d.name, "a-file")
        Path(blocker).touch()
        self.outdir = os.path.join(blocker, "out")
        env = {k: v for k, v in os.environ.items() if k != "EXPERIMENT_ROOT"}
        self.env = dict(env, BENCH_LOCK_FILE=self.lock)

    def run_entry(self, prefix, script, args):
        cmd = prefix + [sys.executable, str(ROOT / script)] + args + ["--outdir", self.outdir]
        return subprocess.run(cmd, cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=120)

    def hold_elsewhere(self):
        fd = os.open(self.lock, os.O_WRONLY)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(os.close, fd)

    def assert_stops(self, name, script, args):
        cases = {"plain": [], "taskset": ["taskset", "-c", "8-15"],
                 "hand-opened fd 9": ["bash", "-c", 'exec 9>"$BENCH_LOCK_FILE"; exec "$@"', "_"],
                 "other holder": ["bash", "-c", 'exec 9>"$BENCH_LOCK_FILE"; exec "$@"', "_"]}
        for case, prefix in cases.items():
            if case == "other holder":
                self.hold_elsewhere()
            with self.subTest(entry=name, case=case):
                r = self.run_entry(prefix, script, args)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(GATE, r.stderr)
                self.assertFalse(Path(self.outdir).exists())

    def test_measuring_entries_stop_without_the_lock(self):
        for name, (script, args) in {**ENTRIES, **REGEN}.items():
            self.setUp()
            self.assert_stops(name, script, args)

    def test_measuring_entries_pass_under_bench_lock(self):
        for name, (script, args) in ENTRIES.items():
            with self.subTest(entry=name):
                r = self.run_entry([LOCK], script, args)
                self.assertNotIn(GATE, r.stderr)
                self.assertIn("NotADirectoryError", r.stderr)

    def test_planning_needs_no_lock(self):
        r = self.run_entry([], "run_experiment.py", ["run", "--workload", "A", "--db", "orig", "--strategy", "2d", "--dry-run"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(GATE, r.stderr)


if __name__ == "__main__":
    unittest.main()
