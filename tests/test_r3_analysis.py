"""scripts/r3_analysis.py on synthetic runs only. No real R3 output is read here or anywhere in the suite.

Each test writes a scripts/run_r3.py output tree (index.tsv, timeline.csv per attempt) whose cum(M)
is chosen so the registered rules give a known answer, with a matching predictions file.

Run: python3 -m unittest tests.test_r3_analysis
"""
import contextlib
import csv
import importlib.util
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "scripts"))
import r3_analysis as R  # noqa: E402
import stats_uncertainty  # noqa: E402

spec = importlib.util.spec_from_file_location("run_r3_for_test", REPO / "scripts/run_r3.py")
run_r3 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_r3)

CFG = {"workloads": ["A"], "seeds": list(range(1, 11)), "reps": 3, "warmup_reps": 1, "timeline_ops": 100,
       "m_grid": [1, 2, 5, 10, 20, 50, 100], "settings": {"harness": []}, "cpu_configs": {"a": {}, "b100": {}},
       "lead_us_grid": [0, 40],
       "arms": [{"name": "baseline"}, {"name": "Skel serial-perpage"}, {"name": "Dump serial-chunked"},
                {"name": "Dump lead", "bg_lead_us": "lead_us_grid"}]}
BASE = lambda seed, m: 1000.0 * m * (1 + 0.01 * seed * seed)    # noqa: E731  baseline cum(M) of an instance, microseconds
T_BASE = lambda m: 1000.0 * m * 1.305                           # noqa: E731  its median over instances 1..10 (the mean is 1.385)


def rho(config, arm, seed, m):
    """The designed cum_arm(M) / cum_baseline(M) - 1 of one instance."""
    if arm == "baseline":
        return 0.0
    if config == "b100":                 # the CI straddles -0.10: undetermined everywhere
        return -0.08 if seed % 2 else -0.13
    if arm == "Skel serial-perpage":     # equivalent everywhere
        return 0.02
    if arm == "Dump serial-chunked":     # higher below M = 10, lower from M = 10
        return 0.5 if m < 10 else -0.3
    if arm == "Dump lead L=0us":         # lower at 5, undetermined at 10, lower from 20
        if m == 10:
            return -0.3 if seed % 2 else 0.3
        return 0.5 if m < 5 else -0.3
    return -0.5 if seed == 1 else -0.3   # Dump lead L=40us: lower everywhere; mean -0.32, median -0.3


