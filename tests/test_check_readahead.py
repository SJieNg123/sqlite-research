"""scripts/check_readahead.py on a small temporary file. The file lives under the home directory:
/tmp is tmpfs here, which cannot drop pages, so it would not be cold after DONTNEED.
Run: python3 -m unittest tests.test_check_readahead"""
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_readahead as C  # noqa: E402

PAGES = 512
FIELDS = {"utc", "path", "size", "page_size", "offset", "length", "pages_requested", "cold_before", "readahead_ret",
          "pages_resident_0ms", "pages_resident_10ms", "pages_resident_100ms", "pages_resident_1s", "pages_resident",
          "read_ahead_kb", "kernel"}


class CheckReadahead(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.file = self.dir / "f"
        self.file.write_bytes(os.urandom(PAGES * 4096))
        fd = os.open(self.file, os.O_RDONLY)
        os.fsync(fd)
        os.close(fd)

    def test_the_record_has_every_field_and_the_count_is_within_bounds(self):
        rec = C.check(self.file, delays_ms=(0, 10, 100, 1000))
        self.assertEqual(set(rec), FIELDS)
        self.assertEqual(rec["pages_requested"], PAGES)
        for k in ("pages_resident_0ms", "pages_resident_10ms", "pages_resident_100ms", "pages_resident_1s", "pages_resident"):
            self.assertTrue(0 <= rec[k] <= rec["pages_requested"], (k, rec[k]))
        self.assertEqual(rec["pages_resident"], rec["pages_resident_1s"])

    def test_dontneed_empties_the_cache_and_one_readahead_then_delivers_pages(self):
        rec = C.check(self.file)
        self.assertEqual(rec["cold_before"], 0)
        self.assertGreater(rec["pages_resident"], 0)

    def test_without_the_readahead_call_nothing_is_resident(self):
        with mock.patch.object(C, "readahead", lambda fd, off, n: 0):
            rec = C.check(self.file, delays_ms=(0, 10))
        self.assertEqual((rec["cold_before"], rec["pages_resident_0ms"], rec["pages_resident"]), (0, 0, 0))

    def test_a_failing_readahead_call_raises(self):
        with mock.patch.object(C, "readahead", lambda fd, off, n: -1), self.assertRaises(OSError):
            C.check(self.file, delays_ms=(0,))

    def test_the_range_is_the_one_asked_for(self):
        seen = []
        with mock.patch.object(C, "readahead", lambda fd, off, n: seen.append((off, n)) or 0):
            rec = C.check(self.file, offset=4096 * 8, length=4096 * 16, delays_ms=(0,))
        self.assertEqual(seen, [(4096 * 8, 4096 * 16)])
        self.assertEqual((rec["offset"], rec["length"], rec["pages_requested"]), (4096 * 8, 4096 * 16, 16))

    def test_a_file_that_does_not_drop_is_refused_before_the_call(self):
        import mmap
        fd = os.open(self.file, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        m = mmap.mmap(fd, 0, prot=mmap.PROT_READ)
        self.addCleanup(m.close)
        sum(m[i * 4096] for i in range(PAGES // 2))
        seen = []
        with mock.patch.object(C, "readahead", lambda fd, off, n: seen.append(off) or 0), self.assertRaises(C.NotCold):
            C.check(self.file, delays_ms=(0,))
        self.assertEqual(seen, [])

    def test_pages_requested_counts_every_page_the_range_touches(self):
        with mock.patch.object(C, "readahead", lambda fd, off, n: 0):
            for off, n, want in ((4000, 200, 2), (100, 4096, 2), (4096, 4096, 1), (4096 * (PAGES - 2), 10 ** 9, 2)):
                self.assertEqual(C.check(self.file, offset=off, length=n, delays_ms=(0,))["pages_requested"], want, (off, n))

    def test_a_range_outside_the_file_is_refused(self):
        seen = []
        with mock.patch.object(C, "readahead", lambda fd, off, n: seen.append(off) or 0):
            for off, n in ((-4096, 4096), (PAGES * 4096, 4096), (0, 0), (0, -1)):
                with self.assertRaises(ValueError, msg=(off, n)):
                    C.check(self.file, offset=off, length=n, delays_ms=(0,))
        self.assertEqual(seen, [])

    def test_the_cli_writes_nothing_for_a_file_that_is_not_cold(self):
        import mmap
        fd = os.open(self.file, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        m = mmap.mmap(fd, 0, prot=mmap.PROT_READ)
        self.addCleanup(m.close)
        sum(m[i * 4096] for i in range(PAGES // 2))
        out = self.dir / "o.jsonl"
        r = self.run_cli(str(self.file), "--out", str(out))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not cold", r.stderr)
        self.assertFalse(out.exists())

    def run_cli(self, *args, lock=True):
        lockf = self.dir / "lock"
        fd = os.open(lockf, os.O_CREAT | os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
        env = dict(os.environ, BENCH_LOCK_FILE=str(lockf))
        r = subprocess.run(["taskset", "-c", "8-15", sys.executable, str(ROOT / "scripts/check_readahead.py"), *args],
                           env=env, capture_output=True, text=True, pass_fds=(fd, 9) if lock else (), preexec_fn=(lambda: os.dup2(fd, 9)) if lock else None)
        os.close(fd)
        return r

    def test_the_cli_prints_one_line_and_appends_it_to_out(self):
        out = self.dir / "o.jsonl"
        for _ in range(2):
            r = self.run_cli(str(self.file), "--out", str(out))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(len(r.stdout.splitlines()), 1)
        lines = out.read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(set(json.loads(lines[0])), FIELDS)
        self.assertEqual(json.loads(r.stdout), json.loads(lines[1]))

    def test_the_cli_refuses_without_the_bench_lock(self):
        out = self.dir / "o.jsonl"
        r = self.run_cli(str(self.file), "--out", str(out), lock=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("bench lock", r.stderr)
        self.assertFalse(out.exists())

    def test_a_missing_file_is_a_failure_and_writes_nothing(self):
        out = self.dir / "o.jsonl"
        r = self.run_cli(str(self.dir / "nope"), "--out", str(out))
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
