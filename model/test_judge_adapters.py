"""Tests for model/judge_adapters.py. Every batch output here is synthetic, built by the pinned code
itself: driver.py (r2-lambda 5bf0ec0) gives the schedule entries and parses the REPORT line, run_r3.py
(main 9b8aedc) gives the schedule, run ids and index header. Both are loaded from git into a temporary
directory. The handler record and the harness files follow handler.py (39fcefa) and benchmark_harness.c
(9b8aedc) field by field. No batch output is read.

Usage: python3 -I model/test_judge_adapters.py
"""
import argparse
import base64
import copy
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import judge_adapters as ja  # noqa: E402
import judge_heldout as jh  # noqa: E402

DRIVER_REV, R3_REV = "5bf0ec0", "9b8aedc"
PREDICTIONS = json.loads((ROOT / "predictions/heldout.json").read_text())["records"]
_tmp = tempfile.TemporaryDirectory()
SRC = Path(_tmp.name)


def git_show(rev, path):
    return subprocess.run(["git", "-C", str(ROOT), "show", f"{rev}:{path}"], capture_output=True, check=True).stdout


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


for rel in ("driver.py", "lambda.conf", "lead_grid.json"):
    (SRC / "r2").mkdir(exist_ok=True)
    (SRC / "r2" / rel).write_bytes(git_show(DRIVER_REV, f"deployment/lambda/r2/{rel}"))
for rel in ("scripts/run_r3.py", "scripts/cpu_guard.py", "scripts/frozen_hotsets.py", "scripts/bench_lock_held.py",
            "config/r3_dispatch.json"):
    (SRC / "r3" / rel).parent.mkdir(parents=True, exist_ok=True)
    (SRC / "r3" / rel).write_bytes(git_show(R3_REV, rel))
driver = load("r2_driver", SRC / "r2/driver.py")
sys.path.insert(0, str(SRC / "r3/scripts"))
run_r3 = load("run_r3", SRC / "r3/scripts/run_r3.py")
import cpu_guard  # noqa: E402  (the copy at 9b8aedc that run_r3 imported)

SCHEDULE = driver.registered_schedule()
R3_CFG, R3_HASH = run_r3.load_config()


# ---- synthetic r2.jsonl --------------------------------------------------------------------------

def report_log(init=True):
    line = "REPORT RequestId: 0f\tDuration: 812.40 ms\tBilled Duration: 813 ms\tMemory Size: 128 MB\t" \
           "Max Memory Used: 70 MB" + ("\tInit Duration: 402.11 ms" if init else "")
    return base64.b64encode(f"START\n{line}\n".encode()).decode()


def handler_record(p, mem, t_end, measured_valid=True):
    """The dict handler.py's lambda_handler returns for a valid plan point (:382-411, :451-514)."""
    pl = p["plan"]
    rec = {"point_id_requested": p["point_id"], "point": copy.deepcopy(p), "invocation": 1, "init_us": 5e5,
           "bundle_read_us": 900.0, "bundle_parse_us": 300.0, "hint_build_us": 80.0, "init_read_bytes": 1 << 20,
           "error": None, "mem_mb": mem, "log_stream": "2026/12/24/[$LATEST]0f", "sqlite_version": "3.46.1",
           "kernel": "5.10.255", "bundle_sha256": "b" * 64, "manifest_sha256": "c" * 64, "open_read_bytes": 98304,
           "pragma_readback": {"cache_size": 0, "mmap_size": 107851776},
           "tmp_cold_probe_read_bytes": 4096 if p["storage"] == "tmp" else None,
           "meminfo_before": {"MemTotal_kb": 1, "MemAvailable_kb": 1, "Cached_kb": 1}, "m": p["m"],
           "sqlite_cache_hit": 0, "sqlite_cache_miss": 0, "request_read_bytes": 0, "t_end_us": t_end,
           "query_step_us": [10.0] * len(t_end), "cum_us": t_end[-1], "fg_deliver_us": 7.0 if not pl["fg"] else 300.0,
           "sqlite_error": None, "oracle_failed": [], "oracle_passed": True,
           "fg_calls": 18 if pl["fg"] else 0, "fg_pages": 18 if pl["fg"] else 0, "fg_accepted": 18 if pl["fg"] else 0}
    if pl["fg"]:
        rec.update(fg_first_us=8.0, fg_last_us=295.0)
    if pl["bg"]:
        start = -2_000_000.0 if pl["bg_start"] == "init" else 9.0
        rec.update(bg_calls=140, bg_pages=4400, bg_accepted=140, helper_error=None,
                   helper_wake_us=start - 5 if pl["bg_start"] == "init" else 2.0,
                   helper_start_us=start, helper_end_us=start + 1234.5)
        if pl["bg_start"] == "init":
            rec["lead_actual_us"] = -start
    rec.update(delivery_valid=True, lead_valid=True, meminfo_after=rec["meminfo_before"], fresh_environment=True,
               tmp_cold_verified=True if p["tmp_cold"] == "dontneed" else None, measured_valid=measured_valid,
               handler_total_us=t_end[-1] + 50)
    return rec


