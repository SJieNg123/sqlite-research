"""verify.sh doctor: a rebuild-compare that finds the bench lock taken is a WARN, not a FAIL.

doctor checks the lock with --status first and skips every rebuild while it is held; the
exit-75 branch inside fresh() covers a benchmark that takes the lock after that check.
These tests run doctor's own fresh(), pass(), fail() and note(), taken unchanged from
verify.sh, with the real scripts/bench_lock.sh on a private BENCH_LOCK_FILE, so the real
bench lock is never taken. The rebuild compiled is the warmer, the smallest binary.
Run: python3 -m unittest tests.test_verify_doctor_lock
"""
import fcntl
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERIFY = ROOT / ".claude/skills/verify/verify.sh"
WARMER = ROOT / "pipeline/engine/prefetch_warmer/src/warmer"
SCRIPT = r'''
REPO="$1"; LOCK="$REPO/scripts/bench_lock.sh"; ok=0; bad=0; warn=0
eval "$(sed -n '/^pass()/,/^note()/p; /^fresh()/,/^}/p' "$2")"
fresh "$3" warmer.c
echo "ok=$ok bad=$bad warn=$warn"
'''


@unittest.skipUnless(WARMER.exists(), f"{WARMER} is not built")
class DoctorRebuildLock(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.lock = os.path.join(d.name, "bench.lock")
        Path(self.lock).touch()

    def fresh(self):
        env = dict(os.environ, BENCH_LOCK_FILE=self.lock)
        r = subprocess.run(["bash", "-c", SCRIPT, "_", str(ROOT), str(VERIFY), str(WARMER)],
                           env=env, capture_output=True, text=True, timeout=300)
        return r.stdout

    def test_lock_taken_by_another_process_is_a_warn(self):
        fd = os.open(self.lock, os.O_WRONLY)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(os.close, fd)
        out = self.fresh()
        self.assertIn("WARN  skipped rebuild-compare of pipeline/engine/prefetch_warmer/src/warmer", out)
        self.assertIn("ok=0 bad=0 warn=1", out)

    def test_free_lock_compares_the_build(self):
        out = self.fresh()
        self.assertIn("ok=1 bad=0 warn=0", out, out)


if __name__ == "__main__":
    unittest.main()
