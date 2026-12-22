"""Apply each mutation of run_r3.py's lead rule and load guard (or of the config it reads),
run tests.test_run_r3_validity and tests.test_run_r3_guard, restore. Every mutation must make the
tests fail, and the tests must pass without one.
Run from the repo root: python3 -I tests/mutate_run_r3.py"""
import subprocess
import sys

SCRIPT = "scripts/run_r3.py"
GUARD = "scripts/cpu_guard.py"
CONFIG = "config/r3_dispatch.json"
MUT = {
    "lead_checked ignored: every configuration checks the deviation":
        (SCRIPT, 'if L > 0 and not c["lead_checked"]:', "if False:"),
    "lead_checked ignored: no configuration checks the deviation":
        (SCRIPT, 'if L > 0 and not c["lead_checked"]:', "if L > 0:"),
    "a missing actual lead is kept":
        (SCRIPT, "if start_ns is None or -start < 0:", "if -start < 0:"),
    "a negative actual lead is kept":
        (SCRIPT, "if start_ns is None or -start < 0:", "if start_ns is None:"),
    "L = 0 in unchecked configurations takes the actual-lead rule":
        (SCRIPT, 'if L > 0 and not c["lead_checked"]:', 'if not c["lead_checked"]:'),
    "small leads in unchecked configurations keep the deviation check":
        (SCRIPT, 'if L > 0 and not c["lead_checked"]:', 'if L > 200 and not c["lead_checked"]:'),
    "the configuration name decides instead of lead_checked":
        (SCRIPT, 'if L > 0 and not c["lead_checked"]:', 'if L > 0 and r["config"] != "a":'),
    "a void run's recorded lead is blanked":
        (SCRIPT, 'reasons.append("lead")\n        elif', 'reasons.append("lead")\n                lead = ""\n        elif'),
    "the harness runs although the gate did not clear":
        (SCRIPT, "    if g.clear:\n", "    if True:\n"),
    "the load record is not written to index.tsv":
        (SCRIPT, "*(guard[k] for k in cpu_guard.GUARD_FIELDS)", '*("" for k in cpu_guard.GUARD_FIELDS)'),
    "the load record columns are not in the index header":
        (SCRIPT, '"loadavg", "load_retry", *cpu_guard.GUARD_FIELDS]) + "\\n"', '"loadavg", "load_retry", *("" for k in cpu_guard.GUARD_FIELDS)]) + "\\n"'),
    "a load_before void has a failed rc":
        (SCRIPT, 'rc, lead = 0, ""', 'rc, lead = 1, ""'),
    "a load_before void has no load record":
        (SCRIPT, "        guard = cpu_guard.record(g)\n", '        guard = dict.fromkeys(cpu_guard.GUARD_FIELDS, "")\n'),
    "a load_before void is not logged":
        (SCRIPT, '        cpu_guard.log_void(a, "run_r3", run_id(r), "load_before", g, load_retry=load_retry)\n', ""),
    "a load_before void has another reason":
        (SCRIPT, 'reasons, details = ["load_before"],', 'reasons, details = ["foreign_load"],'),
    "the span is taken before the harness runs":
        (SCRIPT, "            rc = subprocess.run(cmd, stdout=so, stderr=se, cwd=ROOT).returncode\n        sp = cpu_guard.span(g)\n",
                 "            sp = cpu_guard.span(g)\n            rc = subprocess.run(cmd, stdout=so, stderr=se, cwd=ROOT).returncode\n"),
    "the record is taken before the harness runs":
        (SCRIPT, "        with open(a / \"stdout.txt\", \"w\") as so, open(a / \"stderr.txt\", \"w\") as se:\n",
                 "        cpu_guard.record(g, cpu_guard.span(g))\n        with open(a / \"stdout.txt\", \"w\") as so, open(a / \"stderr.txt\", \"w\") as se:\n"),
    "end_utc is taken after the record and its after window":
        (SCRIPT, '        end = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")\n        guard = cpu_guard.record(g, sp)\n',
                 '        guard = cpu_guard.record(g, sp)\n        end = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")\n'),
    "end_utc is taken before the span":
        (SCRIPT, '        sp = cpu_guard.span(g)\n        end = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")\n',
                 '        end = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")\n        sp = cpu_guard.span(g)\n'),
    "load during the run does not void":
        (SCRIPT, "        if sp.over:\n", "        if False:\n"),
    "load_during replaces the other validity reasons":
        (SCRIPT, '            reasons.append("load_during")\n', '            reasons = ["load_during"]\n'),
    "a load_during void is not logged":
        (SCRIPT, '            cpu_guard.log_void(a, "run_r3", run_id(r), "load_during", g, sp, load_retry)\n', ""),
    "a load_during void is done at once, so it is not retried":
        (SCRIPT, "if (rc == 0 and not load_void) or (load_void and load_retry + 1 >= MAX_ATTEMPTS):", "if rc == 0:"),
    "a load_before void is done at once, so it is not retried":
        (SCRIPT, "if (rc == 0 and not load_void) or (load_void and load_retry + 1 >= MAX_ATTEMPTS):",
                 'if (rc == 0 and "load_before" not in reasons) or (load_void and load_retry + 1 >= MAX_ATTEMPTS):'),
    "no retry passes":
        (SCRIPT, "for retry in range(1, cpu_guard.MAX_LOAD_RETRIES + 1):", "for retry in range(1, 1):"),
    "unlimited retries: no cap and no pass limit":
        (SCRIPT, [("MAX_ATTEMPTS = cpu_guard.MAX_LOAD_RETRIES + 1", "MAX_ATTEMPTS = 99"),
                  ("for retry in range(1, cpu_guard.MAX_LOAD_RETRIES + 1):", "for retry in range(1, 50):")], None),
    "one retry too many: a 5th load-void attempt":
        (SCRIPT, [("MAX_ATTEMPTS = cpu_guard.MAX_LOAD_RETRIES + 1", "MAX_ATTEMPTS = cpu_guard.MAX_LOAD_RETRIES + 2"),
                  ("for retry in range(1, cpu_guard.MAX_LOAD_RETRIES + 1):", "for retry in range(1, cpu_guard.MAX_LOAD_RETRIES + 2):")], None),
    "the 4th completed load void is not done":
        (SCRIPT, "or (load_void and load_retry + 1 >= MAX_ATTEMPTS):", "or (load_void and load_retry + 1 > MAX_ATTEMPTS):"),
    "the rc cap is reintroduced: an attempt with n >= 4 is done whatever its outcome":
        (SCRIPT, "if (rc == 0 and not load_void) or", "if n >= MAX_ATTEMPTS or (rc == 0 and not load_void) or"),
    "an interrupted attempt counts as a load void":
        (SCRIPT, "load_retry = sum(is_load_void(rc, why) for _k, rc, why in prior)",
                 'load_retry = sum(is_load_void(rc, why) for _k, rc, why in prior) + len(list(d.glob("interrupted-*")))'),
    "a rename is not written to renames.tsv":
        (SCRIPT, '        f.write(line + "\\n")', "        pass"),
    "a rename is not printed":
        (SCRIPT, '    print(f"  RENAMED {line}", flush=True)', "    pass"),
    "the rename line is not flushed":
        (SCRIPT, '    print(f"  RENAMED {line}", flush=True)', '    print(f"  RENAMED {line}")'),
    "a rename whose row was lost is not logged on the next pass":
        (SCRIPT, "            if (d.name, name) not in logged:", "            if False:"),
    "a logged rename is logged again on the next pass":
        (SCRIPT, "        logged = {(r[1], r[3]) for r in rows}", "        logged = set()"),
    "a lost rename is looked up by its old name":
        (SCRIPT, "        logged = {(r[1], r[3]) for r in rows}", "        logged = {(r[1], r[2]) for r in rows}"),
    "renames.tsv gets its header on every rename":
        (SCRIPT, "        if f.tell() == 0:\n            f.write(RENAMES_HEADER)", "        if True:\n            f.write(RENAMES_HEADER)"),
    "the rename log names the new directory as the old one":
        (SCRIPT, 'log_rename(log, d.name, p.name, dst.name,', 'log_rename(log, d.name, p.name, p.name,'),
    "the rename log has no run id":
        (SCRIPT, 'log_rename(log, d.name, p.name, dst.name,', 'log_rename(log, p.name, p.name, dst.name,'),
    "renames.tsv goes to the run directory, not the outdir":
        (SCRIPT, 'log = Path(out) / RENAMES_FILE', 'log = Path(d) / RENAMES_FILE'),
    "the rename is logged but not done":
        (SCRIPT, "            p.rename(dst)\n            log_rename", "            log_rename"),
    "an interrupted attempt directory is not set aside":
        (SCRIPT, "        if k not in completed:\n", "        if False:\n"),
    "load_retry counts the completed attempts that failed too":
        (SCRIPT, "load_retry = sum(is_load_void(rc, why) for _k, rc, why in prior)", "load_retry = sum(bool(why) for _k, rc, why in prior)"),
    "a void for load and another reason is retried (cpu_guard)":
        (GUARD, "all(x in LOAD_REASONS for x in reasons)", "any(x in LOAD_REASONS for x in reasons)"),
    "a failed harness under load is a load void (cpu_guard)":
        (GUARD, "return rc == 0 and bool(reasons) and", "return bool(reasons) and"),
    "run_r3 has its own load void rule: any load reason":
        (SCRIPT, "is_load_void = cpu_guard.is_load_void", 'is_load_void = lambda rc, why: rc == 0 and any(x in why for x in ("load_before", "load_during"))'),
    "a retry runs at once instead of in a later pass":
        (SCRIPT, '        if attempt(f"{i}/{len(runs)}", r):\n            pending.append(r)', '        while attempt(f"{i}/{len(runs)}", r):\n            pass'),
    "a run with .done is run again":
        (SCRIPT, '        if done(r):\n            continue\n        if attempt', '        if attempt'),
    "the exit code is 0 with runs that have no .done":
        (SCRIPT, "    return 1 if unfinished else 0", "    return 0"),
    "the summary does not list runs void for good":
        (SCRIPT, "        if done(r) and last and is_load_void(last[0][1], last[0][2]):", "        if False:"),
    "the summary does not list failed runs":
        (SCRIPT, "        elif not done(r) and last and last[0][1] != 0:", "        elif False:"),
    "a run valid on the 4th attempt is listed void for good":
        (SCRIPT, "if done(r) and last and is_load_void(last[0][1], last[0][2]):", "if done(r) and last and len(history[run_id(r)]) >= MAX_ATTEMPTS:"),
    "load_retry is not written to index.tsv":
        (SCRIPT, "fp[\"loadavg\"], load_retry, *(guard", "fp[\"loadavg\"], 0, *(guard"),
    "load_retry does not count the earlier load voids":
        (SCRIPT, "load_retry = sum(is_load_void(rc, why) for _k, rc, why in prior)", "load_retry = 0"),
    "load_retry counts every earlier attempt":
        (SCRIPT, "load_retry = sum(is_load_void(rc, why) for _k, rc, why in prior)", "load_retry = n - 1"),
    "the pressure after fields are blanked in index.tsv":
        (SCRIPT, "*(guard[k] for k in cpu_guard.GUARD_FIELDS)", '*("" if k.endswith("_after") else guard[k] for k in cpu_guard.GUARD_FIELDS)'),
    "the pressure fields are blanked in index.tsv":
        (SCRIPT, "*(guard[k] for k in cpu_guard.GUARD_FIELDS)", '*("" if k.startswith(("psi_", "memavail")) else guard[k] for k in cpu_guard.GUARD_FIELDS)'),
    "load_during hides a failed harness's rc":
        (SCRIPT, '            reasons.append("load_during")\n', '            reasons.append("load_during")\n            rc = 0\n'),
    "an index from an older run_r3.py is accepted":
        (SCRIPT, 'elif index.read_text().split("\\n", 1)[0] + "\\n" != INDEX_HEADER:', "elif False:"),
    "config: b100 checks the deviation":
        (CONFIG, '"cpu_max": "7000 100000", "lead_checked": false}', '"cpu_max": "7000 100000", "lead_checked": true}'),
    "cmd_run: the runner is not pinned":
        (SCRIPT, '    cpu_guard.pin_runner({cfg["cpu"], *(c["helper_cpu"] for c in cfg["cpu_configs"].values())})\n', ""),
    "cmd_run: the pin comes before the lock check":
        (SCRIPT, '    require_bench_lock("run_r3.py")\n    cfg, h = load_config()\n    cpu_guard.pin_runner({cfg["cpu"], *(c["helper_cpu"] for c in cfg["cpu_configs"].values())})\n',
         '    cfg, h = load_config()\n    cpu_guard.pin_runner({cfg["cpu"], *(c["helper_cpu"] for c in cfg["cpu_configs"].values())})\n    require_bench_lock("run_r3.py")\n'),
    "cmd_run: the pin leaves out the helper CPUs":
        (SCRIPT, 'pin_runner({cfg["cpu"], *(c["helper_cpu"] for c in cfg["cpu_configs"].values())})', 'pin_runner({cfg["cpu"]})'),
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
