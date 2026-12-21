"""scripts/bench_lock.sh --status reads /proc/locks and never takes the lock.

With a lock file in a temporary directory (BENCH_LOCK_FILE): a missing file is free and is not
created; a file another process holds with flock is held, and free again once it is released; and
while many --status calls run in a loop, every non-blocking flock this process tries succeeds, so a
runner started with flock -n at the same moment cannot fail because of --status.
Run: python3 -m unittest tests.test_bench_lock_status
"""
import fcntl
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK_SH = ROOT / "scripts" / "bench_lock.sh"
HOLD = "import fcntl, sys, time\nf = open(sys.argv[1], 'w')\nfcntl.flock(f, fcntl.LOCK_EX)\nprint('held', flush=True)\ntime.sleep(60)\n"


class Status(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.lock = Path(d.name) / "bench.lock"
        self.env = dict(os.environ, BENCH_LOCK_FILE=str(self.lock))

    def status(self):
        r = subprocess.run(["bash", str(LOCK_SH), "--status"], env=self.env, capture_output=True, text=True)
        verdict, line = r.stdout.splitlines()
        self.assertEqual(line, f"{verdict} {self.lock}")
        return verdict, r.returncode

    def test_a_missing_lock_file_is_free_and_is_not_created(self):
        self.assertEqual(self.status(), ("free", 0))
        self.assertFalse(self.lock.exists())

    def test_a_lock_another_process_holds_is_held_until_it_is_released(self):
        holder = subprocess.Popen([sys.executable, "-c", HOLD, str(self.lock)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        self.assertEqual(self.status(), ("held", 1))
        holder.kill()
        holder.wait()
        self.assertEqual(self.status(), ("free", 0))

    def test_status_never_takes_the_lock(self):
        self.lock.touch()
        loop = f'end=$((SECONDS+2)); while [ $SECONDS -lt $end ]; do bash {LOCK_SH} --status >/dev/null; done'
        callers = [subprocess.Popen(["bash", "-c", loop], env=self.env) for _ in range(20)]
        self.addCleanup(lambda: [p.kill() for p in callers])
        tries = failures = 0
        with open(self.lock, "w") as f:
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                tries += 1
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(f, fcntl.LOCK_UN)
                except BlockingIOError:
                    failures += 1
        for p in callers:
            p.wait()
        self.assertGreater(tries, 1000)
        self.assertEqual(failures, 0)


if __name__ == "__main__":
    unittest.main()
