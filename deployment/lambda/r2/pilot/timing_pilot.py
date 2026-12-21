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
      The decision rule registered in R2a (time estimate section):
        total = sum over memory sizes of (R2 points at that size x mean pilot (update + waiter + invoke))
                + R2 points x (EXTRA_INIT_UB_S + INVOKE_UB_S) + the schedule's total lead time
      One driver if total <= LIMIT_H hours; otherwise four drivers, one per function.
      The R2 point counts and lead time come from driver.registered_schedule().
"""
import argparse
import json
import os
import statistics
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

MEMS = (128, 256)
R2_FUNCTIONS = {"r2-package-m128", "r2-package-m256", "r2-tmp-m128", "r2-tmp-m256"}
EXTRA_INIT_UB_S = 3.0   # R2 init beyond a no-op (bundle, DB prep, /tmp copy, handle): R2a table's upper end
INVOKE_UB_S = 3.0       # R2 invoke work (fg delivery + 100 queries + network): R2a table's upper end
LIMIT_H = 48.0
SEGMENTS = ("update_s", "waiter_s", "invoke_s")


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
    """(R2 points per memory size, total lead seconds) from the registered schedule."""
    import driver
    pts = driver.registered_schedule()["points"]
    per_mem = {m: sum(1 for e in pts if e["function"].endswith(f"-m{m}")) for m in MEMS}
    lead_s = sum(e["point"]["plan"]["bg_lead_us"] for e in pts) / 1e6
    return per_mem, lead_s


def estimate(rows, per_mem, lead_s):
    good = [r for r in rows if r["fresh_environment"] is True and r["point_matches"]
            and not r["function_error"] and r["retry_attempts"] == 0]
    out = {"rows": len(rows), "valid": len(good), "per_mem": {}}
    total_s = 0.0
    for m in MEMS:
        mine = [r for r in good if r["mem"] == m]
        if not mine:
            raise SystemExit(f"no valid pilot row at {m} MB")
        cold = [sum(r[k] for k in SEGMENTS) for r in mine]
        seg = {k: statistics.mean(r[k] for r in mine) for k in SEGMENTS}
        out["per_mem"][m] = {"n": len(mine), "mean_cold_path_s": statistics.mean(cold),
                             "p90_cold_path_s": sorted(cold)[max(0, int(0.9 * len(cold)) - 1)], **seg}
        total_s += per_mem[m] * statistics.mean(cold)
    n = sum(per_mem.values())
    total_s += n * (EXTRA_INIT_UB_S + INVOKE_UB_S) + lead_s
    out.update(r2_points=n, lead_h=lead_s / 3600, other_ub_h=n * (EXTRA_INIT_UB_S + INVOKE_UB_S) / 3600,
               total_h=total_s / 3600, limit_h=LIMIT_H,
               decision="one driver" if total_s / 3600 <= LIMIT_H else "four drivers, one per function")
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
