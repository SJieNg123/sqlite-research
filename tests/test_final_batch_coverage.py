"""Two-way coverage of the final-batch plan by the paper's generators.

tools/final_batch_coverage.py proves it by running the generators (about 720 runs of
tools/regenerate_paper.sh in scratch copies, an hour on ten cores) and writes
config/final_batch_coverage.json. The fast tests here pin that record to the current plan and
generators, so neither can change without the proof being rerun:

  (b) every cell a generator reads is produced by the plan: the record says the outputs on the
      plan's cells alone are byte-identical to the outputs on all of today's data;
  (a) every plan cell is read by a generator, except the cells of config/final_batch_unread.tsv.
      The unread arms that one flag of an existing invocation removes are out of the plan (PI
      decision 5 of 2026-12-22); the list holds the unread cells no such flag removes, each with
      its reason. The tests fail when the unread set and the list differ in either direction, and
      when a listed cell could be removed by narrowing a flag of its invocation.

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

def declared_unread():
    rows = [l.split("\t") for l in C.UNREAD.read_text().splitlines() if l and not l.startswith("#")]
    return {k: (int(runs), why) for k, runs, why in rows}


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
        self.assertEqual(kinds, {("C", "vacuum"), ("A", "async_bulk"), ("D", "async_bulk"), ("B", "pread"), ("B", "async")})
        self.assertEqual({k.split("/")[2] for k in removed["batch"] if k.split("/")[1] == "B"}, {"C_hit"}, "family B's lp arms on C_hit")
        self.assertEqual((removed["grace_check"], removed["ram_pressure"], removed["aging"]), ([], [], []))
        self.assertTrue(removed["r1"] and not [k for k in removed["r1"] if "/N1000/B/" in k])

    def test_b_removed_from_the_portability_sources_only_rows_the_plan_has_no_cell_for(self):
        removed = self.rec["b_removed_as_outside_plan"]
        self.assertEqual(set(removed), {ds.name for ds in C.PRESENT})
        rws = {n: ks for n, ks in removed.items() if n.startswith("rws_")}
        self.assertEqual(len(rws), 9)
        self.assertEqual({n for n, ks in rws.items() if ks}, {"rws_matrix", "rws_seeds", "rws_chit"},
                         "the two old main-matrix batches, and the C_hit head-to-head's lp rows")
        self.assertEqual({k.split("/")[4] for k in rws["rws_chit"]}, {"lp_sorted", "lp_shuf"}, "family B no longer runs C_hit")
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

    def test_a_unread_groups_are_exactly_the_ones_listed_each_with_its_reason(self):
        self.assertEqual(C.unread_list(self.rec, P.build()), declared_unread())
        self.assertLessEqual({why for _, why in declared_unread().values()}, set(C.WHY_KEPT))

    def test_a_no_listed_group_could_go_by_narrowing_a_flag_of_its_invocation(self):
        """One run_experiment.py invocation is workloads x dbs x strategies x arms (and the baseline).
        If every measured cell with one value of one of those flags is unread, that value can be
        dropped from the flag, and the cells belong out of the plan, not on the list."""
        kept = {"/".join(k): reps for k, reps in C.plan_groups(P.build(), "reps").items()}
        unread = C.unread(self.rec)
        kinds = {}
        for k in self.rec["a_groups"]:
            ds, fam, w, db, strategy, arm, setting = k.split("/")
            if ds in ("batch", "grace_check", "ram_pressure") and kept[k] > 0:
                for axis, value in (("workload", w), ("db", db), ("strategy", strategy), ("arm", arm)):
                    kinds.setdefault((ds, fam, setting, axis, value), []).append(k)
        removable = {kind: ks for kind, ks in kinds.items() if all(k in unread for k in ks)}
        self.assertEqual(removable, {})

    def test_a_the_warmup_only_cells_are_the_ones_listed_as_warmups(self):
        kept = {"/".join(k): reps for k, reps in C.plan_groups(P.build(), "reps").items()}
        listed = declared_unread()
        self.assertEqual({k for k, (_, why) in listed.items() if why == "warmup"}, {k for k in self.rec["a_groups"] if kept[k] == 0})
        self.assertEqual({k.split("/")[0] for k, (_, why) in listed.items() if why == "head-to-head"}, {"ycsb"})
        self.assertEqual({k for k, (_, why) in listed.items() if why == "aging"}, set(), "every aging checkpoint is read")

    def test_a_groups_without_data_today(self):
        """K's async_win arm was never run, and the head-to-head lp arms' async cell is its warmup
        alone, which leaves no summary row."""
        absent = {k for k in self.groups if k.split("/")[0] in ("r3", "readahead")}
        self.assertEqual(len(absent), 2 * 4 * 3 * 16 + 2)
        self.assertEqual(set(self.rec["a_no_data_today"]),
                         {f"batch/K/{w}/orig/{s}/async_win/" for w in P.WL_K for s in P.STRATS_K}
                         | {f"ycsb/ycsb/{w}/orig/{s}/async/" for w in P.YCSB_WORKLOADS for s in P.STRATS_LP} | absent)
        self.assertEqual(set(self.rec["a_no_data_reason"]), {"r3", "readahead"})
        k = [g for g in self.rec["a_groups"] if g.split("/")[1] == "K"]
        self.assertEqual(sorted(k), sorted(f"batch/K/{w}/orig/{s}/{a}/" for w in P.WL_K for s in P.STRATS_K for a in ("pread", "async")))

    def test_a_every_plan_dataset_has_a_generator(self):
        self.assertEqual(self.rec["a_dataset_without_generator"], {})
        self.assertEqual({ds.dataset for ds in C.DATASETS}, set(C.DATASET_OF.values()))

    def test_a_every_aging_cell_is_read(self):
        """The Hotspot Drift macros take the largest departure from the initial effect over every checkpoint."""
        read = {k for k, v in self.rec["a_groups"].items() if k.startswith("aging/") and v["read"]}
        ck = lambda w, s, n: f"aging/aging/{w}/orig/{s}/ckpt{n:02d}/"     # noqa: E731
        want = {ck(w, s, n) for w in ("YD", "YE") for s in ("baseline", "2e_K10_static", "layers_92_static") for n in range(P.AGING_CHECKPOINTS + 1)}
        self.assertEqual(read, want)
        self.assertEqual(len(want), 66)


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
