"""deployment/lambda/r2/pilot/timing_pilot.py with a fake Lambda client: no AWS call.
Run: python3 -m unittest tests.test_r2_timing_pilot"""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deployment/lambda/r2/pilot"))
import timing_pilot as T  # noqa: E402


class FakeLambda:
    def __init__(self, stale=()):
        self.calls, self.env, self.mem, self.fresh, self.stale = [], None, None, True, set(stale)

    def update_function_configuration(self, FunctionName, **kw):
        self.calls.append(("update", FunctionName, kw))
        if "Environment" in kw:
            self.env, self.fresh = kw["Environment"]["Variables"]["PILOT_POINT"], True
        if "MemorySize" in kw:
            self.mem = kw["MemorySize"]

    def get_waiter(self, name):
        self.calls.append(("get_waiter", name))
        return SimpleNamespace(wait=lambda FunctionName: self.calls.append(("wait", FunctionName)))

    def invoke(self, FunctionName, **kw):
        self.calls.append(("invoke", FunctionName, kw))
        point = json.loads(kw["Payload"])["point_id"]
        fresh, self.fresh = self.fresh, False
        if len([c for c in self.calls if c[0] == "invoke"]) in self.stale:
            fresh = False
        return {"Payload": io.BytesIO(json.dumps({"fresh_environment": fresh, "point_env": self.env,
                                                  "point_request": point}).encode()),
                "ResponseMetadata": {"RetryAttempts": 0}}


class Run(unittest.TestCase):
    def go(self, points=3, out=None, lam=None):
        lam = lam or FakeLambda()
        d = tempfile.mkdtemp()
        out = out or f"{d}/p.jsonl"
        T.run("r2-timing-pilot", points, out, lam=lam)
        return lam, [json.loads(l) for l in open(out)]

    def test_each_point_is_update_waiter_invoke_on_a_fresh_environment_at_both_sizes(self):
        lam, rows = self.go()
        self.assertEqual([(r["mem"], r["i"]) for r in rows], [(128, 0), (128, 1), (128, 2), (256, 0), (256, 1), (256, 2)])
        self.assertTrue(all(r["fresh_environment"] and r["point_matches"] for r in rows))
        kinds = [c[0] for c in lam.calls if c[0] != "get_waiter"]
        self.assertEqual(kinds[:8], ["update", "wait", "update", "wait", "invoke", "update", "wait", "invoke"])
        for r in rows:
            self.assertEqual(set(T.SEGMENTS) <= set(r), True)
            self.assertTrue(all(r[k] >= 0 for k in T.SEGMENTS))

    def test_it_asks_for_no_log_tail_and_no_retry(self):
        lam, _ = self.go(points=1)
        for c in lam.calls:
            if c[0] == "invoke":
                self.assertNotIn("LogType", c[2])
                self.assertEqual(c[2]["InvocationType"], "RequestResponse")

    def test_the_four_r2_functions_are_refused(self):
        for fn in T.R2_FUNCTIONS:
            with self.assertRaises(SystemExit):
                T.run(fn, 1, "/dev/null", lam=FakeLambda())

    def test_a_rerun_resumes_after_the_rows_already_written(self):
        d = tempfile.mkdtemp()
        lam, _ = self.go(points=2, out=f"{d}/p.jsonl")
        lam2, rows = self.go(points=3, out=f"{d}/p.jsonl")
        self.assertEqual([(r["mem"], r["i"]) for r in rows][4:], [(128, 2), (256, 2)])
        self.assertEqual(len([c for c in lam2.calls if c[0] == "invoke"]), 2)


class Estimate(unittest.TestCase):
    def rows(self, cold=2.0, n=30, stale=()):
        out = []
        for m in T.MEMS:
            for i in range(n):
                out.append({"mem": m, "i": i, "update_s": cold / 2, "waiter_s": cold / 4, "invoke_s": cold / 4,
                            "fresh_environment": (m, i) not in stale, "point_matches": True,
                            "function_error": None, "retry_attempts": 0})
        return out

    def test_the_registered_rule_is_p90_update_waiter_plus_init_limit_plus_lead_plus_invoke_bound(self):
        rows = self.rows(cold=2.0)                       # update 1.0 + waiter 0.5 at both sizes
        for r in rows:
            r["invoke_s"] = 50.0 + r["i"]                # the pilot's invoke is recorded, not counted
            if r["mem"] == 256:
                r["update_s"] = 1.0 + r["i"] / 10        # update + waiter 1.5 + i/10, i = 0..29: p90 is i = 26
        per_mem, lead, inv = {128: 12600, 256: 14400}, 0.73 * 3600, 6.4 * 3600
        e = T.estimate(rows, per_mem, lead, inv)
        self.assertAlmostEqual(e["per_mem"][128]["p90_update_waiter_s"], 1.5)
        self.assertAlmostEqual(e["per_mem"][256]["p90_update_waiter_s"], 1.5 + 2.6)
        self.assertAlmostEqual(e["init_bound_h"], 27000 * 10.0 / 3600)
        want_h = (12600 * 1.5 + 14400 * 4.1 + 27000 * 10.0 + lead + inv) / 3600
        self.assertAlmostEqual(e["total_h"], want_h)
        small = T.estimate(self.rows(cold=0.4), {128: 100, 256: 100}, 0, 0)
        self.assertAlmostEqual(small["total_h"], (200 * 0.3 + 200 * 10.0) / 3600)

    def test_the_estimate_decides_nothing(self):
        e = T.estimate(self.rows(cold=2.0), {128: 12600, 256: 14400}, 0.73 * 3600, 6.4 * 3600)
        self.assertNotIn("decision", e)
        self.assertFalse(hasattr(T, "LIMIT_H"))

    def test_the_init_bound_is_aws_on_demand_init_limit_per_point(self):
        self.assertEqual(T.INIT_LIMIT_S, 10.0)
        self.assertEqual(T.SEGMENTS, ("update_s", "waiter_s"))

    def test_p90_is_the_nearest_rank_value(self):
        self.assertEqual(T.p90(list(range(1, 31))), 27)
        self.assertEqual(T.p90(list(range(1, 11))), 9)
        self.assertEqual(T.p90([5.0]), 5.0)

    def test_rows_that_were_not_a_fresh_environment_do_not_count(self):
        e = T.estimate(self.rows(stale={(128, 0), (128, 1)}), {128: 1, 256: 1}, 0, 0)
        self.assertEqual((e["valid"], e["per_mem"][128]["n"]), (58, 28))

    def test_the_plan_comes_from_the_registered_schedule_and_the_committed_t_deliver(self):
        per_mem, lead, inv = T.r2_plan()
        self.assertEqual(per_mem, {128: 12600, 256: 14400})
        self.assertAlmostEqual(lead / 3600, 0.73, places=2)
        import driver
        sys.path.insert(0, str(ROOT / "prereg/design"))
        import r2_lead_grid
        iv = r2_lead_grid.intervals("17927e6")
        import collections
        n = collections.Counter((driver.GRID_STORAGE[e["point"]["storage"]], e["function"].rsplit("-", 1)[1],
                                 e["point"]["workload"]) for e in driver.registered_schedule()["points"])
        self.assertEqual(len(n), 12)
        want = sum(k * max(h for (s, m, w, _), (_, h) in iv.items() if (s, m, w) == key) / 1000
                   for key, k in n.items())
        self.assertAlmostEqual(inv, want, places=6)


if __name__ == "__main__":
    unittest.main()
