"""run_r3.run_attempt with the foreign-load gate (scripts/cpu_guard.py), and ensure_index.

A gate that does not clear voids the attempt without running the harness: one index.tsv row with
void_reasons foreign_load, foreign_void.txt in the attempt directory, and .done so a rerun does not
retry it. A clear gate runs the harness once and writes the load record into the row. Each row
has exactly the columns of INDEX_HEADER. The harness, fingerprint and validity are replaced, so
nothing here runs a benchmark.
Run: python3 -m unittest tests.test_run_r3_guard
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import cpu_guard  # noqa: E402
import run_r3  # noqa: E402

FP = {"host": "h", "kernel": "k", "microcode": "m", "disk": "d", "read_ahead_kb": "128", "harness": "x",
      "loadavg": "0.10 0.20 0.30"}
SNAP = {"loadavg": "0.10 0.20 0.30", "cpu": {n: (0, 100) for n in cpu_guard.CPUS}}
RECORD = {"load_before": "0.10 0.20 0.30", "load_after": "0.11 0.20 0.30", "cpu8_15_util_before": "0.000",
          "cpu8_15_util_before_max": "0.000", "cpu8_15_util_after": "0.010", "cpu8_15_util_after_max": "0.020",
          "foreign_wait_s": "0.0"}
OFFENDER = {"pid": 7, "tid": 8, "user": "bob", "comm": "srb_holdout", "share": 0.9, "cpu": 12}


class RunAttempt(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.out = Path(d.name)
        self.cfg, _h = run_r3.load_config()
        args = SimpleNamespace(workloads="A", seeds="1", settings="harness", configs="b100",
                               arms="Dump hybrid", reps="1", outdir=None)
        self.r = next(r for r in run_r3.schedule(self.cfg, args) if not r["warmup"])
        self.index = run_r3.ensure_index(self.out / "index.tsv")
        self.calls = []
        for target, value in (("fingerprint", lambda cpu: dict(FP)),
                              ("plan_files", lambda *a: self.out / "plans"),
                              ("harness_cmd", lambda *a: ["harness"]),
                              ("validity", lambda *a: ([], "-50.0", []))):
            p = mock.patch.object(run_r3, target, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(run_r3.subprocess, "run", self.fake_run)
        p.start()
        self.addCleanup(p.stop)

    def fake_run(self, cmd, **kw):
        self.calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    def row(self):
        lines = self.index.read_text().splitlines()
        header = lines[0].split("\t")
        self.assertEqual(len(lines), 2)
        values = lines[1].split("\t")
        self.assertEqual(len(values), len(header))
        return dict(zip(header, values))

    def attempt(self, gate):
        with mock.patch.object(cpu_guard, "gate", lambda: gate), \
             mock.patch.object(cpu_guard, "record", lambda g: dict(RECORD)):
            return run_r3.run_attempt(self.cfg, self.out, self.r, self.index)

    def test_a_gate_that_does_not_clear_voids_without_running_the_harness(self):
        rc, reasons, _details = self.attempt(cpu_guard.Gate(False, 600.0, [OFFENDER], (SNAP, SNAP)))
        self.assertEqual((rc, reasons, self.calls), (0, ["foreign_load"], []))
        row = self.row()
        self.assertEqual((row["valid"], row["void_reasons"], row["foreign_wait_s"], row["load_before"]),
                         ("0", "foreign_load", "600.0", "0.10 0.20 0.30"))
        self.assertEqual(row["cpu8_15_util_after"], "")
        run_dir = self.out / "runs" / run_r3.run_id(self.r)
        self.assertTrue((run_dir / ".done").exists())
        self.assertIn("7/8:bob:srb_holdout:0.9:12", (run_dir / "attempt-1" / "foreign_void.txt").read_text())

    def test_a_clear_gate_runs_the_harness_once_and_records_the_load(self):
        rc, reasons, _details = self.attempt(cpu_guard.Gate(True, 0.0, [], (SNAP, SNAP)))
        self.assertEqual((rc, reasons, self.calls), (0, [], [["harness"]]))
        row = self.row()
        self.assertEqual({k: row[k] for k in cpu_guard.GUARD_FIELDS}, RECORD)
        self.assertEqual((row["valid"], row["lead_actual_us"], row["loadavg"]), ("1", "-50.0", "0.10 0.20 0.30"))


class EnsureIndex(unittest.TestCase):
    def test_an_index_from_an_older_run_r3_stops_the_run(self):
        with tempfile.TemporaryDirectory() as d:
            index = Path(d) / "index.tsv"
            index.write_text("run\tattempt\trc\n")
            with self.assertRaises(SystemExit):
                run_r3.ensure_index(index)
            index.write_text(run_r3.INDEX_HEADER)
            self.assertEqual(run_r3.ensure_index(index), index)


if __name__ == "__main__":
    unittest.main()
