#!/usr/bin/env python3
"""LG1's positive controls, C7 (prereg/LG1.md, "Positive controls").

  BENCH_LOCK_WAIT=600 FB/scripts/bench_lock.sh python3 tools/lg1_c7.py FB THRESHOLDS.json OUT [--window 0.1]

THRESHOLDS.json is tools/lg1_thresholds.py's output; it must say rule_passes (validation passed).
OUT is a new directory outside FB. --window 0.3 is fallback (ii)'s longer gate window.

  P1  procs2ms    CPUs 10, 26, 13   gate not clear 20/20 per CPU, span over 20/20 per CPU
  P2  hog         CPUs 10, 26, 13   the same
  P3  mover       all 16            gate not clear 20/20, span over 20/20
  P4  procs1in10  CPUs 10, 26       the same, span of 1 s
Every load is tools/lg1_load.py, lasting under 10 s.

  gate trial  the load runs; one gate window (cpu_guard's own window, window_s = --window) is taken;
              "not clear" means a residual over a_m,gate.
  span trial  a gate window first, which must be clear (up to 20 tries, 1 s apart); then the "run":
              a child that sleeps 1 s, waited for as a harness is; the load starts 0.2 s after the
              child and lasts past its end; the span is the gate's last sample to the sample after
              the child exits; "over" means a residual over a_m,span + b_m x T.
  real run    once per CPU of each control: a real run_r3.py baseline run (configuration a, harness
              setting, workload A, seed 1, --reps 1, frozen hotsets, fd 9), with the load started as
              soon as the harness process appears and stopped when run_r3 exits. Its first index.tsv
              row (the warmup, which runs first) must have its gate clear and its span over, so the
              guard in enforce mode would void it load_during.

The limits are LG1's shape (i), from THRESHOLDS.json: a_m,gate for a gate window, a_m,span + b_m x T for
a span. C7 runs before the thresholds are committed to config/load_guard.json, so the guard here and
in the run_r3 run is in record mode, and this script judges each window, span and record against
LG1's limits itself, with the same comparisons as scripts/cpu_guard.py's gate_over and span_over.

This process runs where a runner runs (cpu_guard.pin_runner({10, 11}): CPUs 8, 9, 12-15) while it
measures, so its own CPU time is subtracted as a runner's is. While a real run_r3 run is going it
moves to CPUs 0-7 and 16-23, so its polling is not load on the measurement CPUs.

Outcome (OUT/c7_summary.json): "pass"; "fallback (ii)" when only P4's gate count is short (LG1: the
window grows to 0.3 s, a_m,gate is recomputed and C7 runs again); "fail" otherwise (LG1: the
thresholds are not used and the result goes to the PI).
"""
import argparse
import csv
import dataclasses
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONTROLS = {"P1": ("procs2ms", (10, 26, 13)), "P2": ("hog", (10, 26, 13)), "P3": ("mover", ("all",)),
            "P4": ("procs1in10", (10, 26))}
TRIALS = 20
SPAN_S, LOAD_DELAY_S = 1.0, 0.2
OFF_CPUS = {*range(0, 8), *range(16, 24)}
MEASURES = ("rq", "stat")


def gate_over(th, res):
    return any(getattr(res, f"{m}_ms") > th[m]["a_gate_ms"] for m in MEASURES)


def span_over(th, res):
    return any(getattr(res, f"{m}_ms") > th[m]["a_span_ms"] + th[m]["b_ms_per_s"] * res.T_s for m in MEASURES)


def judge(trials):
    """trials: [{"control", "cpu", "kind": gate|span|real, "over": bool or None}]. LG1's table."""
    out, short = {}, []
    for p, (_load, cpus) in CONTROLS.items():
        per = {}
        for cpu in map(str, cpus):
            mine = [t for t in trials if t["control"] == p and str(t["cpu"]) == cpu]
            g = sum(bool(t["over"]) for t in mine if t["kind"] == "gate")
            s = sum(bool(t["over"]) for t in mine if t["kind"] == "span")
            real = [t["over"] for t in mine if t["kind"] == "real"]
            per[cpu] = {"gate_not_clear": g, "span_over": s, "real_run_voided": real == [True]}
            for what, ok in (("gate", g == TRIALS), ("span", s == TRIALS), ("real", real == [True])):
                if not ok:
                    short.append((p, cpu, what))
        out[p] = per
    if not short:
        outcome = "pass"
    elif all(p == "P4" and what == "gate" for p, _cpu, what in short):
        outcome = "fallback (ii)"
    else:
        outcome = "fail"
    return {"controls": out, "short": [f"{p} CPU {c}: {w}" for p, c, w in short], "outcome": outcome}


# ------------------------------------------------------------------------------ measuring
def start_load(kind, cpu, seconds):
    return subprocess.Popen([sys.executable, str(HERE / "lg1_load.py"), kind, str(8 if cpu == "all" else cpu), str(seconds)])


def stop(p):
    p.terminate()
    p.wait()


def gate_trial(G, guard, kind, cpu):
    load = start_load(kind, cpu, 3.0)
    try:
        time.sleep(0.3)
        res = guard._window()[2]
    finally:
        stop(load)
    return res


