"""deployment/lambda/r2/driver.py schedule and build_gate.py. No AWS call: the schedule is checked
against the real handler's parse_point and a bundle built by make_bundle.py, and the gate runs on
throwaway git repositories.
Run: python3 -m unittest tests.test_r2_driver"""
import collections
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
R2 = ROOT / "deployment/lambda/r2"
sys.path.insert(0, str(R2))
import build_gate  # noqa: E402
import driver  # noqa: E402

GRID = json.loads((R2 / "lead_grid.json").read_text())
FUNCS = driver.functions(["package", "tmp"], "dontneed")


def plan_points(sched):
    return [e["point"] for e in sched["points"]]


class Schedule(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sched = driver.schedule(1, 3, "r2", FUNCS, GRID)
        d = tempfile.TemporaryDirectory()
        cls.tmp = d
        h = Path(d.name)
        subprocess.run(["gcc", "-O2", "-shared", "-fPIC", "-o", str(h / "libr2deliver.so"), str(R2 / "deliver.c")], check=True)
        for f in (R2 / "handler.py", *(ROOT / "deployment/openwhisk/action" / n for n in ("sqlite_bridge.py", "oracle.py", "residency.py"))):
            (h / f.name).write_text(f.read_text())
        subprocess.run([sys.executable, "-I", str(R2 / "make_bundle.py"), str(h / "bundle.json")], check=True, capture_output=True)
        cls.h = h

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_every_point_is_one_the_handler_accepts(self):
        script = ("import json, sys, os\nsys.path.insert(0, os.getcwd())\nimport handler\n"
                  "b = json.load(open('bundle.json'))\npts = json.load(sys.stdin)\nbad = []\n"
                  "for p in pts:\n    try: handler.parse_point(json.dumps(p), b)\n"
                  "    except ValueError as e: bad.append(str(e))\nprint(json.dumps(bad[:5]))\nprint(len(pts) - len(bad))")
        r = subprocess.run([sys.executable, "-c", script], cwd=self.h, input=json.dumps(plan_points(self.sched)),
                           capture_output=True, text=True, check=True)
        bad, ok = r.stdout.splitlines()
        self.assertEqual((json.loads(bad), int(ok)), ([], 27000))

    def test_the_point_count_is_rule_bs(self):
        n_lead = sum(len(v) for v in GRID["L_ms"].values())
        self.assertEqual(n_lead, 153)
        per_pair_layer = 2 * 10 * 3      # pragmas x seeds x reps
        self.assertEqual(len(self.sched["points"]), 2 * per_pair_layer * (len(FUNCS) * 3 * len(driver.ARMS) + n_lead))
        self.assertEqual(len({p["point_id"] for p in plan_points(self.sched)}), 27000)

    def test_pairs_are_adjacent_and_half_the_seeds_run_the_baseline_first(self):
        pts = self.sched["points"]
        strata = collections.defaultdict(list)
        for i in range(0, len(pts), 2):
            a, b = pts[i], pts[i + 1]
            self.assertEqual(a["pair_id"], b["pair_id"])
            self.assertEqual((a["position"], b["position"]), (1, 2))
            self.assertEqual(sorted([a["point"]["label"] == "baseline", b["point"]["label"] == "baseline"]), [False, True])
            self.assertEqual({k: v for k, v in a["point"].items() if k not in ("point_id", "label", "plan")},
                             {k: v for k, v in b["point"].items() if k not in ("point_id", "label", "plan")})
            fn, w, s, arm, prag, rep = a["pair_id"].split("|")
            strata[(fn, w, arm, prag, rep)].append(a["point"]["label"] == "baseline")
        self.assertTrue(all(len(v) == 10 and sum(v) == 5 for v in strata.values()))

    def test_baseline_has_no_hints_and_every_point_runs_m_100_with_32_page_chunks(self):
        for p in plan_points(self.sched):
            self.assertEqual((p["dispatch"], p["m"], p["plan"]["chunk_pages"]), ("plan", 100, 32))
            if p["label"] == "baseline":
                self.assertEqual(p["plan"], driver.NO_PLAN)

    def test_the_non_lead_arms_are_4s_predicted_plans(self):
        recs = json.loads((ROOT / "predictions/heldout.json").read_text())["records"]
        predicted = {r["plan"]["name"]: r["plan"] for r in recs if r["platform"] == "lambda" and "lead@" not in r["plan"]["name"]}
        ours = {}
        for p in plan_points(self.sched):
            if p["label"] != "baseline" and "lead@" not in p["label"]:
                ours[p["label"]] = p["plan"]
        self.assertEqual(set(ours), set(predicted))
        for name, pl in ours.items():
            want = predicted[name]
            self.assertEqual({k: pl[k] for k in ("fg", "fg_hint", "bg", "bg_hint")}, {k: want[k] for k in ("fg", "fg_hint", "bg", "bg_hint")}, name)
            self.assertEqual(pl["bg_lead_us"], 0, name)
        self.assertEqual(ours["Dump hybrid"]["bg_start"], "request")

    def test_lead_arms_take_every_l_of_the_grid_for_their_storage_memory_and_workload(self):
        seen = collections.defaultdict(set)
        for e in self.sched["points"]:
            p = e["point"]
            if "lead@" not in p["label"]:
                continue
            fn = e["function"]
            storage = "squashfs" if "-package-" in fn else "tmp"
            key = f"{storage}/m{fn.rsplit('-m', 1)[1]}/{p['workload']}/{p['plan']['bg']}"
            L = float(p["label"].split("@")[1][:-2])
            seen[key].add(L)
            self.assertEqual(p["plan"]["bg_lead_us"], round(L * 1000))
            self.assertEqual(p["plan"]["bg_start"], "init" if L > 0 else "request")
            self.assertEqual((p["plan"]["fg"], p["plan"]["bg_hint"]), (None, "chunked"))
        self.assertEqual({k: sorted(v) for k, v in seen.items()}, GRID["L_ms"])

    def test_pairs_are_interleaved_across_functions_workloads_and_arms(self):
        keys = [tuple(e["pair_id"].split("|")[i] for i in (0, 1, 3)) for e in self.sched["points"][::2]]
        same = sum(a == b for a, b in zip(keys, keys[1:]))
        self.assertLess(same / len(keys), 0.05)

    def test_the_schedule_is_fixed_by_its_seed(self):
        self.assertEqual(driver.schedule(1, 3, "r2", FUNCS, GRID), self.sched)
        other = driver.schedule(2, 3, "r2", FUNCS, GRID)
        self.assertNotEqual([e["point"]["point_id"] for e in other["points"]], [e["point"]["point_id"] for e in self.sched["points"]])
        self.assertEqual(sorted(e["point"]["point_id"] for e in other["points"]), sorted(e["point"]["point_id"] for e in self.sched["points"]))

    def test_the_grid_file_is_what_the_design_script_writes(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run([sys.executable, "-I", str(ROOT / "prereg/design/r2_lead_grid.py"), "17927e6", "--json", f"{d}/g.json"],
                           check=True, capture_output=True)
            self.assertEqual(Path(f"{d}/g.json").read_text(), (R2 / "lead_grid.json").read_text())


class BuildGate(unittest.TestCase):
    SHA = None

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.git("init", "-q")
        self.write("deployment/lambda/r2/handler.py", "h1")
        self.write("deployment/openwhisk/action/oracle.py", "o1")
        self.write("predictions/heldout.json", json.dumps({"records": [{"platform": "lambda"}]}))
        self.commit()
        self.pin = self.git("rev-parse", "HEAD").strip()

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                              capture_output=True, text=True, check=True).stdout

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")

    def register(self, text=None):
        self.write("prereg/R2a.md", text if text is not None else f"# R2a\nR2_HANDLER_COMMIT={self.pin}\n")
        self.commit()

    def refusal(self):
        with self.assertRaises(SystemExit) as cm:
            build_gate.pinned_commit(self.root)
        return str(cm.exception)

    def test_a_registered_prereg_naming_the_handler_commit_passes(self):
        self.register()
        self.assertEqual(build_gate.pinned_commit(self.root), self.pin)

    def test_no_registered_prereg_is_refused(self):
        self.assertIn("no prereg/R2", self.refusal())

    def test_a_prereg_still_marked_unregistered_is_refused(self):
        self.register(f"草稿，未登記\nR2_HANDLER_COMMIT={self.pin}\n")
        self.assertIn("未登記", self.refusal())

    def test_no_pin_or_two_pins_is_refused(self):
        self.register("# R2a\n")
        self.assertIn("0 handler commits", self.refusal())
        self.write("prereg/R2b.md", f"R2_HANDLER_COMMIT={'a' * 40}\n")
        self.write("prereg/R2a.md", f"R2_HANDLER_COMMIT={self.pin}\n")
        self.commit()
        self.assertIn("2 handler commits", self.refusal())

    def test_a_handler_changed_after_the_pin_is_refused(self):
        self.register()
        self.write("deployment/lambda/r2/handler.py", "h2")
        self.commit()
        self.assertIn("differ from the pinned commit", self.refusal())
        self.write("deployment/lambda/r2/handler.py", "h1")
        self.commit()
        self.assertEqual(build_gate.pinned_commit(self.root), self.pin)

    def test_an_uncommitted_change_is_refused(self):
        self.register()
        self.write("deployment/openwhisk/action/oracle.py", "o2")
        self.assertIn("differ from HEAD", self.refusal())

    def test_predictions_without_lambda_are_refused(self):
        self.write("predictions/heldout.json", json.dumps({"records": [{"platform": "workstation"}]}))
        self.register()
        self.assertIn("no Lambda prediction", self.refusal())

    def test_no_prediction_file_is_refused(self):
        self.git("rm", "-q", "predictions/heldout.json")
        self.register()
        self.assertIn("no predictions/heldout.json", self.refusal())


if __name__ == "__main__":
    unittest.main()
