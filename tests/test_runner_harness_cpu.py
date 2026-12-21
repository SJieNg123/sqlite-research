"""The final batch's runners reach the harness with --cpu 10 under scripts/bench_lock.sh.

Each runner pins itself off the harness's CPU (cpu_guard.pin_runner) before it builds the harness
argv. run_experiment.cpu_flag refuses a harness CPU outside bench_lock.sh's CPU set (its CPUS= line,
8-15), whatever mask the process has, and require_bench_lock refuses a process that started outside
that set, even when it holds the lock. The runners run for real under bench_lock.sh with a private
BENCH_LOCK_FILE and EXPERIMENT_HARNESS pointing at a stub that logs its argv and kills the runner,
so nothing is measured. aging drops the page cache itself before its first harness call, so its
wrapper replaces run_experiment.DROP_CACHES with `true`. --regen-hotsets drops the page cache and
calls the residency checker and gen_hotleaves.py, and writes the hotsets and the freeze manifest:
its wrapper points all of them into the test's temporary directory, and its drop-caches stub only
logs. The real drop-caches never runs.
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
REGEN_WRAP = ("import importlib, sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
              "M = importlib.import_module(sys.argv[2]); S = Path(sys.argv[3]); "
              "M.DROP_CACHES = str(S / 'drop-caches'); M.RESIDENCY_CHECKER = M.GEN_HOTLEAVES = S / 'tool'; "
              "M.ENV_SH = Path('/dev/null'); M.SLRU_RUNS, M.ACCESS_RUNS = S / 'slru', S / 'access'; "
              "M.FREEZE_PATH = S / 'freeze.sha256'; sys.argv = [sys.argv[2] + '.py'] + sys.argv[4:]; "
              "sys.exit(M.main() or 0)")
REGEN = {"regen": ("run_experiment", "A"), "ycsb regen": ("run_experiment_ycsb", "YC")}
CPU_POLICY = "outside bench_lock.sh's CPUs"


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

    def test_a_harness_cpu_outside_the_bench_lock_mask_stops_before_anything_is_written(self):
        """No env.sh run, no output directory: the CPU is refused right after the lock check."""
        for name in ("run", "ycsb run"):
            with self.subTest(runner=name):
                r, calls = self.harness_calls(name, 2)
                self.assertEqual(r.returncode, 1)
                self.assertIn("--cpu 2 is outside", r.stderr)
                self.assertNotIn("ENV", r.stdout + r.stderr)
                self.assertEqual(calls, [])
                self.assertFalse((self.dir / "out").exists())

    def regen_calls(self, name, cpu, prefix=()):
        module, workload = REGEN[name]
        for f, text in (("drop-caches", '#!/bin/sh\necho drop-caches >> "$STUB_LOG"\n'), ("tool", "#!/bin/sh\n")):
            (self.dir / f).write_text(text)
            (self.dir / f).chmod(0o755)
        args = ["-c", REGEN_WRAP, str(ROOT), module, str(self.dir), "run", "--regen-hotsets", "--yes",
                "--workload", workload, "--db", "orig", "--regen-k", "10", "--cpu", str(cpu),
                "--outdir", str(self.dir / "out")]
        self.log.unlink(missing_ok=True)
        r = subprocess.run([LOCK, *prefix, sys.executable] + args, cwd=ROOT, env=self.env, capture_output=True,
                           text=True, timeout=300)
        return r, self.log.read_text().splitlines() if self.log.exists() else []

    def test_regen_hotsets_reaches_the_harness_with_cpu_10(self):
        for name in REGEN:
            with self.subTest(runner=name):
                r, calls = self.regen_calls(name, 10)
                self.assertEqual(len(calls), 2, r.stderr[-600:])
                self.assertEqual(calls[0], "drop-caches")
                argv = calls[1].split()
                self.assertIn("--cpu", argv, calls[1])
                self.assertEqual(argv[argv.index("--cpu") + 1], "10")

    def test_regen_hotsets_with_a_cpu_outside_the_bench_lock_set_stops_before_the_cache_drop(self):
        for name in REGEN:
            with self.subTest(runner=name):
                r, calls = self.regen_calls(name, 2)
                self.assertEqual(r.returncode, 1)
                self.assertIn("--cpu 2 is outside", r.stderr)
                self.assertEqual(calls, [])

    def test_cpu_flag_refuses_a_cpu_outside_the_bench_lock_set_whatever_the_process_mask(self):
        probe = "import sys, run_experiment as R; print(R.cpu_flag(int(sys.argv[1])))"
        for cpus in ("0-15", "8-9"):
            for cpu, ok in ((2, False), (10, True), (15, True), (16, False)):
                with self.subTest(mask=cpus, cpu=cpu):
                    r = subprocess.run(["taskset", "-c", cpus, sys.executable, "-c", probe, str(cpu)], cwd=ROOT,
                                       env=self.env, capture_output=True, text=True, timeout=60)
                    if ok:
                        self.assertEqual(r.returncode, 0, r.stderr)
                        self.assertEqual(r.stdout.strip(), f"['--cpu', '{cpu}']")
                    else:
                        self.assertEqual(r.returncode, 1)
                        self.assertIn(f"--cpu {cpu} is outside", r.stderr)

    def test_a_runner_started_on_a_wider_mask_under_the_lock_stops_before_the_harness(self):
        for name in ("run", "ycsb run"):
            for cpu in (2, 10):
                with self.subTest(runner=name, cpu=cpu):
                    self.log.unlink(missing_ok=True)
                    args = ENTRIES[name] + ["--outdir", str(self.dir / "out"), "--cpu", str(cpu)]
                    r = subprocess.run([LOCK, "taskset", "-c", "0-15", sys.executable] + args, cwd=ROOT,
                                       env=self.env, capture_output=True, text=True, timeout=300)
                    self.assertEqual(r.returncode, 1)
                    self.assertIn(CPU_POLICY, r.stderr)
                    self.assertFalse(self.log.exists())
                    self.assertFalse((self.dir / "out").exists())

    def test_regen_started_on_a_wider_mask_under_the_lock_stops_before_the_cache_drop(self):
        for name in REGEN:
            with self.subTest(runner=name):
                r, calls = self.regen_calls(name, 10, prefix=("taskset", "-c", "0-15"))
                self.assertEqual(r.returncode, 1)
                self.assertIn(CPU_POLICY, r.stderr)
                self.assertEqual(calls, [])

    def test_a_hand_taken_lock_without_bench_locks_cpu_set_stops_before_the_harness(self):
        """exec 9>lock; flock -n 9 holds the lock as bench_lock.sh does, but the process keeps the
        caller's mask (here 0-15): it is refused for the mask, not for the lock."""
        args = ENTRIES["run"] + ["--outdir", str(self.dir / "out"), "--cpu", "10"]
        r = subprocess.run(["taskset", "-c", "0-15", "bash", "-c", 'exec 9>"$BENCH_LOCK_FILE"; flock -n 9 || exit 99; exec "$@"',
                            "_", sys.executable] + args, cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 1)
        self.assertIn(CPU_POLICY, r.stderr)
        self.assertNotIn("does not hold the bench lock", r.stderr)
        self.assertFalse(self.log.exists())

    def test_the_lock_check_reads_the_starting_mask_not_the_current_one(self):
        probe = "import os, run_experiment as R; os.sched_setaffinity(0, {8}); R.require_bench_lock(); print('passed')"
        for mask, ok in (("8-15", True), ("0-15", False)):
            with self.subTest(mask=mask):
                r = subprocess.run([LOCK, "taskset", "-c", mask, sys.executable, "-c", probe], cwd=ROOT,
                                   env=self.env, capture_output=True, text=True, timeout=60)
                self.assertEqual((r.returncode, r.stdout.strip()), (0, "passed") if ok else (1, ""), r.stderr)
                if not ok:
                    self.assertIn(CPU_POLICY, r.stderr)


if __name__ == "__main__":
    unittest.main()
