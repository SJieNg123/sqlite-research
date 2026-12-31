"""Apply each mutation of run_r3.py's lead rule, attempts and renames (or of the config it reads),
run tests.test_run_r3_validity and tests.test_run_r3_guard, restore. Every mutation must make the
tests fail, and the tests must pass without one.
Run from the repo root: python3 -I tests/mutate_run_r3.py
Mutations of the load-void and retry paths that no run can reach since LG1-amend4 (nothing is void
for load, load_retry is always 0, the guard columns are always empty) are not listed: they change
nothing a run does, so no test can tell them apart. tests/test_cpu_guard.py LoadRetries still pins
the retry functions themselves."""
import subprocess
import sys

MUT = {
    'lead_checked ignored: every configuration checks the deviation':
        ('scripts/run_r3.py', 'if L > 0 and not c["lead_checked"]:', 'if False:'),
    'lead_checked ignored: no configuration checks the deviation':
        ('scripts/run_r3.py', 'if L > 0 and not c["lead_checked"]:', 'if L > 0:'),
    'a missing actual lead is kept':
        ('scripts/run_r3.py', 'if start_ns is None or -start < 0:', 'if -start < 0:'),
    'a negative actual lead is kept':
        ('scripts/run_r3.py', 'if start_ns is None or -start < 0:', 'if start_ns is None:'),
    'L = 0 in unchecked configurations takes the actual-lead rule':
        ('scripts/run_r3.py', 'if L > 0 and not c["lead_checked"]:', 'if not c["lead_checked"]:'),
    'small leads in unchecked configurations keep the deviation check':
        ('scripts/run_r3.py', 'if L > 0 and not c["lead_checked"]:', 'if L > 200 and not c["lead_checked"]:'),
    'the configuration name decides instead of lead_checked':
        ('scripts/run_r3.py', 'if L > 0 and not c["lead_checked"]:', 'if L > 0 and r["config"] != "a":'),
    "a void run's recorded lead is blanked":
        ('scripts/run_r3.py', 'reasons.append("lead")\n        elif', 'reasons.append("lead")\n                lead = ""\n        elif'),
    'the load record columns are not in the index header':
        ('scripts/run_r3.py', '"loadavg", "load_retry", *cpu_guard.GUARD_FIELDS]) + "\\n"', '"loadavg", "load_retry", *("" for k in cpu_guard.GUARD_FIELDS)]) + "\\n"'),
    'the rc cap is reintroduced: an attempt with n >= 4 is done whatever its outcome':
        ('scripts/run_r3.py', 'if (rc == 0 and not load_void) or', 'if n >= MAX_ATTEMPTS or (rc == 0 and not load_void) or'),
    'an interrupted attempt counts as a load void':
        ('scripts/run_r3.py', 'load_retry = sum(is_load_void(rc, why) for _k, rc, why in prior)', 'load_retry = sum(is_load_void(rc, why) for _k, rc, why in prior) + len(list(d.glob("interrupted-*")))'),
    'a rename is not written to renames.tsv':
        ('scripts/run_r3.py', '        f.write(line + "\\n")', '        pass'),
    'a rename is not printed':
        ('scripts/run_r3.py', '    print(f"  RENAMED {line}", flush=True)', '    pass'),
    'the rename line is not flushed':
        ('scripts/run_r3.py', '    print(f"  RENAMED {line}", flush=True)', '    print(f"  RENAMED {line}")'),
    'a rename whose row was lost is not logged on the next pass':
        ('scripts/run_r3.py', '            if (d.name, name) not in logged:', '            if False:'),
    'a logged rename is logged again on the next pass':
        ('scripts/run_r3.py', '        logged = {(r[1], r[3]) for r in rows}', '        logged = set()'),
    'a lost rename is looked up by its old name':
        ('scripts/run_r3.py', '        logged = {(r[1], r[3]) for r in rows}', '        logged = {(r[1], r[2]) for r in rows}'),
    'renames.tsv gets its header on every rename':
        ('scripts/run_r3.py', '        if f.tell() == 0:\n            f.write(RENAMES_HEADER)', '        if True:\n            f.write(RENAMES_HEADER)'),
    'the rename log names the new directory as the old one':
        ('scripts/run_r3.py', 'log_rename(log, d.name, p.name, dst.name,', 'log_rename(log, d.name, p.name, p.name,'),
    'the rename log has no run id':
        ('scripts/run_r3.py', 'log_rename(log, d.name, p.name, dst.name,', 'log_rename(log, p.name, p.name, dst.name,'),
    'renames.tsv goes to the run directory, not the outdir':
        ('scripts/run_r3.py', 'log = Path(out) / RENAMES_FILE', 'log = Path(d) / RENAMES_FILE'),
    'the rename is logged but not done':
        ('scripts/run_r3.py', '            p.rename(dst)\n            log_rename', '            log_rename'),
    'an interrupted attempt directory is not set aside':
        ('scripts/run_r3.py', '        if k not in completed:\n', '        if False:\n'),
    'load_retry counts the completed attempts that failed too':
        ('scripts/run_r3.py', 'load_retry = sum(is_load_void(rc, why) for _k, rc, why in prior)', 'load_retry = sum(bool(why) for _k, rc, why in prior)'),
    'a run with .done is run again':
        ('scripts/run_r3.py', '        if done(r):\n            continue\n        if attempt', '        if attempt'),
    'the exit code is 0 with runs that have no .done':
        ('scripts/run_r3.py', '    return 1 if unfinished else 0', '    return 0'),
    'the summary does not list failed runs':
        ('scripts/run_r3.py', '        elif not done(r) and last and last[0][1] != 0:', '        elif False:'),
    'load_retry counts every earlier attempt':
        ('scripts/run_r3.py', 'load_retry = sum(is_load_void(rc, why) for _k, rc, why in prior)', 'load_retry = n - 1'),
    'an index from an older run_r3.py is accepted':
        ('scripts/run_r3.py', 'elif index.read_text().split("\\n", 1)[0] + "\\n" != INDEX_HEADER:', 'elif False:'),
    'config: b100 checks the deviation':
        ('config/r3_dispatch.json', '"cpu_max": "7000 100000", "lead_checked": false}', '"cpu_max": "7000 100000", "lead_checked": true}'),
    'run_r3: end_utc is taken before the harness':
        ('scripts/run_r3.py', [('    start = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")\n    ops =', '    start = end = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")\n    ops ='), ('    end = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")\n    guard =', '    guard =')], None),
    'run_r3: start_utc is taken after the harness':
        ('scripts/run_r3.py', [('    start = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")\n    ops =', '    ops ='), ('    end = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")\n    guard =', '    end = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")\n    start = end\n    guard =')], None),
    'run_r3: the guard columns get values':
        ('scripts/run_r3.py', '    guard = cpu_guard.EMPTY_RECORD\n', '    guard = dict.fromkeys(cpu_guard.GUARD_FIELDS, "x")\n'),
    'run_r3: the harness rc is lost':
        ('scripts/run_r3.py', 'stderr=se, cwd=ROOT).returncode\n', 'stderr=se, cwd=ROOT).returncode * 0\n'),
    'run_r3: the harness runs twice':
        ('scripts/run_r3.py', '        rc = subprocess.run(cmd, stdout=so, stderr=se, cwd=ROOT).returncode\n', '        subprocess.run(cmd, stdout=so, stderr=se, cwd=ROOT)\n        rc = subprocess.run(cmd, stdout=so, stderr=se, cwd=ROOT).returncode\n'),
    'run_r3: a void run is not done':
        ('scripts/run_r3.py', '    if (rc == 0 and not load_void) or', '    if (rc == 0 and not reasons) or'),
    'run_r3: the runner pins itself again':
        ('scripts/run_r3.py', '    require_bench_lock("run_r3.py")\n    cfg, h = load_config()\n', '    require_bench_lock("run_r3.py")\n    cfg, h = load_config()\n    os.sched_setaffinity(0, {8, 9, 12, 13, 14, 15})\n'),
}


def tests():
    return subprocess.run([sys.executable, "-m", "unittest", "tests.test_run_r3_validity", "tests.test_run_r3_guard"],
                          capture_output=True, text=True)


def main():
    if tests().returncode != 0:
        sys.exit("the tests fail without any mutation, so a failure under a mutation would prove nothing")
    missed = 0
    for name, (path, old, new) in MUT.items():
        orig = open(path).read()
        pairs = old if isinstance(old, list) else [(old, new)]
        mutated = orig
        for o, n in pairs:
            assert mutated.count(o) == 1, (name, o)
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
