"""tools/lg1_thresholds.py against prereg/LG1.md's rule, on synthetic records only."""
import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import lg1_thresholds as T  # noqa: E402


def rec(gate_rq=0.0, gate_stat=0.0, span_T=1.0, span_rq=0.0, span_stat=0.0, rep=1, arm="baseline", runner="run_r3",
        config="a", setting="harness", span=True):
    return T.Record(runner, config, setting, arm, rep, 0.1, {"rq": gate_rq, "stat": gate_stat},
                    span_T if span else None, {"rq": span_rq, "stat": span_stat} if span else None)


class Percentile(unittest.TestCase):
    def test_nearest_rank(self):
        self.assertEqual(T.percentile99(list(range(1, 201))), 198)     # ceil(0.99 * 200) = 198th
        self.assertEqual(T.percentile99(list(range(1, 101))), 99)
        self.assertEqual(T.percentile99([5.0]), 5.0)


class StepOneB(unittest.TestCase):
    def test_b_is_zero_with_fewer_than_200_long_spans(self):
        cal = [rec(span_T=1.0, span_rq=10.0, span_stat=10.0) for _ in range(199)]
        cal += [rec(span_T=0.4, span_rq=99.0, span_stat=99.0) for _ in range(50)]   # short spans do not count
        raw = T.raw_thresholds(cal)
        self.assertEqual((raw["rq"]["b_ms_per_s"], raw["rq"]["long_spans"]), (0.0, 199))

    def test_b_is_twice_the_99th_percentile_of_residual_over_T_with_200_long_spans(self):
        cal = [rec(span_T=2.0, span_rq=2.0 * k, span_stat=1.0) for k in range(1, 201)]   # residual / T = 1..200
        raw = T.raw_thresholds(cal)
        self.assertEqual(raw["rq"]["b_ms_per_s"], 2 * 198)
        self.assertEqual(raw["stat"]["b_ms_per_s"], 2 * 0.5)

    def test_a_span_of_exactly_0_5_s_counts_as_long(self):
        cal = [rec(span_T=0.5, span_rq=1.0) for _ in range(200)]
        self.assertEqual(T.raw_thresholds(cal)["rq"]["long_spans"], 200)


class StepsTwoAndThree(unittest.TestCase):
    def test_a_span_is_twice_the_max_of_residual_minus_b_T_over_all_spans(self):
        cal = [rec(span_T=1.0, span_rq=1.0) for _ in range(200)]          # b_rq = 2 * 1 = 2
        cal.append(rec(span_T=0.2, span_rq=3.0))                          # short: 3 - 2 * 0.2 = 2.6, the max
        raw = T.raw_thresholds(cal)
        self.assertAlmostEqual(raw["rq"]["b_ms_per_s"], 2.0)
        self.assertAlmostEqual(raw["rq"]["a_span_ms"], 2 * 2.6)

    def test_a_gate_is_twice_the_max_gate_residual(self):
        cal = [rec(gate_rq=x) for x in (0.5, 4.25, -1.0)]
        self.assertAlmostEqual(T.raw_thresholds(cal)["rq"]["a_gate_ms"], 8.5)

    def test_a_record_without_a_span_counts_for_the_gate_only(self):
        cal = [rec(gate_rq=1.0, span_rq=1.0), rec(gate_rq=7.0, span=False)]
        raw = T.raw_thresholds(cal)
        self.assertAlmostEqual(raw["rq"]["a_gate_ms"], 14.0)
        self.assertAlmostEqual(raw["rq"]["a_span_ms"], 2.0)


class StepFourStatFloor(unittest.TestCase):
    def test_stat_a_is_at_least_10_ms_and_rq_a_is_not(self):
        raw = T.raw_thresholds([rec(gate_rq=1.0, gate_stat=1.0, span_rq=1.0, span_stat=1.0)])
        self.assertEqual((raw["stat"]["a_gate_ms"], raw["stat"]["a_span_ms"]), (10.0, 10.0))
        self.assertEqual((raw["rq"]["a_gate_ms"], raw["rq"]["a_span_ms"]), (2.0, 2.0))

    def test_a_stat_above_the_floor_is_kept(self):
        raw = T.raw_thresholds([rec(gate_stat=6.0, span_stat=7.5)])
        self.assertEqual((raw["stat"]["a_gate_ms"], raw["stat"]["a_span_ms"]), (12.0, 15.0))


