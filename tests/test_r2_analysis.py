"""scripts/r2_analysis.py against prereg/R2a.md and prereg/R2b.md, on synthetic schedules and rows only."""
import hashlib
import json
import random
import statistics
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import r2_analysis as A  # noqa: E402

BUNDLE = b'{"synthetic": true}'
BSHA = hashlib.sha256(BUNDLE).hexdigest()


class Batch:
    """A synthetic schedule.json and r2.jsonl. t(storage, workload, arm, seed, rep, M) gives each
    point's T_M in us; the baseline's T_M is base(seed, M)."""

    def __init__(self, functions=(("package", 128),), workloads=("A",), arms=("Skel serial-perpage",),
                 pragmas=("harness",), seeds=range(1, 11), reps=3):
        self.entries, self.rows = [], {}
        self.t0 = 1_800_000_000
        for storage, mem in functions:
            fn = f"r2-{storage}-m{mem}"
            for w in workloads:
                for arm in arms:
                    for prag in pragmas:
                        for s in seeds:
                            for rep in range(reps):
                                pid = f"{fn}|{w}|{s}|{arm}|{prag}|{rep}"
                                for pos, label in ((1, "baseline"), (2, arm)):
                                    self.entries.append({"function": fn, "pair_id": pid, "position": pos,
                                                         "point": {"point_id": hashlib.sha256(f"{pid}|{label}".encode()).hexdigest()[:16],
                                                                   "workload": w, "seed": s, "label": label, "pragmas": prag,
                                                                   "storage": storage}})

    @staticmethod
    def base(seed, m):
        return 1000.0 * m * (1 + seed / 100)

    def fill(self, ratio=lambda e, m: 0.5, **record):
        """Every point valid; the arm's T_M is base * (1 + ratio)."""
        for k, e in enumerate(self.entries):
            p = e["point"]
            r = (lambda m: 0.0) if p["label"] == "baseline" else (lambda m, e=e: ratio(e, m))
            t_end = [self.base(p["seed"], m) * (1 + r(m)) for m in range(1, 101)]
            rec = {"measured_valid": True, "bundle_sha256": BSHA, "t_end_us": t_end, "query_step_us": [100.0] * 100,
                   "fg_deliver_us": 0.0 if p["label"] == "baseline" else 500.0, "request_read_bytes": 98304 if p["label"] == "baseline" else 98304 * 4,
                   "lead_actual_us": None, "bundle_read_us": 10.0, "bundle_parse_us": 20.0, "hint_build_us": 30.0}
            rec.update(record)
            self.rows[p["point_id"]] = {**e, "valid": True, "record": rec, "init_duration": 300.0, "duration": 5.0,
                                        "client_rtt_us": 20000.0, "retry_attempts": 0, "code_sha256": "Z",
                                        "utc_start": self.utc(self.t0 + 10 * k)}
        return self

    @staticmethod
    def utc(t):
        import time
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))

    def point(self, pair_id, label):
        return next(e["point"]["point_id"] for e in self.entries if e["pair_id"] == pair_id and e["point"]["label"] == label)

    def write(self, d):
        d = Path(d)
        (d / "schedule.json").write_text(json.dumps({"points": self.entries}))
        (d / "r2.jsonl").write_text("".join(json.dumps(r) + "\n" for r in self.rows.values()))
        return d


class Case(unittest.TestCase):
    def run_batch(self, b):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        sched, rows = A.read_rows(b.write(t.name))
        prs = A.pairs(sched, rows)
        return sched, rows, prs, {(v["storage"], v["workload"], v["arm"], v["memory"], v["pragma"], v["M"]): v
                                  for v in A.judge(prs, sched, rows)}


