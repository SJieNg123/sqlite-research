"""scripts/cpu_guard.py on a fake host, and the guard in every runner that launches a measurement.

The fake host is a temporary directory with /proc/stat, /proc/schedstat, /proc/loadavg, thread
stat files, a sysfs topology tree and a bench_lock.sh, plus an injected clock and getrusage. Its
sleep() advances all of them by the rates the test set, so the code under test reads real files.
The runners are driven with subprocess.run replaced by a fake harness that advances the fake host.
Not reached: the tag strings that cmd_run, cmd_churn and cmd_aging build (those commands need the
databases).
Run: python3 -m unittest tests.test_cpu_guard
"""
import argparse
import contextlib
import csv
import dataclasses
import fcntl
import io
import json
import math
import os
import pwd
import re
import resource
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
TCK = G.CLK_TCK
ROOT_PID = 1000
MEASURED = tuple(range(8, 16)) + tuple(range(24, 32))
RECORD = G.Config(0.1, 5, 600, None)
# The gate limits equal the span limits at the 0.1 s window (2 = 1 + 10 x 0.1, 21 = 20 + 10 x 0.1).
ENFORCE = G.Config(0.1, 5, 600, {"rq": G.Limits(2.0, 1.0, 10.0), "stat": G.Limits(21.0, 20.0, 10.0)})
TAG = "A/orig/2f_slru/async/rep2"


def thread_stat(tid, comm, ppid, cpu, ticks):
    f = ["0"] * 50
    f[0] = "S"
    f[1] = str(ppid)
    f[11] = str(ticks)
    f[36] = str(cpu)
    comm = comm if isinstance(comm, bytes) else comm.encode()
    return f"{tid} (".encode() + comm + b") " + " ".join(f).encode()


class FakeHost:
    """32 CPUs, CPU n and n+16 are siblings. Rates are CPU-seconds per second of sleep():
    rq[cpu] and stat[cpu] feed /proc/schedstat field 7 and /proc/stat user ticks, iowait[cpu] the
    iowait ticks, nice/irq/softirq/steal/guest the other /proc/stat columns (guest is also in user
    on a real kernel, so a test that sets it sets stat too), own = (self utime, self stime, children utime, children stime) feeds getrusage.
    threads: (pid, tid) -> [ppid, comm, cpu, ticks]; thread_rate: (pid, tid) -> ticks per sleep."""

    def __init__(self, test, siblings=lambda n: (n % 16, n % 16 + 16)):
        d = tempfile.TemporaryDirectory()
        test.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.proc, self.sysfs, self.lock = self.root / "proc", self.root / "sys", self.root / "bench_lock.sh"
        self.proc.mkdir()
        self.lock.write_text("#!/bin/sh\nWAIT=0\nCPUS=8-15\nexec taskset -c \"$CPUS\" \"$@\"\n")
        for n in range(32):
            (self.sysfs / f"cpu{n}" / "topology").mkdir(parents=True)
            (self.sysfs / f"cpu{n}" / "topology" / "thread_siblings_list").write_text(
                ",".join(map(str, siblings(n))) + "\n")
        self.now_ns = 10**12
        self.rq_ns = {n: 10**9 for n in range(32)}
        self.ticks = {n: [100, 0, 100, 800, 0, 0, 0, 0, 0, 0] for n in range(32)}
        self.rusage = [0.0, 0.0, 0.0, 0.0]
        self.rq, self.stat, self.iowait, self.own = {}, {}, {}, (0, 0, 0, 0)
        self.nice, self.irq, self.softirq, self.steal, self.guest = {}, {}, {}, {}, {}
        self.threads, self.thread_rate = {}, {}
        self.loadavg, self.loadavgs = "1.50 2.50 3.50", []
        self.version = 17
        self.psi = self.memavail = None   # {resource: {"some"|"full": (avg10, total)}} and kB; None = no file
        self.sleeps, self.settles = [], 0
        self.on_sleep = None
        self.write()

    def write(self):
        if self.psi is not None:
            (self.proc / "pressure").mkdir(exist_ok=True)
            for r, kinds in self.psi.items():
                (self.proc / "pressure" / r).write_text("".join(
                    f"{k} avg10={a} avg60=0.00 avg300=0.00 total={t}\n" for k, (a, t) in kinds.items()))
        if self.memavail is not None:
            (self.proc / "meminfo").write_text(f"MemTotal: 99 kB\nMemAvailable: {self.memavail} kB\nBuffers: 1 kB\n")
        (self.proc / "loadavg").write_text(self.loadavg + " 2/300 999\n")
        (self.proc / "stat").write_text(
            "cpu 0 0 0 0 0 0 0 0 0 0\n"
            + "".join(f"cpu{n} " + " ".join(str(round(x)) for x in v) + "\n" for n, v in self.ticks.items())
            + "intr 0\n")
        (self.proc / "schedstat").write_text(
            f"version {self.version}\ntimestamp 1\n"
            + "".join(f"cpu{n} 1 2 3 4 5 6 {round(v)} 8 9\ndomain0 ff 1 2\n" for n, v in self.rq_ns.items()))
        for (pid, tid), (ppid, comm, cpu, ticks) in self.threads.items():
            d = self.proc / str(pid) / "task" / str(tid)
            d.mkdir(parents=True, exist_ok=True)
            (d / "stat").write_bytes(thread_stat(tid, comm, ppid, cpu, ticks))

    def sleep(self, s):
        if s == G.SETTLE_S:
            self.settles += 1
            return
        self.sleeps.append(s)
        self.now_ns += round(s * 1e9)
        for n in range(32):
            busy, io = self.stat.get(n, 0), self.iowait.get(n, 0)
            others = {1: self.nice, 5: self.irq, 6: self.softirq, 7: self.steal}
            extra = sum(d.get(n, 0) for d in others.values())
            self.ticks[n][0] += s * TCK * busy
            self.ticks[n][4] += s * TCK * io
            for col, d in others.items():
                self.ticks[n][col] += s * TCK * d.get(n, 0)
            self.ticks[n][8] += s * TCK * self.guest.get(n, 0)
            self.ticks[n][3] += s * TCK * (1 - busy - io - extra)
            self.rq_ns[n] += s * 1e9 * self.rq.get(n, 0)
        for i, rate in enumerate(self.own):
            self.rusage[i] += s * rate
        for key, dt in self.thread_rate.items():
            self.threads[key][3] += dt
        if self.loadavgs:
            self.loadavg = self.loadavgs.pop(0)
        if self.on_sleep:
            self.on_sleep(self, s)
        self.write()

    def getrusage(self, who):
        i = {resource.RUSAGE_SELF: 0, resource.RUSAGE_CHILDREN: 2}[who]
        return SimpleNamespace(ru_utime=self.rusage[i], ru_stime=self.rusage[i + 1])

    def guard(self, cfg=ENFORCE, affinity=lambda pid: set(range(8, 16))):
        return G.Guard(cfg, proc=self.proc, sysfs=self.sysfs, lock_sh=self.lock, sleep=self.sleep,
                       clock_ns=lambda: self.now_ns, getrusage=self.getrusage, root_pid=ROOT_PID,
                       affinity=affinity)

    def window(self, cfg=ENFORCE):
        g = self.guard(cfg)
        s0 = g.sample()
        self.sleep(1.0)
        return G.residual(s0, g.sample())


class Cpus(unittest.TestCase):
    def test_measurement_cpus_are_the_mask_and_its_siblings_from_the_topology(self):
        h = FakeHost(self)
        self.assertEqual(G.measurement_cpus(h.lock, h.sysfs), MEASURED)
        h2 = FakeHost(self, siblings=lambda n: (n - n % 2, n - n % 2 + 1))
        self.assertEqual(G.measurement_cpus(h2.lock, h2.sysfs), tuple(range(8, 16)))
        h3 = FakeHost(self, siblings=lambda n: (n % 4, n % 4 + 4, n % 4 + 8, n % 4 + 12))
        self.assertEqual(G.measurement_cpus(h3.lock, h3.sysfs), tuple(range(0, 16)))

    def test_the_mask_is_read_from_the_cpus_line(self):
        h = FakeHost(self)
        h.lock.write_text("CPUS=2-3,6\n")
        self.assertEqual(G.measurement_cpus(h.lock, h.sysfs), (2, 3, 6, 18, 19, 22))

    def test_the_real_bench_lock_sh_has_a_cpus_line(self):
        h = FakeHost(self)
        self.assertEqual(G.measurement_cpus(sysfs=h.sysfs), MEASURED)


class Residuals(unittest.TestCase):
    def test_own_time_of_self_and_children_utime_and_stime_is_subtracted(self):
        h = FakeHost(self)
        h.rq, h.stat = {9: 0.5}, {9: 0.6}
        h.own = (0.1, 0.05, 0.2, 0.05)
        r = h.window()
        self.assertAlmostEqual(r.rq_ms, 500 - 400)
        self.assertAlmostEqual(r.stat_ms, 600 - 400)
        self.assertAlmostEqual(r.T_s, 1.0)

    def test_a_burst_of_short_processes_shows_only_in_rq(self):
        h = FakeHost(self)
        h.rq = {12: 0.3}
        r = h.window()
        self.assertEqual((round(r.rq_ms, 6), r.stat_ms), (300.0, 0.0))
        g = h.guard().gate()
        self.assertFalse(g.clear)

    def test_a_task_that_never_leaves_the_cpu_shows_only_in_stat(self):
        h = FakeHost(self)
        h.stat = {12: 1.0}
        r = h.window()
        self.assertEqual((r.rq_ms, round(r.stat_ms, 6)), (0.0, 1000.0))
        self.assertFalse(h.guard().gate().clear)

    def test_load_on_a_sibling_counts_and_load_elsewhere_does_not(self):
        h = FakeHost(self)
        h.rq, h.stat = {3: 1.0, 16: 1.0}, {3: 1.0, 23: 1.0}
        r = h.window()
        self.assertEqual((r.rq_ms, r.stat_ms), (0.0, 0.0))
        h.rq, h.stat = {24: 0.25}, {31: 0.5}
        r = h.window()
        self.assertEqual((round(r.rq_ms, 6), round(r.stat_ms, 6)), (250.0, 500.0))

    def test_iowait_is_not_busy(self):
        h = FakeHost(self)
        h.iowait = {9: 1.0}
        g = h.guard()
        s0 = g.sample()
        h.sleep(1.0)
        s1 = g.sample()
        self.assertEqual(G.residual(s0, s1).stat_ms, 0.0)
        self.assertEqual(G.util(s0, s1), (0.0, 0.0))

    def test_a_negative_residual_is_kept(self):
        h = FakeHost(self)
        h.own = (0.005, 0, 0, 0)
        r = h.window()
        self.assertAlmostEqual(r.rq_ms, -5.0)
        self.assertAlmostEqual(r.stat_ms, -5.0)
        gd = h.guard()
        rec = gd.record(gd.gate(), None)
        self.assertEqual((rec["res_before_rq_ms"], rec["res_before_stat_ms"]), ("-0.500", "-0.500"))

    def test_nice_irq_softirq_and_steal_are_busy(self):
        for col in ("nice", "irq", "softirq", "steal"):
            with self.subTest(col):
                h = FakeHost(self)
                getattr(h, col)[9] = 0.5
                g = h.guard()
                s0 = g.sample()
                h.sleep(1.0)
                s1 = g.sample()
                self.assertEqual(round(G.residual(s0, s1).stat_ms, 6), 500.0)
                self.assertEqual(G.util(s0, s1), (round(0.5 / 16, 3), 0.5))

    def test_guest_time_is_not_counted_twice(self):
        h = FakeHost(self)
        h.stat, h.guest = {9: 0.5}, {9: 0.5}
        self.assertEqual(round(h.window().stat_ms, 6), 500.0)

    def test_util_is_mean_and_max_over_the_measurement_cpus(self):
        h = FakeHost(self)
        h.stat = {8: 1.0, 25: 0.5, 3: 1.0}
        g = h.guard()
        s0 = g.sample()
        h.sleep(1.0)
        self.assertEqual(G.util(s0, g.sample()), (round(1.5 / 16, 3), 1.0))

    def test_schedstat_version_outside_15_to_17_is_refused(self):
        h = FakeHost(self)
        h.version = 14
        h.write()
        with self.assertRaisesRegex(RuntimeError, "version 14"):
            h.guard().sample()

    def test_a_missing_cpu_line_is_refused(self):
        h = FakeHost(self)
        del h.rq_ns[30]
        h.write()
        with self.assertRaisesRegex(RuntimeError, r"\[30\]"):
            h.guard().sample()


