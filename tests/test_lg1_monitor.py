"""tools/lg1_monitor.py (LG1-amend2 b): who counts as load on the 16 CPUs and the 5% rule, on made-up
scans; and tools/lg1_c1_wall.py's choice of which invocation's time counts."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import lg1_c1_wall as W  # noqa: E402
import lg1_monitor as M  # noqa: E402

CPUS = {*range(8, 16), *range(24, 32)}


def t(uid, ppid, ticks, cpu=10, comm="x"):
    return {"uid": uid, "ppid": ppid, "comm": comm, "ticks": ticks, "cpu": cpu}


class Classify(unittest.TestCase):
    SCAN = {(1, 1): t(0, 0, 0), (2, 2): t(0, 0, 0), (40, 40): t(0, 2, 0),        # init, kthreadd, a kworker
            (100, 100): t(2003, 1, 0), (101, 101): t(0, 100, 0), (102, 102): t(0, 101, 0),   # harness, sudo, drop-caches
            (200, 200): t(0, 1, 0), (300, 300): t(1500, 1, 0), (301, 302): t(1500, 300, 0)}  # cron job, another user

    def test_sjie_and_everything_it_started_is_own_even_as_root(self):
        k = M.classify(self.SCAN)
        self.assertEqual((k[100], k[101], k[102]), ("own", "own", "own"))

    def test_kernel_threads_are_kernel(self):
        k = M.classify(self.SCAN)
        self.assertEqual((k[2], k[40]), ("kernel", "kernel"))

    def test_root_and_other_users_are_foreign(self):
        k = M.classify(self.SCAN)
        self.assertEqual((k[1], k[200], k[300], k[301]), ("foreign",) * 4)

    def test_a_loop_in_ppid_does_not_hang(self):
        self.assertEqual(M.classify({(5, 5): t(1500, 6, 0), (6, 6): t(1500, 5, 0)}), {5: "foreign", 6: "foreign"})


class Window(unittest.TestCase):
    def share(self, a, b, T=5.0):
        return M.window(a, b, CPUS, T, 100)

    def test_root_load_on_a_measurement_cpu_counts(self):
        a = {(200, 200): t(0, 1, 0)}
        b = {(200, 200): t(0, 1, 30)}                  # 0.3 s in 5 s: 6% of one CPU
        share, kernel, top = self.share(a, b)
        self.assertAlmostEqual(share, 0.06)
        self.assertEqual(top, [("root", "x", 0.06)])
        self.assertEqual(M.row(0, 5, share, kernel, 0.0, 0.0, top).split("\t")[3], "0")

    def test_under_five_percent_passes_and_five_fails(self):
        for ticks, ok in ((24, "1"), (25, "0")):
            share, kernel, top = self.share({(300, 300): t(1500, 1, 0)}, {(300, 300): t(1500, 1, ticks)})
            self.assertEqual(M.row(0, 5, share, kernel, 0.0, 0.0, top).split("\t")[3], ok, ticks)

    def test_off_the_measurement_cpus_is_not_counted(self):
        self.assertEqual(self.share({(300, 300): t(1500, 1, 0, cpu=3)}, {(300, 300): t(1500, 1, 100, cpu=3)})[0], 0)

    def test_a_thread_that_moved_off_still_counts_if_it_was_on_at_either_scan(self):
        self.assertAlmostEqual(self.share({(300, 300): t(1500, 1, 0, cpu=12)}, {(300, 300): t(1500, 1, 50, cpu=3)})[0], 0.1)

    def test_a_thread_that_started_in_the_window_counts_whole(self):
        self.assertAlmostEqual(self.share({}, {(300, 301): t(1500, 1, 40)})[0], 0.08)

    def test_own_is_not_counted_and_kernel_is_recorded_apart(self):
        a = {(100, 100): t(2003, 1, 0), (101, 101): t(0, 100, 0), (40, 40): t(0, 2, 0)}
        b = {(100, 100): t(2003, 1, 400), (101, 101): t(0, 100, 50), (40, 40): t(0, 2, 20)}
        share, kernel, top = self.share(a, b)
        self.assertEqual((share, top), (0, []))
        self.assertAlmostEqual(kernel, 0.04)

    def test_the_row_names_no_user_and_is_one_line_whatever_the_comm(self):
        comm = "make\tx;y\nz\r"
        share, kernel, top = self.share({(300, 300): t(1500, 1, 0, comm=comm)}, {(300, 300): t(1500, 1, 60, comm=comm)})
        line = M.row(1.0, 6.0, share, kernel, 0.0, 0.0, top)
        self.assertEqual((line.count("\t"), line.count("\n"), line.count("\r")), (8, 1, 0))
        self.assertEqual(line.rstrip("\n").split("\t")[8], "other user:make x y z :0.120")


class Bound(unittest.TestCase):
    STAT = "cpu  1 2 3 4\ncpu3 100 0 0 900 0 0 0 0 0 0\ncpu8 {u} {n} {s} 9000 {io} {irq} {sirq} {st} 0 0\ncpu24 10 0 5 9000 0 0 0 0 0 0\n"
    SCHED = "version 17\ntimestamp 1\ncpu3 0 0 0 0 0 0 7000000000 0 0\ndomain0 ff 1 2 3\ncpu8 0 0 0 0 0 0 {ns} 0 0\ncpu24 0 0 0 0 0 0 500000000 0 0\n"

    def stat(self, u=0, n=0, s=0, io=0, irq=0, sirq=0, st=0):
        return self.STAT.format(u=u, n=n, s=s, io=io, irq=irq, sirq=sirq, st=st)

    def test_stat_busy_is_user_nice_system_steal_of_the_cpus_only(self):
        self.assertEqual(M.stat_busy_s(self.stat(u=100, n=10, s=20, io=500, irq=7, sirq=9, st=3), CPUS, 100), (133 + 15) / 100)

    def test_sched_busy_is_field_seven_of_the_cpus_only(self):
        self.assertAlmostEqual(M.sched_busy_s(self.SCHED.format(ns=2_000_000_000), CPUS), 2.5)

    def test_short_foreign_processes_the_scan_missed_fail_the_window(self):
        low = M.bound(4.3, 0.0, 0.0, 0.0, 5.0)            # 4.3 s busy on the 16 CPUs; nothing of ours, the scan saw none
        self.assertAlmostEqual(low, 0.86)
        self.assertEqual(M.row(0, 5, 0.0, 0.0, low, low, []).split("\t")[3], "0")

    def test_the_launcher_slice_kernel_threads_and_sjie_threads_seen_there_are_taken_off(self):
        self.assertAlmostEqual(M.bound(4.3, 3.6, 0.3, 0.04, 5.0), (4.3 - 0.2 - 3.6 - 0.3) / 5.0)

    def test_the_bound_is_the_smaller_of_stat_and_schedstat(self):
        for st, sc, ok in ((0.06, 0.002, "1"), (0.002, 0.06, "1"), (0.06, 0.05, "0"), (0.049, 0.049, "1")):
            f = M.row(0, 5, 0.0, 0.0, st, sc, []).split("\t")
            self.assertEqual((f[3], f[5]), (ok, f"{min(st, sc):.4f}"), (st, sc))

    def test_own_outside_counts_sjie_threads_outside_the_slice_seen_on_the_cpus(self):
        a = {(100, 100): t(2003, 1, 0, cpu=9), (101, 101): t(2003, 1, 0, cpu=3), (102, 102): t(2003, 1, 0, cpu=9),
             (300, 300): t(1500, 1, 0, cpu=9)}
        b = {(100, 100): t(2003, 1, 50, cpu=3), (101, 101): t(2003, 1, 70, cpu=3), (102, 102): t(2003, 1, 40, cpu=9),
             (300, 300): t(1500, 1, 90, cpu=9)}
        self.assertAlmostEqual(M.own_outside_s(a, b, CPUS, 100, outside={100, 101, 300}), 0.5,
                               "100 was on CPU 9 at a scan; 101 never was; 102 is in the slice; 300 is not sjie's")


class InvocationWalls(unittest.TestCase):
    def test_a_void_invocation_gives_way_to_its_rerun(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "progress.tsv"
            p.write_text("2026-12-26T10:00:00Z\tinvocation start\t1\tC1 s01/r3\n"
                         "2026-12-26T10:10:00Z\tinvocation end\t1\tC1 s01/r3\trc=0\n"
                         "2026-12-26T10:10:05Z\tinvocation void\t1\tC1 s01/r3\ta check failed\n"
                         "2026-12-26T10:30:00Z\tinvocation start\t1\tC1 s01/r3\n"
                         "2026-12-26T10:37:00Z\tinvocation end\t1\tC1 s01/r3\trc=0\n"
                         "2026-12-26T10:37:05Z\tinvocation ok\t1\tC1 s01/r3\n"
                         "2026-12-26T10:37:05Z\tinvocation start\t2\tC4 s01/E\n")
            self.assertEqual(W.invocation_walls(p), {"C1 s01/r3": 420.0})


if __name__ == "__main__":
    unittest.main()