class Metric(Case):
    def test_r_is_the_relative_change_of_t_end_at_m(self):
        b = Batch().fill(ratio=lambda e, m: {1: 0.30, 10: -0.20, 100: 0.0}.get(m, 0.0))
        _s, _r, prs, v = self.run_batch(b)
        p = prs[0]
        self.assertAlmostEqual(A.R(p, 1), 0.30)
        self.assertAlmostEqual(A.R(p, 10), -0.20)
        self.assertEqual({m: v[("package", "A", "Skel serial-perpage", 128, "harness", m)]["verdict"] for m in (1, 10, 100)},
                         {1: "higher", 10: "lower", 100: "equivalent"})

    def test_an_instance_is_the_median_of_its_reps_and_instances_are_averaged(self):
        reps = {0: 0.1, 1: 0.2, 2: 0.9}           # per seed: median 0.2, mean 0.4
        b = Batch().fill(ratio=lambda e, m: reps[int(e["pair_id"].rsplit("|", 1)[1])] * (2 if e["point"]["seed"] == 1 else 1))
        _s, _r, _p, v = self.run_batch(b)
        cell = v[("package", "A", "Skel serial-perpage", 128, "harness", 1)]
        self.assertEqual(cell["n_instances"], 10)
        self.assertAlmostEqual(cell["R_mean"], (0.4 + 9 * 0.2) / 10)

    def test_the_ci_is_the_seed_bootstrap_with_seed_20261221(self):
        vals = [0.1 * k for k in range(10)]
        rng = random.Random(20261221)
        means = sorted(sum(vals[rng.randrange(10)] for _ in range(10)) / 10 for _ in range(10000))
        self.assertEqual(A.bootstrap_ci(vals), (means[250], means[9750]))
        self.assertEqual((A.BOOT_N, A.BOOT_SEED), (10000, 20261221))

    def test_the_verdict_table_is_strict(self):
        self.assertEqual(A.verdict(-0.5, -0.1001), "lower")
        self.assertEqual(A.verdict(-0.5, -0.10), "undetermined")
        self.assertEqual(A.verdict(0.1001, 0.5), "higher")
        self.assertEqual(A.verdict(0.10, 0.5), "undetermined")
        self.assertEqual(A.verdict(-0.0999, 0.0999), "equivalent")
        self.assertEqual(A.verdict(-0.10, 0.05), "undetermined")

    def test_each_cell_is_judged_on_its_own(self):
        b = Batch(functions=(("package", 128), ("tmp", 256)), pragmas=("harness", "sqlite_default")).fill(
            ratio=lambda e, m: 0.5 if e["function"].endswith("m256") and e["point"]["pragmas"] == "sqlite_default" else 0.0)
        _s, _r, _p, v = self.run_batch(b)
        self.assertEqual(v[("tmp", "A", "Skel serial-perpage", 256, "sqlite_default", 1)]["verdict"], "higher")
        self.assertEqual(v[("tmp", "A", "Skel serial-perpage", 256, "harness", 1)]["verdict"], "equivalent")
        self.assertEqual(v[("package", "A", "Skel serial-perpage", 128, "sqlite_default", 1)]["verdict"], "equivalent")


