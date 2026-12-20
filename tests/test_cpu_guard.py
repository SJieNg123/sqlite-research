"""scripts/cpu_guard.py on a fake /proc tree, and the gate in run_one / run_baseline.

Offender rules: a process of another uid, not a kernel thread, busy for at least the share
threshold between two scans, whose last CPU is in 8-15. The second scan is produced by the
`sleep` hook rewriting the fake stat files, so the code under test reads real files twice.
Not reached: the raw.csv writer inside cmd_run (emit is nested in a command that needs the
databases); its columns are checked only through the dict run_one attaches.
Run: python3 -m unittest tests.test_cpu_guard
"""
import functools
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import cpu_guard as G  # noqa: E402
import run_experiment as R  # noqa: E402

ME = os.getuid()
OTHER = ME + 1
TICKS = G.CLK_TCK * 0.1   # ticks in the default 0.1 s window at 100% of one CPU


def stat_line(pid, comm, cpu, utime, flags=0):
    f = ["0"] * 50
    f[0] = "S"
    f[6] = str(flags)
    f[11] = str(utime)
    f[12] = "0"
    f[36] = str(cpu)
    return f"{pid} ({comm}) " + " ".join(f)


class FakeProc:
    """pid -> (uid, comm, cpu, utime, flags) for each process's main thread (tid = pid), and
    threads: tid -> (pid, cpu, utime) for extra worker threads. Each thread gets
    /proc/<pid>/task/<tid>/stat. sleep() advances utime by `busy[id]` ticks (a pid or a tid)."""

    def __init__(self, procs, busy, threads=None):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.procs, self.busy, self.threads = dict(procs), busy, dict(threads or {})
        self.cpu_stat = {n: (100, 0, 100, 800, 0, 0, 0, 0) for n in range(32)}
        (self.root / "loadavg").write_text("1.50 2.50 3.50 2/300 999\n")
        self.write()

    def write(self):
        lines = [f"cpu{n} " + " ".join(map(str, v)) for n, v in self.cpu_stat.items()]
        (self.root / "stat").write_text("cpu 0 0 0 0 0 0 0 0\n" + "\n".join(lines) + "\nintr 0\n")
        for pid, (uid, comm, cpu, ut, fl) in self.procs.items():
            d = self.root / str(pid)
            d.mkdir(exist_ok=True)
            (d / "stat").write_text(stat_line(pid, comm, cpu, ut, fl))
            (d / "task" / str(pid)).mkdir(parents=True, exist_ok=True)
            (d / "task" / str(pid) / "stat").write_text(stat_line(pid, comm, cpu, ut, fl))
        for tid, (pid, cpu, ut) in self.threads.items():
            uid, comm, _cpu, _ut, fl = self.procs[pid]
            (self.root / str(pid) / "task" / str(tid)).mkdir(parents=True, exist_ok=True)
            (self.root / str(pid) / "task" / str(tid) / "stat").write_text(stat_line(tid, comm, cpu, ut, fl))

    def sleep(self, _s):
        for i, dt in self.busy.items():
            if i in self.threads:
                pid, cpu, ut = self.threads[i]
                self.threads[i] = (pid, cpu, ut + dt)
            else:
                u = self.procs[i]
                self.procs[i] = (u[0], u[1], u[2], u[3] + dt, u[4])
        self.write()

    def owner(self, d):
        return self.procs[int(d.name)][0]

    def foreign(self, **kw):
        return G.foreign(0.1, self.root, sleep=self.sleep, owner_of=self.owner, **kw)


def names(offenders):
    return sorted(o["comm"] for o in offenders)


