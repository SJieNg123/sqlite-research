"""tools/lg1_reports.py on synthetic run_r3 outputs."""
import csv
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import lg1_reports as R  # noqa: E402

HEAD = ["run", "attempt", "rc", "w", "seed", "setting", "config", "arm", "rep", "warmup", "valid", "void_reasons", "harness"]


class Tree:
    def __init__(self, root):
        self.root = Path(root)
        self.rows = {}

    def run(self, d, run, attempt=1, rc=0, w="A", seed=1, setting="harness", config="a", arm="baseline", rep=1, warmup=0,
            valid=1, reasons="", harness="h1", log="", cum=None):
        a = self.root / d / "runs" / run / f"attempt-{attempt}"
        a.mkdir(parents=True, exist_ok=True)
        (a / "run-1.log").write_text(log)
        if cum is not None:
            (a / "timeline.csv").write_text("op_no,t_end_ns\n" + "".join(f"{m},{cum(m)}\n" for m in range(1, 101)))
        self.rows.setdefault(d, []).append([run, attempt, rc, w, seed, setting, config, arm, rep, warmup, valid, reasons, harness])

    def write(self):
        for d, rows in self.rows.items():
            with open(self.root / d / "index.tsv", "w", newline="") as f:
                csv.writer(f, delimiter="\t", lineterminator="\n").writerows([HEAD, *rows])


class Smoke(unittest.TestCase):
    def test_counts_reasons_wake_up_and_u_w200_fields(self):
        with tempfile.TemporaryDirectory() as t:
            tr = Tree(t)
            wake = lambda us: f"dispatch_ns fg_end=0 helper_wake={us * 1000} helper_start=5 helper_end=9\n"  # noqa: E731
            tr.run("c2/seed01", "r1", config="b100", arm="Dump hybrid", log=wake(10))
            tr.run("c2/seed01", "r2", config="b100", arm="Dump hybrid", log=wake(30), valid=0, reasons="lead")
            tr.run("c2/seed01", "r3", attempt=1, config="b100", arm="Dump hybrid", log=wake(999), valid=0, reasons="load_during")
            tr.run("c2/seed01", "r3", attempt=2, config="b100", arm="Dump hybrid", log=wake(20))
            tr.run("c2/seed02", "r4", config="u_w200", arm="Skel lead L=0us",
                   log=wake(7) + "dispatch post_spin_wait_ms=200 timeline_ops=100\ndispatch_cpu_stat M=100 nr_periods=0 cpu_max=max 100000 (t0)\n")
            tr.run("c2/seed02", "r5", config="u_w200", arm="Skel lead L=0us", rc=1, valid=0, log="")
            tr.write()
            rows = {(r[0], r[1]): r for r in R.smoke(Path(t))[1:]}
            self.assertEqual(rows[("b100", "Dump hybrid")], ("b100", "Dump hybrid", 2, 1, "lead=1", "20.0", "10.0", "30.0", "", ""))
            self.assertEqual(rows[("u_w200", "Skel lead L=0us")], ("u_w200", "Skel lead L=0us", 1, 1, "rc=1", "7.0", "7.0", "7.0", "200,?", "(none),max"))
            head = (Path(t) / "smoke_report.tsv").read_text().splitlines()[0].split("\t")
            self.assertIn("configured_idle_ms_not_measured", head, "LG1-amend1 c: the configured sleep, said so")


class Guardrail4(unittest.TestCase):
    def tree(self, t, ratio, harness_new="h1"):
        tr = Tree(t)
        for s in range(1, 11):
            for runner, k in (("old", 1.0), ("new", None)):
                for arm, r in (("baseline", ratio), ("Dump serial-chunked", 1.0)):
                    for rep in (0, 1, 2, 3):
                        f = k if k is not None else r
                        tr.run(f"c3/{runner}/seed{s:02d}", f"{arm}-{s}-{rep}", seed=s, arm=arm, rep=rep, warmup=int(rep == 0),
                               harness=harness_new if runner == "new" else "h1",
                               cum=lambda m, f=f, s=s, rep=rep: int(1000 * m * (1 + s / 100) * f * (5 if rep == 0 else 1 + rep / 1000)))
                tr.run(f"c3/old/seed{s:02d}", f"void-{s}", seed=s, arm="baseline", rep=4, valid=0, reasons="cold",
                       cum=lambda m: 10 ** 12)
        tr.write()

    def test_a_two_percent_difference_passes_and_ten_percent_fails(self):
        with tempfile.TemporaryDirectory() as t:
            self.tree(t, 1.02)
            report = R.guardrail4(Path(t))
            self.assertEqual(report[-1][-1], "yes")
            with open(Path(t) / "guardrail4_cells.tsv", newline="") as f:
                cells = list(csv.DictReader(f, delimiter="\t"))
            self.assertEqual(len(cells), 4)                    # 2 arms x M in {1, 100}
            b = next(c for c in cells if c["arm"] == "baseline" and c["M"] == "1")
            self.assertAlmostEqual(float(b["mean_d"]), 0.02, delta=1e-3, msg="warmups and void runs are not read")
        with tempfile.TemporaryDirectory() as t:
            self.tree(t, 1.10)
            report = R.guardrail4(Path(t))
            self.assertEqual(report[-1][-1], "no")
            self.assertEqual(report[1][0], "a")
            self.assertAlmostEqual(float(report[1][3]), 0.10, delta=1e-3)

    def test_the_boundary_is_inclusive_as_in_r3_binary_ab(self):
        self.assertTrue(R.inside(-0.05, 0.05))
        self.assertFalse(R.inside(-0.0501, 0.0))
        self.assertFalse(R.inside(0.0, 0.0501))

    def test_two_harness_builds_stop_the_report(self):
        with tempfile.TemporaryDirectory() as t:
            self.tree(t, 1.0, harness_new="h2")
            with self.assertRaises(SystemExit):
                R.guardrail4(Path(t))
            self.assertFalse((Path(t) / "guardrail4_report.tsv").exists())

    def test_the_report_holds_ranges_per_configuration_only(self):
        with tempfile.TemporaryDirectory() as t:
            self.tree(t, 1.02)
            R.guardrail4(Path(t))
            head = (Path(t) / "guardrail4_report.tsv").read_text().splitlines()[0].split("\t")
            self.assertEqual(head, ["config", "cells", "mean_d_min", "mean_d_max", "ci_lo_min", "ci_hi_max", "passes"])


if __name__ == "__main__":
    unittest.main()
