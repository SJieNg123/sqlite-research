"""Two-way coverage of the final-batch plan by the paper's generators.

tools/final_batch_coverage.py proves it by running the generators (about 660 runs of
tools/regenerate_paper.sh in scratch copies, an hour on twelve cores) and writes
config/final_batch_coverage.json. The fast tests here pin that record to the current plan and
generators, so neither can change without the proof being rerun:

  (b) every cell a generator reads is produced by the plan: the record says the outputs on the
      plan's cells alone are byte-identical to the outputs on all of today's data;
  (a) every plan cell is read by a generator: true except for the cells listed in
      config/final_batch_unread.tsv, which are reported to the PI and stay in the plan until the PI
      decides (dropping an arm changes the context the other arms run in). The test fails when the
      unread set and that list differ in either direction.

FINAL_BATCH_COVERAGE=1 reruns the proof itself and compares it with the record (slow; needs
matplotlib on python3). Run: python3 -m unittest tests.test_final_batch_coverage
"""
import csv
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import final_batch_coverage as C  # noqa: E402
import final_batch_plan as P  # noqa: E402

UNREAD = REPO / "config/final_batch_unread.tsv"
# Plan datasets no generator of tools/regenerate_paper.sh reads today, and why they stay.
WITHOUT_GENERATOR = {
    "aging": "main.tex section 7.4 quotes results/aging_v2 by hand; no generator",
    "r3": "R3's analysis is not written yet (prereg/drafts/R3.md)",
    "readahead": "main.tex section 3 quotes the pilot by hand; no generator",
}


def declared_unread():
    rows = [l.split("\t") for l in UNREAD.read_text().splitlines() if l and not l.startswith("#")]
    return {k: int(runs) for k, runs in rows}


