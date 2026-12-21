"""Two-way coverage of the final-batch plan by the paper's generators.

tools/final_batch_coverage.py proves it by running the generators (about 600 runs of
tools/regenerate_paper.sh in scratch copies, an hour on ten cores) and writes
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
    "ycsb": "R_ws: the generators that read it are on branch rws-chain",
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

    def test_a_every_plan_group_is_accounted_for(self):
        rec = self.rec
        tested, no_data = set(rec["a_groups"]), set(rec["a_no_data_today"])
        elsewhere = {k for k in self.groups if k.split("/")[0] in rec["a_dataset_without_generator"]}
        self.assertEqual(tested | no_data | elsewhere, set(self.groups))
        self.assertFalse(tested & no_data)
        for k, v in rec["a_groups"].items():
            self.assertEqual(v["runs"], self.groups[k], k)

    def test_a_unread_groups_are_exactly_the_ones_reported(self):
        self.assertEqual({k: self.rec["a_groups"][k]["runs"] for k in C.unread(self.rec)}, declared_unread())

    def test_a_groups_without_data_today_are_the_new_k40_k92_cells(self):
        self.assertEqual({tuple(k.split("/")[1:5]) for k in self.rec["a_no_data_today"]},
                         {("K", w, "orig", s) for w in P.WL_K for s in P.STRATS_K})

    def test_a_datasets_without_a_generator_are_the_known_gaps(self):
        self.assertEqual(set(self.rec["a_dataset_without_generator"]), set(WITHOUT_GENERATOR))


@unittest.skipUnless(os.environ.get("FINAL_BATCH_COVERAGE") == "1", "slow: set FINAL_BATCH_COVERAGE=1")
class Proof(unittest.TestCase):
    def test_rerunning_the_generators_gives_the_record(self):
        with tempfile.TemporaryDirectory() as t:
            rec = C.coverage(t, jobs=int(os.environ.get("FINAL_BATCH_COVERAGE_JOBS", "6")))
        self.assertEqual(rec, json.loads(C.RECORD.read_text()))


if __name__ == "__main__":
    unittest.main()
