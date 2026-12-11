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


    def test_experiment_harness_picks_the_build_and_the_fingerprint_names_it(self):
        code = ("import sys, json; sys.path.insert(0, sys.argv[1]); import run_experiment as R; "
                "print(json.dumps([str(R.BH), R.system_fingerprint(10)]))")
        run = lambda **env: json.loads(subprocess.run(
            [sys.executable, "-c", code, str(REPO)], capture_output=True, text=True, check=True,
            env={**{k: v for k, v in os.environ.items() if k != "EXPERIMENT_HARNESS"}, **env}).stdout)
        bh, fp = run(EXPERIMENT_HARNESS="/nonexistent/harness")
        self.assertEqual(bh, "/nonexistent/harness")
        self.assertEqual(fp["harness"], "missing")
        bh, fp = run()
        self.assertEqual(bh, str(REPO / "pipeline/engine/benchmark_harness/benchmark_harness"))
        self.assertEqual(fp["kernel"], os.uname().release)
        self.assertRegex(fp["microcode"], r"^0x[0-9a-f]+$|^unknown$")
        self.assertEqual(fp["host"], os.uname().nodename)
        self.assertNotEqual(fp["disk"], "unknown")
        disk = fp["disk"].split(":")[0]
        self.assertEqual(fp["read_ahead_kb"], Path(f"/sys/block/{disk}/queue/read_ahead_kb").read_text().strip())


if __name__ == "__main__":
    unittest.main()
