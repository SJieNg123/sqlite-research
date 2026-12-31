"""scripts/cpu_guard.py after LG1-amend4, and every runner that launches a measurement through it.

guarded() runs the launch and appends one row with its start and end time to guard_records.tsv;
the GUARD_FIELDS columns are empty, nothing is void, and nothing else runs around the launch: no
sleep, no /proc read, no change of CPU affinity. The runners are driven with subprocess.run
replaced by a fake harness. The read-only helpers that the background monitor and the batch's
quiet check still use are tested on a fake /proc and sysfs. scripts/run_r1.sh runs in a sandbox
repository with a stub harness.
Run: python3 -m unittest tests.test_cpu_guard
"""
import contextlib
import csv
import fcntl
import io
import os
import re
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import run_experiment as R  # noqa: E402
import run_experiment_ycsb as Y  # noqa: E402
import cadence as C  # noqa: E402
import cadence_ycsb as CY  # noqa: E402
import churn as CH  # noqa: E402
import churn_ycsb as CHY  # noqa: E402

G = R.cpu_guard
ROOT_PID = 1000
MEASURED = tuple(range(8, 16)) + tuple(range(24, 32))
TAG = "A/orig/2f_slru/async/rep2"
UTC = r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$"
RUNNER_FILES = ("run_experiment.py", "run_experiment_ycsb.py", "cadence.py", "cadence_ycsb.py", "churn.py",
                "churn_ycsb.py", "scripts/run_r3.py", "scripts/run_r1.sh", "scripts/check_readahead.py")


def thread_stat(tid, comm, ppid, cpu, ticks):
    f = ["0"] * 50
    f[0] = "S"
    f[1] = str(ppid)
    f[11] = str(ticks)
    f[36] = str(cpu)
    comm = comm if isinstance(comm, bytes) else comm.encode()
    return f"{tid} (".encode() + comm + b") " + " ".join(f).encode()


class FakeProc:
    """A /proc with thread stat files (and room for pressure, meminfo and loadavg), a sysfs
    topology tree (CPU n and n+16 are siblings by default) and a bench_lock.sh, in a temporary
    directory."""

    def __init__(self, test, siblings=lambda n: (n % 16, n % 16 + 16)):
        d = tempfile.TemporaryDirectory()
        test.addCleanup(d.cleanup)
        root = Path(d.name)
        self.proc, self.sysfs, self.lock = root / "proc", root / "sys", root / "bench_lock.sh"
        self.proc.mkdir()
        self.lock.write_text("#!/bin/sh\nWAIT=0\nCPUS=8-15\nexec taskset -c \"$CPUS\" \"$@\"\n")
        for n in range(32):
            (self.sysfs / f"cpu{n}" / "topology").mkdir(parents=True)
            (self.sysfs / f"cpu{n}" / "topology" / "thread_siblings_list").write_text(",".join(map(str, siblings(n))) + "\n")

    def threads(self, threads):
        for (pid, tid), (ppid, comm, cpu, ticks) in threads.items():
            d = self.proc / str(pid) / "task" / str(tid)
            d.mkdir(parents=True, exist_ok=True)
            (d / "stat").write_bytes(thread_stat(tid, comm, ppid, cpu, ticks))


class Cpus(unittest.TestCase):
    def test_measurement_cpus_are_the_mask_and_its_siblings_from_the_topology(self):
        h = FakeProc(self)
        self.assertEqual(G.measurement_cpus(h.lock, h.sysfs), MEASURED)
        h2 = FakeProc(self, siblings=lambda n: (n - n % 2, n - n % 2 + 1))
        self.assertEqual(G.measurement_cpus(h2.lock, h2.sysfs), tuple(range(8, 16)))

    def test_the_mask_is_read_from_the_cpus_line(self):
        h = FakeProc(self)
        h.lock.write_text("CPUS=2-3,6\n")
        self.assertEqual(G.measurement_cpus(h.lock, h.sysfs), (2, 3, 6, 18, 19, 22))

    def test_the_real_bench_lock_sh_has_a_cpus_line(self):
        self.assertEqual(G.measurement_cpus(sysfs=FakeProc(self).sysfs), MEASURED)


