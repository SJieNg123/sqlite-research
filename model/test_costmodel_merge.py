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
FAKE_BASE = {"lmiss": 200.0, "lmiss_hdr4": 120.0, "lmiss_hdr1": 60.0, "warm_page": 2.5, "warm_hdr": 1.5,
             "lmiss_hdr1_p1": 66.37, "lmiss_hdr1_p4": 111.83}
FAKE_DISPATCH = {1: 1.0, 8: 8.0, 32: 20.0, 128: 50.0, 512: 90.0}


def calibration(cap=32, median=()):
    """Fake values, every one different by quantity, storage, configuration, k and warmer mode, so a
    value taken from the wrong cell changes an asserted number."""
    cells = {}
    for si, storage in enumerate(PAGE_STORAGES):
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
        for storage in PAGE_STORAGES:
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
        calls = lambda pages, form: cm.hint_calls(pages, form, cm.WARM_CHUNK_PAGES)
        self.assertEqual(calls(pages, "perpage"), [1] * 74)
        self.assertEqual(calls(pages, "coalesce"), [2, 1, 1, 32, 32, 6])
        self.assertEqual(calls(range(1, 65), "coalesce"), [32, 32])
        self.assertEqual(calls(pages, "bulk"), [2, 1, 1, 70])

    def test_workstation_async_win_chunks_a_300_page_run_at_32_pages(self):
        cal = calibration()
        d = cm.deliver(cal, range(1, 301), "async_win", "mmap", "u")
        self.assertEqual(d.calls, 10)
        self.assertAlmostEqual(d.cost, cal.c_fixed["coalesce", "u"] + 9 * cal.median["dispatch", "mmap", "u", 32]
                               + interpolated(cal, 12, "mmap", "u"))

    def test_header_event_is_hdr1_only_when_page_2_is_resident(self):
        path = [[1, 2, 50]]
        kinds = lambda rule, resident: [e.kind for e in cm.cold_reads(rule, resident, path)[0]]
        self.assertEqual(kinds("page", []), ["hdr4", "page", "page"])
        self.assertEqual(kinds("page", [2]), ["hdr1", "page"])
        self.assertEqual(kinds("page", [1, 2]), ["page"])
        self.assertEqual(kinds("readaround", []), ["hdr4", "page"])
        self.assertEqual(kinds("head12", [2]), ["hdr1", "page"])
        self.assertEqual(kinds("block128k", []), ["block", "block"])
        self.assertEqual(kinds("block128k", [1]), ["block"])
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
        plan pays hdr1. A busy configuration gets the point (hdr1 costed with lmiss_hdr1); a sleeping one
        the two ends, hdr1 costed with amendment 9's page1 and pages1to4 outcomes."""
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
                    as_page1 = saved - (v("lmiss_hdr1_p1") - v("warm_hdr")) - D
                    as_hdr4 = saved - (v("lmiss_hdr1_p4") - v("warm_hdr")) - D
                    p = cm.predict_dT(cal, path, plan, arm, storage, config, rule="page")
                    if state == "busy":
                        self.assertAlmostEqual(p.point, as_hdr1, msg=(storage, config, arm))
                        self.assertIsNone(p.interval)
                    else:
                        self.assertIsNone(p.point)
                        self.assertAlmostEqual(p.interval[0], as_page1, msg=(storage, config, arm))
                        self.assertAlmostEqual(p.interval[1], as_hdr4, msg=(storage, config, arm))
                    seen.add(round(as_hdr1, 6))
        self.assertEqual(len(seen), len(PAGE_STORAGES) * len(cm.CONFIGS) * len(calls))

    def test_sleep_configuration_never_substitutes_a_missing_cell(self):
        """Amendment 9: an outcome with no valid sample in a cell leaves its end None; neither the other
        outcome nor lmiss_hdr1 (the busy value) stands in. (lmiss_hdr4 is the baseline's own hdr4 event
        and legitimately enters dT.)"""
        path, full = [[1, 2, 50]], calibration()
        at = lambda cal, config: cm.predict_dT(cal, path, [2, 50], "async", "mmap", config, rule="page")
        sleeping = [c for c, state in cm.CONFIGS.items() if state == "sleep"]
        for q, end, other in (("lmiss_hdr1_p1", 0, 1), ("lmiss_hdr1_p4", 1, 0)):
            cal = calibration(median={(q, st, c, 1): None for st in PAGE_STORAGES for c in sleeping})
            for config in sleeping:
                p = at(cal, config)
                self.assertIsNone(p.point)
                self.assertIsNone(p.interval[end], (q, config))
                self.assertAlmostEqual(p.interval[other], at(full, config).interval[other])
        moved = calibration(median={("lmiss_hdr1", st, c, 1): 1e6 for st in PAGE_STORAGES for c in sleeping})
        for config in sleeping:
            self.assertEqual(at(moved, config), at(full, config))

    def test_real_sleep_interval_ends_are_amendment_9_outcomes(self):
        """Calibration A + amendment 9: path 1, 2, 50 with 2 and 50 hinted (the plan pays one hdr1 event),
        u_w200, b100, b14 on both storages. The difference between the two ends is exactly
        L(pages1to4) - L(page1) of that cell; u_w100 (not in amendment 9) has neither end."""
        cal = cm.load_workstation_calibration()
        for storage in PAGE_STORAGES:
            for config in ("u_w200", "b100", "b14"):
                p = cm.predict_dT(cal, [[1, 2, 50]], [2, 50], "async", storage, config, rule="page")
                p1, p4 = (cal.median[q, storage, config, 1] for q in ("lmiss_hdr1_p1", "lmiss_hdr1_p4"))
                self.assertIsNone(p.point)
                self.assertAlmostEqual(p.interval[0] - p.interval[1], p4 - p1, msg=(storage, config))
            self.assertEqual(cm.predict_dT(cal, [[1, 2, 50]], [2, 50], "async", storage, "u_w100",
                                           rule="page").interval, (None, None))
        self.assertEqual(cm.load_calibration(*cm.CALIBRATIONS).median, cm.load_calibration(cm.CALIBRATION_A).median)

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
        self.assertAlmostEqual(lo, 2 * (w("lmiss") - w("warm_page")) + w("lmiss_hdr4") - w("lmiss_hdr1_p1"))
        self.assertAlmostEqual(hi, 2 * (w("lmiss") - w("warm_page")) + w("lmiss_hdr4") - w("lmiss_hdr1_p4"))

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
        self.assertEqual(cm.hint_ranges(pages, "bulk", cm.WARM_CHUNK_PAGES), [(100, 70), (300, 1)])
        self.assertEqual(cm.hint_ranges(pages, "coalesce", cm.WARM_CHUNK_PAGES),
                         [(100, 32), (132, 32), (164, 6), (300, 1)])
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

    def test_s_interval_gives_an_interval_and_no_point_in_every_configuration(self):
        """Overlap, hybrid and init-lead plans (spec section 2): the ends are s = 0 and s = 1, and in
        a configuration that sleeps first also the two header kinds."""
        cal, path, plan = calibration(), [[1, 2, 50]], [2, 50]
        at = lambda storage, config, s: cm.predict_dT(cal, path, plan, "async", storage, config, s=s, rule="page")
        for storage in PAGE_STORAGES:
            v = lambda q: cal.median[q, storage, "u", 1]
            D = cal.c_fixed["perpage", "u"] + 2 * cal.median["dispatch", storage, "u", 1]
            gain = 2 * (v("lmiss") - v("warm_page")) + v("lmiss_hdr4") - v("lmiss_hdr1")
            p = at(storage, "u", (0.0, 1.0))
            self.assertIsNone(p.point)
            self.assertAlmostEqual(p.interval[0], gain - D)
            self.assertAlmostEqual(p.interval[1], gain)
            self.assertGreater(p.interval[1] - p.interval[0], 70.0)
            self.assertAlmostEqual(at(storage, "u", 1.0).point, gain - D)
            self.assertIsNone(at(storage, "u", 1.0).interval)
            for config in ("u_w100", "u_w200", "b100", "b14"):
                corners = [e for s in (0.0, 1.0) for e in at(storage, config, s).interval]
                p = at(storage, config, (0.0, 1.0))
                self.assertIsNone(p.point)
                self.assertEqual(p.interval, (min(corners), max(corners)))
                self.assertEqual(len(set(corners)), 4)
        self.assertEqual(at("mmap", "u", (0.25, 0.25)), cm.Prediction(None, (at("mmap", "u", 0.25).point,) * 2))
        for bad in ((0.5, 0.25), (0.0, 1.5), -0.1):
            with self.assertRaises(ValueError):
                at("mmap", "u", bad)

    def test_s_interval_with_a_missing_end_knows_neither_bound(self):
        idle = {("lmiss_hdr1_p1", "mmap", "b14", 1): None}
        at = lambda config: cm.predict_dT(calibration(median=idle), [[1, 2, 50]], [2, 50], "async", "mmap",
                                          config, s=(0.0, 1.0), rule="page")
        self.assertEqual(at("b14"), cm.Prediction(None, (None, None)))
        self.assertNotIn(None, at("b100").interval)

    def test_squashfs_is_not_a_workstation_storage(self):
        for call in (cm.predict_dT, cm.deliver):
            args = (calibration(), [[1, 2, 34]], [33]) if call is cm.predict_dT else (calibration(), [33])
            with self.assertRaises(ValueError):
                call(*args, "async", "squashfs", "u")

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


