"""Apply each mutation of run_r3.py's lead rule and foreign-load gate (or of the config it reads),
run tests.test_run_r3_validity and tests.test_run_r3_guard, restore. Every mutation must make the
tests fail.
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
    "a foreign_load void is retried by a rerun":
        (SCRIPT, 'rc, lead = 0, ""', 'rc, lead = 1, ""'),
    "an index from an older run_r3.py is accepted":
        (SCRIPT, 'elif index.read_text().split("\\n", 1)[0] + "\\n" != INDEX_HEADER:', "elif False:"),
    "config: b100 checks the deviation":
        (CONFIG, '"cpu_max": "7000 100000", "lead_checked": false}', '"cpu_max": "7000 100000", "lead_checked": true}'),
}


def main():
    missed = 0
    for name, (path, old, new) in MUT.items():
        orig = open(path).read()
        assert orig.count(old) == 1, (name, old)
        try:
            open(path, "w").write(orig.replace(old, new))
            r = subprocess.run([sys.executable, "-m", "unittest", "tests.test_run_r3_validity", "tests.test_run_r3_guard"],
                               capture_output=True, text=True)
        finally:
            open(path, "w").write(orig)
        tail = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else ""
        missed += r.returncode == 0
        print(f"{'MISSED' if r.returncode == 0 else 'caught'}  {name}: {tail}")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
