"""Apply each mutation of scripts/cpu_guard.py, config/load_guard.json or a runner's use of the
guard, run tests.test_cpu_guard, restore. Every mutation must make the tests fail, and the
tests must pass without one.
Run from the repo root: python3 -I tests/mutate_cpu_guard.py [name-prefix ...]"""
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
R1 = "scripts/run_r1.sh"

VOID_ONE = ('if guard["void_reason"]:\n            return cpu_guard.void_outcome(r, guard)\n        m = parse_metrics(r.stderr + "\\n" + r.stdout)\n'
            '        if m["first_query_us"] is None:\n            sys.stderr.write(f"  WARN no first_query in output')
VOID_BASE = ('if guard["void_reason"]:\n            return cpu_guard.void_outcome(r, guard)\n        m = parse_metrics(r.stderr + "\\n" + r.stdout)\n'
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
        (GUARD, "for n in sorted(lock_cpus(lock_sh)):", "for n in range(8, 16):"),
    "span limit ignores the per-second part":
        (GUARD, "self.thresholds[m].a_span_ms + self.thresholds[m].b_ms_per_s * res.T_s", "self.thresholds[m].a_span_ms"),
    "span limit ignores the constant part":
        (GUARD, "self.thresholds[m].a_span_ms + self.thresholds[m].b_ms_per_s * res.T_s", "self.thresholds[m].b_ms_per_s * res.T_s"),
    "span limit uses the gate's a":
        (GUARD, "self.thresholds[m].a_span_ms + self.thresholds[m].b_ms_per_s * res.T_s", "self.thresholds[m].a_gate_ms + self.thresholds[m].b_ms_per_s * res.T_s"),
    "gate limit uses the span's a":
        (GUARD, 'return any(getattr(res, f"{m}_ms") > self.thresholds[m].a_gate_ms for m in MEASURES)',
         'return any(getattr(res, f"{m}_ms") > self.thresholds[m].a_span_ms for m in MEASURES)'),
    "gate limit adds b times the window":
        (GUARD, 'return any(getattr(res, f"{m}_ms") > self.thresholds[m].a_gate_ms for m in MEASURES)',
         'return any(getattr(res, f"{m}_ms") > self.thresholds[m].a_gate_ms + self.thresholds[m].b_ms_per_s * res.T_s for m in MEASURES)'),
    "the gate judges only rq":
        (GUARD, 'return any(getattr(res, f"{m}_ms") > self.thresholds[m].a_gate_ms for m in MEASURES)',
         'return any(getattr(res, f"{m}_ms") > self.thresholds[m].a_gate_ms for m in ("rq",))'),
    "the span judges only stat":
        (GUARD, "                   for m in MEASURES)\n", '                   for m in ("stat",))\n'),
    "a gate residual at its limit counts as load":
        (GUARD, 'getattr(res, f"{m}_ms") > self.thresholds[m].a_gate_ms', 'getattr(res, f"{m}_ms") >= self.thresholds[m].a_gate_ms'),
    "a span residual at its limit counts as load":
        (GUARD, 'return any(getattr(res, f"{m}_ms") > self.thresholds[m].a_span_ms', 'return any(getattr(res, f"{m}_ms") >= self.thresholds[m].a_span_ms'),
    "the earlier threshold format is accepted":
        (GUARD, "or set(th[m]) != set(LIMIT_KEYS) or", "or not set(th[m]) & set(LIMIT_KEYS + ('a_ms',)) or"),
    "the gate's wait loop judges with the span limit":
        (GUARD, "while cfg.gate_over(w[2]) and", "while cfg.span_over(w[2]) and"),
    "only stat's inner keys are checked":
        (GUARD, "or not all(map(_limit_value, th[m].values()))\n                for m in MEASURES):", "or not all(map(_limit_value, th[m].values()))\n                for m in (\"stat\",)):"),
    "a span takes rq's b for both measures":
        (GUARD, "self.thresholds[m].a_span_ms + self.thresholds[m].b_ms_per_s * res.T_s", "self.thresholds[m].a_span_ms + self.thresholds[\"rq\"].b_ms_per_s * res.T_s"),
    "threshold values are not checked":
        (GUARD, " or not all(map(_limit_value, th[m].values()))", ""),
    "NaN and Infinity are limits":
        (GUARD, "and math.isfinite(v) and v >= 0", "and v == v and v >= 0 or v != v"),
    "a negative limit is accepted":
        (GUARD, "and math.isfinite(v) and v >= 0", "and math.isfinite(v)"),
    "a bool is a limit":
        (GUARD, "and not isinstance(v, bool) and", "and"),
    "a string is a limit":
        (GUARD, "return isinstance(v, (int, float)) and", "return isinstance(v, (int, float, str)) and"),
    "a key twice is accepted":
        (GUARD, "    if len(keys) != len(set(keys)):\n", "    if False:\n"),
    "a file without thresholds is record mode":
        (GUARD, '    if "thresholds" not in d:\n', '    d.setdefault("thresholds", None)\n    if False:\n'),
    "an extra measure is accepted":
        (GUARD, "set(th) != set(MEASURES)", "not set(MEASURES) <= set(th)"),
    "record mode reports enforce":
        (GUARD, 'return "record" if self.thresholds is None else "enforce"', 'return "enforce"'),
    "record mode voids like enforce with zero limits":
        (GUARD, [('if self.thresholds is None:\n            return False\n        return any(getattr(res, f"{m}_ms") > self.thresholds[m].a_gate_ms', 'if self.thresholds is None:\n            return res.rq_ms > 0 or res.stat_ms > 0\n        return any(getattr(res, f"{m}_ms") > self.thresholds[m].a_gate_ms')], None),
    "config: shipped with a wait limit again":
        (CONFIG, '"max_wait_s": null,', '"max_wait_s": 600,'),
    "a waiting gate writes no status":
        (GUARD, '                self.status("gate waiting", since, waited(), w)\n', ''),
    "status every 50 minutes":
        (GUARD, 'STATUS_EVERY_S = 300', 'STATUS_EVERY_S = 3000'),
    "no line when the wait ends":
        (GUARD, '            self.status("gate clear" if', '            None and self.status("gate clear" if'),
    "status goes only to stderr":
        (GUARD, '        if self.status_path:\n', '        if False:\n'),
    "the status file is not read from the environment":
        (GUARD, 'os.environ.get("LOAD_GUARD_STATUS")', 'None'),
    "a gate that gives up says clear":
        (GUARD, '"gate clear" if not cfg.gate_over(w[2]) else "gate gave up"', '"gate clear"'),
    "no line when a gate gives up":
        (GUARD, '            self.status("gate clear" if', '            cfg.gate_over(w[2]) or self.status("gate clear" if'),
    "status names pid 0":
        (GUARD, 'f"pid={os.getpid()}"', 'f"pid=0"'),
    "status prints rq as stat":
        (GUARD, 'f"stat_ms={res.stat_ms:.1f}"', 'f"stat_ms={res.rq_ms:.1f}"'),
    "status not on stderr":
        (GUARD, '        sys.stderr.write("  " + line)\n', ''),
    "status names the user":
        (GUARD, '{_category(t, scan)}', '{t[\'user\']}'),
    "status keeps control characters":
        (GUARD, ':{_clean(t[\'comm\'])}:', ':{t[\'comm\']}:'),
    "a status file that cannot be written fails the run":
        (GUARD, '            except OSError as e:\n', '            except ZeroDivisionError as e:\n'),
    "no line when a wait is interrupted":
        (GUARD, '                self.status("gate interrupted", since, waited(), w)\n', '                pass\n'),
    "status threads unsorted":
        (GUARD, 'for t in sorted(w[3], key=lambda t: -t["share"])[:5])', 'for t in w[3][:5])'),
    "status lists every thread":
        (GUARD, 'for t in sorted(w[3], key=lambda t: -t["share"])[:5])', 'for t in sorted(w[3], key=lambda t: -t["share"]))'),
    "a null max_wait is refused":
        (GUARD, '    if d.get("max_wait_s", 0) is None:\n        d["max_wait_s"] = math.inf\n', ''),
    "a null max_wait means no wait":
        (GUARD, 'd["max_wait_s"] = math.inf', 'd["max_wait_s"] = 0'),
    "config: default poll 50 s":
        (CONFIG, '"poll_s": 5,', '"poll_s": 50,'),
    "config: default window 1 s":
        (CONFIG, '"window_s": 0.1,', '"window_s": 1,'),
    "config: shipped with thresholds set":
        (CONFIG, '"thresholds": null', '"thresholds": {"rq": {"a_gate_ms": 1, "a_span_ms": 1, "b_ms_per_s": 1}, "stat": {"a_gate_ms": 1, "a_span_ms": 1, "b_ms_per_s": 1}}'),
    "the default guard ignores the registered file":
        (GUARD, "self.cfg = cfg or load_config()", "self.cfg = cfg or Config(0.1, 5, 60, None)"),
    "the window does not let the scan's CPU time settle":
        (GUARD, "        self.sleep(SETTLE_S)\n", ""),
    "gate returns clear on timeout":
        (GUARD, "return Gate(not cfg.gate_over(res),", "return Gate(True,"),
    "gate gives up one poll too late":
        (GUARD, "waited() + cfg.poll_s <= cfg.max_wait_s", "waited() <= cfg.max_wait_s"),
    "gate never waits":
        (GUARD, "while cfg.gate_over(w[2]) and", "while False and"),
    "gate judges the first window, not the last":
        (GUARD, "            w = self._window()\n        s0, s1, res, threads, scan = w", "            self._window()\n        s0, s1, res, threads, scan = w"),
    "span starts at the start of the gate window":
        (GUARD, "res = residual(g.s1, end)", "res = residual(g.s0, end)"),
    "span never voids":
        (GUARD, "over = self.cfg.span_over(res)\n        threads", "over = False\n        threads"),
    "span is taken before the harness runs":
        (GUARD, [("    try:\n        out = launch()\n", "    sp = span(g)\n    try:\n        out = launch()\n"), ("    sp = span(g)\n    if sp.over:", "    if sp.over:")], None),
    "the harness runs although the gate did not clear":
        (GUARD, "    if not g.clear:\n        log_void", "    if False:\n        log_void"),
    "a load_before void is not logged":
        (GUARD, '        log_void(recdir, what, tag, "load_before", g, load_retry=load_retry)\n', ""),
    "a load_during void is not logged":
        (GUARD, '    if sp.over:\n        log_void(recdir, what, tag, "load_during", g, sp, load_retry)\n', ""),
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
        (GUARD, "return Gate(not cfg.gate_over(res),", "return Gate(not cfg.gate_over(res) and not threads,"),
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
    "pressure: the fields are not guard fields":
        (GUARD, 'GUARD_FIELDS = ("guard_mode", "affinity_ok", "runner_cpus", "load_before", "load_after",', 'GUARD_FIELDS0 = ("guard_mode", "affinity_ok", "runner_cpus", "load_before", "load_after",'),
    "pressure: the psi fields are left out of GUARD_FIELDS":
        (GUARD, '"waited_s", "void_reason", *PSI_FIELDS, "memavail_kb_before", "memavail_kb_after")', '"waited_s", "void_reason", "memavail_kb_before", "memavail_kb_after")'),
    "pressure: the before fields are not recorded":
        (GUARD, '        f.update(_pressure_fields(g.s1, "before"))\n', ""),
    "pressure: the after fields are not recorded":
        (GUARD, '        f.update(_pressure_fields(sp.end, "after"))\n', ""),
    "pressure: after is the sample taken before the run":
        (GUARD, '_pressure_fields(sp.end, "after")', '_pressure_fields(g.s1, "after")'),
    "pressure: after is the window taken after the span":
        (GUARD, '_pressure_fields(sp.end, "after")', '_pressure_fields(a1, "after")'),
    "pressure: before is the span end":
        (GUARD, '_pressure_fields(g.s1, "before")', '_pressure_fields(g.s0, "before")'),
    "pressure: the psi is not read":
        (GUARD, "psi=_pressure(self.proc), memavail_kb", "psi={}, memavail_kb"),
    "pressure: MemAvailable is not read":
        (GUARD, "memavail_kb=_memavail_kb(self.proc))", 'memavail_kb="")'),
    "pressure: the full lines are not read":
        (GUARD, "PSI_KINDS = (\"some\", \"full\")\nPSI_FIELDS", "PSI_KINDS = (\"some\", \"full\")\nPSI_KINDS_ = (\"some\",)\nPSI_FIELDS") if False else
        (GUARD, "if f and f[0] in PSI_KINDS:", 'if f and f[0] == "some":'),
    "pressure: avg10 is read as the total":
        (GUARD, 'for m in ("avg10", "total"):\n                    if m in kv:\n                        out[f"{r}_{f[0]}_{m}"] = kv[m]', 'for m in ("avg10", "total"):\n                    if m in kv:\n                        out[f"{r}_{f[0]}_{m}"] = kv["avg10"]'),
    "pressure: a missing pressure file crashes":
        (GUARD, '            text = (proc / "pressure" / r).read_text()\n        except OSError:\n            continue', '            text = (proc / "pressure" / r).read_text()\n        except ZeroDivisionError:\n            continue'),
    "pressure: a missing meminfo crashes":
        (GUARD, "    except OSError:\n        pass\n    return \"\"", "    except ZeroDivisionError:\n        pass\n    return \"\""),
    "pressure: a load_before void fills the after fields":
        (GUARD, "        if sp is None:\n            f[\"void_reason\"] = \"\" if g.clear else \"load_before\"\n            return f", "        if sp is None:\n            f[\"void_reason\"] = \"\" if g.clear else \"load_before\"\n            f.update(_pressure_fields(g.s1, \"after\"))\n            return f"),
    "pressure: a high pressure voids the run":
        (GUARD, "        return Span(res, over, threads, end)", "        return Span(res, over or float(end.psi.get(\"memory_some_avg10\", 0) or 0) > 50, threads, end)"),
    "retry: no retries (run_passes)":
        (GUARD, "    pending = list(jobs)\n    for retry in range(MAX_LOAD_RETRIES + 1):", "    pending = list(jobs)\n    for retry in range(1):"),
    "retry: unlimited retries (run_passes)":
        (GUARD, "    pending = list(jobs)\n    for retry in range(MAX_LOAD_RETRIES + 1):", "    pending = list(jobs)\n    for retry in range(50):"),
    "retry: one retry too many (run_passes)":
        (GUARD, "    pending = list(jobs)\n    for retry in range(MAX_LOAD_RETRIES + 1):", "    pending = list(jobs)\n    for retry in range(MAX_LOAD_RETRIES + 2):"),
    "retry: a failure is retried like a load void (run_passes)":
        (GUARD, "            if m is LOAD_VOID:\n                voided.append(job)\n            elif m is not None:", "            if not m:\n                voided.append(job)\n            elif m is not None:"),
    "retry: a voided job is dropped from the next pass (run_passes)":
        (GUARD, "        pending = voided\n", "        pending = []\n"),
    "retry: a retried job is emitted with retry 0":
        (GUARD, "elif m is not None:\n                emit(job, m, retry)", "elif m is not None:\n                emit(job, m, 0)"),
    "retry: a job that came back valid is run again":
        (GUARD, "            elif m is not None:\n                emit(job, m, retry)", "            elif m is not None:\n                emit(job, m, retry)\n                voided.append(job)"),
    "retry: no retries (inline)":
        (GUARD, "    for retry in range(MAX_LOAD_RETRIES + 1):\n        m = attempt(retry)", "    for retry in range(1):\n        m = attempt(retry)"),
    "retry: unlimited retries (inline)":
        (GUARD, "    for retry in range(MAX_LOAD_RETRIES + 1):\n        m = attempt(retry)", "    for retry in range(50):\n        m = attempt(retry)"),
    "retry: a failure is retried (inline)":
        (GUARD, "        if m is not LOAD_VOID:\n            return m, retry", "        if m:\n            return m, retry"),
    "retry: LOAD_VOID is truthy":
        (GUARD, "    def __bool__(self):\n        return False", "    def __bool__(self):\n        return True"),
    "retry: the void log has no retry number":
        (GUARD, '{fmt_threads(threads)}\\t{load_retry}\\n")', '{fmt_threads(threads)}\\t0\\n")'),
    "retry: guarded does not pass the retry to a load_before void":
        (GUARD, 'log_void(recdir, what, tag, "load_before", g, load_retry=load_retry)', 'log_void(recdir, what, tag, "load_before", g)'),
    "retry: guarded does not pass the retry to a load_during void":
        (GUARD, 'log_void(recdir, what, tag, "load_during", g, sp, load_retry)', 'log_void(recdir, what, tag, "load_during", g, sp)'),
    "retry: run_one returns None for a load void":
        (RUN, VOID_ONE, VOID_ONE.replace("return cpu_guard.void_outcome(r, guard)", "return None")),
    "retry: run_baseline returns None for a load void":
        (RUN, VOID_BASE, VOID_BASE.replace("return cpu_guard.void_outcome(r, guard)", "return None")),
    "retry: ycsb run_one returns None for a load void":
        (YCSB, VOID_ONE, VOID_ONE.replace("return cpu_guard.void_outcome(r, guard)", "return None")),
    "retry: ycsb run_baseline returns None for a load void":
        (YCSB, VOID_BASE, VOID_BASE.replace("return cpu_guard.void_outcome(r, guard)", "return None")),
    "retry: run_one returns LOAD_VOID for a failure":
        (RUN, 'sys.stderr.write(f"  WARN no first_query in output:\\n{r.stderr[-400:]}\\n")\n            return None', 'sys.stderr.write(f"  WARN no first_query in output:\\n{r.stderr[-400:]}\\n")\n            return cpu_guard.LOAD_VOID'),
    "retry: ycsb run_baseline returns LOAD_VOID for a failure":
        (YCSB, 'sys.stderr.write(f"  WARN no first_query (baseline):\\n{r.stderr[-400:]}\\n")\n            return None', 'sys.stderr.write(f"  WARN no first_query (baseline):\\n{r.stderr[-400:]}\\n")\n            return cpu_guard.LOAD_VOID'),
    "retry: cmd_run treats a load void as a failure":
        (RUN, "lambda job, retry: job[0](load_retry=retry),", "lambda job, retry: job[0](load_retry=retry) or None,"),
    "retry: ycsb cmd_run treats a load void as a failure":
        (YCSB, "lambda job, retry: job[0](load_retry=retry),", "lambda job, retry: job[0](load_retry=retry) or None,"),
    "retry: cmd_run does not pass the retry number to the run":
        (RUN, "lambda job, retry: job[0](load_retry=retry),", "lambda job, retry: job[0](),"),
    "retry: ycsb cmd_run does not pass the retry number to the run":
        (YCSB, "lambda job, retry: job[0](load_retry=retry),", "lambda job, retry: job[0](),"),
    "retry: cmd_run does not record the retry number in the row":
        (RUN, "emit(m, *job[1], load_retry=retry, **job[2]))", "emit(m, *job[1], **job[2]))"),
    "retry: ycsb cmd_run does not record the retry number in the row":
        (YCSB, "emit(m, *job[1], load_retry=retry, **job[2]))", "emit(m, *job[1], **job[2]))"),
    "retry: raw_row drops the load_retry column":
        (RUN, '"load_retry": load_retry, **m["guard"]}', '**m["guard"]}'),
    "retry: ycsb raw_row drops the load_retry column":
        (YCSB, '"load_retry": load_retry, **m["guard"]}', '**m["guard"]}'),
    "retry: the raw.csv header drops load_retry":
        (RUN, '"loadavg", "load_retry", *cpu_guard.GUARD_FIELDS]', '"loadavg", *cpu_guard.GUARD_FIELDS]'),
    "retry: churn does not retry inline":
        (CH, "m, used = R.cpu_guard.retry_inline(lambda retry: fn(rep, retry))", "m, used = fn(rep, 0), 0"),
    "retry: ycsb churn does not retry inline":
        (CHY, "m, used = R.cpu_guard.retry_inline(lambda retry: fn(rep, retry))", "m, used = fn(rep, 0), 0"),
    "retry: churn does not pass the retry number":
        (CH, "m, used = R.cpu_guard.retry_inline(lambda retry: fn(rep, retry))", "m, used = R.cpu_guard.retry_inline(lambda retry: fn(rep, 0))"),
    "retry: churn does not count the retries":
        (CH, "        retries += used\n", ""),
    "retry: ycsb churn does not count the retries":
        (CHY, "        retries += used\n", ""),
    "run_one is not guarded":
        (RUN, 'cpu_guard.guarded(lambda: _harness(cmd), recdir, "run_one", tag, load_retry, ok=_has_first_query)', '_harness(cmd), dict.fromkeys(cpu_guard.GUARD_FIELDS, "")'),
    "run_baseline is not guarded":
        (RUN, 'cpu_guard.guarded(lambda: _harness(cmd), recdir, "run_baseline", tag, load_retry, ok=_has_first_query)', '_harness(cmd), dict.fromkeys(cpu_guard.GUARD_FIELDS, "")'),
    "ycsb run_one is not guarded":
        (YCSB, 'cpu_guard.guarded(lambda: _harness(cmd), recdir, "run_one", tag, load_retry, ok=_has_first_query)', '_harness(cmd), dict.fromkeys(cpu_guard.GUARD_FIELDS, "")'),
    "ycsb run_baseline is not guarded":
        (YCSB, 'cpu_guard.guarded(lambda: _harness(cmd), recdir, "run_baseline", tag, load_retry, ok=_has_first_query)', '_harness(cmd), dict.fromkeys(cpu_guard.GUARD_FIELDS, "")'),
    "cadence probe is not guarded":
        (CAD, 'R.cpu_guard.guarded(launch, recdir, "cadence_probe", tag)', 'launch(), dict.fromkeys(R.cpu_guard.GUARD_FIELDS, "")'),
    "ycsb cadence probe is not guarded":
        (CADY, 'R.cpu_guard.guarded(launch, recdir, "cadence_probe", tag)', 'launch(), dict.fromkeys(R.cpu_guard.GUARD_FIELDS, "")'),
    "cadence probe: the cache drop runs before the gate":
        (CAD, "    def launch():\n        subprocess.run([R.DROP_CACHES], check=True, timeout=120)\n", "    subprocess.run([R.DROP_CACHES], check=True, timeout=120)\n\n    def launch():\n"),
    "ycsb cadence probe: the cache drop runs before the gate":
        (CADY, "    def launch():\n        subprocess.run([R.DROP_CACHES], check=True, timeout=120)\n", "    subprocess.run([R.DROP_CACHES], check=True, timeout=120)\n\n    def launch():\n"),
    "run_one drops the tag":
        (RUN, 'recdir, "run_one", tag, load_retry, ok=', 'recdir, "run_one", load_retry=load_retry, ok='),
    "run_baseline drops the tag":
        (RUN, 'recdir, "run_baseline", tag, load_retry, ok=', 'recdir, "run_baseline", load_retry=load_retry, ok='),
    "ycsb run_one drops the tag":
        (YCSB, 'recdir, "run_one", tag, load_retry, ok=', 'recdir, "run_one", load_retry=load_retry, ok='),
    "ycsb run_baseline drops the tag":
        (YCSB, 'recdir, "run_baseline", tag, load_retry, ok=', 'recdir, "run_baseline", load_retry=load_retry, ok='),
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
        (RUN, '**system_fingerprint(cpu),\n            "load_retry": load_retry, **m["guard"]}', '**system_fingerprint(cpu), "load_retry": load_retry}'),
    "guard columns dropped from the raw.csv header":
        (RUN, '"loadavg", "load_retry", *cpu_guard.GUARD_FIELDS]', '"loadavg", "load_retry"]'),
    "ycsb: guard columns dropped from the raw.csv row":
        (YCSB, '**system_fingerprint(cpu),\n            "load_retry": load_retry, **m["guard"]}', '**system_fingerprint(cpu), "load_retry": load_retry}'),
    "ycsb: guard columns dropped from the raw.csv header":
        (YCSB, '"loadavg",\n            "load_retry", *cpu_guard.GUARD_FIELDS]', '"loadavg",\n            "load_retry"]'),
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
    "churn_ycsb aging: the run_one lambda lacks the retry parameter":
        (CHY, "lambda rep, retry, hot=hot, pk=pk: R.run_one", "lambda rep, hot=hot, pk=pk: R.run_one"),
    "a load void with another reason is retried":
        (GUARD, "all(x in LOAD_REASONS for x in reasons)", "any(x in LOAD_REASONS for x in reasons)"),
    "a load void with a failed harness is retried":
        (GUARD, "return rc == 0 and bool(reasons) and", "return bool(reasons) and"),
    "no reason is a load void":
        (GUARD, "return rc == 0 and bool(reasons) and", "return rc == 0 and"),
    "every void_outcome is a load void whatever the harness exit":
        (GUARD, 'return LOAD_VOID if is_load_void(getattr(r, "returncode", 0), [guard["void_reason"]]) else None', "return LOAD_VOID"),
    "guard_records: no row for a load_during void":
        (GUARD, "    _append_record(recdir, what, tag, load_retry, outcome, rec)\n    return out, rec",
                "    if outcome != \"load_during\":\n        _append_record(recdir, what, tag, load_retry, outcome, rec)\n    return out, rec"),
    "guard_records: no row for a launch that raised":
        (GUARD, '        _append_record(recdir, what, tag, load_retry, "failed", record(g, span(g)))\n        raise', "        raise"),
    "guard_records: an unusable harness output is a valid row":
        (GUARD, 'else "failed" if ok is not None and not ok(out) else "valid"', 'else "valid"'),
    "guard_records: run_one does not pass the output check":
        (RUN, '"run_one", tag, load_retry, ok=_has_first_query)', '"run_one", tag, load_retry)'),
    "ycsb guard_records: run_baseline does not pass the output check":
        (YCSB, '"run_baseline", tag, load_retry, ok=_has_first_query)', '"run_baseline", tag, load_retry)'),
    "guard_records: aging's baseline runs leave no row":
        (GUARD, "    _append_record(recdir, what, tag, load_retry, outcome, rec)\n    return out, rec",
                "    if what != \"run_baseline\":\n        _append_record(recdir, what, tag, load_retry, outcome, rec)\n    return out, rec"),
    "guard_records: a retried run leaves no row":
        (GUARD, "    _append_record(recdir, what, tag, load_retry, outcome, rec)\n    return out, rec",
                "    if not load_retry:\n        _append_record(recdir, what, tag, load_retry, outcome, rec)\n    return out, rec"),
    "guard_records: the header is written for every row":
        (GUARD, "        if f.tell() == 0:", "        if True:"),
    "guard_records: outcome and load_retry are swapped":
        (GUARD, "row = (ts, what, tag, load_retry, outcome,", "row = (ts, what, tag, outcome, load_retry,"),
    "aging: n_valid is not written":
        (CH, 'evo_rows.append((w, layout, ck, strat, f"{v:.2f}", n, nv))', 'evo_rows.append((w, layout, ck, strat, f"{v:.2f}", n, ""))'),
    "ycsb aging: n_valid counts the void rep":
        (CHY, "    return (statistics.median(vals) if vals else None), retries, len(vals)", "    return (statistics.median(vals) if vals else None), retries, reps"),
    "aging: a rep void for good says nothing":
        (CH, "        if m is R.cpu_guard.LOAD_VOID:\n            print(", "        if False:\n            print("),
    "ycsb aging: a rep void for good says nothing":
        (CHY, "        if m is R.cpu_guard.LOAD_VOID:\n            print(", "        if False:\n            print("),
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
        (RUN, "    harness_cpu = cpu_flag(args.cpu)\n    cpu_guard.pin_runner({args.cpu})\n", "    harness_cpu = cpu_flag(args.cpu)\n"),
    "ycsb run: the runner is not pinned":
        (YCSB, "        require_bench_lock()\n        cpu_guard.pin_runner({args.cpu})\n", "        require_bench_lock()\n"),
    "ycsb regen: the runner is not pinned":
        (YCSB, "    harness_cpu = cpu_flag(args.cpu)\n    cpu_guard.pin_runner({args.cpu})\n", "    harness_cpu = cpu_flag(args.cpu)\n"),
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
    "record: the Guard is built with the config's thresholds (not forced to record)":
        (GUARD, "Guard(dataclasses.replace(load_config(), thresholds=None))", "Guard(load_config())"),
    "record: the exit code is dropped":
        (GUARD, "    return 128 - rc if rc < 0 else rc\n", "    return 0\n"),
    "record: the signal exit code is not 128 + n":
        (GUARD, "return 128 - rc if rc < 0 else rc", "return rc if rc < 0 else rc"),
    "record: the row is dropped":
        (GUARD, '        guarded(launch, a.recdir, "record", a.tag, ok=lambda rc: rc == 0)', '        launch()'),
    "record: the tag is dropped":
        (GUARD, 'a.recdir, "record", a.tag, ok=', 'a.recdir, "record", ok='),
    "record: a non-zero exit is a valid row":
        (GUARD, 'ok=lambda rc: rc == 0)', 'ok=None)'),
    "record: the harness CPUs are not left to the command":
        (GUARD, "(pin or pin_runner)(set(a.harness_cpu))", "(pin or pin_runner)(set())"),
    "record: the bench lock is not required":
        (GUARD, '    require("cpu_guard.py record")\n', ""),
    "record: a command that cannot start is not caught":
        (GUARD, "        except OSError as e:\n            sys.stderr.write(f\"cpu_guard: cannot start", "        except ZeroDivisionError as e:\n            sys.stderr.write(f\"cpu_guard: cannot start"),
    "record: the bench lock fd is not passed to the command":
        (GUARD, "pass_fds=_open_fds(BENCH_LOCK_FD)", "pass_fds=()"),
    "record: a row that cannot be written turns the run into 127":
        (GUARD, "            raise\n        sys.stderr.write(f\"cpu_guard: the command ran", "            raise\n        return 127\n        sys.stderr.write(f\"cpu_guard: the command ran"),
    "record: a guard error after the run is not caught":
        (GUARD, "    except Exception as e:\n        if not done:", "    except ZeroDivisionError as e:\n        if not done:"),
    "record: a guard error before the run is swallowed":
        (GUARD, "        if not done:\n            raise\n", "        if not done:\n            return 1\n"),
    "run_r1: the harness is not wrapped by the guard":
        (R1, '  python3 scripts/cpu_guard.py record --recdir "$a" --tag "$id" --harness-cpu 10 --harness-cpu 12 --harness-cpu 14 -- \\\n    "${cmd[@]}" >', '  "${cmd[@]}" >'),
    "run_r1: the guard row goes to the run directory, not the attempt":
        (R1, '--recdir "$a" --tag', '--recdir "$d" --tag'),
    "run_r1: the guard tag is not the run id":
        (R1, '--tag "$id"', '--tag "x"'),
    "run_r1: the harness exit code is lost":
        (R1, '"${cmd[@]}" > "$a/stdout.txt" 2> "$a/stderr.txt"; rc=$?', '"${cmd[@]}" > "$a/stdout.txt" 2> "$a/stderr.txt"; rc=0'),
}


def tests():
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")   # a same-size mutation in the same second would reuse a stale .pyc
    return subprocess.run([sys.executable, "-m", "unittest", "tests.test_cpu_guard"], capture_output=True, text=True, env=env)


def main():
    only = sys.argv[1:]   # name prefixes: run only the mutations whose name starts with one of them
    if tests().returncode != 0:
        sys.exit("the tests fail without any mutation, so a failure under a mutation would prove nothing")
    missed = 0
    for name, (path, old, new) in MUT.items():
        if only and not name.startswith(tuple(only)):
            continue
        orig = open(path).read()
        pairs = old if isinstance(old, list) else [(old, new)]
        mutated = orig
        for o, n in pairs:
            assert mutated.count(o) == 1, (name, o, mutated.count(o))
            mutated = mutated.replace(o, n)
        try:
            open(path, "w").write(mutated)
            r = tests()
        finally:
            open(path, "w").write(orig)
        tail = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else ""
        missed += r.returncode == 0
        print(f"{'MISSED' if r.returncode == 0 else 'caught'}  {name}: {tail}")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
