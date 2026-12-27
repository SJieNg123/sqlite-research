"""LG1-amend2 c: the batch hands each runner's guard the file to write to while its gate waits (the
batch's log.tsv), and a caller's value never reaches a runner."""
import ast
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tools")]
import cpu_guard  # noqa: E402
import final_batch as F  # noqa: E402
import final_batch_plan as P  # noqa: E402


class Captured:
    env = None

    def __init__(self, argv, **kw):
        Captured.env = kw["env"]

    def wait(self):
        return 0


class GateStatus(unittest.TestCase):
    def launch(self, status):
        inv = next(i for i in P.build() if i.runner == "run_r1")
        real, F.subprocess.Popen = F.subprocess.Popen, Captured
        try:
            with tempfile.TemporaryDirectory() as d:
                self.assertEqual(F.launch(inv, Path(d) / "out", Path(d), status), 0)
        finally:
            F.subprocess.Popen = real
        return Captured.env

    def test_every_launch_of_the_batch_hands_over_its_log(self):
        tree = ast.parse((ROOT / "scripts/final_batch.py").read_text())
        calls = {f.name: [c for c in ast.walk(f) if isinstance(c, ast.Call) and getattr(c.func, "id", None) == "launch"]
                 for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)}
        launching = {name: cs for name, cs in calls.items() if cs and name != "launch"}
        self.assertEqual(sorted(launching), ["run_block", "run_readahead"])
        for name, cs in launching.items():
            for c in cs:
                self.assertEqual(ast.unparse(c.args[3]) if len(c.args) == 4 else None, "batch.dir / 'log.tsv'", name)

    def test_the_name_is_the_guards(self):
        self.assertEqual(F.GATE_STATUS_ENV, cpu_guard.STATUS_ENV)

    def test_launch_sets_the_batch_log_and_drops_the_callers(self):
        os.environ[F.GATE_STATUS_ENV] = "/tmp/elsewhere"
        self.addCleanup(os.environ.pop, F.GATE_STATUS_ENV, None)
        self.assertEqual(self.launch("/b/log.tsv")[F.GATE_STATUS_ENV], "/b/log.tsv")
        self.assertNotIn(F.GATE_STATUS_ENV, self.launch(None), "a launch without a batch (the calibration) passes none")


if __name__ == "__main__":
    unittest.main()