class Foreign(unittest.TestCase):
    def tree(self, procs, busy, threads=None):
        t = FakeProc(procs, busy, threads)
        self.addCleanup(t.dir.cleanup)
        return t

    def busy_tree(self):
        procs = {
            10: (OTHER, "other_on_9", 9, 0, 0),
            11: (OTHER, "other_on_3", 3, 0, 0),
            12: (OTHER, "kworker", 9, 0, G.PF_KTHREAD),
            13: (ME, "mine", 9, 0, 0),
            14: (OTHER, "idle_ish", 9, 0, 0),
            15: (OTHER, "we ird) (name", 10, 0, 0),
        }
        busy = {10: 8, 11: 8, 12: 8, 13: 8, 14: 0, 15: 8}
        return self.tree(procs, busy)

    def test_only_a_busy_foreign_user_process_on_the_measurement_cpus_is_an_offender(self):
        off, _, _ = self.busy_tree().foreign()
        self.assertEqual(names(off), ["other_on_9", "we ird) (name"])

    def test_offender_fields(self):
        off, _, _ = self.busy_tree().foreign()
        o = next(o for o in off if o["pid"] == 10)
        self.assertEqual((o["cpu"], o["share"]), (9, round(8 / TICKS, 3)))
        self.assertIsInstance(o["user"], str)

    def test_comm_with_spaces_and_parentheses_is_parsed(self):
        off, _, _ = self.busy_tree().foreign()
        o = next(o for o in off if o["pid"] == 15)
        self.assertEqual((o["comm"], o["cpu"]), ("we ird) (name", 10))

    def test_a_busy_worker_thread_on_the_measurement_cpus_is_an_offender_whatever_its_main_thread(self):
        t = self.tree({50: (OTHER, "srb", 3, 0, 0)}, {51: 8}, threads={51: (50, 9, 0), 52: (50, 4, 0)})
        off, _, _ = t.foreign()
        self.assertEqual([(o["pid"], o["tid"], o["cpu"]) for o in off], [(50, 51, 9)])
        t2 = self.tree({60: (OTHER, "srb", 9, 0, 0)}, {61: 8}, threads={61: (60, 4, 0)})
        self.assertEqual(t2.foreign()[0], [])

    def test_share_just_under_the_threshold_is_not_an_offender(self):
        t = self.tree({20: (OTHER, "x", 9, 0, 0)}, {20: 1})
        self.assertEqual(t.foreign(min_share=0.11)[0], [])
        self.assertEqual(names(t.foreign(min_share=0.05)[0]), ["x"])

    def test_process_born_between_scans_is_ignored(self):
        t = self.tree({}, {})
        real = t.sleep

        def sleep(s):
            t.procs[30] = (OTHER, "newborn", 9, 99, 0)
            real(s)
        self.assertEqual(G.foreign(0.1, t.root, sleep=sleep, owner_of=t.owner)[0], [])

    def test_real_owner_lookup_uses_st_uid(self):
        t = self.tree({40: (ME, "mine", 9, 0, 0)}, {40: 8})
        sleep = t.sleep
        self.assertEqual(G.foreign(0.1, t.root, sleep=sleep)[0], [])
        with mock.patch.object(G.os, "getuid", return_value=ME + 5):
            t2 = self.tree({40: (ME, "theirs", 9, 0, 0)}, {40: 8})
            self.assertEqual(names(G.foreign(0.1, t2.root, sleep=t2.sleep)[0]), ["theirs"])


class Snapshots(unittest.TestCase):
    def test_snapshot_reads_busy_and_total_of_the_measurement_cpus(self):
        t = FakeProc({}, {})
        self.addCleanup(t.dir.cleanup)
        s = G.snapshot(t.root)
        self.assertEqual(s["loadavg"], "1.50 2.50 3.50")
        self.assertEqual(sorted(s["cpu"]), list(range(8, 16)))
        self.assertEqual(s["cpu"][8], (200, 1000))   # 1000 total, idle 800, iowait 0

    def test_util_mean_and_max(self):
        z = {"loadavg": "", "cpu": {n: (0, 0) for n in G.CPUS}}
        s1 = {"loadavg": "", "cpu": {n: (0, 100) for n in G.CPUS}}
        s1["cpu"][8] = (100, 100)
        s1["cpu"][9] = (50, 100)
        self.assertEqual(G.util(z, s1), (0.188, 1.0))

    def test_util_counts_a_cpu_with_no_elapsed_ticks_as_idle(self):
        s = {"loadavg": "", "cpu": {n: (5, 10) for n in G.CPUS}}
        self.assertEqual(G.util(s, s), (0.0, 0.0))


