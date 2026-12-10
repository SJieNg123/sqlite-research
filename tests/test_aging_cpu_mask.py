"""aging's harness calls reach run_experiment.cpu_flag's mask check and pass it under bench_lock's mask.

Each case runs in a child under `taskset -c 8-15`, bench_lock's mask, so cpu_flag checks the real
mask. churn.subprocess.run is replaced by a recorder, so no harness runs, no cache is dropped and
nothing is measured. The lock-gate tests stop at the first mkdir, before any cpu_flag call.
Run: python3 -m unittest tests.test_aging_cpu_mask
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRELUDE = """
import json, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import churn
R = churn.R
calls = []
class Stop(Exception): pass
def fake_run(cmd, *a, **k):
    calls.append([str(c) for c in cmd])
    if str(cmd[0]) == str(R.BH) and STOP_AT_HARNESS:
        raise Stop()
    class Done: returncode = 0; stdout = ""; stderr = ""
    return Done()
churn.subprocess.run = fake_run
STOP_AT_HARNESS = False
tmp = Path(tempfile.mkdtemp())
"""
CASES = {
    "aging_measure": "print(json.dumps(R._harness_hardening(churn._AGING_ARGS)))",
    "churn_measure": "print(json.dumps(R._harness_hardening(churn._HARNESS_ARGS)))",
    "aging_write": "churn.apply_churn(tmp / 'w.db', tmp / 'c.txt', tmp, cpu=churn.AGING_CPU); print(json.dumps(calls[-1]))",
    "churn_write": "churn.apply_churn(tmp / 'w.db', tmp / 'c.txt', tmp); print(json.dumps(calls[-1]))",
    "aging_t0_probe": """
STOP_AT_HARNESS = True
db = R.resolve_pointer(R.DBS['orig'])
try:
    churn._build_t0_hotsets(db, 'YD', 'orig', R.load_classify('orig'), tmp / 'probe.txt', tmp)
except Stop:
    pass
print(json.dumps([c for c in calls if c[0] == str(R.BH)][-1]))
""",
}


def run_case(name):
    r = subprocess.run(["taskset", "-c", "8-15", sys.executable, "-c", PRELUDE + CASES[name], str(ROOT)],
                       capture_output=True, text=True, cwd=ROOT, timeout=120)
    return r.returncode, r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "", r.stderr


def cpu_of(cmd):
    return cmd[cmd.index("--cpu") + 1]


class AgingCpuMask(unittest.TestCase):
    def test_aging_measurement_passes_the_mask_check_on_core_10(self):
        rc, out, err = run_case("aging_measure")
        self.assertEqual(rc, 0, err)
        self.assertEqual(cpu_of(json.loads(out)), "10")

    def test_aging_write_mode_passes_the_mask_check_on_core_10(self):
        rc, out, err = run_case("aging_write")
        self.assertEqual(rc, 0, err)
        self.assertEqual(cpu_of(json.loads(out)), "10")

    def test_aging_t0_profile_probe_passes_the_mask_check_on_core_10(self):
        rc, out, err = run_case("aging_t0_probe")
        self.assertEqual(rc, 0, err)
        self.assertEqual(cpu_of(json.loads(out)), "10")

    def test_churn_keeps_core_2_and_stops_at_the_mask_check(self):
        for case in ("churn_measure", "churn_write"):
            with self.subTest(case=case):
                rc, _out, err = run_case(case)
                self.assertEqual(rc, 1)
                self.assertIn("--cpu 2 is outside this process's CPU mask", err)


if __name__ == "__main__":
    unittest.main()
