"""Apply each mutation of scripts/cpu_guard.py or a runner's use of it, run tests.test_cpu_guard,
restore. Every mutation must make the tests fail, and the
tests must pass without one.
Run from the repo root: python3 -I tests/mutate_cpu_guard.py [name-prefix ...]
Mutations of the load-void and retry paths that no run can reach since LG1-amend4 (nothing is void
for load, load_retry is always 0, the guard columns are always empty) are not listed: they change
nothing a run does, so no test can tell them apart. tests/test_cpu_guard.py LoadRetries still pins
the retry functions themselves."""
import os
import subprocess
import sys


MUT = {
    'SMT siblings not measured':
        ('scripts/cpu_guard.py', 'cpus.update(_cpu_list(siblings))', 'cpus.add(n)'),
    'the mask is hardcoded':
        ('scripts/cpu_guard.py', 'for n in sorted(lock_cpus(lock_sh)):', 'for n in range(8, 16):'),
    'explanation: our own process tree is dropped':
        ('scripts/cpu_guard.py', 'if q is None or p["ticks"] <= q["ticks"]:', 'if q is None or p["ticks"] <= q["ticks"] or ours(pid):'),
    'explanation: our own threads are not marked own':
        ('scripts/cpu_guard.py', '"own" if ours(pid) else _user(p["uid"])', '_user(p["uid"])'),
    'a thread name is decoded strictly':
        ('scripts/cpu_guard.py', '.decode("utf-8", "replace")', '.decode("utf-8")'),
    'explanation: idle threads are listed':
        ('scripts/cpu_guard.py', 'if q is None or p["ticks"] <= q["ticks"]', 'if q is None'),
    'explanation: threads on other CPUs are listed':
        ('scripts/cpu_guard.py', 'if p["cpu"] in cpus or q["cpu"] in cpus:', 'if True:'),
    'explanation: the CPU at the first scan is ignored':
        ('scripts/cpu_guard.py', 'if p["cpu"] in cpus or q["cpu"] in cpus:', 'if p["cpu"] in cpus:'),
    'explanation: only the process-level stat is scanned':
        ('scripts/cpu_guard.py', 'tasks = list((d / "task").iterdir())', 'tasks = [d]'),
    'cadence: the warmer is not killed':
        ('cadence.py', '    try:\n        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)\n    except ProcessLookupError:\n        pass\n    try:\n        proc.wait(timeout=timeout_s)', '    try:\n        proc.wait(timeout=timeout_s)'),
    'ycsb cadence: the warmer is not killed':
        ('cadence_ycsb.py', '    try:\n        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)\n    except ProcessLookupError:\n        pass\n    try:\n        proc.wait(timeout=timeout_s)', '    try:\n        proc.wait(timeout=timeout_s)'),
    'cadence: no wait after the kill':
        ('cadence.py', '        proc.wait(timeout=timeout_s)\n    except subprocess.TimeoutExpired:', '        pass\n    except subprocess.TimeoutExpired:'),
    'ycsb cadence: no wait after the kill':
        ('cadence_ycsb.py', '        proc.wait(timeout=timeout_s)\n    except subprocess.TimeoutExpired:', '        pass\n    except subprocess.TimeoutExpired:'),
    'cadence: no SIGKILL for a warmer that ignores SIGTERM':
        ('cadence.py', 'signal.SIGKILL', 'signal.SIGTERM'),
    'cadence: the warmer is not stopped after its probes':
        ('cadence.py', '            if proc:\n                _stop_warmer(proc)\n', '            if proc:\n                pass\n'),
    'ycsb cadence: the warmer is not stopped after its probes':
        ('cadence_ycsb.py', '            if proc:\n                _stop_warmer(proc)\n', '            if proc:\n                pass\n'),
    'pressure: the fields are not guard fields':
        ('scripts/cpu_guard.py', 'GUARD_FIELDS = ("guard_mode", "affinity_ok", "runner_cpus", "load_before", "load_after",', 'GUARD_FIELDS0 = ("guard_mode", "affinity_ok", "runner_cpus", "load_before", "load_after",'),
    'pressure: the psi fields are left out of GUARD_FIELDS':
        ('scripts/cpu_guard.py', '"waited_s", "void_reason", *PSI_FIELDS, "memavail_kb_before", "memavail_kb_after")', '"waited_s", "void_reason", "memavail_kb_before", "memavail_kb_after")'),
    'pressure: the full lines are not read':
        ('scripts/cpu_guard.py', 'if f and f[0] in PSI_KINDS:', 'if f and f[0] == "some":'),
    'pressure: avg10 is read as the total':
        ('scripts/cpu_guard.py', 'for m in ("avg10", "total"):\n                    if m in kv:\n                        out[f"{r}_{f[0]}_{m}"] = kv[m]', 'for m in ("avg10", "total"):\n                    if m in kv:\n                        out[f"{r}_{f[0]}_{m}"] = kv["avg10"]'),
    'pressure: a missing pressure file crashes':
        ('scripts/cpu_guard.py', '            text = (proc / "pressure" / r).read_text()\n        except OSError:\n            continue', '            text = (proc / "pressure" / r).read_text()\n        except ZeroDivisionError:\n            continue'),
    'pressure: a missing meminfo crashes':
        ('scripts/cpu_guard.py', '    except OSError:\n        pass\n    return ""', '    except ZeroDivisionError:\n        pass\n    return ""'),
    'retry: no retries (run_passes)':
        ('scripts/cpu_guard.py', '    pending = list(jobs)\n    for retry in range(MAX_LOAD_RETRIES + 1):', '    pending = list(jobs)\n    for retry in range(1):'),
    'retry: unlimited retries (run_passes)':
        ('scripts/cpu_guard.py', '    pending = list(jobs)\n    for retry in range(MAX_LOAD_RETRIES + 1):', '    pending = list(jobs)\n    for retry in range(50):'),
    'retry: one retry too many (run_passes)':
        ('scripts/cpu_guard.py', '    pending = list(jobs)\n    for retry in range(MAX_LOAD_RETRIES + 1):', '    pending = list(jobs)\n    for retry in range(MAX_LOAD_RETRIES + 2):'),
    'retry: a failure is retried like a load void (run_passes)':
        ('scripts/cpu_guard.py', '            if m is LOAD_VOID:\n                voided.append(job)\n            elif m is not None:', '            if not m:\n                voided.append(job)\n            elif m is not None:'),
    'retry: a voided job is dropped from the next pass (run_passes)':
        ('scripts/cpu_guard.py', '        pending = voided\n', '        pending = []\n'),
    'retry: a retried job is emitted with retry 0':
        ('scripts/cpu_guard.py', 'elif m is not None:\n                emit(job, m, retry)', 'elif m is not None:\n                emit(job, m, 0)'),
    'retry: a job that came back valid is run again':
        ('scripts/cpu_guard.py', '            elif m is not None:\n                emit(job, m, retry)', '            elif m is not None:\n                emit(job, m, retry)\n                voided.append(job)'),
    'retry: no retries (inline)':
        ('scripts/cpu_guard.py', '    for retry in range(MAX_LOAD_RETRIES + 1):\n        m = attempt(retry)', '    for retry in range(1):\n        m = attempt(retry)'),
    'retry: unlimited retries (inline)':
        ('scripts/cpu_guard.py', '    for retry in range(MAX_LOAD_RETRIES + 1):\n        m = attempt(retry)', '    for retry in range(50):\n        m = attempt(retry)'),
    'retry: a failure is retried (inline)':
        ('scripts/cpu_guard.py', '        if m is not LOAD_VOID:\n            return m, retry', '        if m:\n            return m, retry'),
    'retry: LOAD_VOID is truthy':
        ('scripts/cpu_guard.py', '    def __bool__(self):\n        return False', '    def __bool__(self):\n        return True'),
    'retry: raw_row drops the load_retry column':
        ('run_experiment.py', '"load_retry": load_retry, **m["guard"]}', '**m["guard"]}'),
    'retry: ycsb raw_row drops the load_retry column':
        ('run_experiment_ycsb.py', '"load_retry": load_retry, **m["guard"]}', '**m["guard"]}'),
    'retry: the raw.csv header drops load_retry':
        ('run_experiment.py', '"loadavg", "load_retry", *cpu_guard.GUARD_FIELDS]', '"loadavg", *cpu_guard.GUARD_FIELDS]'),
    'retry: churn does not retry inline':
        ('churn.py', 'm, used = R.cpu_guard.retry_inline(lambda retry: fn(rep, retry))', 'm, used = fn(rep, 0), 0'),
    'retry: ycsb churn does not retry inline':
        ('churn_ycsb.py', 'm, used = R.cpu_guard.retry_inline(lambda retry: fn(rep, retry))', 'm, used = fn(rep, 0), 0'),
    'retry: churn does not count the retries':
        ('churn.py', '        retries += used\n', ''),
    'retry: ycsb churn does not count the retries':
        ('churn_ycsb.py', '        retries += used\n', ''),
    'run_one is not guarded':
        ('run_experiment.py', 'cpu_guard.guarded(lambda: _harness(cmd), recdir, "run_one", tag, load_retry, ok=_has_first_query)', '_harness(cmd), dict.fromkeys(cpu_guard.GUARD_FIELDS, "")'),
    'run_baseline is not guarded':
        ('run_experiment.py', 'cpu_guard.guarded(lambda: _harness(cmd), recdir, "run_baseline", tag, load_retry, ok=_has_first_query)', '_harness(cmd), dict.fromkeys(cpu_guard.GUARD_FIELDS, "")'),
    'ycsb run_one is not guarded':
        ('run_experiment_ycsb.py', 'cpu_guard.guarded(lambda: _harness(cmd), recdir, "run_one", tag, load_retry, ok=_has_first_query)', '_harness(cmd), dict.fromkeys(cpu_guard.GUARD_FIELDS, "")'),
    'ycsb run_baseline is not guarded':
        ('run_experiment_ycsb.py', 'cpu_guard.guarded(lambda: _harness(cmd), recdir, "run_baseline", tag, load_retry, ok=_has_first_query)', '_harness(cmd), dict.fromkeys(cpu_guard.GUARD_FIELDS, "")'),
    'cadence probe is not guarded':
        ('cadence.py', 'R.cpu_guard.guarded(launch, recdir, "cadence_probe", tag)', 'launch(), dict.fromkeys(R.cpu_guard.GUARD_FIELDS, "")'),
    'ycsb cadence probe is not guarded':
        ('cadence_ycsb.py', 'R.cpu_guard.guarded(launch, recdir, "cadence_probe", tag)', 'launch(), dict.fromkeys(R.cpu_guard.GUARD_FIELDS, "")'),
    'cadence probe: the cache drop runs before the gate':
        ('cadence.py', '    def launch():\n        subprocess.run([R.DROP_CACHES], check=True, timeout=120)\n', '    subprocess.run([R.DROP_CACHES], check=True, timeout=120)\n\n    def launch():\n'),
    'ycsb cadence probe: the cache drop runs before the gate':
        ('cadence_ycsb.py', '    def launch():\n        subprocess.run([R.DROP_CACHES], check=True, timeout=120)\n', '    subprocess.run([R.DROP_CACHES], check=True, timeout=120)\n\n    def launch():\n'),
    'run_one drops the tag':
        ('run_experiment.py', 'recdir, "run_one", tag, load_retry, ok=', 'recdir, "run_one", load_retry=load_retry, ok='),
    'run_baseline drops the tag':
        ('run_experiment.py', 'recdir, "run_baseline", tag, load_retry, ok=', 'recdir, "run_baseline", load_retry=load_retry, ok='),
    'ycsb run_one drops the tag':
        ('run_experiment_ycsb.py', 'recdir, "run_one", tag, load_retry, ok=', 'recdir, "run_one", load_retry=load_retry, ok='),
    'ycsb run_baseline drops the tag':
        ('run_experiment_ycsb.py', 'recdir, "run_baseline", tag, load_retry, ok=', 'recdir, "run_baseline", load_retry=load_retry, ok='),
    'cadence probe drops the tag':
        ('cadence.py', 'recdir, "cadence_probe", tag)', 'recdir, "cadence_probe")'),
    'ycsb cadence probe drops the tag':
        ('cadence_ycsb.py', 'recdir, "cadence_probe", tag)', 'recdir, "cadence_probe")'),
    'run_one does not attach the load record':
        ('run_experiment.py', 'm["guard"] = guard\n        return m\n    except (subprocess.TimeoutExpired, FileNotFoundError) as e:\n        sys.stderr.write(f"  ERROR {e}', 'return m\n    except (subprocess.TimeoutExpired, FileNotFoundError) as e:\n        sys.stderr.write(f"  ERROR {e}'),
    'run_baseline does not attach the load record':
        ('run_experiment.py', 'm["guard"] = guard\n        return m\n    except (subprocess.TimeoutExpired, FileNotFoundError) as e:\n        sys.stderr.write(f"  ERROR baseline', 'return m\n    except (subprocess.TimeoutExpired, FileNotFoundError) as e:\n        sys.stderr.write(f"  ERROR baseline'),
    'ycsb run_one does not attach the load record':
        ('run_experiment_ycsb.py', 'm["guard"] = guard\n        return m\n    except (subprocess.TimeoutExpired, FileNotFoundError) as e:\n        sys.stderr.write(f"  ERROR {e}', 'return m\n    except (subprocess.TimeoutExpired, FileNotFoundError) as e:\n        sys.stderr.write(f"  ERROR {e}'),
    'ycsb run_baseline does not attach the load record':
        ('run_experiment_ycsb.py', 'm["guard"] = guard\n        return m\n    except (subprocess.TimeoutExpired, FileNotFoundError) as e:\n        sys.stderr.write(f"  ERROR baseline', 'return m\n    except (subprocess.TimeoutExpired, FileNotFoundError) as e:\n        sys.stderr.write(f"  ERROR baseline'),
    'guard columns dropped from the raw.csv row':
        ('run_experiment.py', '**system_fingerprint(cpu),\n            "load_retry": load_retry, **m["guard"]}', '**system_fingerprint(cpu), "load_retry": load_retry}'),
    'guard columns dropped from the raw.csv header':
        ('run_experiment.py', '"loadavg", "load_retry", *cpu_guard.GUARD_FIELDS]', '"loadavg", "load_retry"]'),
    'ycsb: guard columns dropped from the raw.csv row':
        ('run_experiment_ycsb.py', '**system_fingerprint(cpu),\n            "load_retry": load_retry, **m["guard"]}', '**system_fingerprint(cpu), "load_retry": load_retry}'),
    'ycsb: guard columns dropped from the raw.csv header':
        ('run_experiment_ycsb.py', '"loadavg",\n            "load_retry", *cpu_guard.GUARD_FIELDS]', '"loadavg",\n            "load_retry"]'),
    'cadence: guard columns dropped from the rows':
        ('cadence.py', '*(guard[k] for k in R.cpu_guard.GUARD_FIELDS)))', '))'),
    'ycsb cadence: guard columns dropped from the rows':
        ('cadence_ycsb.py', '*(guard[k] for k in R.cpu_guard.GUARD_FIELDS)))', '))'),
    'cadence: guard columns dropped from the header':
        ('cadence.py', '"delivery_pct", *R.cpu_guard.GUARD_FIELDS]', '"delivery_pct"]'),
    'ycsb cadence: guard columns dropped from the header':
        ('cadence_ycsb.py', '"delivery_pct", *R.cpu_guard.GUARD_FIELDS]', '"delivery_pct"]'),
    'cadence: a void probe gets a row':
        ('cadence.py', '                if m is None:\n                    continue\n', "                m = m or {'first_query_us': 0.0, 'delivery_pct': None}\n"),
    'ycsb cadence: a void probe gets a row':
        ('cadence_ycsb.py', '                if m is None:\n                    continue\n', "                m = m or {'first_query_us': 0.0, 'delivery_pct': None}\n"),
    'churn_ycsb aging: the run_one lambda lacks the retry parameter':
        ('churn_ycsb.py', 'lambda rep, retry, hot=hot, pk=pk: R.run_one', 'lambda rep, hot=hot, pk=pk: R.run_one'),
    'a load void with another reason is retried':
        ('scripts/cpu_guard.py', 'all(x in LOAD_REASONS for x in reasons)', 'any(x in LOAD_REASONS for x in reasons)'),
    'a load void with a failed harness is retried':
        ('scripts/cpu_guard.py', 'return rc == 0 and bool(reasons) and', 'return bool(reasons) and'),
    'no reason is a load void':
        ('scripts/cpu_guard.py', 'return rc == 0 and bool(reasons) and', 'return rc == 0 and'),
    'guard_records: run_one does not pass the output check':
        ('run_experiment.py', '"run_one", tag, load_retry, ok=_has_first_query)', '"run_one", tag, load_retry)'),
    'ycsb guard_records: run_baseline does not pass the output check':
        ('run_experiment_ycsb.py', '"run_baseline", tag, load_retry, ok=_has_first_query)', '"run_baseline", tag, load_retry)'),
    'guard_records: the header is written for every row':
        ('scripts/cpu_guard.py', '        if f.tell() == 0:', '        if True:'),
    'aging: n_valid is not written':
        ('churn.py', 'evo_rows.append((w, layout, ck, strat, f"{v:.2f}", n, nv))', 'evo_rows.append((w, layout, ck, strat, f"{v:.2f}", n, ""))'),
    'ycsb aging: n_valid counts the void rep':
        ('churn_ycsb.py', '    return (statistics.median(vals) if vals else None), retries, len(vals)', '    return (statistics.median(vals) if vals else None), retries, reps'),
    'run_r1: the harness exit code is lost':
        ('scripts/run_r1.sh', '"${cmd[@]}" > "$a/stdout.txt" 2> "$a/stderr.txt"; rc=$?', '"${cmd[@]}" > "$a/stdout.txt" 2> "$a/stderr.txt"; rc=0'),
    'guarded: start is taken after the launch':
        ('scripts/cpu_guard.py', [('    start = _utc()\n    try:\n        out = launch()\n', '    try:\n        out = launch()\n        start = _utc()\n'), ('        _append_record(recdir, what, tag, load_retry, "failed", start, _utc())', '        _append_record(recdir, what, tag, load_retry, "failed", _utc(), _utc())')], None),
    'guarded: end is taken before the launch':
        ('scripts/cpu_guard.py', [('    start = _utc()\n    try:', '    start = end = _utc()\n    try:'), ('    end = _utc()\n    _append_record', '    _append_record')], None),
    'guarded: an unusable output is valid':
        ('scripts/cpu_guard.py', '"failed" if ok is not None and not ok(out) else "valid"', '"valid"'),
    'guarded: a raising launch leaves no row':
        ('scripts/cpu_guard.py', '        _append_record(recdir, what, tag, load_retry, "failed", start, _utc())\n        raise', '        raise'),
    'guarded: a raising launch is swallowed':
        ('scripts/cpu_guard.py', '"failed", start, _utc())\n        raise\n', '"failed", start, _utc())\n        return None, dict(EMPTY_RECORD)\n'),
    'guarded: the header is written for every row':
        ('scripts/cpu_guard.py', '        if f.tell() == 0:\n', '        if True:\n'),
    'guarded: the record is the shared dict':
        ('scripts/cpu_guard.py', '    return out, dict(EMPTY_RECORD)', '    return out, EMPTY_RECORD'),
    'guarded: a guard field gets a value':
        ('scripts/cpu_guard.py', 'EMPTY_RECORD = dict.fromkeys(GUARD_FIELDS, "")', 'EMPTY_RECORD = dict.fromkeys(GUARD_FIELDS, "record")'),
    'guarded: a gate window comes back':
        ('scripts/cpu_guard.py', '    start = _utc()\n    try:', '    time.sleep(0.1)\n    start = _utc()\n    try:'),
    'guarded: /proc is read around the launch':
        ('scripts/cpu_guard.py', '    end = _utc()\n    _append_record', '    _pressure(PROC)\n    end = _utc()\n    _append_record'),
    'guarded: the row has no tag':
        ('scripts/cpu_guard.py', '    row = (start, end, what, tag, load_retry,', '    row = (start, end, what, "", load_retry,'),
    'guarded: start and end are swapped in the row':
        ('scripts/cpu_guard.py', '    row = (start, end, what,', '    row = (end, start, what,'),
    'run_experiment: the runner pins itself again':
        ('run_experiment.py', '    require_bench_lock()\n    harness_cpu = cpu_flag(args.cpu)\n', '    require_bench_lock()\n    harness_cpu = cpu_flag(args.cpu)\n    os.sched_setaffinity(0, os.sched_getaffinity(0))\n'),
    'run_r1: the guard wrapper comes back':
        ('scripts/run_r1.sh', '  "${cmd[@]}" > "$a/stdout.txt"', '  python3 scripts/cpu_guard.py record --recdir "$a" -- "${cmd[@]}" > "$a/stdout.txt"'),
    'run_r1: start_utc is taken after the run':
        ('scripts/run_r1.sh', [('  start=$(date -u +%FT%TZ)\n  "${cmd[@]}"', '  "${cmd[@]}"'), ('  end=$(date -u +%FT%TZ)\n', '  end=$(date -u +%FT%TZ); start=$end\n')], None),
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
