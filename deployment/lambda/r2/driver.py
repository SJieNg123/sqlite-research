"""R2 schedule and runner.

  driver.py schedule OUT.json
      The registered schedule (REGISTERED: seed, reps, prefix, storages, tmp_cold; the L grid is
      lead_grid.json next to this file, its sha256 recorded). Paired schedule of R3 dispatch-plan points (handler dispatch "plan", m = M_MAX) over every
      function, workload, seed, arm and pragma set. The arms are ARMS: four serial perpage plans,
      Dump serial chunked, Dump hybrid, and the Dump and Skel lead arms at every L of the lead grid
      for that storage, memory and workload (rule B, prereg/design/r2_lead_grid.py from #4's
      t_deliver; L = 0 is bg_start request, L > 0 is bg_start init with bg_lead_us = L in us).
      Each pair is one baseline plan point (no fg, no bg) and one arm point; within every
      (function, workload, arm, pragmas, rep) stratum exactly half the seeds run the baseline
      first. Pairs run in a seeded shuffle with their two points adjacent. tmp_cold is the R2b
      state chosen from fsdiag. The schedule is written in full before anything runs.

  driver.py run SCHEDULE.json OUT.jsonl --bundle-sha256 H --code-sha256 Z
      Refuses unless SCHEDULE.json is exactly the registered schedule (recomputed here, before any
      AWS call) and every function's deployed CodeSha256 is Z (base64 sha256 of
      r2.zip). For each point in order: write R2_POINT into the function's
      environment, which makes Lambda start a fresh environment, then invoke once
      with the point id and keep the record, the REPORT line's Duration and Init
      Duration, and the client's round trip. The client never retries: a retry
      would land in the same, no longer fresh, environment. A row is valid when
      the handler's measured_valid holds, REPORT carries Init Duration (the
      platform's own sign of a cold start) and the call needed no retry. Each row carries
      utc_start, the UTC time the point's configuration update began.
      Resumes after the last point in OUT.jsonl; a pair can then straddle the interruption.
"""
import argparse
import base64
import hashlib
import itertools
import json
import os
import random
import re
import sys
import time

WORKLOADS = ("A", "B", "C")
SEEDS = range(1, 11)
PRAGMAS = ("harness", "sqlite_default")
MEMS = (128, 256)
FUNCTION_TIMEOUT_S = int(next(l.split("=", 1)[1] for l in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "lambda.conf"))
                              if l.startswith("TIMEOUT_S=")))
REPORT = re.compile(r"REPORT RequestId: \S+\s+(.*)")


def function_name(prefix, f):
    return f"{prefix}-{f['storage']}-m{f['mem']}"


def functions(storages, tmp_cold):
    return [{"mem": m, "storage": s, "tmp_cold": tmp_cold if s == "tmp" else "none"}
            for m in MEMS for s in storages]


CHUNK_PAGES = 32   # pages per chunked hint on both platforms (prereg/HC1-amend1.md)
M_MAX = 100        # one invocation runs the first 100 queries; M in {1, 10, 100} come from its t_end_us
GRID_STORAGE = {"package": "squashfs", "tmp": "tmp"}
NO_PLAN = {"fg": None, "fg_hint": None, "bg": None, "bg_hint": None, "bg_start": None, "bg_lead_us": 0,
           "chunk_pages": CHUNK_PAGES}
SERIAL = [(f"{s} serial-perpage", {"fg": s, "fg_hint": "perpage"}) for s in ("Skel", "Skel+10", "Dump-N", "Dump")]
ARMS = SERIAL + [
    ("Dump serial-chunked", {"fg": "Dump", "fg_hint": "chunked"}),
    ("Dump hybrid", {"fg": "Skel", "fg_hint": "perpage", "bg": "Dump-Skel", "bg_hint": "chunked",
                     "bg_start": "request"}),
]
LEAD_PLANS = ("Dump", "Skel")
GRID_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lead_grid.json")
REGISTERED = {"seed": 20261221, "reps": 3, "prefix": "r2", "storages": ("package", "tmp"), "tmp_cold": "dontneed"}


def lead_arms(grid, f, w):
    """(name, plan) of the Dump and Skel lead arms at every L of the grid for this function and workload."""
    out = []
    for plan in LEAD_PLANS:
        for L in grid["L_ms"][f"{GRID_STORAGE[f['storage']]}/m{f['mem']}/{w}/{plan}"]:
            us = round(L * 1000)
            out.append((f"{plan} lead@{L}ms", {"bg": plan, "bg_hint": "chunked",
                                               "bg_start": "init" if us else "request", "bg_lead_us": us}))
    return out


