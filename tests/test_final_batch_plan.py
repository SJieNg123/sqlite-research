"""tools/final_batch_plan.py against the runners and against today's results.

The plan generator is checked on real data: at the unified_v7 launcher's scope (P.V7) it must give
exactly the rows unified_v7, the grace check, the RAM pressure sweep, the native head-to-head, the
aging batch and R1 recorded. The PI's scope (P.PI) is then checked as a difference from it.

Run: python3 -m unittest tests.test_final_batch_plan
"""
import collections
import csv
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import final_batch_plan as P  # noqa: E402
import results_manifest as rm  # noqa: E402

SUBDIR = {"A": "main", "B": "lp", "C": "layout", "D": "top15", "E": "whole"}


def raw_counts(path):
    with open(path) as f:
        return collections.Counter((r["workload"], r["db"], r["strategy"], r["arm"]) for r in csv.DictReader(f))


def cell_counts(cells):
    return collections.Counter({(c.workload, c.db, c.strategy, c.arm): c.runs for c in cells})


def by_id(plan):
    return {i.id: i for i in plan}


class AgainstTodaysData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v7 = by_id(P.build(P.V7))

    def test_unified_v7_rows(self):
        d = rm.dir("batch")
        for seed in P.SEEDS:
            for fam, sub in SUBDIR.items():
                with self.subTest(seed=seed, family=fam):
                    self.assertEqual(cell_counts(self.v7[f"s{seed:02d}/{fam}"].cells), raw_counts(d / f"seed{seed:02d}/{sub}/raw.csv"))

    def test_grace_check_rows(self):
        for ms in P.GRACE_SLEEPS_MS:
            self.assertEqual(cell_counts(self.v7[f"s01/grace{ms}"].cells), raw_counts(rm.dir("grace_check") / f"sleep{ms}ms/raw.csv"))

    def test_ram_pressure_rows(self):
        for cap in P.RAM_CAPS:
            tag = "unlimited" if cap == "none" else cap
            self.assertEqual(cell_counts(self.v7[f"s01/ram_{tag}"].cells), raw_counts(rm.dir("ram_pressure") / f"cap_{tag}/raw.csv"))

    def test_native_head_to_head_rows(self):
        for w, d in (("YC", "native_headtohead"), ("YCu", "native_headtohead_YCu"), ("YCh01", "native_headtohead_YCh01")):
            for seed in P.SEEDS:
                with self.subTest(w=w, seed=seed):
                    self.assertEqual(cell_counts(self.v7[f"s{seed:02d}/ycsb_{w}"].cells), raw_counts(REPO / "results" / d / f"seed{seed}/raw.csv"))

    def test_aging_cells(self):
        for seed in P.SEEDS:
            with open(rm.dir("aging") / f"seed{seed:02d}/aging_evolution.csv") as f:
                rows = {(r["workload"], r["layout"], r["strategy"], f"ckpt{int(r['checkpoint']):02d}") for r in csv.DictReader(f)}
            self.assertEqual({(c.workload, c.db, c.strategy, c.arm) for c in self.v7[f"s{seed:02d}/aging"].cells}, rows)

    def test_r1_subset_is_the_runs_the_macro_generator_globs(self):
        only = dict(by_id(P.build())["s04/r1"].env)["R1_ONLY"]
        ids = ["R1a/" + p.name for p in (rm.dir("r1") / "R1a").iterdir()]
        kept = [i for i in ids if re.search(only, i)]
        self.assertEqual(len(kept), 150)
        self.assertEqual(sorted(kept), sorted(i for i in ids if re.fullmatch(r"R1a/B-[ABC]-s\d+-N1000-r\d+", i)))
        self.assertEqual(sum(c.runs for i in P.build() for c in i.cells if i.runner == "run_r1"), 150)


