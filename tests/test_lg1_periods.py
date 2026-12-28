"""tools/lg1_period1.py and tools/lg1_period2.py: what each period runs, in what order, and how a
period starts and stops. No runner is started: launch, gate and the quiet check are stand-ins."""
import os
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

    def test_only_c3_alternating(self):
        self.assertEqual({p for p, _s, _r, _x in self.steps}, {"C3"}, "LG1-amend3 a: no C2")
        c3 = [(s, r) for p, s, r, _x in self.steps]
        self.assertEqual(c3[:4], [(1, "old"), (1, "new"), (2, "new"), (2, "old")])
        self.assertEqual(len(c3), 20)
        self.assertEqual({s for s, _r in c3}, set(range(1, 11)))

    def test_arguments(self):
        for p, s, r, x in self.steps:
            argv = x if r == "old" else x.argv
            self.assertEqual(argv[:6], ["python3", "scripts/run_r3.py", "run", "--seeds", str(s), "--outdir"])
            self.assertEqual(argv[-4:], ["--arms", P2.C3_ARMS, "--reps", "5"])
            if r == "new":
                self.assertEqual(x.id, f"s{s:02d}/r3")

    def test_outdirs(self):
        o = Path("/o")
        self.assertEqual(P2.outdir(o, "C3", 1, "new"), Path("/o/c3/new/seed01"))
        self.assertEqual(P2.outdir(o, "C3", 10, "old"), Path("/o/c3/old/seed10"))

    def test_run_executes_in_record_mode(self):
        seen = {}
        saved = P1.execute, P1.require_lock, sys.argv
        P1.execute = lambda *a, **k: seen.update(k) or 0
        P1.require_lock = lambda fb, prog: None
        try:
            with tempfile.TemporaryDirectory() as t:
                sys.argv = ["lg1_period2.py", "run", str(ROOT), str(ROOT), str(Path(t) / "p2")]
                self.assertEqual(P2.main(), 0)
        finally:
            P1.execute, P1.require_lock, sys.argv = saved
        self.assertIs(seen.get("judged"), False, "LG1-amend3 b: C3 is not judged by the monitor")

    def with_fds(self, files):
        """Open files on fds 8 and 9 of this process for the test, restoring what was there."""
        saved = {}
        for fd, path in files.items():
            try:
                saved[fd] = os.dup(fd)
            except OSError:
                saved[fd] = None
            new = os.open(path, os.O_RDWR | os.O_CREAT)
            os.dup2(new, fd)
            os.close(new)

        def restore():
            for fd, old in saved.items():
                if old is None:
                    os.close(fd)
                else:
                    os.dup2(old, fd)
                    os.close(old)
        self.addCleanup(restore)

    def test_the_old_runner_gets_the_legacy_lock_on_fd_9(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            self.with_fds({8: t / "legacy.lock", 9: t / "new.lock"})
            probe = [sys.executable, "-c", "import os, sys; open(sys.argv[1], 'w').write("
                     "os.readlink('/proc/self/fd/9') + chr(10) + str(os.path.exists('/proc/self/fd/8')))", "{out}"]
            rc = P2.launch_old(t, probe, t / "o" / "seed01", t / "logs")
            self.assertEqual(rc, 0, (t / "logs/old_seed01.err").read_text())
            fd9, has8 = (t / "o/seed01").read_text().split("\n")
            self.assertEqual(fd9, str(t / "legacy.lock"))
            self.assertEqual(has8, "True")
            self.assertEqual(os.readlink("/proc/self/fd/9"), str(t / "new.lock"), "the launcher's own fd 9 is unchanged")

    def test_the_legacy_lock_on_fd_8_is_checked_before_the_start(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            saved = os.environ.get("XDG_RUNTIME_DIR")
            os.environ["XDG_RUNTIME_DIR"] = str(t)
            self.addCleanup(lambda: os.environ.pop("XDG_RUNTIME_DIR") if saved is None else os.environ.update(XDG_RUNTIME_DIR=saved))
            self.with_fds({8: t / "other.lock"})
            (t / "sqlite-research-bench.lock").touch()
            self.assertEqual(P2.legacy_lock_problems(), [f"fd 8 is not {t}/sqlite-research-bench.lock"])
            self.with_fds({8: t / "sqlite-research-bench.lock"})
            self.assertEqual(P2.legacy_lock_problems(), [])

    def test_run_refuses_to_start_without_the_legacy_lock(self):
        seen = []
        saved = P1.execute, P1.require_lock, sys.argv, P2.legacy_lock_problems
        P1.execute = lambda F, out, steps, gate, problems, **k: seen.extend(problems) or 1
        P1.require_lock = lambda fb, prog: None
        P2.legacy_lock_problems = lambda: ["fd 8 is not the legacy lock"]
        try:
            with tempfile.TemporaryDirectory() as t:
                sys.argv = ["lg1_period2.py", "run", str(ROOT), str(ROOT), str(Path(t) / "p2")]
                P2.main()
        finally:
            P1.execute, P1.require_lock, sys.argv, P2.legacy_lock_problems = saved
        self.assertIn("fd 8 is not the legacy lock", seen)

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


class Clock:
    """A fake clock with a fake tools/lg1_monitor.py: time moves only when the launcher sleeps or a
    step runs, and the monitor then appends its back-to-back 5 s windows up to now. A window that
    overlaps a bad interval fails; none is written for a window that overlaps a down interval."""
    def __init__(self, out, start=1000.0, running=True):
        self.out, self.t, self.next, self.running = out, start, start, running
        self.bad, self.down = [], []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s
        self.tick()

    def tick(self):
        if not self.running or not self.out.is_dir():
            self.next = self.t
            return
        log = self.out / "monitor.tsv"
        if not log.exists():
            log.write_text("t0\tt1\tshare\tok\tkernel\ttop\n")
        while self.next + 5 <= self.t:
            t0, t1 = self.next, self.next + 5
            self.next = t1
            if any(a < t1 and b > t0 for a, b in self.down):
                continue
            ok = not any(a < t1 and b > t0 for a, b in self.bad)
            with open(log, "a") as f:
                f.write(f"{t0:.3f}\t{t1:.3f}\t{0.0 if ok else 0.5}\t{int(ok)}\t0\t\n")


class Execute(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.out = Path(t.name) / "p"
        self.clock = Clock(self.out)
        self.cgroup = P1.SLICE + "run-p1.scope"
        self.ran = []

    def execute(self, f, steps, gate=(), problems=(), judged=True):
        return P1.execute(f, self.out, steps, list(gate), problems, clock=self.clock, sleep=self.clock.sleep,
                          cgroup=lambda: self.cgroup, judged=judged)

    def step(self, name, rc=0, then=None, seconds=60):
        d = self.out / "seed01" / name

        def run():
            self.ran.append(name)
            d.mkdir(parents=True, exist_ok=False)
            (d / "rows.tsv").write_text(f"run {self.ran.count(name)}\n")
            if then:
                then()
            self.clock.sleep(seconds)
            return rc
        return (name, run, [d, self.out / "seed01/logs" / f"{name}.out"])

    def progress(self):
        return (self.out / "progress.tsv").read_text()

    def test_a_good_period_runs_every_step_once_and_says_so(self):
        f = FakeF()
        self.assertEqual(self.execute(f, [self.step("a"), self.step("b")], ["g"]), 0)
        self.assertEqual((self.ran, f.gated), (["a", "b"], [["g"]]))
        self.assertIn("invocation ok\t1\ta", self.progress())
        self.assertIn("period done\t0 void invocations rerun", self.progress())
        self.assertTrue((self.out / "DONE").exists())
        self.assertFalse((self.out / "void").exists())
        self.assertIn("lg1_period1.py", (self.out / "launcher.txt").read_text())
        self.assertIn("lg1_monitor.py", (self.out / "launcher.txt").read_text())

    def test_a_failed_check_during_a_step_voids_it_and_it_runs_again_after_ten_quiet_minutes(self):
        def load():
            if self.ran.count("b") == 1:
                self.clock.bad.append((self.clock.t + 10, self.clock.t + 11))
        self.assertEqual(self.execute(FakeF(), [self.step("a"), self.step("b", then=load), self.step("c")]), 0)
        self.assertEqual(self.ran, ["a", "b", "b", "c"])
        voids = (self.out / "voids.tsv").read_text().splitlines()
        self.assertEqual(len(voids), 1)
        utc, k, n, label, why, *_rest, moved = voids[0].split("\t")
        self.assertEqual((k, n, label, moved), ("1", "2", "b", "seed01/b"))
        self.assertTrue(why.startswith("a check failed"))
        self.assertEqual((self.out / "void/1/seed01/b/rows.tsv").read_text(), "run 1\n", "the void run is kept, moved")
        self.assertEqual((self.out / "seed01/b/rows.tsv").read_text(), "run 2\n", "the rerun writes afresh")
        lines = self.progress().splitlines()
        void_at = next(i for i, l in enumerate(lines) if "invocation void\t2\tb" in l)
        self.assertIn("paused", lines[void_at + 1])
        self.assertIn("resumed", lines[void_at + 2])
        self.assertGreaterEqual(float(lines[void_at + 2].split("paused ")[1].split(" s")[0]), 600 - 60)
        self.assertIn("period done\t1 void invocations rerun", self.progress())

    def test_the_pause_lasts_until_ten_minutes_pass_back_to_back(self):
        state = {"n": 0}

        def load():
            state["n"] += 1
            if state["n"] == 1:
                t = self.clock.t
                self.clock.bad += [(t + 10, t + 11), (t + 300, t + 301)]   # a second failure 4 min into the pause
        self.execute(FakeF(), [self.step("a", then=load)])
        lines = self.progress().splitlines()
        resumed = next(l for l in lines if l.split("\t")[1] == "resumed")
        self.assertGreaterEqual(float(resumed.split("paused ")[1].split(" s")[0]), 300 + 600 - 60)
        self.assertEqual(self.ran, ["a", "a"])

    def test_a_gap_in_the_checks_voids_the_step_it_covers(self):
        def down():
            if self.ran.count("a") == 1:
                self.clock.down.append((self.clock.t + 20, self.clock.t + 40))
        self.assertEqual(self.execute(FakeF(), [self.step("a", then=down)]), 0)
        self.assertEqual(self.ran, ["a", "a"])
        self.assertIn("no check from", (self.out / "voids.tsv").read_text())

    def test_a_monitor_that_stops_voids_the_step_and_the_pause_waits_for_it(self):
        def stop_monitor():
            if self.ran.count("a") == 1:
                self.clock.running = False
                self.clock.sleep(100)
                self.clock.running = True
        self.assertEqual(self.execute(FakeF(), [self.step("a", then=stop_monitor)]), 0)
        self.assertEqual(self.ran, ["a", "a"])

    def test_a_launcher_outside_the_slice_starts_nothing(self):
        self.cgroup = "/user.slice/user-2003.slice/session-1.scope"
        self.assertEqual(self.execute(FakeF(), [self.step("a")]), 1)
        self.assertEqual(self.ran, [])
        self.assertIn("not in a scope under " + P1.SLICE, self.progress())

    def test_without_the_monitor_nothing_starts(self):
        self.clock.running = False
        self.assertEqual(self.execute(FakeF(), [self.step("a")]), 1)
        self.assertEqual(self.ran, [])
        self.assertIn("not started\tno window from tools/lg1_monitor.py", self.progress())

    def test_stop_during_a_pause_ends_the_period(self):
        def load_and_stop():
            if self.ran.count("a") == 1:
                self.clock.bad.append((self.clock.t + 10, self.clock.t + 11))
                (self.out / "STOP").write_text("operator\n")
        self.assertEqual(self.execute(FakeF(), [self.step("a", then=load_and_stop), self.step("b")]), 1)
        self.assertEqual(self.ran, ["a"])
        self.assertIn("stopped\toperator", self.progress())

    def test_quiet_conditions_that_fail_start_nothing(self):
        self.assertEqual(self.execute(FakeF(["other users use 0.08"]), [self.step("a")]), 1)
        self.assertEqual(self.ran, [])
        self.assertIn("not started\tquiet conditions: other users use 0.08", self.progress())
        self.assertTrue((self.out / "DONE").exists())

    def test_a_refused_environment_or_a_problem_starts_nothing_and_skips_the_dry_runs(self):
        f = FakeF(refused=["PYTHONPATH"])
        self.assertEqual(self.execute(f, [self.step("a")], ["g"], ["old worktree"]), 1)
        self.assertEqual((self.ran, f.gated), ([], []))
        self.assertIn("old worktree; caller environment: PYTHONPATH", self.progress())

    def test_stop_ends_the_period_before_the_next_step(self):
        self.execute(FakeF(), [self.step("a", then=lambda: (self.out / "STOP").write_text("snapshot 3\n")), self.step("b")])
        self.assertEqual(self.ran, ["a"])
        self.assertIn("stopped\tsnapshot 3", self.progress())

    def test_a_runner_that_fails_ends_the_period_unfinished(self):
        self.assertEqual(self.execute(FakeF(), [self.step("a", rc=2), self.step("b")]), 1)
        self.assertEqual(self.ran, ["a"])
        self.assertIn("stopped\ta exited 2", self.progress())
        self.assertNotIn("period done", self.progress(), "tools/lg1_thresholds.py refuses such a period")

    def test_a_launcher_that_dies_leaves_the_period_unfinished(self):
        def die():
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.execute(FakeF(), [self.step("a", then=die)])
        self.assertTrue((self.out / "DONE").exists())
        self.assertNotIn("period done", self.progress())

    def test_record_mode_runs_each_step_once_whatever_the_checks_say(self):
        load = lambda: self.clock.bad.append((self.clock.t, self.clock.t + 30))  # noqa: E731
        f = FakeF(["other users use 0.08"])
        self.assertEqual(self.execute(f, [self.step("a"), self.step("b", then=load), self.step("c")], ["g"], judged=False), 0)
        self.assertEqual((self.ran, f.gated), (["a", "b", "c"], [["g"]]))
        self.assertFalse((self.out / "void").exists())
        self.assertFalse((self.out / "voids.tsv").exists())
        self.assertIn("quiet recorded\tother users use 0.08", self.progress())
        self.assertIn("invocation ok\t2\tb", self.progress())
        self.assertNotIn("paused", self.progress())
        self.assertEqual(len((self.out / "seed01/b/rows.tsv").read_text().splitlines()), 1)
        self.assertIn('"failed": [\n  "other users use 0.08"', (self.out / "quiet_start.json").read_text())

    def test_record_mode_still_needs_the_monitor_the_slice_and_a_clean_start(self):
        self.clock.running = False
        self.assertEqual(self.execute(FakeF(), [self.step("a")], judged=False), 1)
        self.assertIn("no window from tools/lg1_monitor.py", self.progress())
        self.assertEqual(self.ran, [])

    def test_record_mode_outside_the_slice_or_with_a_problem_starts_nothing(self):
        self.cgroup = "/user.slice/user-2003.slice/session-1.scope"
        self.assertEqual(self.execute(FakeF(), [self.step("a")], problems=["old worktree"], judged=False), 1)
        self.assertIn("old worktree", self.progress())
        self.assertIn("not in a scope under", self.progress())
        self.assertEqual(self.ran, [])

    def test_record_mode_stops_on_a_failed_runner(self):
        self.assertEqual(self.execute(FakeF(), [self.step("a", rc=2), self.step("b")], judged=False), 1)
        self.assertEqual(self.ran, ["a"])
        self.assertNotIn("period done", self.progress())

    def test_a_gap_over_the_end_of_a_step_voids_it(self):
        def down():
            if self.ran.count("a") == 1:
                self.clock.down.append((self.clock.t + 50, self.clock.t + 70))   # the step runs 60 s
        self.assertEqual(self.execute(FakeF(), [self.step("a", then=down)]), 0)
        self.assertEqual(self.ran, ["a", "a"])
        self.assertIn("no check from", (self.out / "voids.tsv").read_text())

    def test_an_existing_directory_is_never_reused(self):
        self.out.mkdir()
        with self.assertRaises(FileExistsError):
            self.execute(FakeF(), [self.step("a")])
        self.assertEqual(self.ran, [])

    def test_the_log_directory_exists_before_a_runner_is_launched(self):
        f = FakeF()
        self.execute(f, [("x", P1.new_runner(f, "inv", self.out / "seed01/r3", self.out / "seed01/logs"), [])])
        self.assertEqual(f.launched, [("inv", self.out / "seed01/r3", True)])


class Judging(unittest.TestCase):
    W = [(0.0, 5.0, True), (5.0, 10.0, True), (10.0, 15.0, False), (15.0, 20.0, True), (20.0, 25.0, True)]

    def test_no_verdict_until_a_window_starts_after_the_step(self):
        self.assertIsNone(P1.verdict(self.W, 1, 21))
        self.assertIsNone(P1.verdict([], 1, 2))
        self.assertIsNone(P1.verdict(self.W[:2], 1, 9), "the window after the end may still fail")

    def test_passing_windows_from_start_to_end(self):
        self.assertEqual(P1.verdict(self.W, 1, 9), "")
        self.assertEqual(P1.verdict(self.W, 15.5, 19), "")

    def test_a_failed_window_that_overlaps_the_step(self):
        self.assertTrue(P1.verdict(self.W, 1, 11).startswith("a check failed"))
        self.assertTrue(P1.verdict(self.W, 14, 16).startswith("a check failed"))

    def test_a_failed_window_that_overlaps_the_end_by_a_scan_is_seen_whenever_judged(self):
        k, k1, k2 = (1000.0, 1005.021, True), (1005.0, 1010.021, False), (1010.0, 1015.021, True)
        self.assertIsNone(P1.verdict([k], 1001, 1005.01))
        self.assertIsNone(P1.verdict([k, k1], 1001, 1005.01))
        self.assertTrue(P1.verdict([k, k1, k2], 1001, 1005.01).startswith("a check failed"))

    def test_a_step_that_started_before_the_first_window(self):
        self.assertTrue(P1.verdict(self.W[1:], 1, 9).startswith("no check covers its start"))

    def test_a_gap(self):
        self.assertTrue(P1.verdict([(0.0, 5.0, True), (7.0, 12.0, True), (12.0, 17.0, True)], 1, 11).startswith("no check from"))
        self.assertTrue(P1.verdict([(0.0, 5.0, True), (5.0, 5.4, True), (5.5, 10.0, True), (10.0, 15.0, True)], 1, 9)
                        .startswith("no check from"), "a 0.1 s gap is a gap")

    def test_a_window_longer_than_ten_seconds_is_a_failed_check(self):
        ws = [(0.0, 5.0, True), (5.0, 32.0, True), (32.0, 37.0, True), (37.0, 42.0, True)]
        self.assertTrue(P1.verdict(ws, 1, 36).startswith("a check took 27 s"))
        self.assertEqual(P1.clear_for(ws, 42.0), 10.0, "the long window ends the run of passing checks")

    def test_a_gap_at_the_end_with_the_next_window_after_it(self):
        ws = [(0.0, 5.0, True), (5.0, 10.0, True), (20.0, 25.0, True)]
        self.assertTrue(P1.verdict(ws, 1, 15).startswith("no check from 1970-01-01T00:00:10Z to 1970-01-01T00:00:15Z"))

    def test_clear_for_counts_back_to_back_passing_windows_up_to_now(self):
        self.assertEqual(P1.clear_for(self.W, 25.0), 10.0)
        self.assertEqual(P1.clear_for(self.W[:2], 10.0), 10.0)
        self.assertEqual(P1.clear_for(self.W[:2], 10.0 + P1.STALE_S + 1), 0.0, "a stale monitor clears nothing")
        self.assertEqual(P1.clear_for(self.W[:3], 15.0), 0.0)
        self.assertEqual(P1.clear_for([(0.0, 5.0, True), (6.0, 11.0, True)], 11.0), 5.0, "a gap restarts the count")

    def test_a_line_still_being_written_is_not_read(self):
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "monitor.tsv").write_text("t0\tt1\tshare\tok\tkernel\ttop\n0\t5\t0\t1\t0\t\n5\t10\t0.9")
            self.assertEqual(P1.windows(Path(t)), [(0.0, 5.0, True)])


class StepPaths(unittest.TestCase):
    def test_a_void_step_moves_what_final_batch_launch_wrote(self):
        """The paths of steps_of are where the real final_batch.launch writes: its log files and
        the output directory; void() moves all of them."""
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / "p"
            order = P1.period(P, PLAN)[:1]
            seed, inv, _part = order[0]
            (label, run, paths), = P1.steps_of(F, order, out)

            class Done:
                def __init__(self, argv, **kw):
                    Path(argv[argv.index("--outdir") + 1] if "--outdir" in argv else kw["cwd"]).mkdir(parents=True, exist_ok=True)

                def wait(self):
                    return 0
            real = F.subprocess.Popen
            F.subprocess.Popen = Done
            try:
                self.assertEqual(run(), 0)
            finally:
                F.subprocess.Popen = real
            written = sorted(str(q.relative_to(out)) for q in out.rglob("*") if q.is_file())
            self.assertTrue(written, "launch wrote its log files")
            moved = P1.void(out, 1, paths)
            self.assertEqual(sorted(str(q.relative_to(out)) for q in out.rglob("*") if q.is_file()),
                             sorted(f"void/1/{w}" for w in written))
            stem = f"seed{seed:02d}/logs/{inv.id.replace('/', '_')}"
            self.assertEqual(moved, [f"seed{seed:02d}/{inv.outdir}", f"{stem}.out", f"{stem}.err"])


if __name__ == "__main__":
    unittest.main()
