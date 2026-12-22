"""tools/repoint_manifest.py on a stub manifest in a scratch repository.

Run: python3 -m unittest tests.test_repoint_manifest
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import repoint_manifest as R  # noqa: E402

SHA = "c" * 40
BATCH = "results/final-cccccccccccc"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
OLD = {"batch": {"dir": "results/unified_v7", "build_sha": "24e9496", "note": "the batch the paper cites"},
       "aging": {"dir": "results/aging_v2", "build_sha": "unknown"},
       "ow_native": {"dir": "results/ow_native_e2e", "build_sha": "dee4cd1"}}


def final(view):
    return {"dir": f"{BATCH}/view/{view}", "build_sha": SHA, "batch": BATCH, "note": "final batch"}


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.manifest = self.root / "results/manifest.json"
        self.write({**OLD, "final_batch": final("unified"), "final_aging": final("aging"), "final_readahead": {**final("x"), "dir": f"{BATCH}/readahead"}})
        for s in range(1, 11):
            self.touch(f"{BATCH}/view/unified/seed{s:02d}/main/raw.csv")
            self.touch(f"{BATCH}/view/aging/seed{s:02d}/aging_evolution.csv")
        for when in ("start", "end"):
            self.touch(f"{BATCH}/readahead/{when}.jsonl")
        subprocess.run([*GIT, "init", "-q", "-b", "main", str(self.root)], check=True)
        subprocess.run([*GIT, "-C", str(self.root), "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        self.branch("repoint")

    def touch(self, rel):
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text("x\n")

    def write(self, entries):
        self.manifest.parent.mkdir(parents=True, exist_ok=True)
        self.manifest.write_text(json.dumps(entries, indent=2) + "\n")

    def branch(self, name):
        subprocess.run([*GIT, "-C", str(self.root), "checkout", "-q", "-B", name], check=True)

    def run_tool(self, *args):
        return subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import repoint_manifest as R; "
                               "sys.exit(R.main(sys.argv[3:], root=sys.argv[2]))", str(REPO / "tools"), str(self.root), *args],
                              capture_output=True, text=True)

    def entries(self):
        return json.loads(self.manifest.read_text())

    def refused(self, r, text):
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(text, r.stderr)

    def test_names_move_to_the_final_entries_and_the_old_ones_are_kept(self):
        before = self.entries()
        r = self.run_tool("batch", "aging", "readahead")
        self.assertEqual(r.returncode, 0, r.stderr)
        e = self.entries()
        for name, fin in (("batch", "final_batch"), ("aging", "final_aging"), ("readahead", "final_readahead")):
            self.assertEqual({k: e[name][k] for k in ("dir", "build_sha", "batch")}, {k: before[fin][k] for k in ("dir", "build_sha", "batch")})
        self.assertEqual(e["pre_final_batch"], OLD["batch"])
        self.assertEqual(e["pre_final_aging"], OLD["aging"])
        self.assertNotIn("pre_final_readahead", e, "readahead had no entry before")
        self.assertEqual({k: v for k, v in e.items() if k in before and k not in ("batch", "aging")},
                         {k: v for k, v in before.items() if k not in ("batch", "aging")}, "no other entry changed")
        self.assertEqual(subprocess.run(["git", "-C", str(self.root), "status", "--porcelain"], capture_output=True, text=True).stdout.strip(),
                         "?? results/", "nothing is staged or committed")
        again = self.run_tool("batch", "aging", "readahead")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.entries(), e, "a second run changes nothing")

    def test_main_final_batch_and_a_detached_head_are_refused(self):
        before = self.manifest.read_text()
        for name in R.PROTECTED:
            self.branch(name)
            self.refused(self.run_tool("batch"), "repoint on a branch of its own")
        subprocess.run([*GIT, "-C", str(self.root), "checkout", "-q", "--detach"], check=True)
        self.refused(self.run_tool("batch"), "HEAD is detached")
        self.assertEqual(self.manifest.read_text(), before)

    def test_one_name_that_cannot_move_stops_every_name(self):
        before = self.manifest.read_text()
        self.refused(self.run_tool("batch", "r1"), "r1: the manifest has no final_r1")
        (self.root / f"{BATCH}/view/aging/seed07/aging_evolution.csv").unlink()
        r = self.run_tool("batch", "aging")
        self.refused(r, f"aging: {BATCH}/view/aging has 9 of the 10 files seed[0-9][0-9]/aging_evolution.csv its readers open")
        self.refused(r, "nothing was changed")
        self.refused(self.run_tool("ow_native"), "ow_native: not a name this tool moves")
        self.assertEqual(self.manifest.read_text(), before)

    def test_the_default_is_every_name(self):
        r = self.run_tool()
        for name in ("r1", "r3", "grace_check", "ram_pressure", "rws_ycsb_zipf", "rws_learned"):
            self.assertIn(f"{name}: ", r.stderr)
        self.assertNotIn("\n  batch: ", r.stderr)

    def test_dry_run_writes_nothing(self):
        before = self.manifest.read_text()
        r = self.run_tool("--dry-run", "batch")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"batch: results/unified_v7 -> {BATCH}/view/unified", r.stdout)
        self.assertEqual(self.manifest.read_text(), before)

    def test_an_earlier_kept_entry_is_not_overwritten(self):
        self.write({**self.entries(), "pre_final_batch": {"dir": "results/unified_v6", "build_sha": "unknown"}})
        self.refused(self.run_tool("batch"), "pre_final_batch already holds an earlier entry")

    def test_every_name_has_its_final_entry_and_its_files(self):
        self.assertEqual(set(R.REPOINT), set(R.NEEDS))
        self.assertTrue(all(v.startswith("final_") for v in R.REPOINT.values()))


if __name__ == "__main__":
    unittest.main()
