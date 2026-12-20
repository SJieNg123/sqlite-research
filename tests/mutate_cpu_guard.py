"""Apply each mutation of scripts/cpu_guard.py, config/load_guard.json or a runner's use of the
guard, run tests.test_cpu_guard, restore. Every mutation must make the tests fail, and the
tests must pass without one.
Run from the repo root: python3 -I tests/mutate_cpu_guard.py"""
import os
import subprocess
import sys

GUARD = "scripts/cpu_guard.py"
CONFIG = "config/load_guard.json"
RUN = "run_experiment.py"
YCSB = "run_experiment_ycsb.py"
CAD = "cadence.py"
CADY = "cadence_ycsb.py"
CH = "churn.py"
CHY = "churn_ycsb.py"

VOID_ONE = ('if guard["void_reason"]:\n            return None\n        m = parse_metrics(r.stderr + "\\n" + r.stdout)\n'
            '        if m["first_query_us"] is None:\n            sys.stderr.write(f"  WARN no first_query in output')
VOID_BASE = ('if guard["void_reason"]:\n            return None\n        m = parse_metrics(r.stderr + "\\n" + r.stdout)\n'
             '        if m["first_query_us"] is None:\n            sys.stderr.write(f"  WARN no first_query (baseline)')
ATTACH_ONE = 'm["guard"] = guard\n        return m\n    except (subprocess.TimeoutExpired, FileNotFoundError) as e:\n        sys.stderr.write(f"  ERROR {e}'
ATTACH_BASE = 'm["guard"] = guard\n        return m\n    except (subprocess.TimeoutExpired, FileNotFoundError) as e:\n        sys.stderr.write(f"  ERROR baseline'
CAD_VOID = 'None if guard["void_reason"] else'