class AgainstTheRunners(unittest.TestCase):
    def test_run_experiment_lists_the_plans_cells(self):
        """run_experiment.py --list parses each planned argv into the same (workload, db, strategy) cells."""
        for inv in P.block(P.build(), 1):
            if inv.runner != "run_experiment":
                continue
            argv = [a for a in inv.argv if a != "{out}"]
            argv.remove("--outdir")
            r = subprocess.run([sys.executable, *argv[1:], "--list"], cwd=REPO, capture_output=True, text=True,
                               env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
            self.assertEqual(r.returncode, 0, inv.id + r.stderr)
            listed = {tuple(l.split()) for l in r.stdout.split("\n\n")[0].splitlines()}
            self.assertEqual(listed, {(c.workload, c.db, c.strategy) for c in inv.cells if c.arm != "baseline"}, inv.id)

    def test_run_r3_counts_the_same_runs(self):
        r = subprocess.run([sys.executable, "scripts/run_r3.py", "plan", "--seeds", "6"], cwd=REPO, capture_output=True, text=True)
        runs = int(re.search(r"^runs: (\d+)", r.stdout, re.M)[1])
        inv = by_id(P.build())["s06/r3"]
        self.assertEqual(sum(c.runs for c in inv.cells), runs)
        self.assertEqual(runs, 4224)

    def test_every_harness_runs_on_cpu_10(self):
        import churn
        cfg = P.r3_config()
        self.assertEqual((churn.AGING_CPU, cfg["cpu"], P.CPU), (10, 10, 10))
        self.assertIn("--cpu 10 ", (REPO / "scripts/run_r1.sh").read_text())
        for i in P.build():
            self.assertEqual(i.cpu, 10)
            if i.runner == "run_experiment":
                self.assertEqual(i.argv[i.argv.index("--cpu") + 1], "10", i.id)
            if i.runner == "ycsb":
                self.assertEqual(sorted(dict(i.env)), ["NATIVE_H2H_OUT", "SEEDS"])


class Databases(unittest.TestCase):
    def test_the_plans_databases_are_the_files_its_runners_open(self):
        code = ("import json, run_experiment as R, run_experiment_ycsb as Y; "
                "print(json.dumps([{k: str(v.relative_to(M.ROOT)) for k, v in M.DBS.items()} for M in (R, Y)]))")
        env = {k: v for k, v in os.environ.items() if k != "EXPERIMENT_ROOT"}
        r = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=dict(env, PYTHONDONTWRITEBYTECODE="1"), capture_output=True, text=True, check=True)
        for dbs in __import__("json").loads(r.stdout):
            self.assertEqual({k: dbs[k] for k in P.DATABASES}, P.DATABASES)
        plan = P.build()
        self.assertEqual(P.databases(plan), sorted(P.DATABASES[k] for k in ("orig", "ta", "1gb")))
        self.assertEqual({c.db for i in plan for c in i.cells if c.family == "C"}, {"ta", "1gb"})
        orig = P.DATABASES["orig"]
        self.assertEqual(P.r3_config()["db"], orig)
        self.assertEqual({i.argv[2] for i in plan if i.runner == "check_readahead"}, {orig})
        self.assertIn(f"\nDB={orig}\n", (REPO / "scripts/run_r1.sh").read_text())
        self.assertEqual({c.db for i in plan if i.runner in ("run_r3", "run_r1", "check_readahead", "aging", "ycsb") for c in i.cells}, {"orig"})


