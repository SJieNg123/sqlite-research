#!/usr/bin/env python3
"""Timing pilot for the R2 Lambda batch: how long the driver loop takes per point, measured on a
test function that does nothing (pilot/noop.py), never on the R2 functions, handler, bundle or DB.

  timing_pilot.py run --function r2-timing-pilot --points 30 --out pilot.jsonl
      For each memory size in MEMS: set the function's MemorySize (not a point), then run --points
      points the way driver.py runs R2 points: UpdateFunctionConfiguration with a new environment
      (which makes Lambda start a fresh environment), the FunctionUpdatedV2 waiter, then one
      RequestResponse invoke. Each row records the driver loop's wall-clock segments only:
      update_s, waiter_s, invoke_s (the invoke includes the cold start), and whether the handler
      saw a fresh environment. It requests no log tail and reads no REPORT line.
      Refuses the four R2 function names. Appends to --out and resumes after the rows already there.

  timing_pilot.py estimate pilot.jsonl
      The decision rule in R2a (time estimate section; PI 2026-12-22). Each R2 point costs
        p90 at its memory size of the pilot's update + waiter
        + INIT_LIMIT_S, AWS's hard limit on an on-demand init, as the upper bound of the cold start
          with the handler's own init (a point whose init runs longer has no Init Duration and is void)
        + its registered L (bg_lead_us)
        + its invoke time, bounded by the largest t_deliver hi #4 predicts for its storage, memory
          and workload (17927e6:predictions/summary.txt, the source of lead_grid.json)
      and the batch is the sum over the registered schedule. One driver if the sum is <= LIMIT_H
      hours; otherwise four drivers, one per function. p90 is the nearest-rank value,
      the ceil(0.9 n)-th smallest of the valid rows at that size. The pilot's invoke_s is recorded
      (a valid row needs a fresh environment) but is not part of the estimate.
"""
import argparse
import json
import math
import os
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

MEMS = (128, 256)
R2_FUNCTIONS = {"r2-package-m128", "r2-package-m256", "r2-tmp-m128", "r2-tmp-m256"}
PRED_REV = "17927e6"
LIMIT_H = 48.0
SEGMENTS = ("update_s", "waiter_s")       # the driver segments the estimate takes from the pilot
INIT_LIMIT_S = 10.0                       # AWS Lambda: an on-demand init phase ends at 10 s


def run(function, points, out_path, lam=None):
    if function in R2_FUNCTIONS:
        raise SystemExit(f"{function} is an R2 function; the pilot runs only on its own test function")
    if lam is None:
        import boto3
        from botocore.config import Config
        lam = boto3.client("lambda", config=Config(retries={"total_max_attempts": 1, "mode": "standard"},
                                                   read_timeout=330, connect_timeout=10))
    done = set()
    if os.path.exists(out_path):
        with open(out_path) as f:
            done = {(r["mem"], r["i"]) for r in map(json.loads, filter(str.strip, f))}
    waiter = lam.get_waiter("function_updated_v2")
    with open(out_path, "a") as out:
        for mem in MEMS:
            todo = [i for i in range(points) if (mem, i) not in done]
            if not todo:
                continue
            lam.update_function_configuration(FunctionName=function, MemorySize=mem)
            waiter.wait(FunctionName=function)
            for i in todo:
                point = f"m{mem}-{i}-{uuid.uuid4().hex[:8]}"
                utc = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                t0 = time.perf_counter()
                lam.update_function_configuration(FunctionName=function,
                                                  Environment={"Variables": {"PILOT_POINT": point}})
                t1 = time.perf_counter()
                waiter.wait(FunctionName=function)
                t2 = time.perf_counter()
                r = lam.invoke(FunctionName=function, InvocationType="RequestResponse",
                               Payload=json.dumps({"point_id": point}).encode())
                t3 = time.perf_counter()
                body = r["Payload"].read().decode()
                try:
                    rec = json.loads(body)
                except ValueError:
                    rec = {}
                row = {"mem": mem, "i": i, "point": point, "utc_start": utc,
                       "update_s": t1 - t0, "waiter_s": t2 - t1, "invoke_s": t3 - t2,
                       "fresh_environment": rec.get("fresh_environment"),
                       "point_matches": rec.get("point_env") == point == rec.get("point_request"),
                       "function_error": r.get("FunctionError"),
                       "retry_attempts": r["ResponseMetadata"].get("RetryAttempts", 0)}
                out.write(json.dumps(row) + "\n")
                out.flush()
                print(f"m{mem} {i}: update {row['update_s']:.2f}s waiter {row['waiter_s']:.2f}s "
                      f"invoke {row['invoke_s']:.2f}s fresh={row['fresh_environment']}", flush=True)


def r2_plan():
    """(R2 points per memory size, total lead seconds, total invoke bound seconds) from the registered
    schedule; the invoke bound of a point is the largest t_deliver hi of its storage, memory and workload."""
    import driver
    sys.path.insert(0, os.path.join(HERE, "../../../../prereg/design"))
    import r2_lead_grid
    hi = {}
    for (st, mem, w, _plan), (_lo, h) in r2_lead_grid.intervals(PRED_REV).items():
        hi[(st, mem, w)] = max(hi.get((st, mem, w), 0.0), h / 1000)
    pts = driver.registered_schedule()["points"]
    per_mem = {m: sum(1 for e in pts if e["function"].endswith(f"-m{m}")) for m in MEMS}
    lead_s = sum(e["point"]["plan"]["bg_lead_us"] for e in pts) / 1e6
    invoke_s = sum(hi[(driver.GRID_STORAGE[e["point"]["storage"]], e["function"].rsplit("-", 1)[1],
                       e["point"]["workload"])] for e in pts)
    return per_mem, lead_s, invoke_s


def p90(xs):
    return sorted(xs)[math.ceil(0.9 * len(xs)) - 1]


def estimate(rows, per_mem, lead_s, invoke_s):
    good = [r for r in rows if r["fresh_environment"] is True and r["point_matches"]
            and not r["function_error"] and r["retry_attempts"] == 0]
    out = {"rows": len(rows), "valid": len(good), "per_mem": {}}
    update_total = 0.0
    for m in MEMS:
        upd = [sum(r[k] for k in SEGMENTS) for r in good if r["mem"] == m]
        if not upd:
            raise SystemExit(f"no valid pilot row at {m} MB")
        out["per_mem"][m] = {"n": len(upd), "p90_update_waiter_s": p90(upd), "r2_points": per_mem[m]}
        update_total += per_mem[m] * p90(upd)
    init_s = sum(per_mem.values()) * INIT_LIMIT_S
    total_h = (update_total + init_s + lead_s + invoke_s) / 3600
    out.update(r2_points=sum(per_mem.values()), update_waiter_h=update_total / 3600,
               init_bound_h=init_s / 3600, lead_h=lead_s / 3600,
               invoke_bound_h=invoke_s / 3600, total_h=total_h, limit_h=LIMIT_H,
               decision="one driver" if total_h <= LIMIT_H else "four drivers, one per function")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--function", required=True)
    r.add_argument("--points", type=int, default=30)
    r.add_argument("--out", required=True)
    e = sub.add_parser("estimate")
    e.add_argument("pilot")
    a = ap.parse_args(argv)
    if a.cmd == "run":
        run(a.function, a.points, a.out)
    else:
        with open(a.pilot) as f:
            rows = [json.loads(l) for l in f if l.strip()]
        print(json.dumps(estimate(rows, *r2_plan()), indent=1))


if __name__ == "__main__":
    main()