def r2_row(entry, t_end, measured_valid=True, init=True, retries=0):
    """driver.py run's row (:149-169) for one schedule entry."""
    p = entry["point"]
    mem = int(entry["function"].rsplit("-m", 1)[1])
    row = dict(copy.deepcopy(entry), utc_start="2026-12-24T01:00:00Z", client_rtt_us=t_end[-1] + 9000.0, function_error=None,
               status=200, code_sha256="Z" * 44, retry_attempts=retries, **driver.parse_report(report_log(init)))
    row["record"] = handler_record(p, mem, t_end, measured_valid)
    row["valid"] = bool(isinstance(row["record"], dict) and row["record"].get("measured_valid")
                        and "init_duration" in row and row["retry_attempts"] == 0)
    return row


def entries(function, w, prag, arm):
    out = [e for e in SCHEDULE["points"] if e["function"] == function and e["point"]["workload"] == w
           and e["point"]["pragmas"] == prag and e["pair_id"].split("|")[3] == arm]
    assert out, (function, w, prag, arm)
    return out


PKG = ("r2-package-m128", "A", "harness")
PKG_CELL = "lambda/squashfs/m128/harness/A"
TMP = ("r2-tmp-m256", "A", "sqlite_default")
TMP_CELL = "lambda/tmp/m256/sqlite_default/A"
R2_DELTA = {"Skel serial-perpage": 50, "Skel+10 serial-perpage": 40, "Dump-N serial-perpage": 30,
            "Dump serial-perpage": -200, "Dump serial-chunked": -100, "Dump hybrid": 20,
            "Dump lead@1321.114ms": 10, "Dump lead@0.0ms": 5}
TMP_DELTA = {"Skel lead@0.02ms": 3, "Skel lead@0.195ms": 6}
# (function, arm, seed, rep) -> what goes wrong with the arm point (or "base:" for the baseline point)
R2_FAULTS = {("r2-package-m128", "Skel serial-perpage", 3, 2): "measured_valid",
             ("r2-package-m128", "Dump serial-perpage", 4, 1): "base:no init",
             ("r2-package-m128", "Dump hybrid", 5, 0): "arm absent",
             ("r2-package-m128", "Skel+10 serial-perpage", 6, 2): "retried"}


def base_t_end(seed, rep):
    return [1000.0 * (i + 1) + 7 * seed + rep for i in range(100)]


def r2_lines():
    """The synthetic batch: per M, d = T_baseline - T_arm = (delta + rep) * M."""
    rows = []
    for (fn, w, prag), deltas in ((PKG, R2_DELTA), (TMP, TMP_DELTA)):
        for arm, delta in deltas.items():
            for e in entries(fn, w, prag, arm):
                p = e["point"]
                rep = int(e["pair_id"].rsplit("|", 1)[1])
                base = base_t_end(p["seed"], rep)
                fault = R2_FAULTS.get((fn, arm, p["seed"], rep), "")
                if p["label"] == "baseline":
                    rows.append(r2_row(e, base, init=fault != "base:no init"))
                elif fault != "arm absent":
                    t = [b - (delta + rep) * (i + 1) for i, b in enumerate(base)]
                    rows.append(r2_row(e, t, measured_valid=fault != "measured_valid",
                                       retries=int(fault == "retried")))
    return [json.dumps(r) for r in rows]


def write_lines(path, lines):
    Path(path).write_text("".join(line + "\n" for line in lines))
    return path


# ---- synthetic run_r3 outdir ---------------------------------------------------------------------

R3_ARMS = {"baseline": 0, "Skel serial-perpage": 25, "Dump lead L=200us": 8, "Dump hybrid": -15}
R3_SCOPE = dict(workloads="A", seeds=None, settings="harness", configs="a,b100", arms=",".join(R3_ARMS), reps=None)
# run id -> its completed attempts (rc, void reasons); every other run has one valid attempt
R3_FAULTS = {"A-s02-harness-a-Skel_serial-perpage-r10": [(0, "hints")],
             "A-s03-harness-b100-baseline-r04": [(0, "load_before"), (0, "")]}


def r3_t_end_ns(arm, seed, rep):
    """t_end of query i (1-based) relative to t0 in ns: cum(M) differs from baseline by delta * M us."""
    return [1_000_000 * i + 1000 * seed + 100 * rep - R3_ARMS[arm] * 1000 * i for i in range(1, 101)]