LAMBDA_ROWS = {  # (quantity, storage, k): value in u, b100, b14, u_w100
    ("warm_page", "pread", 1): (3.0, 2.0, 5.0, 9.0),
    ("warm_hdr", "pread", 1): (1.0, 4.0, 2.0, 0.5),
    ("dispatch_madv", "mmap", 1): (10.0, 12.0, 9.0, 20.0),
    ("dispatch_madv", "mmap", 8): (20.0, 16.0, 30.0, 40.0),
    ("dispatch_madv", "mmap", 128): (100.0, 90.0, 95.0, 300.0),
    ("dispatch", "pread", 1): (31.0, 33.0, 35.0, 50.0),
    ("dispatch", "pread", 8): (41.0, 44.0, 47.0, 60.0),
    ("dispatch", "pread", 128): (151.0, 153.0, 157.0, 170.0),
    ("warm_page", "mmap", 1): (6.0, 8.0, 7.0, 1.0),
    ("warm_hdr", "mmap", 1): (2.5, 1.5, 3.5, 9.5),
    ("dispatch", "mmap", 1): (11.0, 13.0, 14.0, 5.0),
    ("dispatch", "mmap", 8): (25.0, 21.0, 22.0, 50.0),
    ("dispatch", "mmap", 128): (110.0, 140.0, 120.0, 10.0),
}
LAMBDA_FIXED = {"perpage": (70.0, 60.0, 80.0, 10.0), "coalesce": (100.0, 130.0, 90.0, 500.0)}   # R2 handler
WARMER_FIXED = {"perpage": (300.0, 310.0, 320.0, 330.0), "coalesce": (400.0, 410.0, 420.0, 430.0)}
LAMBDA_C_INIT = {("Dump", "chunked"): (500.0, 700.0, 900.0, 50.0), ("Skel", "perpage"): (20.0, 30.0, 25.0, 1.0)}
LAMBDA_ROW_CONFIGS = ("u", "b100", "b14", "u_w100")
WORKSTATION_CAP = 8


