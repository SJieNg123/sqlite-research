"""config/final_batch_hotsets.json, the frozen hotsets of the final batch (PI decision 3 of 2026-12-22).

The committed list: its prediction-path files are the 120 the held-out predictions read, each
with the sha256 of `git show 17927e6:<path>`, and are tracked here with those bytes; run_r3 reads only such
files; every invocation that delivers hotsets has its set; a delivered hotset that unified_v7
committed has unified_v7's bytes; the K40 and K92 inputs are the committed ones. Where the
gitignored per-seed inputs are on this machine, one block is rebuilt with the runners' code and
compared with the list. scripts/final_batch.py's use of the list is in tests.test_final_batch_entry.

Run: python3 -m unittest tests.test_final_batch_hotsets
"""
import collections
import hashlib
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import final_batch_hotsets as H  # noqa: E402
import final_batch_plan as P  # noqa: E402

PLAN = P.build()
LST = H.load()


def tracked(paths):
    out = subprocess.run(["git", "-C", str(REPO), "ls-files", "--", *paths], capture_output=True, text=True, check=True).stdout
    return set(out.splitlines())


class PredictionPath(unittest.TestCase):
    def test_it_is_120_files_with_the_sha256_of_the_prediction_commit(self):
        audit = LST["prediction_path"]
        self.assertEqual(LST["prediction_commit"], "17927e6c31360c811a58095c2383549dcce064b8")
        self.assertEqual(H.PREDICTION_COMMIT, LST["prediction_commit"], "generate writes the list for this commit")
        self.assertEqual(len(audit), 120)
        for p, digest in audit.items():
            blob = subprocess.run(["git", "-C", str(REPO), "show", f"{LST['prediction_commit']}:{p}"], capture_output=True, check=True).stdout
            self.assertEqual(hashlib.sha256(blob).hexdigest(), digest, p)
        per_seed = collections.Counter(p.split("/")[2] for p in audit)
        self.assertEqual(per_seed, {f"seed{s:02d}": 12 for s in P.SEEDS})
        self.assertTrue(all(p.startswith(f"{H.V7}/seed") and "/main/work/hotset_" in p for p in audit))

    def test_every_file_is_tracked_here_with_those_bytes(self):
        audit = LST["prediction_path"]
        self.assertEqual(tracked(audit), set(audit))
        self.assertEqual({p: H.sha256(REPO / p) for p in audit}, audit)

    def test_run_r3_reads_only_prediction_path_page_lists(self):
        r3 = H.r3_hotsets(PLAN)
        self.assertEqual(len(r3), 90)
        self.assertLessEqual(set(r3), set(LST["prediction_path"]))


class Delivered(unittest.TestCase):
    def test_every_invocation_that_delivers_hotsets_has_its_cells(self):
        want = {i.id: i for i in PLAN if H.frozen(i)}
        self.assertEqual(set(LST["delivered"]), set(want))
        self.assertEqual({i.runner for i in PLAN if not H.frozen(i)}, {"aging", "run_r3", "run_r1", "check_readahead"})
        for id_, inv in want.items():
            cells = {(c.workload, c.db, c.strategy) for c in inv.cells if c.strategy != "baseline"}
            names = collections.Counter(Path(f).name for f in LST["delivered"][id_])
            self.assertEqual(names, {f"hotset_{w}_{db}_{s}.csv": 1 for w, db, s in cells}, id_)

    def test_the_unified_families_deliver_what_unified_v7_delivered(self):
        """Against the unified_v7 work/ files committed here; the list's maker compared all of them."""
        n = 0
        for inv in PLAN:
            if inv.runner != "run_experiment":
                continue
            fam = inv.outdir.split("/")[1] if inv.outdir.startswith("unified/") else "main"
            if fam == "k4092":
                self.assertIn("unified_v7 has no K40 or K92 cells", LST["reference"][inv.id])
                continue
            self.assertEqual(LST["reference"][inv.id], f"byte-identical to {H.V7}/seed{inv.block:02d}/{fam}/work")
            for rel, digest in LST["delivered"][inv.id].items():
                v7 = REPO / H.V7 / f"seed{inv.block:02d}" / fam / "work" / Path(rel).name
                if v7.is_file():
                    self.assertEqual(H.sha256(v7), digest, f"{inv.id} {rel}")
                    n += 1
        self.assertGreaterEqual(n, 270)

    def test_the_prediction_path_files_are_what_family_a_delivers(self):
        for path, digest in LST["prediction_path"].items():
            seed = int(path.split("/")[2][4:])
            self.assertEqual(LST["delivered"][f"s{seed:02d}/A"]["work/" + Path(path).name], digest, path)


class Sources(unittest.TestCase):
    def test_the_k40_and_k92_inputs_of_c_are_the_committed_ones(self):
        recorded = dict(reversed(l.split("  ", 1)) for l in (REPO / "strategies/access/runs/final_batch_hot2e_C.sha256").read_text().splitlines()
                        if l and not l.startswith("#"))
        new = [f"strategies/access/runs/hot2e_C_orig_K{k}_seed{s}.csv" for k in (40, 92) for s in P.SEEDS]
        self.assertEqual(tracked(new), set(new))
        for f in new:
            self.assertEqual(LST["sources"][f], H.sha256(REPO / f))
            self.assertEqual(recorded[f], LST["sources"][f], f)

    def test_sources_are_hotset_inputs(self):
        self.assertTrue(all(p.startswith(H.SOURCE_DIRS) and p.endswith((".csv", ".meta.json")) for p in LST["sources"]))


class Rebuild(unittest.TestCase):
    def test_one_block_built_with_the_runners_code_is_the_list(self):
        data = H.data_root()
        missing = [p for p in LST["sources"] if not (REPO / p).is_file() and not (data / p).is_file()]
        if missing:
            self.skipTest(f"{len(missing)} gitignored inputs are on neither {REPO} nor {data}, e.g. {missing[0]}")
        block = [i for i in PLAN if H.frozen(i) and (i.block == 3 or i.id in ("s01/grace5", "s01/ram_8M")) and i.id != "s03/C"]
        delivered, sources, _ = H.build(block, data)
        self.assertEqual(delivered, {i.id: LST["delivered"][i.id] for i in block})
        self.assertEqual({p: LST["sources"].get(p) for p in sources}, sources)


if __name__ == "__main__":
    unittest.main()