class StepFiveRounding(unittest.TestCase):
    def test_a_and_b_round_up(self):
        th = T.round_up({"rq": {"a_gate_ms": 3.2, "a_span_ms": 3.0, "b_ms_per_s": 1.01},
                         "stat": {"a_gate_ms": 10.0, "a_span_ms": 10.000001, "b_ms_per_s": 0.0}})
        self.assertEqual(th["rq"], {"a_gate_ms": 4, "a_span_ms": 3, "b_ms_per_s": 2})
        self.assertEqual(th["stat"], {"a_gate_ms": 10, "a_span_ms": 11, "b_ms_per_s": 0})

    def test_a_span_uses_b_before_rounding(self):
        cal = [rec(span_T=1.0, span_rq=0.25) for _ in range(200)]          # b_rq = 0.5 before rounding, 1 after
        cal.append(rec(span_T=1.0, span_rq=3.0))
        res = T.evaluate(cal)
        self.assertAlmostEqual(res["raw"]["rq"]["a_span_ms"], 2 * (3.0 - 0.5))
        self.assertEqual((res["thresholds"]["rq"]["a_span_ms"], res["thresholds"]["rq"]["b_ms_per_s"]), (5, 1))


class Limits(unittest.TestCase):
    TH = {"rq": {"a_gate_ms": 4, "a_span_ms": 6, "b_ms_per_s": 2}, "stat": {"a_gate_ms": 10, "a_span_ms": 10, "b_ms_per_s": 0}}

    def test_a_gate_residual_equal_to_its_limit_is_not_over(self):
        self.assertFalse(T.gate_over(self.TH, rec(gate_rq=4.0)))
        self.assertTrue(T.gate_over(self.TH, rec(gate_rq=4.001)))
        self.assertTrue(T.gate_over(self.TH, rec(gate_stat=10.5)))

    def test_a_span_limit_is_a_plus_b_times_T(self):
        self.assertFalse(T.span_over(self.TH, rec(span_T=1.5, span_rq=9.0)))      # 6 + 2 * 1.5 = 9
        self.assertTrue(T.span_over(self.TH, rec(span_T=1.5, span_rq=9.01)))
        self.assertTrue(T.span_over(self.TH, rec(span_T=1.5, span_stat=10.01)))
        self.assertFalse(T.span_over(self.TH, rec(span=False)))


class Validation(unittest.TestCase):
    TH = {"rq": {"a_gate_ms": 4, "a_span_ms": 6, "b_ms_per_s": 0}, "stat": {"a_gate_ms": 10, "a_span_ms": 10, "b_ms_per_s": 0}}

    def arm(self, n, fp, arm="baseline"):
        return [rec(rep=2, arm=arm, gate_rq=5.0 if i < fp else 0.0) for i in range(n)]

    def test_one_false_positive_in_200_is_0_5_percent_and_passes(self):
        self.assertTrue(T.validate(self.TH, self.arm(200, 1))["run_r3/baseline"]["pass"])

    def test_two_in_200_fail(self):
        self.assertFalse(T.validate(self.TH, self.arm(200, 2))["run_r3/baseline"]["pass"])

    def test_one_in_199_is_above_0_5_percent_and_fails(self):
        self.assertFalse(T.validate(self.TH, self.arm(199, 1))["run_r3/baseline"]["pass"])

    def test_a_span_over_its_limit_is_a_false_positive_too(self):
        v = T.validate(self.TH, [rec(rep=2, span_rq=6.5)] + [rec(rep=2)] * 9)
        self.assertEqual(v["run_r3/baseline"]["false_positives"], 1)

    def test_the_rule_fails_if_any_arm_fails(self):
        records = [rec(rep=1)] * 200 + [rec(rep=1, arm="Dump hybrid")] * 200
        records += [rec(rep=2)] * 200 + [rec(rep=2, arm="Dump hybrid", gate_rq=1e6)] + [rec(rep=2, arm="Dump hybrid")] * 199
        res = T.evaluate(records)
        self.assertEqual(res["sample_count_problems"], [])
        self.assertTrue(res["validation"]["run_r3/baseline"]["pass"])
        self.assertTrue(res["validation"]["run_r3/Dump hybrid"]["pass"], "1 in 200 passes")
        records.append(rec(rep=2, arm="Dump hybrid", gate_rq=1e6))
        res = T.evaluate(records)
        self.assertFalse(res["validation"]["run_r3/Dump hybrid"]["pass"])
        self.assertFalse(res["rule_passes"])


