"""The runners find their inputs in the checkout they are in, worktrees included.

run_experiment.py and run_experiment_ycsb.py used to default ROOT to another machine's path
(/home/u03/...), so load_classify failed in any checkout run without EXPERIMENT_ROOT.
Each case imports the module in a fresh interpreter, from outside the repo.
Run: python3 -m unittest tests.test_experiment_root
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PROBE = """
import json, sys
sys.path.insert(0, sys.argv[1])
m = __import__(sys.argv[2])
out = {"root": str(m.ROOT)}
if sys.argv[3] == "classify":
    c = m.load_classify("orig")
    out.update(pages=len(c), page2=c[2][0])
print(json.dumps(out))
"""


def probe(module, classify=False, **env):
    base = {k: v for k, v in os.environ.items() if k != "EXPERIMENT_ROOT"}
    with tempfile.TemporaryDirectory() as cwd:
        r = subprocess.run([sys.executable, "-c", PROBE, str(REPO), module, "classify" if classify else "root"], cwd=cwd,
                           env=dict(base, **env), capture_output=True, text=True)
    if r.returncode:
        raise AssertionError(r.stderr.strip().splitlines()[-1])
    return json.loads(r.stdout)


class ExperimentRoot(unittest.TestCase):
    def test_load_classify_works_without_experiment_root(self):
        out = probe("run_experiment", classify=True)
        self.assertEqual(out["root"], str(REPO))
        self.assertEqual(out["pages"], 26331)
        self.assertEqual(out["page2"], "interior_table")

    def test_ycsb_driver_uses_the_same_checkout(self):
        self.assertEqual(probe("run_experiment_ycsb")["root"], str(REPO))

    def test_experiment_root_still_overrides(self):
        with tempfile.TemporaryDirectory() as other:
            self.assertEqual(probe("run_experiment_ycsb", EXPERIMENT_ROOT=other)["root"], other)


if __name__ == "__main__":
    unittest.main()