class Scope(unittest.TestCase):
    def setUp(self):
        self.pi, self.v7 = P.build(), P.build(P.V7)

    def cells(self, plan):
        return {c[:8] for i in plan for c in i.cells}

    def test_pi_scope_differs_from_v7_only_as_decided(self):
        pi, v7 = self.cells(self.pi), self.cells(self.v7)
        dropped, added = v7 - pi, pi - v7
        self.assertEqual({(c[1], c[3], c[5]) for c in dropped if c[3] == "vacuum"},
                         {("C", "vacuum", a) for a in ("pread", "async", "async_win", "baseline")})
        self.assertEqual({(c[1], c[5]) for c in dropped if c[3] != "vacuum" and c[1] != "B"}, {("A", "async_bulk"), ("D", "async_bulk")})
        self.assertEqual({(c[1], c[2], c[4]) for c in dropped if c[1] == "B"}, {("B", "C_hit", "lp_sorted"), ("B", "C_hit", "lp_shuf")})
        self.assertEqual({(c[1], c[2], c[4]) for c in added}, {("K", w, s) for w in ("C", "C_hit") for s in ("2e_K40", "2e_K92")})
        self.assertEqual({c[5] for c in added}, {"pread", "async", "async_win"})

    def test_the_unread_arms_one_flag_removes_are_gone_and_nothing_else_moved(self):
        """PI decision 5 of 2026-12-22. --pread-reps 0 still launches the arm's warmup: 0 kept reps, 1 run."""
        full = {(i.id, c[:8]): c[8:] for i in P.build(P.PI._replace(unread_arms=True)) for c in i.cells}
        now = {(i.id, c[:8]): c[8:] for i in self.pi for c in i.cells}
        changed = {k: (full[k], now.get(k)) for k in full if now.get(k) != full[k]}
        self.assertFalse(set(now) - set(full))
        kind = lambda k: (k[1][1], k[1][2] if k[1][1] == "B" else "", k[1][5])      # noqa: E731  family, B's workload, arm
        self.assertEqual({kind(k) for k in changed}, {("D", "", "pread"), ("K", "", "pread"), ("ram", "", "pread"),
                                                      ("B", "C_hit", "pread"), ("B", "C_hit", "async")})
        for k, (before, after) in changed.items():
            if k[1][1] == "B":
                self.assertIsNone(after, k)
            else:
                self.assertEqual((before, after), ((2, 3) if k[1][1] == "ram" else (5, 6), (0, 1)), k)
        argv = {i.id: i.argv for i in self.pi}
        for inv in ("s04/D", "s04/K", "s01/ram_8M"):
            self.assertEqual(argv[inv][argv[inv].index("--pread-reps") + 1], "0", inv)
        before = {i.id: i.argv for i in P.build(P.PI._replace(unread_arms=True))}
        self.assertEqual({i.split("/")[1].rstrip("0123456789M_").replace("ram_unlimited", "ram") for i in argv if argv[i] != before[i]},
                         {"B", "D", "K", "ram"}, "no other invocation's command changed")
        self.assertEqual(argv["s04/B"][argv["s04/B"].index("--workload") + 1], "A,B,C")
        self.assertEqual(sum(v[1] for v in full.values()) - sum(v[1] for v in now.values()), 510)

    def test_no_vacuum_and_no_async_bulk_anywhere(self):
        argv = " ".join(a for i in self.pi for a in i.argv)
        self.assertNotIn("vacuum", argv)
        self.assertNotIn("bulk", argv)

    def test_r1_is_the_only_runner_whose_argv_scope_changes_by_a_filter(self):
        self.assertNotIn("R1_ONLY", dict(by_id(self.v7)["s01/r1"].env))


class Blocks(unittest.TestCase):
    def setUp(self):
        self.plan = P.build()

    def test_each_block_holds_the_same_runners_and_block_1_the_seed_1_only_ones(self):
        shape = lambda s: sorted(i.id.split("/")[1] for i in P.block(self.plan, s))
        for s in P.SEEDS[1:]:
            self.assertEqual(shape(s), shape(2))
        extra = sorted(set(shape(1)) - set(shape(2)))
        self.assertEqual(extra, sorted([f"grace{ms}" for ms in P.GRACE_SLEEPS_MS] + ["ram_12M", "ram_16M", "ram_6M", "ram_8M", "ram_unlimited"]))
        self.assertEqual(shape(2), sorted(["A", "B", "C", "D", "E", "K", "aging", "r3", "r1", "ycsb_YC", "ycsb_YCu", "ycsb_YCh01"]))
        self.assertTrue(all(c.seed == i.block for s in P.SEEDS for i in P.block(self.plan, s) for c in i.cells))

    def test_the_order_is_a_registered_shuffle(self):
        for s in P.SEEDS:
            order = P.block_order(self.plan, s)
            self.assertEqual(order, P.block_order(list(reversed(self.plan)), s), "it depends on the seed, not on plan order")
            self.assertEqual(sorted(i.id for i in order), sorted(i.id for i in P.block(self.plan, s)))
        self.assertNotEqual([i.id.split("/")[1] for i in P.block_order(self.plan, 2)], [i.id.split("/")[1] for i in P.block_order(self.plan, 3)])
        self.assertEqual(P.ORDER_SEED, 20261221)

    def test_readahead_runs_outside_the_blocks_at_both_ends(self):
        self.assertEqual((self.plan[0].id, self.plan[-1].id), ("readahead/start", "readahead/end"))

    def test_no_two_invocations_of_a_block_share_an_output_directory(self):
        for s in P.SEEDS:
            outs = [i.outdir for i in P.block(self.plan, s)]
            self.assertEqual(len(outs), len(set(outs)))
            self.assertFalse([a for a in outs for b in outs if a != b and b.startswith(a + "/")])

    def test_every_argv_or_env_names_its_output(self):
        for i in self.plan:
            self.assertEqual(sum("{out}" in a for a in i.argv) + sum("{out}" in v for _, v in i.env), 1, i.id)


