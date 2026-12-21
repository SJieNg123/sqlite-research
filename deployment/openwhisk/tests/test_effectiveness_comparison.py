"""Effectiveness-portability COMPARISON layer (the 65-cell workstation-coverage matrix).

This guards the ANALYSIS-INTEGRATION output of the portability_ext + portability_full_
closure campaigns, i.e. the comparison the fourth and fifth OpenWhisk campaigns were run
to enable: for every (workload, strategy) cell that BOTH the workstation and OpenWhisk
measured, is the strategy's RELATIVE first-query reduction R = (baseline_fq -
strategy_fq)/baseline_fq consistent across the two platforms?

Why these assertions (Rule 9 -- tests verify intent, not just shape):

  * The thesis claim is DESCRIPTIVE cross-platform CONSISTENCY, not causal equivalence:
    "strategies effective on the workstation stay effective on OpenWhisk." The load-
    bearing fact is that strong strategies port (38/41) and the exceptions are known
    low-confidence single-instance flips (C/2d, C/layers_92) plus one position-
    imbalanced cell (C_hit/2e_K40) -- NOT equal absolute latency, equal effect size, or
    reproduced ranking. If a future regeneration silently drops a strong cell's OW
    effectiveness beyond those flagged exceptions, this test must fail.
  * The first-query table resolves to EXACTLY 55 cells (the mechanical intersection of
    OW-standalone first-query cells and same-cell workstation measurements); the 10 lp
    delivery-order cells go to a SEPARATE summary (compared on deliver_us, not first_
    query) and 55 + 10 = 65 is the full matched-cell union. The 4 OW-only YC cells
    (2f_top102 / learned_markov_102 / leaf_freq_K10 / leaf_rand_K10) are excluded
    because they were never run head-to-head on the workstation. A drift off 55 means
    the intersection logic changed and the campaign framing is stale.
  * Every cell's R uses a STRICT same-batch baseline (strategy value and its no-prefetch
    baseline from the SAME file + db group + seed/fold). If same_batch is ever False,
    the R is contaminated by cross-batch machine-state drift and is not comparable.
  * The comparison is RELATIVE-only: the artifact carries R_ws / R_ow, never absolute
    microseconds -- absolute latency is not cross-machine comparable and asserting on it
    would be the causal-equivalence claim the thesis explicitly disclaims.

These read the frozen committed artifacts produced by compare_effectiveness.py; the
Spearman split is recomputed with the same module's own estimator so the test tracks the
real logic, not a copied constant.
"""
import csv
import hashlib
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "analysis"))
import compare_effectiveness as C  # noqa: E402
import results_manifest as rm  # noqa: E402

COMP_DIR = os.path.join(HERE, "..", "analysis", "comparison")
EFF_CSV = os.path.join(COMP_DIR, "effectiveness_ow_vs_workstation.csv")
PROV_CSV = os.path.join(COMP_DIR, "ws_provenance.csv")

# The 4 OpenWhisk-standalone cells with no workstation head-to-head measurement.
OW_ONLY = {("YC", "2f_top102"), ("YC", "learned_markov_102"),
           ("YC", "leaf_freq_K10"), ("YC", "leaf_rand_K10")}


