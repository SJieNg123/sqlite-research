"""tools/lg1_period1.py and tools/lg1_period2.py: what each period runs, in what order, and how a
period starts and stops. No runner is started: launch, gate and the quiet check are stand-ins."""
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import lg1_period1 as P1  # noqa: E402
import lg1_period2 as P2  # noqa: E402

F, P = P1.load(ROOT)
PLAN = P.build()


class PeriodOne(unittest.TestCase):
    order = P1.period(P, PLAN)

    def test_parts_and_their_invocations(self):
        parts = {}
        for _s, i, part in self.order:
            parts.setdefault(part, []).append(i.id)
        self.assertEqual(sorted(parts["C1"]), [f"s{s:02d}/r3" for s in range(1, 11)])
        self.assertEqual(sorted(parts["C5"]), ["s01/aging", "s02/aging"])
        self.assertEqual(sorted(parts["C6"]), [f"s{s:02d}/ycsb_YC" for s in range(1, 11)])
        self.assertEqual(len(parts["C4"]), 27)

    def test_c4_is_lg1_c4_and_c1_runs_two_reps(self):
        c4 = sum(c.runs for _s, i, part in self.order if part == "C4" for c in i.cells)
        self.assertEqual(c4, P.lg1_c4(PLAN)[0])
        plan = {i.id: i for i in PLAN}
        for _s, i, part in self.order:
            if part == "C1":
                self.assertEqual(list(i.argv), list(plan[i.id].argv) + ["--reps", "2"])
            else:
                self.assertEqual(i, plan[i.id], "every other invocation runs as the final batch runs it")

    def test_the_order_is_the_final_batch_block_order(self):
        for s in P.SEEDS:
            ids = [i.id for b, i, _p in self.order if b == s]
            self.assertEqual(ids, [i.id for i in P.block_order(PLAN, s) if i.id in ids])


class PeriodTwo(unittest.TestCase):
    steps = P2.period(P, PLAN)

    def test_c2_first_then_c3_alternating(self):
        self.assertEqual([(p, s, r) for p, s, r, _x in self.steps[:2]], [("C2", 1, "new"), ("C2", 2, "new")])
        c3 = [(s, r) for p, s, r, _x in self.steps if p == "C3"]
        self.assertEqual(c3[:4], [(1, "old"), (1, "new"), (2, "new"), (2, "old")])
        self.assertEqual(len(c3), 20)
        self.assertEqual({s for s, _r in c3}, set(range(1, 11)))

    def test_arguments(self):
        c2 = self.steps[0][3].argv
        self.assertEqual(c2[-4:], ["--configs", "b100,b14,u_w200", "--arms", "Dump lead L=0us,Skel lead L=0us,Dump hybrid"])
        for p, s, r, x in self.steps[2:]:
            argv = x if r == "old" else x.argv
            self.assertEqual(argv[:6], ["python3", "scripts/run_r3.py", "run", "--seeds", str(s), "--outdir"])
            self.assertEqual(argv[-4:], ["--arms", P2.C3_ARMS, "--reps", "5"])
            if r == "new":
                self.assertEqual(x.id, f"s{s:02d}/r3")

    def test_outdirs(self):
        o = Path("/o")
        self.assertEqual(P2.outdir(o, "C2", 1, "new"), Path("/o/c2/seed01"))
        self.assertEqual(P2.outdir(o, "C3", 10, "old"), Path("/o/c3/old/seed10"))

    def test_a_worktree_not_at_e564b5d_is_refused(self):
        self.assertTrue(any("is not at e564b5d" in p for p in P2.old_problems(ROOT, ROOT)))


class FakeF:
    def __init__(self, quiet_failed=(), refused=()):
        self.E = types.SimpleNamespace(refused=lambda env: list(refused))
        self.quiet_failed, self.gated, self.launched = list(quiet_failed), [], []

    def gate(self, invs, batch):
        self.gated.append(list(invs))

    def quiet_conditions(self, version):
        return self.quiet_failed, {"utc": "t", "version": version, "memavail_kb": 1, "other_users_share": 0.0}

    def launch(self, inv, out, logdir):
        self.launched.append((inv, out, logdir.is_dir()))
        return 0


class Execute(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.out = Path(t.name) / "p"
        self.ran = []

    def step(self, name, rc=0, then=None):
        def run():
            self.ran.append(name)
            if then:
                then()
            return rc
        return (name, run)

    def progress(self):
        return (self.out / "progress.tsv").read_text()

    def test_a_good_period_runs_every_step_and_says_so(self):
        f = FakeF()
        self.assertEqual(P1.execute(f, self.out, [self.step("a"), self.step("b")], ["g"]), 0)
        self.assertEqual((self.ran, f.gated), (["a", "b"], [["g"]]))
        self.assertIn("period done", self.progress())
        self.assertTrue((self.out / "DONE").exists())
        self.assertIn("lg1_period1.py", (self.out / "launcher.txt").read_text())

    def test_quiet_conditions_that_fail_start_nothing(self):
        self.assertEqual(P1.execute(FakeF(["other users use 0.08"]), self.out, [self.step("a")], []), 1)
        self.assertEqual(self.ran, [])
        self.assertIn("not started\tquiet conditions: other users use 0.08", self.progress())
        self.assertTrue((self.out / "DONE").exists())

    def test_a_refused_environment_or_a_problem_starts_nothing_and_skips_the_dry_runs(self):
        f = FakeF(refused=["PYTHONPATH"])
        self.assertEqual(P1.execute(f, self.out, [self.step("a")], ["g"], ["old worktree"]), 1)
        self.assertEqual((self.ran, f.gated), ([], []))
        self.assertIn("old worktree; caller environment: PYTHONPATH", self.progress())

    def test_stop_ends_the_period_before_the_next_step(self):
        P1.execute(FakeF(), self.out, [self.step("a", then=lambda: (self.out / "STOP").write_text("snapshot 3\n")),
                                       self.step("b")], [])
        self.assertEqual(self.ran, ["a"])
        self.assertIn("stopped\tsnapshot 3", self.progress())

    def test_a_runner_that_fails_ends_the_period(self):
        self.assertEqual(P1.execute(FakeF(), self.out, [self.step("a", rc=2), self.step("b")], []), 1)
        self.assertEqual(self.ran, ["a"])
        self.assertIn("stopped\ta exited 2", self.progress())

    def test_an_existing_directory_is_never_reused(self):
        self.out.mkdir()
        with self.assertRaises(FileExistsError):
            P1.execute(FakeF(), self.out, [self.step("a")], [])
        self.assertEqual(self.ran, [])

    def test_the_log_directory_exists_before_a_runner_is_launched(self):
        f = FakeF()
        P1.execute(f, self.out, [("x", P1.new_runner(f, "inv", self.out / "seed01/r3", self.out / "seed01/logs"))], [])
        self.assertEqual(f.launched, [("inv", self.out / "seed01/r3", True)])


if __name__ == "__main__":
    unittest.main()