class Helpers(unittest.TestCase):
    """The reads the background monitor and the batch's quiet check make, outside any run."""

    def test_pressure_reads_some_and_full_and_skips_a_missing_file(self):
        h = FakeProc(self)
        (h.proc / "pressure").mkdir()
        (h.proc / "pressure" / "io").write_text("some avg10=1.50 avg60=0 avg300=0 total=123\n"
                                                "full avg10=0.25 avg60=0 avg300=0 total=45\n")
        self.assertEqual(G._pressure(h.proc), {"io_some_avg10": "1.50", "io_some_total": "123",
                                               "io_full_avg10": "0.25", "io_full_total": "45"})

    def test_memavail_and_loadavg(self):
        h = FakeProc(self)
        self.assertEqual(G._memavail_kb(h.proc), "")
        (h.proc / "meminfo").write_text("MemTotal: 99 kB\nMemAvailable: 4242 kB\n")
        (h.proc / "loadavg").write_text("1.50 2.50 3.50 2/300 999\n")
        self.assertEqual((G._memavail_kb(h.proc), G._loadavg(h.proc)), ("4242", "1.50 2.50 3.50"))

    def test_busy_threads_on_the_measurement_cpus_are_listed_and_our_own_are_marked(self):
        h = FakeProc(self)
        before = {(ROOT_PID, ROOT_PID): [1, "python3", 10, 0], (1001, 1001): [ROOT_PID, "harness", 10, 0],
                  (50, 51): [1, "srb) (worker", 9, 0], (60, 60): [1, "on_sibling", 27, 0],
                  (70, 70): [1, "elsewhere", 4, 0], (80, 80): [1, "idle", 9, 0]}
        before[(90, 90)] = [1, "moved_away", 12, 0]
        h.threads(before)
        a = G._scan(h.proc)
        after = {k: v[:3] + [v[3] + (0 if k == (80, 80) else 5)] for k, v in before.items()}
        after[(90, 90)][2] = 5
        h.threads(after)
        b = G._scan(h.proc)
        busy = G.busy_threads(a, b, set(MEASURED), 1.0, ROOT_PID)
        self.assertEqual(sorted((t["pid"], t["tid"], t["comm"], t["user"] == "own") for t in busy),
                         [(50, 51, "srb) (worker", False), (60, 60, "on_sibling", False), (90, 90, "moved_away", False),
                          (1000, 1000, "python3", True), (1001, 1001, "harness", True)])

    def test_a_thread_name_cut_in_the_middle_of_a_character_does_not_crash_the_scan(self):
        h = FakeProc(self)
        cut = "é".encode() * 7 + "é".encode()[:1]
        h.threads({(55, 55): [1, cut, 9, 0]})
        self.assertEqual(G._scan(h.proc)[(55, 55)]["comm"], "é" * 7 + "\ufffd")