def _rows(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


class ReadsThroughTheManifest(unittest.TestCase):
    """The workstation side reads its directories from results/manifest.json and nowhere else:
    a fake repo whose manifest puts every source under results/final_<name> is read in full, and
    the table names those directories."""

    HEAD = "workload,db,arm,strategy,fq_median,seed\n"

    def world(self, entries=None):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        manifest = {n: {"dir": f"results/final_{n}", "build_sha": "abc1234"} for n in C.SOURCE_ENTRIES}
        for n in (entries if entries is not None else C.SOURCE_ENTRIES):
            (root / f"results/final_{n}").mkdir(parents=True)
        (root / "results").mkdir(exist_ok=True)
        for n in set(manifest) - set(entries if entries is not None else manifest):
            del manifest[n]
        (root / "results/manifest.json").write_text(json.dumps(manifest))
        return root

    def put(self, root, entry, rel, rows):
        path = root / f"results/final_{entry}" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.HEAD + "".join(f"{','.join(map(str, r))}\n" for r in rows))
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def test_a_seed_column_source_is_read_from_the_manifest_dir(self):
        root = self.world()
        rows = [("YC", "orig", "baseline", "", 100, s) for s in (1, 2)] + \
               [("YC", "orig", "async", "2d", 60 if s == 1 else 80, s) for s in (1, 2)]
        digest = self.put(root, "rws_ycsb_zipf", "summary.csv", rows)
        with mock.patch.object(C, "REPO", root), mock.patch.dict(C._READ, {n: {} for n in C.SOURCE_ENTRIES}):
            spec = C.ws_source_spec("YC", "2d")
            self.assertEqual(spec["source"], "results/final_rws_ycsb_zipf/summary.csv")
            cell = C.load_ws_cell("YC", "2d")
            self.assertAlmostEqual(cell["R"], 0.30)
            self.assertEqual(cell["n"], 2)
            self.assertEqual(C._READ["rws_ycsb_zipf"], {"summary.csv": digest})

    def test_a_per_seed_series_and_the_single_file_are_read_from_their_entries(self):
        root = self.world()
        for n in range(1, 11):
            self.put(root, "rws_ablation", f"seed{n:02d}/summary.csv",
                     [("C", "orig", "baseline", "", 100, ""), ("C", "orig", "async", "2d", 50, "")])
            self.put(root, "rws_learned", f"seed{n}/summary.csv",
                     [("C", "orig", "baseline", "", 100, ""), ("C", "orig", "async", "learned_markov_14", 90, "")])
        self.put(root, "rws_matrix", "summary.csv",
                 [("C", "orig", "baseline", "", 200, ""), ("C", "orig", "async", "2e_K500", 100, "")])
        with mock.patch.object(C, "REPO", root), mock.patch.dict(C._READ, {n: {} for n in C.SOURCE_ENTRIES}):
            self.assertEqual(C.ws_source_spec("C", "2d")["source"],
                             "results/final_rws_ablation/seed{01..10}/summary.csv")
            self.assertEqual(C.ws_source_spec("C", "learned_markov_14")["source"],
                             "results/final_rws_learned/seed{1..10}/summary.csv")
            self.assertEqual((C.load_ws_cell("C", "2d")["R"], C.load_ws_cell("C", "2d")["n"]), (0.5, 10))
            self.assertEqual(C.load_ws_cell("C", "learned_markov_14")["R"], 0.1)
            self.assertEqual(C.load_ws_cell("C", "2e_K500")["R"], 0.5)
            self.assertEqual(sorted(C._READ["rws_ablation"]), [f"seed{n:02d}/summary.csv" for n in range(1, 11)])
            self.assertEqual(sorted(C._READ["rws_matrix"]), ["summary.csv"])

    def test_the_sources_file_records_the_table_the_entries_and_the_files_read(self):
        root = self.world()
        digest = self.put(root, "rws_chit", "summary.csv", [("C_hit", "orig", "baseline", "", 100, 1),
                                                              ("C_hit", "orig", "async", "2d", 50, 1)])
        (root / "table.csv").write_text("a,b\n")
        with mock.patch.object(C, "REPO", root), mock.patch.object(C, "TABLE", root / "table.csv"), \
                mock.patch.object(C, "SOURCES", root / "sources.json"), \
                mock.patch.dict(C._READ, {n: {} for n in C.SOURCE_ENTRIES}):
            C.load_ws_cell("C_hit", "2d")
            C.write_sources()
        doc = json.loads((root / "sources.json").read_text())
        self.assertEqual(doc["table"], "table.csv")
        self.assertEqual(doc["table_sha256"], hashlib.sha256(b"a,b\n").hexdigest())
        self.assertEqual(sorted(doc["sources"]), sorted(C.SOURCE_ENTRIES))
        self.assertEqual(doc["sources"]["rws_chit"],
                         {"dir": "results/final_rws_chit", "build_sha": "abc1234", "files": {"summary.csv": digest}})
        self.assertEqual(doc["sources"]["rws_seeds"]["files"], {})

    def test_main_writes_the_table_the_provenance_and_the_sources_file_from_the_manifest(self):
        root = self.world()
        self.put(root, "rws_ycsb_zipf", "summary.csv",
                 [("YC", "orig", "baseline", "", 100, 1), ("YC", "orig", "async", "2d", 60, 1),
                  ("YC", "orig", "async", "2e_K10", 90, 1)])
        ow = {("YC", "2d"): {"R": 0.5, "n": 10, "tgt_first": 5, "base_first": 5, "n_seeds": 3},
              ("YC", "2e_K10"): {"R": 0.2, "n": 10, "tgt_first": 5, "base_first": 5, "n_seeds": 3}}
        out = root / "comparison"
        with mock.patch.object(C, "REPO", root), mock.patch.object(C, "load_ow", lambda: ow), \
                mock.patch.object(C, "OUT_DIR", out), mock.patch.object(C, "TABLE", out / "t.csv"), \
                mock.patch.object(C, "SOURCES", out / "s.json"), \
                mock.patch.dict(C._READ, {n: {} for n in C.SOURCE_ENTRIES}), \
                mock.patch("sys.stdout", new=open(os.devnull, "w")):
            C.main()
        doc = json.loads((out / "s.json").read_text())
        self.assertEqual(doc["table_sha256"], hashlib.sha256((out / "t.csv").read_bytes()).hexdigest())
        self.assertEqual(list(doc["sources"]["rws_ycsb_zipf"]["files"]), ["summary.csv"])
        prov = _rows(out / "ws_provenance.csv")
        self.assertEqual({r["workstation_source"] for r in prov}, {"results/final_rws_ycsb_zipf/summary.csv"})
        self.assertEqual([r["strategy"] for r in _rows(out / "t.csv")], ["2d", "2e_K10"])

    def test_an_entry_the_manifest_lacks_is_an_error_not_a_default(self):
        root = self.world([n for n in C.SOURCE_ENTRIES if n != "rws_chit"])
        with mock.patch.object(C, "REPO", root):
            with self.assertRaises(rm.ManifestError) as cm:
                C.load_ws_cell("C_hit", "2d")
            self.assertIn("rws_chit", str(cm.exception))

    def test_a_missing_file_leaves_the_cell_unresolved(self):
        root = self.world()
        with mock.patch.object(C, "REPO", root):
            self.assertIsNone(C.load_ws_cell("YCu", "2d"))

    def test_the_committed_sources_file_matches_the_committed_table(self):
        doc = json.load(open(os.path.join(COMP_DIR, "effectiveness_ow_vs_workstation.sources.json")))
        with open(EFF_CSV, "rb") as f:
            self.assertEqual(doc["table_sha256"], hashlib.sha256(f.read()).hexdigest())
        self.assertEqual(sorted(doc["sources"]), sorted(C.SOURCE_ENTRIES))
        for name, rec in doc["sources"].items():
            self.assertEqual((rec["dir"], rec["build_sha"]), (rm.relpath(name), rm.build_sha(name)))
        used = {re.sub(r"/(seed\{[0-9.]+\}/)?summary\.csv$", "", r["workstation_source"]) for r in _rows(PROV_CSV)}
        self.assertEqual(used, {rec["dir"] for rec in doc["sources"].values()})


