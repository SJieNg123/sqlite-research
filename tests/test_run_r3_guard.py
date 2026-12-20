"""run_r3.run_attempt with the load guard (scripts/cpu_guard.py), and ensure_index.

A gate that does not clear voids the attempt without running the harness: one index.tsv row with
void_reasons load_before, load_void.tsv in the attempt directory, and .done so a rerun does not
retry it. A clear gate runs the harness once, takes the span when the harness has exited, takes
end_utc, and only then the record with its after window. Load during the run adds load_during to
the validity reasons; rc stays the harness's. Each row has exactly the columns of INDEX_HEADER.
The harness, fingerprint, validity and the guard's measurements are replaced, so nothing here runs
a benchmark.
Run: python3 -m unittest tests.test_run_r3_guard
"""
import datetime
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
THREAD = {"pid": 7, "tid": 8, "user": "bob", "comm": "srb_holdout", "share": 0.9, "cpu": 27}
QUIET = cpu_guard.Residual(0.5, -0.5, 0.1)
LOADED = cpu_guard.Residual(90.0, 80.0, 0.1)


def record(g, sp=None):
    """The shape of cpu_guard.Guard.record with marker values."""
    f = {k: f"<{k}>" for k in cpu_guard.GUARD_FIELDS}
    if sp is None:
        f.update(void_reason="load_before", load_after="", cpu_util_after="", span_ms="")
    else:
        f["void_reason"] = "load_during" if sp.over else ""
    return f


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
        self.events, self.harness_rc, self.validity = [], 0, []
        for target, value in (("fingerprint", lambda cpu: dict(FP)),
                              ("plan_files", lambda *a: self.out / "plans"),
                              ("harness_cmd", lambda *a: ["harness"]),
                              ("validity", lambda *a: (list(self.validity), "-50.0", [])),
                              ("datetime", SimpleNamespace(datetime=self, timezone=datetime.timezone))):
            p = mock.patch.object(run_r3, target, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(run_r3.subprocess, "run", self.fake_run)
        p.start()
        self.addCleanup(p.stop)

    def now(self, tz):
        self.events.append("utc")
        return datetime.datetime(2026, 12, 20, 1, 2, len(self.events), tzinfo=tz)

    def fake_run(self, cmd, **kw):
        self.events += ["harness", "exit"]
        return subprocess.CompletedProcess(cmd, self.harness_rc)

    def row(self):
        lines = self.index.read_text().splitlines()
        header = lines[0].split("\t")
        self.assertEqual(len(lines), 2)
        values = lines[1].split("\t")
        self.assertEqual(len(values), len(header))
        return dict(zip(header, values))

    def attempt(self, clear=True, over=False):
        gate_res = QUIET if clear else LOADED
        g = cpu_guard.Gate(clear, 0.0 if clear else 596.7, None, None, gate_res, [] if clear else [THREAD], {})
        sp = cpu_guard.Span(cpu_guard.Residual(700.0, 650.0, 1.5) if over else QUIET, over, [THREAD] if over else [])

        def spy(name, value):
            def f(*a):
                self.events.append(name)
                return value(*a) if callable(value) else value
            return f
        with mock.patch.object(cpu_guard, "gate", spy("gate", g)), \
             mock.patch.object(cpu_guard, "span", spy("span", sp)), \
             mock.patch.object(cpu_guard, "record", spy("record", record)):
            return run_r3.run_attempt(self.cfg, self.out, self.r, self.index)

    def attempt_dir(self):
        return self.out / "runs" / run_r3.run_id(self.r) / "attempt-1"

    def void_line(self):
        (line,) = (self.attempt_dir() / cpu_guard.VOID_FILE).read_text().splitlines()
        return line.split("\t")[1:]

    def test_a_gate_that_does_not_clear_voids_without_running_the_harness(self):
        rc, reasons, details = self.attempt(clear=False)
        self.assertEqual((rc, reasons), (0, ["load_before"]))
        self.assertEqual(self.events, ["gate", "utc", "record"])
        self.assertIn("596.7s", details[0])
        row = self.row()
        self.assertEqual((row["valid"], row["void_reasons"], row["void_reason"], row["waited_s"], row["load_before"]),
                         ("0", "load_before", "load_before", "<waited_s>", "<load_before>"))
        self.assertEqual((row["cpu_util_after"], row["span_ms"], row["start_utc"]), ("", "", row["end_utc"]))
        self.assertTrue((self.attempt_dir().parent / ".done").exists())
        self.assertEqual(self.void_line(), ["run_r3", run_r3.run_id(self.r), "load_before", "596.7", "90.000", "80.000",
                                            "7/8:bob:srb_holdout:0.9:27"])

    def test_a_clear_gate_runs_the_harness_once_and_records_the_load(self):
        rc, reasons, _details = self.attempt()
        self.assertEqual((rc, reasons, self.events.count("harness")), (0, [], 1))
        row = self.row()
        self.assertEqual({k: row[k] for k in cpu_guard.GUARD_FIELDS}, record(None, SimpleNamespace(over=False)))
        self.assertEqual((row["valid"], row["lead_actual_us"], row["loadavg"]), ("1", "-50.0", "0.10 0.20 0.30"))
        self.assertFalse((self.attempt_dir() / cpu_guard.VOID_FILE).exists())

    def test_span_follows_the_harness_exit_and_end_utc_precedes_the_record(self):
        self.attempt()
        self.assertEqual(self.events, ["gate", "utc", "harness", "exit", "span", "utc", "record"])
        row = self.row()
        self.assertEqual((row["start_utc"], row["end_utc"]), ("2026-12-20T01:02:02Z", "2026-12-20T01:02:06Z"))

    def test_load_during_voids_the_run_that_ran_and_is_not_retried(self):
        self.validity = ["cold"]
        rc, reasons, details = self.attempt(over=True)
        self.assertEqual((rc, reasons, self.events.count("harness")), (0, ["cold", "load_during"], 1))
        self.assertIn("700.0 ms", details[-1])
        row = self.row()
        self.assertEqual((row["valid"], row["void_reasons"], row["void_reason"], row["rc"]),
                         ("0", "cold,load_during", "load_during", "0"))
        self.assertTrue((self.attempt_dir().parent / ".done").exists())
        self.assertEqual(self.void_line(), ["run_r3", run_r3.run_id(self.r), "load_during", "0.0", "700.000", "650.000",
                                            "7/8:bob:srb_holdout:0.9:27"])

    def test_load_during_alone_voids(self):
        _rc, reasons, _details = self.attempt(over=True)
        self.assertEqual((reasons, self.row()["valid"]), (["load_during"], "0"))

    def test_a_failed_harness_keeps_its_rc_under_load_during(self):
        self.harness_rc = 3
        self.validity = ["rc"]
        rc, reasons, _details = self.attempt(over=True)
        self.assertEqual((rc, reasons, self.row()["rc"]), (3, ["rc", "load_during"], "3"))
        self.assertFalse((self.attempt_dir().parent / ".done").exists())

    def test_the_index_has_the_load_record_columns(self):
        header = run_r3.INDEX_HEADER.rstrip("\n").split("\t")
        self.assertEqual(tuple(header[-len(cpu_guard.GUARD_FIELDS):]), cpu_guard.GUARD_FIELDS)


class CmdRunPins(unittest.TestCase):
    def test_pin_follows_the_lock_check_and_nothing_runs_before_it(self):
        import bench_lock_held
        cfg, _h = run_r3.load_config()
        ev = []

        class Stop(Exception):
            pass

        def pin(cpus):
            ev.append(("pin", set(cpus)))
            raise Stop

        def ran(*a, **k):
            ev.append("ran")
            raise AssertionError("ran past the missing pin")
        with mock.patch.object(bench_lock_held, "require_bench_lock", lambda prog: ev.append("lock")), \
                mock.patch.object(cpu_guard, "pin_runner", pin), mock.patch.object(run_r3, "sh", ran), \
                mock.patch.object(Path, "mkdir", ran), self.assertRaises(Stop):
            run_r3.cmd_run(SimpleNamespace(outdir=None))
        self.assertEqual(ev, ["lock", ("pin", {cfg["cpu"], *(c["helper_cpu"] for c in cfg["cpu_configs"].values())})])
        self.assertEqual(ev[1][1], {10, 11})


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
