"""Apply each mutation of run_r3.py's lead rule and load guard (or of the config it reads),
run tests.test_run_r3_validity and tests.test_run_r3_guard, restore. Every mutation must make the
tests fail, and the tests must pass without one.
Run from the repo root: python3 -I tests/mutate_run_r3.py"""
import subprocess
import sys

SCRIPT = "scripts/run_r3.py"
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
        (SCRIPT, '"loadavg", *cpu_guard.GUARD_FIELDS]) + "\\n"', '"loadavg", *("" for k in cpu_guard.GUARD_FIELDS)]) + "\\n"'),
    "a load_before void is retried by a rerun":
        (SCRIPT, 'rc, lead = 0, ""', 'rc, lead = 1, ""'),
    "a load_before void has no load record":
        (SCRIPT, "        guard = cpu_guard.record(g)\n", '        guard = dict.fromkeys(cpu_guard.GUARD_FIELDS, "")\n'),
    "a load_before void is not logged":
        (SCRIPT, '        cpu_guard.log_void(a, "run_r3", run_id(r), "load_before", g)\n', ""),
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
        (SCRIPT, '            cpu_guard.log_void(a, "run_r3", run_id(r), "load_during", g, sp)\n', ""),
    "a load_during void is retried by a rerun":
        (SCRIPT, "    if rc == 0:\n        (d / \".done\").touch()", "    if rc == 0 and \"load_during\" not in reasons:\n        (d / \".done\").touch()"),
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
        assert orig.count(old) == 1, (name, old)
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
