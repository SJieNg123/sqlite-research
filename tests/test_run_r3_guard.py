"""run_r3.run_attempt with the load guard (scripts/cpu_guard.py), and ensure_index.

A gate that does not clear voids the attempt without running the harness: one index.tsv row with
void_reasons load_before and load_void.tsv in the attempt directory. A load void is retried in
a later pass of the same invocation, up to 4 completed load voids, and gets no .done before the 4th. A clear gate runs the harness once, takes the span when the harness has exited, takes
end_utc, and only then the record with its after window. Load during the run adds load_during to
the validity reasons; rc stays the harness's. Each row has exactly the columns of INDEX_HEADER.
The harness, fingerprint, validity and the guard's measurements are replaced, so nothing here runs
a benchmark.
Run: python3 -m unittest tests.test_run_r3_guard
"""
import contextlib
import datetime
import io
import re
import shutil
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
        self.assertFalse((self.attempt_dir().parent / ".done").exists())
        self.assertEqual(self.void_line(), ["run_r3", run_r3.run_id(self.r), "load_before", "596.7", "90.000", "80.000",
                                            "7/8:bob:srb_holdout:0.9:27", "0"])
        self.assertEqual(row["load_retry"], "0")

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

    def test_load_during_voids_the_run_that_ran_and_with_another_reason_is_done_at_once(self):
        self.validity = ["cold"]
        rc, reasons, details = self.attempt(over=True)
        self.assertEqual((rc, reasons, self.events.count("harness")), (0, ["cold", "load_during"], 1))
        self.assertIn("700.0 ms", details[-1])
        row = self.row()
        self.assertEqual((row["valid"], row["void_reasons"], row["void_reason"], row["rc"]),
                         ("0", "cold,load_during", "load_during", "0"))
        self.assertTrue((self.attempt_dir().parent / ".done").exists())
        self.assertEqual(self.void_line(), ["run_r3", run_r3.run_id(self.r), "load_during", "0.0", "700.000", "650.000",
                                            "7/8:bob:srb_holdout:0.9:27", "0"])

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
        self.assertEqual(header[-len(cpu_guard.GUARD_FIELDS) - 1], "load_retry")

    def test_a_clear_run_is_done_at_once(self):
        self.attempt()
        self.assertTrue((self.attempt_dir().parent / ".done").exists())

    def test_a_void_for_another_reason_is_done_at_once(self):
        self.validity = ["cold"]
        self.attempt()
        self.assertTrue((self.attempt_dir().parent / ".done").exists())

    def seed(self, *attempts):
        """Completed earlier attempts of self.r: (rc, reasons) each, as index.tsv rows and attempt directories."""
        d = self.out / "runs" / run_r3.run_id(self.r)
        head = run_r3.INDEX_HEADER.rstrip("\n").split("\t")
        with open(self.index, "a") as f:
            for k, (rc, reasons) in enumerate(attempts, 1):
                (d / f"attempt-{k}").mkdir(parents=True, exist_ok=True)
                row = dict.fromkeys(head, "")
                row.update(run=run_r3.run_id(self.r), attempt=k, rc=rc, void_reasons=",".join(reasons))
                f.write("\t".join(map(str, row.values())) + "\n")

    def test_the_fourth_completed_load_void_is_done_and_a_failure_is_not(self):
        three = [(0, ["load_during"])] * 3
        for kw, rc, done in (({"clear": False}, 0, True), ({"over": True}, 0, True), ({}, 3, False)):
            with self.subTest(kw):
                d = self.out / "runs" / run_r3.run_id(self.r)
                self.seed(*three)
                self.harness_rc = rc
                self.validity = ["rc"] if rc else []
                self.attempt(**kw)
                self.assertEqual((d / ".done").exists(), done)
                self.assertTrue((d / "attempt-4").exists())
                self.assertEqual(self.index.read_text().splitlines()[-1].split("\t")[-len(cpu_guard.GUARD_FIELDS) - 1], "3")
                shutil.rmtree(d)
                self.index.write_text(run_r3.INDEX_HEADER)

    def test_a_third_completed_load_void_is_not_done(self):
        self.seed((0, ["load_before"]), (0, ["load_during"]))
        self.attempt(over=True)
        self.assertFalse((self.attempt_dir().parent / ".done").exists())

    def test_attempt_directories_without_a_row_are_set_aside_and_count_toward_nothing(self):
        self.seed((0, ["load_during"]))
        d = self.out / "runs" / run_r3.run_id(self.r)
        (d / "attempt-2").mkdir()
        (d / "attempt-2" / "cmd.txt").write_text("x\n")
        self.attempt(over=True)
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["attempt-1", "attempt-2", "interrupted-2"])
        self.assertTrue((d / "interrupted-2" / "cmd.txt").exists())
        self.assertEqual(self.index.read_text().splitlines()[-1].split("\t")[1], "2")

    def test_a_failed_harness_with_load_during_does_not_count_as_a_load_void(self):
        self.seed((3, ["rc", "load_during"]))
        self.attempt()
        row = [dict(zip(run_r3.INDEX_HEADER.split("\t"), ln.split("\t"))) for ln in self.index.read_text().splitlines()[1:]][-1]
        self.assertEqual(row["load_retry"], "0")

    def test_the_run_r3_rule_is_the_cpu_guard_rule(self):
        self.assertIs(run_r3.is_load_void, cpu_guard.is_load_void)
        self.assertFalse(run_r3.is_load_void(0, ["cold", "load_during"]))
        self.assertFalse(run_r3.is_load_void(3, ["load_during"]))
        self.assertFalse(run_r3.is_load_void(0, []))


