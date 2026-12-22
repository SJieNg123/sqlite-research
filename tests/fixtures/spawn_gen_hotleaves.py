#!/usr/bin/env python3
"""Reach strategies/access/runs/gen_hotleaves.py through the runners' own calls of it.

  spawn_gen_hotleaves.py run_experiment|run_experiment_ycsb   regen_hotsets, step B
  spawn_gen_hotleaves.py churn                                _build_t0_hotsets

The runner's own refusal (frozen_hotsets.no_generation) is taken out, as a change that lost it
would, so the function gets as far as the generator. Every other command it starts (drop-caches,
the harness, residency_checker) is not run; gen_hotleaves.py really starts, on empty files in a
temporary directory. Nothing is measured, no cache is dropped and no lock is taken.
Prints JSON: [{"rc", "stderr", "env_given"}] for each gen_hotleaves.py call; env_given says
whether the runner passed the call an environment of its own.
"""
import json
import subprocess
import sys
import tempfile
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
site, calls, real_run = sys.argv[1], [], subprocess.run


def run(cmd, *a, **kw):
    cmd = [str(c) for c in cmd]
    if len(cmd) > 1 and cmd[1].endswith("/gen_hotleaves.py"):
        r = real_run(cmd, *a, **dict(kw, check=False))
        calls.append({"rc": r.returncode, "stderr": r.stderr, "env_given": kw.get("env") is not None})
        return r
    return types.SimpleNamespace(returncode=0, stdout="", stderr="")


subprocess.run = run
with tempfile.TemporaryDirectory() as t:
    t = Path(t)
    for name in ("db", "classify", "workload", "probe"):
        (t / name).write_text("")
    if site == "churn":
        import churn
        R = churn.R
        R.build_hotset, R.select_pages, R._resident_pages = (lambda *a, **k: None), (lambda *a, **k: set()), (lambda *a, **k: set())
        R.CLASSIFY = {"orig": t / "classify"}
    else:
        R = __import__(site)
        R.require_bench_lock = R.cpu_guard.pin_runner = R._backup_once = lambda *a, **k: None
        R.capture_env_line, R._resident_count = (lambda *a, **k: "ENV"), (lambda *a, **k: 0)
        R.SLRU_RUNS = R.ACCESS_RUNS = t
        R.DBS, R.CLASSIFY, R.WORKLOADS = {"orig": t / "db"}, {"orig": t / "classify"}, {"A": t / "workload"}
        R.BH = R.RESIDENCY_CHECKER = Path(sys.executable)
    R.cpu_flag = lambda *a, **k: []
    R.frozen_hotsets.no_generation = lambda what: None
    out, sys.stdout = sys.stdout, sys.stderr       # the function's own report is not the record
    try:
        if site == "churn":
            churn._build_t0_hotsets(t / "db", "YD", "orig", {}, t / "probe", t)
        else:
            R.regen_hotsets(types.SimpleNamespace(workload="A", db="orig", regen_k="10", yes=True, cpu=10, outdir=str(t / "out"), no_freeze=True))
    except SystemExit:
        pass
    sys.stdout = out
print(json.dumps(calls))