def lambda_calibration(drop=(), median=(), same_as_u=False, c_init_values=()):
    """Round workstation values for the Lambda tests. Which of u, b100, b14 holds the smallest and
    the largest value changes from cell to cell, and u_w100 lies outside them, so a bound taken
    from another set of configurations is a different number. The intervals over u, b100, b14:
      pread  warm_page [2, 5]  warm_hdr [1, 4]
      mmap   warm_page [6, 8]  warm_hdr [1.5, 3.5]
      c_dispatch on Lambda (madvise, dispatch_madv on mmap, whatever the read path):
             k=1 [9, 12]  k=8 [16, 30]  k=128 [90, 100]
      c_fixed  perpage [60, 80]  coalesce [90, 130]
    The posix_fadvise dispatch cells (pread k=1 [31, 35], k=8 [41, 47], k=128 [151, 157]; mmap
    k=1 [11, 14], k=8 [21, 25], k=128 [110, 140]) are the workstation's and must not reach Lambda.
    same_as_u gives every configuration the value of u."""
    pick = lambda values, i: values[0] if same_as_u else values[i]
    cells = {(q, st, c, k): pick(vs, i) for (q, st, k), vs in LAMBDA_ROWS.items()
             for i, c in enumerate(LAMBDA_ROW_CONFIGS)}
    handler = {(m, c): pick(vs, i) for m, vs in LAMBDA_FIXED.items() for i, c in enumerate(LAMBDA_ROW_CONFIGS)}
    warmer = {(m, c): pick(vs, i) for m, vs in WARMER_FIXED.items() for i, c in enumerate(LAMBDA_ROW_CONFIGS)}
    c_init = {(label, form, c): pick(vs, i) for (label, form), vs in LAMBDA_C_INIT.items()
              for i, c in enumerate(LAMBDA_ROW_CONFIGS)}
    c_init.update(c_init_values)
    cells.update(median)
    for key in drop:
        del (cells if len(key) == 4 else handler)[key]
    return cm.Calibration(cells, warmer, WORKSTATION_CAP, handler, c_init)


