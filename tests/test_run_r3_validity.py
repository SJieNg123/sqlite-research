"""run_r3.validity: the chunk_pages cap (ChunkCap) and the lead rule per CPU configuration (LeadRule).

ChunkCap: run_r3.validity voids a run whose chunked hints could be cut short by the readahead window.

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



LEAD = {"name": "Dump lead L=2000us", "bg": "Dump", "bg_hint": "chunked", "bg_lead_us": 2000}
OVERLAP = {"name": "Dump lead L=0us", "bg": "Dump", "bg_hint": "chunked", "bg_lead_us": 0}
HYBRID = {"name": "Dump hybrid", "fg": "Skel", "fg_hint": "perpage", "bg": "Dump-Skel", "bg_hint": "chunked",
          "bg_lead_us": 0}
UNCHECKED = ("b100", "b14", "u_w200")
GRID = [L for L in run_r3.load_config()[0]["lead_us_grid"] if L > 0]


class LeadRule(unittest.TestCase):
    """L > 0: configuration a (lead_checked) voids a lead more than lead_tolerance_us off; the
    others keep any lead the record gives, since the analysis uses it, and void a missing or
    negative one. L = 0: every configuration voids a wake-up more than lead_tolerance_us after t0."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        self.plans, self.attempt = root / "plans", root / "attempt-1"
        self.plans.mkdir()
        self.attempt.mkdir()
        (self.plans / "Dump.csv").write_text("page_number,file_offset\n2,4096\n3,8192\n4,12288\n")
        (self.plans / "Skel.csv").write_text("page_number,file_offset\n2,4096\n")
        (self.plans / "Dump-Skel.csv").write_text("page_number,file_offset\n3,8192\n4,12288\n")
        (self.plans / "oracle.csv").write_text("op_no,rows_returned,bytes_returned\n1,1,100\n2,1,100\n")
        (self.attempt / "timeline.csv").write_text("op_no,t_end_ns\n1,10\n2,20\n")
        (self.attempt / "ops_head.csv").write_text(
            "op_no,op_type,target_id,rows_returned,bytes_returned,elapsed_ns,majflt_delta,minflt_delta\n"
            "1,read,5,1,100,9,0,0\n2,read,6,1,100,9,0,0\n")

    def judge(self, arm, config, helper_start_ns, helper_wake_ns=0, checked=("a",)):
        fg = {"Skel": 1, "Dump": 3}.get(arm.get("fg"), 0)
        bg = {"Dump": 3, "Dump-Skel": 2}[arm["bg"]]
        start = "" if helper_start_ns is None else f" helper_start={helper_start_ns}"
        (self.attempt / "run-1.log").write_text(
            "verify_cold_pct=0.0 resident=0/3\n"
            f"dispatch fg_plan=x fg_hint=perpage fg_pages={fg} fg_calls=1 bg_plan=y bg_hint=chunked bg_pages={bg} bg_calls=1\n"
            f"dispatch_ns fg_end=1 helper_wake={helper_wake_ns}{start} helper_end=5 t0_minus_wake=0 fg_errors=0 bg_errors=0\n")
        cfg = {"chunk_pages": 32, "timeline_ops": 2, "lead_tolerance_us": 10,
               "cpu_configs": {name: {"cpu_max": None, "lead_checked": name in checked} for name in ("a",) + UNCHECKED}}
        reasons, lead, _details = run_r3.validity(cfg, {"arm": arm, "config": config}, self.attempt, self.plans, 0, "128")
        return reasons, lead

    def test_a_voids_a_lead_more_than_the_tolerance_off(self):
        for L in GRID:
            with self.subTest(L=L):
                arm = dict(LEAD, bg_lead_us=L)
                self.assertEqual(self.judge(arm, "a", -L * 1000), ([], f"{L:.1f}"))
                self.assertEqual(self.judge(arm, "a", -(L + 9) * 1000)[0], [])
                self.assertEqual(self.judge(arm, "a", -(L + 11) * 1000), (["lead"], f"{L + 11:.1f}"))
                self.assertEqual(self.judge(arm, "a", -(L - 11) * 1000), (["lead"], f"{L - 11:.1f}"))

    def test_other_configurations_keep_a_far_lead_and_record_it(self):
        for config in UNCHECKED:
            for L in GRID:
                with self.subTest(config=config, L=L):
                    arm = dict(LEAD, bg_lead_us=L)
                    self.assertEqual(self.judge(arm, config, -29_000_000), ([], "29000.0"))
                    self.assertEqual(self.judge(arm, config, -(L + 900) * 1000), ([], f"{L + 900:.1f}"))
                    self.assertEqual(self.judge(arm, config, 0), ([], "-0.0"))

    def test_other_configurations_void_a_missing_lead(self):
        for config in UNCHECKED:
            with self.subTest(config=config):
                self.assertEqual(self.judge(LEAD, config, None), (["lead"], "-0.0"))

    def test_other_configurations_void_a_negative_lead(self):
        for config in UNCHECKED:
            with self.subTest(config=config):
                self.assertEqual(self.judge(LEAD, config, 1_000), (["lead"], "-1.0"))

    def test_the_lead_checked_field_decides_not_the_configuration_name(self):
        swapped = ("b100",)
        self.assertEqual(self.judge(LEAD, "a", -29_000_000, checked=swapped), ([], "29000.0"))
        self.assertEqual(self.judge(LEAD, "b100", -29_000_000, checked=swapped)[0], ["lead"])
        self.assertEqual(self.judge(LEAD, "b100", -2_000_000, checked=swapped)[0], [])

    def test_zero_lead_checks_the_wake_up_in_every_configuration(self):
        for arm in (OVERLAP, HYBRID):
            for config in ("a",) + UNCHECKED:
                with self.subTest(arm=arm["name"], config=config):
                    self.assertEqual(self.judge(arm, config, 3_000_000, helper_wake_ns=5_000)[0], [])
                    self.assertEqual(self.judge(arm, config, 3_000_000, helper_wake_ns=11_000)[0], ["lead"])

    def test_shipped_config_checks_the_lead_only_in_configuration_a(self):
        cfg, _h = run_r3.load_config()
        self.assertEqual({name: c["lead_checked"] for name, c in cfg["cpu_configs"].items()},
                         {"a": True, "b100": False, "b14": False, "u_w200": False})


if __name__ == "__main__":
    unittest.main()