class Guarded(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.recdir = Path(d.name) / "rec"

    def rows(self):
        lines = [ln.split("\t") for ln in (self.recdir / G.RECORDS_FILE).read_text().splitlines()]
        self.assertEqual(tuple(lines[0]), G.RECORDS_HEAD)
        return [dict(zip(lines[0], ln)) for ln in lines[1:]]

    def test_a_run_leaves_one_row_with_its_start_and_end_and_empty_guard_fields(self):
        out, rec = G.guarded(lambda: "result", self.recdir, "run_one", TAG, load_retry=0)
        self.assertEqual((out, rec), ("result", dict.fromkeys(G.GUARD_FIELDS, "")))
        (row,) = self.rows()
        self.assertEqual((row["what"], row["tag"], row["load_retry"], row["outcome"]), ("run_one", TAG, "0", "valid"))
        self.assertRegex(row["start_utc"], UTC)
        self.assertRegex(row["end_utc"], UTC)
        self.assertTrue(all(row[k] == "" for k in G.GUARD_FIELDS))

    def test_start_is_taken_before_the_launch_and_end_after_it(self):
        events, clock = [], iter([(2026, 12, 31, 1, 2, 3, 3, 365, 0), (2026, 12, 31, 1, 2, 9, 3, 365, 0)])
        with mock.patch.object(G.time, "gmtime", lambda *a: events.append("utc") or next(clock)):
            G.guarded(lambda: events.append("launch"), self.recdir, "run_one", TAG)
        self.assertEqual(events, ["utc", "launch", "utc"])
        (row,) = self.rows()
        self.assertEqual((row["start_utc"], row["end_utc"]), ("2026-12-31T01:02:03Z", "2026-12-31T01:02:09Z"))

    def test_the_header_is_written_once(self):
        for _ in range(3):
            G.guarded(lambda: None, self.recdir, "run_baseline", TAG)
        self.assertEqual(len(self.rows()), 3)

    def test_an_unusable_output_and_a_raising_launch_are_failed_rows(self):
        G.guarded(lambda: "bad", self.recdir, "run_one", TAG, ok=lambda out: out == "good")

        def boom():
            raise subprocess.TimeoutExpired("bh", 1)
        with self.assertRaises(subprocess.TimeoutExpired):
            G.guarded(boom, self.recdir, "run_one", TAG)
        self.assertEqual([r["outcome"] for r in self.rows()], ["failed", "failed"])

    def test_nothing_else_happens_around_the_launch(self):
        real_read = Path.read_text

        def no_proc(path, *a, **k):
            if str(path).startswith("/proc"):
                raise AssertionError(f"read {path}")
            return real_read(path, *a, **k)

        def forbidden(*a, **k):
            raise AssertionError("called")
        with mock.patch.object(G.time, "sleep", forbidden), mock.patch.object(os, "sched_setaffinity", forbidden), \
                mock.patch.object(Path, "read_text", no_proc), mock.patch.object(Path, "read_bytes", forbidden), \
                mock.patch.object(Path, "iterdir", forbidden):
            G.guarded(lambda: None, self.recdir, "run_one", TAG)
        self.assertEqual([p.name for p in self.recdir.iterdir()], [G.RECORDS_FILE])

    def test_the_returned_record_is_a_fresh_dict(self):
        _out, rec = G.guarded(lambda: None, self.recdir, "run_one", TAG)
        rec["void_reason"] = "x"
        self.assertEqual(G.EMPTY_RECORD["void_reason"], "")

    def test_nothing_of_the_old_guard_is_left(self):
        for name in ("pin_runner", "gate", "span", "record", "Guard", "load_config", "record_main", "STATUS_ENV"):
            self.assertFalse(hasattr(G, name), name)
        self.assertFalse((ROOT / "config" / "load_guard.json").exists())
        for f in RUNNER_FILES:
            text = (ROOT / f).read_text()
            for word in ("pin_runner", "os.sched_setaffinity(", "cpu_guard.gate", "cpu_guard.span", "cpu_guard.record",
                         "cpu_guard.py record"):
                self.assertNotIn(word, text, f"{f}: {word}")


def harness_metrics(_text):
    return {"first_query_us": 5.0}


class Runners(unittest.TestCase):
    """run_one / run_baseline of both runners and the cadence probes, with a fake harness: each
    returns the metrics with the empty record and leaves one guard_records.tsv row. The cadence
    probe's cache drop and the harness are one launch."""
    ARGS = SimpleNamespace(warm_cpu_ms=0, cpu=10, deliver_sleep_ms=0)
    SITES = ("run_one", "run_baseline", "ycsb run_one", "ycsb run_baseline", "cadence", "ycsb cadence")

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.recdir = Path(d.name)
        (self.recdir / "deliver.sh").write_text("")
        self.cmds = []
        for mod in (R, Y):
            p = mock.patch.multiple(mod, parse_metrics=harness_metrics, cpu_flag=lambda cpu: ["--cpu", str(cpu)],
                                    write_deliver_script=lambda *a, **k: str(self.recdir / "deliver.sh"))
            p.start()
            self.addCleanup(p.stop)

        def run(cmd, **kw):
            self.cmds.append(cmd)
            return SimpleNamespace(stderr="", stdout="", returncode=0)
        p = mock.patch.object(R.subprocess, "run", run)
        p.start()
        self.addCleanup(p.stop)

    def call(self, site):
        if "cadence" in site:
            return (CY if "ycsb" in site else C)._probe("db", "wl", "hot", self.recdir, 0, tag=TAG)
        mod = Y if "ycsb" in site else R
        if "run_one" in site:
            m = mod.run_one("db", "wl", "hot", "fadvise", self.recdir, self.ARGS, tag=TAG)
        else:
            m = mod.run_baseline("db", "wl", self.recdir, self.ARGS, tag=TAG)
        return m, (m or {}).get("guard")

    def test_each_site_returns_its_metrics_with_the_empty_record_and_one_row(self):
        for site in self.SITES:
            with self.subTest(site):
                (self.recdir / G.RECORDS_FILE).unlink(missing_ok=True)
                self.cmds.clear()
                m, rec = self.call(site)
                self.assertEqual(m["first_query_us"], 5.0)
                self.assertEqual(rec, dict.fromkeys(G.GUARD_FIELDS, ""))
                lines = (self.recdir / G.RECORDS_FILE).read_text().splitlines()
                self.assertEqual(len(lines), 2)
                row = dict(zip(lines[0].split("\t"), lines[1].split("\t")))
                self.assertEqual((row["tag"], row["outcome"]), (TAG, "valid"))
                self.assertIn(row["what"], ("run_one", "run_baseline", "cadence_probe"))
                self.assertEqual(len(self.cmds), 2 if "cadence" in site else 1)

    def test_the_cadence_probe_cache_drop_is_inside_the_recorded_launch(self):
        for mod in (C, CY):
            with self.subTest(mod.__name__):
                events = []
                real_utc = G._utc
                with mock.patch.object(G, "_utc", lambda: events.append("utc") or real_utc()), \
                        mock.patch.object(R.subprocess, "run", lambda cmd, **kw: events.append(cmd[0]) or
                                          SimpleNamespace(stderr="", stdout="", returncode=0)):
                    mod._probe("db", "wl", "hot", self.recdir, 0, tag=TAG)
                self.assertEqual(events, ["utc", R.DROP_CACHES, str(R.BH), "utc"])


class GuardRecords(unittest.TestCase):
    """Every launch of the harness leaves a row in <recdir>/guard_records.tsv, valid or failed, in
    run_one and run_baseline of both runners and in the real cmd_aging of churn and churn_ycsb.
    cpu_flag is stubbed as in Runners: churn_ycsb's write mode keeps core 2."""
    ARGS = Runners.ARGS

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.recdir = Path(d.name)
        self.launches, self.no_first_query, self.raises = 0, set(), None
        for mod in (R, Y):
            for target, value in (("write_deliver_script", self.deliver), ("parse_metrics", self.parse),
                                  ("cpu_flag", lambda cpu: ["--cpu", str(cpu)])):
                p = mock.patch.object(mod, target, value)
                p.start()
                self.addCleanup(p.stop)
            p = mock.patch.object(mod.subprocess, "run", self.harness)
            p.start()
            self.addCleanup(p.stop)
        err = contextlib.redirect_stderr(io.StringIO())
        err.__enter__()
        self.addCleanup(err.__exit__, None, None, None)

    def deliver(self, recdir, *a, **k):
        p = Path(recdir) / "deliver.sh"
        p.write_text("")
        return str(p)

    def parse(self, text):
        return {"first_query_us": None if "nofq" in text else 5.0}

    def harness(self, cmd, **kw):
        self.launches += 1
        if self.raises:
            raise self.raises
        return SimpleNamespace(stderr="nofq" if self.launches in self.no_first_query else "", stdout="", returncode=0)

    def rows(self, recdir):
        p = Path(recdir) / G.RECORDS_FILE
        if not p.exists():
            return []
        lines = [ln.split("\t") for ln in p.read_text().splitlines()]
        self.assertEqual(tuple(lines[0]), G.RECORDS_HEAD)
        self.assertTrue(all(len(ln) == len(G.RECORDS_HEAD) for ln in lines))
        return [dict(zip(lines[0], ln)) for ln in lines[1:]]

    def test_a_harness_without_a_first_query_leaves_a_failed_row(self):
        for mod in (R, Y):
            with self.subTest(mod.__name__):
                d = tempfile.mkdtemp(dir=self.recdir)
                self.no_first_query = {self.launches + 1, self.launches + 2}
                self.assertIsNone(mod.run_one("db", "wl", "hot", "fadvise", d, self.ARGS, tag="t"))
                self.assertIsNone(mod.run_baseline("db", "wl", d, self.ARGS, tag="t"))
                self.assertEqual([(r["what"], r["outcome"]) for r in self.rows(d)],
                                 [("run_one", "failed"), ("run_baseline", "failed")])

    def test_a_launch_that_raises_leaves_a_failed_row_and_the_run_is_none(self):
        self.raises = subprocess.TimeoutExpired("h", 300)
        for mod in (R, Y):
            with self.subTest(mod.__name__):
                d = tempfile.mkdtemp(dir=self.recdir)
                self.assertIsNone(mod.run_one("db", "wl", "hot", "fadvise", d, self.ARGS, tag="t"))
                (row,) = self.rows(d)
                self.assertEqual((row["outcome"], row["tag"]), ("failed", "t"))

    def test_the_raw_csv_and_guard_columns_keep_their_order(self):
        self.assertEqual(R.RAW_COLS[-len(G.GUARD_FIELDS) - 1:], ["load_retry", *G.GUARD_FIELDS])
        self.assertEqual(G.GUARD_FIELDS[-len(G.PSI_FIELDS) - 2:], (*G.PSI_FIELDS, "memavail_kb_before", "memavail_kb_after"))
        self.assertEqual(len(G.GUARD_FIELDS), 17 + 24 + 2)
        self.assertNotIn("outcome", R.RAW_COLS + Y.RAW_COLS)

    def aging(self, mod):
        """The real cmd_aging of churn / churn_ycsb, 1 checkpoint (2 probes), 2 reps. Returns
        (launches, the guard_records rows of the whole output, output dir)."""
        td = Path(tempfile.mkdtemp(dir=self.recdir))
        wl = td / "wl.txt"
        wl.write_text("x\n")
        w = sorted(R.WRITE_WORKLOADS)[0]
        args = SimpleNamespace(workload=w, db="orig", checkpoints=1, reps=2, outdir=str(td / "out"), dry_run=False, seed=1)
        hot = (td / "h2e.csv", td / "h92.csv")
        hots = lambda *a: hot if mod is CH else {k: td / f"{k}.csv" for k in  # noqa: E731
                                                 ("layers_5_static", "layers_92_static", "2d_static", "2e_K10_static", "2e_K500_static", "2f_slru_static")}
        before = self.launches
        with mock.patch.multiple(mod.R, require_bench_lock=lambda: None, write_fingerprint=lambda *a, **k: None,
                                 resolve_pointer=lambda p: wl, load_classify=lambda ly: {}), \
                mock.patch.dict(mod.R.WORKLOADS, {w: wl}), \
                mock.patch.multiple(mod, make_chunks=lambda *a, **k: [wl], apply_churn=lambda *a, **k: None,
                                    _probe_from_lines=lambda *a: None, _build_t0_hotsets=hots), \
                mock.patch.object(mod.shutil, "copy2", lambda *a: None), contextlib.redirect_stdout(io.StringIO()):
            mod.cmd_aging(args)
        rows = []
        for p in sorted((td / "out").rglob(G.RECORDS_FILE)):
            rows += self.rows(p.parent)
        return self.launches - before, rows, td / "out"

    def test_aging_leaves_one_row_per_launch_and_counts_only_reps_with_a_value(self):
        for mod in (CH, CHY):
            with self.subTest(mod.__name__):
                self.no_first_query = {self.launches + 1}
                n, rows, out = self.aging(mod)
                self.assertGreaterEqual(n, 12)
                self.assertEqual(len(rows), n)
                self.assertEqual([r["outcome"] for r in rows].count("failed"), 1)
                self.assertEqual(rows[0]["outcome"], "failed")
                self.assertEqual({r["load_retry"] for r in rows}, {"0"})
                self.assertTrue(all(re.match(UTC, r["start_utc"]) and re.match(UTC, r["end_utc"]) for r in rows))
                with open(out / "aging_evolution.csv", newline="") as f:
                    evo = list(csv.DictReader(f))
                self.assertEqual(list(evo[0]), ["workload", "layout", "checkpoint", "strategy", "first_query_us", "load_retries", "n_valid"])
                self.assertEqual((evo[0]["strategy"], evo[0]["n_valid"], evo[0]["load_retries"]), ("baseline", "1", "0"))
                self.assertEqual({r["n_valid"] for r in evo[1:]}, {"2"})



class LoadRetries(unittest.TestCase):
    """The retry plumbing, which guarded() never starts (nothing is void for load), still behaves
    as it did for a caller that returns LOAD_VOID."""

    def passes(self, outcomes):
        """outcomes: job -> list of results by attempt. Returns (calls, emitted, left)."""
        calls, emitted = [], []

        def run(job, retry):
            calls.append((job, retry))
            return outcomes[job][retry]
        left = G.run_passes(list(outcomes), run, lambda job, m, retry: emitted.append((job, m, retry)))
        return calls, emitted, left

    def test_a_job_voided_twice_then_valid_takes_three_attempts_and_is_emitted_with_retry_2(self):
        calls, emitted, left = self.passes({"a": [G.LOAD_VOID, G.LOAD_VOID, "ok"]})
        self.assertEqual((calls, emitted, left), ([("a", 0), ("a", 1), ("a", 2)], [("a", "ok", 2)], []))

    def test_a_job_voided_four_times_stops_at_four_attempts_and_is_left_void(self):
        calls, emitted, left = self.passes({"a": [G.LOAD_VOID] * 4 + ["never"]})
        self.assertEqual((len(calls), emitted, left), (4, [], ["a"]))

    def test_a_job_valid_on_the_last_allowed_attempt_counts(self):
        calls, emitted, left = self.passes({"a": [G.LOAD_VOID] * 3 + ["ok"]})
        self.assertEqual((len(calls), emitted, left), (4, [("a", "ok", 3)], []))

    def test_a_failure_that_is_not_a_load_void_is_not_retried(self):
        calls, emitted, left = self.passes({"a": [None, "never"]})
        self.assertEqual((calls, emitted, left), ([("a", 0)], [], []))

    def test_retries_run_in_later_passes_after_every_first_attempt(self):
        calls, emitted, _ = self.passes({"a": [G.LOAD_VOID, "ok"], "b": ["ok"], "c": [G.LOAD_VOID, G.LOAD_VOID, "ok"]})
        self.assertEqual(calls, [("a", 0), ("b", 0), ("c", 0), ("a", 1), ("c", 1), ("c", 2)])
        self.assertEqual([e[0] for e in emitted], ["b", "a", "c"])

    def test_load_void_is_falsy_and_distinct_from_none(self):
        self.assertFalse(G.LOAD_VOID)
        self.assertIsNot(G.LOAD_VOID, None)

    def test_inline_retry_stops_at_the_first_valid_attempt(self):
        seen = []

        def attempt(retry):
            seen.append(retry)
            return G.LOAD_VOID if retry < 2 else {"first_query_us": 1.0}
        self.assertEqual(G.retry_inline(attempt), ({"first_query_us": 1.0}, 2))
        self.assertEqual(seen, [0, 1, 2])

    def test_inline_retry_gives_up_after_three_retries(self):
        seen = []
        m, used = G.retry_inline(lambda retry: seen.append(retry) or G.LOAD_VOID)
        self.assertEqual((m, used, seen), (G.LOAD_VOID, 3, [0, 1, 2, 3]))

    def test_inline_retry_does_not_retry_a_failure(self):
        seen = []
        self.assertEqual(G.retry_inline(lambda retry: seen.append(retry)), (None, 0))
        self.assertEqual(seen, [0])

    def test_med_fq_retries_a_voided_rep_inline_and_counts_the_retries(self):
        for mod in (CH, CHY):
            with self.subTest(mod.__name__):
                calls = []

                def fn(rep, retry):
                    calls.append((rep, retry))
                    return G.LOAD_VOID if (rep == 2 and retry < 2) else {"first_query_us": float(rep * 10)}
                self.assertEqual(mod._med_fq(fn, 3), (20.0, 2, 3))
                self.assertEqual(calls, [(1, 0), (2, 0), (2, 1), (2, 2), (3, 0)])

    def test_med_fq_a_rep_void_four_times_has_no_value(self):
        for mod in (CH, CHY):
            with self.subTest(mod.__name__):
                calls = []

                def fn(rep, retry):
                    calls.append((rep, retry))
                    return G.LOAD_VOID if rep == 1 else {"first_query_us": 7.0}
                self.assertEqual(mod._med_fq(fn, 2), (7.0, 3, 1))
                self.assertEqual(len([c for c in calls if c[0] == 1]), 4)

    def test_med_fq_does_not_retry_a_failure(self):
        for mod in (CH, CHY):
            with self.subTest(mod.__name__):
                calls = []
                self.assertEqual(mod._med_fq(lambda rep, retry: calls.append(retry), 2), (None, 0, 0))
                self.assertEqual(calls, [0, 0])

    def test_med_fq_without_voids_takes_the_median_and_counts_only_reps_with_a_value(self):
        for mod in (CH, CHY):
            with self.subTest(mod.__name__):
                calls = []

                def fn(rep, retry):
                    calls.append((rep, retry))
                    return None if rep == 2 else {"first_query_us": float(rep * 10)}
                self.assertEqual(mod._med_fq(fn, 3), (20.0, 0, 2))
                self.assertEqual(calls, [(1, 0), (2, 0), (3, 0)])


class RawRow(unittest.TestCase):
    def metrics(self):
        m = {k: 1.0 for k in ("cold_pct", "delivery_pct", "first_query_us", "preproc_us", "open_us",
                              "deliver_us", "parse_us", "ranges", "avg_us", "majflt", "minflt")}
        m["guard"] = dict(G.EMPTY_RECORD)
        return m

    def test_the_raw_csv_row_carries_the_empty_record_columns(self):
        for mod in (R, Y):
            with self.subTest(mod.__name__):
                row = mod.raw_row(self.metrics(), "A", "orig", "2f_slru", "async", 2, "0", 128, 10)
                self.assertEqual(sorted(row), sorted(mod.RAW_COLS))
                out = io.StringIO()
                w = csv.DictWriter(out, fieldnames=mod.RAW_COLS)
                w.writeheader()
                w.writerow(row)
                (back,) = csv.DictReader(io.StringIO(out.getvalue()))
                self.assertTrue(all(back[k] == "" for k in G.GUARD_FIELDS))
                self.assertEqual((back["workload"], back["arm"], back["rep"]), ("A", "async", "2"))

    def test_the_baseline_row_has_zero_preprocessing(self):
        row = R.raw_row(self.metrics(), "A", "orig", "baseline", "baseline", 1, "1", 128, 10, preproc_override=0.0)
        self.assertEqual((float(row["preproc_us"]), float(row["open_us"]), float(row["e2e_us"])), (0.0, 0.0, 1.0))


class CadenceCsv(unittest.TestCase):
    def test_rows_carry_the_record_columns(self):
        for mod in (C, CY):
            with self.subTest(mod.__name__):
                d = tempfile.TemporaryDirectory()
                self.addCleanup(d.cleanup)
                Rm = mod.R
                guard = dict(G.EMPTY_RECORD)
                probes = iter([({"first_query_us": 7.0, "delivery_pct": 50.0}, guard),
                               ({"first_query_us": 9.0, "delivery_pct": None}, guard)])
                args = SimpleNamespace(workload=next(iter(Rm.WORKLOADS)), db=next(iter(Rm.DBS)), cadences="never",
                                       rounds=2, gap=0, outdir=d.name, dry_run=False)
                with mock.patch.multiple(Rm, require_bench_lock=lambda: None, write_fingerprint=lambda *a, **k: None,
                                         load_classify=lambda ly: {}, select_pages=lambda *a: set(),
                                         build_hotset=lambda *a, **k: 0, resolve_pointer=lambda p: p), \
                        mock.patch.object(mod, "_probe", lambda *a, **k: next(probes)), \
                        mock.patch("builtins.print"):
                    mod.cmd_cadence(args)
                rows = list(csv.DictReader(open(Path(d.name) / "cadence_results.csv")))
                self.assertEqual([(r["round"], r["first_q_us"]) for r in rows], [("0", "7.00"), ("1", "9.00")])
                self.assertEqual([k for k in rows[0] if k in G.GUARD_FIELDS], list(G.GUARD_FIELDS))
                self.assertTrue(all(r[k] == "" for r in rows for k in G.GUARD_FIELDS))


class WarmerStop(unittest.TestCase):
    def stop(self, mod, wait_raises=False):
        proc = mock.Mock(pid=4242)
        proc.wait.side_effect = [subprocess.TimeoutExpired("sh", 10), 0] if wait_raises else [0]
        with mock.patch.object(os, "getpgid", lambda pid: pid + 1), mock.patch.object(os, "killpg") as kp:
            mod._stop_warmer(proc)
        return proc, kp

    def test_the_killed_warmer_is_waited_for_outside_the_span(self):
        for mod in (C, CY):
            with self.subTest(mod.__name__):
                proc, kp = self.stop(mod)
                kp.assert_called_once_with(4243, signal.SIGTERM)
                self.assertEqual(proc.wait.call_count, 1)

    def test_a_warmer_that_ignores_sigterm_is_killed_and_waited_for(self):
        for mod in (C, CY):
            with self.subTest(mod.__name__):
                proc, kp = self.stop(mod, wait_raises=True)
                self.assertEqual([c.args[1] for c in kp.call_args_list], [signal.SIGTERM, signal.SIGKILL])
                self.assertEqual(proc.wait.call_count, 2)

    def test_cmd_cadence_stops_every_cadence_warmer_after_its_probes(self):
        for mod in (C, CY):
            with self.subTest(mod.__name__):
                d = tempfile.TemporaryDirectory()
                self.addCleanup(d.cleanup)
                Rm = mod.R
                events = []
                args = SimpleNamespace(workload=next(iter(Rm.WORKLOADS)), db=next(iter(Rm.DBS)), cadences="1,never,2",
                                       rounds=1, gap=0, outdir=d.name, dry_run=False)
                with mock.patch.multiple(Rm, require_bench_lock=lambda: None, write_fingerprint=lambda *a, **k: None,
                                         load_classify=lambda ly: {}, select_pages=lambda *a: set(),
                                         build_hotset=lambda *a, **k: 0, resolve_pointer=lambda p: p), \
                        mock.patch.object(mod, "_start_bg_warmer", lambda db, hs, cad: events.append(("start", cad)) or cad), \
                        mock.patch.object(mod, "_stop_warmer", lambda proc: events.append(("stop", proc))), \
                        mock.patch.object(mod, "_probe", lambda *a, **k: events.append(("probe",)) or (None, {})), \
                        mock.patch.object(mod.time, "sleep", lambda s: None), \
                        mock.patch("builtins.print"):
                    mod.cmd_cadence(args)
                self.assertEqual(events, [("start", "1"), ("probe",), ("stop", "1"), ("probe",),
                                          ("start", "2"), ("probe",), ("stop", "2")])


class LoadVoidRule(unittest.TestCase):
    def test_a_load_void_is_a_clean_harness_exit_and_only_load_reasons(self):
        for rc, reasons, want in ((0, ["load_before"], True), (0, ["load_during"], True),
                                  (0, ["load_before", "load_during"], True),
                                  (0, [], False), (0, ["cold"], False), (0, ["cold", "load_during"], False),
                                  (0, ["load_during", "hints"], False), (3, ["load_during"], False),
                                  (3, ["rc", "load_during"], False)):
            with self.subTest(rc=rc, reasons=reasons):
                self.assertIs(G.is_load_void(rc, reasons), want)


class R1NoGuard(unittest.TestCase):
    """scripts/run_r1.sh in a sandbox repo with a stub harness: the argv is what it was before the
    guard (BASE's script), the harness runs with no cpu_guard around it, and index.tsv has each
    run's start_utc and end_utc. The real script, harness and bench lock are never touched; the
    sandbox has its own lock file."""
    BASE = "8639d3d"
    PLAN_CUT = 'PLAN=("${PLAN[@]:0:3}" "${PLAN[@]:540:2}")\n'

    def sandbox(self, script_text):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(d)])
        (d / "scripts").mkdir()
        for f in ("bench_lock_held.py", "bench_lock.sh"):
            (d / "scripts" / f).write_text((ROOT / "scripts" / f).read_text())
        bh_dir = d / "pipeline/engine/benchmark_harness"
        bh_dir.mkdir(parents=True)
        bh = bh_dir / "benchmark_harness"
        bh.write_text('#!/bin/sh\nprintf \'%s\\n\' "$@" | paste -sd" " >> "$STUB_ARGV"\nsleep 1.1\n')
        bh.chmod(0o755)
        (d / "pipeline/preparation/layout_rewriter/runs").mkdir(parents=True)
        (d / "pipeline/preparation/layout_rewriter/runs/test.db").write_text("db")
        (d / "workloads").mkdir()
        for w in "abc":
            for s in range(1, 11):
                (d / "workloads" / f"workload_{w}_{s}.txt").write_text("w")
        (d / "prereg/design").mkdir(parents=True)
        for f in ("prereg/R1a.md", "prereg/R1b.md", "prereg/design/R1a_probe_predictions.csv"):
            (d / f).write_text("x")
        bin_ = d / "bin"
        bin_.mkdir()
        (bin_ / "gcc").write_text('#!/bin/sh\nwhile [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done\n'
                                  f'cp {bh} "$out"\n')
        (bin_ / "systemd-run").write_text('#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done; shift; exec "$@"\n')
        drop = d / "drop-caches"
        drop.write_text("#!/bin/sh\n")
        drop.chmod(0o4755)
        for f in bin_.iterdir():
            f.chmod(0o755)
        text = script_text.replace("DROP=/usr/local/sbin/drop-caches", f"DROP={drop}")
        text = text.replace('SHM="/dev/shm/r1-$(id -u)"', f'SHM="{d}/shm"')
        text = text.replace("n_r1a=$(printf", self.PLAN_CUT + "n_r1a=$(printf", 1)
        (d / "scripts" / "run_r1.sh").write_text(text)
        (d / "scratch").mkdir()
        for name, size in (("stream.bin", 2147483648), ("hot.bin", 134217728)):
            with open(d / "scratch" / name, "wb") as f:
                f.truncate(size)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
        for c in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
            subprocess.run(git + c, cwd=d, check=True, capture_output=True)
        return d

    def run_script(self, script_text, harness=None):
        d = self.sandbox(script_text)
        if harness:
            (d / "pipeline/engine/benchmark_harness/benchmark_harness").write_text(harness)
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "y"], cwd=d, check=True, capture_output=True)
        argv = d / "argv.txt"
        lock = d / "lock"
        fd = os.open(lock, os.O_CREAT | os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
        env = dict(os.environ, STUB_ARGV=str(argv), BENCH_LOCK_FILE=str(lock), R1_SCRATCH=str(d / "scratch"),
                   PATH=f"{d / 'bin'}:{os.environ['PATH']}")
        r = subprocess.run(["taskset", "-c", "8-15", "bash", str(d / "scripts/run_r1.sh")], cwd=d, env=env,
                           capture_output=True, text=True, pass_fds=(fd,), preexec_fn=lambda: os.dup2(fd, 9))
        os.close(fd)
        return d, r, argv.read_text().splitlines() if argv.exists() else []

    def base_script(self):
        r = subprocess.run(["git", "show", f"{self.BASE}:scripts/run_r1.sh"], cwd=ROOT, capture_output=True, text=True)
        if r.returncode:
            self.skipTest(f"{self.BASE} is not in this repository")
        return r.stdout

    def test_the_harness_argv_is_unchanged_and_runs_with_no_guard(self):
        self.assertEqual(subprocess.run(["bash", "-n", str(ROOT / "scripts/run_r1.sh")]).returncode, 0)
        self.assertNotIn("cpu_guard", (ROOT / "scripts/run_r1.sh").read_text().split("\n# ----", 1)[-1])
        d0, r0, before = self.run_script(self.base_script())
        self.assertEqual(r0.returncode, 0, r0.stderr)
        d, r1, after = self.run_script((ROOT / "scripts/run_r1.sh").read_text())
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(len(after), 5)
        norm = lambda lines, sb: [re.sub(r"results/[^/ ]+/", "results/OUT/", x.replace(str(sb), "SB")) for x in lines]  # noqa: E731
        self.assertEqual(norm(after, d), norm(before, d0))
        out = next(d.glob("results/*-*-*"))
        self.assertEqual(list(out.glob("R1*/*/attempt-*/guard_records.tsv")), [])
        rows = [ln.split("\t") for ln in (out / "index.tsv").read_text().splitlines()]
        self.assertEqual(rows[0], ["id", "attempt", "rc", "start_utc", "end_utc"])
        self.assertEqual(len(rows), 6)
        for row in rows[1:]:
            self.assertEqual(row[2], "0")
            self.assertRegex(row[3], UTC)
            self.assertRegex(row[4], UTC)
            self.assertLess(row[3], row[4])
        self.assertIn("all rc=0", (out / "DONE").read_text())

    def test_a_failing_harness_still_fails_the_run(self):
        d, r, _ = self.run_script((ROOT / "scripts/run_r1.sh").read_text(), harness="#!/bin/sh\nexit 3\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("rc=3", r.stdout)
        out = next(d.glob("results/*"))
        self.assertEqual((out / "index.tsv").read_text().count("\t3\t"), 5)
        self.assertFalse((out / "DONE").exists())


class RealHost(unittest.TestCase):
    def test_the_scan_and_the_measurement_cpus_on_the_real_host(self):
        self.assertEqual(len(G.measurement_cpus()), 16)
        self.assertIn(os.getpid(), {pid for pid, _tid in G._scan(G.PROC)})

    def test_fingerprint_carries_loadavg(self):
        self.assertRegex(R.system_fingerprint(10)["loadavg"], r"^\d+\.\d+ \d+\.\d+ \d+\.\d+$")


if __name__ == "__main__":
    unittest.main()
