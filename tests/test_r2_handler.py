#!/usr/bin/env python3
"""The R2 Lambda handler, run locally.

Every point answers its oracle, delivers its whole plan, reports e2e_warm as
delivery plus query, and opens SQLite with the pragmas it names. Identity,
freshness, oracle and plan failures are refused. On a disk-backed /tmp copy
dropped with DONTNEED, the baseline query and the Skel delivery both reach the
device, which a skipped DONTNEED, a faked delivery, or a query run during init
would each hide. On tmpfs, where DONTNEED cannot drop pages, the point is not
valid. A delivery the kernel only partly accepts is not valid, and a slow
bind does not reach first_query_us, which times sqlite3_step alone.

Each point runs in its own interpreter, as each runs in its own environment on
Lambda. Timing values are not asserted on.

Run: python3 -m unittest tests.test_r2_handler   (from repo root)
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
R2 = ROOT / "deployment/lambda/r2"
OW = ROOT / "deployment/openwhisk/action"
DB = ROOT / "pipeline/preparation/layout_rewriter/runs/test.db"
DISK_TMP = R2 / "build" / "test-tmp"  # git-ignored, on the repo's disk, not tmpfs

RUN = """
import json, os, sys
sys.path.insert(0, os.getcwd())
import handler
class Ctx: memory_limit_in_mb = 128; log_stream_name = "local"
req = json.loads(sys.argv[1])
out = [handler.lambda_handler(req, Ctx()) for _ in range(int(sys.argv[2]))]
print("RESULT " + json.dumps(out))
"""


def bench_running():
    r = subprocess.run([str(ROOT / "scripts/bench_lock.sh"), "--status"], capture_output=True)
    return r.returncode != 0


def fs_type(path):
    return subprocess.run(["findmnt", "-no", "FSTYPE", "--target", str(path)],
                          capture_output=True, text=True).stdout.strip()


class R2Handler(unittest.TestCase):
    @classmethod
    def make_task(cls, name, deliver_c=None, bridge_suffix=""):
        """A Lambda task root: the handler, the OpenWhisk modules, the C delivery loop."""
        task = Path(cls.tmp, name)
        task.mkdir()
        shutil.copy(R2 / "handler.py", task)
        for f in ("oracle.py", "residency.py"):
            shutil.copy(OW / f, task)
        (task / "sqlite_bridge.py").write_text((OW / "sqlite_bridge.py").read_text() + bridge_suffix)
        src = task / "deliver.c"
        src.write_text(deliver_c if deliver_c is not None else (R2 / "deliver.c").read_text())
        subprocess.run(["gcc", "-O2", "-shared", "-fPIC", "-o", str(task / "libr2deliver.so"), str(src)],
                       check=True)
        os.symlink(DB, task / "test.db")
        (task / "MANIFEST.txt").write_text("local test\n")
        (task / "bundle.json").write_bytes(cls.raw_bundle)
        return task

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="r2test")
        out = Path(cls.tmp, "bundle.json")
        subprocess.run([sys.executable, "-I", str(R2 / "make_bundle.py"), str(out)],
                       check=True, capture_output=True)
        cls.raw_bundle = out.read_bytes()
        cls.bundle = json.loads(cls.raw_bundle)
        cls.task = cls.make_task("task")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)
        shutil.rmtree(DISK_TMP, ignore_errors=True)

    def run_point(self, point, request=None, invocations=1, raw_point=None, bundle=None, tmp_dir=None,
                  task=None):
        task = task or self.task
        raw = self.raw_bundle if bundle is None else json.dumps(bundle).encode()
        (task / "bundle.json").write_bytes(raw)
        sha = hashlib.sha256(raw).hexdigest()
        env = dict(os.environ, LAMBDA_TASK_ROOT=str(task), R2_TMP_DIR=str(tmp_dir or self.tmp),
                   R2_POINT=raw_point if raw_point is not None else json.dumps(point))
        req = request if request is not None else {"point_id": point["point_id"], "bundle_sha256": sha}
        try:
            r = subprocess.run([sys.executable, "-I", "-c", RUN, json.dumps(req), str(invocations)],
                               cwd=task, env=env, capture_output=True, text=True, check=True)
        finally:
            (task / "bundle.json").write_bytes(self.raw_bundle)
        line = next(l for l in r.stdout.splitlines() if l.startswith("RESULT "))
        return json.loads(line[len("RESULT "):])

    @staticmethod
    def point(**kw):
        p = {"point_id": "p", "workload": "A", "seed": 1, "label": "Skel", "pragmas": "harness",
             "dispatch": "perpage_madvise", "storage": "package", "tmp_cold": "none"}
        p.update(kw)
        return p

    def test_every_point_answers_its_oracle_delivers_its_plan_and_sums_e2e(self):
        want_pragmas = {"harness": {"cache_size": 0, "mmap_size": self.bundle["db"]["size"]},
                        "sqlite_default": {"cache_size": -2000, "mmap_size": 0}}
        for w in ("A", "B", "C"):
            for seed in (1, 10):
                for label in self.bundle["labels"]:
                    for pragmas in ("harness", "sqlite_default"):
                        p = self.point(point_id=f"{w}{seed}{label}{pragmas}", workload=w, seed=seed,
                                       label=label, pragmas=pragmas)
                        with self.subTest(point=p["point_id"]):
                            rec, = self.run_point(p)
                            self.assertIsNone(rec["error"])
                            self.assertTrue(rec["measured_valid"], rec)
                            plan = [] if label == "baseline" else self.bundle["plans"][w][str(seed)][label]["offsets"]
                            self.assertEqual(rec["delivered_page_count"], len(plan))
                            self.assertEqual(rec["e2e_warm_us"], rec["deliver_us"] + rec["first_query_us"])
                            if plan:
                                self.assertGreater(rec["deliver_us"], 0)
                            self.assertEqual(rec["pragma_readback"], want_pragmas[pragmas])

    def test_wrong_oracle_is_not_valid(self):
        b = json.loads(self.raw_bundle)
        b["first_query"]["A"]["1"]["expected_digest"] = "0" * 64
        rec, = self.run_point(self.point(), bundle=b)
        self.assertFalse(rec["oracle_passed"])
        self.assertFalse(rec["measured_valid"])

    def test_partly_accepted_delivery_is_not_valid(self):
        short = (R2 / "deliver.c").read_text().replace("return ok;", "return ok > 0 ? ok - 1 : ok;")
        task = self.make_task("short_delivery", deliver_c=short)
        rec, = self.run_point(self.point(), task=task)
        self.assertEqual(rec["delivered_page_count"], rec["selected_page_count"] - 1)
        self.assertFalse(rec["delivery_valid"])
        self.assertFalse(rec["measured_valid"])

    def test_first_query_us_times_the_step_alone(self):
        slow_bind = ("\n_real_bind = _lib.sqlite3_bind_int64\n"
                     "def _slow_bind(*a):\n    time.sleep(0.2)\n    return _real_bind(*a)\n"
                     "_lib.sqlite3_bind_int64 = _slow_bind\n")
        task = self.make_task("slow_bind", bridge_suffix=slow_bind)
        rec, = self.run_point(self.point(label="baseline"), task=task)
        self.assertTrue(rec["measured_valid"], rec)
        self.assertLess(rec["first_query_us"], 100_000)

    def test_plan_outside_the_database_is_refused_at_init(self):
        b = json.loads(self.raw_bundle)
        b["plans"]["A"]["1"]["Skel"]["offsets"].append(b["db"]["size"])
        rec, = self.run_point(self.point(), bundle=b)
        self.assertIn("plan offset", rec["error"])
        self.assertFalse(rec["measured_valid"])

    def test_second_invocation_of_an_environment_is_not_measured(self):
        first, second = self.run_point(self.point(), invocations=2)
        self.assertTrue(first["measured_valid"])
        self.assertFalse(second["fresh_environment"])
        self.assertFalse(second["measured_valid"])

    def test_request_for_another_point_is_refused(self):
        rec, = self.run_point(self.point(), request={"point_id": "other",
                                                     "bundle_sha256": hashlib.sha256(self.raw_bundle).hexdigest()})
        self.assertIn("point_id", rec["error"])
        self.assertFalse(rec["measured_valid"])
        self.assertNotIn("first_query_us", rec)

    def test_request_naming_another_bundle_is_refused(self):
        rec, = self.run_point(self.point(), request={"point_id": "p", "bundle_sha256": "0" * 64})
        self.assertIn("bundle_sha256", rec["error"])
        self.assertFalse(rec["measured_valid"])

    def test_malformed_points_are_refused_at_init(self):
        sha = hashlib.sha256(self.raw_bundle).hexdigest()
        bad = [self.point(label="Skel+500"), self.point(seed=11), self.point(storage="package", tmp_cold="dontneed"),
               self.point(dispatch="window"), dict(self.point(), extra=1)]
        for p in bad:
            with self.subTest(point=p):
                rec, = self.run_point(p, request={"point_id": "p", "bundle_sha256": sha})
                self.assertIsNotNone(rec["error"])
                self.assertFalse(rec["measured_valid"])
        rec, = self.run_point(None, request={"point_id": "p"}, raw_point="not json")
        self.assertIsNotNone(rec["error"])

    def test_dontneed_on_tmpfs_is_not_valid(self):
        if fs_type(self.tmp) != "tmpfs":
            self.skipTest(f"{self.tmp} is not tmpfs")
        rec, = self.run_point(self.point(storage="tmp", tmp_cold="dontneed", label="baseline"))
        self.assertFalse(rec["tmp_cold_verified"])
        self.assertFalse(rec["measured_valid"])

    def test_cold_tmp_copy_makes_the_query_and_the_delivery_reach_the_device(self):
        if bench_running():
            self.skipTest("a benchmark holds the bench lock; this test moves page cache")
        DISK_TMP.mkdir(parents=True, exist_ok=True)
        if fs_type(DISK_TMP) in ("tmpfs", ""):
            self.skipTest(f"{DISK_TMP} is not disk-backed")
        base, = self.run_point(self.point(point_id="b", storage="tmp", tmp_cold="dontneed", label="baseline"),
                               tmp_dir=DISK_TMP)
        self.assertTrue(base["tmp_cold_verified"])
        self.assertTrue(base["measured_valid"], base)
        self.assertGreater(base["query_read_bytes"], 0)
        skel, = self.run_point(self.point(point_id="s", storage="tmp", tmp_cold="dontneed", label="Skel"),
                               tmp_dir=DISK_TMP)
        self.assertTrue(skel["measured_valid"], skel)
        self.assertGreater(skel["deliver_read_bytes"], 0)
        warm, = self.run_point(self.point(point_id="w", storage="tmp", tmp_cold="none", label="baseline"),
                               tmp_dir=DISK_TMP)
        self.assertIsNone(warm["tmp_cold_verified"])
        self.assertEqual(warm["tmp_cold_probe_read_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