class Passes(unittest.TestCase):
    """cmd_run's passes. Each attempt's outcome is scripted in the order the attempts happen: "ok",
    "load_before", "load_during", "cold" (a void for another reason), "cold_load" (cold and loaded), "rc" (the
    harness fails), "rc_load" (it fails and the machine was loaded) or "interrupt" (the invocation is
    interrupted while the gate waits)."""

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
        self.script, self.cur, self.started = [], None, []
        bh = self.tmp / "bh"
        bh.write_bytes(b"x")
        import bench_lock_held
        for obj, name, value in (
                (run_r3, "BH", bh), (run_r3, "SHM", self.tmp / "shm"), (run_r3, "fingerprint", lambda cpu: dict(FP)),
                (run_r3, "plan_files", lambda *a: self.out / "plans"), (run_r3, "harness_cmd", lambda *a: ["harness"]),
                (run_r3, "validity", self.validity), (run_r3, "schedule", lambda cfg, a: list(self.runs)),
                (run_r3, "sh", lambda *c: ""), (run_r3.subprocess, "run", self.fake_run),
                (bench_lock_held, "require_bench_lock", lambda prog: None),
                (cpu_guard, "pin_runner", lambda cpus: set(cpus)), (cpu_guard, "gate", self.gate),
                (cpu_guard, "span", self.span), (cpu_guard, "record", record)):
            p = mock.patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)

    def gate(self):
        self.cur = self.script.pop(0)
        if self.cur == "interrupt":
            raise KeyboardInterrupt
        clear = self.cur != "load_before"
        return cpu_guard.Gate(clear, 0.0 if clear else 596.7, None, None, QUIET if clear else LOADED,
                              [] if clear else [THREAD], {})

    def span(self, g):
        return cpu_guard.Span(QUIET, self.cur in ("load_during", "rc_load", "cold_load"), [])

    def validity(self, cfg, r, a, plans, rc, ra):
        return (["rc"] if rc else []) + (["cold"] if self.cur in ("cold", "cold_load") else []), "-50.0", []

    def fake_run(self, cmd, **kw):
        return subprocess.CompletedProcess(cmd, 3 if self.cur in ("rc", "rc_load") else 0)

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

    def test_a_run_voided_for_load_twice_then_valid_has_three_attempts_the_last_done(self):
        self.go("load_during", "ok", "load_before", "ok")
        self.assertEqual((self.attempts(0), self.attempts(1)), (([1, 2, 3], True), ([1], True)))
        rows = [r for r in self.rows() if r["run"] == run_r3.run_id(self.runs[0])]
        self.assertEqual([(r["attempt"], r["load_retry"], r["valid"]) for r in rows], [("1", "0", "0"), ("2", "1", "0"), ("3", "2", "1")])
        self.assertEqual([r["void_reasons"] for r in rows], ["load_during", "load_before", ""])

    def test_retries_come_after_the_first_pass_over_every_run(self):
        self.go("load_during", "ok", "ok")
        self.assertEqual([(r["run"], r["attempt"]) for r in self.rows()],
                         [(run_r3.run_id(self.runs[0]), "1"), (run_r3.run_id(self.runs[1]), "1"),
                          (run_r3.run_id(self.runs[0]), "2")])

    def test_a_run_voided_four_times_stops_at_attempt_4_done_and_is_not_tried_again(self):
        self.go("load_during", "ok", "load_before", "load_during", "load_during")
        self.assertEqual(self.attempts(0), ([1, 2, 3, 4], True))
        self.assertEqual([r["load_retry"] for r in self.rows() if r["attempt"] != "1" or r["run"] == run_r3.run_id(self.runs[0])],
                         ["0", "1", "2", "3"])
        self.go()
        self.assertEqual(self.attempts(0), ([1, 2, 3, 4], True))

    def test_the_void_lines_carry_the_retry_number(self):
        self.go("load_during", "ok", "load_before", "ok")
        d = self.out / "runs" / run_r3.run_id(self.runs[0])
        self.assertEqual([(d / f"attempt-{k}" / cpu_guard.VOID_FILE).read_text().split("\t")[-1].strip() for k in (1, 2)], ["0", "1"])
        self.assertFalse((d / "attempt-3" / cpu_guard.VOID_FILE).exists())

    def test_a_void_for_another_reason_is_not_retried(self):
        self.go("cold", "ok")
        self.assertEqual((self.attempts(0), self.attempts(1)), (([1], True), ([1], True)))

    def test_a_load_void_that_is_also_void_for_another_reason_is_not_retried(self):
        self.assertEqual(self.go("cold_load", "ok"), 0)
        self.assertEqual(self.attempts(0), ([1], True))
        self.assertEqual(self.rows()[0]["void_reasons"], "cold,load_during")

    def test_a_failed_harness_is_not_retried_in_the_same_invocation_and_a_rerun_tries_it(self):
        self.assertEqual(self.go("rc", "ok"), 1)
        self.assertEqual(self.attempts(0), ([1], False))
        self.assertEqual(self.go("ok"), 0)
        self.assertEqual(self.attempts(0), ([1, 2], True))
        self.assertEqual([r["rc"] for r in self.run_rows(0)], ["3", "0"])
        self.assertEqual([r["load_retry"] for r in self.run_rows(0)], ["0", "0"])

    def test_a_failed_harness_is_rerun_without_a_limit(self):
        self.assertEqual(self.go("rc", "ok"), 1)
        for _ in range(5):
            self.assertEqual(self.go("rc"), 1)
        self.assertEqual(self.attempts(0), ([1, 2, 3, 4, 5, 6], False))
        self.assertEqual(self.go("ok"), 0)
        self.assertEqual(self.attempts(0), ([1, 2, 3, 4, 5, 6, 7], True))
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.attempts(0), ([1, 2, 3, 4, 5, 6, 7], True))

    def test_failures_do_not_use_up_the_load_retries(self):
        self.go("rc", "ok")
        self.go("rc")
        self.go("rc")
        self.go("load_during", "load_during", "load_during", "load_during")
        self.assertEqual(self.attempts(0), ([1, 2, 3, 4, 5, 6, 7], True))
        self.assertEqual([r["load_retry"] for r in self.run_rows(0)], ["0", "0", "0", "0", "1", "2", "3"])

    def test_a_load_void_with_a_failed_harness_is_an_rc_failure_and_not_a_load_retry(self):
        self.assertEqual(self.go("rc_load", "ok"), 1)
        self.assertEqual(self.attempts(0), ([1], False))
        self.assertEqual(self.rows()[0]["void_reasons"], "rc,load_during")
        self.assertEqual(self.go("ok"), 0)
        self.assertEqual([r["load_retry"] for r in self.run_rows(0)], ["0", "0"])

    def test_an_interrupted_attempt_counts_toward_nothing(self):
        self.go_interrupted("interrupt")
        d = self.out / "runs" / run_r3.run_id(self.runs[0])
        self.assertTrue((d / "attempt-1").exists())
        self.assertEqual(self.go("load_during", "ok", "ok"), 0)
        self.assertEqual(self.attempts(0), ([1, 2], True))
        self.assertEqual([r["load_retry"] for r in self.run_rows(0)], ["0", "1"])
        self.assertTrue((d / "interrupted-1").exists())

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
        self.assertEqual(self.go("load_during", "ok", "ok"), 0)
        self.assertFalse((self.out / run_r3.RENAMES_FILE).exists())

    def test_an_interrupted_fourth_attempt_is_followed_by_a_real_fourth_load_void_not_a_fifth(self):
        self.go_interrupted("load_during", "ok", "load_during", "load_during", "interrupt")
        self.assertEqual(len(self.run_rows(0)), 3)
        self.assertFalse((self.out / "runs" / run_r3.run_id(self.runs[0]) / ".done").exists())
        self.assertEqual(self.go("load_during"), 0)
        self.assertEqual(self.attempts(0), ([1, 2, 3, 4], True))
        self.assertEqual([r["load_retry"] for r in self.run_rows(0)], ["0", "1", "2", "3"])
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.attempts(0), ([1, 2, 3, 4], True))

    def test_three_interruptions_then_a_load_void_is_retried(self):
        for _ in range(3):
            self.go_interrupted("interrupt")
        self.assertEqual(self.go("load_during", "ok", "ok"), 0)
        self.assertEqual([(r["attempt"], r["load_retry"]) for r in self.run_rows(0)], [("1", "0"), ("2", "1")])

    def test_the_exit_code_is_1_while_a_run_of_the_schedule_has_no_done(self):
        self.assertEqual(self.go("rc", "ok"), 1)
        self.assertEqual(self.go("rc"), 1)
        self.assertEqual(self.go("ok"), 0)

    def test_the_summary_lists_failed_runs_and_runs_void_for_good(self):
        rid0, rid1 = (run_r3.run_id(r) for r in self.runs)
        rc, out = self.go_out("rc", "load_before", "load_before", "load_before", "load_before")
        self.assertEqual(rc, 1)
        self.assertIn(f"run_r3.py: {rid0} failed (rc=3) at attempt 1 and has no .done", out)
        self.assertIn(f"run_r3.py: {rid1} is void for load after 4 load-void attempts", out)
        self.assertNotIn(f"{rid0} is void for load", out)
        self.assertNotIn(f"{rid1} failed", out)
        self.assertEqual(self.attempts(1), ([1, 2, 3, 4], True))

    def test_a_run_valid_on_the_fourth_attempt_is_not_listed_void_for_good(self):
        rc, out = self.go_out("load_during", "ok", "load_during", "load_during", "ok")
        self.assertEqual(rc, 0)
        self.assertNotIn("void for load after", out)
        self.assertEqual(self.attempts(0), ([1, 2, 3, 4], True))

    def test_a_rerun_that_changes_nothing_still_lists_a_run_void_for_good_and_exits_0(self):
        self.go("load_before", "ok", "load_before", "load_before", "load_before")
        rc, out = self.go_out()
        self.assertEqual(rc, 0)
        self.assertIn(f"{run_r3.run_id(self.runs[0])} is void for load after 4 load-void attempts", out)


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