class LambdaIntervals(unittest.TestCase):
    """Spec section 5. Every expected bound is written out from the intervals listed in
    lambda_calibration, with the end each coefficient's sign selects."""
    # Pages 1..32 are block 0, resident since init. The plan's hints decompress blocks 1, 3 and 93.
    # Query 1 reads blocks 0, 0, 1, 93 and query 2 reads 0, 0, 3, 96: the baseline pays 2 then 2,
    # the plan 0 then 1. So U_sync = 3, and K = 2 at M = 1, K = 3 at M = 2.
    BLOCK_PLAN = [5, 33, 34, 40, 100, 3000]
    BLOCK_PATHS = [[1, 2, 34, 3001], [1, 2, 101, 3100]]
    L_BLOCK = {"block": (800.0, 1000.0)}

    def squashfs(self, M=1, arm="async", read_storage="pread", l_miss=None, s=1.0, cal=None, plan=None):
        return cm.predict_lambda(cal or lambda_calibration(), self.BLOCK_PATHS[:M], plan or self.BLOCK_PLAN, arm,
                                 "squashfs", read_storage, self.L_BLOCK if l_miss is None else l_miss,
                                 cm.LAMBDA_HINT, s=s)

    def assertInterval(self, prediction, low, high):
        self.assertIsNone(prediction.point)
        self.assertEqual(prediction.missing, ())
        self.assertAlmostEqual(prediction.interval[0], low)
        self.assertAlmostEqual(prediction.interval[1], high)

    def test_squashfs_serial_bounds_take_the_end_each_coefficient_selects(self):
        # M = 1: dT = 2 (L - w) - (F + 6 c1 + 3 L) = -L - 2 w - F - 6 c1.
        self.assertInterval(self.squashfs(M=1), -1000 - 2 * 5 - 80 - 6 * 12, -800 - 2 * 2 - 60 - 6 * 9)
        # M = 2: K = U_sync = 3, so L drops out: dT = -3 w - F - 6 c1.
        self.assertInterval(self.squashfs(M=2), -3 * 5 - 80 - 6 * 12, -3 * 2 - 60 - 6 * 9)
        self.assertInterval(self.squashfs(M=2, l_miss={}), -3 * 5 - 80 - 6 * 12, -3 * 2 - 60 - 6 * 9)
        # mmap as the read path: its warm_page [6, 8]; c_dispatch is madvise's [9, 12] on either path.
        self.assertInterval(self.squashfs(M=1, read_storage="mmap"),
                            -1000 - 2 * 8 - 80 - 6 * 12, -800 - 2 * 6 - 60 - 6 * 9)

    def test_c_dispatch_is_interpolated_in_each_configuration_before_min_and_max(self):
        """async_win issues calls of 1, 2, 1, 1, 1 pages. c_dispatch(2) is 10 + 10/7 in u, 12 + 4/7 in
        b100 and 9 + 21/7 in b14: the smallest is u's and the largest b100's, neither of which is the
        interpolation of the k = 1 and k = 8 ends."""
        self.assertInterval(self.squashfs(M=1, arm="async_win"),
                            -1000 - 2 * 5 - 130 - 4 * 12 - (12 + 4 / 7), -800 - 2 * 2 - 90 - 4 * 9 - (10 + 10 / 7))

    def test_squashfs_s_interval_reaches_the_end_without_delivery(self):
        # s = 0: dT = 2 (L - w), where L has the opposite sign from s = 1.
        self.assertInterval(self.squashfs(M=1, s=0.0), 2 * (800 - 5), 2 * (1000 - 2))
        self.assertInterval(self.squashfs(M=1, s=(0.0, 1.0)), -1000 - 2 * 5 - 80 - 6 * 12, 2 * (1000 - 2))
        self.assertInterval(self.squashfs(M=2, s=(0.0, 1.0)), -3 * 5 - 80 - 6 * 12, 3 * (1000 - 2))

    def test_s_alone_makes_an_interval_when_every_parameter_is_a_point(self):
        cal, l_miss = lambda_calibration(same_as_u=True), {"block": 900.0}
        serial = self.squashfs(M=1, cal=cal, l_miss=l_miss)
        self.assertInterval(serial, -900 - 2 * 3 - 70 - 6 * 10, -900 - 2 * 3 - 70 - 6 * 10)
        self.assertInterval(self.squashfs(M=1, cal=cal, l_miss=l_miss, s=(0.0, 1.0)),
                            -900 - 2 * 3 - 70 - 6 * 10, 2 * (900 - 3))
        # /tmp through pread: the baseline's hdr4 event brings in page 2, so one page event is saved.
        tmp = cm.predict_lambda(cal, [[1, 2, 50]], [2, 50], "async", "tmp", "pread",
                                {"page": 200.0, "hdr4": 120.0, "hdr1": 60.0}, cm.LAMBDA_HINT, s=(0.0, 1.0))
        self.assertInterval(tmp, (200 - 3) + 120 - 60 - 70 - 2 * 10, (200 - 3) + 120 - 60)

    def test_squashfs_hint_fills_whole_blocks(self):
        """One bulk hint over pages 33..132 decompresses blocks 1 to 4; the query reads all four.
        K = U_sync = 4: dT = -4 w - F - c_dispatch(100), with c_dispatch(100) between b100's
        16 + 74 * 92/120 and u's 20 + 80 * 92/120."""
        p = cm.predict_lambda(lambda_calibration(), [[33, 64, 96, 128, 160]], range(33, 133), "async_bulk",
                              "squashfs", "pread", self.L_BLOCK, cm.LAMBDA_HINT)
        self.assertInterval(p, -4 * 5 - 130 - (20 + 80 * 92 / 120), -4 * 2 - 90 - (16 + 74 * 92 / 120))

    def test_squashfs_page_1_block_is_resident_before_the_first_query(self):
        # Pages 2 and 20 are in block 0: nothing to decompress, nothing saved, no L_miss needed.
        p = cm.predict_lambda(lambda_calibration(), [[1, 2, 20, 32]], [2, 20], "async", "squashfs", "pread", {},
                              cm.LAMBDA_HINT)
        self.assertInterval(p, -80 - 2 * 12, -60 - 2 * 9)

    def test_squashfs_block_c_warm_is_the_warm_block_cell_when_one_exists(self):
        block = lambda storage, values: {("warm_block", storage, c, 1): v for c, v in values.items()}
        cal = lambda_calibration(median=block("pread", {"u": 20.0, "b100": 26.0, "b14": 23.0, "u_w100": 90.0}))
        self.assertInterval(self.squashfs(M=2, cal=cal), -3 * 26 - 80 - 6 * 12, -3 * 20 - 60 - 6 * 9)
        other = lambda_calibration(median=block("mmap", {"u": 20.0, "b100": 26.0, "b14": 23.0}))
        self.assertInterval(self.squashfs(M=2, cal=other), -3 * 5 - 80 - 6 * 12, -3 * 2 - 60 - 6 * 9)
        partial = self.squashfs(M=2, cal=lambda_calibration(median=block("pread", {"u": 20.0})))
        self.assertEqual(partial, cm.Prediction(None, (None, None), (
            "c_warm warm_block on pread is not calibrated in configuration b100, b14",)))

    def test_tmp_negative_K_takes_the_opposite_end_and_a_shared_cell_cancels(self):
        """Page 2 hinted, the query reads 1, 2, 5. The baseline pays one hdr4 event, which brings in
        page 5 too; the plan pays hdr1 and a page event. K is +1 hdr4, -1 hdr1, -1 page, so
        dT = L_hdr4 - L_hdr1 - L_page + warm_page - F - c1: the plan pays one more first touch of a
        cold page, so warm_page enters with a plus sign, and the header c_warm cancels."""
        l_miss = {"page": (150.0, 250.0), "hdr4": (100.0, 130.0), "hdr1": (40.0, 70.0)}
        at = lambda read_storage: cm.predict_lambda(lambda_calibration(), [[1, 2, 5]], [2], "async", "tmp",
                                                    read_storage, l_miss, cm.LAMBDA_HINT)
        self.assertInterval(at("mmap"), 100 - 70 - 250 + 6 - 80 - 12, 130 - 40 - 150 + 8 - 60 - 9)
        self.assertInterval(at("pread"), 100 - 70 - 250 + 2 - 80 - 12, 130 - 40 - 150 + 5 - 60 - 9)

    def test_tmp_hint_of_128_pages_makes_its_whole_range_resident(self):
        """async_bulk over 100..227 and 300: one call of k = 128 and one of k = 1 (window chunks are 32
        pages, so only a bulk call reaches 128). The query reads 1, 2, 100, 227, 300 through pread; the
        header event stays, so K is the 3 page events, the last page of the 128-page range included.
        The workstation cap of 8 would leave 227 cold."""
        pages, path, l_miss = list(range(100, 228)) + [300], [[1, 2, 100, 227, 300]], {"page": (150.0, 250.0)}
        p = cm.predict_lambda(lambda_calibration(), path, pages, "async_bulk", "tmp", "pread", l_miss, cm.LAMBDA_HINT)
        self.assertInterval(p, 3 * (150 - 5) - 130 - 100 - 12, 3 * (250 - 2) - 90 - 90 - 9)

    def test_squashfs_hint_of_128_pages_fills_every_block_its_pages_lie_in(self):
        """async_bulk over 40..167: one call of k = 128 over blocks 1 to 5, so U_sync = 5. The query
        reads blocks 0, 0, 1, 5: K = 2. dT = 2 (L - w) - F - c_dispatch(128) - 5 L."""
        p = cm.predict_lambda(lambda_calibration(), [[1, 2, 40, 167]], range(40, 168), "async_bulk", "squashfs",
                              "pread", self.L_BLOCK, cm.LAMBDA_HINT)
        self.assertInterval(p, -3 * 1000 - 2 * 5 - 130 - 100, -3 * 800 - 2 * 2 - 90 - 90)

    def test_a_hint_of_129_pages_is_not_predicted_on_either_storage(self):
        """A bulk hint over 1..129 is one call of k = 129. c_dispatch is calibrated up to k = 512
        here, so only the residency limit of the probe refuses it."""
        k512 = {("dispatch_madv", "mmap", c, 512): 600.0 + i for i, c in enumerate(LAMBDA_ROW_CONFIGS)}
        cal, l_miss = lambda_calibration(median=k512), {"page": 200.0, "hdr4": 120.0, "block": 900.0}
        at = lambda storage, plan: cm.predict_lambda(cal, [[1, 2, 129]], plan, "async_bulk", storage, "pread",
                                                     l_miss, cm.LAMBDA_HINT)
        for storage in ("tmp", "squashfs"):
            self.assertIsNotNone(at(storage, range(1, 129)).interval[0], storage)
            with self.assertRaises(cm.NotCalibrated, msg=storage) as e:
                at(storage, range(1, 130))
            self.assertIn("k = 129", str(e.exception))
            self.assertIn("up to 128 pages", str(e.exception))
            self.assertIn(cm.LAMBDA_HINT.source, str(e.exception))
            self.assertIn("20261212-1f9096479050-163031abaf6c", str(e.exception))

    def test_lambda_async_win_chunks_at_32_pages_like_the_workstation(self):
        """Pages 1..300 delivered by async_win on Lambda: nine calls of 32 and one of 12 (spec section 5,
        W = 32 on both platforms); the query reads 1, 2, 300. The c_dispatch and c_fixed ends come from
        lambda_parameter; what is checked is how the calls combine.
        tmp through pread: K is one hdr4 and one page event, nothing cold after delivery.
        squashfs: blocks 1 to 9 are decompressed (U_sync = 9), K is one block event."""
        cal = lambda_calibration()
        self.assertEqual(cm.hint_ranges(range(1, 301), "coalesce", cm.WARM_CHUNK_PAGES),
                         [(1 + 32 * i, 32) for i in range(9)] + [(289, 12)])
        end = lambda name, key: cm.lambda_parameter(cal, name, key, "pread", {})[0]
        d32, d12, fixed = end("c_dispatch", 32), end("c_dispatch", 12), end("c_fixed", "coalesce")
        D = lambda e: fixed[e] + 9 * d32[e] + d12[e]
        tmp = cm.predict_lambda(cal, [[1, 2, 300]], range(1, 301), "async_win", "tmp", "pread",
                                {"page": 200.0, "hdr4": 120.0}, cm.LAMBDA_HINT)
        self.assertInterval(tmp, 120 - 4 + 200 - 5 - D(1), 120 - 1 + 200 - 2 - D(0))
        sq = cm.predict_lambda(cal, [[1, 2, 300]], range(1, 301), "async_win", "squashfs", "pread",
                               {"block": 900.0}, cm.LAMBDA_HINT)
        self.assertInterval(sq, -8 * 900 - 5 - D(1), -8 * 900 - 2 - D(0))

    def test_lambda_per_page_delivery_is_one_call_per_page_whatever_the_run(self):
        """async over 1..200 on /tmp: 200 calls of k = 1, none refused; the query reads 1, 2, 200."""
        p = cm.predict_lambda(lambda_calibration(), [[1, 2, 200]], range(1, 201), "async", "tmp", "pread",
                              {"page": 200.0, "hdr4": 120.0}, cm.LAMBDA_HINT)
        self.assertInterval(p, 120 - 4 + 200 - 5 - 80 - 200 * 12, 120 - 1 + 200 - 2 - 60 - 200 * 9)

    def test_a_cell_missing_in_one_configuration_gives_none_with_the_reason(self):
        none = lambda reasons: cm.Prediction(None, (None, None), reasons)
        warm, fixed = ("warm_page", "pread", "b100", 1), ("perpage", "b14")
        self.assertEqual(self.squashfs(cal=lambda_calibration(drop=[warm])),
                         none(("c_warm warm_page on pread is not calibrated in configuration b100",)))
        self.assertEqual(self.squashfs(cal=lambda_calibration(drop=[fixed])),
                         none(("c_fixed perpage (R2 handler) is not calibrated in configuration b14",)))
        no_u = [("dispatch_madv", "mmap", "u", k) for k in (1, 8, 128)]
        self.assertEqual(self.squashfs(cal=lambda_calibration(drop=no_u)),
                         none(("c_dispatch 1 (dispatch_madv) on mmap is not calibrated in configuration u",)))
        unmeasured = lambda_calibration(median={("dispatch_madv", "mmap", "b14", 1): None, warm: None})
        self.assertEqual(self.squashfs(cal=unmeasured, l_miss={}), none((
            "L_miss of a block event is not given",
            "c_warm warm_page on pread is not calibrated in configuration b100",
            "c_dispatch 1 (dispatch_madv) on mmap is not calibrated in configuration b14")))
        # The same reason at both ends of s is listed once.
        self.assertEqual(self.squashfs(cal=lambda_calibration(drop=[warm]), s=(0.0, 1.0)).missing,
                         ("c_warm warm_page on pread is not calibrated in configuration b100",))
        with self.assertRaises(cm.NotCalibrated):
            self.squashfs(cal=lambda_calibration(drop=[("dispatch_madv", "mmap", "u", 1)]))

    def test_a_cell_the_prediction_does_not_use_may_be_missing(self):
        unused = [("warm_hdr", "pread", "b100", 1), ("warm_page", "mmap", "u", 1), ("warm_page", "pread", "u_w100", 1),
                  ("coalesce", "b14"), ("perpage", "u_w100"), ("dispatch", "pread", "u_w100", 1)]
        self.assertEqual(self.squashfs(cal=lambda_calibration(drop=unused)), self.squashfs())
        # With s = 0 the delivery cost has no weight; with s = (0, 1) it has.
        no_fixed = lambda_calibration(drop=[("perpage", "b14")])
        self.assertInterval(self.squashfs(cal=no_fixed, s=0.0), 2 * (800 - 5), 2 * (1000 - 2))
        self.assertEqual(self.squashfs(cal=no_fixed, s=(0.0, 1.0)).interval, (None, None))

    def test_lambda_inputs_outside_the_model_are_refused(self):
        cal, l_miss = lambda_calibration(), {"page": 200.0, "block": 900.0}
        at = lambda arm, storage, read_storage, s=1.0: cm.predict_lambda(
            cal, [[1, 2, 34]], [33], arm, storage, read_storage, l_miss, cm.LAMBDA_HINT, s=s)
        for args in (("pread", "tmp", "pread"), ("async", "mmap", "pread"), ("async", "squashfs", "squashfs"),
                     ("async", "tmp", "tmp"), ("async", "tmp", "pread", (1.0, 0.0)), ("async", "tmp", "pread", 2.0)):
            with self.assertRaises(ValueError, msg=args):
                at(*args)
        with self.assertRaises(ValueError):
            cm.predict_lambda(cal, [[1, 2, 34]], [33], "async", "squashfs", "pread", {"block": (1000.0, 800.0)},
                              cm.LAMBDA_HINT)
        with self.assertRaises(TypeError):
            cm.predict_lambda(cal, [[1, 2, 34]], [33], "async", "squashfs", l_miss=l_miss, hint=cm.LAMBDA_HINT)

    def test_workstation_calibration_a_has_every_cell_a_lambda_hint_plan_needs(self):
        """Presence of cells only: no Lambda prediction is computed from real data here."""
        cal = cm.load_lambda_calibration()
        for read_storage in cm.WORKSTATION_READS:
            for name, key in (("c_warm", "warm_page"), ("c_warm", "warm_hdr"), ("c_dispatch", 1), ("c_dispatch", 32),
                              ("c_fixed", "perpage"), ("c_fixed", "coalesce")):
                ends, reason = cm.lambda_parameter(cal, name, key, read_storage, {})
                self.assertIsNone(reason, (read_storage, name, key))
                self.assertLessEqual(ends[0], ends[1])
            self.assertFalse(any(k[0] == "warm_block" for k in cal.median))

    def test_calibration_a_predicts_lambda_window_chunks_and_refuses_a_bulk_call_above_k_32(self):
        """Calibration A has c_dispatch up to k = 32 only. Window chunks are 32 pages, so a 33-page run
        under async_win (calls of 32 and 1) is predicted; the same run as one async_bulk call is not,
        and the refusal names each configuration. No Lambda data: L_miss values are placeholders."""
        cal, l_miss = cm.load_lambda_calibration(), {"page": 200.0, "hdr4": 120.0}
        win = cm.predict_lambda(cal, [[1, 2, 40]], range(8, 41), "async_win", "tmp", "pread", l_miss, cm.LAMBDA_HINT)
        self.assertIsNotNone(win.interval[0])
        with self.assertRaises(cm.NotCalibrated) as e:
            cm.predict_lambda(cal, [[1, 2, 40]], range(8, 41), "async_bulk", "tmp", "pread", l_miss, cm.LAMBDA_HINT)
        for config in cm.LAMBDA_CONFIGS:
            self.assertIn(f"(dispatch_madv) for k = 33 is not calibrated on mmap in configuration {config}",
                          str(e.exception))

    def test_dump_window_chunked_delivery_is_predictable_on_lambda_with_calibration_a(self):
        """Every v7 Dump (2f_slru) plan, workloads A, B, C, seeds 1-10, under async_win on both Lambda
        storages and both read paths: every call is at most 32 pages and the interval has both ends.
        Plan geometry and calibration A only; L_miss values are placeholders, not Lambda data."""
        cal = cm.load_lambda_calibration()
        l_miss = {"page": 200.0, "hdr4": 120.0, "hdr1": 60.0, "block": 900.0}
        db = open(cm.DB, "rb")
        self.addCleanup(db.close)
        tree, checked = cm.Tree(db), 0
        for w in cm.WORKLOADS:
            for s in cm.SEEDS:
                pages, paths = cm.plan_pages(w, s, cm.PLANS["Dump"]), cm.trace_paths(tree, w, s, limit=10)
                self.assertLessEqual(max(cm.hint_calls(pages, "coalesce", cm.WARM_CHUNK_PAGES)), 32)
                for storage in ("tmp", "squashfs"):
                    for read_storage in cm.WORKSTATION_READS:
                        p = cm.predict_lambda(cal, paths, pages, "async_win", storage, read_storage, l_miss,
                                              cm.LAMBDA_HINT)
                        self.assertIsNone(p.point)
                        self.assertNotIn(None, p.interval, (w, s, storage, read_storage, p.missing))
                        self.assertLessEqual(p.interval[0], p.interval[1])
                        checked += 1
        self.assertEqual(checked, 3 * 10 * 2 * 2)