class Record(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rec = json.loads(C.RECORD.read_text())
        cls.groups = {"/".join(k): runs for k, runs in C.plan_groups(P.build()).items()}

    def test_the_record_is_for_this_plan_and_these_generators_and_b_holds(self):
        self.assertEqual(C.stale(self.rec), [])

    def test_a_record_where_b_fails_or_that_is_partial_is_refused(self):
        self.assertTrue(C.stale(dict(self.rec, b_restricted_identical=False, b_restricted_diff=["paper/tables/ablation.tex"])))
        self.assertTrue(C.stale(dict(self.rec, partial=True)))
        self.assertTrue(C.stale(dict(self.rec, plan_hash="0" * 64)))

    def test_b_removed_exactly_what_the_pi_dropped(self):
        removed = self.rec["b_removed_as_outside_plan"]
        kinds = {(k.split("/")[1], "vacuum" if k.split("/")[3] == "vacuum" else k.split("/")[5]) for k in removed["batch"]}
        self.assertEqual(kinds, {("C", "vacuum"), ("A", "async_bulk"), ("D", "async_bulk")})
        self.assertEqual((removed["grace_check"], removed["ram_pressure"]), ([], []))
        self.assertTrue(removed["r1"] and not [k for k in removed["r1"] if "/N1000/B/" in k])

    def test_b_removed_from_the_portability_sources_only_rows_the_plan_has_no_cell_for(self):
        removed = self.rec["b_removed_as_outside_plan"]
        self.assertEqual(set(removed), {ds.name for ds in C.DATASETS})
        rws = {n: ks for n, ks in removed.items() if n.startswith("rws_")}
        self.assertEqual(len(rws), 9)
        self.assertEqual({n for n, ks in rws.items() if ks}, {"rws_matrix", "rws_seeds"}, "the two old main-matrix batches")
        for ks in rws.values():
            for k in ks:
                self.assertEqual(k.split("/")[1], "-", k)

    def test_every_cell_of_the_portability_table_is_a_plan_cell_a_generator_reads(self):
        with open(REPO / C.ANALYSIS / "comparison/effectiveness_ow_vs_workstation.csv") as f:
            cells = [(r["workload"], r["strategy"]) for r in csv.DictReader(f)]
        self.assertEqual(len(cells), 55)
        family = C._plan_family()
        for w, s in cells:
            dataset = "ycsb" if w.startswith("Y") else "batch"
            for strategy, arm in ((s, "async"), ("baseline", "baseline")):
                fam = family[(dataset, w, "orig", strategy, arm)]
                key = f"{dataset}/{fam}/{w}/orig/{strategy}/{arm}/"
                self.assertTrue(self.rec["a_groups"][key]["read"], key)
                self.assertTrue([d for d in self.rec["a_groups"][key]["data"] if d.startswith("rws_")], key)
        self.assertEqual({family[("batch", w, "orig", s, "async")] for w, s in cells if s in P.STRATS_K}, {"K"})

    def test_a_every_plan_group_is_accounted_for(self):
        rec = self.rec
        tested, no_data = set(rec["a_groups"]), set(rec["a_no_data_today"])
        elsewhere = {k for k in self.groups if k.split("/")[0] in rec["a_dataset_without_generator"]}
        self.assertEqual(tested | no_data | elsewhere, set(self.groups))
        self.assertFalse(tested & no_data)
        for k, v in rec["a_groups"].items():
            self.assertEqual(v["runs"], self.groups[k], k)

    def test_a_the_record_was_made_on_todays_directories(self):
        today = {"/".join(k): v for k, v in C.todays_groups(REPO).items()}
        self.assertEqual({k: v["data"] for k, v in self.rec["a_groups"].items()}, {k: today[k] for k in self.rec["a_groups"]})
        self.assertFalse([k for k in self.rec["a_no_data_today"] if k in today])

    def test_a_unread_groups_are_exactly_the_ones_reported(self):
        self.assertEqual({k: self.rec["a_groups"][k]["runs"] for k in C.unread(self.rec)}, declared_unread())

    def test_a_groups_without_data_today(self):
        """K's async_win arm was never run, and the head-to-head lp arms' async cell is its warmup
        alone, which leaves no summary row."""
        self.assertEqual(set(self.rec["a_no_data_today"]),
                         {f"batch/K/{w}/orig/{s}/async_win/" for w in P.WL_K for s in P.STRATS_K}
                         | {f"ycsb/ycsb/{w}/orig/{s}/async/" for w in P.YCSB_WORKLOADS for s in P.STRATS_LP})
        k = [g for g in self.rec["a_groups"] if g.split("/")[1] == "K"]
        self.assertEqual(sorted(k), sorted(f"batch/K/{w}/orig/{s}/{a}/" for w in P.WL_K for s in P.STRATS_K for a in ("pread", "async")))

    def test_a_datasets_without_a_generator_are_the_known_gaps(self):
        self.assertEqual(set(self.rec["a_dataset_without_generator"]), set(WITHOUT_GENERATOR))


FIELDS = ("workload", "db", "strategy", "arm", "value")


def write_rows(path, rows, newline="\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(newline.join([",".join(FIELDS)] + [",".join(r) + ",1" for r in rows]) + newline)


def rows_of(path):
    with open(path) as f:
        return [tuple(r[k] for k in FIELDS[:4]) for r in csv.DictReader(f)]


class Sandbox(unittest.TestCase):
    """restrict and withhold on a small tree: the batch, two portability sources, an external
    directory, and files no manifest entry names."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.sb = sb = Path(t.name)
        manifest = {n: {"dir": f"results/{n}", "build_sha": "unknown"} for n in [ds.name for ds in C.DATASETS] + list(C.EXTERNAL)}
        manifest["rws_matrix"]["dir"] = "results/old/matrix"
        (sb / "results").mkdir()
        (sb / "results/manifest.json").write_text(json.dumps(manifest))
        self.raw = sb / "results/batch/seed01/main/raw.csv"
        write_rows(self.raw, [("C", "orig", "2d", "async"), ("C", "orig", "2d", "async_bulk"), ("C", "orig", "2e_K10", "async")])
        self.matrix = sb / "results/old/matrix/summary.csv"
        write_rows(self.matrix, [("C", "orig", "2e_K40", "async"), ("C", "vacuum", "2e_K40", "async"), ("C", "orig", "baseline", "baseline")])
        self.ablation = sb / "results/rws_ablation/seed01/summary.csv"
        write_rows(self.ablation, [("C", "orig", "2d", "async"), ("C", "orig", "2e_K10", "async")])
        self.untouched = sb / "results/rws_ablation/seed02/summary.csv"
        write_rows(self.untouched, [("C", "orig", "2e_K10", "async")], newline="\r\n")
        for f in ("results/old/matrix/raw.csv", "results/old/sibling/summary.csv", "results/old/README", "results/stray/x.csv",
                  "results/NOTES.md", "results/lambda_b2/kept.txt", "results/rws_ablation/uncertainty.csv"):
            (sb / f).parent.mkdir(parents=True, exist_ok=True)
            (sb / f).write_text("x\n")
        self.keep = set(C.plan_groups(P.build()))

    def files(self):
        return sorted(p.relative_to(self.sb / "results").as_posix() for p in (self.sb / "results").rglob("*") if p.is_file())

    def test_a_group_can_have_rows_in_several_directories(self):
        today = C.todays_groups(self.sb)
        self.assertEqual(today[("batch", "A", "C", "orig", "2d", "async", "")], ["batch", "rws_ablation"])
        self.assertEqual(today[("batch", "K", "C", "orig", "2e_K40", "async", "")], ["rws_matrix"])
        self.assertEqual(today[("batch", "-", "C", "vacuum", "2e_K40", "async", "")], ["rws_matrix"])

    def test_restrict_leaves_the_plans_rows_and_the_declared_files(self):
        removed = C.restrict(self.sb, self.keep)
        self.assertEqual(removed["rws_matrix"], [("batch", "-", "C", "vacuum", "2e_K40", "async", "")])
        self.assertEqual(removed["batch"], [("batch", "A", "C", "orig", "2d", "async_bulk", "")])
        self.assertEqual(rows_of(self.matrix), [("C", "orig", "2e_K40", "async"), ("C", "orig", "baseline", "baseline")])
        self.assertEqual(rows_of(self.raw), [("C", "orig", "2d", "async"), ("C", "orig", "2e_K10", "async")])
        self.assertEqual(self.files(), ["batch/seed01/main/raw.csv", "lambda_b2/kept.txt", "manifest.json", "old/matrix/summary.csv",
                                        "rws_ablation/seed01/summary.csv", "rws_ablation/seed02/summary.csv"])
        self.assertFalse((self.sb / "results/stray").exists() or (self.sb / "results/old/sibling").exists())

    def test_withhold_removes_the_group_everywhere_and_rewrites_no_other_file(self):
        before = {p: (self.sb / "results" / p).read_bytes() for p in self.files()}
        C.withhold(self.sb, ("batch", "A", "C", "orig", "2d", "async", ""))
        self.assertEqual(rows_of(self.raw), [("C", "orig", "2d", "async_bulk"), ("C", "orig", "2e_K10", "async")])
        self.assertEqual(rows_of(self.ablation), [("C", "orig", "2e_K10", "async")])
        changed = sorted(p for p in self.files() if (self.sb / "results" / p).read_bytes() != before[p])
        self.assertEqual(changed, ["batch/seed01/main/raw.csv", "rws_ablation/seed01/summary.csv"])


@unittest.skipUnless(os.environ.get("FINAL_BATCH_COVERAGE") == "1", "slow: set FINAL_BATCH_COVERAGE=1")
class Proof(unittest.TestCase):
    def test_rerunning_the_generators_gives_the_record(self):
        with tempfile.TemporaryDirectory() as t:
            rec = C.coverage(t, jobs=int(os.environ.get("FINAL_BATCH_COVERAGE_JOBS", "6")))
        self.assertEqual(rec, json.loads(C.RECORD.read_text()))


if __name__ == "__main__":
    unittest.main()
