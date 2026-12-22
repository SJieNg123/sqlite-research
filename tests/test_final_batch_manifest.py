"""Every directory the final batch writes into results/manifest.json has a real build sha.

scripts/final_batch.py finalize writes the entries (tests.test_final_batch_entry runs it end to end
and checks each entry carries the batch commit). Here: tools/results_manifest.py refuses to load a
final-batch entry without a full commit sha, and the committed manifest's final-batch entries name
commits that exist, the commit their batch directory recorded.

Run: python3 -m unittest tests.test_final_batch_manifest
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "scripts"))
import final_batch  # noqa: E402
import final_batch_plan as P  # noqa: E402
import results_manifest as rm  # noqa: E402

SHA = "a" * 40
GOOD = {"dir": "results/final-x/view/unified", "build_sha": SHA, "batch": "results/final-x"}


def load(entries):
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "results").mkdir()
        (Path(d) / "results/manifest.json").write_text(json.dumps(entries))
        return rm.load(d)


class Loader(unittest.TestCase):
    def test_a_final_batch_entry_with_a_commit_sha_loads(self):
        self.assertEqual(load({"final_batch": GOOD, "old": {"dir": "results/old", "build_sha": "unknown"}})["final_batch"], GOOD)

    def test_unknown_or_short_build_sha_is_refused(self):
        for sha in ("unknown", SHA[:12], SHA.upper(), ""):
            for name in ("final_batch", "batch"):       # by name, or by the batch key under any name
                with self.subTest(sha=sha, name=name), self.assertRaises(rm.ManifestError):
                    load({name: dict(GOOD, build_sha=sha)})

    def test_a_final_name_without_its_batch_is_refused(self):
        with self.assertRaises(rm.ManifestError):
            load({"final_batch": {"dir": GOOD["dir"], "build_sha": SHA}})

    def test_a_dir_outside_the_batch_is_refused(self):
        with self.assertRaises(rm.ManifestError):
            load({"final_batch": dict(GOOD, dir="results/unified_v7")})


class Entries(unittest.TestCase):
    def test_finalize_gives_every_view_directory_and_the_readahead_check_the_batch_commit(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            batch = final_batch.Batch.__new__(final_batch.Batch)
            batch.dir = (root / "results/final-x").resolve()
            links = {f"{top}/seed01": "blocks/seed01/attempt-1/x" for top in ("unified", "aging", "r3", "ycsb_YC", "r1", "grace_check", "ram_pressure")}
            entries = final_batch.manifest_entries(batch, {"commit": SHA, "plan_hash": "p" * 64}, links, root=root)
        self.assertEqual(len(entries), len(links) + 1)
        self.assertEqual({e["build_sha"] for e in entries.values()}, {SHA})
        self.assertEqual(load(entries), entries)

    def test_every_plan_output_is_under_a_manifest_directory(self):
        """No invocation writes somewhere finalize does not put into the manifest."""
        tops = {i.outdir.split("/")[0] for i in P.build()}
        self.assertEqual(tops, {"unified", "grace", "ram", "aging", "r3", "ycsb", "r1", "readahead"})


class CommittedManifest(unittest.TestCase):
    def test_final_batch_entries_name_existing_commits_and_their_batch_commit(self):
        for name, e in rm.load(REPO).items():
            if "batch" not in e:
                continue
            with self.subTest(entry=name):
                r = subprocess.run(["git", "-C", str(REPO), "cat-file", "-e", e["build_sha"] + "^{commit}"], capture_output=True)
                self.assertEqual(r.returncode, 0, f"{e['build_sha']} is not a commit of this repository")
                meta = REPO / e["batch"] / "batch.json"
                self.assertTrue(meta.is_file(), f"{meta} is missing")
                self.assertEqual(json.loads(meta.read_text())["commit"], e["build_sha"])
                self.assertTrue((REPO / e["dir"]).is_dir())


if __name__ == "__main__":
    unittest.main()
