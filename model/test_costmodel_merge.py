"""Merge test for model/costmodel.py (notes/costmodel-spec.md section 8) and checks of the spec model.

Usage: python3 -I model/test_costmodel_merge.py
  COSTMODEL_REFERENCE_DIR overrides model/reference (used to show the test fails on a changed reference).
"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import costmodel as cm

REFERENCE = Path(os.environ.get("COSTMODEL_REFERENCE_DIR", HERE / "reference"))
OUTPUTS = {"r3": "r3_cumulative_model.out", "r2": "r2_block_model.out"}

# One entry per adopted rule change and output: {"output": "r3" or "r2", "lines": [1-based line
# numbers it changes, empty when it changes none], "change": what rule changed, "evidence": where it
# is recorded}. The header rule failed its held-out check: mmap keeps readaround, pread keeps head12.
_FIRST_WINDOW = {"change": "a hint makes only the first min(k, read_ahead_kb / 4) pages of its range resident",
                 "evidence": "prereg/R4-calib-amend5.md; results/2026-12-12-4751e2d-ea5c186d (400/400 samples); "
                             "scratch check in .audit/r4-costmodel.tsv (74cd187)"}
RULE_CHANGES = [dict(_FIRST_WINDOW, output="r3", lines=[]), dict(_FIRST_WINDOW, output="r2", lines=[])]


def differing_lines(got, want):
    n = max(len(got), len(want))
    pad = lambda v: v + [None] * (n - len(v))
    return {i + 1 for i, (g, w) in enumerate(zip(pad(got), pad(want))) if g != w}


def r3_misses(paths, resident, model):
    """misses() of prereg/design/r3_cumulative_model.py at r3-overlap, unchanged: the oracle."""
    RA = 32
    resident, out = set(resident), []
    for pages in paths:
        n = 0
        for p in pages:
            if p in resident:
                continue
            n += 1
            if model == "readaround":
                resident.update(range(max(1, p - RA // 2), p + RA // 2))
            elif model == "head12" and p == 1:
                resident.update(range(1, 13))
            else:
                resident.add(p)
        out.append(n)
    return out


class MergeReproducesLegacyOutputs(unittest.TestCase):
    def test_every_difference_is_a_listed_rule_change(self):
        for name, ref in OUTPUTS.items():
            out = subprocess.run([sys.executable, "-I", str(HERE / "costmodel.py"), name],
                                 check=True, capture_output=True).stdout
            want = (REFERENCE / ref).read_bytes()
            changes = [c for c in RULE_CHANGES if c["output"] == name]
            listed = {n for c in changes for n in c["lines"]}
            if not listed:
                self.assertEqual(out, want, f"{name}: output is not byte-identical to {ref}")
            differing = differing_lines(out.decode().splitlines(), want.decode().splitlines())
            self.assertEqual(differing - listed, set(), f"{name}: lines differ with no listed rule change")
            self.assertEqual(listed - differing, set(), f"{name}: a listed rule change line does not differ")


class ColdReadCountsMatchR3(unittest.TestCase):
    def test_all_workloads_seeds_plans_rules_over_the_full_trace(self):
        db = open(cm.DB, "rb")
        self.addCleanup(db.close)
        tree, checked = cm.Tree(db), 0
        for w in cm.WORKLOADS:
            for s in cm.SEEDS:
                paths = cm.trace_paths(tree, w, s)
                stems = dict(cm.PLANS, **{"Dump-N": cm.DUMP_N[w]})
                residents = [[]] + [cm.plan_pages(w, s, st) for st in stems.values()]
                for resident in residents:
                    for rule in ("page", "readaround", "head12"):
                        got = [len(q) for q in cm.cold_reads(rule, resident, paths)]
                        want = r3_misses(paths, resident, rule)
                        self.assertEqual(got[:100], want[:100], (w, s, rule, "M = 100"))
                        self.assertEqual(got, want, (w, s, rule, "full trace"))
                        checked += 1
        self.assertEqual(checked, 30 * 5 * 3)


def calibration(**overrides):
    median = {}
    for config in cm.CONFIGS:
        for storage in ("mmap", "pread"):
            cell = {("lmiss", 1): 200.0, ("lmiss_hdr4", 1): 120.0, ("lmiss_hdr1", 1): 60.0,
                    ("warm_page", 1): 2.0, ("warm_hdr", 1): 1.0,
                    ("dispatch", 1): 1.0, ("dispatch", 8): 8.0, ("dispatch", 32): 20.0}
            for (q, k), v in cell.items():
                median[q, storage, config, k] = v
    median.update(overrides.get("median", {}))
    return cm.Calibration(median, {(m, c): 70.0 for m in cm.DELIVERY for c in cm.CONFIGS}, 32)


class SpecModel(unittest.TestCase):
    def test_c_dispatch_interpolates_between_measured_k(self):
        cal = calibration()
        d = lambda k: cm.c_dispatch(cal, k, "mmap", "u")
        self.assertEqual([d(1), d(8), d(32)], [1.0, 8.0, 20.0])
        self.assertAlmostEqual(d(4), 1.0 + 7.0 * 3 / 7)
        self.assertAlmostEqual(d(20), 8.0 + 12.0 * 12 / 24)
        for k in (0, 33):
            with self.assertRaises(cm.NotCalibrated):
                d(k)
        wide = calibration(median={("dispatch", "mmap", "u", 128): 50.0})
        self.assertAlmostEqual(cm.c_dispatch(wide, 80, "mmap", "u"), 20.0 + 30.0 * 48 / 96)
        with self.assertRaises(cm.NotCalibrated):
            cm.c_dispatch(wide, 129, "mmap", "u")

    def test_hint_calls_chunk_adjacent_runs_at_32_pages(self):
        pages = [5, 2, 3, 3, 100] + list(range(200, 270))
        self.assertEqual(cm.hint_calls(pages, "perpage"), [1] * 74)
        self.assertEqual(cm.hint_calls(pages, "coalesce"), [2, 1, 1, 32, 32, 6])
        self.assertEqual(cm.hint_calls(range(1, 65), "coalesce"), [32, 32])
        self.assertEqual(cm.hint_calls(pages, "bulk"), [2, 1, 1, 70])

    def test_header_event_kind_depends_on_page_2(self):
        path = [[1, 2, 50]]
        kinds = lambda rule, resident: [e.kind for e in cm.cold_reads(rule, resident, path)[0]]
        self.assertEqual(kinds("page", []), ["hdr4", "page", "page"])
        self.assertEqual(kinds("page", [2]), ["hdr1", "page"])
        self.assertEqual(kinds("page", [1, 2]), ["page"])
        self.assertEqual(kinds("readaround", []), ["hdr4", "page"])
        self.assertEqual(kinds("head12", [2]), ["hdr1", "page"])
        self.assertEqual(kinds("block128k", []), ["block", "block"])

    def test_busy_configuration_gives_a_point(self):
        cal, path = calibration(), [[1, 2, 50]]
        p = cm.predict_dT(cal, path, [2, 50], "async", "mmap", "u", rule="page")
        # K: page 2, hdr4 1, hdr1 -1; D = 70 + 2 calls at k = 1.
        self.assertAlmostEqual(p.point, 2 * (200 - 2) + (120 - 1) - (60 - 1) - (70 + 2 * 1.0))
        self.assertIsNone(p.interval)

    def test_sleep_configuration_gives_an_interval_and_never_substitutes(self):
        idle = {("lmiss_hdr1", st, c, 1): None for st in ("mmap", "pread") for c in cm.CONFIGS if c != "u"}
        cal, path = calibration(median=idle), [[1, 2, 50]]
        for config in ("u_w100", "u_w200", "b100", "b14"):
            p = cm.predict_dT(cal, path, [2, 50], "async", "mmap", config, rule="page")
            self.assertIsNone(p.point)
            as_hdr1, as_hdr4 = p.interval
            self.assertIsNone(as_hdr1)
            self.assertAlmostEqual(as_hdr4, 2 * (200 - 2) + (120 - 1) - (120 - 1) - 72.0)
        calibrated = cm.predict_dT(calibration(), path, [2, 50], "async", "mmap", "b100", rule="page")
        self.assertAlmostEqual(calibrated.interval[0], 2 * (200 - 2) + (120 - 1) - (60 - 1) - 72.0)

    def test_a_hint_makes_only_its_first_cap_pages_resident(self):
        cal = calibration(median={("dispatch", "mmap", "u", 128): 50.0})
        pages = list(range(100, 170)) + [300]
        self.assertEqual(cm.hint_ranges(pages, "bulk"), [(100, 70), (300, 1)])
        self.assertEqual(cm.hint_ranges(pages, "coalesce"), [(100, 32), (132, 32), (164, 6), (300, 1)])
        bulk = cm.deliver(cal, pages, "async_bulk", "mmap", "u")
        self.assertEqual(bulk.resident, frozenset(range(100, 132)) | {300})
        self.assertEqual(cm.deliver(cal, pages, "async_win", "mmap", "u").resident, frozenset(pages))
        wide = cm.Calibration(cal.median, cal.c_fixed, 64)
        self.assertEqual(cm.deliver(wide, pages, "async_bulk", "mmap", "u").resident, frozenset(range(100, 164)) | {300})

    def test_pread_delivery_charges_cold_reads_through_u_sync(self):
        cal = calibration()
        d = cm.deliver(cal, [1, 5, 50], "pread", "mmap", "u")
        # head12: page 1 is an hdr4 event that brings in 1..12, so page 5 is resident; 50 is a page event.
        self.assertEqual((d.calls, d.u_sync), (3, 2))
        self.assertEqual(d.resident, frozenset(range(1, 13)) | {50})
        self.assertAlmostEqual(d.cost, 70.0 + 3 * 2.0 + 120.0 + 200.0)
        p = cm.predict_dT(cal, [[1, 2, 50]], [1, 5, 50], "pread", "mmap", "u", rule="page")
        self.assertAlmostEqual(p.point, (120 - 1) + 2 * (200 - 2) - d.cost)

    def test_calibration_a_cells(self):
        cal = cm.load_calibration(cm.CALIBRATION_A)
        self.assertEqual(cal.median["lmiss", "mmap", "u", 1], 183.931)
        self.assertEqual(cal.median["dispatch", "pread", "b100", 32], 21.491)
        self.assertEqual(cal.c_fixed["coalesce", "u"], 68.451)
        for storage in ("mmap", "pread"):
            self.assertIsNotNone(cal.median["lmiss_hdr1", storage, "u", 1])
            for config in ("u_w100", "u_w200", "b100", "b14"):
                self.assertIsNone(cal.median["lmiss_hdr1", storage, config, 1])
        others = [k for k, v in cal.median.items() if v is None and k[0] != "lmiss_hdr1"]
        self.assertEqual(others, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