class Gating(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.t = FakeProc({50: (OTHER, "hog", 9, 0, 0)}, {50: 8})
        self.addCleanup(self.t.dir.cleanup)

    def sleep(self, s):
        self.now += s
        self.t.sleep(s)

    def gate(self, **kw):
        return G.gate(proc=self.t.root, sleep=self.sleep, clock=lambda: self.now,
                      owner_of=self.t.owner, **kw)

    def test_clear_at_once_waits_zero(self):
        self.t.busy = {}
        g = self.gate()
        self.assertEqual((g.clear, g.waited_s, g.offenders), (True, 0.0, []))

    def test_clear_after_three_polls(self):
        polls = []
        real = self.sleep

        def sleep(s):
            real(s)
            if s == 5:
                polls.append(s)
                if len(polls) == 3:
                    self.t.busy = {}
        self.sleep = sleep
        g = self.gate()
        self.assertEqual((g.clear, len(polls)), (True, 3))
        self.assertAlmostEqual(g.waited_s, 15.3)   # three polls plus the three windows after them

    def test_never_clear_gives_up_before_passing_the_limit(self):
        g = self.gate(max_wait_s=600)
        self.assertFalse(g.clear)
        self.assertLessEqual(g.waited_s, 600)
        self.assertGreater(g.waited_s, 590)
        self.assertEqual(names(g.offenders), ["hog"])

    def test_before_holds_the_last_window_for_util(self):
        self.t.busy = {}
        g = self.gate()
        self.assertEqual(len(g.before), 2)
        self.assertEqual(len(G.util(*g.before)), 2)

    def test_record_after_is_a_fresh_window_not_the_gate_window(self):
        self.t.busy = {}
        g = self.gate()

        def sleep(_s):
            u, *rest = self.t.cpu_stat[8]
            self.t.cpu_stat[8] = (u + 100, *rest)
            self.t.write()
        rec = G.record(g, self.t.root, sleep=sleep)
        self.assertEqual((rec["cpu8_15_util_before"], rec["cpu8_15_util_before_max"]), ("0.000", "0.000"))
        self.assertEqual((rec["cpu8_15_util_after"], rec["cpu8_15_util_after_max"]), ("0.125", "1.000"))

    def test_record_fields(self):
        self.t.busy = {}
        g = self.gate()
        rec = G.record(g, self.t.root, sleep=self.t.sleep)
        self.assertEqual(tuple(rec), G.GUARD_FIELDS)
        self.assertEqual((rec["load_before"], rec["load_after"], rec["foreign_wait_s"]),
                         ("1.50 2.50 3.50", "1.50 2.50 3.50", "0.0"))
        self.assertTrue(all(isinstance(v, str) for v in rec.values()))


class BenchLock(unittest.TestCase):
    def test_cpus_match_bench_lock_sh(self):
        m = re.search(r"^CPUS=(\d+)-(\d+)$", (ROOT / "scripts/bench_lock.sh").read_text(), re.M)
        self.assertEqual(G.CPUS, tuple(range(int(m[1]), int(m[2]) + 1)))


def failing_gate():
    off = [{"pid": 7, "tid": 8, "user": "bob", "comm": "srb_holdout", "share": 0.9, "cpu": 12}]
    return G.Gate(False, 600.0, off, ())


class RunnerGate(unittest.TestCase):
    ARGS = SimpleNamespace(warm_cpu_ms=0, cpu=10, deliver_sleep_ms=0)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.recdir = Path(self.tmp.name)
        self.t = FakeProc({}, {})
        self.addCleanup(self.t.dir.cleanup)

    def call(self, which):
        if which == "one":
            return R.run_one("db", "wl", "hot", "fadvise", self.recdir, self.ARGS)
        return R.run_baseline("db", "wl", self.recdir, self.ARGS)

    def test_failed_gate_voids_the_run_without_running_anything(self):
        for which in ("one", "baseline"):
            with self.subTest(which), \
                    mock.patch.object(R.cpu_guard, "gate", failing_gate), \
                    mock.patch.object(R.subprocess, "run", side_effect=AssertionError("ran")), \
                    mock.patch.object(R, "write_deliver_script", side_effect=AssertionError("wrote")):
                self.assertIsNone(self.call(which))
        lines = (self.recdir / "foreign_void.tsv").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        ts, reason, waited, offs = lines[0].split("\t")
        self.assertEqual((reason, waited, offs), ("foreign_load", "600.0", "7/8:bob:srb_holdout:0.9:12"))
        self.assertRegex(ts, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_clear_gate_runs_and_attaches_the_guard_fields(self):
        clear = G.Gate(True, 0.0, [], (G.snapshot(self.t.root),) * 2)
        done = SimpleNamespace(stderr="", stdout="")
        rec = functools.partial(G.record, proc=self.t.root, sleep=lambda s: None)
        deliver = self.recdir / "deliver.sh"
        deliver.write_text("")
        for which in ("one", "baseline"):
            with self.subTest(which), \
                    mock.patch.object(R.cpu_guard, "gate", lambda: clear), \
                    mock.patch.object(R.cpu_guard, "record", rec), \
                    mock.patch.object(R, "write_deliver_script", return_value=str(deliver)), \
                    mock.patch.object(R, "parse_metrics", return_value={"first_query_us": 5.0}), \
                    mock.patch.object(R.subprocess, "run", return_value=done) as run:
                m = self.call(which)
                run.assert_called_once()
                self.assertEqual(tuple(m["guard"]), G.GUARD_FIELDS)
                deliver.write_text("")
        self.assertFalse((self.recdir / "foreign_void.tsv").exists())

    def test_fingerprint_carries_loadavg(self):
        self.assertRegex(R.system_fingerprint(10)["loadavg"], r"^\d+\.\d+ \d+\.\d+ \d+\.\d+$")


if __name__ == "__main__":
    unittest.main()
