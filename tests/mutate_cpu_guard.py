"""Apply each mutation of scripts/cpu_guard.py or of the gate in run_experiment.py, run
tests.test_cpu_guard, restore. Every mutation must make the tests fail.
Run from the repo root: python3 -I tests/mutate_cpu_guard.py"""
import subprocess
import sys

GUARD = "scripts/cpu_guard.py"
RUN = "run_experiment.py"
MUT = {
    "only the process-level stat is scanned (a worker thread hides behind its main thread)":
        (GUARD, 'tasks = list((d / "task").iterdir())', 'tasks = [d]'),
    "uid filter dropped":
        (GUARD, 'p["uid"] == me or ', ""),
    "kernel-thread filter dropped":
        (GUARD, "p[\"flags\"] & PF_KTHREAD or ", ""),
    "CPU filter dropped":
        (GUARD, ' or p["cpu"] not in CPUS', ""),
    "share threshold dropped":
        (GUARD, "if share >= min_share:", "if share > 0 or True:"),
    "share threshold off by a tick":
        (GUARD, "if share >= min_share:", "if share > min_share + 0.1:"),
    "process missing from the first scan is counted":
        (GUARD, "if q is None or ", "if "),
    "gate returns clear on timeout":
        (GUARD, "return Gate(not off,", "return Gate(True,"),
    "gate gives up one poll too late":
        (GUARD, "clock() - t0 + poll_s <= max_wait_s", "clock() - t0 <= max_wait_s"),
    "run_one runs despite a failed gate":
        (RUN, '    g = _gate_or_void(recdir, "run_one")\n    if g is None:\n        return None\n',
              '    g = _gate_or_void(recdir, "run_one")\n'),
    "run_baseline runs despite a failed gate":
        (RUN, '    g = _gate_or_void(recdir, "run_baseline")\n    if g is None:\n        return None\n',
              '    g = _gate_or_void(recdir, "run_baseline")\n'),
    "run_one does not attach the guard fields":
        (RUN, 'm["guard"] = cpu_guard.record(g)\n        return m\n    except (subprocess.TimeoutExpired, FileNotFoundError) as e:\n        sys.stderr.write(f"  ERROR {e}',
              'return m\n    except (subprocess.TimeoutExpired, FileNotFoundError) as e:\n        sys.stderr.write(f"  ERROR {e}'),
    "run_baseline does not attach the guard fields":
        (RUN, 'm["guard"] = cpu_guard.record(g)\n        return m\n    except (subprocess.TimeoutExpired, FileNotFoundError) as e:\n        sys.stderr.write(f"  ERROR baseline',
              'return m\n    except (subprocess.TimeoutExpired, FileNotFoundError) as e:\n        sys.stderr.write(f"  ERROR baseline'),
    "void run leaves no foreign_void.tsv line":
        (RUN, 'f.write(f"{time.strftime', 'pass  # f.write(f"{time.strftime'),
    "record's after window is the gate's window":
        (GUARD, "(mb, xb), (ma, xa) = util(*g.before), util(s0, s1)", "(mb, xb), (ma, xa) = util(*g.before), util(*g.before)"),
}


def main():
    missed = 0
    for name, (path, old, new) in MUT.items():
        orig = open(path).read()
        assert orig.count(old) == 1, (name, old)
        try:
            open(path, "w").write(orig.replace(old, new))
            r = subprocess.run([sys.executable, "-m", "unittest", "tests.test_cpu_guard"],
                               capture_output=True, text=True)
        finally:
            open(path, "w").write(orig)
        tail = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else ""
        missed += r.returncode == 0
        print(f"{'MISSED' if r.returncode == 0 else 'caught'}  {name}: {tail}")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