def schedule(seed, reps, prefix, functions, grid):
    rng = random.Random(seed)
    pairs = []
    for f, w in itertools.product(functions, WORKLOADS):
        for (arm, plan), prag, rep in itertools.product(ARMS + lead_arms(grid, f, w), PRAGMAS, range(reps)):
            ab = set(rng.sample(list(SEEDS), len(SEEDS) // 2))
            for s in SEEDS:
                pair_id = f"{function_name(prefix, f)}|{w}|{s}|{arm}|{prag}|{rep}"
                arms = [("baseline", NO_PLAN), (arm, dict(NO_PLAN, **plan))]
                if s not in ab:
                    arms.reverse()
                pairs.append([{"function": function_name(prefix, f), "pair_id": pair_id, "position": i + 1,
                               "point": {"point_id": hashlib.sha256(f"{pair_id}|{a}".encode()).hexdigest()[:16],
                                         "workload": w, "seed": s, "label": a, "pragmas": prag,
                                         "dispatch": "plan", "plan": pl, "m": M_MAX, "storage": f["storage"],
                                         "tmp_cold": f["tmp_cold"]}}
                              for i, (a, pl) in enumerate(arms)])
    rng.shuffle(pairs)
    return {"seed": seed, "reps": reps, "prefix": prefix, "lead_grid": grid["source"],
            "points": [p for pair in pairs for p in pair]}


def registered_schedule():
    with open(GRID_PATH, "rb") as f:
        raw = f.read()
    r = REGISTERED
    sched = schedule(r["seed"], r["reps"], r["prefix"], functions(r["storages"], r["tmp_cold"]), json.loads(raw))
    sched["lead_grid_sha256"] = hashlib.sha256(raw).hexdigest()
    return sched


def parse_report(log_b64):
    text = base64.b64decode(log_b64).decode(errors="replace") if log_b64 else ""
    m = REPORT.search(text)
    if not m:
        return {"report": None}
    out = {"report": m.group(1).strip()}
    for k, v in re.findall(r"([A-Za-z ]+):\s*([\d.]+)", m.group(1)):
        out[k.strip().lower().replace(" ", "_")] = float(v)
    return out


def run(sched_path, out_path, bundle_sha256, code_sha256):
    with open(sched_path) as f:
        sched = json.load(f)
    if sched != registered_schedule():
        raise SystemExit(f"{sched_path} is not the registered schedule; write it with: driver.py schedule {sched_path}")
    import boto3
    from botocore.config import Config
    lam = boto3.client("lambda", config=Config(retries={"total_max_attempts": 1, "mode": "standard"},
                                               read_timeout=FUNCTION_TIMEOUT_S + 30, connect_timeout=10))
    done = set()
    if os.path.exists(out_path):
        with open(out_path) as f:
            done = {json.loads(l)["point"]["point_id"] for l in f if l.strip()}
    for fn in sorted({e["function"] for e in sched["points"]}):
        deployed = lam.get_function_configuration(FunctionName=fn)["CodeSha256"]
        if deployed != code_sha256:
            raise SystemExit(f"{fn} runs code {deployed}, not {code_sha256}")
    with open(out_path, "a") as out:
        for entry in sched["points"]:
            p = entry["point"]
            if p["point_id"] in done:
                continue
            fn = entry["function"]
            utc_start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            lam.update_function_configuration(FunctionName=fn,
                                              Environment={"Variables": {"R2_POINT": json.dumps(p)}})
            lam.get_waiter("function_updated_v2").wait(FunctionName=fn)
            payload = json.dumps({"point_id": p["point_id"], "bundle_sha256": bundle_sha256}).encode()
            t0 = time.perf_counter_ns()
            r = lam.invoke(FunctionName=fn, InvocationType="RequestResponse", LogType="Tail", Payload=payload)
            rtt_us = (time.perf_counter_ns() - t0) / 1000.0
            body = r["Payload"].read().decode()
            row = dict(entry, utc_start=utc_start, client_rtt_us=rtt_us, function_error=r.get("FunctionError"),
                       status=r["StatusCode"], code_sha256=code_sha256,
                       retry_attempts=r["ResponseMetadata"].get("RetryAttempts", 0),
                       **parse_report(r.get("LogResult")))
            try:
                row["record"] = json.loads(body)
            except ValueError:
                row["record"] = None
                row["raw_body"] = body[:2000]
            row["valid"] = bool(isinstance(row["record"], dict) and row["record"].get("measured_valid")
                                and "init_duration" in row and row["retry_attempts"] == 0)
            out.write(json.dumps(row) + "\n")
            out.flush()


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("schedule")
    s.add_argument("out")
    r = sub.add_parser("run")
    r.add_argument("schedule")
    r.add_argument("out")
    r.add_argument("--bundle-sha256", required=True)
    r.add_argument("--code-sha256", required=True)
    a = ap.parse_args()
    if a.cmd == "schedule":
        sched = registered_schedule()
        with open(a.out, "w") as f:
            json.dump(sched, f, indent=1)
        print(f"{len(sched['points'])} points -> {a.out}")
    else:
        run(a.schedule, a.out, a.bundle_sha256, a.code_sha256)


if __name__ == "__main__":
    sys.exit(main())