def dispatch_line(arm):
    fg_end = 0 if arm == "Dump lead L=200us" else 250_000
    start = -200_400 if arm == "Dump lead L=200us" else 3_000
    bg = "lead" in arm or "hybrid" in arm
    return (f"dispatch_ns fg_end={fg_end} helper_wake={-200_500 if 'L=200' in arm else 2_500 if bg else 0} "
            f"helper_start={start if bg else 0} helper_end={start + 900_000 if bg else 0} "
            f"t0_minus_wake={200_500 if 'L=200' in arm else -2_500 if bg else 0} fg_errors=0 bg_errors=0 "
            "(relative to t0; lead = -helper_start)\n")


def index_line(r, attempt, rc, reasons, lead):
    """run_r3.py run_attempt's index.tsv line (:378-382), host fields as the fingerprint would give them."""
    fp = {"host": "meow1", "kernel": "6.17.0-41-generic", "microcode": "0x2c", "disk": "nvme1n1",
          "read_ahead_kb": "128", "harness": "h" * 12, "loadavg": "0.01 0.02 0.00"}
    return "\t".join(map(str, [run_r3.run_id(r), attempt, rc, r["w"], r["seed"], r["setting"], r["config"],
                               r["arm"]["name"], r["rep"], int(r["warmup"]), "2026-12-24T01:00:00Z",
                               "2026-12-24T01:00:01Z", int(not reasons), reasons, lead,
                               fp["host"], fp["kernel"], fp["microcode"], fp["disk"], fp["read_ahead_kb"],
                               fp["harness"], fp["loadavg"], 0, *("x" for _ in cpu_guard.GUARD_FIELDS)])) + "\n"


def r3_outdir(root, drop=(), extra_lines=()):
    out = Path(root)
    out.mkdir(parents=True, exist_ok=True)
    (out / "r3_dispatch.json").write_bytes(git_show(R3_REV, "config/r3_dispatch.json"))
    lines = [run_r3.INDEX_HEADER]
    for r in run_r3.schedule(R3_CFG, argparse.Namespace(**R3_SCOPE)):
        rid = run_r3.run_id(r)
        if rid in drop:
            continue
        arm = r["arm"]["name"]
        lead = f"{200_400 / 1000:.1f}" if arm == "Dump lead L=200us" else ("-3.0" if arm == "Dump hybrid" else "")
        for n, (rc, reasons) in enumerate(R3_FAULTS.get(rid, [(0, "")]), 1):
            a = out / "runs" / rid / f"attempt-{n}"
            a.mkdir(parents=True)
            if reasons == "load_before":      # run_r3.py:370-376: the harness did not run
                lines.append(index_line(r, n, rc, reasons, ""))
                continue
            (a / "timeline.csv").write_text("op_no,t_end_ns\n" + "".join(
                f"{i},{t}\n" for i, t in enumerate(r3_t_end_ns(arm, r["seed"], r["rep"]), 1)))
            (a / "run-20261224.log").write_text("verify_cold_pct=0.0\n" + dispatch_line(arm))
            lines.append(index_line(r, n, rc, reasons, lead))
    lines += extra_lines
    (out / "index.tsv").write_text("".join(lines))
    return out


# ---- predictions --------------------------------------------------------------------------------

def small_predictions():
    """The real records of the cells the synthetic batches use, with dT and regions replaced by values
    the tests judge by hand."""
    keep = {PKG_CELL, TMP_CELL, "ws/a/harness/A", "ws/b100/harness/A"}
    recs = copy.deepcopy([r for r in PREDICTIONS if r["config_id"].rsplit("/", 2)[0] in keep])
    for r in recs:
        r.update(dT_point=None, dT_interval=None, best_region="small set", best_region_candidates=["small set"])
        if r["role"] == jh.REQUEST_PATH:
            r["crossover_M"] = 1
    by_id = {r["config_id"]: r for r in recs}
    by_id[f"{PKG_CELL}/Skel serial-perpage/M1"]["dT_interval"] = [40.0, 60.0]
    by_id[f"{PKG_CELL}/Dump serial-perpage/M1"]["dT_interval"] = [0.0, 100.0]
    by_id["ws/a/harness/A/Skel serial-perpage/M10"]["dT_point"] = 250.0
    return recs


def adapt(records=None, r2=None, r3=None):
    return ja.adapt(PREDICTIONS if records is None else records, r2, r3)