class LambdaHintCall(unittest.TestCase):
    """Spec section 5 (v11) and R4-calib amendment 6: the Lambda handler hints with madvise, so the
    Lambda c_dispatch comes from the workstation's madvise calibration, never from posix_fadvise."""

    def test_fake_calibration_lambda_c_dispatch_is_madvise_on_both_read_paths(self):
        cal = lambda_calibration()
        for read_storage in cm.WORKSTATION_READS:
            for k, ends in ((1, (9.0, 12.0)), (8, (16.0, 30.0)), (128, (90.0, 100.0))):
                self.assertEqual(cm.lambda_parameter(cal, "c_dispatch", k, read_storage, {}), (ends, None))
        # Without madvise cells the Lambda c_dispatch is not calibrated, even though posix_fadvise is.
        no_madv = lambda_calibration(drop=[("dispatch_madv", "mmap", c, k) for c in LAMBDA_ROW_CONFIGS
                                           for k in (1, 8, 128)])
        self.assertEqual(cm.lambda_parameter(no_madv, "c_dispatch", 1, "pread", {})[0], None)

    def test_real_lambda_c_dispatch_is_amendment_6_min_and_max(self):
        cal = cm.load_lambda_calibration()
        for k in (1, 8, 32):
            madv = [cal.median["dispatch_madv", "mmap", c, k] for c in cm.LAMBDA_CONFIGS]
            fadv = [cal.median["dispatch", "mmap", c, k] for c in cm.LAMBDA_CONFIGS]
            self.assertNotEqual((min(madv), max(madv)), (min(fadv), max(fadv)))
            for read_storage in cm.WORKSTATION_READS:
                self.assertEqual(cm.lambda_parameter(cal, "c_dispatch", k, read_storage, {}),
                                 ((min(madv), max(madv)), None))

    def test_workstation_c_dispatch_stays_posix_fadvise(self):
        cal = cm.load_lambda_calibration()
        self.assertEqual(cm.c_dispatch(cal, 8, "mmap", "u"), cal.median["dispatch", "mmap", "u", 8])
        self.assertEqual(cm.load_calibration(*cm.CALIBRATIONS).median, cm.load_calibration(cm.CALIBRATION_A).median)