class HalvesAndCounts(unittest.TestCase):
    def test_odd_reps_calibrate_and_even_reps_and_the_warmup_validate(self):
        self.assertEqual([rec(rep=r).half for r in (0, 1, 2, 3)], ["validation", "calibration", "validation", "calibration"])

    def test_thresholds_come_from_the_calibration_half_only(self):
        res = T.evaluate([rec(rep=1, gate_rq=1.0), rec(rep=2, gate_rq=50.0)])
        self.assertEqual(res["thresholds"]["rq"]["a_gate_ms"], 2)

    def test_199_gate_windows_or_spans_of_a_runner_configuration_and_setting_are_too_few(self):
        cal = [rec(rep=1)] * 199
        self.assertIn("run_r3 a harness: 199 gate windows and 199 spans in the calibration half", T.sample_counts(cal, [rec(rep=2)] * 200))
        cal = [rec(rep=1)] * 150 + [rec(rep=1, span=False)] * 50
        self.assertIn("run_r3 a harness: 200 gate windows and 150 spans in the calibration half", T.sample_counts(cal, [rec(rep=2)] * 200))
        self.assertEqual(T.sample_counts([rec(rep=1)] * 200, [rec(rep=2)] * 200), [])

    def test_an_arm_needs_200_runs_in_each_half(self):
        p = T.sample_counts([rec(rep=1)] * 200, [rec(rep=2)] * 199)
        self.assertEqual(p, ["arm run_r3/baseline: 199 runs in the validation half"])

    def test_an_arm_in_one_half_only_is_a_problem(self):
        p = T.sample_counts([rec(rep=1)] * 200 + [rec(rep=1, arm="x")] * 200, [rec(rep=2)] * 200)
        self.assertIn("arm run_r3/x: has runs in one half only", p)

    def test_the_rule_does_not_pass_with_too_few_samples(self):
        self.assertFalse(T.evaluate([rec(rep=1)] * 10 + [rec(rep=2)] * 10)["rule_passes"])


GUARD_HEAD = ["window_ms", "res_before_rq_ms", "res_before_stat_ms", "span_ms", "res_during_rq_ms", "res_during_stat_ms"]


