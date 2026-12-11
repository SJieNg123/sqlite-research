"""run_r3.validity voids a run whose chunked hints could be cut short by the readahead window.

One POSIX_FADV_WILLNEED delivers at most read_ahead_kb * 1024 / 4096 pages and still returns
success, so chunk_pages above that would hint pages that never arrive. Each case builds a minimal
run record that passes every other validity check, so chunk_pages is the only possible reason.
Run: python3 -m unittest tests.test_run_r3_validity
"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import run_r3  # noqa: E402

CHUNKED = {"name": "Dump serial-chunked", "fg": "Dump", "fg_hint": "chunked"}
PERPAGE = {"name": "Dump serial-perpage", "fg": "Dump", "fg_hint": "perpage"}


class ChunkCap(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        self.plans, self.attempt = root / "plans", root / "attempt-1"
        self.plans.mkdir()
        self.attempt.mkdir()
        (self.plans / "Dump.csv").write_text("page_number,file_offset\n2,4096\n3,8192\n4,12288\n")
        (self.plans / "oracle.csv").write_text("op_no,rows_returned,bytes_returned\n1,1,100\n2,1,100\n")
        (self.attempt / "run-1.log").write_text(
            "verify_cold_pct=0.0 resident=0/3\n"
            "dispatch fg_plan=x fg_hint=chunked fg_pages=3 fg_calls=1 bg_plan=(none) bg_hint=chunked bg_pages=0 bg_calls=0\n"
            "dispatch_ns fg_end=1 helper_wake=0 helper_start=0 helper_end=0 t0_minus_wake=0 fg_errors=0 bg_errors=0\n"
            "dispatch_cpu_stat M=2 nr_periods=0 nr_throttled=0 throttled_usec=0 cpu_max=max 100000 (t0 to t_end[M])\n")
        (self.attempt / "timeline.csv").write_text("op_no,t_end_ns\n1,10\n2,20\n")
        (self.attempt / "ops_head.csv").write_text(
            "op_no,op_type,target_id,rows_returned,bytes_returned,elapsed_ns,majflt_delta,minflt_delta\n"
            "1,read,5,1,100,9,0,0\n2,read,6,1,100,9,0,0\n")

    def judge(self, arm, chunk_pages, read_ahead_kb):
        cfg = {"chunk_pages": chunk_pages, "timeline_ops": 2, "lead_tolerance_us": 10,
               "cpu_configs": {"a": {"cpu_max": None}}}
        return run_r3.validity(cfg, {"arm": arm, "config": "a"}, self.attempt, self.plans, 0, read_ahead_kb)

    def test_chunk_within_the_window_is_valid(self):
        reasons, _lead, details = self.judge(CHUNKED, 32, "128")
        self.assertEqual(reasons, [])
        self.assertEqual(details, [])

    def test_chunk_above_the_window_is_void_with_the_reason(self):
        reasons, _lead, details = self.judge(CHUNKED, 64, "128")
        self.assertEqual(reasons, ["chunk_pages"])
        self.assertEqual(details, ["chunk_pages 64 > read_ahead_kb 128 * 1024 / 4096 = 32"])

    def test_a_smaller_window_lowers_the_cap(self):
        reasons, _lead, details = self.judge(CHUNKED, 32, "64")
        self.assertEqual(reasons, ["chunk_pages"])
        self.assertIn("= 16", details[0])

    def test_per_page_hints_are_not_affected(self):
        reasons, _lead, _details = self.judge(PERPAGE, 64, "128")
        self.assertEqual(reasons, [])

    def test_unreadable_read_ahead_kb_is_void(self):
        reasons, _lead, details = self.judge(CHUNKED, 32, "unknown")
        self.assertEqual(reasons, ["chunk_pages"])
        self.assertIn("cannot be checked", details[0])

    def test_shipped_config_passes_on_this_disk(self):
        cfg, _h = run_r3.load_config()
        fp = run_r3.fingerprint(cfg["cpu"])
        for arm in run_r3.expand_arms(cfg):
            self.assertIsNone(run_r3.chunk_cap_problem(cfg, arm, fp["read_ahead_kb"]), arm["name"])


if __name__ == "__main__":
    unittest.main()
