"""scripts/bench_lock.sh --status reads /proc/locks and never takes the lock.

With a lock file in a temporary directory (BENCH_LOCK_FILE): a missing file is free and is not
created; a file another process holds with flock is held, and free again once it is released; and
while many --status calls run in a loop, every non-blocking flock this process tries succeeds, so a
runner started with flock -n at the same moment cannot fail because of --status. A held lock
stays held while other processes keep taking and releasing other flocks: /proc/locks read in
small pieces skips entries that move while it is read.
Run: python3 -m unittest tests.test_bench_lock_status
"""
import fcntl
import multiprocessing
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


def _churn(d, i, stop):
    fds = [os.open(os.path.join(d, f"c{i}_{k}"), os.O_CREAT | os.O_RDWR) for k in range(20)]
    while not stop.is_set():
        for f in fds:
            fcntl.flock(f, fcntl.LOCK_EX)
        for f in fds:
            fcntl.flock(f, fcntl.LOCK_UN)


class StatusUnderOtherLocks(unittest.TestCase):
    def test_a_held_lock_is_held_while_other_flocks_come_and_go(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        lock = Path(d.name) / "bench.lock"
        fd = os.open(lock, os.O_CREAT | os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        stop = multiprocessing.Event()
        procs = [multiprocessing.Process(target=_churn, args=(d.name, i, stop)) for i in range(4)]
        for p in procs:
            p.start()
        try:
            time.sleep(0.3)
            env = dict(os.environ, BENCH_LOCK_FILE=str(lock))
            said = [subprocess.run(["bash", str(LOCK_SH), "--status"], env=env, capture_output=True, text=True).stdout.split()[0]
                    for _ in range(100)]
        finally:
            stop.set()
            for p in procs:
                p.join()
        self.assertEqual(said.count("free"), 0, "--status said free while the lock was held")


if __name__ == "__main__":
    unittest.main()
