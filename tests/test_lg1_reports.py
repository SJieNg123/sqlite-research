"""tools/lg1_reports.py on synthetic run_r3 outputs."""
import csv
import sys
from collections import defaultdict
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import lg1_reports as R  # noqa: E402

HEAD = ["run", "attempt", "rc", "w", "seed", "setting", "config", "arm", "rep", "warmup", "start_utc", "end_utc", "valid",
        "void_reasons", "harness"]
T0 = 1798502400   # 2026-12-29T00:00:00Z


class Tree:
    def __init__(self, root):
        self.root = Path(root)
        self.rows = {}

    def run(self, d, run, attempt=1, rc=0, w="A", seed=1, setting="harness", config="a", arm="baseline", rep=1, warmup=0,
            valid=1, reasons="", harness="h1", log="", cum=None, at=0, took=0):
        a = self.root / d / "runs" / run / f"attempt-{attempt}"
        a.mkdir(parents=True, exist_ok=True)
        (a / "run-1.log").write_text(log)
        if cum is not None:
            (a / "timeline.csv").write_text("op_no,t_end_ns\n" + "".join(f"{m},{cum(m)}\n" for m in range(1, 101)))
        self.rows.setdefault(d, []).append([run, attempt, rc, w, seed, setting, config, arm, rep, warmup, utc(T0 + at),
                                            utc(T0 + at + took), valid, reasons, harness])

    def write(self):
        for d, rows in self.rows.items():
            with open(self.root / d / "index.tsv", "w", newline="") as f:
                csv.writer(f, delimiter="\t", lineterminator="\n").writerows([HEAD, *rows])


def utc(t):
    return R.time.strftime("%Y-%m-%dT%H:%M:%SZ", R.time.gmtime(t))


