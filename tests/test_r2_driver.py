"""deployment/lambda/r2/driver.py schedule and build_gate.py. No AWS call: the schedule is checked
against the real handler's parse_point and a bundle built by make_bundle.py, and the gate runs on
throwaway git repositories.
Run: python3 -m unittest tests.test_r2_driver"""
import base64
import collections
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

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


class Registered(unittest.TestCase):
    """driver.py schedules only the registered design, and run refuses any other schedule before AWS."""

    def test_the_registered_schedule_is_the_seeded_design_with_the_grid_files_hash(self):
        r = driver.REGISTERED
        self.assertEqual((r["seed"], r["reps"], r["prefix"], r["storages"], r["tmp_cold"]), (20261221, 3, "r2", ("package", "tmp"), "dontneed"))
        sched = driver.registered_schedule()
        want = driver.schedule(20261221, 3, "r2", FUNCS, GRID)
        self.assertEqual(sched.pop("lead_grid_sha256"), hashlib.sha256((R2 / "lead_grid.json").read_bytes()).hexdigest())
        self.assertEqual(sched, want)

    def test_the_schedule_command_writes_the_registered_schedule(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run([sys.executable, "-I", str(R2 / "driver.py"), "schedule", f"{d}/s.json"], check=True, capture_output=True)
            self.assertEqual(json.loads(Path(f"{d}/s.json").read_text()), driver.registered_schedule())

    def fake_aws(self, calls):
        cfg = types.ModuleType("botocore.config")
        cfg.Config = lambda **kw: kw
        boto3 = types.ModuleType("boto3")
        report = base64.b64encode(b"REPORT RequestId: x\tDuration: 1.0 ms\tInit Duration: 2.0 ms").decode()

        class Lam:
            def get_function_configuration(self, FunctionName):
                calls.append(("config", FunctionName))
                return {"CodeSha256": "Z"}

            def update_function_configuration(self, **kw):
                pass

            def get_waiter(self, name):
                return types.SimpleNamespace(wait=lambda **kw: None)

            def invoke(self, **kw):
                calls.append(("invoke",))
                if len([c for c in calls if c[0] == "invoke"]) > 4:
                    raise KeyboardInterrupt
                return {"Payload": io.BytesIO(b'{"measured_valid": true}'), "StatusCode": 200,
                        "ResponseMetadata": {"RetryAttempts": 0}, "LogResult": report}
        boto3.client = lambda *a, **kw: Lam()
        botocore = types.ModuleType("botocore")
        return {"boto3": boto3, "botocore": botocore, "botocore.config": cfg}

    def run_with(self, sched):
        calls = []
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(sys.modules, self.fake_aws(calls)):
            Path(f"{d}/s.json").write_text(json.dumps(sched))
            try:
                driver.run(f"{d}/s.json", f"{d}/out.jsonl", "B", "Z")
            except KeyboardInterrupt:
                pass
            rows = [json.loads(l) for l in Path(f"{d}/out.jsonl").read_text().splitlines()] if Path(f"{d}/out.jsonl").exists() else []
        return calls, rows

    def test_run_takes_the_registered_schedule_and_rows_carry_their_start_time(self):
        calls, rows = self.run_with(driver.registered_schedule())
        self.assertEqual(len([c for c in calls if c[0] == "config"]), 4)
        self.assertEqual(len(rows), 4)
        for row in rows:
            self.assertTrue(row["valid"])
            self.assertRegex(row["utc_start"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_run_refuses_any_other_schedule_before_any_aws_call(self):
        reg = driver.registered_schedule()
        other_grid = json.loads(json.dumps(GRID))
        other_grid["L_ms"]["squashfs/m128/A/Dump"] = [0.0, 1.0]
        variants = {
            "another grid, same source string": dict(driver.schedule(20261221, 3, "r2", FUNCS, other_grid), lead_grid_sha256=reg["lead_grid_sha256"]),
            "another seed": dict(driver.schedule(7, 3, "r2", FUNCS, GRID), lead_grid_sha256=reg["lead_grid_sha256"]),
            "a storage twice": dict(driver.schedule(20261221, 3, "r2", driver.functions(["package", "package"], "dontneed"), GRID),
                                    lead_grid_sha256=reg["lead_grid_sha256"]),
            "a point dropped": dict(reg, points=reg["points"][:-1]),
        }
        for name, sched in variants.items():
            calls = []
            with tempfile.TemporaryDirectory() as d, mock.patch.dict(sys.modules, self.fake_aws(calls)):
                Path(f"{d}/s.json").write_text(json.dumps(sched))
                with self.assertRaises(SystemExit, msg=name) as cm:
                    driver.run(f"{d}/s.json", f"{d}/out.jsonl", "B", "Z")
                self.assertIn("not the registered schedule", str(cm.exception), name)
                self.assertFalse(Path(f"{d}/out.jsonl").exists(), name)
            self.assertEqual(calls, [], name)


LFS_POINTER = "version https://git-lfs.github.com/spec/v1\noid sha256:{}\nsize {}\n"


class BuildGate(unittest.TestCase):
    """build_gate.py on a throwaway repository: commit 1 holds #4's predictions, commit 2 the
    handler (the pin) with lead_grid.json derived from commit 1, then the registration."""
    DB_BYTES = b"the database"

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.git("init", "-q")
        self.write("predictions/heldout.json", json.dumps({"records": [{"platform": "lambda", "dT": 1}]}))
        self.commit()
        pred_rev = self.git("rev-parse", "HEAD").strip()
        for path in build_gate.SOURCE_FILES:
            self.write(path, f"pinned {path}\n")
        self.write(f"{build_gate.R2}/lead_grid.json", json.dumps({"source": f"{pred_rev}:predictions/summary.txt"}))
        self.write("workloads/w.txt", "read 1\n")
        self.write(build_gate.DB, LFS_POINTER.format(hashlib.sha256(self.DB_BYTES).hexdigest(), len(self.DB_BYTES)))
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

    def register(self, text=None, name="prereg/R2a.md"):
        self.write(name, text if text is not None else f"# R2a\nR2_HANDLER_COMMIT={self.pin}\n")
        self.commit()

    def refusal(self):
        with self.assertRaises(SystemExit) as cm:
            build_gate.pinned_commit(self.root)
        return str(cm.exception)

    def stage(self, **override):
        st = self.root / "stage"
        st.mkdir(exist_ok=True)
        for name, path in build_gate.STAGED_CODE.items():
            (st / name).write_text(override.get(name, f"pinned {path}\n"))
        (st / "test.db").write_bytes(override.get("test.db", self.DB_BYTES))
        src = override.get("workloads/w.txt", "read 1\n")
        (st / "bundle.json").write_text(json.dumps({
            "db": {"sha256": hashlib.sha256(override.get("db_sha_of", self.DB_BYTES)).hexdigest()},
            "sources": {"workloads/w.txt": hashlib.sha256(src.encode()).hexdigest()}}))
        return st

    def stage_refusal(self, st):
        with self.assertRaises(SystemExit) as cm:
            build_gate.check_stage(self.root, st, self.pin)
        return str(cm.exception)

    def test_a_registered_prereg_naming_the_handler_commit_passes(self):
        self.register()
        self.assertEqual(build_gate.pinned_commit(self.root), self.pin)
        build_gate.check_stage(self.root, self.stage(), self.pin)

    def test_no_registered_prereg_is_refused(self):
        self.assertIn("no prereg/R2", self.refusal())

    def test_a_prereg_still_marked_unregistered_is_refused(self):
        self.register(f"草稿，未登記\nR2_HANDLER_COMMIT={self.pin}\n")
        self.assertIn("未登記", self.refusal())

    def test_a_prereg_with_a_non_ascii_or_spaced_name_is_seen(self):
        self.register()
        self.register("草稿，未登記\n", name="prereg/R2b-草稿.md")
        self.assertIn("未登記", self.refusal())
        self.git("rm", "-q", "prereg/R2b-草稿.md")
        self.register(f"R2_HANDLER_COMMIT={'a' * 40}\n", name="prereg/R2b draft.md")
        self.assertIn("2 handler commits", self.refusal())

    def test_no_pin_or_two_pins_is_refused(self):
        self.register("# R2a\n")
        self.assertIn("0 handler commits", self.refusal())
        self.write("prereg/R2b.md", f"R2_HANDLER_COMMIT={'a' * 40}\n")
        self.write("prereg/R2a.md", f"R2_HANDLER_COMMIT={self.pin}\n")
        self.commit()
        self.assertIn("2 handler commits", self.refusal())

    def test_a_handler_changed_after_the_pin_is_refused(self):
        self.register()
        self.write(f"{build_gate.R2}/handler.py", "h2")
        self.commit()
        self.assertIn("differs from the pinned commit", self.refusal())
        self.write(f"{build_gate.R2}/handler.py", f"pinned {build_gate.R2}/handler.py\n")
        self.commit()
        self.assertEqual(build_gate.pinned_commit(self.root), self.pin)

    def test_an_uncommitted_change_is_refused_even_when_git_status_hides_it(self):
        self.register()
        for flag in (None, "--skip-worktree", "--assume-unchanged"):
            for path in (f"{build_gate.OW}/oracle.py", f"{build_gate.R2}/make_bundle.py", f"{build_gate.R2}/deploy.sh"):
                if flag:
                    self.git("update-index", flag, path)
                self.write(path, "edited")
                self.assertIn("differs from the pinned commit", self.refusal(), (flag, path))
                self.write(path, f"pinned {path}\n")
                if flag:
                    self.git("update-index", "--no-" + flag[2:], path)
        self.assertEqual(build_gate.pinned_commit(self.root), self.pin)

    def test_a_source_file_missing_from_the_working_tree_is_refused(self):
        self.register()
        (self.root / build_gate.R2 / "deliver.c").unlink()
        self.assertIn("deliver.c is missing", self.refusal())

    def test_predictions_that_are_not_the_grids_are_refused(self):
        self.write("predictions/heldout.json", json.dumps({"records": [{"platform": "lambda"}]}))
        self.register()
        self.assertIn("is not the one in", self.refusal())

    def test_predictions_without_lambda_are_refused(self):
        self.write("predictions/heldout.json", json.dumps({"records": [{"platform": "workstation"}]}))
        self.register()
        self.assertIn("no Lambda prediction", self.refusal())

    def test_no_prediction_file_is_refused(self):
        self.git("rm", "-q", "predictions/heldout.json")
        self.register()
        self.assertIn("no predictions/heldout.json", self.refusal())

    def test_a_staged_handler_that_is_not_the_pins_is_refused(self):
        self.register()
        self.assertIn("staged handler.py", self.stage_refusal(self.stage(**{"handler.py": "edited"})))
        self.assertIn("staged residency.py", self.stage_refusal(self.stage(**{"residency.py": "edited"})))

    def test_a_bundle_source_changed_after_the_pin_is_refused(self):
        self.register()
        self.write("workloads/w.txt", "read 2\n")
        self.commit()
        self.assertIn("bundle source workloads/w.txt", self.stage_refusal(self.stage(**{"workloads/w.txt": "read 2\n"})))

    def test_a_database_that_is_not_the_pins_is_refused(self):
        self.register()
        self.assertIn("staged database", self.stage_refusal(self.stage(**{"test.db": b"other"})))
        self.assertIn("staged database", self.stage_refusal(self.stage(db_sha_of=b"other")))


if __name__ == "__main__":
    unittest.main()
