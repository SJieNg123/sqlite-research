"""The Lambda hint-cap probe (deployment/lambda/r2/hintcap.py) and its ingest rule (hintcap_ingest.py).

No AWS. The handler runs on a small sparse file in a temporary directory; on tmpfs its read_bytes
controls fail, which is fine here: these tests check what it records, not what it measures.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
R2 = ROOT / "deployment" / "lambda" / "r2"
sys.path.insert(0, str(R2))
import hintcap  # noqa: E402
import hintcap_ingest as ingest  # noqa: E402

PAGE, BLOCK = hintcap.PAGE, hintcap.BLOCK


def rels(storage, where, k):
    start = 7 * hintcap.SLOT + hintcap.STARTS[where]
    return [(o - start) // PAGE for o in hintcap.probe_offsets(storage, start, k)]


def tmp_trial(k, where, rep, cap):
    """A tmp trial in which the first min(k, cap) pages of the range came in, nothing else."""
    return {"k": k, "start": where, "rep": rep, "accepted": 1 if k else None,
            "probes": [[r, 0 if 0 <= r < min(k, cap) else PAGE] for r in rels("tmp", where, k)]}


def pkg_trial(k, where, rep, cap):
    """A package trial in which every block holding one of the first min(k, cap) hinted pages came in."""
    start = 7 * hintcap.SLOT + hintcap.STARTS[where]
    lit = {(start + p * PAGE) // BLOCK for p in range(min(k, cap))}
    probes = [[(o - start) // PAGE, 0 if o // BLOCK in lit else BLOCK // 4]
              for o in hintcap.probe_offsets("package", start, k)]
    return {"k": k, "start": where, "rep": rep, "accepted": 1 if k else None, "probes": probes}


def record(storage, cap, make):
    return {"storage": storage, "mem_mb": 128, "error": None, "controls": {"usable": True},
            "trials": [make(k, w, r, cap) for r in range(3) for k in hintcap.KS for w in hintcap.STARTS]}


class ProbeLayout(unittest.TestCase):
    def test_tmp_probes_every_page_from_4_before_to_64_after(self):
        self.assertEqual(rels("tmp", "cross", 8), list(range(-4, 8 + 64)))

    def test_package_probes_each_overlapped_block_inside_the_range(self):
        # cross starts 4 pages before a block boundary: k=8 touches two blocks, probed at rel 0 and 4
        self.assertEqual([r for r in rels("package", "cross", 8) if 0 <= r < 8], [0, 4])
        self.assertEqual([r for r in rels("package", "aligned", 64) if 0 <= r < 64], [0, 32])
        self.assertEqual([r for r in rels("package", "aligned", 64) if r < 0], [-32])

    def test_trial_span_stays_inside_its_slot(self):
        for storage in ("tmp", "package"):
            for where, shift in hintcap.STARTS.items():
                offs = hintcap.probe_offsets(storage, shift, max(hintcap.KS))
                self.assertGreaterEqual(min(offs), 0)
                self.assertLessEqual(max(offs) + PAGE, hintcap.SLOT)

    def test_full_run_fits_the_packaged_db(self):
        size = (ROOT / "pipeline/preparation/layout_rewriter/runs/test.db").stat().st_size
        needed = 4 + hintcap.REPS * len(hintcap.KS) * len(hintcap.STARTS)
        self.assertLessEqual(needed, size // hintcap.SLOT)


class Rule(unittest.TestCase):
    def test_tmp_cap_32(self):
        s = ingest.summarize(record("tmp", 32, tmp_trial))
        self.assertTrue(s["valid"], s["problems"])
        self.assertEqual(s["max_full_k"], 32)
        self.assertEqual(s["by_k"][64]["cross"]["resident_prefix"], [32])

    def test_package_cap_32_counts_blocks(self):
        s = ingest.summarize(record("package", 32, pkg_trial))
        self.assertTrue(s["valid"], s["problems"])
        self.assertEqual(s["max_full_k"], 32)
        self.assertEqual(s["by_k"][64]["cross"]["resident_prefix"], [2])
        self.assertEqual(s["by_k"][64]["cross"]["covered"], [3])

    def test_package_one_block_per_hint_fails_cross_8(self):
        s = ingest.summarize(record("package", 4, pkg_trial))   # 4 cross pages = the first block only
        self.assertEqual(s["max_full_k"], 1)

    def test_no_cap(self):
        self.assertEqual(ingest.summarize(record("tmp", 10 ** 6, tmp_trial))["max_full_k"], 128)

    def test_resident_page_in_a_k0_control_voids_the_record(self):
        rec = record("tmp", 32, tmp_trial)
        rec["trials"][0]["probes"][3][1] = 0
        self.assertEqual(rec["trials"][0]["k"], 0)
        self.assertFalse(ingest.summarize(rec)["valid"])

    def test_refused_madvise_voids_the_record(self):
        rec = record("tmp", 32, tmp_trial)
        next(t for t in rec["trials"] if t["k"] == 8)["accepted"] = 0
        self.assertFalse(ingest.summarize(rec)["valid"])

    def test_missing_cell_voids_the_record(self):
        rec = record("tmp", 32, tmp_trial)
        rec["trials"] = [t for t in rec["trials"] if not (t["k"] == 128 and t["start"] == "cross")]
        self.assertFalse(ingest.summarize(rec)["valid"])

    def test_recommendation_is_the_smallest_cap_and_needs_all_four(self):
        four = [ingest.summarize(record("tmp", 32, tmp_trial)), ingest.summarize(record("tmp", 32, tmp_trial)),
                ingest.summarize(record("package", 10 ** 6, pkg_trial)),
                ingest.summarize(record("package", 10 ** 6, pkg_trial))]
        self.assertEqual(ingest.recommend(four), 32)
        self.assertIsNone(ingest.recommend(four[:3]))
        four[2]["valid"] = False
        self.assertIsNone(ingest.recommend(four))

    def test_time_keys_are_found_at_any_depth(self):
        self.assertEqual(ingest.time_keys({"a": [{"first_ns": 1}], "lead_actual_us": 2, "k": 1}),
                         ["/a[0]/first_ns", "/lead_actual_us"])


class Handler(unittest.TestCase):
    """Run the real handler on a 40 MB sparse file with REPS=1, the C library compiled from deliver.c."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        task = Path(cls.dir.name)
        subprocess.run(["gcc", "-O2", "-shared", "-fPIC", "-o", str(task / "libr2deliver.so"), str(R2 / "deliver.c")],
                       check=True)
        with open(task / "test.db", "wb") as f:
            f.truncate(40 << 20)
        (task / "MANIFEST.txt").write_text("kind        hintcap\ngit_head    abc\n")
        code = ("import json, sys\nsys.path.insert(0, sys.argv[1])\nimport hintcap\nhintcap.REPS = 1\n"
                "hintcap.SETTLE_S = 0\nprint(json.dumps(hintcap.handler({}, None)))\n")
        cls.out = {}
        for storage in ("tmp", "package", "bogus"):
            env = dict(os.environ, LAMBDA_TASK_ROOT=str(task), R2_TMP_DIR=str(task), HINTCAP_STORAGE=storage)
            p = subprocess.run([sys.executable, "-I", "-c", code, str(R2)], env=env, capture_output=True, text=True,
                               check=True)
            cls.out[storage] = json.loads(p.stdout)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def test_records_no_time(self):
        for storage, out in self.out.items():
            self.assertEqual(ingest.time_keys(out), [], storage)

    def test_every_cell_runs_once_per_rep(self):
        for storage in ("tmp", "package"):
            out = self.out[storage]
            self.assertIsNone(out["error"])
            cells = sorted((t["k"], t["start"]) for t in out["trials"])
            self.assertEqual(cells, sorted((k, w) for k in hintcap.KS for w in hintcap.STARTS))
            self.assertTrue(all(t["accepted"] == 1 for t in out["trials"] if t["k"]))
            self.assertEqual(out["manifest"]["git_head"], "abc")

    def test_tmp_copy_removed(self):
        self.assertFalse((Path(self.dir.name) / "r2_hintcap.db").exists())

    def test_unknown_storage_is_an_error(self):
        self.assertIn("HINTCAP_STORAGE", self.out["bogus"]["error"])
        self.assertNotIn("trials", self.out["bogus"])


if __name__ == "__main__":
    unittest.main()