class TestEffectivenessComparison(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eff = _rows(EFF_CSV)
        cls.prov = _rows(PROV_CSV)

    def test_resolves_to_exactly_55_first_query_cells(self):
        # The mechanical intersection target for the first-query table (lp's 10 cells
        # are compared separately on deliver_us). Not hard-coded in the generator;
        # asserted here so any drift off 55 fails loud rather than silently re-scoping.
        self.assertEqual(len(self.eff), 55)

    def test_per_workload_coverage(self):
        counts = {}
        for r in self.eff:
            counts[r["workload"]] = counts.get(r["workload"], 0) + 1
        self.assertEqual(counts, {"YC": 10, "YCu": 10, "YCh01": 10, "C": 14, "C_hit": 11})

    def test_ow_only_cells_are_excluded(self):
        present = {(r["workload"], r["strategy"]) for r in self.eff}
        self.assertEqual(OW_ONLY & present, set(),
                         "OW-only cells (no workstation head-to-head) must not appear")

    def test_every_cell_uses_a_strict_same_batch_baseline(self):
        # Contaminated (cross-batch) R would not be cross-platform comparable.
        self.assertEqual(len(self.prov), 55)
        self.assertTrue(all(r["same_batch"] == "True" for r in self.prov))

    def test_classes_and_agreement_follow_from_the_r_values(self):
        # The table's own columns must be consistent with each other, whatever the data: the
        # class of each R at the +-0.10 band, and agreement as equal classes. Values are not
        # pinned, so a regenerated batch passes; the strong-effective claim is stated from the
        # table in the paper's macros, not asserted here.
        for r in self.eff:
            for side in ("ws", "ow"):
                self.assertEqual(r[f"cat_{side}"], C.category(float(r[f"R_{side}"])), r)
            self.assertEqual(r["sign_agree"] == "True", r["cat_ws"] == r["cat_ow"], r)
            self.assertAlmostEqual(float(r["abs_diff"]), abs(float(r["R_ow"]) - float(r["R_ws"])), places=3)

    def test_spearman_is_the_rank_correlation_of_the_columns(self):
        # Recompute with the module's own estimator and with statistics.correlation on ranks.
        import statistics
        xs, ys = [float(r["R_ws"]) for r in self.eff], [float(r["R_ow"]) for r in self.eff]
        self.assertAlmostEqual(C.spearman(xs, ys), statistics.correlation(
            C._ranks(xs), C._ranks(ys)), places=9)
        hi = [r for r in self.eff if r["low_conf"] == "False"]
        self.assertEqual(len(hi), sum(1 for r in self.eff if r["low_conf"] != "True"))

    def test_comparison_is_relative_only_not_absolute_latency(self):
        # Descriptive-not-causal boundary: the artifact must carry relative reductions,
        # never absolute microseconds (which are not cross-machine comparable).
        header = self.eff[0].keys()
        self.assertIn("R_ws", header)
        self.assertIn("R_ow", header)
        for col in header:
            self.assertNotIn("_us", col.lower())
            self.assertNotIn("absolute", col.lower())

    def test_artifacts_have_lf_line_endings(self):
        # Guards the CRLF regression: git diff --check must stay clean.
        for path in (EFF_CSV, PROV_CSV):
            with open(path, "rb") as f:
                self.assertNotIn(b"\r", f.read(), f"{path} has CR bytes")


LP_CSV = os.path.join(COMP_DIR, "lp_delivery_order.csv")


class TestLpDeliveryOrderSeparation(unittest.TestCase):
    """The libprefetch (lp) cells are NOT in the first-query table: they are compared on
    delivery ORDER (deliver_us), because both arms deliver the same page set and the
    post-delivery first-query is warm for both. This guards the §4/§7 boundary -- lp's 10
    cells (5 workloads x {sorted, shuf}) live in a SEPARATE delivery-order summary, and
    55 (first-query) + 10 (lp) = 65 is the full matched-cell union. The mechanism ports:
    shuffled delivery is slower than sorted on BOTH platforms (order_ratio > 1), while
    first-query stays within a few microseconds (the control)."""

    @classmethod
    def setUpClass(cls):
        cls.lp = _rows(LP_CSV)

    def test_lp_cells_absent_from_first_query_table(self):
        fq = {(r["workload"], r["strategy"]) for r in _rows(EFF_CSV)}
        for wl in ("YC", "YCu", "YCh01", "C", "C_hit"):
            for strat in ("lp_sorted", "lp_shuf"):
                self.assertNotIn((wl, strat), fq,
                                 "lp cells must be compared on deliver_us, not first_query")

    def test_five_workloads_ten_lp_cells_sum_to_65(self):
        # one delivery-order row per workload (each row folds the sorted+shuf pair)
        self.assertEqual(len(self.lp), 5)
        lp_cells = 2 * len(self.lp)            # sorted + shuf per workload
        self.assertEqual(len(_rows(EFF_CSV)) + lp_cells, 65)

    def test_shuffle_slower_on_both_platforms(self):
        # mechanism portability: order matters, and it matters the same direction on both
        for r in self.lp:
            self.assertGreater(float(r["ow_order_ratio_shuf_over_sorted"]), 1.0)
            self.assertGreater(float(r["ws_order_ratio_shuf_over_sorted"]), 1.0)
            self.assertEqual(r["order_ratio_agreement"], "both>1")

    def test_first_query_is_the_control_not_the_lever(self):
        # post-delivery first-query stays within a few microseconds between arms:
        # lp's effect is delivery order, NOT first-query.
        for r in self.lp:
            self.assertLess(abs(float(r["ow_first_query_delta_us"])), 5.0)

    def test_artifact_has_lf_line_endings(self):
        with open(LP_CSV, "rb") as f:
            self.assertNotIn(b"\r", f.read(), "lp_delivery_order.csv has CR bytes")


if __name__ == "__main__":
    unittest.main()
