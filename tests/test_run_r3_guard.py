"""run_r3.run_attempt and cmd_run after LG1-amend4: no load gate, span or record runs around the
harness, and the runner is not pinned.

An attempt runs the harness once and writes one index.tsv row with exactly the columns of
INDEX_HEADER: start_utc is taken before the harness and end_utc after it, rc is the harness's, the
void reasons are the validity rules' alone and the GUARD_FIELDS columns are empty. An attempt
with rc 0 is done, void or not; a failed harness gets no .done and a rerun tries it again. An
interrupted attempt counts toward nothing and is renamed, and every rename is logged. The harness,
fingerprint and validity are replaced, so nothing here runs a benchmark.
Run: python3 -m unittest tests.test_run_r3_guard
"""
import contextlib
import datetime
import io
import os
import re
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
        return datetime.datetime(2026, 12, 31, 1, 2, len(self.events), tzinfo=tz)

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

    def attempt(self):
        return run_r3.run_attempt(self.cfg, self.out, self.r, self.index)

    def done(self):
        return (self.out / "runs" / run_r3.run_id(self.r) / ".done").exists()

    def test_the_harness_runs_once_between_start_utc_and_end_utc(self):
        self.assertEqual(self.attempt(), (0, [], []))
        self.assertEqual(self.events, ["utc", "harness", "exit", "utc"])
        row = self.row()
        self.assertEqual((row["start_utc"], row["end_utc"]), ("2026-12-31T01:02:01Z", "2026-12-31T01:02:04Z"))
        self.assertEqual((row["rc"], row["valid"], row["void_reasons"], row["load_retry"]), ("0", "1", "", "0"))

    def test_the_guard_columns_are_there_and_empty(self):
        self.attempt()
        row = self.row()
        self.assertEqual(list(row), run_r3.INDEX_HEADER.rstrip("\n").split("\t"))
        self.assertTrue(all(row[k] == "" for k in cpu_guard.GUARD_FIELDS))
        self.assertEqual(row["loadavg"], FP["loadavg"])

    def test_a_void_run_is_done_at_once_and_not_retried(self):
        self.validity = ["cold"]
        self.assertEqual(self.attempt()[:2], (0, ["cold"]))
        self.assertEqual(self.row()["void_reasons"], "cold")
        self.assertTrue(self.done())

    def test_a_failed_harness_keeps_its_rc_and_is_not_done(self):
        self.harness_rc, self.validity = 3, ["rc"]
        self.assertEqual(self.attempt()[:2], (3, ["rc"]))
        self.assertEqual(self.row()["rc"], "3")
        self.assertFalse(self.done())

    def test_no_load_void_file_is_written(self):
        self.attempt()
        self.assertEqual(sorted(p.name for p in (self.out / "runs" / run_r3.run_id(self.r) / "attempt-1").iterdir()),
                         ["cmd.txt", "stderr.txt", "stdout.txt"])


