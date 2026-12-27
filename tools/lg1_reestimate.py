#!/usr/bin/env python3
"""LG1's durations again, from the wall times a calibration period measured (LG1-amend2 d).

  python3 tools/lg1_reestimate.py FB PERIOD_DIR PLAN_TSV

PLAN_TSV is the period's plan (`tools/lg1_period1.py plan FB`: part, seed, invocation, runs, argv).
Seconds per run, measured, with the guard and the runner included:
  run_r3          per CPU configuration, tools/lg1_c1_wall.py's step mean
  everything else per family (the directory the invocation writes: A, B, C, D, E, K, ram, grace,
                  aging, ycsb): the wall time of its invocations in progress.tsv / their runs
A void invocation's time is left out. Run counts come from PLAN_TSV and FB/tools/final_batch_plan.py.
A runner that the period did not run keeps final_batch_plan's estimate, and is named.
The old runner of C3 has no guard: its seconds per run are run_r3's minus the two guard windows.
C7 (0.3 h) was not measured and keeps LG1's estimate. None of it reads a latency or dT column.
"""
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lg1_c1_wall as W  # noqa: E402

C1_RUNS, C2_RUNS_PER_CONFIG, C3_RUNS_PER_RUNNER, FALLBACK_RUNS = 11520, 396, 5760, 5760
C7_H, GUARD_S, FALLBACK_EXTRA_S = 0.3, 0.2, 0.2


def family(invocation):
    name = invocation.split("/")[1]
    for prefix in ("ram", "grace"):
        if name.startswith(prefix):
            return prefix
    return {"aging": "aging", "ycsb_YC": "ycsb", "r3": "run_r3"}.get(name, name)


def measured(period, plan_rows):
    walls = W.invocation_walls(Path(period) / "progress.tsv")
    runs, secs = defaultdict(int), defaultdict(float)
    for part, _seed, inv, n, *_ in plan_rows:
        label = f"{part} {inv}"
        if part != "C1" and label in walls:
            runs[family(inv)] += int(n)
            secs[family(inv)] += walls[label]
    per = {k: secs[k] / runs[k] for k in runs}
    r3 = {c: statistics.mean(g["step"]) for c, g in W.c1_rows(period).items()}
    return per, r3, runs, secs


def main(fb, period, plan_tsv):
    sys.path[:0] = [str(Path(fb) / "tools"), str(Path(fb) / "scripts")]
    import final_batch_plan as P
    plan_rows = [line.rstrip("\n").split("\t") for line in open(plan_tsv)]
    per, r3, runs, secs = measured(period, plan_rows)
    print("measured seconds per run")
    for k in sorted(per):
        print(f"  {k:8} {runs[k]:6d} runs  {secs[k] / 60:6.1f} min  {per[k]:.2f} s/run")
    for c in sorted(r3):
        print(f"  run_r3 {c:7} {r3[c]:.2f} s/run")
    q = statistics.mean(r3.values())
    period1 = {"C1": C1_RUNS * q}
    for part, _seed, inv, n, *_ in plan_rows:
        if part != "C1":
            period1[part] = period1.get(part, 0.0) + int(n) * per[family(inv)]
    c2 = C2_RUNS_PER_CONFIG * (r3["b100"] + r3["b14"] + r3["u_w200"])
    c3 = C3_RUNS_PER_RUNNER * q + C3_RUNS_PER_RUNNER * (q - GUARD_S)
    print("\nperiod 1 (no pause)")
    for k, s in period1.items():
        print(f"  {k}  {s / 3600:.2f} h")
    print(f"  total {sum(period1.values()) / 3600:.1f} h")
    print("period 2 (no pause)")
    print(f"  C2  {c2 / 3600:.2f} h\n  C3  {c3 / 3600:.2f} h\n  C7  {C7_H:.2f} h (not measured, LG1's estimate)")
    print(f"  total {(c2 + c3) / 3600 + C7_H:.1f} h")
    print(f"  fallback (ii) if needed: {FALLBACK_RUNS * (q + FALLBACK_EXTRA_S) / 3600:.1f} h more, plus C7 again")
    rows, kept = defaultdict(lambda: [0, 0.0, 0.0]), set()
    for inv in P.build():
        for c in inv.cells:
            label = {"run_experiment": f"family {c.family}" if len(c.family) == 1 else c.family}.get(c.runner, c.runner)
            key = c.family if c.runner == "run_experiment" else c.runner
            s = r3[c.arm] if c.runner == "run_r3" else per.get(key)
            if s is None:
                s = P.per_run_s(c)
                kept.add(label)
            r = rows[label]
            r[0] += c.runs
            r[1] += c.runs * P.per_run_s(c)
            r[2] += c.runs * s
    print("\nfinal batch (no pause): label, runs, final_batch_plan's estimate, measured")
    for k, (n, old, new) in rows.items():
        print(f"  {k:16} {n:6d} runs  {old / 3600:5.1f} h  {new / 3600:5.1f} h")
    print(f"  total            {sum(r[0] for r in rows.values()):6d} runs  {sum(r[1] for r in rows.values()) / 3600:5.1f} h  "
          f"{sum(r[2] for r in rows.values()) / 3600:5.1f} h")
    print(f"  not measured, estimate kept: {', '.join(sorted(kept)) or 'none'}")


if __name__ == "__main__":
    main(*sys.argv[1:4])
