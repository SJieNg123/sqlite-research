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
Lambda. Timing values are not asserted on, except that each init lap holds its own region.

Run: python3 -m unittest tests.test_r2_handler   (from repo root)
"""
import fcntl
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


def take_bench_lock():
    """The bench lock's fd if this test could take it, else None. Taking it, not asking
    bench_lock.sh --status, makes the check and the test one step: no benchmark starts
    while the test moves the page cache."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from bench_lock_held import lock_path
    fd = os.open(lock_path(), os.O_WRONLY | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BlockingIOError:
        os.close(fd)
        return None


def fs_type(path):
    return subprocess.run(["findmnt", "-no", "FSTYPE", "--target", str(path)],
                          capture_output=True, text=True).stdout.strip()


class R2Handler(unittest.TestCase):
    @classmethod
    def make_task(cls, name, deliver_c=None, bridge_suffix="", oracle_suffix="", handler_src=None):
        """A Lambda task root: the handler, the OpenWhisk modules, the C delivery loop."""
        task = Path(cls.tmp, name)
        task.mkdir()
        (task / "handler.py").write_text(handler_src if handler_src is not None else (R2 / "handler.py").read_text())
        shutil.copy(OW / "residency.py", task)
        (task / "oracle.py").write_text((OW / "oracle.py").read_text() + oracle_suffix)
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
    def deliver_with(function, before_first="", after_first="", after_last=""):
        """deliver.c with statements injected into one plan loop (r2_deliver_willneed_timed or
        r2_deliver_willneed_ranges): before or after the first-hint timestamp, or after the last."""
        src = (R2 / "deliver.c").read_text()
        i = src.index(f"int {function}(")
        j = src.index("\n}\n", i)
        body = src[i:j]
        assert body.count("*first_ns = r2_now_ns();") == 1 and body.count("*last_ns = r2_now_ns();") == 1
        body = body.replace("*first_ns = r2_now_ns();", before_first + "*first_ns = r2_now_ns();" + after_first)
        body = body.replace("*last_ns = r2_now_ns();", "*last_ns = r2_now_ns();" + after_last)
        return "#include <unistd.h>\n" + src[:i] + body + src[j:]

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
        fd = take_bench_lock()
        if fd is None:
            self.skipTest("a benchmark holds the bench lock; this test moves page cache")
        self.addCleanup(os.close, fd)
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

    # ---- R3 dispatch plans (dispatch "plan") ----

    PLANS = {
        "baseline": dict(fg=None, fg_hint=None, bg=None, bg_hint=None, bg_start=None, bg_lead_us=0),
        "Skel serial-perpage": dict(fg="Skel", fg_hint="perpage", bg=None, bg_hint=None, bg_start=None, bg_lead_us=0),
        "Dump serial-chunked": dict(fg="Dump", fg_hint="chunked", bg=None, bg_hint=None, bg_start=None, bg_lead_us=0),
        "Dump hybrid": dict(fg="Skel", fg_hint="perpage", bg="Dump-Skel", bg_hint="chunked", bg_start="request", bg_lead_us=0),
        "Dump overlap": dict(fg=None, fg_hint=None, bg="Dump", bg_hint="chunked", bg_start="request", bg_lead_us=0),
        "Dump init L=2000": dict(fg=None, fg_hint=None, bg="Dump", bg_hint="chunked", bg_start="init", bg_lead_us=2000),
    }

    def plan_point(self, name, m=10, chunk_pages=32, **kw):
        p = self.point(point_id=name, label=name, dispatch="plan", m=m,
                       plan=dict(self.PLANS[name], chunk_pages=chunk_pages))
        p.update(kw)
        return p

    @staticmethod
    def chunk_calls(offsets, chunk_pages):
        """Independent count of chunked calls: runs of adjacent pages, each cut to chunk_pages."""
        calls, run = 0, 0
        prev = None
        for o in sorted(set(offsets)):
            if prev is not None and o == prev + 4096 and run < chunk_pages:
                run += 1
            else:
                calls, run = calls + 1, 1
            prev = o
        return calls

    def offsets(self, name, w="A", seed=1):
        plans = self.bundle["plans"][w][str(seed)]
        if name == "Dump-Skel":
            return [o for o in plans["Dump"]["offsets"] if o not in set(plans["Skel"]["offsets"])]
        return plans[name]["offsets"]

    def assert_timeline(self, rec, m):
        t = rec["t_end_us"]
        self.assertEqual(len(t), m)
        self.assertEqual(rec["cum_us"], t[-1])
        self.assertTrue(all(b > a for a, b in zip(t, t[1:])), t)
        self.assertGreaterEqual(t[0], rec["fg_deliver_us"])
        gaps = [t[0] - rec["fg_deliver_us"]] + [b - a for a, b in zip(t, t[1:])]
        self.assertTrue(all(step <= gap + 1 for step, gap in zip(rec["query_step_us"], gaps)))

    def test_every_plan_mode_is_valid_and_times_m_queries_from_t0(self):
        for name in self.PLANS:
            for pragmas in ("harness", "sqlite_default"):
                with self.subTest(plan=name, pragmas=pragmas):
                    rec, = self.run_point(self.plan_point(name, pragmas=pragmas))
                    self.assertIsNone(rec["error"])
                    self.assertTrue(rec["measured_valid"], rec)
                    self.assertTrue(rec["oracle_passed"])
                    self.assert_timeline(rec, 10)
                    plan = self.PLANS[name]
                    if plan["fg"]:
                        self.assertEqual(rec["fg_pages"], len(self.offsets(plan["fg"])))
                        self.assertEqual(rec["fg_accepted"], rec["fg_calls"])
                    if plan["bg"]:
                        self.assertEqual(rec["bg_pages"], len(self.offsets(plan["bg"])))
                        self.assertEqual(rec["bg_accepted"], rec["bg_calls"])
                    if plan["bg_start"] == "request":
                        self.assertGreaterEqual(rec["helper_start_us"], 0)
                    if plan["bg_start"] == "init":
                        self.assertLess(rec["helper_start_us"], 0)
                        self.assertGreaterEqual(rec["lead_actual_us"], plan["bg_lead_us"])

    def test_m_axis_runs_the_first_m_queries_of_the_trace(self):
        for m in (1, 100):
            with self.subTest(m=m):
                rec, = self.run_point(self.plan_point("Skel serial-perpage", m=m))
                self.assertTrue(rec["measured_valid"], rec)
                self.assert_timeline(rec, m)

    def test_chunk_pages_is_a_parameter(self):
        for chunk in (8, 32):
            with self.subTest(chunk_pages=chunk):
                rec, = self.run_point(self.plan_point("Dump serial-chunked", chunk_pages=chunk))
                self.assertTrue(rec["measured_valid"], rec)
                self.assertEqual(rec["fg_calls"], self.chunk_calls(self.offsets("Dump"), chunk))
                self.assertLess(rec["fg_calls"], rec["fg_pages"])

    def test_a_wrong_answer_to_any_of_the_m_queries_is_not_valid(self):
        b = json.loads(self.raw_bundle)
        b["queries"]["A"]["1"][4]["expected_digest"] = "0" * 64
        rec, = self.run_point(self.plan_point("Skel serial-perpage"), bundle=b)
        self.assertEqual(rec["oracle_failed"], [5])
        self.assertFalse(rec["measured_valid"])

    def test_fg_delivery_is_inside_cum(self):
        task = self.make_task("slow_fg", deliver_c=self.deliver_with("r2_deliver_willneed_timed", after_first="usleep(200000);"))
        rec, = self.run_point(self.plan_point("Skel serial-perpage"), task=task)
        self.assertTrue(rec["measured_valid"], rec)
        self.assertGreaterEqual(rec["fg_deliver_us"], 200_000)
        self.assertGreaterEqual(rec["t_end_us"][0], 200_000)

    def test_a_slow_helper_does_not_reach_cum(self):
        task = self.make_task("slow_helper", deliver_c=self.deliver_with("r2_deliver_willneed_ranges", after_first="usleep(300000);"))
        for name in ("Dump overlap", "Dump init L=2000"):
            with self.subTest(plan=name):
                rec, = self.run_point(self.plan_point(name), task=task)
                self.assertTrue(rec["measured_valid"], rec)
                self.assertGreater(rec["helper_end_us"], rec["cum_us"])
                self.assertLess(rec["cum_us"], 300_000)

    def test_query_oracles_are_checked_outside_the_timed_window(self):
        slow = ("\nimport time as _t\n_real_digest = digest_payload\n"
                "def digest_payload(*a):\n    _t.sleep(0.02)\n    return _real_digest(*a)\n")
        task = self.make_task("slow_oracle", oracle_suffix=slow)
        rec, = self.run_point(self.plan_point("baseline"), task=task)   # m = 10
        self.assertTrue(rec["measured_valid"], rec)
        self.assertLess(rec["cum_us"], 90_000)   # a check between queries would add 9 x 20 ms

    def test_a_partly_accepted_fg_or_bg_delivery_is_not_valid(self):
        short = (R2 / "deliver.c").read_text().replace("return ok;", "return ok > 0 ? ok - 1 : ok;")
        task = self.make_task("short_plan", deliver_c=short)
        for name, side in (("Dump serial-chunked", "fg"), ("Dump overlap", "bg")):
            with self.subTest(plan=name):
                rec, = self.run_point(self.plan_point(name), task=task)
                self.assertEqual(rec[f"{side}_accepted"], rec[f"{side}_calls"] - 1)
                self.assertFalse(rec["delivery_valid"])
                self.assertFalse(rec["measured_valid"])

    def run_with_fault(self, p, fault):
        """Run point p, executing fault after initialization and before the request."""
        code = ("import json, os, sys\nsys.path.insert(0, os.getcwd())\nimport handler\n"
                "class Ctx: memory_limit_in_mb = 128; log_stream_name = 'local'\n" + fault + "\n"
                "print('RESULT ' + json.dumps(handler.lambda_handler(json.loads(sys.argv[1]), Ctx())))\n")
        env = dict(os.environ, LAMBDA_TASK_ROOT=str(self.task), R2_TMP_DIR=self.tmp, R2_POINT=json.dumps(p))
        req = {"point_id": p["point_id"], "bundle_sha256": hashlib.sha256(self.raw_bundle).hexdigest()}
        r = subprocess.run([sys.executable, "-I", "-c", code, json.dumps(req)], cwd=self.task, env=env,
                           capture_output=True, text=True, check=True)
        return json.loads(next(l for l in r.stdout.splitlines() if l.startswith("RESULT "))[len("RESULT "):])

    def test_a_request_helper_that_starts_before_t0_is_not_valid(self):
        rec = self.run_with_fault(self.plan_point("Dump overlap"),
                                  "import time; handler.ENV.helper.wake(); time.sleep(0.01)")
        self.assertLess(rec["helper_start_us"], 0)
        self.assertTrue(rec["oracle_passed"] and rec["delivery_valid"])
        self.assertFalse(rec["lead_valid"])
        self.assertFalse(rec["measured_valid"])

    def test_an_init_lead_shorter_than_registered_is_not_valid(self):
        rec = self.run_with_fault(self.plan_point("Dump init L=2000"),
                                  "handler.ENV.point['plan']['bg_lead_us'] = 10**9")
        self.assertLess(rec["lead_actual_us"], 10**9)
        self.assertTrue(rec["oracle_passed"] and rec["delivery_valid"])
        self.assertFalse(rec["lead_valid"])
        self.assertFalse(rec["measured_valid"])

    def test_the_request_helper_is_woken_inside_the_window_before_fg(self):
        rec = self.run_with_fault(self.plan_point("Dump hybrid"),
                                  "import time\nw = handler.ENV.helper.wake\n"
                                  "handler.ENV.helper.wake = lambda: (time.sleep(0.05), w())")
        self.assertTrue(rec["measured_valid"], rec)
        self.assertGreaterEqual(rec["helper_wake_us"], 0)
        self.assertGreaterEqual(rec["fg_first_us"], 50_000)
        self.assertLessEqual(rec["helper_wake_us"], rec["fg_first_us"])

    def test_bg_hints_follow_bg_hint_and_chunk_pages(self):
        cases = {"chunked, chunk_pages 8": (dict(self.PLANS["Dump overlap"]), 8,
                                            self.chunk_calls(self.offsets("Dump"), 8)),
                 "perpage": (dict(self.PLANS["Dump overlap"], bg_hint="perpage"), 32, len(self.offsets("Dump")))}
        for why, (plan, chunk, calls) in cases.items():
            with self.subTest(case=why):
                p = self.plan_point("Dump overlap", chunk_pages=chunk)
                p["plan"] = dict(plan, chunk_pages=chunk)
                rec, = self.run_point(p)
                self.assertTrue(rec["measured_valid"], rec)
                self.assertEqual(rec["bg_calls"], calls)

    def test_a_chunked_hint_covers_its_whole_range(self):
        """deliver.c itself, with madvise replaced by a recorder: each range call asks for its full length."""
        rec_c = ("#include <stddef.h>\n#include <stdint.h>\nstatic uintptr_t a[64]; static size_t l[64]; static int n;\n"
                 "int r2_rec_madvise(void *p, size_t len, int adv) { (void)adv; a[n] = (uintptr_t)p; l[n++] = len; return 0; }\n"
                 "int r2_rec_n(void) { return n; }\nuintptr_t r2_rec_a(int i) { return a[i]; }\nsize_t r2_rec_l(int i) { return l[i]; }\n")
        d = Path(self.tmp, "rec_madvise")
        d.mkdir()
        (d / "rec.c").write_text(rec_c)
        (d / "deliver.c").write_text((R2 / "deliver.c").read_text().replace("#include <sys/mman.h>",
                                     "#include <sys/mman.h>\nint r2_rec_madvise(void *, size_t, int);\n#define madvise r2_rec_madvise"))
        subprocess.run(["gcc", "-O2", "-shared", "-fPIC", "-o", str(d / "lib.so"), str(d / "deliver.c"), str(d / "rec.c")], check=True)
        import ctypes
        lib = ctypes.CDLL(str(d / "lib.so"))
        lib.r2_rec_a.restype, lib.r2_rec_l.restype = ctypes.c_size_t, ctypes.c_size_t
        starts, lengths = [4096, 65536, 1 << 20], [4096, 8 * 4096, 32 * 4096]
        u64 = ctypes.c_uint64
        first, last = u64(0), u64(0)
        ok = lib.r2_deliver_willneed_ranges(ctypes.c_void_p(1 << 30), (u64 * 3)(*starts), (u64 * 3)(*lengths), 3,
                                            ctypes.byref(first), ctypes.byref(last))
        self.assertEqual(ok, 3)
        got = [(lib.r2_rec_a(i) - (1 << 30), lib.r2_rec_l(i)) for i in range(lib.r2_rec_n())]
        self.assertEqual(got, list(zip(starts, lengths)))
        self.assertTrue(0 < first.value <= last.value)

    def test_a_sqlite_error_at_a_later_query_is_not_valid(self):
        fail5 = ("\n_real_query = WarmDb.query\n_calls = [0]\n"
                 "def _query_failing_fifth(self, key):\n    _calls[0] += 1\n"
                 "    if _calls[0] == 5:\n        raise SqliteError('injected at query 5')\n"
                 "    return _real_query(self, key)\nWarmDb.query = _query_failing_fifth\n")
        task = self.make_task("sqlite_error_5", bridge_suffix=fail5)
        rec, = self.run_point(self.plan_point("Skel serial-perpage"), task=task)
        self.assertIn("query 5", rec["sqlite_error"])
        self.assertEqual(len(rec["t_end_us"]), 4)
        self.assertIsNone(rec["cum_us"])
        self.assertFalse(rec["oracle_passed"])
        self.assertFalse(rec["measured_valid"])

    def test_a_helper_that_raises_is_not_valid(self):
        rec = self.run_with_fault(self.plan_point("Dump overlap"),
                                  "def boom(*a):\n    raise OSError(5, 'injected')\nhandler.ENV.bg_hints.deliver = boom")
        self.assertIn("injected", rec["helper_error"])
        self.assertFalse(rec["delivery_valid"])
        self.assertFalse(rec["measured_valid"])

    def test_the_init_lead_counts_from_the_first_hint(self):
        task = self.make_task("late_first_hint", deliver_c=self.deliver_with("r2_deliver_willneed_ranges",
                                                                             before_first="usleep(20000);"))
        rec, = self.run_point(self.plan_point("Dump init L=2000"), task=task)
        self.assertTrue(rec["measured_valid"], rec)
        self.assertGreaterEqual(rec["lead_actual_us"], 2000)
        self.assertLessEqual(rec["helper_start_us"], -2000)

    def test_helper_end_is_its_last_hint(self):
        task = self.make_task("late_return", deliver_c=self.deliver_with("r2_deliver_willneed_ranges",
                                                                         after_last="usleep(20000);"))
        for name in ("Dump overlap", "Dump init L=2000"):
            with self.subTest(plan=name):
                rec, = self.run_point(self.plan_point(name), task=task)
                self.assertTrue(rec["measured_valid"], rec)
                self.assertLess(rec["helper_end_us"] - rec["helper_start_us"], 20_000)

    def test_malformed_plan_points_are_refused_at_init(self):
        base = self.plan_point("Dump hybrid")
        bad = {"lead with request start": dict(base, plan=dict(base["plan"], bg_lead_us=10)),
               "unknown hint": dict(base, plan=dict(base["plan"], fg_hint="bulk")),
               "set without hint": dict(base, plan=dict(base["plan"], fg_hint=None)),
               "chunk_pages 0": dict(base, plan=dict(base["plan"], chunk_pages=0)),
               "m above the bundle": dict(base, m=101),
               "m zero": dict(base, m=0),
               "unknown set": dict(base, plan=dict(base["plan"], bg="Dump-Skel+10")),
               "missing m": {k: v for k, v in base.items() if k != "m"},
               "plan on a legacy point": dict(self.point(), plan=base["plan"], m=1),
               "negative lead": dict(base, plan=dict(base["plan"], bg_start="init", bg_lead_us=-1)),
               "bg_start without bg": dict(base, plan=dict(base["plan"], bg=None, bg_hint=None, bg_start="init")),
               "lead without bg": dict(base, plan=dict(base["plan"], bg=None, bg_hint=None, bg_start=None, bg_lead_us=5)),
               "lead False without bg": dict(base, plan=dict(base["plan"], bg=None, bg_hint=None, bg_start=None, bg_lead_us=False)),
               "lead 0.0 without bg": dict(base, plan=dict(base["plan"], bg=None, bg_hint=None, bg_start=None, bg_lead_us=0.0))}
        for why, p in bad.items():
            with self.subTest(why=why):
                rec, = self.run_point(p, request={"point_id": p["point_id"],
                                                  "bundle_sha256": hashlib.sha256(self.raw_bundle).hexdigest()})
                self.assertIsNotNone(rec["error"])
                self.assertFalse(rec["measured_valid"])

    # ---- init laps: bundle_read_us, bundle_parse_us, hint_build_us (c_init) ----

    LAPS = ("bundle_read_us", "bundle_parse_us", "hint_build_us")

    def test_init_laps_are_numbers_inside_init_us(self):
        points = {"legacy": self.point(), "baseline": self.point(label="baseline"),
                  "perpage fg": self.plan_point("Skel serial-perpage"),
                  "chunked fg": self.plan_point("Dump serial-chunked"),
                  "bg request": self.plan_point("Dump overlap"),
                  "bg init": self.plan_point("Dump init L=2000")}
        for why, p in points.items():
            with self.subTest(point=why):
                rec, = self.run_point(p)
                self.assertIsNone(rec["error"])
                laps = [rec[k] for k in self.LAPS]
                for lap in laps:
                    self.assertIsInstance(lap, float)
                    self.assertGreaterEqual(lap, 0)
                self.assertLessEqual(sum(laps), rec["init_us"])

    def test_each_init_lap_times_only_its_own_region(self):
        src = (R2 / "handler.py").read_text()
        nap = "time.sleep(0.2)"
        hybrid = ("Dump hybrid",)
        cases = {
            "top of _read_bytes": ('with open("/proc/self/io") as f:', "before", None, hybrid),
            "before the bundle open": ('with open(os.path.join(TASK_ROOT, "bundle.json"), "rb") as f:', "before", "bundle_read_us", hybrid),
            "after the bundle hash": ("self.bundle_sha256 = hashlib.sha256(raw).hexdigest()", "after", "bundle_read_us", hybrid),
            "before json.loads of the bundle": ("bundle = json.loads(raw)", "before", "bundle_parse_us", hybrid),
            "start of parse_point": ("p = json.loads(raw)", "before", "bundle_parse_us", hybrid),
            "after the first_query lookup": ('self.first_query = bundle["first_query"][w][s]', "after", None, hybrid),
            "start of the offsets": ('plan = self.point.get("plan")', "before", "hint_build_us", ("Dump hybrid", "legacy")),
            "bounds check": ("if any(o % 4096 or not 0 <= o < size for offsets in sets.values() for o in offsets):",
                             "before", "hint_build_us", ("Dump hybrid", "legacy")),
            "start of Hints": ("self.pages, self.form = len(offsets), form", "before", "hint_build_us",
                               ("Dump hybrid", "Skel serial-perpage", "Dump overlap")),
            "offset array": ("self.offset_array = (ctypes.c_uint64 * len(self.offsets))(*self.offsets)", "before", "hint_build_us",
                             ("legacy",)),
            "after the MANIFEST hash": ("self.manifest_sha256 = hashlib.sha256(f.read()).hexdigest()", "after", None, hybrid),
            "start of prepare_db": ('src = os.path.join(TASK_ROOT, "test.db")', "before", None, hybrid),
            "queries slice": ('self.queries = bundle["queries"][w][s][:self.point["m"]]', "before", None, hybrid),
        }
        for why, (code, where, lap, plans) in cases.items():
            self.assertEqual(src.count(code + "\n"), 1, code)
            start = src.index(code + "\n")
            line_start = src.rindex("\n", 0, start) + 1
            indent = src[line_start:start]
            at = line_start if where == "before" else start + len(code) + 1
            task = self.make_task("nap_" + why.replace(" ", "_"),
                                  handler_src=src[:at] + indent + nap + "\n" + src[at:])
            for plan in plans:
                with self.subTest(sleep=why, plan=plan):
                    rec, = self.run_point(self.point() if plan == "legacy" else self.plan_point(plan), task=task)
                    self.assertIsNone(rec["error"])
                    self.assertGreaterEqual(rec["init_us"], 200000)
                    for k in self.LAPS:
                        if k == lap:
                            self.assertGreaterEqual(rec[k], 200000, k)
                        else:
                            self.assertLess(rec[k], 200000, k)

    def test_a_plan_computes_each_sets_offsets_once(self):
        src = (R2 / "handler.py").read_text()
        code = 'plans = bundle["plans"][w][s]\n'
        self.assertEqual(src.count(code), 1)
        at = src.index(code)
        task = self.make_task("nap_plan_offsets", handler_src=src[:at] + "time.sleep(0.2)\n    " + src[at:])
        for plan, sets in (("Skel serial-perpage", 1), ("Dump overlap", 1), ("Dump hybrid", 2)):
            with self.subTest(plan=plan):
                rec, = self.run_point(self.plan_point(plan), task=task)
                self.assertIsNone(rec["error"])
                self.assertGreaterEqual(rec["hint_build_us"], 200000 * sets)
                self.assertLess(rec["hint_build_us"], 200000 * (sets + 1))

    def test_only_legacy_points_build_offset_array(self):
        inspect = ("import os, sys; sys.path.insert(0, os.getcwd()); import handler; "
                   "print('ATTRS', handler.ENV.error, hasattr(handler.ENV, 'offset_array'))")
        for why, p, built in (("legacy", self.point(), True), ("baseline", self.point(label="baseline"), True),
                              ("plan", self.plan_point("Dump hybrid"), False)):
            with self.subTest(point=why):
                env = dict(os.environ, LAMBDA_TASK_ROOT=str(self.task), R2_TMP_DIR=str(self.tmp), R2_POINT=json.dumps(p))
                r = subprocess.run([sys.executable, "-I", "-c", inspect], cwd=self.task, env=env,
                                   capture_output=True, text=True, check=True)
                self.assertIn(f"ATTRS None {built}", r.stdout)

    def test_a_float_offset_inside_a_chunked_run_is_refused(self):
        b = json.loads(self.raw_bundle)
        dump = b["plans"]["A"]["1"]["Dump"]["offsets"]
        pages = set(dump)
        i = next(i for i, o in enumerate(dump) if o - 4096 in pages)
        dump[i] = float(dump[i])
        for plan in ("Dump serial-chunked", "Dump overlap", "Skel serial-perpage"):
            with self.subTest(plan=plan):
                rec, = self.run_point(self.plan_point(plan), bundle=b)
                if plan == "Skel serial-perpage":
                    self.assertIsNone(rec["error"])
                    continue
                self.assertEqual(rec["error"], "TypeError: 'float' object cannot be interpreted as an integer")
                self.assertFalse(rec["measured_valid"])
                self.assertIsNone(rec["hint_build_us"])

    def test_a_point_refused_at_init_still_returns_its_laps(self):
        b = json.loads(self.raw_bundle)
        b["plans"]["A"]["1"]["Skel"]["offsets"].append(b["db"]["size"])
        rec, = self.run_point(self.point(), bundle=b)
        self.assertIsNotNone(rec["error"])
        self.assertGreaterEqual(rec["bundle_read_us"], 0)
        self.assertGreaterEqual(rec["bundle_parse_us"], 0)
        self.assertIsNone(rec["hint_build_us"])
        rec, = self.run_point(self.point(), raw_point="not json", request={})
        self.assertIsNotNone(rec["error"])
        self.assertGreaterEqual(rec["bundle_read_us"], 0)
        self.assertIsNone(rec["bundle_parse_us"])
        self.assertIsNone(rec["hint_build_us"])


if __name__ == "__main__":
    unittest.main()