def span_trial(G, guard, th, kind, cpu):
    for _ in range(20):
        w = guard._window()
        if not gate_over(th, w[2]):
            break
        time.sleep(1)
    else:
        return None
    s1 = w[1]
    child = subprocess.Popen(["sleep", str(SPAN_S)])
    time.sleep(LOAD_DELAY_S)
    load = start_load(kind, cpu, 3.0)
    try:
        child.wait()
        end = guard.sample()
    finally:
        stop(load)
    return G.residual(s1, end)


def descendants(pid):
    out, todo = set(), [pid]
    while todo:
        p = todo.pop()
        for t in Path(f"/proc/{p}/task").glob("*"):
            try:
                kids = [int(x) for x in (t / "children").read_text().split()]
            except OSError:
                kids = []
            for k in kids:
                if k not in out:
                    out.add(k)
                    todo.append(k)
    return out


def harness_running(pid):
    for d in descendants(pid):
        try:
            if Path(f"/proc/{d}/comm").read_text().strip().startswith("benchmark_harn"):
                return True
        except OSError:
            pass
    return False


def real_trial(F, fb, inv, th, kind, cpu, out):
    argv = ["python3", "scripts/run_r3.py", "run", "--seeds", "1", "--configs", "a", "--settings", "harness",
            "--workloads", "A", "--arms", "baseline", "--reps", "1", "--outdir", str(out)]
    mine = os.sched_getaffinity(0)
    os.sched_setaffinity(0, OFF_CPUS)
    load = None
    try:
        with open(f"{out}.out", "w") as o, open(f"{out}.err", "w") as e:
            p = subprocess.Popen(argv, cwd=fb, env=F.runner_env(inv, out), stdout=o, stderr=e, pass_fds=(9,))
            while p.poll() is None:
                if load is None and harness_running(p.pid):
                    load = start_load(kind, cpu, 9.0)
                time.sleep(0.0005)
    finally:
        if load is not None:
            stop(load)
        os.sched_setaffinity(0, mine)
    with open(out / "index.tsv", newline="") as f:
        row = next(csv.DictReader(f, delimiter="\t"))
    num = lambda k: float(row[k])  # noqa: E731
    gate = type("R", (), {"rq_ms": num("res_before_rq_ms"), "stat_ms": num("res_before_stat_ms"), "T_s": num("window_ms") / 1000})
    span = type("R", (), {"rq_ms": num("res_during_rq_ms"), "stat_ms": num("res_during_stat_ms"), "T_s": num("span_ms") / 1000})
    return {"rc": p.returncode, "load_started": load is not None, "gate_over": gate_over(th, gate), "span_over": span_over(th, span),
            "over": p.returncode == 0 and load is not None and not gate_over(th, gate) and span_over(th, span)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("fb")
    ap.add_argument("thresholds")
    ap.add_argument("out")
    ap.add_argument("--window", type=float, default=0.1)
    a = ap.parse_args(argv)
    fb, out = Path(a.fb).resolve(), Path(a.out).resolve()
    res = json.loads(Path(a.thresholds).read_text())
    if not res.get("rule_passes"):
        sys.exit(f"{a.thresholds}: the rule did not pass validation; LG1 runs no positive control then")
    th = res["thresholds"]
    if fb in out.parents:
        sys.exit(f"{out} is inside the batch worktree {fb}")
    sys.path.insert(0, str(HERE))
    import lg1_period1 as P1
    F, P = P1.load(fb)
    P1.require_lock(fb, "lg1_c7.py")
    import cpu_guard as G
    inv = next(i for i in P.build() if i.runner == "run_r3" and i.block == 1)
    out.mkdir(parents=True, exist_ok=False)
    G.pin_runner({10, 11})
    guard = G.Guard(dataclasses.replace(G.load_config(), thresholds=None, window_s=a.window))
    trials = []
    with open(out / "c7.jsonl", "w") as log:
        def note(t):
            trials.append(t)
            log.write(json.dumps(t) + "\n")
            log.flush()
        for p, (kind, cpus) in CONTROLS.items():
            for cpu in cpus:
                for k in range(TRIALS):
                    r = gate_trial(G, guard, kind, cpu)
                    note({"control": p, "cpu": cpu, "kind": "gate", "trial": k, "rq_ms": r.rq_ms, "stat_ms": r.stat_ms,
                          "T_s": r.T_s, "over": gate_over(th, r)})
                    time.sleep(0.5)
                for k in range(TRIALS):
                    r = span_trial(G, guard, th, kind, cpu)
                    note({"control": p, "cpu": cpu, "kind": "span", "trial": k, "gate_cleared": r is not None,
                          **({"rq_ms": r.rq_ms, "stat_ms": r.stat_ms, "T_s": r.T_s} if r else {}),
                          "over": None if r is None else span_over(th, r)})
                    time.sleep(0.5)
                r = real_trial(F, fb, inv, th, kind, cpu, out / f"real_{p}_{cpu}")
                note({"control": p, "cpu": cpu, "kind": "real", **r})
    summary = dict(judge(trials), window_s=a.window, thresholds=th)
    (out / "c7_summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(summary["outcome"], *summary["short"], sep="\n")
    return 0 if summary["outcome"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
