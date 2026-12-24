"""Tests for model/judge_heldout.py. Every measurement here is synthetic; the schema test reads only
predictions/heldout.json.

Usage: python3 -I model/test_judge_heldout.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import judge_heldout as jh

PREFIX = "lambda/squashfs/m128/harness/A"
SMALL, BULK = "small set", "bulk"


def plan_fields(name):
    """serial unless the name says lead (bg only) or hybrid (fg and bg), as in the predictions."""
    p = name.split()[0]
    if "hybrid" in name:
        return {"name": name, "fg": "Skel", "bg": "Dump-Skel"}
    return {"name": name, "fg": None, "bg": p} if "lead" in name else {"name": name, "fg": p, "bg": None}


def rec(plan, M, family, point=None, interval=None, region=SMALL, cands=None, xo=None, td=None,
        role=jh.REQUEST_PATH, prefix=PREFIX, group="T1-sq128", missing=()):
    return {"config_id": f"{prefix}/{plan}/M{M}", "group": group, "platform": "lambda", "storage": "squashfs",
            "setting": "harness", "memory_mb": 128, "workload": "A", "plan": plan_fields(plan), "family": family,
            "role": role, "M": M, "dT_point": point, "dT_interval": interval, "best_region": region,
            "best_region_candidates": cands or [region], "crossover_M": xo, "t_deliver": td,
            "missing": list(missing)}


def const(v):
    return [float(v)] * 10


def spread(mean, half):
    return [mean - half, mean + half] * 5


def one_cell(plans, region, cands=None):
    """plans: [(name, family, measured values or None)] at M = 1. Returns the cell row."""
    records = [rec(n, 1, f, point=0.0, region=region, cands=cands) for n, f, _ in plans]
    measured = {r["config_id"]: {"dT": v} for r, (_, _, v) in zip(records, plans) if v is not None}
    rows = [jh.judge_record(r, measured.get(r["config_id"])) for r in records]
    (cell,) = jh.judge_cells(records, rows)
    return cell


class Statistics(unittest.TestCase):
    def test_constant_measurement_gives_zero_width_ci_at_the_value(self):
        s, why = jh.measure(const(149.224))
        self.assertIsNone(why)
        self.assertEqual((s.mean, s.lo, s.hi), (149.224, 149.224, 149.224))

    def test_percentile_bounds_match_hand_binomial(self):
        # one seed of 10 at 10, nine at 0: a resample mean is k with k ~ Bin(10, 0.1);
        # P(k = 0) = 0.35 > 0.025 and P(k >= 3) = 0.070 > 0.025 > P(k >= 4) = 0.013.
        s, _ = jh.measure([0.0] * 9 + [10.0])
        self.assertEqual((s.mean, s.lo, s.hi), (1.0, 0.0, 3.0))
        s, _ = jh.measure([10.0] * 9 + [0.0])
        self.assertEqual((s.mean, s.lo, s.hi), (9.0, 7.0, 10.0))

    def test_bootstrap_is_deterministic_with_the_fixed_seed(self):
        values = [3.1, -2.0, 7.5, 0.4, 9.9, 1.2, -5.5, 4.4, 2.2, 6.0]
        a = jh.seed_stat(values)
        jh._cache.clear()
        self.assertEqual(jh.seed_stat(values), a)
        out = subprocess.run([sys.executable, "-I", "-c",
                              f"import sys; sys.path.insert(0, {str(HERE)!r}); import judge_heldout as j; "
                              f"s = j.seed_stat({values!r}); print(repr((s.mean, s.lo, s.hi)))"],
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.strip(), repr((a.mean, a.lo, a.hi)))
        self.assertEqual(jh.BOOT_SEED, 20261223)

    def test_fewer_than_ten_seeds_is_no_measurement(self):
        s, why = jh.measure(const(1)[:9] + [None])
        self.assertIsNone(s)
        self.assertEqual(why, "9 of 10 seeds measured")
        self.assertEqual(jh.measure(None), (None, "no measurement"))
        with self.assertRaises(jh.Refuse):
            jh.measure(const(1) + [1.0])
        with self.assertRaises(jh.Refuse):
            jh.measure(const(1)[:9] + [float("nan")])


class DT(unittest.TestCase):
    def test_point_inside_outside_and_on_the_boundary(self):
        s = jh.seed_stat(spread(10, 2))
        self.assertLess(s.lo, s.hi)
        self.assertEqual(jh.judge_value(10.0, s), (jh.MATCH, None))
        self.assertEqual(jh.judge_value(s.lo, s), (jh.MATCH, None))
        self.assertEqual(jh.judge_value(s.hi, s), (jh.MATCH, None))
        self.assertEqual(jh.judge_value(s.hi + 1e-9, s), (jh.MISS, None))
        self.assertEqual(jh.judge_value(s.lo - 1e-9, s), (jh.MISS, None))
        self.assertEqual(jh.judge_value(5.0, jh.seed_stat(const(5))), (jh.MATCH, None))

    def test_interval_overlap_disjoint_and_inside(self):
        s = jh.seed_stat(spread(10, 2))
        self.assertEqual(jh.judge_value((10.0, 30.0), s), (jh.MATCH, False))
        self.assertEqual(jh.judge_value((-100.0, 100.0), s), (jh.MATCH, True))
        self.assertEqual(jh.judge_value((-100.0, 10.0), s), (jh.MATCH, False))
        self.assertEqual(jh.judge_value((s.hi + 0.5, 30.0), s), (jh.MISS, False))
        self.assertEqual(jh.judge_value((s.hi, 30.0), s), (jh.MATCH, False))
        c = jh.seed_stat(const(10))
        self.assertEqual(jh.judge_value((0.0, 10.0), c), (jh.MATCH, True))

    def test_null_predictions_and_absent_measurements(self):
        r = rec("Skel", 1, SMALL, interval=[1.0, None], missing=["L_miss not given"])
        row = jh.judge_record(r, {"dT": const(1)})
        self.assertEqual((row["pred_dT"], row["dT_verdict"]), (None, jh.NO_PRED))
        self.assertEqual(row["missing"], ["L_miss not given"])
        row = jh.judge_record(rec("Skel", 1, SMALL, point=1.0), None)
        self.assertEqual((row["dT_verdict"], row["dT_reason"]), (jh.NO_MEAS, "no measurement"))
        row = jh.judge_record(rec("Skel", 1, SMALL, point=1.0), {"dT": const(1)[:8] + [None, None]})
        self.assertEqual((row["dT_verdict"], row["dT_reason"]), (jh.NO_MEAS, "8 of 10 seeds measured"))

    def test_t_deliver_point_interval_and_unrecorded(self):
        r = rec("Skel", 1, SMALL, point=1.0, td={"mean": [90.0, 110.0]})
        row = jh.judge_record(r, {"dT": const(1), "t_deliver": const(100)})
        self.assertEqual((row["t_deliver_verdict"], row["t_deliver_strict"]), (jh.MATCH, True))
        row = jh.judge_record(rec("Skel", 1, SMALL, point=1.0, td={"mean": 120.0}),
                              {"dT": const(1), "t_deliver": const(100)})
        self.assertEqual(row["t_deliver_verdict"], jh.MISS)
        row = jh.judge_record(r, {"dT": const(1)})
        self.assertIsNone(row["t_deliver_verdict"])
        row = jh.judge_record(r, {"dT": const(1), "t_deliver": [None] * 10})
        self.assertEqual(row["t_deliver_verdict"], jh.NO_MEAS)


class Region(unittest.TestCase):
    def test_match_and_separable(self):
        c = one_cell([("Skel", SMALL, const(50)), ("Dump", BULK, const(10))], SMALL)
        self.assertEqual((c["meas_region"], c["best_plan"], c["separable"], c["verdict"]),
                         (SMALL, "Skel", True, jh.MATCH))

    def test_miss(self):
        c = one_cell([("Skel", SMALL, const(50)), ("Dump", BULK, const(10))], BULK)
        self.assertEqual(c["verdict"], jh.MISS)

    def test_not_separable_when_ci_overlaps_another_family(self):
        c = one_cell([("Skel", SMALL, spread(50, 45)), ("Dump", BULK, const(40))], SMALL)
        self.assertEqual((c["meas_region"], c["separable"], c["verdict"]), (SMALL, False, jh.MATCH))

    def test_best_plan_ci_must_clear_no_prefetch(self):
        c = one_cell([("Skel", SMALL, spread(5, 10)), ("Dump", BULK, const(-40))], SMALL)
        self.assertEqual((c["meas_region"], c["separable"]), (SMALL, False))

    def test_same_family_overlap_does_not_break_separability(self):
        c = one_cell([("Skel", SMALL, const(50)), ("Skel+10", SMALL, const(50.5)), ("Dump", BULK, const(10))], SMALL)
        self.assertEqual((c["best_plan"], c["separable"]), ("Skel+10", True))

    def test_no_prefetch_best_separable_both_ways(self):
        c = one_cell([("Skel", SMALL, const(-5)), ("Dump", BULK, const(-40))], jh.NO_PREFETCH)
        self.assertEqual((c["meas_region"], c["separable"], c["verdict"]), (jh.NO_PREFETCH, True, jh.MATCH))
        c = one_cell([("Skel", SMALL, spread(-1, 3)), ("Dump", BULK, const(-40))], jh.NO_PREFETCH)
        self.assertEqual((c["meas_region"], c["separable"]), (jh.NO_PREFETCH, False))
        c = one_cell([("Skel", SMALL, const(0)), ("Dump", BULK, const(-40))], SMALL)
        self.assertEqual((c["meas_region"], c["verdict"]), (jh.NO_PREFETCH, jh.MISS))

    def test_undetermined_with_measured_in_and_out_of_candidates(self):
        plans = [("Skel", SMALL, const(50)), ("Dump", BULK, const(10))]
        c = one_cell(plans, jh.UNDETERMINED, [BULK, SMALL])
        self.assertEqual((c["verdict"], c["in_candidates"]), (jh.UNDET, True))
        c = one_cell(plans, jh.UNDETERMINED, [BULK, jh.NO_PREFETCH])
        self.assertEqual((c["verdict"], c["in_candidates"]), (jh.UNDET, False))

    def test_incomplete_cell_is_not_judged(self):
        c = one_cell([("Skel", SMALL, const(50)), ("Dump", BULK, None)], SMALL)
        self.assertEqual((c["verdict"], c["meas_region"], c["unmeasured_plans"]), (jh.INCOMPLETE, None, ["Dump"]))
        c = one_cell([("Skel", SMALL, const(50)), ("Dump", BULK, const(1)[:9] + [None])], SMALL)
        self.assertEqual(c["verdict"], jh.INCOMPLETE)

    def test_tie_across_families(self):
        c = one_cell([("Skel", SMALL, const(50)), ("Dump", BULK, const(50))], SMALL)
        self.assertEqual((c["verdict"], c["meas_region"], c["meas_tied"]), (jh.TIE, jh.TIE, [BULK, SMALL]))

    def test_interval_only_plans_do_not_enter_the_region(self):
        records = [rec("Skel", 1, SMALL, point=0.0), rec("Dump lead", 1, BULK, interval=[0.0, 1.0], role=jh.INTERVAL_ONLY)]
        measured = {records[0]["config_id"]: {"dT": const(5)}, records[1]["config_id"]: {"dT": const(500)}}
        rows = [jh.judge_record(r, measured[r["config_id"]]) for r in records]
        (c,) = jh.judge_cells(records, rows)
        self.assertEqual((c["meas_region"], c["verdict"]), (SMALL, jh.MATCH))

    def test_inconsistent_predicted_region_is_refused(self):
        records = [rec("Skel", 1, SMALL, point=0.0, region=SMALL), rec("Dump", 1, BULK, point=0.0, region=BULK)]
        rows = [jh.judge_record(r, {"dT": const(1)}) for r in records]
        with self.assertRaises(jh.Refuse):
            jh.judge_cells(records, rows)
        records[1].update(best_region=SMALL, best_region_candidates=[SMALL, BULK])
        with self.assertRaises(jh.Refuse):
            jh.judge_cells(records, rows)


WS = jh.GRIDS["workstation"]
LAM = jh.GRIDS["lambda"]


class MStar(unittest.TestCase):
    def test_measured_crossover_definition(self):
        self.assertEqual(jh.crossover([-1, -1, 1, 1, 1, 1, 1], WS), 5)
        self.assertEqual(jh.crossover([1, -1, 1, 1, 1, 1, 1], WS), 5)
        self.assertEqual(jh.crossover([1] * 7, WS), 1)
        self.assertEqual(jh.crossover([1, 1, 1, 1, 1, 1, 0], WS), ">100")
        self.assertEqual(jh.crossover([-1, -1, -1], LAM), ">100")
        self.assertEqual(jh.crossover([-1, 2, 3], LAM), 10)

    def test_point_and_beyond_grid_predictions(self):
        self.assertEqual(jh.judge_mstar_value(5, 5, WS), jh.MATCH)
        self.assertEqual(jh.judge_mstar_value(5, 10, WS), jh.MISS)
        self.assertEqual(jh.judge_mstar_value(">100", ">100", WS), jh.MATCH)
        self.assertEqual(jh.judge_mstar_value(">100", 100, WS), jh.MISS)
        self.assertEqual(jh.judge_mstar_value(100, ">100", LAM), jh.MISS)

    def test_early_late_window(self):
        w = {"early": 2, "late": 20}
        for m, v in ((1, jh.MISS), (2, jh.MATCH), (10, jh.MATCH), (20, jh.MATCH), (50, jh.MISS), (">100", jh.MISS)):
            self.assertEqual(jh.judge_mstar_value(w, m, WS), v, m)
        w = {"early": 1, "late": ">100"}
        self.assertEqual(jh.judge_mstar_value(w, ">100", LAM), jh.MATCH)
        self.assertEqual(jh.judge_mstar_value(w, 10, LAM), jh.MATCH)
        self.assertEqual(jh.judge_mstar_value({"early": ">100", "late": ">100"}, 100, LAM), jh.MISS)
        with self.assertRaises(jh.Refuse):
            jh.judge_mstar_value({"early": 10, "late": 1}, 1, LAM)
        with self.assertRaises(jh.Refuse):
            jh.judge_mstar_value(3, 1, LAM)

    def test_null_prediction_and_missing_measured_M(self):
        self.assertEqual(jh.judge_mstar_value(None, 1, LAM), jh.NO_PRED)
        records = [rec("Skel", M, SMALL, point=1.0, xo=1) for M in LAM]
        measured = {r["config_id"]: {"dT": const(3)} for r in records[:2]}
        (m,) = jh.judge(records, measured)["mstar"]
        self.assertEqual((m["meas_M*"], m["verdict"]), (None, jh.NO_MEAS))
        measured[records[2]["config_id"]] = {"dT": const(-3)}
        (m,) = jh.judge(records, measured)["mstar"]
        self.assertEqual((m["meas_M*"], m["verdict"]), (">100", jh.MISS))

    def test_crossover_differing_across_M_is_refused(self):
        records = [rec("Skel", M, SMALL, point=1.0, xo=1) for M in LAM]
        records[2]["crossover_M"] = 10
        with self.assertRaises(jh.Refuse):
            jh.judge(records, {})

    def test_interval_only_plans_get_no_mstar(self):
        records = [rec("Skel", M, SMALL, point=1.0, xo=1) for M in LAM]
        records += [rec("Dump lead", M, BULK, interval=[0.0, 1.0], role=jh.INTERVAL_ONLY) for M in LAM]
        self.assertEqual([m["plan_series"] for m in jh.judge(records, {})["mstar"]], [f"{PREFIX}/Skel"])


class Level0(unittest.TestCase):
    def test_workstation_rep_median_and_baseline_difference(self):
        cell = "ws/a/harness/A"
        rows = [{"cell": cell, "plan": p, "M": 5, "seed": 1, "rep": i, "T_us": t, "pair": ""}
                for p, ts in (("baseline", (100, 130, 110)), ("Skel serial-perpage", (90, 200, 95))) for i, t in enumerate(ts)]
        rows += [{"cell": cell, "plan": p, "M": 5, "seed": 2, "rep": i, "T_us": t, "pair": ""}
                 for p, ts in (("baseline", (100, 120)), ("Skel serial-perpage", (80, 81))) for i, t in enumerate(ts)]
        rows += [{"cell": cell, "plan": "Skel serial-perpage", "M": 5, "seed": 3, "rep": 0, "T_us": 1, "pair": ""}]
        out, notes = jh.derive_level1(rows)
        dT = out[f"{cell}/Skel serial-perpage/M5"]["dT"]
        self.assertEqual(dT[:3], [110 - 95, 110 - 80.5, None])
        self.assertEqual(dT[3:], [None] * 7)
        self.assertEqual(notes, {"workstation (cell, M, seed, arm) without a baseline in that seed": 1})

    def test_lambda_pair_differences_mean_over_pairs(self):
        cell = "lambda/squashfs/m128/harness/A"
        rows = []
        for pair, base, plans in (("p1", 1000, {"Skel": 900, "Dump": 1500}), ("p2", 1100, {"Skel": 1050}), ("p4", 1000, {"Skel": 970}),
                                  ("p3", None, {"Skel": 1})):
            if base is not None:
                rows.append({"cell": cell, "plan": "baseline", "M": 10, "seed": 4, "rep": 0, "T_us": base, "pair": pair})
            rows += [{"cell": cell, "plan": p, "M": 10, "seed": 4, "rep": 0, "T_us": t, "pair": pair} for p, t in plans.items()]
        out, notes = jh.derive_level1(rows)
        self.assertEqual(out[f"{cell}/Skel/M10"]["dT"][3], (100 + 50 + 30) / 3)
        self.assertEqual(out[f"{cell}/Dump/M10"]["dT"][3], -500)
        self.assertEqual(notes, {"Lambda pair without a baseline row (its plan rows unpaired)": 1})

    def test_delivery_quantities_are_the_rep_median_within_a_seed(self):
        cell = "lambda/squashfs/m128/harness/A"
        rows = []
        for rep, (td, fg, lead) in enumerate(((10, 1, 7), (50, 3, 7), (12, 2, 7))):
            pair = f"p{rep}"
            rows.append({"cell": cell, "plan": "baseline", "M": 1, "seed": 2, "rep": rep, "T_us": 100, "pair": pair})
            rows.append({"cell": cell, "plan": "Skel", "M": 1, "seed": 2, "rep": rep, "T_us": 90, "pair": pair,
                         "t_deliver_us": td, "fg_deliver_us": fg, "bg_span_us": "", "lead_actual_us": str(lead)})
        out, _ = jh.derive_level1(rows)
        e = out[f"{cell}/Skel/M1"]
        self.assertEqual((e["t_deliver"][1], e["fg_deliver"][1], e["lead_actual"][1]), (12, 2, 7))
        self.assertEqual(e["t_deliver"][0], None)
        self.assertNotIn("bg_span", e)
        ws_rows = [{"cell": "ws/a/harness/A", "plan": p, "M": 1, "seed": 1, "rep": i, "T_us": 100, "pair": "",
                    "t_deliver_us": t} for p in ("baseline", "Skel") for i, t in enumerate((4, 40, 5, 6))]
        self.assertEqual(jh.derive_level1(ws_rows)[0]["ws/a/harness/A/Skel/M1"]["t_deliver"][0], 5.5)

    def test_lead_end_splits_lambda_records_and_pairs(self):
        cell = "lambda/tmp/m256/harness/B"
        rows = []
        for pair, end, t in (("a", "lo", 90), ("b", "hi", 60), ("c", "lo", 80)):
            rows.append({"cell": cell, "plan": "baseline", "M": 1, "seed": 1, "rep": 0, "T_us": 100, "pair": pair})
            rows.append({"cell": cell, "plan": "Dump lead@1*t_deliver", "M": 1, "seed": 1, "rep": 0, "T_us": t,
                         "pair": pair, "lead_end": end})
        out, _ = jh.derive_level1(rows)
        plan = f"{cell}/Dump lead@1*t_deliver/M1"
        self.assertEqual(sorted(out), [plan + "@hi", plan + "@lo"])
        self.assertEqual((out[plan + "@lo"]["dT"][0], out[plan + "@hi"]["dT"][0]), (15, 40))
        with self.assertRaisesRegex(jh.Refuse, "holds an arm twice"):      # two ends sharing one baseline
            jh.derive_level1(rows[:2] + [dict(rows[1], lead_end="hi")])
        base = {"cell": cell, "plan": "baseline", "M": 1, "seed": 1, "rep": 0, "T_us": 5, "pair": "p"}
        for bad in (dict(base, lead_end="lo"), dict(rows[1], lead_end="mid"),
                    {"cell": "ws/a/harness/A", "plan": "Dump lead@40us", "M": 1, "seed": 1, "rep": 0, "T_us": 5,
                     "pair": "", "lead_end": "lo"}):
            with self.assertRaises(jh.Refuse):
                jh.derive_level1([bad])

    def test_malformed_run_tables_are_refused(self):
        cell = "lambda/tmp/m256/harness/B"
        base = {"cell": cell, "plan": "baseline", "M": 1, "seed": 1, "rep": 0, "T_us": 5, "pair": "p"}
        with self.assertRaises(jh.Refuse):
            jh.derive_level1([base, dict(base)])
        with self.assertRaises(jh.Refuse):
            jh.derive_level1([dict(base, pair="")])
        with self.assertRaises(jh.Refuse):
            jh.derive_level1([dict(base, seed=11)])
        with self.assertRaises(jh.Refuse):
            jh.derive_level1([dict(base, cell="other/x")])

    def test_dT_from_both_levels_is_refused(self):
        with self.assertRaises(jh.Refuse):
            jh.merge_measured({"x": {"dT": const(1)}}, {"x": {"dT": const(2)}})
        self.assertEqual(jh.merge_measured({"x": {"lead_actual": const(1)}}, {"x": {"dT": const(2)}}),
                         {"x": {"lead_actual": const(1), "dT": const(2)}})
        with self.assertRaisesRegex(jh.Refuse, "t_deliver given both"):
            jh.merge_measured({"x": {"t_deliver": const(1)}}, {"x": {"dT": const(2), "t_deliver": const(1)}})

    def test_unknown_measured_config_id_is_refused(self):
        with self.assertRaises(jh.Refuse):
            jh.judge([rec("Skel", M, SMALL, point=1.0, xo=1) for M in LAM], {"lambda/x/Skel/M1": {"dT": const(1)}})


def label_set():
    """Two request-path plans and one interval-only plan on the Lambda grid; Skel wins every M."""
    records = []
    for M in LAM:
        records += [rec("Skel", M, SMALL, point=100.0, xo=1), rec("Dump", M, BULK, interval=[-50.0, 0.0], xo=">100"),
                    rec("Dump lead", M, BULK, interval=[0.0, 10.0], role=jh.INTERVAL_ONLY)]
    measured = {r["config_id"]: {"dT": const(100 if r["plan"]["name"] == "Skel" else -20)} for r in records}
    return records, measured


class Labels(unittest.TestCase):
    def test_holds(self):
        records, measured = label_set()
        g = jh.judge(records, measured)["groups"]["T1-sq128"]
        self.assertEqual(g["label"], jh.HOLDS)
        self.assertEqual((g["cells determined"], g["determined 符合"], g["request-path judged"], g["request-path 符合"]),
                         (3, 3, 6, 6))
        self.assertEqual((g["interval-only judged"], g["interval-only 符合"]), (3, 0))

    def test_fails_on_dT_rate_with_every_region_matching(self):
        records, measured = label_set()
        measured[f"{PREFIX}/Dump/M10"] = {"dT": const(-60)}
        g = jh.judge(records, measured)["groups"]["T1-sq128"]
        self.assertEqual((g["label"], g["determined 符合"], g["request-path 符合"]), (jh.FAILS, 3, 5))

    def test_fails_on_a_region_miss(self):
        records, measured = label_set()
        for r in records:
            if r["M"] == 100:
                r.update(best_region=BULK, best_region_candidates=[BULK])
        g = jh.judge(records, measured)["groups"]["T1-sq128"]
        self.assertEqual((g["label"], g["determined 不符"], g["request-path 符合 rate"]), (jh.FAILS, 1, 1.0))

    def test_undetermined_cells_do_not_block_the_label(self):
        records, measured = label_set()
        for r in records:
            if r["M"] == 1:
                r.update(best_region=jh.UNDETERMINED, best_region_candidates=[BULK, SMALL])
        g = jh.judge(records, measured)["groups"]["T1-sq128"]
        self.assertEqual((g["label"], g["cells 未定（模型）"], g["未定 with measured region in candidates"]),
                         (jh.HOLDS, 1, 1))

    def test_incomplete(self):
        records, measured = label_set()
        del measured[f"{PREFIX}/Dump/M10"]
        g = jh.judge(records, measured)["groups"]["T1-sq128"]
        self.assertEqual((g["label"], g["cells 不完整"]), (jh.INCOMPLETE, 1))

    def test_interval_only_absence_is_counted_not_labelled(self):
        records, measured = label_set()
        del measured[f"{PREFIX}/Dump lead/M10"]
        g = jh.judge(records, measured)["groups"]["T1-sq128"]
        self.assertEqual((g["label"], g["interval-only 無實測"]), (jh.HOLDS, 1))


LEAD_KEY = "squashfs/m128/A/Dump"
BOTH_ENDS = [0.0, 0.5, 1.0, 2.0, 1.5, 3.0, 6.0]      # t_deliver [1, 3] ms: x * lo, then x * hi
HI_ONLY = [0.0, 1.5, 3.0, 6.0]


def lead_set(Ls=BOTH_ENDS, role=jh.REQUEST_PATH):
    """Lambda Dump lead@x records on the Lambda grid, t_deliver [1000, 3000] us, and their lead_grid.json."""
    records = [rec(f"Dump lead@{x}*t_deliver", M, BULK, interval=[0.0, 10.0], region=BULK, xo=1, role=role,
                   td={"mean": [1000.0, 3000.0]}) for x in ("0", "0.5", "1", "2") for M in LAM]
    return records, {"rule": "B", "source": jh.LEAD_GRID_SOURCE, "L_ms": {LEAD_KEY: Ls}}


def cid(plan, M):
    return f"{PREFIX}/{plan}/M{M}"


class MeasuredRecords(unittest.TestCase):
    """prereg/R4-judge.md 4: each L of a Lambda lead@x record is a measured record of its own."""

    def test_each_end_rule_b_used_is_a_record_and_x0_is_one(self):
        records, grid = lead_set()
        units = jh.measured_units(records, grid)
        self.assertEqual(units[cid("Dump lead@0.5*t_deliver", 1)],
                         [(cid("Dump lead@0.5*t_deliver", 1) + "@hi", "hi", 1.5),
                          (cid("Dump lead@0.5*t_deliver", 1) + "@lo", "lo", 0.5)])
        self.assertEqual(units[cid("Dump lead@0*t_deliver", 1)], [(cid("Dump lead@0*t_deliver", 1), "", 0.0)])
        records, grid = lead_set(HI_ONLY)
        self.assertEqual(jh.measured_units(records, grid)[cid("Dump lead@2*t_deliver", 10)],
                         [(cid("Dump lead@2*t_deliver", 10) + "@hi", "hi", 6.0)])
        self.assertEqual(jh.measured_units([rec("Skel", 1, SMALL)])[cid("Skel", 1)], [(cid("Skel", 1), "", None)])

    def test_two_ends_are_judged_separately_against_one_prediction(self):
        records, grid = lead_set()
        units = jh.measured_units(records, grid)
        measured = {u: {"dT": const(5)} for us in units.values() for u, _, _ in us}
        measured[cid("Dump lead@1*t_deliver", 10) + "@lo"] = {"dT": const(50)}
        res = jh.judge(records, measured, grid)
        rows = {r["unit"]: r for r in res["records"]}
        self.assertEqual(len(rows), 3 * (1 + 2 + 2 + 2))
        lo, hi = rows[cid("Dump lead@1*t_deliver", 10) + "@lo"], rows[cid("Dump lead@1*t_deliver", 10) + "@hi"]
        self.assertEqual((lo["config_id"], lo["pred_dT"], lo["dT_verdict"], lo["L_ms"]),
                         (cid("Dump lead@1*t_deliver", 10), (0.0, 10.0), jh.MISS, 1.0))
        self.assertEqual((hi["config_id"], hi["pred_dT"], hi["dT_verdict"], hi["L_ms"]),
                         (cid("Dump lead@1*t_deliver", 10), (0.0, 10.0), jh.MATCH, 3.0))
        g = res["groups"]["T1-sq128"]
        self.assertEqual((g["request-path judged"], g["request-path 符合"]), (21, 20))
        cells = {c["cell"]: c for c in res["cells"]}
        self.assertEqual((cells[f"{PREFIX}/M10"]["best_plan"], cells[f"{PREFIX}/M10"]["best_mean"]),
                         ("Dump lead@1*t_deliver@lo", 50.0))
        self.assertEqual(sorted(m["plan_series"] for m in res["mstar"]),
                         sorted([f"{PREFIX}/Dump lead@{x}*t_deliver" + e for x in ("0.5", "1", "2") for e in ("@hi", "@lo")]
                                + [f"{PREFIX}/Dump lead@0*t_deliver"]))

    def test_an_end_without_data_is_unmeasured_and_leaves_its_cell_incomplete(self):
        records, grid = lead_set()
        units = jh.measured_units(records, grid)
        measured = {u: {"dT": const(5)} for us in units.values() for u, _, _ in us}
        del measured[cid("Dump lead@2*t_deliver", 100) + "@lo"]
        res = jh.judge(records, measured, grid)
        row = next(r for r in res["records"] if r["unit"] == cid("Dump lead@2*t_deliver", 100) + "@lo")
        self.assertEqual(row["dT_verdict"], jh.NO_MEAS)
        cell = next(c for c in res["cells"] if c["cell"] == f"{PREFIX}/M100")
        self.assertEqual((cell["verdict"], cell["unmeasured_plans"]), (jh.INCOMPLETE, ["Dump lead@2*t_deliver@lo"]))
        self.assertEqual(res["groups"]["T1-sq128"]["label"], jh.INCOMPLETE)

    def test_a_pooled_or_unknown_end_is_refused(self):
        records, grid = lead_set(HI_ONLY)
        for bad in (cid("Dump lead@1*t_deliver", 1), cid("Dump lead@1*t_deliver", 1) + "@lo",
                    cid("Dump lead@0*t_deliver", 1) + "@hi"):
            with self.assertRaisesRegex(jh.Refuse, "lead ends"):
                jh.judge(records, {bad: {"dT": const(1)}}, grid)

    def test_lead_actual_is_reported_and_changes_nothing(self):
        records, grid = lead_set()
        units = jh.measured_units(records, grid)
        base = {u: {"dT": const(5)} for us in units.values() for u, _, _ in us}
        late = {u: dict(v, lead_actual=const(9e6)) for u, v in base.items()}
        a, b = jh.judge(records, base, grid), jh.judge(records, late, grid)
        strip = [{k: v for k, v in r.items() if k != "lead_actual"} for r in a["records"]]
        self.assertEqual(strip, [{k: v for k, v in r.items() if k != "lead_actual"} for r in b["records"]])
        self.assertEqual((a["cells"], a["mstar"], a["groups"]), (b["cells"], b["mstar"], b["groups"]))
        self.assertEqual(b["records"][0]["lead_actual"], jh.Stat(9e6, 9e6, 9e6))
        self.assertIsNone(a["records"][0]["lead_actual"])


def ws(rec_):
    """The record moved to the workstation (configuration a, M = 1)."""
    return dict(rec_, platform="workstation", config_id=rec_["config_id"].replace(PREFIX, "ws/a/harness/A"),
                memory_mb=None, cpu_config="a")


class TDeliver(unittest.TestCase):
    """prereg/R4-judge.md 5, 6: judgement 4 is Lambda serial and lead only."""

    def test_lambda_serial_and_lead_are_judged(self):
        for name in ("Skel serial-perpage", "Dump lead@x"):
            row = jh.judge_record(rec(name, 1, SMALL, point=1.0, td={"mean": [90.0, 110.0]}),
                                  {"dT": const(1), "t_deliver": const(200)})
            self.assertEqual((row["t_deliver_verdict"], row["t_deliver"].mean), (jh.MISS, 200.0))

    def test_hybrid_is_described_with_both_parts(self):
        row = jh.judge_record(rec("Dump hybrid", 1, BULK, interval=[0.0, 1.0], td={"mean": [300.0, 330.0]}),
                              {"dT": const(1), "t_deliver": const(200), "fg_deliver": const(100), "bg_span": const(200)})
        self.assertEqual((row["t_deliver_verdict"], row["t_deliver_strict"]), (jh.DESCRIBED, None))
        self.assertIn("hybrid", row["t_deliver_reason"])
        self.assertEqual((row["fg_deliver"].mean, row["bg_span"].mean, row["pred_t_deliver"]), (100.0, 200.0, (300.0, 330.0)))
        self.assertEqual(row["dT_verdict"], jh.MATCH)

    def test_workstation_is_described_even_when_it_would_match(self):
        for name in ("Skel serial-perpage", "Dump lead@200us", "Dump hybrid"):
            row = jh.judge_record(ws(rec(name, 1, SMALL, point=1.0, td={"mean": 200.0})),
                                  {"dT": const(1), "t_deliver": const(200)})
            self.assertEqual(row["t_deliver_verdict"], jh.DESCRIBED)
            self.assertIn("workstation", row["t_deliver_reason"])
            self.assertEqual(row["t_deliver"].mean, 200.0)

    def test_summary_tallies_judged_and_described_apart(self):
        records = [rec("Skel", M, SMALL, point=1.0, xo=1, td={"mean": 5.0}) for M in LAM]
        records += [rec("Dump hybrid", M, BULK, interval=[0.0, 1.0], role=jh.INTERVAL_ONLY, td={"mean": 5.0}) for M in LAM]
        measured = {r["config_id"]: {"dT": const(1), "t_deliver": const(5)} for r in records}
        text = "\n".join(jh.summary_lines(jh.judge(records, measured), None, {}))
        self.assertIn("# judgement 4, t_deliver (Lambda serial and lead records with a measured t_deliver)\nall\t3\t符合 3", text)
        self.assertIn("all\t3\thybrid: the prediction is fg plus bg", text)
        self.assertIn("registered in prereg/R4-judge.md", text)


def git(repo, *args, date=None):
    env = dict(os.environ, GIT_AUTHOR_DATE=date or "", GIT_COMMITTER_DATE=date or "")
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.hooksPath=/dev/null",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, env=env)


class OrderCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        git(self.repo, "init", "-q")
        (self.repo / "predictions").mkdir()
        (self.repo / "results" / "r2").mkdir(parents=True)
        (self.repo / "results" / "r3").mkdir(parents=True)
        self.pred = Path("predictions/heldout.json")

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, path, date):
        p = self.repo / path
        p.write_text(p.read_text() + "x" if p.exists() else "x")
        git(self.repo, "add", str(path))
        git(self.repo, "commit", "-q", "-m", str(path), date=date)

    def test_predictions_before_every_result_dir(self):
        self.commit(self.pred, "2026-12-20T10:00:00+0800")
        self.commit("results/r2/a.csv", "2026-12-24T10:00:00+0800")
        self.commit("results/r3/a.csv", "2026-12-25T10:00:00+0800")
        oc = jh.order_check(self.repo, self.pred, ["results/r2", "results/r3"])
        self.assertTrue(oc["ok"], jh.format_order(oc))

    def test_result_dir_first_committed_before_the_predictions(self):
        self.commit("results/r2/a.csv", "2026-12-19T10:00:00+0800")
        self.commit(self.pred, "2026-12-20T10:00:00+0800")
        self.commit("results/r2/b.csv", "2026-12-24T10:00:00+0800")
        oc = jh.order_check(self.repo, self.pred, ["results/r2"])
        self.assertFalse(oc["ok"])
        self.assertIn("not later than the predictions", "\n".join(jh.format_order(oc)))

    def test_predictions_recommitted_after_results(self):
        self.commit(self.pred, "2026-12-20T10:00:00+0800")
        self.commit("results/r2/a.csv", "2026-12-24T10:00:00+0800")
        self.commit(self.pred, "2026-12-25T10:00:00+0800")
        self.assertFalse(jh.order_check(self.repo, self.pred, ["results/r2"])["ok"])

    def test_uncommitted_dir_dirty_predictions_or_no_dirs(self):
        self.commit(self.pred, "2026-12-20T10:00:00+0800")
        self.commit("results/r2/a.csv", "2026-12-24T10:00:00+0800")
        self.assertFalse(jh.order_check(self.repo, self.pred, ["results/r3"])["ok"])
        self.assertFalse(jh.order_check(self.repo, self.pred, [])["ok"])
        (self.repo / self.pred).write_text("changed")
        oc = jh.order_check(self.repo, self.pred, ["results/r2"])
        self.assertEqual((oc["ok"], oc["predictions_dirty"]), (False, True))


class CLI(unittest.TestCase):
    def test_writes_every_output_and_counts(self):
        records, measured = label_set()
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "p.json").write_text(json.dumps({"meta": {}, "records": records}))
            (d / "m.json").write_text(json.dumps({k: v for k, v in measured.items() if "/M100" not in k}))
            run = subprocess.run([sys.executable, "-I", str(HERE / "judge_heldout.py"), "--predictions", str(d / "p.json"),
                                  "--measured", str(d / "m.json"), "--out", str(d / "out")], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(sorted(p.name for p in (d / "out").iterdir()),
                             ["cells.tsv", "mstar.tsv", "records.tsv", "summary.txt"])
            self.assertEqual(len((d / "out" / "records.tsv").read_text().splitlines()), 1 + 9)
            summary = (d / "out" / "summary.txt").read_text()
            self.assertIn("order check: not run", summary)
            self.assertIn("all\t9\t不符 2, 無實測 3, 符合 4", summary)
            self.assertIn("T1-sq128\t不完整", summary)
            records[0]["best_region"] = BULK
            (d / "p.json").write_text(json.dumps({"meta": {}, "records": records}))
            run = subprocess.run([sys.executable, "-I", str(HERE / "judge_heldout.py"), "--predictions", str(d / "p.json"),
                                  "--measured", str(d / "m.json"), "--out", str(d / "out2")], capture_output=True, text=True)
            self.assertEqual(run.returncode, 2)
            self.assertIn("refused", run.stderr)
            self.assertFalse((d / "out2").exists())


class CLILeadGrid(unittest.TestCase):
    def test_lead_grid_flag_gives_one_row_per_end(self):
        records, grid = lead_set()
        units = jh.measured_units(records, grid)
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "p.json").write_text(json.dumps({"meta": {}, "records": records}))
            (d / "g.json").write_text(json.dumps(grid))
            (d / "m.json").write_text(json.dumps({u: {"dT": const(5)} for us in units.values() for u, _, _ in us}))
            run = subprocess.run([sys.executable, "-I", str(HERE / "judge_heldout.py"), "--predictions", str(d / "p.json"),
                                  "--measured", str(d / "m.json"), "--lead-grid", str(d / "g.json"), "--out", str(d / "o")],
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            lines = [l.split("\t") for l in (d / "o" / "records.tsv").read_text().splitlines()]
            head, body = lines[0], lines[1:]
            self.assertEqual(len(body), 21)
            got = {(r[head.index("record")], r[head.index("lead_end")], r[head.index("L_ms")]) for r in body}
            self.assertIn((cid("Dump lead@2*t_deliver", 1) + "@hi", "hi", "6.000"), got)
            self.assertIn((cid("Dump lead@0*t_deliver", 1), "-", "0.000"), got)
            self.assertIn("measured records: 21 for 12 predictions", (d / "o" / "summary.txt").read_text())


class RealPredictionsSchema(unittest.TestCase):
    """Synthetic measurement built from the predictions themselves: each seed's dT is that seed's
    predicted point or interval midpoint, t_deliver the predicted mean or its midpoint."""

    def test_judges_all_records_with_the_counts_the_construction_implies(self):
        records = jh.load_predictions(HERE.parent / "predictions" / "heldout.json")

        def mid(v):
            return (v[0] + v[1]) / 2 if isinstance(v, list) else v
        units = jh.measured_units(records)
        rec_of = {r["config_id"]: r for r in records}
        measured = {u: {"dT": [mid(v) for v in r["per_seed"]], "t_deliver": const(mid(r["t_deliver"]["mean"]))}
                    for cid, r in rec_of.items() for u, _, _ in units[cid]}
        res = jh.judge(records, measured)
        rows, cells, mstar = res["records"], res["cells"], res["mstar"]
        # Lambda lead@x, x > 0: 3 x * 24 (storage, memory, workload, plan) * 2 settings * 3 M = 432 records,
        # each one measured record per end rule B used
        split = [r for r in rows if r["lead_end"]]
        two = sum(len(us) == 2 for us in units.values())
        self.assertEqual(len({r["config_id"] for r in split}), 432)
        self.assertEqual(len(rows), 3528 + two)
        self.assertGreater(two, 0)
        self.assertEqual({r["lead_end"] for r in split}, {"lo", "hi"})
        self.assertTrue(all(r["L_ms"] > 0 for r in split))
        self.assertEqual({r["dT_verdict"] for r in rows}, {jh.MATCH})
        judged = [r for r in rows if r["platform"] == "lambda" and r["kind"] != jh.HYBRID]
        self.assertEqual({r["t_deliver_verdict"] for r in judged}, {jh.MATCH})
        self.assertEqual({r["t_deliver_verdict"] for r in rows if r not in judged}, {jh.DESCRIBED})
        self.assertEqual(Counter(r["t_deliver_reason"].split(":")[0] for r in rows if r not in judged),
                         {"workstation": 2520, "hybrid": 72})
        self.assertTrue(all(r["t_deliver_strict"] in (None, True) for r in rows))
        self.assertTrue(all(r["dT_strict"] for r in rows if isinstance(r["pred_dT"], tuple)
                            and len({tuple(v) for v in rec_of[r["config_id"]]["per_seed"]}) == 1))
        self.assertEqual(len(cells), 240)
        undet = sum(c["pred_region"] == jh.UNDETERMINED for c in cells)
        self.assertEqual(sum(c["verdict"] == jh.MATCH for c in cells), 240 - undet)
        self.assertEqual(sum(c["verdict"] == jh.UNDET and c["in_candidates"] for c in cells), undet)
        path_split = {(r["prefix"], r["plan"]) for r in split if r["role"] == jh.REQUEST_PATH and r["lead_end"] == "lo"}
        self.assertEqual(len(mstar), 216 + len(path_split))
        self.assertEqual({m["verdict"] for m in mstar}, {jh.MATCH})
        self.assertEqual({g: v["label"] for g, v in res["groups"].items()}, {g: jh.HOLDS for g in jh.GROUPS})


if __name__ == "__main__":
    unittest.main()