def monitor(root, start, end, failed=(), step=5.0):
    """Back-to-back windows of step s from T0 + start to T0 + end; one that overlaps a failed interval (s after T0) fails."""
    rows = ["t0\tt1\tshare\tok\tkernel\ttop"]
    t0 = start
    while t0 < end:
        ok = not any(a < t0 + step and b > t0 for a, b in failed)
        rows.append(f"{T0 + t0:.3f}\t{T0 + t0 + step:.3f}\t0\t{int(ok)}\t0\t")
        t0 += step
    (Path(root) / "monitor.tsv").write_text("\n".join(rows) + "\n")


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
    def tree(self, t, ratio, harness_new="h1", seed1_new=None):
        """Seed s's old runner runs from T0 + 100 s to T0 + 110 s, its new runner from + 5 s on."""
        tr = Tree(t)
        for s in range(1, 11):
            for runner, k in (("old", 1.0), ("new", None)):
                for arm, r in (("baseline", ratio), ("Dump serial-chunked", 1.0)):
                    for rep in (0, 1, 2, 3):
                        f = k if k is not None else (seed1_new if s == 1 and seed1_new else r)
                        tr.run(f"c3/{runner}/seed{s:02d}", f"{arm}-{s}-{rep}", seed=s, arm=arm, rep=rep, warmup=int(rep == 0),
                               harness=harness_new if runner == "new" else "h1", at=100 * s + 5 * (runner == "new"), took=1,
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

    def test_the_bootstrap_is_the_registered_one(self):
        with tempfile.TemporaryDirectory() as t:
            self.tree(t, 1.02)
            R.guardrail4(Path(t))
            with open(Path(t) / "guardrail4_cells.tsv", newline="") as f:
                b = next(c for c in csv.DictReader(f, delimiter="\t") if c["arm"] == "baseline" and c["M"] == "1")
            self.assertEqual((b["ci_lo"], b["ci_hi"]), ("0.019501", "0.019848"),
                             "random.Random(20261211), 10,000 resamples, cells in sorted order (written 2026-12-29)")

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


class Sensitivity(Guardrail4):
    """LG1-amend3 d: the same report without the runs a failed or missing monitor window touches."""
    def rows(self, t, name):
        with open(Path(t) / name, newline="") as f:
            return list(csv.DictReader(f, delimiter="\t"))

    def test_runs_under_a_failed_window_are_left_out_of_the_sensitivity_version_only(self):
        with tempfile.TemporaryDirectory() as t:
            self.tree(t, 1.0, seed1_new=2.0)
            monitor(t, 0, 1200, failed=[(105, 106)])
            report = R.guardrail4(Path(t))
            self.assertEqual(report[-1][-1], "no", "the judgement is the main version's, with every valid run")
            sens = self.rows(t, "guardrail4_report_sensitivity.tsv")
            self.assertEqual(sens[-1]["passes"], "yes")
            cells = self.rows(t, "guardrail4_cells_sensitivity.tsv")
            self.assertEqual({c["seeds"] for c in cells}, {"9"})
            ex = {(r["runner"], r["setting"], r["config"], r["arm"]): (r["valid_measured_runs"], r["left_out"], r["share_left_out"])
                  for r in self.rows(t, "guardrail4_excluded.tsv")}
            self.assertEqual(ex, {("new", "harness", "a", "baseline"): ("30", "3", "0.1000"),
                                  ("new", "harness", "a", "Dump serial-chunked"): ("30", "3", "0.1000"),
                                  ("old", "harness", "a", "baseline"): ("30", "0", "0.0000"),
                                  ("old", "harness", "a", "Dump serial-chunked"): ("30", "0", "0.0000")})

    def test_end_utc_is_a_whole_second_so_a_failed_check_within_it_leaves_the_run_out(self):
        with tempfile.TemporaryDirectory() as t:
            self.tree(t, 1.02)
            monitor(t, 0, 1200, failed=[(106.6, 106.9)], step=0.5)
            R.guardrail4(Path(t))
            ex = defaultdict(int)
            for r in self.rows(t, "guardrail4_excluded.tsv"):
                ex[r["runner"]] += int(r["left_out"])
            self.assertEqual(dict(ex), {"new": 6, "old": 0}, "seed 1's new runs end at 106 s, so up to 107 s")

    def test_the_main_version_does_not_change_with_the_monitor(self):
        outs = []
        for failed in ((), [(100, 1100)]):
            with tempfile.TemporaryDirectory() as t:
                self.tree(t, 1.02)
                monitor(t, 0, 1200, failed=failed)
                R.guardrail4(Path(t))
                outs.append([(Path(t) / n).read_text() for n in ("guardrail4_cells.tsv", "guardrail4_report.tsv")])
        self.assertEqual(outs[0], outs[1])

    def test_the_same_runs_give_the_same_numbers_in_both_versions(self):
        with tempfile.TemporaryDirectory() as t:
            self.tree(t, 1.02)
            monitor(t, 0, 1200)
            R.guardrail4(Path(t))
            self.assertEqual((Path(t) / "guardrail4_cells.tsv").read_text(), (Path(t) / "guardrail4_cells_sensitivity.tsv").read_text())

    def test_a_gap_and_the_end_of_the_monitor_leave_runs_out(self):
        with tempfile.TemporaryDirectory() as t:
            self.tree(t, 1.02)
            monitor(t, 0, 500)
            R.guardrail4(Path(t))
            ex = defaultdict(int)
            for r in self.rows(t, "guardrail4_excluded.tsv"):
                ex[r["runner"]] += int(r["left_out"])
            self.assertEqual(dict(ex), {"new": 36, "old": 36}, "seeds 5-10 run at or after the last window's end")

    def test_the_versions_file_says_when_the_judgements_differ(self):
        with tempfile.TemporaryDirectory() as t:
            self.tree(t, 1.0, seed1_new=2.0)
            monitor(t, 0, 1200, failed=[(105, 106)])
            R.guardrail4(Path(t))
            v = {r["version"]: r["passes"] for r in self.rows(t, "guardrail4_versions.tsv")}
            self.assertEqual(v, {"main": "no", "sensitivity": "yes", "judgements_differ": "yes"})
        with tempfile.TemporaryDirectory() as t:
            self.tree(t, 1.02)
            monitor(t, 0, 1200)
            R.guardrail4(Path(t))
            v = {r["version"]: r["passes"] for r in self.rows(t, "guardrail4_versions.tsv")}
            self.assertEqual(v, {"main": "yes", "sensitivity": "yes", "judgements_differ": "no"})

    def test_a_torn_monitor_row_leaves_a_gap_and_the_main_version_still_judges(self):
        with tempfile.TemporaryDirectory() as t:
            self.tree(t, 1.02)
            monitor(t, 0, 1200)
            lines = (Path(t) / "monitor.tsv").read_text().split("\n")
            k = next(i for i, l in enumerate(lines) if l.startswith(f"{T0 + 505}."))
            lines[k] = lines[k][:8]
            (Path(t) / "monitor.tsv").write_text("\n".join(lines))
            self.assertEqual(R.main(["guardrail4", t]), 0)
            ex = defaultdict(int)
            for r in self.rows(t, "guardrail4_excluded.tsv"):
                ex[r["runner"]] += int(r["left_out"])
            self.assertEqual(dict(ex), {"new": 6, "old": 0}, "seed 5's new runs sit in the torn window")

    def test_a_cell_left_with_fewer_than_five_seeds_is_n_a(self):
        for failed, seeds, verdict in (([(200, 610)], "5", "yes"), ([(200, 710)], "4", "n/a")):
            with tempfile.TemporaryDirectory() as t:
                self.tree(t, 1.02)
                monitor(t, 0, 1200, failed=failed)
                R.guardrail4(Path(t))
                cells = self.rows(t, "guardrail4_cells_sensitivity.tsv")
                self.assertEqual({c["seeds"] for c in cells}, {seeds})
                self.assertEqual(self.rows(t, "guardrail4_report_sensitivity.tsv")[-1]["passes"], verdict)

    def test_a_run_in_the_last_passing_window_is_kept(self):
        with tempfile.TemporaryDirectory() as t:
            self.tree(t, 1.02)
            monitor(t, 0, 1007)   # seed 10's new runs end at 1006 s, inside the last window [1005, 1010)
            R.guardrail4(Path(t))
            ex = defaultdict(int)
            for r in self.rows(t, "guardrail4_excluded.tsv"):
                ex[r["runner"]] += int(r["left_out"])
            self.assertEqual(dict(ex), {"new": 0, "old": 0})

    def test_the_main_version_stops_on_a_cell_with_no_seed_of_both_runners_as_it_always_did(self):
        with tempfile.TemporaryDirectory() as t:
            tr = Tree(t)
            for runner, seeds in (("old", (1, 2)), ("new", (3, 4))):
                for s in seeds:
                    tr.run(f"c3/{runner}/seed{s:02d}", f"b-{s}", seed=s, cum=lambda m: 1000 * m)
            tr.write()
            with self.assertRaises(SystemExit):
                R.guardrail4(Path(t))
            self.assertFalse((Path(t) / "guardrail4_report.tsv").exists())

    def test_without_a_monitor_every_cell_is_n_a_and_the_main_version_still_judges(self):
        with tempfile.TemporaryDirectory() as t:
            self.tree(t, 1.02)
            report = R.guardrail4(Path(t))
            self.assertEqual(report[-1][-1], "yes")
            sens = self.rows(t, "guardrail4_report_sensitivity.tsv")
            self.assertEqual([r["passes"] for r in sens], ["n/a", "n/a"])
            self.assertEqual(R.main(["guardrail4", t]), 0)


if __name__ == "__main__":
    unittest.main()
