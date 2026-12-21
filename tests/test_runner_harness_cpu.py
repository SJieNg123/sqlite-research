"""The final batch's runners reach the harness with --cpu 10 under scripts/bench_lock.sh.

Each runner pins itself off the harness's CPU (cpu_guard.pin_runner) before it builds the harness
argv, and run_experiment.cpu_flag refuses a harness CPU outside the mask bench_lock.sh gave the
process (8-15). The runners run for real under bench_lock.sh with a private BENCH_LOCK_FILE and
EXPERIMENT_HARNESS pointing at a stub that logs its argv and kills the runner, so nothing is
measured. aging drops the page cache itself before its first harness call, so its wrapper replaces
run_experiment.DROP_CACHES with `true`; the real drop-caches never runs.
Run: python3 -m unittest tests.test_runner_harness_cpu
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = str(ROOT / "scripts/bench_lock.sh")
STUB = '#!/bin/sh\nprintf "%s\\n" "$*" >> "$STUB_LOG"\nkill -TERM $PPID\nexit 1\n'
AGING = ("import sys; sys.path.insert(0, sys.argv[1]); import run_experiment as R; "
         "R.DROP_CACHES = 'true'; sys.argv = ['run_experiment.py'] + sys.argv[2:]; sys.exit(R.main() or 0)")
ENTRIES = {
    "run": [str(ROOT / "run_experiment.py"), "run", "--workload", "A", "--db", "orig", "--strategy", "2d",
            "--pread-reps", "1", "--async-reps", "1"],
    "ycsb run": [str(ROOT / "run_experiment_ycsb.py"), "run", "--workload", "YC", "--db", "orig",
                 "--strategy", "2d", "--pread-reps", "1", "--async-reps", "1"],
    "aging": ["-c", AGING, str(ROOT), "aging", "--workload", "YD", "--db", "orig", "--checkpoints", "1", "--reps", "1"],
}


class RunnerHarnessCpu(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        stub = self.dir / "harness"
        stub.write_text(STUB)
        stub.chmod(0o755)
        self.log = self.dir / "argv.log"
        env = {k: v for k, v in os.environ.items() if k != "EXPERIMENT_ROOT"}
        self.env = dict(env, BENCH_LOCK_FILE=str(self.dir / "lock"), EXPERIMENT_HARNESS=str(stub),
                        STUB_LOG=str(self.log))

    def harness_calls(self, name, cpu):
        args = ENTRIES[name] + ["--outdir", str(self.dir / "out")]
        if name != "aging":
            args += ["--cpu", str(cpu)]
        r = subprocess.run([LOCK, sys.executable] + args, cwd=ROOT, env=self.env, capture_output=True,
                           text=True, timeout=300)
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        return r, [c.split() for c in calls]

    def test_each_runner_reaches_the_harness_with_cpu_10(self):
        for name in ENTRIES:
            with self.subTest(runner=name):
                self.log.unlink(missing_ok=True)
                r, calls = self.harness_calls(name, 10)
                self.assertEqual(len(calls), 1, r.stderr[-600:])
                argv = calls[0]
                self.assertEqual(argv[argv.index("--cpu") + 1], "10")

    def test_a_harness_cpu_outside_the_bench_lock_mask_still_stops_before_the_harness(self):
        r, calls = self.harness_calls("run", 2)
        self.assertEqual(r.returncode, 1)
        self.assertIn("--cpu 2 is outside", r.stderr)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