class Durations(unittest.TestCase):
    def test_totals(self):
        rows = {k: (r, round(h, 1)) for k, r, h in P.durations(P.build())}
        self.assertEqual(rows["total"], (96710, 23.2))
        self.assertEqual(rows["family A"][0] + rows["family K"][0], 17040)
        self.assertEqual(rows["family C"], (20820, 2.5))
        self.assertEqual(rows["run_r3"], (42240, 16.4))
        self.assertEqual(rows["run_r1"][0], 150)
        self.assertEqual(sum(r for k, (r, _) in rows.items() if k != "total"), 96710)
        v7 = {k: (r, round(h, 1)) for k, r, h in P.durations(P.build(P.V7))}
        self.assertEqual((v7["family A"], v7["family C"]), ((19480, 2.3), (31230, 3.7)),
                         "the design note's table without its 0.3 s for the guard (LG1-amend4)")

    def test_lg1_c4(self):
        runs, hours = P.lg1_c4(P.build())
        self.assertEqual((runs, round(hours, 2)), (7178, 0.84))


class RunR1Subset(unittest.TestCase):
    """scripts/run_r1.sh in a scratch repository: R1_DRY_RUN plans and runs nothing."""

    def dry(self, **env):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            files = {"scripts/run_r1.sh": (REPO / "scripts/run_r1.sh").read_bytes(), "prereg/R1a.md": b"a", "prereg/R1b.md": b"b",
                     "prereg/design/R1a_probe_predictions.csv": b"c", "pipeline/engine/benchmark_harness/benchmark_harness": b"#!/bin/sh\n",
                     "pipeline/preparation/layout_rewriter/runs/test.db": b"db"}
            files.update({f"workloads/workload_{w}_{s}.txt": b"read 1\n" for w in "abc" for s in P.SEEDS})
            for f, data in files.items():
                (t / f).parent.mkdir(parents=True, exist_ok=True)
                (t / f).write_bytes(data)
                (t / f).chmod(0o755)
            g = ["git", "-C", str(t), "-c", "user.name=t", "-c", "user.email=t@t"]
            subprocess.run([*g, "init", "-q"], check=True)
            subprocess.run([*g, "add", "-A"], check=True)
            subprocess.run([*g, "commit", "-q", "-m", "x"], check=True)
            return subprocess.run([str(t / "scripts/run_r1.sh")], env=dict(os.environ, R1_DRY_RUN="1", **env), capture_output=True, text=True)

    def setUp(self):
        if not os.stat("/usr/local/sbin/drop-caches").st_mode & 0o4000:
            self.skipTest("run_r1.sh's preflight needs the setuid drop-caches helper")

    def test_default_is_the_whole_registration(self):
        r = self.dry()
        self.assertIn("run_r1: 760 runs (R1a 540, R1b 220)", r.stdout, r.stderr)

    def test_the_final_batch_subset_of_one_seed(self):
        inv = by_id(P.build())["s07/r1"]
        r = self.dry(**{k: v.replace("{out}", "/nonexistent/r1") for k, v in inv.env})
        self.assertIn("run_r1: output /nonexistent/r1", r.stdout, r.stderr)
        self.assertIn("run_r1: 15 runs (R1a 15, R1b 0)", r.stdout)
        self.assertIn("R1a/B-A-s7-N1000-r1", r.stdout)
        self.assertNotIn("-s1-", r.stdout)

    def test_a_filter_that_matches_nothing_stops(self):
        r = self.dry(R1_ONLY="^nothing$")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("matches no run", r.stderr)


if __name__ == "__main__":
    unittest.main()