class Limits(unittest.TestCase):
    def test_a_span_limit_is_a_span_plus_b_times_t(self):
        self.assertFalse(ENFORCE.span_over(G.Residual(31.0, 50.0, 3.0)))
        self.assertTrue(ENFORCE.span_over(G.Residual(31.1, 0.0, 3.0)))
        self.assertTrue(ENFORCE.span_over(G.Residual(0.0, 50.1, 3.0)))
        self.assertFalse(ENFORCE.span_over(G.Residual(25.0, 25.0, 3.0)))
        self.assertTrue(ENFORCE.span_over(G.Residual(25.0, 25.0, 0.1)))

    def test_a_gate_limit_is_a_gate_whatever_the_window_length(self):
        self.assertFalse(ENFORCE.gate_over(G.Residual(2.0, 21.0, 0.1)))
        self.assertTrue(ENFORCE.gate_over(G.Residual(2.1, 0.0, 0.1)))
        self.assertTrue(ENFORCE.gate_over(G.Residual(0.0, 21.1, 0.1)))
        self.assertTrue(ENFORCE.gate_over(G.Residual(2.1, 0.0, 3.0)), "b does not apply to a gate window")

    def test_gate_and_span_use_their_own_a(self):
        cfg = G.Config(0.1, 5, 600, {"rq": G.Limits(5.0, 50.0, 0.0), "stat": G.Limits(500.0, 500.0, 0.0)})
        r = G.Residual(10.0, 0.0, 0.1)
        self.assertEqual((cfg.gate_over(r), cfg.span_over(r)), (True, False))
        cfg = G.Config(0.1, 5, 600, {"rq": G.Limits(50.0, 5.0, 0.0), "stat": G.Limits(500.0, 500.0, 0.0)})
        self.assertEqual((cfg.gate_over(r), cfg.span_over(r)), (False, True))
        cfg = G.Config(0.1, 5, 600, {"rq": G.Limits(500.0, 500.0, 0.0), "stat": G.Limits(5.0, 50.0, 0.0)})
        r = G.Residual(0.0, 10.0, 0.1)
        self.assertEqual((cfg.gate_over(r), cfg.span_over(r)), (True, False), "stat has its own a too")

    def test_each_measure_has_its_own_b(self):
        cfg = G.Config(0.1, 5, 600, {"rq": G.Limits(0.0, 1.0, 0.0), "stat": G.Limits(0.0, 1.0, 100.0)})
        self.assertFalse(cfg.span_over(G.Residual(0.5, 50.0, 1.0)), "stat: 50 <= 1 + 100 x 1")
        self.assertTrue(cfg.span_over(G.Residual(5.0, 0.0, 1.0)), "rq: 5 > 1 + 0 x 1")

    def test_record_mode_has_no_limit(self):
        self.assertFalse(RECORD.gate_over(G.Residual(1e9, 1e9, 0.1)))
        self.assertFalse(RECORD.span_over(G.Residual(1e9, 1e9, 0.1)))
        self.assertEqual((RECORD.mode, ENFORCE.mode), ("record", "enforce"))