MUT = {
    "stime ignored in our own time":
        (GUARD, "own += ru.ru_utime + ru.ru_stime", "own += ru.ru_utime"),
    "utime ignored in our own time":
        (GUARD, "own += ru.ru_utime + ru.ru_stime", "own += ru.ru_stime"),
    "children's time not subtracted":
        (GUARD, "for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN):", "for who in (resource.RUSAGE_SELF,):"),
    "our own process's time not subtracted":
        (GUARD, "for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN):", "for who in (resource.RUSAGE_CHILDREN,):"),
    "own time not subtracted from the rq residual":
        (GUARD, "return Residual(rq - own_ms, busy - own_ms,", "return Residual(rq, busy - own_ms,"),
    "own time not subtracted from the stat residual":
        (GUARD, "return Residual(rq - own_ms, busy - own_ms,", "return Residual(rq - own_ms, busy,"),
    "a negative residual is clamped to 0":
        (GUARD, "return Residual(rq - own_ms, busy - own_ms,", "return Residual(max(0, rq - own_ms), max(0, busy - own_ms),"),
    "iowait counted as busy":
        (GUARD, "return total - v[3] - v[4], total", "return total - v[3], total"),
    "another schedstat field is read":
        (GUARD, "lambda f: int(f[7])", "lambda f: int(f[8])"),
    "schedstat version not checked":
        (GUARD, "if version not in SCHEDSTAT_VERSIONS:", "if False:"),
    "a CPU missing from /proc is accepted":
        (GUARD, "if set(out) != set(cpus):", "if False:"),
    "SMT siblings not measured":
        (GUARD, "cpus.update(_cpu_list(siblings))", "cpus.add(n)"),
    "the mask is hardcoded":
        (GUARD, "for n in _cpu_list(mask):", "for n in range(8, 16):"),
    "limit ignores the per-second part":
        (GUARD, "return a + b * T_s", "return a"),
    "limit ignores the constant part":
        (GUARD, "return a + b * T_s", "return b * T_s"),
    "the rq measure does not decide":
        (GUARD, 'return res.rq_ms > self.limit("rq", res.T_s) or res.stat_ms', "return res.stat_ms"),
    "the stat measure does not decide":
        (GUARD, ' or res.stat_ms > self.limit("stat", res.T_s)', ""),
    "a residual at its limit counts as load":
        (GUARD, 'return res.rq_ms > self.limit("rq", res.T_s)', 'return res.rq_ms >= self.limit("rq", res.T_s)'),
    "record mode reports enforce":
        (GUARD, 'return "record" if self.thresholds is None else "enforce"', 'return "enforce"'),
    "record mode voids like enforce with zero limits":
        (GUARD, "if self.thresholds is None:\n            return False", "if self.thresholds is None:\n            return res.rq_ms > 0 or res.stat_ms > 0"),
    "config: default wait 60 s":
        (CONFIG, '"max_wait_s": 600,', '"max_wait_s": 60,'),
    "config: default wait 6000 s":
        (CONFIG, '"max_wait_s": 600,', '"max_wait_s": 6000,'),
    "config: default poll 50 s":
        (CONFIG, '"poll_s": 5,', '"poll_s": 50,'),
    "config: default window 1 s":
        (CONFIG, '"window_s": 0.1,', '"window_s": 1,'),
    "config: shipped with thresholds set":
        (CONFIG, '"thresholds": null', '"thresholds": {"rq": {"a_ms": 1, "b_ms_per_s": 1}, "stat": {"a_ms": 1, "b_ms_per_s": 1}}'),
    "the default guard ignores the registered file":
        (GUARD, "self.cfg = cfg or load_config()", "self.cfg = cfg or Config(0.1, 5, 60, None)"),
    "the window does not let the scan's CPU time settle":
        (GUARD, "        self.sleep(SETTLE_S)\n", ""),
    "gate returns clear on timeout":
        (GUARD, "return Gate(not cfg.over(res),", "return Gate(True,"),
    "gate gives up one poll too late":
        (GUARD, "waited() + cfg.poll_s <= cfg.max_wait_s", "waited() <= cfg.max_wait_s"),
    "gate never waits":
        (GUARD, "while cfg.over(w[2]) and", "while False and"),
    "gate judges the first window, not the last":
        (GUARD, "            w = self._window()\n        s0, s1, res, threads, scan = w", "            self._window()\n        s0, s1, res, threads, scan = w"),
    "span starts at the start of the gate window":
        (GUARD, "res = residual(g.s1, self.sample())", "res = residual(g.s0, self.sample())"),
    "span never voids":
        (GUARD, "over = self.cfg.over(res)\n        threads", "over = False\n        threads"),
    "span is taken before the harness runs":
        (GUARD, "    out = launch()\n    sp = span(g)\n", "    sp = span(g)\n    out = launch()\n"),
    "the harness runs although the gate did not clear":
        (GUARD, "    if not g.clear:\n        log_void", "    if False:\n        log_void"),
    "a load_before void is not logged":
        (GUARD, '        log_void(recdir, what, tag, "load_before", g)\n', ""),
    "a load_during void is not logged":
        (GUARD, '    if sp.over:\n        log_void(recdir, what, tag, "load_during", g, sp)\n', ""),
    "the void line does not name the run":
        (GUARD, "\\t{what}\\t{tag}\\t{reason}", "\\t{what}\\t\\t{reason}"),
    "a load_during void line carries the gate's residuals":
        (GUARD, "(sp.res, sp.threads) if sp is not None else", "(g.res, sp.threads) if sp is not None else"),
    "load_before from the wrong snapshot (start of the window)":
        (GUARD, "load_before=g.s1.loadavg", "load_before=g.s0.loadavg"),
    "load_after from the gate's snapshot":
        (GUARD, "f.update(load_after=a1.loadavg", "f.update(load_after=g.s1.loadavg"),
    "the after window is the gate's window":
        (GUARD, "ma, xa = util(a0, a1)", "ma, xa = util(g.s0, g.s1)"),
    "the after window is taken for a load_before void":
        (GUARD, '            return f\n        a0 = self.sample()', '        a0 = self.sample()'),
    "load_during is not written to the record":
        (GUARD, 'void_reason="load_during" if sp.over else "")', 'void_reason="")'),
    "explanation: our own process tree is dropped":
        (GUARD, 'if q is None or p["ticks"] <= q["ticks"]:', 'if q is None or p["ticks"] <= q["ticks"] or ours(pid):'),
    "explanation: our own threads are not marked own":
        (GUARD, '"own" if ours(pid) else _user(p["uid"])', '_user(p["uid"])'),
    "a thread name is decoded strictly":
        (GUARD, '.decode("utf-8", "replace")', '.decode("utf-8")'),
    "explanation: idle threads are listed":
        (GUARD, 'if q is None or p["ticks"] <= q["ticks"]', 'if q is None'),
    "explanation: threads on other CPUs are listed":
        (GUARD, 'if p["cpu"] in cpus or q["cpu"] in cpus:', 'if True:'),
    "explanation: the CPU at the first scan is ignored":
        (GUARD, 'if p["cpu"] in cpus or q["cpu"] in cpus:', 'if p["cpu"] in cpus:'),
    "explanation: only the process-level stat is scanned":
        (GUARD, 'tasks = list((d / "task").iterdir())', 'tasks = [d]'),
    "explanation threads decide the gate":
        (GUARD, "return Gate(not cfg.over(res),", "return Gate(not cfg.over(res) and not threads,"),
    "enforce mode accepts an affinity off the measurement CPUs":
        (GUARD, 'if self.cfg.mode == "enforce" and not self.affinity_ok:', "if False:"),
    "record mode exits on an affinity off the measurement CPUs":
        (GUARD, 'if self.cfg.mode == "enforce" and not self.affinity_ok:', "if not self.affinity_ok:"),
    "affinity_ok is always 1":
        (GUARD, "self.affinity_ok = set(affinity(0)) <= set(self.cpus)", "self.affinity_ok = True"),
    "a record without a span is always load_before":
        (GUARD, 'f["void_reason"] = "" if g.clear else "load_before"', 'f["void_reason"] = "load_before"'),
    "steal is not busy":
        (GUARD, "v = [int(x) for x in f[1:9]]", "v = [int(x) for x in f[1:8]]"),
    "guest is counted twice":
        (GUARD, "v = [int(x) for x in f[1:9]]", "v = [int(x) for x in f[1:11]]"),
    "irq and softirq are not busy":
        (GUARD, "return total - v[3] - v[4], total", "return total - v[3] - v[4] - v[5] - v[6], total"),
    "nice is not busy":
        (GUARD, "return total - v[3] - v[4], total", "return total - v[3] - v[4] - v[1], total"),
    "gate gives up one poll early":
        (GUARD, "waited() + cfg.poll_s <= cfg.max_wait_s", "waited() + cfg.poll_s < cfg.max_wait_s"),
    "cadence: the warmer is not killed":
        (CAD, "    try:\n        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)\n    except ProcessLookupError:\n        pass\n    try:\n        proc.wait(timeout=timeout_s)",
         "    try:\n        proc.wait(timeout=timeout_s)"),
    "ycsb cadence: the warmer is not killed":
        (CADY, "    try:\n        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)\n    except ProcessLookupError:\n        pass\n    try:\n        proc.wait(timeout=timeout_s)",
         "    try:\n        proc.wait(timeout=timeout_s)"),
    "cadence: no wait after the kill":
        (CAD, "        proc.wait(timeout=timeout_s)\n    except subprocess.TimeoutExpired:", "        pass\n    except subprocess.TimeoutExpired:"),
    "ycsb cadence: no wait after the kill":
        (CADY, "        proc.wait(timeout=timeout_s)\n    except subprocess.TimeoutExpired:", "        pass\n    except subprocess.TimeoutExpired:"),
    "cadence: no SIGKILL for a warmer that ignores SIGTERM":
        (CAD, "signal.SIGKILL", "signal.SIGTERM"),
    "cadence: the warmer is not stopped after its probes":
        (CAD, "            if proc:\n                _stop_warmer(proc)\n", "            if proc:\n                pass\n"),
    "ycsb cadence: the warmer is not stopped after its probes":
        (CADY, "            if proc:\n                _stop_warmer(proc)\n", "            if proc:\n                pass\n"),
    "run_one keeps a void run":
        (RUN, VOID_ONE, VOID_ONE.replace('if guard["void_reason"]:', "if r is None:")),
    "run_baseline keeps a void run":
        (RUN, VOID_BASE, VOID_BASE.replace('if guard["void_reason"]:', "if r is None:")),
    "ycsb run_one keeps a void run":
        (YCSB, VOID_ONE, VOID_ONE.replace('if guard["void_reason"]:', "if r is None:")),
    "ycsb run_baseline keeps a void run":
        (YCSB, VOID_BASE, VOID_BASE.replace('if guard["void_reason"]:', "if r is None:")),
    "cadence probe keeps a load_during void":
        (CAD, CAD_VOID, "None if r is None else"),
    "ycsb cadence probe keeps a load_during void":
        (CADY, CAD_VOID, "None if r is None else"),
    "run_one is not guarded":
        (RUN, 'cpu_guard.guarded(lambda: _harness(cmd), recdir, "run_one", tag)', '_harness(cmd), dict.fromkeys(cpu_guard.GUARD_FIELDS, "")'),
    "run_baseline is not guarded":
        (RUN, 'cpu_guard.guarded(lambda: _harness(cmd), recdir, "run_baseline", tag)', '_harness(cmd), dict.fromkeys(cpu_guard.GUARD_FIELDS, "")'),
    "ycsb run_one is not guarded":
        (YCSB, 'cpu_guard.guarded(lambda: _harness(cmd), recdir, "run_one", tag)', '_harness(cmd), dict.fromkeys(cpu_guard.GUARD_FIELDS, "")'),
    "ycsb run_baseline is not guarded":
        (YCSB, 'cpu_guard.guarded(lambda: _harness(cmd), recdir, "run_baseline", tag)', '_harness(cmd), dict.fromkeys(cpu_guard.GUARD_FIELDS, "")'),
    "cadence probe is not guarded":
        (CAD, 'R.cpu_guard.guarded(launch, recdir, "cadence_probe", tag)', 'launch(), dict.fromkeys(R.cpu_guard.GUARD_FIELDS, "")'),
    "ycsb cadence probe is not guarded":
        (CADY, 'R.cpu_guard.guarded(launch, recdir, "cadence_probe", tag)', 'launch(), dict.fromkeys(R.cpu_guard.GUARD_FIELDS, "")'),
    "cadence probe: the cache drop runs before the gate":
        (CAD, "    def launch():\n        subprocess.run([R.DROP_CACHES], check=True, timeout=120)\n", "    subprocess.run([R.DROP_CACHES], check=True, timeout=120)\n\n    def launch():\n"),
    "ycsb cadence probe: the cache drop runs before the gate":
        (CADY, "    def launch():\n        subprocess.run([R.DROP_CACHES], check=True, timeout=120)\n", "    subprocess.run([R.DROP_CACHES], check=True, timeout=120)\n\n    def launch():\n"),
    "run_one drops the tag":
        (RUN, 'recdir, "run_one", tag)', 'recdir, "run_one")'),
    "run_baseline drops the tag":
        (RUN, 'recdir, "run_baseline", tag)', 'recdir, "run_baseline")'),
    "ycsb run_one drops the tag":
        (YCSB, 'recdir, "run_one", tag)', 'recdir, "run_one")'),
    "ycsb run_baseline drops the tag":
        (YCSB, 'recdir, "run_baseline", tag)', 'recdir, "run_baseline")'),
    "cadence probe drops the tag":
        (CAD, 'recdir, "cadence_probe", tag)', 'recdir, "cadence_probe")'),
    "ycsb cadence probe drops the tag":
        (CADY, 'recdir, "cadence_probe", tag)', 'recdir, "cadence_probe")'),
    "run_one does not attach the load record":
        (RUN, ATTACH_ONE, ATTACH_ONE.replace('m["guard"] = guard\n        ', "")),
    "run_baseline does not attach the load record":
        (RUN, ATTACH_BASE, ATTACH_BASE.replace('m["guard"] = guard\n        ', "")),
    "ycsb run_one does not attach the load record":
        (YCSB, ATTACH_ONE, ATTACH_ONE.replace('m["guard"] = guard\n        ', "")),
    "ycsb run_baseline does not attach the load record":
        (YCSB, ATTACH_BASE, ATTACH_BASE.replace('m["guard"] = guard\n        ', "")),
    "guard columns dropped from the raw.csv row":
        (RUN, '**system_fingerprint(cpu),\n            **m["guard"]}', "**system_fingerprint(cpu)}"),
    "guard columns dropped from the raw.csv header":
        (RUN, '"loadavg", *cpu_guard.GUARD_FIELDS]', '"loadavg"]'),
    "ycsb: guard columns dropped from the raw.csv row":
        (YCSB, '**system_fingerprint(cpu), **m["guard"]}', "**system_fingerprint(cpu)}"),
    "ycsb: guard columns dropped from the raw.csv header":
        (YCSB, '"loadavg",\n            *cpu_guard.GUARD_FIELDS]', '"loadavg"]'),
    "cadence: guard columns dropped from the rows":
        (CAD, "*(guard[k] for k in R.cpu_guard.GUARD_FIELDS)))", "))"),
    "ycsb cadence: guard columns dropped from the rows":
        (CADY, "*(guard[k] for k in R.cpu_guard.GUARD_FIELDS)))", "))"),
    "cadence: guard columns dropped from the header":
        (CAD, '"delivery_pct", *R.cpu_guard.GUARD_FIELDS]', '"delivery_pct"]'),
    "ycsb cadence: guard columns dropped from the header":
        (CADY, '"delivery_pct", *R.cpu_guard.GUARD_FIELDS]', '"delivery_pct"]'),
    "cadence: a void probe gets a row":
        (CAD, "                if m is None:\n                    continue\n", "                m = m or {'first_query_us': 0.0, 'delivery_pct': None}\n"),
    "ycsb cadence: a void probe gets a row":
        (CADY, "                if m is None:\n                    continue\n", "                m = m or {'first_query_us': 0.0, 'delivery_pct': None}\n"),
    "pin_runner: the SMT siblings of the harness CPUs are not excluded":
        (GUARD, "target = (set(affinity(0)) & measured) - drop", "target = (set(affinity(0)) & measured) - (drop & harness)"),
    "pin_runner: the harness CPUs are not excluded":
        (GUARD, "target = (set(affinity(0)) & measured) - drop", "target = (set(affinity(0)) & measured) - (drop - harness)"),
    "pin_runner: the target is not limited to the measurement CPUs":
        (GUARD, "target = (set(affinity(0)) & measured) - drop", "target = set(affinity(0)) - drop"),
    "pin_runner: an empty target is accepted":
        (GUARD, "    if not target:\n        sys.exit(f\"cpu_guard: no CPU", "    if False:\n        sys.exit(f\"cpu_guard: no CPU"),
    "pin_runner: the target is not applied":
        (GUARD, "    setaffinity(0, target)\n    return target", "    return target"),
    "the record does not carry runner_cpus":
        (GUARD, "runner_cpus=_cpu_ranges(self.affinity(0))", 'runner_cpus=""'),
    "run_experiment run: the runner is not pinned":
        (RUN, "        require_bench_lock()\n        cpu_guard.pin_runner({args.cpu})\n", "        require_bench_lock()\n"),
    "run_experiment regen: the runner is not pinned":
        (RUN, "        return 0\n    require_bench_lock()\n    cpu_guard.pin_runner({args.cpu})\n", "        return 0\n    require_bench_lock()\n"),
    "ycsb run: the runner is not pinned":
        (YCSB, "        require_bench_lock()\n        cpu_guard.pin_runner({args.cpu})\n", "        require_bench_lock()\n"),
    "ycsb regen: the runner is not pinned":
        (YCSB, "        return 0\n    require_bench_lock()\n    cpu_guard.pin_runner({args.cpu})\n", "        return 0\n    require_bench_lock()\n"),
    "cadence: the runner is not pinned":
        (CAD, "    R.cpu_guard.pin_runner({_HARNESS_ARGS.cpu})\n", ""),
    "ycsb cadence: the runner is not pinned":
        (CADY, "    R.cpu_guard.pin_runner({_HARNESS_ARGS.cpu})\n", ""),
    "churn: the runner is not pinned":
        (CH, "    R.cpu_guard.pin_runner({_HARNESS_ARGS.cpu})\n", ""),
    "aging: the runner is not pinned":
        (CH, "    R.cpu_guard.pin_runner({_AGING_ARGS.cpu})\n", ""),
    "ycsb churn: the runner is not pinned":
        (CHY, "    R.cpu_guard.pin_runner({_HARNESS_ARGS.cpu})\n    workdir.mkdir(parents=True, exist_ok=True)\n    R.write_fingerprint(out, \"start\")\n    chunks",
         "    workdir.mkdir(parents=True, exist_ok=True)\n    R.write_fingerprint(out, \"start\")\n    chunks"),
    "ycsb aging: the runner is not pinned":
        (CHY, "    R.cpu_guard.pin_runner({_HARNESS_ARGS.cpu})\n    workdir.mkdir(parents=True, exist_ok=True)\n    R.write_fingerprint(out, \"start\")\n    evo_rows",
         "    workdir.mkdir(parents=True, exist_ok=True)\n    R.write_fingerprint(out, \"start\")\n    evo_rows"),
    "run_experiment run: the pin comes before the lock check":
        (RUN, "        require_bench_lock()\n        cpu_guard.pin_runner({args.cpu})\n", "        cpu_guard.pin_runner({args.cpu})\n        require_bench_lock()\n"),
}


def tests():
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")   # a same-size mutation in the same second would reuse a stale .pyc
    return subprocess.run([sys.executable, "-m", "unittest", "tests.test_cpu_guard"], capture_output=True, text=True, env=env)


def main():
    if tests().returncode != 0:
        sys.exit("the tests fail without any mutation, so a failure under a mutation would prove nothing")
    missed = 0
    for name, (path, old, new) in MUT.items():
        orig = open(path).read()
        assert orig.count(old) == 1, (name, old, orig.count(old))
        try:
            open(path, "w").write(orig.replace(old, new))
            r = tests()
        finally:
            open(path, "w").write(orig)
        tail = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else ""
        missed += r.returncode == 0
        print(f"{'MISSED' if r.returncode == 0 else 'caught'}  {name}: {tail}")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