class Tree:
    """A repository root with a manifest, the config, predictions and one output directory per seed."""

    def __init__(self, tmp, cfg=CFG):
        self.root, self.cfg = Path(tmp), cfg
        self.res = self.root / "results/final-x/view/r3"
        (self.root / "config").mkdir(parents=True)
        (self.root / "config/r3_dispatch.json").write_text(json.dumps(cfg))
        (self.root / "results").mkdir(exist_ok=True)
        (self.root / "results/manifest.json").write_text(json.dumps({"r3": {"dir": "results/final-x/view/r3", "build_sha": "unknown"}}))
        self.rows = {s: [] for s in cfg["seeds"]}
        self.predictions = []

    def attempt(self, config, arm, seed, rep, cum, attempt=1, valid=1, reasons="", rc=0, lead=""):
        r = dict(w="A", seed=seed, setting="harness", config=config, arm={"name": arm}, rep=rep)
        rid = run_r3.run_id(r)
        d = self.res / f"seed{seed:02d}" / "runs" / rid / f"attempt-{attempt}"
        d.mkdir(parents=True, exist_ok=True)
        if cum is not None:
            (d / "timeline.csv").write_text("op_no,t_end_ns\n" + "".join(f"{m},{round(cum(m) * 1000)}\n" for m in range(1, 101)))
        row = dict.fromkeys(run_r3.INDEX_HEADER.strip().split("\t"), "")
        row.update(run=rid, attempt=attempt, rc=rc, w="A", seed=seed, setting="harness", config=config, arm=arm, rep=rep,
                   warmup=int(rep < self.cfg["warmup_reps"]), valid=valid, void_reasons=reasons, lead_actual_us=lead)
        self.rows[seed].append(row)

    def fill(self, skip=()):
        for config in self.cfg["cpu_configs"]:
            for arm in R.expand_arms(self.cfg):
                for seed in self.cfg["seeds"]:
                    for rep in range(self.cfg["warmup_reps"] + self.cfg["reps"]):
                        if (config, arm, seed, rep) in skip:
                            continue
                        jitter = 10.0 if rep == 0 else 1 + 0.001 * (rep - 2)      # the warmup is far off; reps 1..3 centre on 1
                        if (config, arm, rep) == ("a", "Dump serial-chunked", 3):
                            jitter = 1.3                                           # the rep median is still 1, the rep mean is not
                        self.attempt(config, arm, seed, rep, lambda m: BASE(seed, m) * (1 + rho(config, arm, seed, m)) * jitter,
                                     lead="40.0" if arm.endswith("L=40us") else "")
        return self

    def predict(self, config, arm, m, point=None, interval=None):
        self.predictions.append({"platform": "workstation", "setting": "harness", "cpu_config": config, "workload": "A",
                                 "plan": {"name": arm.replace(" lead L=", " lead@")}, "M": m, "dT_point": point, "dT_interval": interval})

    def write(self):
        for seed, rows in self.rows.items():
            d = self.res / f"seed{seed:02d}"
            d.mkdir(parents=True, exist_ok=True)
            (d / "r3_dispatch.json").write_text(json.dumps(self.cfg))
            with open(d / "index.tsv", "w", newline="") as f:
                f.write(run_r3.INDEX_HEADER)
                csv.DictWriter(f, fieldnames=run_r3.INDEX_HEADER.strip().split("\t"), delimiter="\t", lineterminator="\n").writerows(rows)
        (self.root / "predictions").mkdir(exist_ok=True)
        (self.root / "predictions/heldout.json").write_text(json.dumps({"records": self.predictions + [
            {"platform": "lambda", "setting": "harness", "cpu_config": "a", "workload": "A", "plan": {"name": "Dump serial-chunked"},
             "M": 1, "dT_point": 1e9, "dT_interval": None}]}))
        return self

    def run(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = R.main(self.root, self.root / "r3_macros.tex")
        return rc, buf.getvalue()

    def table(self, name):
        with open(self.res / "analysis" / name, newline="") as f:
            return list(csv.DictReader(f, delimiter="\t"))

    def verdicts(self, config="a", ref="baseline"):
        return {(r["arm"], int(r["M"])): r for r in self.table("verdicts.tsv") if r["cpu_config"] == config and r["ref"] == ref}

    def macros(self):
        return dict(re.findall(r"\\newcommand\{\\(\w+)\}\{(.*)\}", (self.root / "r3_macros.tex").read_text()))


class Case(unittest.TestCase):
    def tree(self, **kw):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Tree(tmp.name, **kw)


class Verdicts(Case):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        t = cls.t = Tree(cls.tmp.name).fill()
        t.predict("a", "Dump serial-chunked", 1, point=-0.5 * T_BASE(1))              # R_pred +0.5: higher, as measured
        t.predict("a", "Dump serial-chunked", 10, point=0.0)                          # equivalent; measured lower
        t.predict("a", "Dump lead L=0us", 20, interval=[0.2 * T_BASE(20), 0.4 * T_BASE(20)])    # both ends lower
        t.predict("a", "Dump lead L=0us", 5, interval=[-0.5 * T_BASE(5), 0.5 * T_BASE(5)])      # ends in two classes
        t.predict("a", "Dump lead L=0us", 10, point=0.3 * T_BASE(10))                 # lower; measured undetermined
        t.predict("a", "Skel serial-perpage", 1, point=-0.02 * T_BASE(1))
        t.predict("a", "Dump lead L=40us", 100, point=0.10 * T_BASE(100))             # exactly on the margin
        t.write()
        cls.rc, cls.out = t.run()

    def test_each_rule_of_the_verdict(self):
        v = self.t.verdicts()
        self.assertEqual(self.rc, 0)
        self.assertEqual({m: v[("Skel serial-perpage", m)]["verdict"] for m in CFG["m_grid"]}, dict.fromkeys(CFG["m_grid"], "equivalent"))
        self.assertEqual([v[("Dump serial-chunked", m)]["verdict"] for m in CFG["m_grid"]], ["higher"] * 3 + ["lower"] * 4)
        self.assertEqual([v[("Dump lead L=0us", m)]["verdict"] for m in CFG["m_grid"]],
                         ["higher", "higher", "lower", "undetermined", "lower", "lower", "lower"])
        b = self.t.verdicts("b100")
        self.assertEqual({r["verdict"] for r in b.values()}, {"undetermined"}, "a CI across -0.10 is neither lower nor equivalent")
        r = b[("Dump serial-chunked", 5)]
        self.assertLess(float(r["ci_low"]), -0.10)
        self.assertGreater(float(r["ci_high"]), -0.10)

    def test_r_is_the_mean_over_instances_of_the_ratio_of_rep_medians(self):
        v = self.t.verdicts()
        r = v[("Dump serial-chunked", 2)]
        self.assertEqual(r["n_instances"], "10")
        self.assertAlmostEqual(float(r["R_mean"]), 0.5, places=5)
        self.assertAlmostEqual(float(r["ci_low"]), 0.5, places=5)
        self.assertAlmostEqual(float(r["ci_high"]), 0.5, places=5)
        self.assertAlmostEqual(float(v[("Dump lead L=0us", 10)]["R_mean"]), 0.0, places=5)
        self.assertAlmostEqual(float(v[("Dump lead L=40us", 20)]["R_mean"]), -0.32, places=5)
        skel = self.t.verdicts(ref="Skel serial-perpage")
        self.assertAlmostEqual(float(skel[("Dump serial-chunked", 50)]["R_mean"]), 0.7 / 1.02 - 1, places=5)
        self.assertNotIn(("Skel serial-perpage", 1), skel)
        self.assertNotIn(("baseline", 1), v)

    def test_swap_points(self):
        s = {(r["cpu_config"], r["arm"], r["ref"]): r["M_star"] for r in self.t.table("swap_points.tsv")}
        self.assertEqual(s[("a", "Dump serial-chunked", "baseline")], "10")
        self.assertEqual(s[("a", "Dump lead L=0us", "baseline")], "20", "lower at 5 does not count: 10 is not lower")
        self.assertEqual(s[("a", "Dump lead L=40us", "baseline")], "1")
        self.assertEqual(s[("a", "Skel serial-perpage", "baseline")], ">100")
        self.assertEqual(s[("a", "Dump serial-chunked", "Skel serial-perpage")], "10")
        self.assertEqual(s[("b100", "Dump lead L=40us", "baseline")], ">100")

    def test_predictions_are_converted_and_compared(self):
        v = self.t.verdicts()
        got = lambda arm, m: (v[(arm, m)]["predicted"], v[(arm, m)]["agreement"])  # noqa: E731
        self.assertEqual(got("Dump serial-chunked", 1), ("higher", "match"))
        self.assertAlmostEqual(float(v[("Dump serial-chunked", 1)]["R_pred_low"]), 0.5, places=5)
        self.assertEqual(got("Dump serial-chunked", 10), ("equivalent", "mismatch"))
        self.assertEqual(got("Dump lead L=0us", 20), ("lower", "match"))
        self.assertAlmostEqual(float(v[("Dump lead L=0us", 20)]["R_pred_low"]), -0.4, places=5)
        self.assertAlmostEqual(float(v[("Dump lead L=0us", 20)]["R_pred_high"]), -0.2, places=5)
        self.assertEqual(got("Dump lead L=0us", 5), ("undetermined (model)", "undetermined (model)"))
        self.assertEqual(got("Dump lead L=0us", 10), ("lower", "undetermined"))
        self.assertEqual(got("Dump lead L=40us", 100), ("undetermined (model)", "undetermined (model)"))
        self.assertEqual(got("Dump serial-chunked", 2), ("no prediction", "no prediction"))
        self.assertEqual({r["agreement"] for r in self.t.verdicts("b100").values()}, {"no prediction"})

    def test_a_prediction_against_skel_uses_both_dts_and_skels_measured_time(self):
        r = self.t.verdicts(ref="Skel serial-perpage")[("Dump serial-chunked", 1)]
        self.assertAlmostEqual(float(r["R_pred_low"]), (-0.02 + 0.5) / 1.02, places=5)
        self.assertEqual((r["predicted"], r["verdict"], r["agreement"]), ("higher", "higher", "match"))
        self.assertEqual(self.t.verdicts(ref="Skel serial-perpage")[("Dump serial-chunked", 10)]["predicted"], "no prediction",
                         "no dT of Skel at M = 10")

    def test_curves_cover_every_m(self):
        c = [r for r in self.t.table("curves.tsv") if (r["cpu_config"], r["arm"], r["ref"]) == ("a", "Dump serial-chunked", "baseline")]
        self.assertEqual([int(r["M"]) for r in c], list(range(1, 101)))
        self.assertAlmostEqual(float(c[8]["R_mean"]), 0.5, places=5)
        self.assertAlmostEqual(float(c[9]["R_mean"]), -0.3, places=5)

    def test_macros(self):
        m = self.t.macros()
        self.assertEqual(m["RThreeSwapHarnessAZipfDumpChunkedVsBaseline"], "10")
        self.assertEqual(m["RThreeSwapHarnessAZipfDumpLeadZeroVsBaseline"], "20")
        self.assertEqual(m["RThreeSwapHarnessAZipfSkelPerPageVsBaseline"], "$>$100")
        self.assertEqual(m["RThreeSwapHarnessBHundredZipfDumpLeadFortyVsSkel"], "$>$100")
        self.assertEqual((m["RThreeRuns"], m["RThreeVoidRuns"], m["RThreeVoidPct"]), ("300", "0", "0.0"))
        self.assertEqual((m["RThreePredMatch"], m["RThreePredMismatch"], m["RThreePredUndetermined"], m["RThreePredModelUndetermined"]),
                         ("4", "1", "1", "2"))      # the fourth match is Skel at M = 1: predicted and measured equivalent
        n = sum(int(m[f"RThreeVerdict{k}"]) for k in ("Lower", "Higher", "Equivalent", "Undetermined", "NoVerdict"))
        self.assertEqual(n, len(self.t.table("verdicts.tsv")))
        self.assertEqual(n, 2 * (4 + 3) * 7)


class Validity(Case):
    def test_void_runs_warmups_and_superseded_attempts_are_not_read(self):
        skip = {("a", "Skel serial-perpage", 3, 2), ("a", "Dump lead L=40us", 4, 1)} | {("a", "Dump lead L=0us", 6, rep) for rep in (1, 2, 3)}
        t = self.tree().fill(skip)
        wild = lambda m: 1e9          # noqa: E731
        t.attempt("a", "Skel serial-perpage", 3, 2, wild, valid=0, reasons="cold,oracle")
        t.attempt("a", "Dump lead L=40us", 4, 1, wild, attempt=1, valid=0, reasons="load_during")
        t.attempt("a", "Dump lead L=40us", 4, 1, lambda m: BASE(4, m) * 0.7 * 0.999, attempt=2, lead="41.5")
        for rep in (1, 2):
            t.attempt("a", "Dump lead L=0us", 6, rep, wild, valid=0, reasons="lead")
        t.attempt("a", "Dump lead L=0us", 6, 3, None, rc=1, valid=0, reasons="rc")
        t.write()
        self.assertEqual(t.run()[0], 0)
        v = t.verdicts()
        self.assertAlmostEqual(float(v[("Skel serial-perpage", 20)]["R_mean"]), 0.02, places=5)
        self.assertAlmostEqual(float(v[("Dump lead L=40us", 20)]["R_mean"]), -0.32, places=5)
        self.assertEqual(v[("Dump lead L=0us", 20)]["n_instances"], "9", "instance 6 has no valid rep of the arm")
        self.assertEqual(v[("Dump lead L=0us", 20)]["verdict"], "lower")
        voids = {(r["cpu_config"], r["arm"]): r for r in t.table("void_rates.tsv")}
        self.assertEqual((voids[("a", "Skel serial-perpage")]["runs"], voids[("a", "Skel serial-perpage")]["void"],
                          voids[("a", "Skel serial-perpage")]["void_reasons"]), ("30", "1", "cold=1;oracle=1"))
        self.assertEqual(voids[("a", "Dump lead L=40us")]["void"], "0", "the load void was retried and the retry is valid")
        self.assertEqual(voids[("a", "Dump lead L=0us")]["void_reasons"], "lead=2;rc=1")
        self.assertAlmostEqual(float(voids[("a", "Dump lead L=40us")]["lead_actual_us_median"]), 40.0)
        self.assertEqual((t.macros()["RThreeRuns"], t.macros()["RThreeVoidRuns"], t.macros()["RThreeVoidPct"]), ("300", "4", "1.3"))

    def test_a_pair_is_judged_only_with_eight_instances(self):
        seven, eight = {1, 2, 3}, {1, 2}
        skip = ({("a", "Dump lead L=40us", s, rep) for s in seven for rep in (1, 2, 3)}
                | {("a", "Dump serial-chunked", s, rep) for s in eight for rep in (1, 2, 3)})
        t = self.tree().fill(skip)
        for config, arm, seed, rep in skip:
            t.attempt(config, arm, seed, rep, lambda m: 1e9, valid=0, reasons="lead")
        t.write()
        self.assertEqual(t.run()[0], 0)
        v = t.verdicts()
        r = v[("Dump lead L=40us", 20)]
        self.assertEqual((r["n_instances"], r["verdict"], r["ci_low"]), ("7", "no verdict", ""))
        self.assertAlmostEqual(float(r["R_mean"]), -0.3, places=5)
        self.assertEqual((v[("Dump serial-chunked", 20)]["n_instances"], v[("Dump serial-chunked", 20)]["verdict"]), ("8", "lower"))
        s = {(x["cpu_config"], x["arm"], x["ref"]): x["M_star"] for x in t.table("swap_points.tsv")}
        self.assertEqual(s[("a", "Dump lead L=40us", "baseline")], ">100")

    def stops(self, t, text):
        with self.assertRaises(SystemExit) as e:
            t.run()
        self.assertIn(text, str(e.exception))
        self.assertFalse((t.res / "analysis").exists())
        self.assertFalse((t.root / "r3_macros.tex").exists())

    def test_a_scheduled_run_without_a_completed_attempt_stops_the_analysis(self):
        self.stops(self.tree().fill({("b100", "baseline", 9, 2)}).write(), "1 scheduled run(s) have no completed attempt")

    def test_runs_made_with_another_configuration_stop_the_analysis(self):
        t = self.tree().fill().write()
        (t.res / "seed05/r3_dispatch.json").write_text(json.dumps(dict(CFG, reps=4)))
        self.stops(t, "is not config/r3_dispatch.json")

    def test_missing_predictions_stop_the_analysis(self):
        t = self.tree().fill().write()
        (t.root / "predictions/heldout.json").unlink()
        self.stops(t, "predictions/heldout.json is missing")

    def test_a_valid_run_with_a_short_timeline_stops_the_analysis(self):
        t = self.tree().fill({("a", "baseline", 1, 1)})
        t.attempt("a", "baseline", 1, 1, None)
        d = t.res / "seed01/runs" / run_r3.run_id(dict(w="A", seed=1, setting="harness", config="a", arm={"name": "baseline"}, rep=1)) / "attempt-1"
        (d / "timeline.csv").write_text("op_no,t_end_ns\n1,5\n")
        self.stops(t.write(), "fewer than 100")

    def test_without_a_manifest_entry_nothing_is_read_or_written(self):
        t = self.tree()
        (t.root / "results/manifest.json").write_text("{}")
        rc, out = t.run()
        self.assertEqual(rc, 0)
        self.assertIn("no `r3` entry", out)
        self.assertEqual(sorted(p.name for p in t.root.rglob("*") if p.is_file()), ["manifest.json", "r3_dispatch.json"])


class Rules(unittest.TestCase):
    def test_the_verdict_boundaries_are_strict(self):
        self.assertEqual(R.verdict(-0.5, -0.11), "lower")
        self.assertEqual(R.verdict(-0.5, -0.10), "undetermined")
        self.assertEqual(R.verdict(0.11, 0.5), "higher")
        self.assertEqual(R.verdict(0.10, 0.5), "undetermined")
        self.assertEqual(R.verdict(-0.09, 0.09), "equivalent")
        self.assertEqual(R.verdict(-0.10, 0.09), "undetermined")
        self.assertEqual(R.verdict(-0.09, 0.10), "undetermined")
        self.assertEqual(R.verdict(-0.2, 0.2), "undetermined")

    def test_the_bootstrap_is_the_repositorys(self):
        for values in ([i ** 0.5 for i in range(2, 12)], [0.1, -0.2, 0.3, 0.05, -0.4, 0.2, 0.0, 0.15, -0.1, 0.25], [1.0, 2.0, 4.0]):
            self.assertEqual(R.bootstrap_ci(values), stats_uncertainty.bootstrap_ci(values))
        self.assertEqual((R.BOOT_N, R.ALPHA), (10000, 0.05))

    def test_the_real_grid_has_a_macro_name_for_every_cell(self):
        cfg = json.loads((REPO / "config/r3_dispatch.json").read_text())
        arms = R.expand_arms(cfg)
        self.assertEqual(len(arms), 16)
        self.assertEqual(len(set(arms.values())), 16)
        self.assertEqual(set(cfg["settings"]), set(R.SETTING_NAME))
        self.assertEqual(set(cfg["cpu_configs"]), set(R.CONFIG_NAME))
        self.assertEqual(set(cfg["workloads"]), set(R.WORKLOAD_NAME))
        self.assertTrue(all(re.fullmatch(r"[A-Za-z]+", n) for n in arms.values()))
        self.assertEqual(set(arms), {a["name"] for a in run_r3.expand_arms(cfg)})

    def test_no_real_r3_output_is_in_the_manifest(self):
        import results_manifest
        self.assertNotIn("r3", results_manifest.load(REPO), "R3's data exists now: this generator has only ever run on synthetic data")


if __name__ == "__main__":
    unittest.main()
