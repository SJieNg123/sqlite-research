"""R2 schedule and runner.

  driver.py schedule OUT.json --seed N --reps R [--storages package,tmp] [--tmp-cold dontneed|none]
      Paired schedule over every function, workload, seed, strategy and pragma
      set. --tmp-cold is the R2b state chosen from fsdiag before the prereg is
      committed. Each pair is one baseline point and one strategy point; within every
      (function, workload, label, pragmas, rep) stratum exactly half the seeds
      run the baseline first. Pairs run in a seeded shuffle with their two arms
      adjacent. The schedule is written in full before anything runs.

  driver.py run SCHEDULE.json OUT.jsonl --bundle-sha256 H --code-sha256 Z
      Refuses unless every function's deployed CodeSha256 is Z (base64 sha256 of
      r2.zip). For each point in order: write R2_POINT into the function's
      environment, which makes Lambda start a fresh environment, then invoke once
      with the point id and keep the record, the REPORT line's Duration and Init
      Duration, and the client's round trip. The client never retries: a retry
      would land in the same, no longer fresh, environment. A row is valid when
      the handler's measured_valid holds, REPORT carries Init Duration (the
      platform's own sign of a cold start) and the call needed no retry.
      Resumes after the last point in OUT.jsonl.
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
LABELS = ("Skel", "Skel+10", "Dump-N", "Dump")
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


def schedule(seed, reps, prefix, functions):
    rng = random.Random(seed)
    pairs = []
    for f, w, label, prag, rep in itertools.product(functions, WORKLOADS, LABELS, PRAGMAS, range(reps)):
        ab = set(rng.sample(list(SEEDS), len(SEEDS) // 2))
        for s in SEEDS:
            pair_id = f"{function_name(prefix, f)}|{w}|{s}|{label}|{prag}|{rep}"
            arms = ["baseline", label] if s in ab else [label, "baseline"]
            pairs.append([{"function": function_name(prefix, f), "pair_id": pair_id, "position": i + 1,
                           "point": {"point_id": hashlib.sha256(f"{pair_id}|{a}".encode()).hexdigest()[:16],
                                     "workload": w, "seed": s, "label": a, "pragmas": prag,
                                     "dispatch": "perpage_madvise", "storage": f["storage"],
                                     "tmp_cold": f["tmp_cold"]}}
                          for i, a in enumerate(arms)])
    rng.shuffle(pairs)
    return {"seed": seed, "reps": reps, "prefix": prefix, "points": [p for pair in pairs for p in pair]}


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
    import boto3
    from botocore.config import Config
    lam = boto3.client("lambda", config=Config(retries={"total_max_attempts": 1, "mode": "standard"},
                                               read_timeout=FUNCTION_TIMEOUT_S + 30, connect_timeout=10))
    done = set()
    if os.path.exists(out_path):
        with open(out_path) as f:
            done = {json.loads(l)["point"]["point_id"] for l in f if l.strip()}
    sched = json.load(open(sched_path))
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
            lam.update_function_configuration(FunctionName=fn,
                                              Environment={"Variables": {"R2_POINT": json.dumps(p)}})
            lam.get_waiter("function_updated_v2").wait(FunctionName=fn)
            payload = json.dumps({"point_id": p["point_id"], "bundle_sha256": bundle_sha256}).encode()
            t0 = time.perf_counter_ns()
            r = lam.invoke(FunctionName=fn, InvocationType="RequestResponse", LogType="Tail", Payload=payload)
            rtt_us = (time.perf_counter_ns() - t0) / 1000.0
            body = r["Payload"].read().decode()
            row = dict(entry, client_rtt_us=rtt_us, function_error=r.get("FunctionError"),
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
    s.add_argument("--seed", type=int, required=True)
    s.add_argument("--reps", type=int, required=True)
    s.add_argument("--prefix", default="r2")
    s.add_argument("--storages", default="package,tmp")
    s.add_argument("--tmp-cold", choices=("dontneed", "none"), required=True)
    r = sub.add_parser("run")
    r.add_argument("schedule")
    r.add_argument("out")
    r.add_argument("--bundle-sha256", required=True)
    r.add_argument("--code-sha256", required=True)
    a = ap.parse_args()
    if a.cmd == "schedule":
        sched = schedule(a.seed, a.reps, a.prefix, functions(a.storages.split(","), a.tmp_cold))
        with open(a.out, "w") as f:
            json.dump(sched, f, indent=1)
        print(f"{len(sched['points'])} points -> {a.out}")
    else:
        run(a.schedule, a.out, a.bundle_sha256, a.code_sha256)


if __name__ == "__main__":
    sys.exit(main())
