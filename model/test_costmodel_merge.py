"""Merge test for model/costmodel.py (notes/costmodel-spec.md section 8) and checks of the spec model.

Usage: python3 -I model/test_costmodel_merge.py
  COSTMODEL_REFERENCE_DIR overrides model/reference (used to show the test fails on a changed reference).
"""
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import costmodel as cm

import rule_changes as rc

OUTPUTS = rc.OUTPUTS
# {change id: [Cell(output, line, column, row_key, column_header, old, new)]}, read from
# model/rule_change_cells.tsv. rc.CHANGES holds the rule and the evidence of every adopted change,
# including a change that lists no cell. The header rule failed its held-out check: mmap keeps
# readaround, pread keeps head12.
RULE_CHANGES = rc.listed_cells()


def r3_misses(paths, resident, model, hdr1_page_1_only=False):
    """misses() of prereg/design/r3_cumulative_model.py at r3-overlap: the oracle. Unchanged by
    default; with hdr1_page_1_only, a cold read of page 1 while page 2 is resident brings in page 1
    only (prereg/R4-costmodel-hdr1.md)."""
    RA = 32
    resident, out = set(resident), []
    for pages in paths:
        n = 0
        for p in pages:
            if p in resident:
                continue
            n += 1
            if hdr1_page_1_only and p == 1 and 2 in resident:
                resident.add(p)
            elif model == "readaround":
                resident.update(range(max(1, p - RA // 2), p + RA // 2))
            elif model == "head12" and p == 1:
                resident.update(range(1, 13))
            else:
                resident.add(p)
        out.append(n)
    return out


class MergeReproducesLegacyOutputs(unittest.TestCase):
    def test_every_differing_cell_is_listed_with_its_old_and_new_value(self):
        self.assertLessEqual(set(RULE_CHANGES), set(rc.CHANGES))
        for name, ref in OUTPUTS.items():
            out = subprocess.run([sys.executable, "-I", str(HERE / "costmodel.py"), name],
                                 check=True, capture_output=True).stdout
            want = (rc.REFERENCE / ref).read_bytes()
            listed = sorted(c for cells in RULE_CHANGES.values() for c in cells if c.output == name)
            if not listed:
                self.assertEqual(out, want, f"{name}: output is not byte-identical to {ref}")
            differing = sorted(rc.cell_differences(name, out.decode(), want.decode()))
            self.assertEqual(differing, listed, f"{name}: the differing cells are not the listed cells")
            self.assertEqual(rc.with_old_values(out.decode(), listed).encode(), want,
                             f"{name}: output with the listed cells put back is not byte-identical to {ref}")

    def test_registered_hdr1_cells_are_the_listed_cells(self):
        registered = (HERE.parent / "prereg/R4-costmodel-hdr1.md").read_text()
        self.assertIn("\n\n" + rc.markdown("hdr1-page-1-only") + "\n\n", registered)
        self.assertEqual({c.output for c in RULE_CHANGES["hdr1-page-1-only"]}, {"r3"})
        self.assertNotIn("first-window", RULE_CHANGES)

    def test_each_cell_belongs_to_the_change_it_is_listed_under(self):
        """With one change put back to the old rule, the cells that still differ are exactly those
        listed under the other changes. So a change that lists no cell changes none."""
        for change, spec in rc.CHANGES.items():
            with spec["revert"](cm):
                differing = sorted(rc.current_differences(cm))
            others = sorted(c for k, cells in RULE_CHANGES.items() if k != change for c in cells)
            self.assertEqual(differing, others, change)


class ColdReadCountsMatchR3(unittest.TestCase):
    def test_all_workloads_seeds_plans_rules_over_the_full_trace(self):
        """Counts equal the r3 oracle with the hdr1 change applied. The unchanged oracle may differ
        only where the replay has an hdr1 event, and never under the one-page rule."""
        db = open(cm.DB, "rb")
        self.addCleanup(db.close)
        tree, checked, with_hdr1, differing = cm.Tree(db), 0, 0, 0
        for w in cm.WORKLOADS:
            for s in cm.SEEDS:
                paths = cm.trace_paths(tree, w, s)
                stems = dict(cm.PLANS, **{"Dump-N": cm.DUMP_N[w]})
                residents = [[]] + [cm.plan_pages(w, s, st) for st in stems.values()]
                for resident in residents:
                    for rule in ("page", "readaround", "head12"):
                        events = cm.cold_reads(rule, resident, paths)
                        got = [len(q) for q in events]
                        want = r3_misses(paths, resident, rule, hdr1_page_1_only=True)
                        self.assertEqual(got[:100], want[:100], (w, s, rule, "M = 100"))
                        self.assertEqual(got, want, (w, s, rule, "full trace"))
                        hdr1 = [i for i, q in enumerate(events) for e in q if e.kind == "hdr1"]
                        self.assertEqual(hdr1, [0] if 2 in resident and 1 not in resident else [], (w, s, rule))
                        unchanged = r3_misses(paths, resident, rule)
                        if not hdr1 or rule == "page":
                            self.assertEqual(got, unchanged, (w, s, rule, "no hdr1 event, unchanged oracle"))
                        with_hdr1 += bool(hdr1)
                        differing += got != unchanged
                        checked += 1
        self.assertEqual(checked, 30 * 5 * 3)
        self.assertGreater(differing, 0)
        self.assertLessEqual(differing, with_hdr1)
        print(f"cold_reads vs r3 misses(): {checked} replays, {with_hdr1} with an hdr1 event, "
              f"{differing} differ from the unchanged oracle", file=sys.stderr)


PAGE_STORAGES = ("mmap", "pread")
FAKE_STORAGES = PAGE_STORAGES + ("squashfs",)
FAKE_BASE = {"lmiss": 200.0, "lmiss_hdr4": 120.0, "lmiss_hdr1": 60.0, "warm_page": 2.5, "warm_hdr": 1.5,
             "lmiss_block": 900.0, "warm_block": 5.5}
FAKE_DISPATCH = {1: 1.0, 8: 8.0, 32: 20.0, 128: 50.0, 512: 90.0}


def calibration(cap=32, median=()):
    """Fake values, every one different by quantity, storage, configuration, k and warmer mode, so a
    value taken from the wrong cell changes an asserted number."""
    cells = {}
    for si, storage in enumerate(FAKE_STORAGES):
        for ci, config in enumerate(cm.CONFIGS):
            for qi, (q, base) in enumerate(FAKE_BASE.items()):
                cells[q, storage, config, 1] = base + 3.17 * si * (qi + 1) + 0.27 * ci * (qi + 2)
            for k, base in FAKE_DISPATCH.items():
                cells["dispatch", storage, config, k] = base + 0.53 * si + 0.129 * ci
    cells.update(median)
    c_fixed = {(m, c): 70.0 + 5.0 * mi + 0.75 * ci
               for mi, m in enumerate(cm.DELIVERY) for ci, c in enumerate(cm.CONFIGS)}
    return cm.Calibration(cells, c_fixed, cap)


def interpolated(cal, k, storage, config):
    """Spec section 2, written out: linear between the two calibrated k around k."""
    lo = max(x for x in FAKE_DISPATCH if x <= k)
    hi = min(x for x in FAKE_DISPATCH if x >= k)
    a, b = cal.median["dispatch", storage, config, lo], cal.median["dispatch", storage, config, hi]
    return a if lo == hi else a + (b - a) * (k - lo) / (hi - lo)


class SpecModel(unittest.TestCase):
    def test_fake_calibration_has_no_two_equal_cells(self):
        cal = calibration()
        self.assertEqual(len(set(cal.median.values())), len(cal.median))
        self.assertEqual(len(set(cal.c_fixed.values())), len(cal.c_fixed))

    def test_c_dispatch_interpolates_between_every_pair_of_calibrated_k(self):
        cal, ks = calibration(), sorted(FAKE_DISPATCH)
        self.assertEqual(ks[-2:], [128, 512])
        for storage in FAKE_STORAGES:
            for config in cm.CONFIGS:
                d = lambda k: cm.c_dispatch(cal, k, storage, config)
                for k in ks:
                    self.assertEqual(d(k), cal.median["dispatch", storage, config, k])
                for lo, hi in zip(ks, ks[1:]):
                    a, b = d(lo), d(hi)
                    for k in (lo + 1, (lo + hi) // 2, hi - 1):
                        self.assertAlmostEqual(d(k), a + (b - a) * (k - lo) / (hi - lo), msg=(storage, config, k))
                        self.assertNotIn(d(k), (a, b))
                for k in (0, ks[-1] + 1, 4396):
                    with self.assertRaises(cm.NotCalibrated):
                        d(k)

    def test_hint_calls_chunk_adjacent_runs_at_32_pages(self):
        pages = [5, 2, 3, 3, 100] + list(range(200, 270))
        self.assertEqual(cm.hint_calls(pages, "perpage"), [1] * 74)
        self.assertEqual(cm.hint_calls(pages, "coalesce"), [2, 1, 1, 32, 32, 6])
        self.assertEqual(cm.hint_calls(range(1, 65), "coalesce"), [32, 32])
        self.assertEqual(cm.hint_calls(pages, "bulk"), [2, 1, 1, 70])

    def test_header_event_is_hdr1_only_when_page_2_is_resident(self):
        path = [[1, 2, 50]]
        kinds = lambda rule, resident: [e.kind for e in cm.cold_reads(rule, resident, path)[0]]
        self.assertEqual(kinds("page", []), ["hdr4", "page", "page"])
        self.assertEqual(kinds("page", [2]), ["hdr1", "page"])
        self.assertEqual(kinds("page", [1, 2]), ["page"])
        self.assertEqual(kinds("readaround", []), ["hdr4", "page"])
        self.assertEqual(kinds("head12", [2]), ["hdr1", "page"])
        self.assertEqual(kinds("block128k", []), ["block", "block"])
        for rule in ("page", "readaround", "head12"):
            self.assertEqual(kinds(rule, [3])[0], "hdr4", rule)
            self.assertEqual(kinds(rule, [50])[0], "hdr4", rule)
            self.assertEqual(kinds(rule, [3, 4, 50])[0], "hdr4", rule)
            self.assertEqual(kinds(rule, [2, 3])[0], "hdr1", rule)

    def test_hdr1_event_brings_in_page_1_only_under_every_page_rule(self):
        for rule in ("page", "readaround", "head12"):
            # Page 2 hinted: the header read is hdr1, so 3..16 stay cold and page 5 is a cold read.
            self.assertEqual([(e.kind, e.unit) for e in cm.cold_reads(rule, [2], [[1, 2, 5]])[0]],
                             [("hdr1", 1), ("page", 5)], rule)
        # Page 2 cold: hdr4 brings in the rule's window, as before.
        self.assertEqual(cm.cold_counts("readaround", [], [[1, 2, 5, 16], [17]]), [1, 1])
        self.assertEqual(cm.cold_counts("head12", [], [[1, 2, 5, 12], [13]]), [1, 1])
        self.assertEqual(cm.cold_counts("readaround", [2], [[1, 2, 5, 20], [21]]), [2, 1])
        # Sequential reads of the pread warmer: 2 is a page event, then 1 is hdr1 and brings in only itself.
        d = cm.deliver(calibration(), [2, 1, 5], "pread", "mmap", "u")
        self.assertEqual((d.u_sync, d.resident), (3, frozenset({1, 2, 5})))

    def test_dT_takes_every_value_from_its_own_configuration_storage_and_warmer_mode(self):
        """Path 1, 2, 50 with pages 2, 3, 50 hinted: the baseline pays hdr4 and two page events, the
        plan pays hdr1. A busy configuration gets the point, a sleeping one the two ends."""
        cal, path, plan = calibration(), [[1, 2, 50]], [2, 3, 50]
        calls = {"async": (1, 1, 1), "async_win": (2, 1)}
        mode = {"async": "perpage", "async_win": "coalesce"}
        seen = set()
        for storage in PAGE_STORAGES:
            for config, state in cm.CONFIGS.items():
                for arm in calls:
                    v = lambda q: cal.median[q, storage, config, 1]
                    D = cal.c_fixed[mode[arm], config] + sum(interpolated(cal, k, storage, config) for k in calls[arm])
                    saved = 2 * (v("lmiss") - v("warm_page")) + (v("lmiss_hdr4") - v("warm_hdr"))
                    as_hdr1 = saved - (v("lmiss_hdr1") - v("warm_hdr")) - D
                    as_hdr4 = saved - (v("lmiss_hdr4") - v("warm_hdr")) - D
                    p = cm.predict_dT(cal, path, plan, arm, storage, config, rule="page")
                    if state == "busy":
                        self.assertAlmostEqual(p.point, as_hdr1, msg=(storage, config, arm))
                        self.assertIsNone(p.interval)
                    else:
                        self.assertIsNone(p.point)
                        self.assertAlmostEqual(p.interval[0], as_hdr1, msg=(storage, config, arm))
                        self.assertAlmostEqual(p.interval[1], as_hdr4, msg=(storage, config, arm))
                    seen.add(round(as_hdr1, 6))
        self.assertEqual(len(seen), len(PAGE_STORAGES) * len(cm.CONFIGS) * len(calls))

    def test_sleep_configuration_never_substitutes_a_missing_cell(self):
        idle = {("lmiss_hdr1", st, c, 1): None for st in PAGE_STORAGES for c in cm.CONFIGS if c != "u"}
        cal, path = calibration(median=idle), [[1, 2, 50]]
        full = calibration()
        for config in ("u_w100", "u_w200", "b100", "b14"):
            p = cm.predict_dT(cal, path, [2, 50], "async", "mmap", config, rule="page")
            self.assertIsNone(p.point)
            self.assertIsNone(p.interval[0])
            self.assertAlmostEqual(p.interval[1], cm.predict_dT(full, path, [2, 50], "async", "mmap", config,
                                                                rule="page").interval[1])

    def test_s_scales_D_between_its_two_bounds(self):
        cal, path, plan = calibration(), [[1, 2, 50]], [2, 50]
        v = lambda q: cal.median[q, "pread", "u", 1]
        D = cal.c_fixed["perpage", "u"] + 2 * cal.median["dispatch", "pread", "u", 1]
        gain = 2 * (v("lmiss") - v("warm_page")) + (v("lmiss_hdr4") - v("warm_hdr")) - (v("lmiss_hdr1") - v("warm_hdr"))
        at = lambda s: cm.predict_dT(cal, path, plan, "async", "pread", "u", s=s, rule="page").point
        self.assertAlmostEqual(at(0.0), gain)
        self.assertAlmostEqual(at(1.0), gain - D)
        self.assertAlmostEqual(at(0.25), gain - 0.25 * D)
        self.assertAlmostEqual(cm.predict_dT(cal, path, plan, "async", "pread", "u", rule="page").point, gain - D)
        self.assertGreater(D, 70.0)
        lo, hi = cm.predict_dT(cal, path, plan, "async", "pread", "b14", s=0.0, rule="page").interval
        w = lambda q: cal.median[q, "pread", "b14", 1]
        self.assertAlmostEqual(lo, 2 * (w("lmiss") - w("warm_page")) + w("lmiss_hdr4") - w("lmiss_hdr1"))
        self.assertAlmostEqual(hi, 2 * (w("lmiss") - w("warm_page")))

    def test_K_sums_the_cold_reads_of_all_M_queries_for_baseline_and_plan(self):
        """Baseline: query 1 pays hdr4, 2, 50; query 2 pays 51; query 3 pays 60, 61. With 2, 50, 61
        hinted: query 1 pays hdr1, query 2 pays 51, query 3 pays 60."""
        cal, paths, plan = calibration(), [[1, 2, 50], [1, 2, 51], [1, 2, 60, 61]], [2, 50, 61]
        v = lambda q: cal.median[q, "mmap", "u", 1]
        page, header = v("lmiss") - v("warm_page"), v("lmiss_hdr4") - v("lmiss_hdr1")
        D = cal.c_fixed["perpage", "u"] + 3 * cal.median["dispatch", "mmap", "u", 1]
        at = lambda M: cm.predict_dT(cal, paths[:M], plan, "async", "mmap", "u", rule="page").point
        self.assertAlmostEqual(at(1), 2 * page + header - D)
        self.assertAlmostEqual(at(2), 2 * page + header - D)
        self.assertAlmostEqual(at(3), 3 * page + header - D)
        # A plan that only helps from query 2 on: nothing saved at M = 1.
        late = lambda M: cm.predict_dT(cal, paths[:M], [51, 60], "async", "mmap", "u", rule="page").point
        D2 = cal.c_fixed["perpage", "u"] + 2 * cal.median["dispatch", "mmap", "u", 1]
        self.assertAlmostEqual(late(1), -D2)
        self.assertAlmostEqual(late(2), page - D2)
        self.assertAlmostEqual(late(3), 2 * page - D2)

    def test_a_hint_makes_only_its_first_cap_pages_resident(self):
        cal = calibration()
        pages = list(range(100, 170)) + [300]
        self.assertEqual(cm.hint_ranges(pages, "bulk"), [(100, 70), (300, 1)])
        self.assertEqual(cm.hint_ranges(pages, "coalesce"), [(100, 32), (132, 32), (164, 6), (300, 1)])
        bulk = cm.deliver(cal, pages, "async_bulk", "mmap", "u")
        self.assertEqual(bulk.resident, frozenset(range(100, 132)) | {300})
        self.assertEqual(cm.deliver(cal, pages, "async_win", "mmap", "u").resident, frozenset(pages))
        self.assertEqual(cm.deliver(calibration(cap=64), pages, "async_bulk", "mmap", "u").resident,
                         frozenset(range(100, 164)) | {300})

    def test_pages_past_the_cap_of_a_long_hint_stay_cold_in_K(self):
        """One bulk hint over 100..169 and one over 300; the query reads 110, 150 and 300."""
        pages, path = list(range(100, 170)) + [300], [[1, 2, 110, 150, 300]]
        for storage in PAGE_STORAGES:
            for cap, saved in ((32, 2), (64, 3)):
                cal = calibration(cap=cap)
                v = lambda q: cal.median[q, storage, "u", 1]
                D = (cal.c_fixed["coalesce", "u"] + interpolated(cal, 70, storage, "u")
                     + cal.median["dispatch", storage, "u", 1])
                p = cm.predict_dT(cal, path, pages, "async_bulk", storage, "u", rule="page")
                self.assertAlmostEqual(p.point, saved * (v("lmiss") - v("warm_page")) - D, msg=(storage, cap))

    def test_pread_delivery_charges_cold_reads_through_u_sync(self):
        cal = calibration()
        for config in ("u", "b14"):
            v = lambda q: cal.median[q, "pread", config, 1]
            d = cm.deliver(cal, [1, 5, 50], "pread", "mmap", config)
            # head12: page 1 is an hdr4 event that brings in 1..12, so page 5 is resident; 50 is a page event.
            self.assertEqual((d.calls, d.u_sync), (3, 2))
            self.assertEqual(d.resident, frozenset(range(1, 13)) | {50})
            self.assertAlmostEqual(d.cost, cal.c_fixed["perpage", config] + 3 * v("warm_page")
                                   + v("lmiss_hdr4") + v("lmiss"))
        m = lambda q: cal.median[q, "mmap", "u", 1]
        p = cm.predict_dT(cal, [[1, 2, 50]], [1, 5, 50], "pread", "mmap", "u", rule="page")
        d = cm.deliver(cal, [1, 5, 50], "pread", "mmap", "u")
        self.assertAlmostEqual(p.point, (m("lmiss_hdr4") - m("warm_hdr")) + 2 * (m("lmiss") - m("warm_page")) - d.cost)

    def test_squashfs_hints_decompress_their_cold_blocks_inside_the_call(self):
        """128 KiB blocks: pages 1..32 are block 0, resident since init. The plan's pages lie in
        blocks 0, 1, 1, 1, 3, 93, so its hints decompress blocks 1, 3 and 93. Query 1 reads blocks
        0, 0, 1, 93 and query 2 reads 0, 0, 3, 96: the baseline pays 2 then 2, the plan 0 then 1."""
        cal, plan = calibration(), [5, 33, 34, 40, 100, 3000]
        paths = [[1, 2, 34, 3001], [1, 2, 101, 3100]]
        calls = {"async": ("perpage", (1,) * 6), "async_win": ("coalesce", (1, 2, 1, 1, 1))}
        seen = set()
        for config in cm.CONFIGS:
            block, warm = (cal.median[q, "squashfs", config, 1] for q in ("lmiss_block", "warm_block"))
            for arm, (mode, ks) in calls.items():
                d = cm.deliver(cal, plan, arm, "squashfs", config)
                D = cal.c_fixed[mode, config] + sum(interpolated(cal, k, "squashfs", config) for k in ks) + 3 * block
                self.assertEqual((d.calls, d.u_sync), (len(ks), 3))
                self.assertAlmostEqual(d.cost, D, msg=(config, arm))
                # A hint fills its own block, not the next one: 64 is in block 1, 65 in block 2, 97 in block 3.
                self.assertEqual(cm.cold_counts("block128k", d.resident, [[1, 64, 65, 97]]), [1])
                for M, K in ((1, 2), (2, 3)):
                    for s_share in (0.0, 1.0):
                        p = cm.predict_dT(cal, paths[:M], plan, arm, "squashfs", config, s=s_share)
                        self.assertIsNone(p.interval)
                        self.assertAlmostEqual(p.point, K * (block - warm) - s_share * D, msg=(config, arm, M))
                seen.add(round(D, 6))
        self.assertEqual(len(seen), len(cm.CONFIGS) * len(calls))

    def test_squashfs_page_1_block_is_resident_before_the_first_query(self):
        cal = calibration(median={("lmiss_block", "squashfs", "u", 1): None})
        d = cm.deliver(cal, [2, 20], "async", "squashfs", "u")
        D = cal.c_fixed["perpage", "u"] + 2 * cal.median["dispatch", "squashfs", "u", 1]
        self.assertEqual(d.u_sync, 0)
        self.assertAlmostEqual(d.cost, D)
        self.assertEqual(cm.predict_dT(cal, [[1, 2, 20, 32]], [2, 20], "async", "squashfs", "u"), cm.Prediction(-D, None))

    def test_squashfs_hint_has_no_read_ahead_cap(self):
        """One bulk hint over pages 33..132 covers blocks 1 to 4 whatever the cap."""
        for cap in (32, 64):
            cal = calibration(cap=cap)
            d = cm.deliver(cal, range(33, 133), "async_bulk", "squashfs", "b100")
            self.assertEqual((d.calls, d.u_sync), (1, 4))
            self.assertAlmostEqual(d.cost, cal.c_fixed["coalesce", "b100"] + interpolated(cal, 100, "squashfs", "b100")
                                   + 4 * cal.median["lmiss_block", "squashfs", "b100", 1])
            self.assertEqual(cm.cold_counts("block128k", d.resident, [[33, 64, 96, 128, 160]]), [0])
            self.assertEqual(cm.cold_counts("block128k", d.resident, [[161]]), [1])

    def test_squashfs_missing_cells_give_none_not_another_storage(self):
        path, plan = [[1, 2, 34]], [33]
        for missing in ("lmiss_block", "warm_block"):
            cal = calibration(median={(missing, "squashfs", "u", 1): None})
            self.assertEqual(cm.predict_dT(cal, path, plan, "async", "squashfs", "u"), cm.Prediction(None, None))
            self.assertIsNotNone(cm.predict_dT(cal, path, plan, "async", "squashfs", "b14").point)
        workstation = cm.load_calibration(cm.CALIBRATION_A)
        self.assertEqual(cm.predict_dT(workstation, path, plan, "async", "squashfs", "u"), cm.Prediction(None, None))
        self.assertIsNone(cm.deliver(workstation, plan, "async", "squashfs", "u").cost)
        with self.assertRaises(ValueError):
            cm.deliver(calibration(), plan, "pread", "squashfs", "u")

    def test_calibration_a_cells(self):
        cal = cm.load_calibration(cm.CALIBRATION_A)
        self.assertEqual(cal.cap, 32)
        self.assertEqual(cal.median["lmiss", "mmap", "u", 1], 183.931)
        self.assertEqual(cal.median["dispatch", "pread", "b100", 32], 21.491)
        self.assertEqual(cal.c_fixed["coalesce", "u"], 68.451)
        for storage in ("mmap", "pread"):
            self.assertIsNotNone(cal.median["lmiss_hdr1", storage, "u", 1])
            for config in ("u_w100", "u_w200", "b100", "b14"):
                self.assertIsNone(cal.median["lmiss_hdr1", storage, config, 1])
        others = [k for k, v in cal.median.items() if v is None and k[0] != "lmiss_hdr1"]
        self.assertEqual(others, [])

    def test_cap_is_read_from_read_ahead_kb_of_the_calibration_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            def result_dir(name, kb):
                d = Path(tmp) / name
                d.mkdir()
                (d / "calibration.tsv").write_text(cm.CALIBRATION_A.read_text())
                (d / "env.txt").write_text(f"kernel=fake\nread_ahead_kb={kb}\nnr_requests=1023\n")
                return d / "calibration.tsv"
            a, b = result_dir("ra128", 128), result_dir("ra256", 256)
            self.assertEqual(cm.load_calibration(a).cap, 32)
            self.assertEqual(cm.load_calibration(b).cap, 64)
            self.assertEqual(cm.load_calibration(b).median, cm.load_calibration(cm.CALIBRATION_A).median)
            with self.assertRaises(ValueError):
                cm.load_calibration(a, b)


class InSample(unittest.TestCase):
    def test_output_is_the_committed_file_byte_for_byte(self):
        out = subprocess.run([sys.executable, "-I", str(HERE / "costmodel.py"), "insample"],
                             check=True, capture_output=True).stdout
        self.assertEqual(out, (HERE / "costmodel_insample.out").read_bytes())
        text = out.decode()
        self.assertIsNone(re.search(r"\d[xX?]Z|[xX?]{2}:|:[xX?]{2}|TODO|TBD", text), "placeholder timestamp")
        self.assertIn("# async_bulk 2f_slru: out of scope, not used by the paper or R3", text)
        self.assertIn("Descriptive data only", text)
        self.assertIn("agrees in sign with v7: A 1/10, B 2/10, C 3/10.", text)
        self.assertIn(f"# {cm.drift_sentence(51, 52, 14, 36)}\n", text)

    def test_conclusion_sentence_follows_the_counts(self):
        self.assertEqual((cm.SYSTEMATIC_SHARE, cm.GONE_SHARE), (0.90, 0.50))
        drift = cm.drift_sentence(51, 52, 14, 36)
        self.assertIn("so it is attributed to machine drift", drift)
        self.assertEqual(cm.drift_sentence(90, 100, 50, 100), drift)
        remains = cm.drift_sentence(51, 52, 29, 36)
        self.assertIn("is not gone", remains)
        self.assertIn("not attributed to machine drift", remains)
        self.assertEqual(cm.drift_sentence(90, 100, 51, 100), remains)
        unsystematic = cm.drift_sentence(89, 100, 14, 36)
        self.assertIn("not systematic", unsystematic)
        self.assertEqual(cm.drift_sentence(20, 52, 29, 36), unsystematic)
        self.assertEqual(len({drift, remains, unsystematic, cm.drift_sentence(0, 0, 0, 0)}), 4)
        self.assertEqual(cm.drift_sentence(51, 52, 0, 0), cm.drift_sentence(0, 0, 14, 36))


if __name__ == "__main__":
    unittest.main(verbosity=2)
