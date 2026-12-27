"""LG1-amend2 c: the batch hands each runner's guard the file to write to while its gate waits (the
batch's log.tsv), and a caller's value never reaches a runner."""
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

    def test_the_name_is_the_guards(self):
        self.assertEqual(F.GATE_STATUS_ENV, cpu_guard.STATUS_ENV)

    def test_launch_sets_the_batch_log_and_drops_the_callers(self):
        os.environ[F.GATE_STATUS_ENV] = "/tmp/elsewhere"
        self.addCleanup(os.environ.pop, F.GATE_STATUS_ENV, None)
        self.assertEqual(self.launch("/b/log.tsv")[F.GATE_STATUS_ENV], "/b/log.tsv")
        self.assertNotIn(F.GATE_STATUS_ENV, self.launch(None), "a launch without a batch (the calibration) passes none")


if __name__ == "__main__":
    unittest.main()