class Validity(Case):
    def test_an_invalid_point_voids_its_pair_and_is_not_read(self):
        b = Batch().fill()
        pid = "r2-package-m128|A|3|Skel serial-perpage|harness|0"
        bad = b.rows[b.point(pid, "baseline")]
        bad.update(valid=False)
        bad["record"].update(measured_valid=False, error="oracle", t_end_us=[1e12] * 100)
        _s, _r, prs, v = self.run_batch(b)
        p = next(p for p in prs if p["pair_id"] == pid)
        self.assertIn("measured_valid false (oracle)", p["void"])
        self.assertAlmostEqual(v[("package", "A", "Skel serial-perpage", 128, "harness", 1)]["R_mean"], 0.5)

    def test_a_point_without_a_row_is_void_not_run(self):
        b = Batch().fill()
        del b.rows[b.point("r2-package-m128|A|4|Skel serial-perpage|harness|2", "Skel serial-perpage")]
        _s, _r, prs, _v = self.run_batch(b)
        self.assertEqual(next(p for p in prs if p["pair_id"].endswith("|4|Skel serial-perpage|harness|2"))["void"], ["not run"])

    def test_void_rates_above_20_percent_are_not_judged_and_20_percent_is(self):
        b = Batch().fill()
        pids = sorted({e["pair_id"] for e in b.entries})            # 30 pairs
        for pid in pids[:6]:                                         # 6 / 30 = 20 %
            b.rows[b.point(pid, "Skel serial-perpage")]["valid"] = False
        _s, _r, _p, v = self.run_batch(b)
        self.assertNotIn("not judged", v[("package", "A", "Skel serial-perpage", 128, "harness", 1)]["verdict"])
        b.rows[b.point(pids[6], "Skel serial-perpage")]["valid"] = False   # 7 / 30
        _s, _r, prs, v = self.run_batch(b)
        self.assertEqual(v[("package", "A", "Skel serial-perpage", 128, "harness", 1)]["verdict"], "not judged (void rate)")
        n, void, why = A.void_rates(prs)[("package", "Skel serial-perpage")]
        self.assertEqual((n, void), (30, 7))

    def test_an_instance_without_a_valid_pair_is_left_out(self):
        b = Batch().fill()
        for rep in range(3):
            b.rows[b.point(f"r2-package-m128|A|5|Skel serial-perpage|harness|{rep}", "baseline")]["valid"] = False
        _s, _r, _p, v = self.run_batch(b)
        self.assertEqual(v[("package", "A", "Skel serial-perpage", 128, "harness", 1)]["n_instances"], 9)

    def test_one_instance_gives_no_verdict(self):
        b = Batch().fill()
        for e in b.entries:
            if e["point"]["seed"] != 1 and e["point"]["label"] == "baseline":
                b.rows[e["point"]["point_id"]]["valid"] = False
        # 9 of 10 seeds void is 27 of 30 pairs, above 20%: lift the void-rate rule for this test
        with mock.patch.object(A, "VOID_RATE_MAX", 1.0):
            _s, _r, _p, v = self.run_batch(b)
        cell = v[("package", "A", "Skel serial-perpage", 128, "harness", 1)]
        self.assertEqual((cell["n_instances"], cell["verdict"], cell["ci_low"]), (1, "no verdict", None))

    def drop_init(self, b, fn, k):
        """The first k points of function fn lose REPORT's Init Duration (driver.py: not valid)."""
        pts = [e["point"]["point_id"] for e in b.entries if e["function"] == fn][:k]
        for pid in pts:
            del b.rows[pid]["init_duration"]
            b.rows[pid]["valid"] = False
        return pts

    def test_r2b_at_a_memory_is_void_above_20_percent_of_its_points_without_init_duration(self):
        b = Batch(functions=(("package", 128), ("tmp", 128), ("tmp", 256))).fill()     # 60 points per function
        self.drop_init(b, "r2-tmp-m128", 13)                                            # 13 / 60 = 21.7 %
        self.drop_init(b, "r2-tmp-m256", 12)                                            # 12 / 60 = 20 %
        self.drop_init(b, "r2-package-m128", 30)
        with mock.patch.object(A, "VOID_RATE_MAX", 1.0):
            sched, rows, prs, v = self.run_batch(b)
        self.assertEqual(A.r2b_init_limit(rows, sched), {128: (60, 13, True), 256: (60, 12, False)})
        self.assertEqual(v[("tmp", "A", "Skel serial-perpage", 128, "harness", 1)]["verdict"], "not judged (R2b init limit)")
        self.assertNotIn("not judged", v[("tmp", "A", "Skel serial-perpage", 256, "harness", 1)]["verdict"])
        self.assertNotIn("not judged", v[("package", "A", "Skel serial-perpage", 128, "harness", 1)]["verdict"], "R2a has no such rule")

    def test_a_single_point_without_init_duration_voids_only_its_pair(self):
        b = Batch(functions=(("tmp", 128),)).fill()
        pid = self.drop_init(b, "r2-tmp-m128", 1)[0]
        sched, rows, prs, v = self.run_batch(b)
        self.assertEqual(A.r2b_init_limit(rows, sched), {128: (60, 1, False)})
        void = [p for p in prs if p["void"]]
        self.assertEqual(len(void), 1)
        self.assertIn("no Init Duration", void[0]["void"])
        self.assertIn(pid, {void[0]["base"]["point"]["point_id"], void[0]["arm_row"]["point"]["point_id"]})
        self.assertEqual(v[("tmp", "A", "Skel serial-perpage", 128, "harness", 1)]["verdict"], "higher")

    def test_points_that_did_not_run_do_not_count_toward_the_init_limit(self):
        b = Batch(functions=(("tmp", 128),)).fill()
        for e in b.entries[:13]:                                    # 13 / 60 not run: void "not run", not over the init limit
            del b.rows[e["point"]["point_id"]]
        sched, rows, prs, _v = self.run_batch(b)
        self.assertEqual(A.r2b_init_limit(rows, sched), {128: (60, 0, False)})

    def test_eight_instances_are_judged_and_seven_are_not(self):
        for valid_seeds, want in ((8, "higher"), (7, "no verdict")):
            b = Batch().fill()
            for e in b.entries:
                if e["point"]["seed"] > valid_seeds and e["point"]["label"] == "baseline":
                    b.rows[e["point"]["point_id"]]["valid"] = False
            with mock.patch.object(A, "VOID_RATE_MAX", 1.0):
                _s, _r, _p, v = self.run_batch(b)
            cell = v[("package", "A", "Skel serial-perpage", 128, "harness", 1)]
            self.assertEqual((cell["n_instances"], cell["verdict"]), (valid_seeds, want))
        self.assertEqual(A.MIN_INSTANCES, 8)