class Tmp(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.d = Path(self._d.name)

    def tearDown(self):
        self._d.cleanup()


# ---- tests --------------------------------------------------------------------------------------

LEAD_GRID = json.loads(git_show(DRIVER_REV, "deployment/lambda/r2/lead_grid.json"))


def one_key_grid(Ls, lo, hi):
    rec = {"platform": "lambda", "plan": {"name": "Dump lead@1*t_deliver"}, "storage": "tmp", "memory_mb": 128,
           "workload": "A", "t_deliver": {"mean": [lo * 1000, hi * 1000]}}
    return {"rule": "B", "source": ja.LEAD_GRID_SOURCE, "L_ms": {"tmp/m128/A/Dump": Ls}}, [rec]


class LeadGrid(unittest.TestCase):
    def test_every_L_of_lead_grid_json_gets_one_x_and_end_and_every_x_is_covered(self):
        labels = ja.lead_labels(LEAD_GRID, PREDICTIONS)
        self.assertEqual(len(labels), len(LEAD_GRID["L_ms"]))
        for name, Ls in LEAD_GRID["L_ms"].items():
            s, m, w, p = name.split("/")
            got = labels[s, int(m[1:]), w, p]
            self.assertEqual(sorted(got), sorted(Ls))
            self.assertEqual({x for x, _ in got.values()}, {"0", "0.5", "1", "2"})
        self.assertEqual(ja.load_lead_grid(), LEAD_GRID)

    def test_two_ends_name_one_x_and_one_end_names_hi(self):
        g = ja.lead_labels(LEAD_GRID, PREDICTIONS)
        self.assertEqual(g["tmp", 256, "A", "Skel"][0.02], ("0.5", "lo"))
        self.assertEqual(g["tmp", 256, "A", "Skel"][0.195], ("0.5", "hi"))
        self.assertEqual(g["squashfs", 128, "A", "Dump"][1321.114], ("0.5", "hi"))
        self.assertEqual(g["squashfs", 128, "A", "Dump"][0.0], ("0", ""))

    def test_an_L_that_two_x_give_is_refused(self):
        # hi = 4 lo: 2 * lo = 0.5 * hi = 2.0
        grid, recs = one_key_grid([0.0, 0.5, 1.0, 2.0, 4.0, 8.0], 1.0, 4.0)
        with self.assertRaisesRegex(ja.Refuse, "more than one"):
            ja.lead_labels(grid, recs)

    def test_an_L_no_x_gives_is_refused(self):
        grid, recs = one_key_grid([0.0, 0.5, 1.0, 2.0, 1.5, 3.0, 6.0, 3.3], 1.0, 3.0)
        with self.assertRaisesRegex(ja.Refuse, "is no x"):
            ja.lead_labels(grid, recs)

    def test_a_grid_that_misses_an_x_is_refused(self):
        grid, recs = one_key_grid([0.0, 0.5, 1.0, 1.5, 3.0], 1.0, 3.0)   # x = 2 (L = 2.0, 6.0) absent
        with self.assertRaisesRegex(ja.Refuse, "not every x"):
            ja.lead_labels(grid, recs)

    def test_a_predicted_lead_plan_the_grid_lacks_is_refused(self):
        grid, recs = one_key_grid([0.0, 0.5, 1.0, 2.0, 1.5, 3.0, 6.0], 1.0, 3.0)
        recs.append(dict(recs[0], memory_mb=256))
        with self.assertRaisesRegex(ja.Refuse, "has no L values"):
            ja.lead_labels(grid, recs)
        self.assertEqual(ja.lead_labels(grid, recs[:1])["tmp", 128, "A", "Dump"][6.0], ("2", "hi"))

    def test_a_grid_from_another_source_is_refused(self):
        grid, recs = one_key_grid([0.0, 0.5, 1.0, 2.0, 1.5, 3.0, 6.0], 1.0, 3.0)
        grid["source"] = "fdf8442:predictions/summary.txt"
        with self.assertRaisesRegex(ja.Refuse, "source"):
            ja.lead_labels(grid, recs)


class Coverage(unittest.TestCase):
    def test_every_lead_arm_the_driver_schedules_has_a_prediction(self):
        """Every lead arm of driver.registered_schedule() (named by L in ms from lead_grid.json) maps to
        a "<plan> lead@<x>*t_deliver" record of the predictions at every M; every Lambda lead record is
        reached by at least one scheduled arm."""
        cov = ja.Coverage(PREDICTIONS)
        lead_arms, reached = set(), set()
        for e in SCHEDULE["points"]:
            arm = e["pair_id"].split("|")[3]
            if not ja.R2_LEAD_ARM.fullmatch(arm):
                continue
            cell, plan, *_ = ja.r2_identity(e, cov)
            if plan == jh.BASELINE:      # the baseline point of a lead pair
                continue
            self.assertRegex(plan, r"^(Dump|Skel) lead@(0|0\.5|1|2)\*t_deliver$")
            for M in jh.GRIDS["lambda"]:
                cov.check(cell, plan, M)
                reached.add(f"{cell}/{plan}/M{M}")
            lead_arms.add((cell, arm))
        want = {r["config_id"] for r in PREDICTIONS if r["platform"] == "lambda"
                and re.fullmatch(r"(Dump|Skel) lead@.*", r["plan"]["name"])}
        self.assertEqual(reached, want)
        self.assertGreater(len(lead_arms), 0)


    def test_every_scheduled_r2_point_maps_onto_the_lambda_records_and_covers_them(self):
        cov = ja.Coverage(PREDICTIONS)
        got = set()
        for e in SCHEDULE["points"]:
            cell, plan, *_ = ja.r2_identity(e, cov)
            for M in jh.GRIDS["lambda"]:
                cov.check(cell, plan, M)
                if plan != jh.BASELINE:
                    got.add(f"{cell}/{plan}/M{M}")
        self.assertEqual(got, {r["config_id"] for r in PREDICTIONS if r["platform"] == "lambda"})

    def test_every_r3_run_maps_onto_the_workstation_records_and_covers_them(self):
        cov = ja.Coverage(PREDICTIONS)
        scope = argparse.Namespace(**{k: None for k in R3_SCOPE})
        got = set()
        for r in run_r3.schedule(R3_CFG, scope):
            plan = ja.R3_ARMS[r["arm"]["name"]]
            cell = f"ws/{r['config']}/{r['setting']}/{r['w']}"
            for M in R3_CFG["m_grid"]:
                cov.check(cell, plan, M)
                if plan != jh.BASELINE:
                    got.add(f"{cell}/{plan}/M{M}")
        self.assertEqual(got, {r["config_id"] for r in PREDICTIONS if r["platform"] == "workstation"})

    def test_the_adapter_constants_are_the_configs(self):
        self.assertEqual(R3_HASH, ja.R3_CONFIG_SHA12)
        self.assertEqual(sorted(ja.R3_ARMS), sorted(a["name"] for a in run_r3.expand_arms(R3_CFG)))
        self.assertEqual((tuple(R3_CFG["m_grid"]), tuple(R3_CFG["lead_us_grid"])), (ja.R3_M_GRID, ja.R3_LEAD_GRID_US))
        self.assertEqual((R3_CFG["warmup_reps"], R3_CFG["reps"]), (ja.R3_WARMUP_REPS, ja.R3_REPS))
        self.assertEqual(tuple(R3_CFG["cpu_configs"]), ja.R3_CPU_CONFIGS)
        self.assertEqual(driver.NO_PLAN, ja.R2_NO_PLAN)
        self.assertEqual({n: dict(driver.NO_PLAN, **p) for n, p in driver.ARMS},
                         {n: dict(ja.R2_NO_PLAN, **p) for n, p in ja.R2_FIXED_ARMS.items()})
        for c in ja.R3_INDEX_NEEDS:
            self.assertIn(c, run_r3.INDEX_HEADER.rstrip("\n").split("\t"))


class R2(Tmp):
    def setUp(self):
        super().setUp()
        self.path = write_lines(self.d / "r2.jsonl", r2_lines())
        self.runs, self.drops = adapt(r2=self.path)

    def find(self, cell, plan, M, seed, rep):
        (r,) = [x for x in self.runs if (x.cell, x.plan, x.M, x.seed, x.rep) == (cell, plan, M, seed, rep)]
        return r

    def test_drops_by_reason(self):
        self.assertEqual(dict(self.drops), {
            ("r2", "measured_valid false", "Skel serial-perpage"): 1,
            ("r2", "pair partner void", "Skel serial-perpage"): 1,
            ("r2", "no REPORT Init Duration", "Dump serial-perpage"): 1,
            ("r2", "pair partner void", "Dump serial-perpage"): 1,
            ("r2", "pair partner has no row", "Dump hybrid"): 1,
            ("r2", "invoke retried", "Skel+10 serial-perpage"): 1,
            ("r2", "pair partner void", "Skel+10 serial-perpage"): 1})

    def test_row_count(self):
        pairs = (len(R2_DELTA) + len(TMP_DELTA)) * 10 * 3 - len(R2_FAULTS)
        self.assertEqual(len(self.runs), pairs * 2 * 3)

    def test_T_is_t_end_us_at_M_minus_1_and_names_follow_the_predictions(self):
        r = self.find(PKG_CELL, "Dump lead@0.5*t_deliver", 10, 7, 2)
        self.assertEqual(r.T_us, 1000.0 * 10 + 7 * 7 + 2 - (10 + 2) * 10)
        self.assertEqual((r.arm, r.lead_end, r.lead_actual_us), ("Dump lead@1321.114ms", "hi", 2_000_000.0))
        self.assertEqual(r.pair, f"r2-package-m128|A|7|Dump lead@1321.114ms|harness|2")
        b = [x for x in self.runs if x.pair == r.pair and x.plan == jh.BASELINE and x.M == 100]
        self.assertEqual([x.T_us for x in b], [100_000.0 + 49 + 2])

    def test_t_deliver_per_arm_kind(self):
        serial = self.find(PKG_CELL, "Skel serial-perpage", 1, 1, 0)
        self.assertEqual((serial.t_deliver_us, serial.fg_deliver_us, serial.bg_span_us), (300.0, 300.0, None))
        hybrid = self.find(PKG_CELL, "Dump hybrid", 1, 1, 0)
        self.assertEqual((hybrid.t_deliver_us, hybrid.fg_deliver_us, hybrid.bg_span_us), (1234.5, 300.0, 1234.5))
        lead = self.find(PKG_CELL, "Dump lead@0*t_deliver", 1, 1, 0)
        self.assertEqual((lead.t_deliver_us, lead.fg_deliver_us, lead.lead_actual_us), (1234.5, None, None))
        base = [x for x in self.runs if x.plan == jh.BASELINE][0]
        self.assertEqual((base.t_deliver_us, base.fg_deliver_us, base.bg_span_us), (None, None, None))

    def test_level1_hand_arithmetic(self):
        level1, notes = jh.derive_level1([{k: getattr(r, k) for k in ja.RUN_COLUMNS} for r in self.runs])
        self.assertEqual(notes, {})
        # d = (delta + rep) * M; the mean over reps 0, 1, 2 is (delta + 1) * M
        self.assertEqual(level1[f"{PKG_CELL}/Skel+10 serial-perpage/M10"]["dT"],
                         [410.0] * 5 + [(40 * 2 + 1) * 10 / 2] + [410.0] * 4)
        self.assertEqual(level1[f"{PKG_CELL}/Skel serial-perpage/M1"]["dT"], [51.0] * 2 + [50.5] + [51.0] * 7)
        self.assertEqual(level1[f"{PKG_CELL}/Dump serial-perpage/M100"]["dT"][3], (-200 * 2 + 2) * 100 / 2)
        # two L values (0.5 lo and 0.5 hi) of lead@0.5 are two measured records, never pooled (R4-judge 4)
        lead = f"{TMP_CELL}/Skel lead@0.5*t_deliver/M1"
        self.assertNotIn(lead, level1)
        self.assertEqual((level1[lead + "@lo"]["dT"], level1[lead + "@hi"]["dT"]), ([4.0] * 10, [7.0] * 10))

    def test_judged_against_small_predictions_and_the_real_ones(self):
        level1, _ = jh.derive_level1([{k: getattr(r, k) for k in ja.RUN_COLUMNS} for r in self.runs])
        small = small_predictions()
        res = jh.judge(small, level1)
        rows = {r["config_id"]: r for r in res["records"]}
        skel = rows[f"{PKG_CELL}/Skel serial-perpage/M1"]
        self.assertAlmostEqual(skel["dT"].mean, 50.95)
        self.assertEqual((skel["dT_verdict"], skel["dT_strict"]), (jh.MATCH, True))
        self.assertEqual(rows[f"{PKG_CELL}/Dump serial-perpage/M1"]["dT_verdict"], jh.MISS)
        cells = {c["cell"]: c for c in res["cells"]}
        self.assertEqual((cells[f"{PKG_CELL}/M1"]["meas_region"], cells[f"{PKG_CELL}/M1"]["verdict"]),
                         ("small set", jh.MATCH))
        mstar = {m["plan_series"]: m for m in res["mstar"]}
        self.assertEqual((mstar[f"{PKG_CELL}/Skel serial-perpage"]["meas_M*"],
                          mstar[f"{PKG_CELL}/Dump serial-perpage"]["meas_M*"]), (1, ">100"))
        full = jh.judge(PREDICTIONS, level1)
        measured = [r for r in full["records"] if r["dT"] is not None]
        self.assertEqual({r["config_id"].rsplit("/", 2)[0] for r in measured}, {PKG_CELL, TMP_CELL})


class R2Refusals(Tmp):
    def refused(self, lines, msg):
        with self.assertRaisesRegex(jh.Refuse, msg):
            adapt(r2=write_lines(self.d / "r2.jsonl", lines))

    def rows(self, t_end=None):
        """The two rows of one Skel serial-perpage pair."""
        first = entries(*PKG, "Skel serial-perpage")[0]["pair_id"]
        pair = [e for e in entries(*PKG, "Skel serial-perpage") if e["pair_id"] == first]
        return [r2_row(e, t_end or base_t_end(1, 0)) for e in pair]

    def test_unknown_arm(self):
        rows = self.rows()
        rows[0]["pair_id"] = rows[0]["pair_id"].replace("|Skel serial-perpage|", "|Skel serial-chunked|")
        rows[0]["point"]["label"] = rows[0]["point"]["label"].replace("Skel serial-perpage", "Skel serial-chunked")
        self.refused([json.dumps(r) for r in rows], "not one driver.py schedules")

    def test_lead_off_the_grid(self):
        e = entries(*PKG, "Dump lead@1321.114ms")[0]
        row = r2_row(e, base_t_end(1, 0))
        row["pair_id"] = row["pair_id"].replace("1321.114", "1321.115")
        row["point"]["label"] = row["point"]["label"].replace("1321.114", "1321.115")
        self.refused([json.dumps(row)], "not in lead_grid.json")

    def test_plan_not_the_arms(self):
        rows = self.rows()
        arm = next(r for r in rows if r["point"]["label"] != "baseline")
        arm["point"]["plan"]["fg_hint"] = "chunked"
        self.refused([json.dumps(r) for r in rows], "is not driver.py's")

    def test_point_twice(self):
        lines = r2_lines()[:2]
        self.refused(lines + lines[:1], "appears twice")

    def test_valid_flag_disagrees(self):
        rows = self.rows()
        rows[0]["valid"] = False
        self.refused([json.dumps(r) for r in rows], "valid False but reasons")

    def test_two_code_builds(self):
        rows = self.rows()
        rows[1]["code_sha256"] = "Y" * 44
        self.refused([json.dumps(r) for r in rows], "more than one code build")

    def test_two_baselines_in_a_pair(self):
        rows = self.rows()
        base = next(r for r in rows if r["point"]["label"] == "baseline")
        twin = copy.deepcopy(base)
        twin["point"]["point_id"] = "f" * 16
        self.refused([json.dumps(r) for r in (base, twin)], "not one baseline and one arm")

    def test_m_or_dispatch_off_the_schedule(self):
        rows = self.rows()
        rows[0]["point"]["m"] = 10
        self.refused([json.dumps(r) for r in rows], "not the registered schedule's")

    def test_t_end_too_short(self):
        rows = self.rows(base_t_end(1, 0)[:50])
        self.refused([json.dumps(r) for r in rows], "non-decreasing numbers")

    def test_cell_missing_from_the_predictions(self):
        recs = [r for r in PREDICTIONS if r["config_id"] != f"{PKG_CELL}/Skel serial-perpage/M10"]
        with self.assertRaisesRegex(jh.Refuse, "not a config_id"):
            adapt(recs, r2=write_lines(self.d / "r2.jsonl", r2_lines()))


class R3(Tmp):
    def setUp(self):
        super().setUp()
        self.out = r3_outdir(self.d / "r3", drop={"A-s05-harness-a-Dump_hybrid-r07"},
                             extra_lines=["A-s01-harness-a-baseline-r01\t1\t0\n"])
        self.runs, self.drops = adapt(r3=self.out)

    def test_drops_by_reason(self):
        warm = {("r3", "warmup rep", arm): 10 * 2 for arm in R3_ARMS}
        self.assertEqual(dict(self.drops), {**warm, ("r3", "void: hints", "Skel serial-perpage"): 1,
                                            ("r3", "void: load_before", "baseline"): 1,
                                            ("r3", "index line cut short (not a completed attempt)", ""): 1})

    def test_row_count_and_T(self):
        runs = len(R3_ARMS) * 2 * 10 * 10 - 1 - 1
        self.assertEqual(len(self.runs), runs * 7)
        (r,) = [x for x in self.runs if (x.cell, x.plan, x.M, x.seed, x.rep) == ("ws/b100/harness/A", "Dump lead@200us", 20, 4, 6)]
        self.assertEqual(r.T_us, (1_000_000 * 20 + 1000 * 4 + 100 * 6 - 8 * 1000 * 20) / 1000)
        self.assertEqual((r.pair, r.lead_actual_us, r.t_deliver_us, r.fg_deliver_us), ("", 200.4, 900.0, None))
        self.assertEqual(r.source, "A-s04-harness-b100-Dump_lead_L200us-r06/attempt-1")
        (b,) = [x for x in self.runs if x.plan == jh.BASELINE and x.cell == "ws/b100/harness/A" and x.seed == 3
                and x.rep == 4 and x.M == 1]
        self.assertEqual(b.source, "A-s03-harness-b100-baseline-r04/attempt-2")

    def test_t_deliver(self):
        pick = lambda plan: next(x for x in self.runs if x.plan == plan)
        self.assertEqual((pick("Skel serial-perpage").t_deliver_us, pick("Skel serial-perpage").bg_span_us), (250.0, None))
        self.assertEqual((pick("Dump hybrid").t_deliver_us, pick("Dump hybrid").fg_deliver_us), (900.0, 250.0))
        self.assertIsNone(pick(jh.BASELINE).t_deliver_us)

    def test_level1_median_over_reps(self):
        level1, notes = jh.derive_level1([{k: getattr(r, k) for k in ja.RUN_COLUMNS} for r in self.runs])
        self.assertEqual(notes, {})
        # cum differs by delta * M us; seed 2 lost rep 10 of the arm: its median rep is 5, the baseline's 5.5
        got = level1["ws/a/harness/A/Skel serial-perpage/M10"]["dT"]
        self.assertEqual([round(v, 9) for v in got], [250.0, 250.05] + [250.0] * 8)
        res = jh.judge(small_predictions(), level1)
        row = next(r for r in res["records"] if r["config_id"] == "ws/a/harness/A/Skel serial-perpage/M10")
        self.assertEqual(row["dT_verdict"], jh.MATCH)
        # delta -15 at M 5; seed 5 lost rep 7 of the hybrid in configuration a
        hybrid = level1["ws/a/harness/A/Dump hybrid/M5"]["dT"]
        self.assertEqual([round(v, 9) for v in hybrid[3:5]], [-75.0, -74.95])


class R3Refusals(Tmp):
    def test_two_valid_attempts(self):
        out = r3_outdir(self.d / "r3")
        lines = (out / "index.tsv").read_text().splitlines(keepends=True)
        again = next(l for l in lines if "\t0\t2026-12-24T01:00:00Z\t2026-12-24T01:00:01Z\t1\t" in l)
        (out / "index.tsv").write_text("".join(lines + [again]))
        with self.assertRaisesRegex(jh.Refuse, "two valid attempts"):
            adapt(r3=out)

    def test_config_hash(self):
        out = r3_outdir(self.d / "r3")
        (out / "r3_dispatch.json").write_text("{}")
        with self.assertRaisesRegex(jh.Refuse, "hash"):
            adapt(r3=out)

    def edit_line(self, k, col, value, msg):
        out = r3_outdir(self.d / "r3")
        lines = (out / "index.tsv").read_text().splitlines(keepends=True)
        head = lines[0].rstrip("\n").split("\t")
        f = lines[k].rstrip("\n").split("\t")
        f[head.index(col)] = value
        lines[k] = "\t".join(f) + "\n"
        (out / "index.tsv").write_text("".join(lines))
        with self.assertRaisesRegex(jh.Refuse, msg):
            adapt(r3=out)

    def test_unknown_arm(self):
        self.edit_line(3, "arm", "Dump lead L=100us", "outside the config")

    def test_run_id_mismatch(self):
        self.edit_line(3, "w", "B", "not run_r3.py's id")

    def test_valid_without_void_reasons_disagree(self):
        self.edit_line(3, "void_reasons", "oracle", "disagrees")

    def test_timeline_header(self):
        out = r3_outdir(self.d / "r3")
        t = next(out.glob("runs/*-r05/attempt-1/timeline.csv"))
        t.write_text(t.read_text().replace("op_no,t_end_ns", "op,t"))
        with self.assertRaisesRegex(jh.Refuse, "header"):
            adapt(r3=out)


class CLI(Tmp):
    def test_adapter_then_judge(self):
        preds = self.d / "pred.json"
        preds.write_text(json.dumps({"meta": {}, "records": small_predictions()}))
        r2 = write_lines(self.d / "r2.jsonl", r2_lines())
        r3 = r3_outdir(self.d / "r3")
        runs = self.d / "runs.csv"
        p = subprocess.run([sys.executable, "-I", str(HERE / "judge_adapters.py"), "--predictions", str(preds),
                            "--r2", str(r2), "--r3", str(r3), "--out", str(runs)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("reason", (self.d / "runs.csv.drops.tsv").read_text())
        p = subprocess.run([sys.executable, "-I", str(HERE / "judge_heldout.py"), "--predictions", str(preds),
                            "--runs", str(runs), "--out", str(self.d / "j")], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = {l.split("\t")[0]: l.split("\t") for l in (self.d / "j/records.tsv").read_text().splitlines()}
        head = rows["record"]
        self.assertEqual(rows[f"{PKG_CELL}/Skel serial-perpage/M1"][head.index("dT_verdict")], jh.MATCH)
        self.assertEqual(rows["ws/a/harness/A/Skel serial-perpage/M10"][head.index("dT_verdict")], jh.MATCH)

    def test_refusal_exits_2(self):
        bad = write_lines(self.d / "r2.jsonl", ['{"point": {}}'])
        p = subprocess.run([sys.executable, "-I", str(HERE / "judge_adapters.py"), "--predictions",
                            str(ROOT / "predictions/heldout.json"), "--r2", str(bad), "--out", str(self.d / "x.csv")],
                           capture_output=True, text=True)
        self.assertEqual((p.returncode, p.stderr.startswith("refused:")), (2, True))


if __name__ == "__main__":
    unittest.main()