class ShippedConfig(unittest.TestCase):
    def test_the_registered_file_parses_and_null_thresholds_mean_record(self):
        cfg = G.load_config()
        self.assertEqual((cfg.window_s, cfg.poll_s, cfg.max_wait_s, cfg.thresholds), (0.1, 5, math.inf, None))
        self.assertEqual(cfg.mode, "record")

    def test_thresholds_parse_per_measure(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = Path(d.name) / "c.json"
        p.write_text(json.dumps({"window_s": 0.2, "poll_s": 1, "max_wait_s": 30, "thresholds": {
            "rq": {"a_gate_ms": 1, "a_span_ms": 5, "b_ms_per_s": 2}, "stat": {"a_gate_ms": 3, "a_span_ms": 6, "b_ms_per_s": 4}}}))
        cfg = G.load_config(p)
        self.assertEqual(cfg, G.Config(0.2, 1, 30, {"rq": G.Limits(1.0, 5.0, 2.0), "stat": G.Limits(3.0, 6.0, 4.0)}))
        self.assertEqual(cfg.mode, "enforce")

    def test_any_other_shape_of_thresholds_is_refused(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = Path(d.name) / "c.json"
        good = {"a_gate_ms": 1, "a_span_ms": 5, "b_ms_per_s": 2}
        for th in ({"rq": {"a_ms": 1, "b_ms_per_s": 2}, "stat": {"a_ms": 3, "b_ms_per_s": 4}},     # the earlier format
                   {"rq": good, "stat": {"a_gate_ms": 1, "a_span_ms": 5}},                          # a key missing
                   {"rq": good, "stat": dict(good, a_ms=1)},                                       # a key too many
                   {"rq": good},                                                                   # a measure missing
                   {"rq": good, "stat": good, "pressure": good},                                   # a measure too many
                   [good, good]):
            p.write_text(json.dumps({"window_s": 0.1, "poll_s": 5, "max_wait_s": 600, "thresholds": th}))
            with self.assertRaisesRegex(SystemExit, "LG1 shape"):
                G.load_config(p)

    def write(self, text):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = Path(d.name) / "c.json"
        p.write_text(text)
        return p

    def test_a_value_that_is_not_a_finite_number_at_least_0_is_refused(self):
        for v in ("NaN", "Infinity", "-Infinity", "1e999", '"5"', '"nan"', "true", "false", "null", "-1", "[1]"):
            p = self.write('{"window_s": 0.1, "poll_s": 5, "max_wait_s": 600, "thresholds": {'
                           '"rq": {"a_gate_ms": 1, "a_span_ms": 1, "b_ms_per_s": 1}, '
                           f'"stat": {{"a_gate_ms": 1, "a_span_ms": {v}, "b_ms_per_s": 1}}}}}}')
            with self.assertRaisesRegex(SystemExit, "LG1 shape", msg=v):
                G.load_config(p)

    def test_zero_and_integers_are_limits(self):
        p = self.write('{"window_s": 0.1, "poll_s": 5, "max_wait_s": 600, "thresholds": {'
                       '"rq": {"a_gate_ms": 0, "a_span_ms": 4, "b_ms_per_s": 0}, "stat": {"a_gate_ms": 10, "a_span_ms": 10.5, "b_ms_per_s": 2}}}')
        self.assertEqual(G.load_config(p).thresholds, {"rq": G.Limits(0.0, 4.0, 0.0), "stat": G.Limits(10.0, 10.5, 2.0)})

    def test_a_fault_in_rq_alone_is_refused(self):
        good = '{"a_gate_ms": 1, "a_span_ms": 1, "b_ms_per_s": 1}'
        for rq in ('{"a_gate_ms": 1, "a_span_ms": 1, "b_ms_per_s": 1, "a_ms": 1}', '{"a_gate_ms": 1, "a_span_ms": 1}',
                   '{"a_gate_ms": NaN, "a_span_ms": 1, "b_ms_per_s": 1}'):
            p = self.write(f'{{"window_s": 0.1, "poll_s": 5, "max_wait_s": 600, "thresholds": {{"rq": {rq}, "stat": {good}}}}}')
            with self.assertRaisesRegex(SystemExit, "LG1 shape", msg=rq):
                G.load_config(p)

    def test_a_key_twice_or_no_thresholds_is_refused(self):
        p = self.write('{"window_s": 0.1, "poll_s": 5, "max_wait_s": 600, "thresholds": {'
                       '"rq": {"a_gate_ms": 1, "a_span_ms": 1, "b_ms_per_s": 1}, "stat": {"a_gate_ms": 1, "a_span_ms": 1, "b_ms_per_s": 1}}, '
                       '"thresholds": null}')
        with self.assertRaisesRegex(SystemExit, "twice"):
            G.load_config(p)
        p = self.write('{"window_s": 0.1, "poll_s": 5, "max_wait_s": 600, "thresholds": {'
                       '"rq": {"a_gate_ms": 1, "a_gate_ms": 9, "a_span_ms": 1, "b_ms_per_s": 1}, "stat": {"a_gate_ms": 1, "a_span_ms": 1, "b_ms_per_s": 1}}}')
        with self.assertRaisesRegex(SystemExit, "twice"):
            G.load_config(p)
        with self.assertRaisesRegex(SystemExit, "no \"thresholds\""):
            G.load_config(self.write('{"window_s": 0.1, "poll_s": 5, "max_wait_s": 600}'))

    def test_the_default_guard_uses_the_registered_file(self):
        self.assertEqual(G.Guard(sleep=None).cfg, G.load_config())

    def test_the_registered_file_waits_until_the_gate_clears_however_long(self):
        h = FakeHost(self)
        h.rq = {9: 1.0}

        def on_sleep(host, s):
            if host.sleeps.count(5) == 1000:   # 5,100 s, far past the 600 s the file said before LG1-amend2
                host.rq = {}
        h.on_sleep = on_sleep
        g = h.guard(dataclasses.replace(G.load_config(), thresholds=ENFORCE.thresholds)).gate()
        self.assertTrue(g.clear)
        self.assertEqual(set(h.sleeps), {0.1, 5})
        self.assertEqual(h.sleeps.count(5), 1000)
        self.assertEqual(g.waited_s, 5100.0)
        self.assertEqual(h.guard().record(g)["void_reason"], "")

    def waiting(self, polls_until_clear=None, max_wait=None, comm="busy", interrupt_at=None):
        """A gate in enforce mode over a load on CPU 9 (rq 100 ms, stat 30 ms per window, and one
        thread named comm); it clears after polls_until_clear polls. -> (gate or None, lines, stderr)."""
        h = FakeHost(self)
        h.rq, h.stat = {9: 1.0}, {9: 0.3}
        h.threads[(4242, 4242)] = [1, comm, 9, 0]
        h.thread_rate[(4242, 4242)] = 10
        h.write()

        def on_sleep(host, s):
            n = host.sleeps.count(5)
            if n == interrupt_at:
                raise KeyboardInterrupt
            if n == polls_until_clear:
                host.rq, host.stat = {}, {}
        h.on_sleep = on_sleep
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path = Path(d.name) / "log.tsv"
        cfg = dataclasses.replace(G.load_config(), thresholds=ENFORCE.thresholds,
                                  **({"max_wait_s": max_wait} if max_wait else {}))
        guard = h.guard(cfg)
        guard.status_path = str(path)
        err, g = io.StringIO(), None
        with contextlib.redirect_stderr(err):
            try:
                g = guard.gate()
            except KeyboardInterrupt:
                pass
        lines = [l.split("\t") for l in path.read_text().splitlines()] if path.exists() else []
        return g, lines, err.getvalue()

    def test_a_long_wait_says_so_at_its_start_every_five_minutes_and_at_its_end(self):
        g, lines, err = self.waiting(polls_until_clear=150)      # 150 polls of 5.1 s: 765 s
        self.assertTrue(g.clear)
        self.assertEqual([l[1] for l in lines], ["gate waiting"] * 3 + ["gate clear"])
        waited = [int(l[3].split("=")[1]) for l in lines]
        self.assertEqual(waited[0], 0)
        self.assertTrue(300 <= waited[1] < 306 and 600 <= waited[2] < 606 and waited[3] == 765, waited)
        self.assertEqual(len({l[2] for l in lines}), 1, "every line names the same start")
        first = lines[0]
        self.assertTrue(first[2].startswith("since=20"), first)
        self.assertEqual(first[4:6], ["rq_ms=100.0", "stat_ms=30.0"])
        self.assertEqual(first[7], f"pid={os.getpid()}")
        self.assertRegex(first[8], r"^threads=4242/4242:other user:busy:[0-9.]+:9$")
        self.assertEqual(err.count("gate waiting"), 3, "the same lines go to stderr")

    def test_a_status_line_names_no_user_and_stays_one_line(self):
        _g, lines, _err = self.waiting(polls_until_clear=2, comm="x\n2026\tdone;a:b")
        self.assertEqual([l[1] for l in lines], ["gate waiting", "gate clear"])
        self.assertTrue(all(len(l) == 9 for l in lines), lines)
        self.assertRegex(lines[0][8], r"^threads=4242/4242:other user:x 2026 done a b:")
        self.assertNotIn(pwd.getpwuid(os.getuid()).pw_name, "".join(map("".join, lines)))

    def test_a_status_line_lists_the_five_busiest_threads_first(self):
        h = FakeHost(self)
        h.rq = {9: 1.0}
        for k, rate in enumerate((3, 7, 1, 6, 2, 5, 4)):
            h.threads[(5000 + k, 5000 + k)] = [1, f"r{rate}", 9, 0]
            h.thread_rate[(5000 + k, 5000 + k)] = rate
        h.write()

        def on_sleep(host, s):
            if host.sleeps.count(5) == 1:
                host.rq = {}
        h.on_sleep = on_sleep
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        guard = h.guard(dataclasses.replace(G.load_config(), thresholds=ENFORCE.thresholds))
        guard.status_path = str(Path(d.name) / "log.tsv")
        with contextlib.redirect_stderr(io.StringIO()):
            guard.gate()
        last = (Path(d.name) / "log.tsv").read_text().splitlines()[-1].split("\t")[8]
        self.assertEqual([t.split(":")[2] for t in last[len("threads="):].split(";")], ["r7", "r6", "r5", "r4", "r3"])

    def test_a_gate_that_gives_up_says_so(self):
        g, lines, _err = self.waiting(max_wait=700)
        self.assertFalse(g.clear)
        self.assertEqual([l[1] for l in lines], ["gate waiting"] * 3 + ["gate gave up"])

    def test_an_interrupted_wait_says_so(self):
        _g, lines, _err = self.waiting(interrupt_at=3)
        self.assertEqual([l[1] for l in lines], ["gate waiting", "gate interrupted"])

    def test_a_status_file_that_cannot_be_written_only_warns(self):
        h = FakeHost(self)
        h.rq = {9: 1.0}

        def on_sleep(host, s):
            if host.sleeps.count(5) == 3:
                host.rq = {}
        h.on_sleep = on_sleep
        guard = h.guard(dataclasses.replace(G.load_config(), thresholds=ENFORCE.thresholds))
        guard.status_path = "/nonexistent-dir-lg1/log.tsv"
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertTrue(guard.gate().clear)
        self.assertIn("could not be written", err.getvalue())

    def test_record_mode_and_a_clear_gate_write_no_status(self):
        for thresholds, rq in ((None, {9: 1.0}), (ENFORCE.thresholds, {})):
            h = FakeHost(self)
            h.rq = rq
            d = tempfile.TemporaryDirectory()
            self.addCleanup(d.cleanup)
            guard = h.guard(dataclasses.replace(G.load_config(), thresholds=thresholds))
            guard.status_path = str(Path(d.name) / "log.tsv")
            guard.gate()
            self.assertFalse((Path(d.name) / "log.tsv").exists())

    def test_the_status_file_comes_from_the_environment(self):
        os.environ[G.STATUS_ENV] = "/b/log.tsv"
        self.addCleanup(os.environ.pop, G.STATUS_ENV, None)
        self.assertEqual(FakeHost(self).guard().status_path, "/b/log.tsv")

    def test_a_null_max_wait_is_no_limit_and_a_number_still_is_one(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = Path(d.name) / "c.json"
        p.write_text('{"window_s": 0.1, "poll_s": 5, "max_wait_s": null, "thresholds": null}')
        self.assertEqual(G.load_config(p).max_wait_s, math.inf)
        p.write_text('{"window_s": 0.1, "poll_s": 5, "max_wait_s": 30, "thresholds": null}')
        self.assertEqual(G.load_config(p).max_wait_s, 30.0)


class Gating(unittest.TestCase):
    def test_clear_at_once_waits_zero(self):
        h = FakeHost(self)
        g = h.guard().gate()
        self.assertEqual((g.clear, g.waited_s, h.sleeps), (True, 0.0, [0.1]))

    def test_each_window_lets_the_scan_settle_first(self):
        h = FakeHost(self)
        h.rq = {9: 1.0}
        h.guard(dataclasses.replace(ENFORCE, max_wait_s=10)).gate()
        self.assertEqual((h.sleeps.count(0.1), h.settles), (2, 2))

    def test_load_within_the_limit_is_clear(self):
        h = FakeHost(self)
        h.rq = {9: 0.02}   # 2 ms in the 0.1 s window, the limit
        self.assertTrue(h.guard().gate().clear)
        h.rq = {9: 0.021}
        self.assertFalse(h.guard(dataclasses.replace(ENFORCE, max_wait_s=0)).gate().clear)

    def test_the_gate_waits_while_a_window_is_over_a_gate_not_a_span(self):
        cfg = G.Config(0.1, 5, 15, {"rq": G.Limits(5.0, 50.0, 0.0), "stat": G.Limits(1e6, 1e6, 0.0)})
        h = FakeHost(self)
        h.rq = {9: 0.2}      # 20 ms in each 0.1 s window: over a_gate (5), under a_span (50)
        g = h.guard(cfg).gate()
        self.assertEqual((g.clear, h.sleeps.count(5)), (False, 2), "it polls until max_wait_s (2 polls fit in 15 s), judging with a_gate")
        cfg = G.Config(0.1, 5, 15, {"rq": G.Limits(50.0, 5.0, 0.0), "stat": G.Limits(1e6, 1e6, 0.0)})
        h = FakeHost(self)
        h.rq = {9: 0.2}      # under a_gate (50), over a_span (5): clear at once
        g = h.guard(cfg).gate()
        self.assertEqual((g.clear, h.sleeps.count(5)), (True, 0))

    def test_clear_after_three_polls(self):
        h = FakeHost(self)
        h.rq = {9: 1.0}

        def on_sleep(host, s):
            if host.sleeps.count(5) == 3:
                host.rq = {}
        h.on_sleep = on_sleep
        g = h.guard().gate()
        self.assertEqual((g.clear, h.sleeps.count(5)), (True, 3))
        self.assertAlmostEqual(g.waited_s, 15.3)

    def test_never_clear_gives_up_before_passing_the_limit(self):
        h = FakeHost(self)
        h.stat = {26: 1.0}
        g = h.guard().gate()
        self.assertFalse(g.clear)
        self.assertLessEqual(g.waited_s, 600)
        self.assertGreater(g.waited_s, 590)
        self.assertEqual(h.guard().record(g)["void_reason"], "load_before")

    def test_gate_polls_when_the_wait_just_fits_the_limit(self):
        h = FakeHost(self)
        h.rq = {9: 1.0}
        cfg = G.Config(0.25, 0.5, 1.25, ENFORCE.thresholds)
        g = h.guard(cfg).gate()
        self.assertEqual((g.clear, h.sleeps.count(0.5), g.waited_s), (False, 2, 1.5))

    def test_record_mode_never_waits_and_never_voids(self):
        h = FakeHost(self)
        h.rq, h.stat = {9: 1.0, 24: 1.0}, {9: 1.0, 24: 1.0}
        gd = h.guard(RECORD)
        g = gd.gate()
        self.assertEqual((g.clear, g.waited_s, h.sleeps), (True, 0.0, [0.1]))
        h.sleep(2.0)
        sp = gd.span(g)
        self.assertFalse(sp.over)
        rec = gd.record(g, sp)
        self.assertEqual((rec["guard_mode"], rec["void_reason"]), ("record", ""))
        self.assertEqual((rec["res_before_rq_ms"], rec["res_during_rq_ms"], rec["res_during_stat_ms"]),
                         ("200.000", "4000.000", "4000.000"))


class Affinity(unittest.TestCase):
    def test_enforce_mode_exits_when_the_process_may_run_off_the_measurement_cpus(self):
        h = FakeHost(self)
        with self.assertRaisesRegex(SystemExit, "bench_lock.sh"):
            h.guard(ENFORCE, affinity=lambda pid: set(range(0, 16)))
        self.assertTrue(h.guard(ENFORCE, affinity=lambda pid: {8, 24, 31}).affinity_ok)

    def test_record_mode_records_affinity_ok_and_does_not_exit(self):
        h = FakeHost(self)
        for aff, want in ((set(range(8, 16)), "1"), (set(range(32)), "0")):
            gd = h.guard(RECORD, affinity=lambda pid, a=aff: a)
            self.assertEqual(gd.record(gd.gate())["affinity_ok"], want)
            gd = h.guard(RECORD, affinity=lambda pid, a=aff: a)
            g = gd.gate()
            self.assertEqual(gd.record(g, gd.span(g))["affinity_ok"], want)


class PinRunner(unittest.TestCase):
    """pin_runner keeps the runner on the measurement CPUs but off the harness's cores."""

    def pin(self, harness, affinity=set(range(8, 16)), siblings=None):
        h = FakeHost(self, **({"siblings": siblings} if siblings else {}))
        set_to = []
        got = G.pin_runner(harness, affinity=lambda pid: affinity, setaffinity=lambda pid, cpus: set_to.append(set(cpus)),
                           lock_sh=h.lock, sysfs=h.sysfs)
        self.assertEqual(set_to, [got])
        return got

    def test_the_target_is_the_mask_minus_the_harness_cpus_and_their_siblings(self):
        self.assertEqual(self.pin({10, 11}), {8, 9, 12, 13, 14, 15})

    def test_siblings_outside_the_current_affinity_do_not_matter(self):
        self.assertEqual(self.pin({10, 11}, affinity={8, 10, 11, 12}), {8, 12})

    def test_the_target_stays_inside_the_measurement_cpus(self):
        self.assertEqual(self.pin({10}, affinity=set(range(0, 32))), set(MEASURED) - {10, 26})

    def test_a_negative_harness_cpu_is_ignored(self):
        self.assertEqual(self.pin({-1}), set(range(8, 16)))
        self.assertEqual(self.pin({-1, 10}), set(range(8, 16)) - {10})

    def test_a_harness_cpu_outside_the_mask_changes_nothing(self):
        self.assertEqual(self.pin({2}), set(range(8, 16)))

    def test_an_empty_target_exits_and_does_not_pin(self):
        h = FakeHost(self)
        set_to = []
        with self.assertRaisesRegex(SystemExit, "no CPU is left"):
            G.pin_runner(set(range(8, 16)), affinity=lambda pid: set(range(8, 16)),
                         setaffinity=lambda pid, cpus: set_to.append(cpus), lock_sh=h.lock, sysfs=h.sysfs)
        self.assertEqual(set_to, [])

    def test_the_record_has_the_runner_cpus_read_from_the_affinity(self):
        h = FakeHost(self)
        self.assertIn("runner_cpus", G.GUARD_FIELDS)
        for aff, want in ((set(range(8, 16)), "8-15"), ({8, 9, 12, 13, 14, 15}, "8-9,12-15"), ({8, 24, 25, 31}, "8,24-25,31")):
            gd = h.guard(RECORD, affinity=lambda pid, a=aff: a)
            g = gd.gate()
            self.assertEqual(gd.record(g)["runner_cpus"], want)
            self.assertEqual(gd.record(g, gd.span(g))["runner_cpus"], want)


class RunnersPin(unittest.TestCase):
    """Each runner command pins right after the bench-lock check and before anything launches."""

    class Stop(Exception):
        pass

    @staticmethod
    def parse(run, ch, cad, argv):
        ap = argparse.ArgumentParser()
        sub = ap.add_subparsers(dest="cmd")
        run.add_run_parser(sub)
        ch.add_parser(sub)
        ch.add_aging_parser(sub)
        cad.add_parser(sub)
        return ap.parse_args(argv)

    SITES = (
        ("run_experiment run", (R, CH, C), ["run", "--cpu", "10"], {10}),
        ("run_experiment regen", (R, CH, C), ["run", "--regen-hotsets", "--yes", "--cpu", "10"], {10}),
        ("run_experiment churn", (R, CH, C), ["churn"], {2}),
        ("run_experiment aging", (R, CH, C), ["aging"], {10}),
        ("run_experiment cadence", (R, CH, C), ["cadence"], {2}),
        ("ycsb run", (Y, CHY, CY), ["run", "--cpu", "10"], {10}),
        ("ycsb regen", (Y, CHY, CY), ["run", "--regen-hotsets", "--yes", "--cpu", "10"], {10}),
        ("ycsb churn", (Y, CHY, CY), ["churn", "--workload", "YC"], {2}),
        ("ycsb aging", (Y, CHY, CY), ["aging"], {2}),
        ("ycsb cadence", (Y, CHY, CY), ["cadence", "--workload", "YC"], {2}),
    )

    def test_pin_follows_the_lock_check_and_nothing_launches_before_it(self):
        for name, (run, ch, cad), argv, cpus in self.SITES:
            with self.subTest(name):
                args = self.parse(run, ch, cad, argv)
                ev = []

                def pin(c):
                    ev.append(("pin", set(c)))
                    raise self.Stop

                def launched(*a, **k):
                    ev.append("launch")
                    raise AssertionError("ran past the missing pin")
                with mock.patch.object(R, "require_bench_lock", lambda: ev.append("lock")), \
                        mock.patch.object(Y, "require_bench_lock", lambda: ev.append("lock")), \
                        mock.patch.object(G, "pin_runner", pin), mock.patch.object(R.subprocess, "run", launched), \
                        mock.patch.object(R.subprocess, "Popen", launched), mock.patch.object(R, "write_fingerprint", launched), \
                        mock.patch.object(Y, "write_fingerprint", launched), mock.patch.object(Path, "mkdir", launched), \
                        contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(self.Stop):
                        args.func(args)
                self.assertEqual(ev, ["lock", ("pin", cpus)])


class SpanAndRecord(unittest.TestCase):
    def test_a_record_without_a_span_on_a_clear_gate_has_no_void_reason(self):
        h = FakeHost(self)
        gd = h.guard()
        g = gd.gate()
        self.assertTrue(g.clear)
        rec = gd.record(g)
        self.assertEqual((rec["void_reason"], rec["span_ms"], rec["load_after"]), ("", "", ""))


    def test_load_during_the_span_voids(self):
        h = FakeHost(self)
        gd = h.guard()
        g = gd.gate()
        h.rq = {11: 0.5}
        h.sleep(2.0)
        h.rq = {}
        sp = gd.span(g)
        self.assertTrue(sp.over)
        rec = gd.record(g, sp)
        self.assertEqual((rec["guard_mode"], rec["void_reason"], rec["span_ms"], rec["res_during_rq_ms"]),
                         ("enforce", "load_during", "2000.0", "1000.000"))

    def test_the_span_starts_at_the_gates_last_sample_and_uses_its_own_length_for_the_limit(self):
        h = FakeHost(self)
        h.rq = {9: 0.02}
        gd = h.guard()
        g = gd.gate()
        h.rq = {9: 0.011}   # 33 ms over 3 s, limit 31 ms; the gate window's own 2 ms are not in it
        h.sleep(3.0)
        sp = gd.span(g)
        self.assertAlmostEqual(sp.res.rq_ms, 33.0)
        self.assertAlmostEqual(sp.res.T_s, 3.0)
        self.assertTrue(sp.over)
        h2 = FakeHost(self)
        gd2 = h2.guard()
        g2 = gd2.gate()
        h2.rq = {9: 0.01}   # 30 ms over 3 s, limit 31 ms; over 0.1 s it would be 15 times the limit
        h2.sleep(3.0)
        self.assertFalse(gd2.span(g2).over)

    def test_own_time_in_the_span_is_not_load(self):
        h = FakeHost(self)
        gd = h.guard()
        g = gd.gate()
        h.rq, h.stat, h.own = {10: 1.0}, {10: 1.0}, (0, 0, 0.7, 0.3)
        h.sleep(2.0)
        sp = gd.span(g)
        self.assertEqual((round(sp.res.rq_ms, 6), round(sp.res.stat_ms, 6), sp.over), (0.0, 0.0, False))

    def test_record_fields_and_windows(self):
        h = FakeHost(self)
        # loadavg after each sleep: gate window, the run, the after window
        h.loadavgs = ["2.00 2.00 2.00", "3.00 3.00 3.00", "4.00 4.00 4.00"]
        gd = h.guard()
        g = gd.gate()
        h.sleep(2.0)
        sp = gd.span(g)
        h.stat = {8: 1.0}
        rec = gd.record(g, sp)
        self.assertEqual(tuple(rec), G.GUARD_FIELDS)
        self.assertTrue(all(isinstance(v, str) for v in rec.values()))
        self.assertEqual(rec, {
            "guard_mode": "enforce", "affinity_ok": "1", "runner_cpus": "8-15",
            "load_before": "2.00 2.00 2.00", "load_after": "4.00 4.00 4.00",
            "cpu_util_before": "0.000", "cpu_util_before_max": "0.000",
            "cpu_util_after": "0.062", "cpu_util_after_max": "1.000",
            "window_ms": "100.0", "res_before_rq_ms": "0.000", "res_before_stat_ms": "0.000",
            "span_ms": "2000.0", "res_during_rq_ms": "0.000", "res_during_stat_ms": "0.000",
            "waited_s": "0.0", "void_reason": "", **dict.fromkeys(G.PSI_FIELDS, ""),
            "memavail_kb_before": "", "memavail_kb_after": ""})

    def test_load_before_is_the_loadavg_at_the_end_of_the_gates_last_window(self):
        h = FakeHost(self)
        h.rq = {9: 1.0}
        # sleeps: window 1, poll, window 2 (clear)
        h.loadavgs = ["9.00 9.00 9.00", "8.00 8.00 8.00", "7.00 7.00 7.00", "6.00 6.00 6.00", "5.00 5.00 5.00"]

        def on_sleep(host, s):
            if s == 5:
                host.rq = {}
        h.on_sleep = on_sleep
        gd = h.guard()
        g = gd.gate()
        self.assertEqual(len(h.sleeps), 3)
        h.sleep(1.0)
        rec = gd.record(g, gd.span(g))
        self.assertEqual((rec["load_before"], rec["load_after"]), ("7.00 7.00 7.00", "5.00 5.00 5.00"))

    def test_a_load_before_record_has_no_span_and_no_after_window(self):
        h = FakeHost(self)
        h.rq = {9: 1.0}
        gd = h.guard(dataclasses.replace(ENFORCE, max_wait_s=0))
        g = gd.gate()
        n = len(h.sleeps)
        rec = gd.record(g)
        self.assertEqual(len(h.sleeps), n)
        self.assertEqual(tuple(rec), G.GUARD_FIELDS)
        self.assertEqual((rec["void_reason"], rec["res_before_rq_ms"], rec["span_ms"], rec["load_after"],
                          rec["res_during_rq_ms"], rec["cpu_util_after"]), ("load_before", "100.000", "", "", "", ""))


class Explanation(unittest.TestCase):
    def host(self):
        h = FakeHost(self)
        h.threads = {
            (ROOT_PID, ROOT_PID): [1, "python3", 10, 0],
            (1001, 1001): [ROOT_PID, "harness", 10, 0],
            (1002, 1002): [1001, "drop-caches", 11, 0],
            (50, 50): [1, "srb main", 3, 0],
            (50, 51): [1, "srb) (worker", 9, 0],
            (60, 60): [1, "on_sibling", 27, 0],
            (70, 70): [1, "elsewhere", 4, 0],
            (80, 80): [1, "idle", 9, 0],
            (90, 90): [1, "moved_away", 12, 0],
        }
        h.thread_rate = {k: 5 for k in h.threads if k != (80, 80)}

        def on_sleep(host, s):
            host.threads[(90, 90)][2] = 5
            host.threads[(95, 95)] = [1, "newborn", 9, 50]
        h.on_sleep = on_sleep
        h.write()
        return h

    def test_busy_threads_on_the_measurement_cpus_are_listed_and_our_own_are_marked(self):
        g = self.host().guard(RECORD).gate()
        self.assertEqual(sorted((t["pid"], t["tid"], t["comm"], t["cpu"], t["share"]) for t in g.threads),
                         [(50, 51, "srb) (worker", 9, 0.5), (60, 60, "on_sibling", 27, 0.5),
                          (90, 90, "moved_away", 5, 0.5), (1000, 1000, "python3", 10, 0.5),
                          (1001, 1001, "harness", 10, 0.5), (1002, 1002, "drop-caches", 11, 0.5)])
        self.assertEqual({t["pid"] for t in g.threads if t["user"] == "own"}, {1000, 1001, 1002})
        self.assertTrue(all(t["user"] != "own" for t in g.threads if t["pid"] not in (1000, 1001, 1002)))

    def test_a_load_during_caused_by_our_own_detached_process_names_it(self):
        h = self.host()
        gd = h.guard()
        g = gd.gate()
        h.rq = {9: 1.0}
        h.sleep(1.0)
        sp = gd.span(g)
        self.assertTrue(sp.over)
        self.assertIn("1001/1001:own:harness:0.05:10", G.fmt_threads(sp.threads))

    def test_a_thread_name_cut_in_the_middle_of_a_character_does_not_crash_the_scan(self):
        h = self.host()
        cut = "é".encode() * 7 + "é".encode()[:1]
        self.assertEqual(len(cut), 15)
        h.threads[(55, 55)] = [1, cut, 9, 0]
        h.thread_rate[(55, 55)] = 5
        h.write()
        g = h.guard(RECORD).gate()
        t = next(t for t in g.threads if t["pid"] == 55)
        self.assertEqual(t["comm"], "é" * 7 + "\ufffd")

    def test_the_threads_never_decide(self):
        h = self.host()
        g = h.guard().gate()
        self.assertTrue(g.clear)
        self.assertEqual(len(g.threads), 6)
        h2 = FakeHost(self)
        h2.rq = {9: 1.0}
        g2 = h2.guard(dataclasses.replace(ENFORCE, max_wait_s=0)).gate()
        self.assertEqual((g2.clear, g2.threads), (False, []))

    def test_a_load_during_span_lists_threads_since_the_gate(self):
        h = self.host()
        gd = h.guard()
        g = gd.gate()
        h.rq = {9: 1.0}
        h.sleep(1.0)
        sp = gd.span(g)
        self.assertEqual(sorted(t["tid"] for t in sp.threads if t["user"] != "own"), [51, 60])
        self.assertEqual(G.fmt_threads([t for t in sp.threads if t["tid"] == 51]),
                         f"50/51:{G._user(h.proc.stat().st_uid)}:srb) (worker:0.05:9")


def harness_metrics(_text):
    return {"first_query_us": 5.0}


class Runners(unittest.TestCase):
    """run_one / run_baseline of both runners and the cadence probes, on the fake host. Every
    launched command (the harness, and the cadence probe's cache drop before it) takes 2 s on
    CPU 10. "own" charges that time to our children, as a waited-for child is; "foreign" leaves
    it uncharged, which is what another process's load looks like. cpu_flag is stubbed because
    cadence keeps the harness on core 2, which the real one refuses (tests.test_aging_cpu_mask)."""
    ARGS = SimpleNamespace(warm_cpu_ms=0, cpu=10, deliver_sleep_ms=0)
    SITES = ("run_one", "run_baseline", "ycsb run_one", "ycsb run_baseline", "cadence", "ycsb cadence")

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.recdir = Path(d.name)
        (self.recdir / "deliver.sh").write_text("")
        self.h = FakeHost(self)
        self.events = []
        for mod in (R, Y):
            p = mock.patch.multiple(mod, parse_metrics=harness_metrics, cpu_flag=lambda cpu: ["--cpu", str(cpu)],
                                    write_deliver_script=lambda *a, **k: str(self.recdir / "deliver.sh"))
            p.start()
            self.addCleanup(p.stop)

    def use(self, cfg, who):
        self.h.sleeps.clear()
        self.events.clear()
        gd = self.h.guard(cfg)
        real_sample = gd.sample

        def sample():
            self.events.append("sample")
            return real_sample()
        gd.sample = sample

        def run(cmd, **kw):
            self.events.append("harness")
            self.h.rq, self.h.stat = {10: 1.0}, {10: 1.0}
            self.h.own = (0, 0, 0.5, 0.5) if who == "own" else (0, 0, 0, 0)
            self.h.sleep(2.0)
            self.h.rq, self.h.stat, self.h.own = {}, {}, (0, 0, 0, 0)
            self.events.append("exit")
            return SimpleNamespace(stderr="", stdout="", returncode=0)
        for p in (mock.patch.object(G, "_default", gd), mock.patch.object(R.subprocess, "run", run),
                  mock.patch.object(G.time, "gmtime", self.gmtime)):
            p.start()
            self.addCleanup(p.stop)

    def gmtime(self, *a):
        self.events.append("utc")
        return (2026, 12, 20, 1, 2, 3, 6, 354, 0)

    def call(self, site):
        """(metrics or None, load record or None)."""
        if "cadence" in site:
            return (CY if "ycsb" in site else C)._probe("db", "wl", "hot", self.recdir, 0, tag=TAG)
        mod = Y if "ycsb" in site else R
        if "run_one" in site:
            m = mod.run_one("db", "wl", "hot", "fadvise", self.recdir, self.ARGS, tag=TAG)
        else:
            m = mod.run_baseline("db", "wl", self.recdir, self.ARGS, tag=TAG)
        return m, (m or {}).get("guard")

    @staticmethod
    def ms(site):
        return 4000.0 if "cadence" in site else 2000.0

    def void_lines(self):
        p = self.recdir / G.VOID_FILE
        lines = p.read_text().splitlines() if p.exists() else []
        p.unlink(missing_ok=True)
        return [ln.split("\t") for ln in lines]

    def test_a_clear_run_returns_metrics_with_the_load_record(self):
        for site in self.SITES:
            with self.subTest(site):
                self.use(ENFORCE, "own")
                m, rec = self.call(site)
                self.assertEqual(m["first_query_us"], 5.0)
                self.assertEqual(tuple(rec), G.GUARD_FIELDS)
                self.assertEqual((rec["void_reason"], rec["res_during_rq_ms"], rec["res_during_stat_ms"]),
                                 ("", "0.000", "0.000"))
                self.assertEqual(float(rec["span_ms"]), self.ms(site))
                self.assertEqual(self.void_lines(), [])

    def test_the_span_ends_after_the_harness_has_exited_and_the_after_window_follows(self):
        for site in self.SITES:
            with self.subTest(site):
                self.use(ENFORCE, "own")
                self.call(site)
                ev = [e for e in self.events if e != "utc"]
                first = ev.index("harness")
                self.assertEqual(ev[first - 1], "sample")
                self.assertEqual(ev[ev.index("exit", len(ev) - 4):], ["exit", "sample", "sample", "sample"])
                self.assertEqual(self.h.sleeps[0], 0.1)
                self.assertEqual(self.h.sleeps[-1], 0.1)

    def test_load_before_voids_without_running_the_harness(self):
        for site in self.SITES:
            with self.subTest(site):
                self.use(ENFORCE, "foreign")
                self.h.rq = {24: 1.0}
                m, _rec = self.call(site)
                self.h.rq = {}
                self.assertIs(m, None if "cadence" in site else G.LOAD_VOID)
                self.assertNotIn("harness", self.events)
                (line,) = self.void_lines()
                self.assertEqual(line[2:7], [TAG, "load_before", "596.7", "100.000", "0.000"])
                self.assertEqual(line[0], "2026-12-20T01:02:03Z")

    def test_load_during_voids_the_run_that_ran(self):
        for site in self.SITES:
            with self.subTest(site):
                self.use(ENFORCE, "foreign")
                m, _rec = self.call(site)
                self.assertIs(m, None if "cadence" in site else G.LOAD_VOID)
                self.assertIn("harness", self.events)
                (line,) = self.void_lines()
                self.assertEqual(line[2:], [TAG, "load_during", "0.0", f"{self.ms(site):.3f}", f"{self.ms(site):.3f}", "", "0"])
                self.assertIn(line[1], ("run_one", "run_baseline", "cadence_probe"))

    def test_record_mode_keeps_a_loaded_run_and_records_the_load(self):
        for site in self.SITES:
            with self.subTest(site):
                self.use(RECORD, "foreign")
                self.h.rq = {24: 1.0}
                m, rec = self.call(site)
                self.assertEqual(m["first_query_us"], 5.0)
                self.assertEqual((rec["guard_mode"], rec["void_reason"], rec["waited_s"]), ("record", "", "0.0"))
                self.assertEqual((rec["res_before_rq_ms"], rec["res_during_rq_ms"]), ("100.000", f"{self.ms(site):.3f}"))
                self.assertEqual(self.void_lines(), [])

    def test_the_cadence_probe_cache_drop_and_gap_are_inside_the_span(self):
        for mod in (C, CY):
            with self.subTest(mod.__name__):
                self.use(ENFORCE, "own")
                mod._probe("db", "wl", "hot", self.recdir, 0, tag=TAG)
                self.assertEqual([e for e in self.events if e in ("harness", "exit")], ["harness", "exit"] * 2)
                ev = [e for e in self.events if e != "utc"]
                self.assertEqual(ev[ev.index("harness") - 1], "sample")
                self.assertNotIn("sample", ev[ev.index("harness"):len(ev) - 3])


class RawRow(unittest.TestCase):
    def metrics(self):
        m = {k: 1.0 for k in ("cold_pct", "delivery_pct", "first_query_us", "preproc_us", "open_us",
                              "deliver_us", "parse_us", "ranges", "avg_us", "majflt", "minflt")}
        m["guard"] = {k: f"<{k}>" for k in G.GUARD_FIELDS}
        return m

    def test_the_raw_csv_row_carries_every_load_record_field(self):
        for mod in (R, Y):
            with self.subTest(mod.__name__):
                row = mod.raw_row(self.metrics(), "A", "orig", "2f_slru", "async", 2, "0", 128, 10)
                self.assertEqual(sorted(row), sorted(mod.RAW_COLS))
                out = io.StringIO()
                w = csv.DictWriter(out, fieldnames=mod.RAW_COLS)
                w.writeheader()
                w.writerow(row)
                (back,) = csv.DictReader(io.StringIO(out.getvalue()))
                for k in G.GUARD_FIELDS:
                    self.assertEqual(back[k], f"<{k}>")
                self.assertEqual((back["workload"], back["arm"], back["rep"]), ("A", "async", "2"))

    def test_the_baseline_row_has_zero_preprocessing(self):
        row = R.raw_row(self.metrics(), "A", "orig", "baseline", "baseline", 1, "1", 128, 10, preproc_override=0.0)
        self.assertEqual((float(row["preproc_us"]), float(row["open_us"]), float(row["e2e_us"])), (0.0, 0.0, 1.0))


class CadenceCsv(unittest.TestCase):
    def test_rows_carry_the_load_record_and_a_void_probe_has_no_row(self):
        for mod in (C, CY):
            with self.subTest(mod.__name__):
                d = tempfile.TemporaryDirectory()
                self.addCleanup(d.cleanup)
                Rm = mod.R
                guard = {k: f"<{k}>" for k in G.GUARD_FIELDS}
                probes = iter([({"first_query_us": 7.0, "delivery_pct": 50.0}, guard),
                               (None, dict(guard, void_reason="load_during")),
                               ({"first_query_us": 9.0, "delivery_pct": None}, guard)])
                args = SimpleNamespace(workload=next(iter(Rm.WORKLOADS)), db=next(iter(Rm.DBS)), cadences="never",
                                       rounds=3, gap=0, outdir=d.name, dry_run=False)
                with mock.patch.multiple(Rm, require_bench_lock=lambda: None, write_fingerprint=lambda *a, **k: None,
                                         load_classify=lambda ly: {}, select_pages=lambda *a: set(),
                                         build_hotset=lambda *a, **k: 0, resolve_pointer=lambda p: p), \
                        mock.patch.object(G, "pin_runner", lambda c: set(c)), \
                        mock.patch.object(mod, "_probe", lambda *a, **k: next(probes)), \
                        mock.patch("builtins.print"):
                    mod.cmd_cadence(args)
                rows = list(csv.DictReader(open(Path(d.name) / "cadence_results.csv")))
                self.assertEqual([(r["round"], r["first_q_us"]) for r in rows], [("0", "7.00"), ("2", "9.00")])
                for k in G.GUARD_FIELDS:
                    self.assertEqual(rows[0][k], f"<{k}>")


def psi(some, full, total):
    return {"some": (some, total), "full": (full, total // 2)}


class PressureRecord(unittest.TestCase):
    def values(self, n):
        return {"cpu": psi(f"{n}.10", f"{n}.20", n * 1000), "io": psi(f"{n}.30", f"{n}.40", n * 2000),
                "memory": psi(f"{n}.50", f"{n}.60", n * 3000)}

    def test_before_is_the_gates_last_window_and_after_is_the_span_end_not_the_after_window(self):
        h = FakeHost(self)
        h.psi, h.memavail = self.values(1), 111
        gd = h.guard()
        g = gd.gate()
        h.psi, h.memavail = self.values(2), 222
        h.write()
        h.sleep(1.0)
        sp = gd.span(g)
        h.psi, h.memavail = self.values(3), 333
        h.write()
        rec = gd.record(g, sp)
        self.assertEqual(tuple(rec), G.GUARD_FIELDS)
        for when, n, kb in (("before", 1, "111"), ("after", 2, "222")):
            self.assertEqual(rec[f"memavail_kb_{when}"], kb)
            for r, mult in (("cpu", 1), ("io", 2), ("memory", 3)):
                self.assertEqual(rec[f"psi_{r}_some_avg10_{when}"], f"{n}.{ {'cpu': 1, 'io': 3, 'memory': 5}[r]}0")
                self.assertEqual(rec[f"psi_{r}_full_avg10_{when}"], f"{n}.{ {'cpu': 2, 'io': 4, 'memory': 6}[r]}0")
                self.assertEqual(rec[f"psi_{r}_some_total_{when}"], str(n * 1000 * mult))
                self.assertEqual(rec[f"psi_{r}_full_total_{when}"], str(n * 1000 * mult // 2))

    def test_every_pressure_field_is_a_guard_field(self):
        self.assertEqual(len(G.PSI_FIELDS), 3 * 2 * 2 * 2)
        for f in G.PSI_FIELDS + ("memavail_kb_before", "memavail_kb_after"):
            self.assertIn(f, G.GUARD_FIELDS)

    def test_a_missing_pressure_directory_gives_empty_fields_and_no_crash(self):
        h = FakeHost(self)
        h.memavail = 5
        gd = h.guard()
        g = gd.gate()
        rec = gd.record(g, gd.span(g))
        self.assertTrue(all(rec[f] == "" for f in G.PSI_FIELDS))
        self.assertEqual((rec["memavail_kb_before"], rec["memavail_kb_after"]), ("5", "5"))

    def test_a_missing_meminfo_gives_empty_memavail(self):
        h = FakeHost(self)
        h.psi = self.values(1)
        gd = h.guard()
        g = gd.gate()
        rec = gd.record(g, gd.span(g))
        self.assertEqual((rec["memavail_kb_before"], rec["memavail_kb_after"]), ("", ""))
        self.assertEqual(rec["psi_io_some_avg10_after"], "1.30")

    def test_one_missing_resource_leaves_only_its_own_fields_empty(self):
        h = FakeHost(self)
        h.psi = {"cpu": psi("1.00", "0.00", 7), "memory": psi("2.00", "0.00", 8)}
        gd = h.guard()
        g = gd.gate()
        rec = gd.record(g, gd.span(g))
        self.assertEqual((rec["psi_cpu_some_total_before"], rec["psi_io_some_total_before"],
                          rec["psi_memory_some_total_after"]), ("7", "", "8"))

    def test_a_load_before_void_has_before_fields_and_empty_after_fields(self):
        h = FakeHost(self)
        h.psi, h.memavail = self.values(1), 111
        h.rq = {9: 1.0}
        gd = h.guard(dataclasses.replace(ENFORCE, max_wait_s=0))
        rec = gd.record(gd.gate())
        self.assertEqual(rec["void_reason"], "load_before")
        self.assertEqual((rec["psi_memory_some_total_before"], rec["memavail_kb_before"]), ("3000", "111"))
        self.assertTrue(all(rec[f"{f[:-6]}after"] == "" for f in G.PSI_FIELDS if f.endswith("before")))
        self.assertEqual(rec["memavail_kb_after"], "")

    def test_pressure_never_voids_a_run(self):
        h = FakeHost(self)
        h.psi, h.memavail = {r: psi("99.00", "99.00", 10**12) for r in G.PSI_RESOURCES}, 0
        gd = h.guard()
        g = gd.gate()
        h.psi = {r: psi("99.00", "99.00", 2 * 10**12) for r in G.PSI_RESOURCES}
        h.write()
        h.sleep(1.0)
        sp = gd.span(g)
        rec = gd.record(g, sp)
        self.assertEqual((g.clear, sp.over, rec["void_reason"]), (True, False, ""))

    def test_the_real_proc_has_pressure_files_or_empty_fields(self):
        gd = G.Guard(G.Config(0.01, 5, 600, None))
        g = gd.gate()
        rec = gd.record(g, gd.span(g))
        if Path("/proc/pressure/memory").exists():
            int(rec["psi_memory_some_total_after"])
            float(rec["psi_io_full_avg10_before"])
        int(rec["memavail_kb_after"])


class LoadRetries(unittest.TestCase):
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


class RunnerRetries(unittest.TestCase):
    """run_one and run_baseline hand the retry number to the void log and tell a load void from a
    failure, and cmd_run of both runners retries a voided run in a later pass."""
    ARGS = Runners.ARGS

    def test_a_failure_is_none_and_a_retry_number_reaches_the_void_log(self):
        for mod in (R, Y):
            with self.subTest(mod.__name__):
                d = tempfile.TemporaryDirectory()
                self.addCleanup(d.cleanup)
                recdir = Path(d.name)
                (recdir / "deliver.sh").write_text("")
                h = FakeHost(self)
                h.rq = {24: 1.0}
                gd = h.guard(dataclasses.replace(ENFORCE, max_wait_s=0))
                with mock.patch.object(G, "_default", gd), \
                        mock.patch.object(mod, "write_deliver_script", lambda *a, **k: str(recdir / "deliver.sh")):
                    self.assertIs(mod.run_one("db", "wl", "hot", "fadvise", recdir, self.ARGS, tag="t", load_retry=2), G.LOAD_VOID)
                    self.assertIs(mod.run_baseline("db", "wl", recdir, self.ARGS, tag="t", load_retry=3), G.LOAD_VOID)
                lines = [ln.split("\t") for ln in (recdir / G.VOID_FILE).read_text().splitlines()]
                self.assertEqual([(ln[1], ln[-1]) for ln in lines], [("run_one", "2"), ("run_baseline", "3")])

    def test_a_load_during_void_carries_the_retry_number(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        h = FakeHost(self)

        def launch():
            h.rq = {9: 1.0}
            h.sleep(1.0)
        with mock.patch.object(G, "_default", h.guard()), contextlib.redirect_stderr(io.StringIO()):
            _out, rec = G.guarded(launch, d.name, "x", "t", 3)
        self.assertEqual(rec["void_reason"], "load_during")
        (line,) = [ln.split("\t") for ln in (Path(d.name) / G.VOID_FILE).read_text().splitlines()]
        self.assertEqual((line[3], line[-1]), ("load_during", "3"))

    def test_a_harness_without_a_first_query_is_none_not_a_load_void(self):
        for mod in (R, Y):
            with self.subTest(mod.__name__):
                d = tempfile.TemporaryDirectory()
                self.addCleanup(d.cleanup)
                recdir = Path(d.name)
                (recdir / "deliver.sh").write_text("")
                h = FakeHost(self)
                gd = h.guard(RECORD)
                with mock.patch.object(G, "_default", gd), \
                        mock.patch.object(mod, "write_deliver_script", lambda *a, **k: str(recdir / "deliver.sh")), \
                        mock.patch.object(mod, "parse_metrics", lambda text: {"first_query_us": None}), \
                        mock.patch.object(mod.subprocess, "run", lambda *a, **k: SimpleNamespace(stderr="", stdout="", returncode=0)):
                    self.assertIsNone(mod.run_one("db", "wl", "hot", "fadvise", recdir, self.ARGS, tag="t"))
                    self.assertIsNone(mod.run_baseline("db", "wl", recdir, self.ARGS, tag="t"))

    def cmd_run(self, mod, voids):
        """cmd_run on one cell with run_one and run_baseline replaced: a tag in voids is a load
        void for that many attempts. Returns (raw.csv rows, calls [(tag, load_retry)])."""
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        ap = argparse.ArgumentParser()
        mod.add_run_parser(ap.add_subparsers())
        args = ap.parse_args(["run", "--workload", next(iter(mod.WORKLOADS)), "--db", next(iter(mod.DBS)),
                              "--strategy", "2f_slru", "--pread-reps", "1", "--async-reps", "1",
                              "--baseline-reps", "1", "--no-pin-env", "--cpu", "10", "--outdir", d.name])
        calls = []

        def attempt(*a, tag, load_retry=0, **k):
            calls.append((tag, load_retry))
            if voids.get(tag, 0) > load_retry:
                return G.LOAD_VOID
            if "fail" in voids and voids["fail"] == tag:
                return None
            return {**{k: 1.0 for k in ("cold_pct", "delivery_pct", "first_query_us", "preproc_us", "open_us",
                                         "deliver_us", "parse_us", "ranges", "avg_us", "majflt", "minflt")},
                    "guard": {k: "" for k in G.GUARD_FIELDS}}
        with mock.patch.multiple(mod, require_bench_lock=lambda: None, load_classify=lambda ly: {},
                                 select_pages=lambda *a: set(), build_hotset=lambda *a, **k: 0,
                                 write_fingerprint=lambda *a, **k: None, run_one=attempt, run_baseline=attempt,
                                 aggregate=lambda *a, **k: None, resolve_pointer=lambda p: p), \
                mock.patch.object(G, "pin_runner", lambda c: set(c)), \
                mock.patch.object(mod.subprocess, "run", lambda *a, **k: SimpleNamespace(stderr="", stdout="")), \
                mock.patch("builtins.print"), contextlib.redirect_stderr(io.StringIO()):
            mod.cmd_run(args)
        with open(Path(d.name) / "raw.csv") as f:
            rows = list(csv.DictReader(f))
        return [(r["strategy"], r["arm"], r["rep"], r["load_retry"]) for r in rows], calls

    def test_cmd_run_retries_a_voided_run_in_a_later_pass_with_a_load_retry_column(self):
        for mod in (R, Y):
            with self.subTest(mod.__name__):
                tags = lambda arm, rep: f"{next(iter(mod.WORKLOADS))}/{next(iter(mod.DBS))}/2f_slru/{arm}/rep{rep}"
                rows, calls = self.cmd_run(mod, {tags("async", 1): 2})
                self.assertEqual(sorted(c[1] for c in calls if c[0] == tags("async", 1)), [0, 1, 2])
                self.assertEqual(rows[-1], ("2f_slru", "async", "1", "2"))
                self.assertEqual({r[3] for r in rows[:-1]}, {"0"})
                self.assertEqual(len(rows), 6)

    def test_cmd_run_stops_after_three_retries(self):
        for mod in (R, Y):
            with self.subTest(mod.__name__):
                tag = f"{next(iter(mod.WORKLOADS))}/{next(iter(mod.DBS))}/baseline/baseline/rep2"
                rows, calls = self.cmd_run(mod, {tag: 99})
                self.assertEqual(len([c for c in calls if c[0] == tag]), 4)
                self.assertNotIn(("baseline", "baseline", "2"), [r[:3] for r in rows])
                self.assertEqual(len(rows), 5)

    def test_cmd_run_does_not_retry_a_failure(self):
        for mod in (R, Y):
            with self.subTest(mod.__name__):
                tag = f"{next(iter(mod.WORKLOADS))}/{next(iter(mod.DBS))}/2f_slru/pread/rep2"
                rows, calls = self.cmd_run(mod, {"fail": tag})
                self.assertEqual([c for c in calls if c[0] == tag], [(tag, 0)])
                self.assertEqual(len(rows), 5)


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
                        mock.patch.object(G, "pin_runner", lambda c: set(c)), \
                        mock.patch.object(mod, "_start_bg_warmer", lambda db, hs, cad: events.append(("start", cad)) or cad), \
                        mock.patch.object(mod, "_stop_warmer", lambda proc: events.append(("stop", proc))), \
                        mock.patch.object(G, "pin_runner", lambda c: set(c)), \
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

    def test_run_one_and_run_baseline_return_none_for_a_load_during_run_whose_harness_failed(self):
        for mod in (R, Y):
            with self.subTest(mod.__name__):
                d = tempfile.TemporaryDirectory()
                self.addCleanup(d.cleanup)
                recdir = Path(d.name)
                (recdir / "deliver.sh").write_text("")
                h = FakeHost(self)

                def run(cmd, rc=3, **kw):
                    h.rq = {9: 1.0}
                    h.sleep(1.0)
                    h.rq = {}
                    return SimpleNamespace(stderr="", stdout="", returncode=rc)
                with mock.patch.object(G, "_default", h.guard()), contextlib.redirect_stderr(io.StringIO()), \
                        mock.patch.object(mod, "write_deliver_script", lambda *a, **k: str(recdir / "deliver.sh")), \
                        mock.patch.object(mod, "parse_metrics", harness_metrics), \
                        mock.patch.object(mod.subprocess, "run", run):
                    self.assertIsNone(mod.run_one("db", "wl", "hot", "fadvise", recdir, Runners.ARGS, tag="t"))
                    self.assertIsNone(mod.run_baseline("db", "wl", recdir, Runners.ARGS, tag="t"))
                    run.__defaults__ = (0,)
                    self.assertIs(mod.run_one("db", "wl", "hot", "fadvise", recdir, Runners.ARGS, tag="t"), G.LOAD_VOID)


def psi_host(test):
    h = FakeHost(test)
    h.psi = {r: {"some": ("0.00", 500), "full": ("0.00", 400)} for r in G.PSI_RESOURCES}
    h.memavail = 123456
    h.write()
    return h


class GuardRecords(unittest.TestCase):
    """Every run that launched the harness leaves a row in <recdir>/guard_records.tsv. cpu_flag is
    stubbed as in Runners: churn_ycsb's write mode keeps core 2."""
    ARGS = Runners.ARGS
    HEAD = ("ts", "what", "tag", "load_retry", "outcome", *G.GUARD_FIELDS)

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.recdir = Path(d.name)
        self.h = psi_host(self)
        self.mem_growth = 1000
        self.foreign = False
        self.first_query = 5.0
        self.raises = None
        for mod in (R, Y):
            for target, value in (("write_deliver_script", self.deliver), ("parse_metrics", self.parse),
                                  ("cpu_flag", lambda cpu: ["--cpu", str(cpu)])):
                p = mock.patch.object(mod, target, value)
                p.start()
                self.addCleanup(p.stop)
            p = mock.patch.object(mod.subprocess, "run", self.harness)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(G, "_default", self.h.guard())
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
        return {"first_query_us": self.first_query}

    def harness(self, cmd, **kw):
        self.h.psi["memory"]["some"] = ("0.50", self.h.psi["memory"]["some"][1] + self.mem_growth)
        if self.foreign:
            self.h.rq = {10: 1.0}
        self.h.sleep(1.0)
        self.h.rq = {}
        if self.raises:
            raise self.raises
        return SimpleNamespace(stderr="", stdout="", returncode=0)

    def total(self):
        return self.h.psi["memory"]["some"][1]

    def rows(self, recdir=None):
        p = Path(recdir or self.recdir) / G.RECORDS_FILE
        if not p.exists():
            return []
        with open(p, newline="") as f:
            lines = [ln.split("\t") for ln in f.read().splitlines()]
        self.assertEqual(tuple(lines[0]), self.HEAD)
        self.assertTrue(all(len(ln) == len(self.HEAD) for ln in lines))
        return [dict(zip(lines[0], ln)) for ln in lines[1:]]

    def test_a_valid_run_leaves_a_row_and_the_header_is_written_once(self):
        for mod in (R, Y):
            with self.subTest(mod.__name__):
                d = tempfile.mkdtemp(dir=self.recdir)
                t0 = self.total()
                mod.run_one("db", "wl", "hot", "fadvise", d, self.ARGS, tag="t1", load_retry=2)
                mod.run_baseline("db", "wl", d, self.ARGS, tag="t2")
                a, b = self.rows(d)
                self.assertEqual((a["what"], a["tag"], a["load_retry"], a["outcome"], a["void_reason"]), ("run_one", "t1", "2", "valid", ""))
                self.assertEqual((b["what"], b["tag"], b["load_retry"], b["outcome"]), ("run_baseline", "t2", "0", "valid"))
                self.assertEqual((a["psi_memory_some_total_before"], a["psi_memory_some_total_after"]), (str(t0), str(t0 + 1000)))
                self.assertEqual((a["memavail_kb_before"], a["memavail_kb_after"]), ("123456", "123456"))
                self.assertEqual((Path(d) / G.RECORDS_FILE).read_text().count("outcome"), 1)

    def test_a_load_during_void_leaves_a_row_with_its_pressure_before_and_after(self):
        self.foreign = True
        for mod in (R, Y):
            with self.subTest(mod.__name__):
                d = tempfile.mkdtemp(dir=self.recdir)
                t0 = self.total()
                self.assertIs(mod.run_one("db", "wl", "hot", "fadvise", d, self.ARGS, tag="t", load_retry=1), G.LOAD_VOID)
                self.assertIs(mod.run_baseline("db", "wl", d, self.ARGS, tag="t"), G.LOAD_VOID)
                one, base = self.rows(d)
                self.assertEqual((one["outcome"], one["void_reason"], one["load_retry"]), ("load_during", "load_during", "1"))
                self.assertEqual(base["outcome"], "load_during")
                self.assertEqual((one["psi_memory_some_total_before"], one["psi_memory_some_total_after"]), (str(t0), str(t0 + 1000)))
                self.assertEqual((base["psi_memory_some_total_before"], base["psi_memory_some_total_after"]), (str(t0 + 1000), str(t0 + 2000)))

    def test_a_load_before_void_launches_nothing_and_has_no_row_only_a_void_line(self):
        self.h.rq = {24: 1.0}
        with mock.patch.object(G, "_default", self.h.guard(dataclasses.replace(ENFORCE, max_wait_s=0))):
            self.assertIs(R.run_one("db", "wl", "hot", "fadvise", self.recdir, self.ARGS, tag="t"), G.LOAD_VOID)
        self.assertEqual(self.rows(), [])
        self.assertTrue((self.recdir / G.VOID_FILE).exists())

    def test_a_harness_without_a_first_query_leaves_a_failed_row(self):
        self.first_query = None
        for mod in (R, Y):
            with self.subTest(mod.__name__):
                d = tempfile.mkdtemp(dir=self.recdir)
                t0 = self.total()
                self.assertIsNone(mod.run_one("db", "wl", "hot", "fadvise", d, self.ARGS, tag="t"))
                self.assertIsNone(mod.run_baseline("db", "wl", d, self.ARGS, tag="t"))
                self.assertEqual([(r["what"], r["outcome"], r["psi_memory_some_total_after"]) for r in self.rows(d)],
                                 [("run_one", "failed", str(t0 + 1000)), ("run_baseline", "failed", str(t0 + 2000))])

    def test_a_launch_that_raises_leaves_a_failed_row_and_the_run_is_none(self):
        self.raises = subprocess.TimeoutExpired("h", 300)
        for mod in (R, Y):
            with self.subTest(mod.__name__):
                d = tempfile.mkdtemp(dir=self.recdir)
                self.assertIsNone(mod.run_one("db", "wl", "hot", "fadvise", d, self.ARGS, tag="t"))
                (row,) = self.rows(d)
                self.assertEqual((row["outcome"], row["tag"]), ("failed", "t"))
                self.assertNotEqual(row["psi_memory_some_total_after"], "")

    def test_the_raw_csv_columns_are_unchanged_by_the_records_file(self):
        self.assertEqual(R.RAW_COLS[-len(G.GUARD_FIELDS) - 1:], ["load_retry", *G.GUARD_FIELDS])
        self.assertNotIn("outcome", R.RAW_COLS + Y.RAW_COLS)

    def aging(self, mod, harness_n_loaded=()):
        """The real cmd_aging of churn / churn_ycsb, 1 checkpoint (2 probes), 2 reps. Returns
        (launches, the guard_records rows of the whole output, output dir)."""
        td = Path(tempfile.mkdtemp(dir=self.recdir))
        wl = td / "wl.txt"
        wl.write_text("x\n")
        launches = []
        base = self.harness

        def run(cmd, **kw):
            launches.append(1)
            self.foreign = len(launches) in harness_n_loaded
            return base(cmd, **kw)
        w = sorted(R.WRITE_WORKLOADS)[0]
        args = SimpleNamespace(workload=w, db="orig", checkpoints=1, reps=2, outdir=str(td / "out"), dry_run=False, seed=1)
        hot = (td / "h2e.csv", td / "h92.csv")
        hots = lambda *a: hot if mod is CH else {k: td / f"{k}.csv" for k in
                                                 ("layers_5_static", "layers_92_static", "2d_static", "2e_K10_static", "2e_K500_static", "2f_slru_static")}
        with mock.patch.multiple(mod.R, require_bench_lock=lambda: None, write_fingerprint=lambda *a, **k: None,
                                 resolve_pointer=lambda p: wl, load_classify=lambda ly: {}), \
                mock.patch.dict(mod.R.WORKLOADS, {w: wl}), mock.patch.object(G, "pin_runner", lambda c: set(c)), \
                mock.patch.object(mod.R.subprocess, "run", run), \
                mock.patch.multiple(mod, make_chunks=lambda *a, **k: [wl], apply_churn=lambda *a, **k: None,
                                    _probe_from_lines=lambda *a: None, _build_t0_hotsets=hots), \
                mock.patch.object(mod.shutil, "copy2", lambda *a: None):
            mod.cmd_aging(args)
        rows = []
        for p in sorted((td / "out").rglob(G.RECORDS_FILE)):
            rows += self.rows(p.parent)
        return len(launches), rows, td / "out"

    def test_aging_leaves_one_row_per_launched_rep_and_keeps_the_voided_attempt(self):
        for mod in (CH, CHY):
            with self.subTest(mod.__name__):
                n, rows, _out = self.aging(mod, harness_n_loaded=(2,))
                self.assertEqual(len(rows), n)
                self.assertGreater(n, 12)
                self.assertEqual([r["outcome"] for r in rows if r["outcome"] != "valid"], ["load_during"])
                voided = rows.index(next(r for r in rows if r["outcome"] == "load_during"))
                self.assertEqual((rows[voided]["load_retry"], rows[voided + 1]["load_retry"]), ("0", "1"))
                self.assertEqual({r["what"] for r in rows}, {"run_one", "run_baseline"})
                self.assertTrue(all(r["psi_memory_some_total_before"] and r["psi_memory_some_total_after"] for r in rows))

    def test_aging_evolution_has_n_valid_and_a_rep_void_for_good_says_so(self):
        for mod in (CH, CHY):
            with self.subTest(mod.__name__):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    n, rows, outdir = self.aging(mod, harness_n_loaded=(1, 2, 3, 4))
                self.assertIn("is void for load after 4 attempts", out.getvalue())
                self.assertIn("aging/", out.getvalue())
                with open(outdir / "aging_evolution.csv", newline="") as f:
                    evo = list(csv.DictReader(f))
                self.assertEqual(list(evo[0]), ["workload", "layout", "checkpoint", "strategy", "first_query_us", "load_retries", "n_valid"])
                first = evo[0]
                self.assertEqual((first["strategy"], first["n_valid"], first["load_retries"]), ("baseline", "1", "3"))
                self.assertEqual({r["n_valid"] for r in evo[1:]}, {"2"})


class RecordCommand(unittest.TestCase):
    """`cpu_guard.py record`: gate, command, span, one row; always record mode; the exit code passes through."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.recdir = Path(d.name)
        self.h = psi_host(self)
        self.rc, self.foreign, self.raises = 0, False, None
        self.cmds, self.pinned, self.required = [], [], []
        for target, value in (("subprocess", SimpleNamespace(run=self.run_cmd)), ("load_config", lambda: ENFORCE),
                              ("Guard", lambda cfg, orig=G.Guard: orig(
                cfg, proc=self.h.proc, sysfs=self.h.sysfs, lock_sh=self.h.lock, sleep=self.h.sleep,
                clock_ns=lambda: self.h.now_ns, getrusage=self.h.getrusage, root_pid=ROOT_PID,
                affinity=lambda pid: set(range(8, 16)))), ("_default", None)):
            p = mock.patch.object(G, target, value)
            p.start()
            self.addCleanup(p.stop)
        err = contextlib.redirect_stderr(io.StringIO())
        err.__enter__()
        self.addCleanup(err.__exit__, None, None, None)

    def run_cmd(self, cmd, **kw):
        self.cmds.append(cmd)
        if self.raises:
            raise self.raises
        if self.foreign:
            self.h.rq = {10: 1.0}
        self.h.sleep(1.0)
        self.h.rq = {}
        return SimpleNamespace(returncode=self.rc)

    def main(self, *extra, cmd=("echo", "x")):
        return G.record_main(["--recdir", str(self.recdir), "--tag", "A/r1", *extra, "--", *cmd],
                             pin=self.pinned.append, require=self.required.append)

    def rows(self):
        lines = [ln.split("\t") for ln in (self.recdir / G.RECORDS_FILE).read_text().splitlines()]
        return [dict(zip(lines[0], ln)) for ln in lines[1:]]

    def test_it_writes_one_row_with_the_tag_and_the_command_gets_its_argv(self):
        self.assertEqual(self.main(cmd=("bh", "--cpu", "10", "--a", "b c")), 0)
        self.assertEqual(self.cmds, [["bh", "--cpu", "10", "--a", "b c"]])
        (row,) = self.rows()
        self.assertEqual((row["what"], row["tag"], row["outcome"], row["guard_mode"]), ("record", "A/r1", "valid", "record"))
        self.assertEqual(set(G.GUARD_FIELDS) - set(row), set())
        self.assertNotEqual(row["psi_memory_some_total_after"], "")

    def test_it_never_voids_or_waits_whatever_the_config_says(self):
        self.foreign = True
        self.h.rq = {10: 1.0}
        self.assertEqual(self.main(), 0)
        (row,) = self.rows()
        self.assertEqual((row["guard_mode"], row["outcome"], row["void_reason"], row["waited_s"]), ("record", "valid", "", "0.0"))
        self.assertFalse((self.recdir / G.VOID_FILE).exists())
        self.assertEqual(len(self.cmds), 1)

    def test_the_exit_code_passes_through_and_the_row_says_failed(self):
        self.rc = 7
        self.assertEqual(self.main(), 7)
        self.assertEqual(self.rows()[0]["outcome"], "failed")

    def test_a_signal_death_is_128_plus_the_signal(self):
        self.rc = -9
        self.assertEqual(self.main(), 137)

    def test_a_command_that_cannot_start_is_127_with_a_row(self):
        self.raises = FileNotFoundError("nope")
        self.assertEqual(self.main(), 127)
        self.assertEqual(self.rows()[0]["outcome"], "failed")

    def test_a_row_that_cannot_be_written_keeps_the_commands_exit_code(self):
        (self.recdir / G.RECORDS_FILE).mkdir()
        for rc in (0, 7):
            self.rc = rc
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(self.main(), rc)
            self.assertIn("the command ran, but its guard row was not written", err.getvalue())
            self.assertNotIn("cannot start", err.getvalue())
        self.assertEqual(len(self.cmds), 2)

    def test_a_guard_error_before_the_command_runs_is_not_hidden(self):
        (self.recdir / G.RECORDS_FILE).mkdir()
        with mock.patch.object(G, "gate", side_effect=RuntimeError("proc")), self.assertRaises(RuntimeError):
            self.main()
        self.assertEqual(self.cmds, [])

    def test_the_command_inherits_the_bench_lock_fd(self):
        saved = G._open_fds(G.BENCH_LOCK_FD)
        if saved:
            keep = os.dup(G.BENCH_LOCK_FD)
            self.addCleanup(os.close, keep)
            self.addCleanup(os.dup2, keep, G.BENCH_LOCK_FD)
        else:
            self.addCleanup(lambda: G._open_fds(G.BENCH_LOCK_FD) and os.close(G.BENCH_LOCK_FD))
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        os.dup2(w, G.BENCH_LOCK_FD)
        os.close(w)
        with mock.patch.object(G, "subprocess", subprocess):
            self.assertEqual(self.main(cmd=("sh", "-c", "echo held >&9")), 0)
        os.close(G.BENCH_LOCK_FD)
        self.assertEqual(os.read(r, 100), b"held\n")

    def test_rows_append_and_the_header_is_written_once(self):
        self.main()
        self.main()
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual((self.recdir / G.RECORDS_FILE).read_text().count("\tload_retry\t"), 1)

    def test_it_pins_the_runner_off_the_harness_cpus_and_needs_the_lock(self):
        self.main("--harness-cpu", "10", "--harness-cpu", "12")
        self.assertEqual(self.pinned, [{10, 12}])
        self.assertEqual(self.required, ["cpu_guard.py record"])

    def test_without_the_lock_nothing_runs(self):
        def refuse(prog):
            sys.exit("no lock")
        with self.assertRaises(SystemExit):
            G.record_main(["--recdir", str(self.recdir), "--", "echo"], pin=self.pinned.append, require=refuse)
        self.assertEqual((self.cmds, self.pinned), ([], []))

    def test_no_command_is_a_usage_error(self):
        with self.assertRaises(SystemExit):
            G.record_main(["--recdir", str(self.recdir)], pin=self.pinned.append, require=self.required.append)


class R1Guard(unittest.TestCase):
    """scripts/run_r1.sh in a sandbox repo with a stub harness: the argv is what it was before the
    guard (BASE's script), and every run leaves a guard row in its attempt directory. The real
    script, harness and bench lock are never touched; the sandbox has its own lock file."""
    BASE = "8639d3d"
    PLAN_CUT = 'PLAN=("${PLAN[@]:0:3}" "${PLAN[@]:540:2}")\n'

    def sandbox(self, script_text):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(d)])
        (d / "scripts").mkdir()
        for f in ("cpu_guard.py", "bench_lock_held.py", "bench_lock.sh"):
            (d / "scripts" / f).write_text((ROOT / "scripts" / f).read_text())
        (d / "config").mkdir()
        (d / "config" / "load_guard.json").write_text('{"window_s": 0.01, "poll_s": 5, "max_wait_s": 600, "thresholds": null}')
        bh_dir = d / "pipeline/engine/benchmark_harness"
        bh_dir.mkdir(parents=True)
        bh = bh_dir / "benchmark_harness"
        bh.write_text('#!/bin/sh\nprintf \'%s\\n\' "$@" | paste -sd" " >> "$STUB_ARGV"\n')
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

    def test_the_harness_argv_is_unchanged_and_each_run_has_a_guard_row(self):
        self.assertTrue(subprocess.run(["bash", "-n", str(ROOT / "scripts/run_r1.sh")]).returncode == 0)
        d0, r0, before = self.run_script(self.base_script())
        self.assertEqual(r0.returncode, 0, r0.stderr)
        d, r1, after = self.run_script((ROOT / "scripts/run_r1.sh").read_text())
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(len(after), 5)
        norm = lambda lines, sb: [re.sub(r"results/[^/ ]+/", "results/OUT/", x.replace(str(sb), "SB")) for x in lines]  # noqa: E731
        self.assertEqual(norm(after, d), norm(before, d0))
        out = next(d.glob("results/*-*-*"))
        rows = []
        for f in sorted(out.glob("R1*/*/attempt-1/guard_records.tsv")):
            lines = [ln.split("\t") for ln in f.read_text().splitlines()]
            self.assertEqual(len(lines), 2)
            rows.append(dict(zip(lines[0], lines[1])))
            self.assertEqual((rows[-1]["what"], rows[-1]["outcome"], rows[-1]["guard_mode"]), ("record", "valid", "record"))
            self.assertEqual(rows[-1]["tag"], f.parent.parent.relative_to(out).as_posix())
        self.assertEqual(len(rows), 5)
        self.assertIn("all rc=0", (out / "DONE").read_text())
        self.assertEqual((out / "index.tsv").read_text().count("\t0\t"), 5)

    def test_a_failing_harness_still_fails_the_run(self):
        d, r, _ = self.run_script((ROOT / "scripts/run_r1.sh").read_text(), harness="#!/bin/sh\nexit 3\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("rc=3", r.stdout)
        out = next(d.glob("results/*"))
        self.assertEqual((out / "index.tsv").read_text().count("\t3\t"), 5)
        self.assertFalse((out / "DONE").exists())
        self.assertEqual(len(list(out.glob("R1*/*/attempt-1/guard_records.tsv"))), 5)


class RealHost(unittest.TestCase):
    def test_gate_span_record_on_the_real_proc(self):
        gd = G.Guard(G.Config(0.01, 5, 600, None))
        self.assertEqual(len(gd.cpus), 16)
        g = gd.gate()
        rec = gd.record(g, gd.span(g))
        self.assertEqual(tuple(rec), G.GUARD_FIELDS)
        self.assertEqual(rec["guard_mode"], "record")
        float(rec["res_during_rq_ms"]), float(rec["res_during_stat_ms"])

    def test_fingerprint_carries_loadavg(self):
        self.assertRegex(R.system_fingerprint(10)["loadavg"], r"^\d+\.\d+ \d+\.\d+ \d+\.\d+$")



class ShapeOneInTheGuard(unittest.TestCase):
    """LG1 shape (i) through gate() and span(): the gate window answers to a_gate, the span to
    a_span + b T, so the same 20 ms of foreign rq time in the gate and 10 ms in the span are judged
    by different limits."""

    def run_once(self, a_gate, a_span):
        cfg = G.Config(0.1, 5, 0, {"rq": G.Limits(a_gate, a_span, 0.0), "stat": G.Limits(1e6, 1e6, 0.0)})
        h = FakeHost(self)
        h.rq = {9: 0.2}             # 20 ms over the 0.1 s gate window
        gd = h.guard(cfg)
        g = gd.gate()
        h.rq = {9: 0.01}            # 10 ms over a 1 s span
        h.sleep(1.0)
        sp = gd.span(g)
        return g.clear, sp.over, round(g.res.rq_ms, 3), round(sp.res.rq_ms, 3)

    def test_a_high_gate_a_and_a_low_span_a(self):
        self.assertEqual(self.run_once(50.0, 5.0), (True, True, 20.0, 10.0))

    def test_a_low_gate_a_and_a_high_span_a(self):
        self.assertEqual(self.run_once(5.0, 50.0), (False, False, 20.0, 10.0))

if __name__ == "__main__":
    unittest.main()