class Reading(unittest.TestCase):
    def write(self, path, header, rows):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="") as f:
            w = csv.writer(f, delimiter="\t", lineterminator="\n")
            w.writerow(header)
            w.writerows(rows)

    def done(self, *dirs):
        for d in dirs:
            d.mkdir(parents=True, exist_ok=True)
            (d / "progress.tsv").write_text("2026-12-28T00:00:00Z\tstart\t1 invocations\n2026-12-28T09:00:00Z\tperiod done\t0 void invocations rerun\n")

    def test_a_period_that_did_not_finish_is_refused(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "period1"
            p.mkdir()
            with self.assertRaises(SystemExit):
                T.read([p])
            (p / "progress.tsv").write_text("x\tstart\t2 invocations\nx\tinvocation end\t1\tC1 s01/r3\trc=2\nx\tstopped\tC1 s01/r3 exited 2\n")
            with self.assertRaises(SystemExit):
                T.read([p])
            self.done(p)
            self.assertEqual(T.read([p]), [])

    def test_records_of_every_runner_are_read_with_arm_and_rep(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "period1"
            self.done(p, Path(t) / "period2")
            g = ["100.0", "1.5", "2.5", "1200.0", "3.0", "4.0"]
            self.write(p / "seed01/r3/index.tsv", ["run", "setting", "config", "arm", "rep", "warmup", *GUARD_HEAD],
                       [["x", "sqlite_default", "b14", "Dump hybrid", "0", "1", *g]])
            self.write(p / "seed01/unified/main/work/rec_A_orig_2d/guard_records.tsv", ["tag", "outcome", *GUARD_HEAD],
                       [["A/orig/2d/async_win/rep3", "valid", *g]])
            self.write(p / "seed01/ram/cap_6M/work/rec/guard_records.tsv", ["tag", "outcome", *GUARD_HEAD],
                       [["A/orig/2d/async/rep1", "valid", *g]])
            self.write(p / "seed01/aging/x/guard_records.tsv", ["tag", "outcome", *GUARD_HEAD],
                       [["aging/YD/orig/ck3/layers_92_static/rep4", "valid", *g]])
            self.write(p / "seed01/ycsb/YC/rec/guard_records.tsv", ["tag", "outcome", *GUARD_HEAD],
                       [["YC/orig/baseline/baseline/rep0", "valid", "100.0", "1.5", "2.5", "", "", ""]])
            self.write(Path(t) / "period2/c3/old/seed01/index.tsv", ["run", "setting", "config", "arm", "rep", "warmup", *GUARD_HEAD],
                       [["x", "harness", "a", "baseline", "1", "0", *g]])       # guardrail 4's old runner: never a sample
            self.write(p / "void/1/seed01/r3/index.tsv", ["run", "setting", "config", "arm", "rep", "warmup", *GUARD_HEAD],
                       [["x", "harness", "a", "baseline", "1", "0", *g]])       # a void invocation (LG1-amend2 a)
            self.write(p / "void/2/seed01/unified/main/work/rec/guard_records.tsv", ["tag", "outcome", *GUARD_HEAD],
                       [["A/orig/2d/async/rep5", "valid", *g]])
            got = sorted((r.runner, r.config, r.setting, r.arm, r.rep, r.span is None) for r in T.read([p, Path(t) / "period2"]))
            self.assertEqual(got, [("aging", "-", "-", "layers_92_static", 4, False),
                                   ("run_experiment", "-", "-", "async_win", 3, False),
                                   ("run_experiment", "-", "-", "mem_limit", 1, False),
                                   ("run_r3", "b14", "sqlite_default", "Dump hybrid", 0, False),
                                   ("ycsb", "-", "-", "baseline", 0, True)])
            r = next(r for r in T.read([p]) if r.runner == "run_r3")
            self.assertEqual((r.gate_T_s, r.gate, r.span_T_s, r.span), (0.1, {"rq": 1.5, "stat": 2.5}, 1.2, {"rq": 3.0, "stat": 4.0}))

    def test_a_tag_without_arm_and_rep_stops(self):
        with tempfile.TemporaryDirectory() as t:
            self.done(Path(t))
            self.write(Path(t) / "x/guard_records.tsv", ["tag", *GUARD_HEAD], [["nonsense", "1", "1", "1", "1", "1", "1"]])
            with self.assertRaises(SystemExit):
                T.read([t])

    def test_main_writes_the_result_and_exits_1_when_the_rule_fails(self):
        with tempfile.TemporaryDirectory() as t:
            self.done(Path(t) / "p")
            self.write(Path(t) / "p/r3/index.tsv", ["run", "setting", "config", "arm", "rep", "warmup", *GUARD_HEAD],
                       [["x", "harness", "a", "baseline", str(k % 2), "0", "100", "1", "1", "1000", "1", "1"] for k in range(20)])
            self.assertEqual(T.main([str(Path(t) / "p"), "--out", str(Path(t) / "th.json")]), 1)
            res = json.loads((Path(t) / "th.json").read_text())
            self.assertEqual(res["records"], {"calibration": 10, "validation": 10})
            self.assertFalse(res["rule_passes"])


if __name__ == "__main__":
    unittest.main()
