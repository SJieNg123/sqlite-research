"""run_experiment_ycsb.py run --learned-dir D reads the learned_markov and frequency hotsets, and
the learned model's sidecar, from D instead of strategies/access/runs. The native head-to-head
trains them into its own output directory and passes it here.

Each case is a --dry-run, which selects every strategy's pages and prints their count without the
bench lock, the harness or any write.
Run: python3 -m unittest tests.test_ycsb_learned_dir
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class LearnedDir(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)

    def dry_run(self, strategy, *extra):
        env = {k: v for k, v in os.environ.items() if k != "EXPERIMENT_ROOT"}
        return subprocess.run([sys.executable, str(ROOT / "run_experiment_ycsb.py"), "run", "--seed", "3",
                               "--workload", "YC", "--db", "orig", "--no-baseline", "--strategy", strategy,
                               "--dry-run", "--outdir", str(self.dir / "out"), *extra],
                              cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)

    def hotset(self, name, pages):
        (self.dir / name).write_text("page_number,is_resident\n" + "".join(f"{p},1\n" for p in pages))

    def test_the_learned_hotsets_are_read_from_the_given_directory(self):
        self.hotset("learned_markov_YC_orig_N14_test3.csv", range(1, 8))
        self.hotset("frequency_YC_orig_N14_test3.csv", range(1, 6))
        r = self.dry_run("learned_markov_14,frequency_14", "--learned-dir", str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"learned_markov_14 hotset=7 pages")
        self.assertRegex(r.stdout, r"frequency_14 hotset=5 pages")
        self.assertFalse((self.dir / "out").exists())

    def test_a_hotset_missing_from_the_given_directory_stops_the_run(self):
        r = self.dry_run("learned_markov_14", "--learned-dir", str(self.dir))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"missing hotset input: {self.dir}/learned_markov_YC_orig_N14_test3.csv", r.stderr)

    def test_the_sidecar_in_the_given_directory_is_checked_for_leakage(self):
        self.hotset("learned_markov_YC_orig_N14_test3.csv", range(1, 8))
        (self.dir / "learned_markov_YC_orig_N14_test3.meta.json").write_text(json.dumps({"train_seeds": [1, 2, 3]}))
        r = self.dry_run("learned_markov_14", "--learned-dir", str(self.dir))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("LEAKAGE", r.stderr)


if __name__ == "__main__":
    unittest.main()