class Split(Case):
    def test_a_pair_more_than_120_s_apart_is_split(self):
        b = Batch().fill()
        pid = "r2-package-m128|A|2|Skel serial-perpage|harness|1"
        a, z = b.rows[b.point(pid, "baseline")], b.rows[b.point(pid, "Skel serial-perpage")]
        z["utc_start"] = b.utc(A._utc(a["utc_start"]) + 121)
        pid2 = "r2-package-m128|A|2|Skel serial-perpage|harness|2"
        a2, z2 = b.rows[b.point(pid2, "baseline")], b.rows[b.point(pid2, "Skel serial-perpage")]
        z2["utc_start"] = b.utc(A._utc(a2["utc_start"]) + 120)
        _s, _r, prs, _v = self.run_batch(b)
        self.assertEqual(A.split_pairs(prs), [(pid, 121)])


class Guards(Case):
    def test_a_point_twice_a_row_outside_the_schedule_or_two_builds_stop(self):
        for spoil in ("twice", "extra", "builds"):
            b = Batch().fill()
            t = tempfile.TemporaryDirectory()
            self.addCleanup(t.cleanup)
            d = b.write(t.name)
            first = next(iter(b.rows.values()))
            if spoil == "twice":
                with open(d / "r2.jsonl", "a") as f:
                    f.write(json.dumps(first) + "\n")
            elif spoil == "extra":
                with open(d / "r2.jsonl", "a") as f:
                    f.write(json.dumps({**first, "point": {**first["point"], "point_id": "ffff"}}) + "\n")
            else:
                rows = [json.loads(x) for x in (d / "r2.jsonl").read_text().splitlines()]
                rows[0]["code_sha256"] = "Y"
                (d / "r2.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            with self.assertRaises(A.Stop, msg=spoil):
                A.read_rows(d)

    def test_records_of_another_bundle_stop(self):
        b = Batch().fill(bundle_sha256="0" * 64)
        with self.assertRaises(A.Stop):
            A.check_bundle(b.rows, BUNDLE)
        self.assertEqual(A.check_bundle(Batch().fill().rows, BUNDLE), BSHA)


class HSync(unittest.TestCase):
    def prs(self, deliver_us, step_us=100.0, storage="package"):
        b = Batch(functions=((storage, 128),), arms=("Skel serial-perpage", "Dump serial-chunked")).fill(query_step_us=[step_us] * 100)
        for r in b.rows.values():
            if r["point"]["label"] != "baseline":
                r["record"]["fg_deliver_us"] = deliver_us
                r["record"]["query_step_us"] = [9999.0] * 100      # c_q reads the baseline's first query only
        return A.pairs(*A.read_rows(b.write(self.t)))

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.t = t.name

    # baseline first query: 2 cold blocks (seed 7: 0, left out); Skel delivery: 10 blocks (seed 8: 0, left out)
    BLOCKS = {**{("A", s, "baseline"): (0, 0 if s == 7 else 2) for s in range(1, 11)},
              **{("A", s, "Skel"): (0 if s == 8 else 10, 0) for s in range(1, 11)}}

    def test_ratio_classes(self):
        # c_q = 100 / 2 = 50 us per block; c_d = deliver / 10
        for deliver, want in ((250.0, "H-sync holds"), (249.0, "undetermined"), (50.0, "H-sync does not hold"), (51.0, "undetermined")):
            h = A.hsync(self.prs(deliver), self.BLOCKS)[0]
            self.assertEqual(h["verdict"], want, deliver)
        h = A.hsync(self.prs(250.0), self.BLOCKS)[0]
        self.assertEqual((h["c_q_us_per_block"], h["c_d_us_per_block"], h["ratio"]), (50.0, 25.0, 0.5))

    def test_zero_block_seeds_and_other_arms_and_tmp_are_left_out(self):
        h = A.hsync(self.prs(250.0), self.BLOCKS)[0]
        self.assertEqual((h["n_q"], h["n_d"]), (9 * 3 * 2, 9 * 3))     # baselines of both arms; Skel only; seeds 7 and 8 out
        self.assertEqual(A.hsync(self.prs(250.0, storage="tmp"), self.BLOCKS), [])


class Blocks(unittest.TestCase):
    def test_read_bytes_difference_in_blocks_and_the_model(self):
        b = Batch().fill()
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        prs = A.pairs(*A.read_rows(b.write(t.name)))
        blocks = {**{("A", s, "baseline"): (0, 2) for s in range(1, 11)}, **{("A", s, "Skel"): (12, 1) for s in range(1, 11)}}
        row = A.block_conversion(prs, blocks, (81920, 98304))[0]
        self.assertEqual(row["read_bytes_diff_median"], 98304 * 3)
        self.assertAlmostEqual(row["extra_blocks_low"], 3.0)
        self.assertAlmostEqual(row["extra_blocks_high"], 98304 * 3 / 81920)
        self.assertEqual(row["model_extra_blocks_median"], 11)

    def test_the_compressed_block_range_is_fsdiags(self):
        self.assertEqual(A.compressed_block_bytes(), (81920, 98304))

    def test_per_seed_blocks_reproduce_the_registered_model_output(self):
        with tempfile.TemporaryDirectory() as t:
            subprocess.run([sys.executable, "-I", str(ROOT / "deployment/lambda/r2/make_bundle.py"), f"{t}/b.json"], check=True, capture_output=True)
            bl = A.model_blocks(json.loads(Path(f"{t}/b.json").read_text()))
        for line in A.BLOCK_MODEL_OUT.read_text().splitlines():
            f = line.split("\t")
            if f[0] == "128KB":
                d = [bl[(f[1], s, f[2])][0] for s in range(1, 11)]
                q = [bl[(f[1], s, f[2])][1] for s in range(1, 11)]
                self.assertEqual((f"{min(d)}/{statistics.median(d)}/{max(d)}", f"{min(q)}/{statistics.median(q)}/{max(q)}"), (f[3], f[4]), line)


class Predictions(Case):
    def test_the_registered_directions(self):
        p = A.registered_predictions()
        self.assertEqual(len(p), 18)
        self.assertEqual(p[("package", "C", "Skel serial-perpage")], "equivalent")
        self.assertEqual({p[("package", w, a)] for w in "AB" for a in A.SERIAL}, {"higher"})
        self.assertEqual(p[("tmp", "B", "Skel+10 serial-perpage")], "lower")
        self.assertEqual(p[("tmp", "A", "Dump serial-perpage")], "higher")
        self.assertNotIn(("tmp", "C", "Skel serial-perpage"), p)
        self.assertNotIn(("tmp", "A", "Dump-N serial-perpage"), p)

    def test_agreement(self):
        pred = {("package", "A", "Skel serial-perpage"): "higher"}
        row = lambda v, m=1: {"storage": "package", "workload": "A", "arm": "Skel serial-perpage", "M": m, "verdict": v}  # noqa: E731
        self.assertEqual(A.agreement(row("higher"), pred), ("higher", "match"))
        self.assertEqual(A.agreement(row("lower"), pred), ("higher", "mismatch"))
        self.assertEqual(A.agreement(row("undetermined"), pred), ("higher", "undetermined"))
        self.assertEqual(A.agreement(row("not judged (void rate)"), pred), ("higher", "not judged"))
        self.assertEqual(A.agreement(row("higher", m=10), pred), (None, "no prediction"), "only M = 1 is registered")

    def test_four_predictions_are_paired_for_non_lead_arms_only(self):
        h = A.heldout()
        self.assertIn(("package", "A", "Skel serial-perpage", 128, "harness", 1), h)
        self.assertFalse(any("lead@" in k[2] and k[2].endswith("ms") for k in h))


class Secondary(Case):
    def test_differences_shares_lead_and_c_init(self):
        b = Batch(arms=("Dump lead@1321.114ms",)).fill(lead_actual_us=1400000.0)
        for r in b.rows.values():
            if r["point"]["label"] != "baseline":
                r["client_rtt_us"], r["duration"] = 23000.0, 7.5
        _s, _r, prs, _v = self.run_batch(b)
        row = A.secondary(prs)[0]
        self.assertEqual((row["client_rtt_diff_us_median"], row["duration_diff_ms_median"]), (3000.0, 2.5))
        self.assertEqual((row["lead_registered_us"], row["lead_actual_us_median"]), (1321114, 1400000.0))
        self.assertAlmostEqual(row["T1_diff_share_of_rtt"], statistics.median(0.5 * Batch.base(s, 1) for s in range(1, 11)) / 20000.0)
        self.assertEqual((row["bundle_read_us_median"], row["bundle_parse_us_median"], row["hint_build_us_median"]), (10.0, 20.0, 30.0))


class Main(unittest.TestCase):
    def test_main_writes_every_table(self):
        b = Batch().fill()
        with tempfile.TemporaryDirectory() as t:
            d = b.write(t)
            (d / "bundle.json").write_bytes(BUNDLE)
            fake = lambda bundle, db=None: {(w, s, l): (1, 1) for w in "ABC" for s in range(1, 11)  # noqa: E731
                                            for l in ("baseline", "Skel", "Skel+10", "Dump-N", "Dump")}
            with mock.patch.object(A, "model_blocks", fake):
                self.assertEqual(A.main([str(d), "--bundle", str(d / "bundle.json")]), 0)
            for name in ("verdicts", "void_rates", "hsync", "blocks", "secondary", "init_durations", "split_pairs"):
                self.assertTrue((d / "analysis" / f"{name}.tsv").exists(), name)
            s = json.loads((d / "analysis/summary.json").read_text())
            self.assertEqual((s["bundle_sha256"], s["split_pairs"]), (BSHA, 0))


if __name__ == "__main__":
    unittest.main()