class LambdaFixedAndInit(unittest.TestCase):
    """Spec section 5 (v13, v14) and R4-calib amendment 7: Lambda's c_fixed is the R2 handler's request
    path from t0, never the warmer's; c_init is descriptive and never enters dT."""

    def test_fake_lambda_c_fixed_is_the_handler_not_the_warmer(self):
        cal = lambda_calibration()
        self.assertEqual(cm.lambda_parameter(cal, "c_fixed", "perpage", "pread", {}), ((60.0, 80.0), None))
        self.assertEqual(cm.lambda_parameter(cal, "c_fixed", "coalesce", "mmap", {}), ((90.0, 130.0), None))
        no_handler = lambda_calibration(drop=[(m, c) for m in LAMBDA_FIXED for c in LAMBDA_ROW_CONFIGS])
        self.assertIsNone(cm.lambda_parameter(no_handler, "c_fixed", "perpage", "pread", {})[0])

    def test_real_lambda_c_fixed_is_amendment_7_min_and_max(self):
        cal = cm.load_lambda_calibration()
        for mode in ("perpage", "coalesce"):
            handler = [cal.c_fixed_handler[mode, c] for c in cm.LAMBDA_CONFIGS]
            warmer = [cal.c_fixed[mode, c] for c in cm.LAMBDA_CONFIGS]
            self.assertNotEqual((min(handler), max(handler)), (min(warmer), max(warmer)))
            self.assertEqual(cm.lambda_parameter(cal, "c_fixed", mode, "pread", {}),
                             ((min(handler), max(handler)), None))
        self.assertEqual(cm.load_calibration(*cm.CALIBRATIONS).c_fixed, cm.load_calibration(cm.CALIBRATION_A).c_fixed)

    def test_c_init_is_reported_and_never_enters_dT(self):
        self.assertEqual(cm.lambda_c_init(lambda_calibration(), "Dump", "chunked"), ((500.0, 900.0), None))
        self.assertIsNotNone(cm.lambda_c_init(lambda_calibration(), "Skel+10", "chunked")[1])
        huge = {(label, form, c): 1e9 for label in ("Skel", "Dump") for form in ("perpage", "chunked")
                for c in LAMBDA_ROW_CONFIGS}
        for storage, l_miss in (("tmp", {"page": 200.0, "hdr4": 120.0}), ("squashfs", {"block": 900.0})):
            for s in (1.0, (0.0, 1.0)):
                at = lambda cal: cm.predict_lambda(cal, [[1, 2, 300]], range(1, 301), "async_win", storage, "pread",
                                                   l_miss, cm.LAMBDA_HINT, s=s)
                self.assertEqual(at(lambda_calibration()), at(lambda_calibration(c_init_values=huge)))
                self.assertEqual(at(lambda_calibration()),
                                 at(lambda_calibration()._replace(c_init=None)))

    def test_real_c_init_is_amendment_8_not_amendment_7(self):
        cal = cm.load_lambda_calibration()
        new = cm.load_calibration(cm.CALIBRATION_A, cm.CALIBRATION_AMEND8).c_init
        old = cm.load_calibration(cm.CALIBRATION_A, cm.CALIBRATION_AMEND7).c_init
        self.assertEqual(cal.c_init, new)
        self.assertNotEqual(new, old)
        for label in ("Skel", "Dump"):
            vals = [new[label, "chunked", c] for c in cm.LAMBDA_CONFIGS]
            self.assertEqual(cm.lambda_c_init(cal, label, "chunked"), ((min(vals), max(vals)), None))
        with self.assertRaises(ValueError):
            cm.load_calibration(*cm.LAMBDA_CALIBRATIONS)

    def test_a_c_init_section_given_twice_is_refused_not_overwritten(self):
        """Only the c_init section of amendment 8, beside amendment 7's whole file: the main tables do not
        collide, so the refusal comes from the c_init section itself."""
        text = cm.CALIBRATION_AMEND8.read_text()
        section = text[text.index("# c_init per"):]
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "env.txt").write_text((cm.CALIBRATION_AMEND8.parent / "env.txt").read_text())
            only = Path(d) / "calibration.tsv"
            only.write_text("# raw.csv holds a c_init section only\n\n" + section)
            with self.assertRaises(ValueError):
                cm.load_calibration(cm.CALIBRATION_AMEND7, only)
            self.assertEqual(cm.load_calibration(cm.CALIBRATION_AMEND7, only, c_init_from=only).c_init,
                             cm.load_lambda_calibration().c_init)

    def test_real_c_init_section_is_loaded(self):
        cal = cm.load_lambda_calibration()
        for label in ("Skel", "Skel+10", "Dump-N", "Dump"):
            for form in ("perpage", "chunked"):
                ends, reason = cm.lambda_c_init(cal, label, form)
                self.assertIsNone(reason, (label, form))
                self.assertLessEqual(ends[0], ends[1])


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