class Passes(unittest.TestCase):
    """cmd_run's passes. Each harness call's outcome is scripted in the order the calls happen:
    "ok", "cold" (void for another reason), "rc" (the harness fails) or "interrupt" (the invocation
    is interrupted while the harness runs)."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.out = self.tmp / "out"
        self.cfg, _h = run_r3.load_config()
        args = SimpleNamespace(workloads="A", seeds="1", settings="harness", configs="b100",
                               arms="Dump hybrid,Dump lead L=0us", reps="1", outdir=None)
        self.runs = [r for r in run_r3.schedule(self.cfg, args) if not r["warmup"]][:2]
        self.assertEqual(len(self.runs), 2)
        self.script, self.cur = [], None
        bh = self.tmp / "bh"
        bh.write_bytes(b"x")
        import bench_lock_held

        def forbidden(*a, **k):
            raise AssertionError("the runner changed its CPU affinity")
        for obj, name, value in (
                (run_r3, "BH", bh), (run_r3, "SHM", self.tmp / "shm"), (run_r3, "fingerprint", lambda cpu: dict(FP)),
                (run_r3, "plan_files", lambda *a: self.out / "plans"), (run_r3, "harness_cmd", lambda *a: ["harness"]),
                (run_r3, "validity", self.validity), (run_r3, "schedule", lambda cfg, a: list(self.runs)),
                (run_r3, "sh", lambda *c: ""), (run_r3.subprocess, "run", self.fake_run),
                (bench_lock_held, "require_bench_lock", lambda prog: None), (os, "sched_setaffinity", forbidden)):
            p = mock.patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)

    def validity(self, cfg, r, a, plans, rc, ra):
        return (["rc"] if rc else []) + (["cold"] if self.cur == "cold" else []), "-50.0", []

    def fake_run(self, cmd, **kw):
        self.cur = self.script.pop(0)
        if self.cur == "interrupt":
            raise KeyboardInterrupt
        return subprocess.CompletedProcess(cmd, 3 if self.cur == "rc" else 0)

    def go_out(self, *script):
        """(exit code, stdout) of one invocation of cmd_run on self.out."""
        self.script = list(script)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = run_r3.cmd_run(SimpleNamespace(outdir=str(self.out)))
        self.assertEqual(self.script, [], "the script was not used up")
        return rc, out.getvalue()

    def go(self, *script):
        return self.go_out(*script)[0]

    def go_interrupted(self, *script):
        self.script = list(script)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(KeyboardInterrupt):
            run_r3.cmd_run(SimpleNamespace(outdir=str(self.out)))
        self.assertEqual(self.script, [], "the script was not used up")

    def run_rows(self, i):
        return [r for r in self.rows() if r["run"] == run_r3.run_id(self.runs[i])]

    def attempts(self, i):
        d = self.out / "runs" / run_r3.run_id(self.runs[i])
        return sorted(int(p.name.split("-")[1]) for p in d.glob("attempt-*")), (d / ".done").exists()

    def rows(self):
        lines = (self.out / "index.tsv").read_text().splitlines()
        h = lines[0].split("\t")
        return [dict(zip(h, ln.split("\t"))) for ln in lines[1:]]

    def test_each_run_has_one_attempt_and_is_done(self):
        self.assertEqual(self.go("ok", "cold"), 0)
        self.assertEqual([self.attempts(i) for i in (0, 1)], [([1], True), ([1], True)])
        self.assertEqual([r["load_retry"] for r in self.rows()], ["0", "0"])
        self.assertEqual(self.go(), 0)
        self.assertEqual(len(self.rows()), 2)

    def test_a_failed_harness_is_not_retried_in_the_same_invocation_and_a_rerun_tries_it(self):
        self.assertEqual(self.go("rc", "ok"), 1)
        self.assertEqual(self.attempts(0), ([1], False))
        self.assertEqual(self.go("rc"), 1)
        self.assertEqual(self.go("ok"), 0)
        self.assertEqual(self.attempts(0), ([1, 2, 3], True))

    def test_a_failed_harness_is_rerun_without_a_limit_and_load_retry_stays_0(self):
        self.assertEqual(self.go("rc", "ok"), 1)
        for _ in range(4):
            self.assertEqual(self.go("rc"), 1)
        self.assertEqual(self.attempts(0), ([1, 2, 3, 4, 5], False))
        self.assertEqual(self.go("ok"), 0)
        self.assertEqual(self.attempts(0), ([1, 2, 3, 4, 5, 6], True))
        self.assertEqual({r["load_retry"] for r in self.rows()}, {"0"})

    def test_the_summary_lists_failed_runs(self):
        rid0, rid1 = (run_r3.run_id(r) for r in self.runs)
        rc, out = self.go_out("rc", "ok")
        self.assertEqual(rc, 1)
        self.assertIn(f"run_r3.py: {rid0} failed (rc=3) at attempt 1 and has no .done", out)
        self.assertNotIn(f"{rid1} failed", out)
        self.assertNotIn("void for load", out)

    def test_an_interrupted_attempt_counts_toward_nothing(self):
        self.go_interrupted("interrupt")
        d = self.out / "runs" / run_r3.run_id(self.runs[0])
        self.assertTrue((d / "attempt-1").exists())
        self.assertEqual(self.go("ok", "ok"), 0)
        self.assertEqual(self.attempts(0), ([1], True))
        self.assertTrue((d / "interrupted-1").exists())
        self.assertEqual({r["load_retry"] for r in self.rows()}, {"0"})

    def test_every_rename_of_an_interrupted_attempt_is_logged_and_printed(self):
        self.go_interrupted("interrupt")
        self.assertFalse((self.out / run_r3.RENAMES_FILE).exists())
        self.go_interrupted("interrupt")
        self.go_interrupted("interrupt")
        rid = run_r3.run_id(self.runs[0])
        rc, text = self.go_out("ok", "ok")
        self.assertEqual(rc, 0)
        lines = [ln.split("\t") for ln in (self.out / run_r3.RENAMES_FILE).read_text().splitlines()]
        self.assertEqual(lines[0], run_r3.RENAMES_HEADER.split())
        self.assertEqual([ln[1:] for ln in lines[1:]],
                         [[rid, "attempt-1", "interrupted-1", "no index.tsv row"],
                          [rid, "attempt-1", "interrupted-1.2", "no index.tsv row"],
                          [rid, "attempt-1", "interrupted-1.3", "no index.tsv row"]])
        self.assertTrue(all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", ln[0]) for ln in lines[1:]))
        self.assertEqual((self.out / run_r3.RENAMES_FILE).read_text().count("utc\t"), 1)
        self.assertEqual(sorted(p.name for p in (self.out / "runs" / rid).iterdir()),
                         [".done", "attempt-1", "interrupted-1", "interrupted-1.2", "interrupted-1.3"])

    def test_a_rename_is_printed_when_it_happens(self):
        self.go_interrupted("interrupt")
        rc, text = self.go_out("ok", "ok")
        self.assertIn("RENAMED", text)
        self.assertIn("attempt-1\tinterrupted-1\tno index.tsv row", text)

    def test_a_rename_whose_row_was_lost_is_logged_on_the_next_pass(self):
        self.go_interrupted("interrupt")
        with mock.patch.object(run_r3, "log_rename", side_effect=OSError(28, "No space left on device")), \
                self.assertRaises(OSError):
            self.go("ok", "ok")
        rid = run_r3.run_id(self.runs[0])
        self.assertTrue((self.out / "runs" / rid / "interrupted-1").exists())
        self.assertFalse((self.out / run_r3.RENAMES_FILE).exists())
        self.assertEqual(self.go("ok", "ok"), 0)
        lines = [ln.split("\t")[1:] for ln in (self.out / run_r3.RENAMES_FILE).read_text().splitlines()[1:]]
        self.assertEqual(lines, [[rid, "attempt-1", "interrupted-1", "rename found unlogged"]])
        with contextlib.redirect_stdout(io.StringIO()):
            run_r3.set_aside_interrupted(self.out / "runs" / rid, {1}, self.out)
        self.assertEqual(len((self.out / run_r3.RENAMES_FILE).read_text().splitlines()), 2)

    def test_the_rename_line_reaches_a_redirected_stdout_at_once(self):
        d = self.out / "runs" / "r"
        (d / "attempt-1").mkdir(parents=True)
        raw = io.BytesIO()
        with mock.patch.object(sys, "stdout", io.TextIOWrapper(raw, write_through=False)):
            run_r3.set_aside_interrupted(d, set(), self.out)
            self.assertIn(b"RENAMED", raw.getvalue())

    def test_nothing_is_logged_when_nothing_is_renamed(self):
        self.assertEqual(self.go("ok", "ok"), 0)
        self.assertFalse((self.out / run_r3.RENAMES_FILE).exists())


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
