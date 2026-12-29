#!/usr/bin/env python3
"""Runs of R3's dispatch plans (prereg/drafts/R3.md) from config/r3_dispatch.json.

  python3 scripts/run_r3.py plan [filters]                    print the run counts; runs nothing
  scripts/bench_lock.sh python3 scripts/run_r3.py run [filters] [--outdir DIR]

Filters (comma lists) narrow the configured grid for a smoke run: --workloads, --seeds,
--settings, --configs, --arms (arm names as expanded, e.g. "Dump lead L=200us"), --reps.
Every arm runs in-process through the harness's dispatch path (--timeline is always set),
so its cum(M) is t_end[M] in timeline.csv. Inside each (seed, rep) the cells run in a seeded
order. Configurations with a quota run in `systemd-run --user --scope`. Output, append-only:
<outdir>/env.txt, plans/, index.tsv, runs/<run>/attempt-<n>/ (harness record, timeline.csv,
the first timeline_ops+1 lines of the per-op CSV). A rerun resumes: runs with .done are
skipped. The default outdir is results/<date>-<git sha>-<config hash>.

Each run's validity (R3, 樣本、執行與有效性) goes into index.tsv as valid and void_reasons. A void run
is not retried, except for load (below): rc (harness failed), cold (verify_cold_pct is not 0 after the reset),
hints (planned pages differ from the record, or a hint failed), cpu_max (a quota scope's
cpu.max differs from the config), lead (L > 0 in a configuration with lead_checked: the helper's
first hint is more than lead_tolerance_us from t0 - L; L > 0 in any other configuration: the actual
lead -helper_start, which the analysis uses, is missing or negative; L = 0 in every configuration:
the wake-up is more than lead_tolerance_us from t0), oracle (rows or bytes
of the first timeline_ops queries differ from plans/<w-seed>/oracle.csv, computed from the
database before any run), timeline (fewer than timeline_ops rows), chunk_pages (an arm with a chunked hint while
chunk_pages exceeds read_ahead_kb * 1024 / 4096, the most pages one WILLNEED delivers, or while
read_ahead_kb cannot be read), load_before (the measurement CPUs stayed loaded for longer than
cpu_guard.gate waits; the harness is not run), load_during (they were loaded while the run ran).
Each index.tsv row also carries the loadavg fingerprint and the load record of scripts/cpu_guard.py
(GUARD_FIELDS). The two load reasons need registered thresholds in config/load_guard.json; without
them the record says guard_mode=record and no run is void for load.

Retries. A load void is an attempt whose harness exited 0 and whose void reasons are all
load_before or load_during (cpu_guard.is_load_void); a void for load plus another reason, or with a
failed harness, is not one. A run with a load void is retried in a later pass of the same invocation:
after the first pass over every run, up to MAX_LOAD_RETRIES (3) more passes over the runs still
pending. Only completed attempts, those with a row in index.tsv, are counted. .done is set when an
attempt finishes with rc 0 and is not a load void, and when the 4th completed load void finishes
(void for good, listed at the end of the invocation), so a run has at most 4 load-void attempts. A
harness that failed (rc != 0) keeps its old rule: no .done, and every rerun of the outdir tries it
again, with no cap; the end of the invocation lists those runs and the exit code is 1 while any run
of the schedule has no .done. An attempt directory with no index.tsv row (interrupted) counts toward
nothing and is renamed interrupted-<n> before the next attempt, so attempt-<n> are the completed
attempts. index.tsv has one row per completed attempt; load_retry is the number of earlier completed
load-void attempts of the run (0 for the first attempt, 1..3 for a retry), and the same number ends
each line of load_void.tsv.
"""
import argparse
import datetime
import hashlib
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config/r3_dispatch.json"
RES = Path(os.environ["DIAG_RES_ROOT"])   # diag-c3a: the harness, database and workloads are read from this checkout
BH = RES / "pipeline/engine/benchmark_harness/benchmark_harness"
def db_path(cfg):
    """diag-c3a: DIAG_DB when set (v4: the old runner's copy), else the database under RES (v3)."""
    return Path(os.environ["DIAG_DB"]) if os.environ.get("DIAG_DB") else RES / cfg["db"]
SHM = Path(f"/dev/shm/r3-{os.getuid()}")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cpu_guard  # noqa: E402  (scripts/cpu_guard.py)
import frozen_hotsets  # noqa: E402  (scripts/frozen_hotsets.py)
import types  # noqa: E402
NO_GATE = types.SimpleNamespace(clear=True)
NO_SPAN = types.SimpleNamespace(over=False)


def load_config():
    cfg = json.loads(CONFIG.read_text())
    return cfg, hashlib.sha256(CONFIG.read_bytes()).hexdigest()[:12]


def expand_arms(cfg):
    out = []
    for a in cfg["arms"]:
        lead = a.get("bg_lead_us", 0)
        for L in (cfg[lead] if isinstance(lead, str) else [lead]):
            name = a["name"] + (f" L={L}us" if isinstance(lead, str) else "")
            out.append(dict(a, name=name, bg_lead_us=L))
    return out


def schedule(cfg, args):
    def pick(key, xs):
        want = getattr(args, key)
        if want is None:
            return list(xs)
        names = [str(x) for x in xs]
        unknown = [v for v in want.split(",") if v not in names]
        if unknown:
            sys.exit(f"run_r3.py: --{key} {','.join(unknown)} matches nothing; choose from: {', '.join(names)}")
        return [x for x in xs if str(x) in want.split(",")]
    arms = pick("arms", [a["name"] for a in expand_arms(cfg)])
    arms = [a for a in expand_arms(cfg) if a["name"] in arms]
    reps = cfg["warmup_reps"] + (int(args.reps) if args.reps is not None else cfg["reps"])
    cells = [(w, st, c, a) for w in pick("workloads", cfg["workloads"]) for st in pick("settings", cfg["settings"])
             for c in pick("configs", cfg["cpu_configs"]) for a in arms]
    rng = random.Random(cfg["rotation_seed"])
    runs = []
    for seed in pick("seeds", cfg["seeds"]):
        for rep in range(reps):
            block = list(cells)
            rng.shuffle(block)
            runs += [dict(w=w, seed=seed, setting=st, config=c, arm=a, rep=rep, warmup=rep < cfg["warmup_reps"])
                     for w, st, c, a in block]
    return runs


def fingerprint(cpu):
    """Host, kernel, microcode of the pinned core, the database's disk and the harness build,
    recorded with every run (one implementation: run_experiment.system_fingerprint)."""
    sys.path.insert(0, str(ROOT))
    import run_experiment
    return run_experiment.system_fingerprint(cpu)


def run_id(r):
    slug = r["arm"]["name"].replace(" ", "_").replace("=", "").replace("+", "p")
    return f"{r['w']}-s{r['seed']:02d}-{r['setting']}-{r['config']}-{slug}-r{r['rep']:02d}"


def plan_files(cfg, out, w, seed):
    """fg/bg page lists for (w, seed): the frozen unified_v7 sets, Dump-Skel, the union for the cold
    check, and oracle.csv. Written into a temporary directory and renamed, so a killed run never
    leaves a partial set behind. With FROZEN_HOTSETS set the page lists are copies of the files
    config/final_batch_hotsets.json names for this invocation (scripts/frozen_hotsets.py)."""
    d = out / "plans" / f"{w}-s{seed:02d}"
    if d.exists():
        return d
    final, d = d, out / "plans" / f".{w}-s{seed:02d}.tmp-{os.getpid()}"
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    if frozen_hotsets.active():      # the final batch: the frozen files, at the paths built ones have
        for name in (*cfg["plans"], "Dump-Skel", "union"):
            (d / f"{name}.csv").write_bytes(frozen_hotsets.frozen_bytes(final / f"{name}.csv"))
    else:
        pages = {}
        for name, stem in cfg["plans"].items():
            src = ROOT / cfg["plan_source"].format(w=w, seed=seed, stem=stem)
            lines = src.read_text().splitlines()
            pages[name] = [l for l in lines[1:] if l.strip()]
            (d / f"{name}.csv").write_text("\n".join(lines) + "\n")
        skel = {l.split(",")[0] for l in pages["Skel"]}
        (d / "Dump-Skel.csv").write_text("page_number,file_offset\n" + "".join(
            l + "\n" for l in pages["Dump"] if l.split(",")[0] not in skel))
        union = sorted({l for v in pages.values() for l in v}, key=lambda l: int(l.split(",")[0]))
        (d / "union.csv").write_text("page_number,file_offset\n" + "".join(l + "\n" for l in union))
    keys = [int(l.split()[1]) for l in (RES / cfg["workload"].format(w=w.lower(), seed=seed)).read_text().splitlines()
            if l.startswith("read ")][:cfg["timeline_ops"]]
    db = sqlite3.connect(f"file:{db_path(cfg)}?mode=ro", uri=True)
    rows = [db.execute("SELECT count(*), coalesce(sum(length(CAST(payload AS BLOB))), 0) FROM items WHERE id = ?",
                       (k,)).fetchone() for k in keys]
    db.close()
    (d / "oracle.csv").write_text("op_no,rows_returned,bytes_returned\n" + "".join(
        f"{i},{r[0]},{r[1]}\n" for i, r in enumerate(rows, 1)))
    d.rename(final)
    return final


PAGE = 4096


def chunk_cap_problem(cfg, arm, read_ahead_kb):
    """Why a chunked hint of this arm could be cut short, or None. One POSIX_FADV_WILLNEED delivers
    only the first read_ahead_kb * 1024 / PAGE pages of its range and still returns success, so a
    chunk larger than that would hint pages it never delivers. Per-page hints are one page long."""
    if "chunked" not in (arm.get("fg") and arm.get("fg_hint"), arm.get("bg") and arm.get("bg_hint")):
        return None
    if not str(read_ahead_kb).isdigit():
        return f"read_ahead_kb is {read_ahead_kb!r}, so the chunk_pages cap cannot be checked"
    cap = int(read_ahead_kb) * 1024 // PAGE
    if cfg["chunk_pages"] > cap:
        return f"chunk_pages {cfg['chunk_pages']} > read_ahead_kb {read_ahead_kb} * 1024 / {PAGE} = {cap}"
    return None


def validity(cfg, r, a, plans, rc, read_ahead_kb):
    """Reasons to void one run (empty = valid), the actual lead in us, and printable details."""
    import csv
    import glob
    import re
    reasons, lead, details = [], "", []
    cap = chunk_cap_problem(cfg, r["arm"], read_ahead_kb)
    if cap:
        reasons.append("chunk_pages")
        details.append(cap)
    if rc != 0:
        return reasons + ["rc"], lead, details
    logs = glob.glob(str(a / "run-*.log"))
    log = Path(logs[0]).read_text() if logs else ""
    get = lambda pat: (re.search(pat, log) or [None, None])[1]
    if get(r"verify_cold_pct=([\d.]+)") != "0.0":
        reasons.append("cold")
    arm, c = r["arm"], cfg["cpu_configs"][r["config"]]
    count = lambda name: sum(1 for l in (plans / f"{name}.csv").read_text().splitlines()[1:] if l.strip())
    want = (count(arm["fg"]) if arm.get("fg") else 0, count(arm["bg"]) if arm.get("bg") else 0)
    got = (get(r"fg_pages=(\d+)"), get(r"bg_pages=(\d+)"))
    if got != tuple(str(x) for x in want) or get(r"fg_errors=(\d+)") != "0" or get(r"bg_errors=(\d+)") != "0":
        reasons.append("hints")
    if c["cpu_max"] and get(r"dispatch_cpu_stat M=\d+ .*?cpu_max=(\d+ \d+)") != c["cpu_max"]:
        reasons.append("cpu_max")
    if arm.get("bg"):
        L = int(arm["bg_lead_us"])
        start_ns = get(r"helper_start=(-?\d+)")
        start, wake = int(start_ns or 0) / 1000, int(get(r"helper_wake=(-?\d+)") or 0) / 1000
        lead = f"{-start:.1f}"
        if L > 0 and not c["lead_checked"]:
            if start_ns is None or -start < 0:
                reasons.append("lead")
        elif abs((-start if L > 0 else -wake) - L) > cfg["lead_tolerance_us"]:
            reasons.append("lead")
    rows = lambda f: list(csv.DictReader(f.read_text().splitlines())) if f.exists() else []
    tl = rows(a / "timeline.csv")
    if len(tl) < cfg["timeline_ops"]:
        reasons.append("timeline")
    ops = {row["op_no"]: (row["rows_returned"], row["bytes_returned"]) for row in rows(a / "ops_head.csv")}
    oracle = {row["op_no"]: (row["rows_returned"], row["bytes_returned"]) for row in rows(plans / "oracle.csv")}
    if any(ops.get(k) != v for k, v in oracle.items()):
        reasons.append("oracle")
    return reasons, lead, details


def harness_cmd(cfg, r, plans, rundir, ops_csv):
    c, a = cfg["cpu_configs"][r["config"]], r["arm"]
    cmd = [str(BH), "--db", str(db_path(cfg)),
           "--workload", str(RES / cfg["workload"].format(w=r["w"].lower(), seed=r["seed"])),
           "--readonly", "--require-read-first", "--warm-cpu-ms", str(cfg["warm_cpu_ms"]), "--cpu", str(cfg["cpu"]),
           "--drop-caches-script", cfg["drop_caches"], "--verify-hotset", str(plans / "union.csv"),
           "--record-dir", str(rundir), "--output", str(ops_csv),
           "--timeline", str(rundir / "timeline.csv"), "--timeline-ops", str(cfg["timeline_ops"]),
           "--chunk-pages", str(cfg["chunk_pages"]), "--post-spin-wait-ms", str(c["post_spin_wait_ms"]),
           "--helper-cpu", str(c["helper_cpu"]), "--lead-wait", c["lead_wait"]] + cfg["settings"][r["setting"]]
    if cfg["timeline_only"]:
        cmd.append("--timeline-only")
    if a.get("fg"):
        cmd += ["--fg-plan", str(plans / f"{a['fg']}.csv"), "--fg-hint", a["fg_hint"]]
    if a.get("bg"):
        cmd += ["--bg-plan", str(plans / f"{a['bg']}.csv"), "--bg-hint", a["bg_hint"], "--bg-lead-us", str(a["bg_lead_us"])]
    if c["quota"]:
        cmd = ["systemd-run", "--user", "--scope", "--quiet", "-p", f"CPUQuota={c['quota']}",
               "-p", f"CPUQuotaPeriodSec={c['period']}", "--"] + cmd
    return cmd


def cmd_plan(args):
    cfg, h = load_config()
    runs = schedule(cfg, args)
    dims = {k: sorted({str(r[k]) if k != "arm" else r["arm"]["name"] for r in runs})
            for k in ("w", "seed", "setting", "config", "arm")}
    for k, v in dims.items():
        print(f"{k}: {len(v)}  {', '.join(v)}")
    print(f"runs: {len(runs)} ({sum(r['warmup'] for r in runs)} warmup); config hash {h}")


def sh(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT).stdout.strip()


INDEX_HEADER = "\t".join(["run", "attempt", "rc", "w", "seed", "setting", "config", "arm", "rep", "warmup",
                          "start_utc", "end_utc", "valid", "void_reasons", "lead_actual_us", "host", "kernel",
                          "microcode", "disk", "read_ahead_kb", "harness", "loadavg", "load_retry", *cpu_guard.GUARD_FIELDS]) + "\n"
MAX_ATTEMPTS = cpu_guard.MAX_LOAD_RETRIES + 1   # completed load-void attempts of a run
is_load_void = cpu_guard.is_load_void


def completed_attempts(index):
    """{run: [(attempt, rc, void reasons)]} of the rows of index.tsv, in file order. A line cut
    short by a crash is not a completed attempt."""
    lines = index.read_text().splitlines()
    head = lines[0].split("\t")
    out = {}
    for ln in lines[1:]:
        f = ln.split("\t")
        if len(f) == len(head):
            row = dict(zip(head, f))
            out.setdefault(row["run"], []).append((int(row["attempt"]), int(row["rc"]), [x for x in row["void_reasons"].split(",") if x]))
    return out


RENAMES_FILE = "renames.tsv"
RENAMES_HEADER = "utc\trun\told_name\tnew_name\treason\n"


def set_aside_interrupted(d, completed, out):
    """Rename the attempt directories of run directory d that have no index.tsv row to
    interrupted-<n>, so that attempt-<n> are exactly the completed attempts. Every rename is
    appended to <out>/renames.tsv (utc, run, old name, new name, reason; header written once)
    and printed. A rename whose row was lost (the runner died between the two) is logged on the
    next pass over d, with the reason "rename found unlogged"."""
    log = Path(out) / RENAMES_FILE
    for p in sorted(d.glob("attempt-*")):
        k = int(p.name.split("-")[1])
        if k not in completed:
            dst, i = d / f"interrupted-{k}", 1
            while dst.exists():
                i += 1
                dst = d / f"interrupted-{k}.{i}"
            p.rename(dst)
            log_rename(log, d.name, p.name, dst.name, "no index.tsv row")
    found = sorted(q.name for q in d.glob("interrupted-*"))
    if found:
        rows = [r.split("\t") for r in log.read_text().splitlines()[1:]] if log.exists() else []
        logged = {(r[1], r[3]) for r in rows}
        for name in found:
            if (d.name, name) not in logged:
                log_rename(log, d.name, "attempt-" + name.split("-")[1].split(".")[0], name, "rename found unlogged")


def log_rename(log, run, old, new, reason):
    line = "\t".join((datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ"), run, old, new, reason))
    with open(log, "a") as f:
        if f.tell() == 0:
            f.write(RENAMES_HEADER)
        f.write(line + "\n")
    print(f"  RENAMED {line}", flush=True)


def ensure_index(index):
    """index.tsv with INDEX_HEADER; a resumed output written by an older run_r3.py (other columns)
    stops the run instead of mixing two row formats under one header."""
    if not index.exists():
        index.write_text(INDEX_HEADER)
    elif index.read_text().split("\n", 1)[0] + "\n" != INDEX_HEADER:
        sys.exit(f"run_r3.py: {index} was written by an older run_r3.py (different columns); use a new --outdir")
    return index


def run_attempt(cfg, out, r, index):
    """One attempt of run r: the load gate (scripts/cpu_guard.py), then the harness, then the
    load span, the validity judgement and one index.tsv row. A gate that does not clear voids the
    attempt without running the harness (reason load_before). Load during the run adds the reason
    load_during to the validity reasons. Both go to load_void.tsv in the attempt directory, with the
    retry number. A load void is retried by a later pass or rerun until the 4th completed load void
    (module docstring), any other void is not, and an attempt whose harness failed (rc != 0) is
    retried by a rerun without a cap. Returns (rc, reasons, details), rc 0 for a load_before void."""
    d = out / "runs" / run_id(r)
    prior = completed_attempts(index).get(run_id(r), [])
    d.mkdir(parents=True, exist_ok=True)
    set_aside_interrupted(d, {k for k, _rc, _why in prior}, out)
    n = max((k for k, _rc, _why in prior), default=0) + 1
    a = d / f"attempt-{n}"
    load_retry = sum(is_load_void(rc, why) for _k, rc, why in prior)
    a.mkdir(parents=True)
    g = NO_GATE                               # diag-c3a: no gate window, no span, no record
    fp = fingerprint(cfg["cpu"])              # before the run: the read_ahead_kb it runs with
    start = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")
    if g.clear:
        ops = SHM / f"{run_id(r)}-{n}.csv"
        cmd = harness_cmd(cfg, r, plan_files(cfg, out, r["w"], r["seed"]), a, ops)
        (a / "cmd.txt").write_text(" ".join(cmd) + "\n")
        with open(a / "stdout.txt", "w") as so, open(a / "stderr.txt", "w") as se:
            rc = subprocess.run(cmd, stdout=so, stderr=se, cwd=RES).returncode
        sp = NO_SPAN
        end = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")
        guard = {k: "" for k in cpu_guard.GUARD_FIELDS}
        for f in SHM.glob(f"{run_id(r)}-{n}*.csv"):
            with open(f) as src, open(a / "ops_head.csv", "w") as dst:
                for k, line in enumerate(src):
                    if k > cfg["timeline_ops"]:
                        break
                    dst.write(line)
            f.unlink()
        reasons, lead, details = validity(cfg, r, a, plan_files(cfg, out, r["w"], r["seed"]), rc, fp["read_ahead_kb"])
        if sp.over:
            cpu_guard.log_void(a, "run_r3", run_id(r), "load_during", g, sp, load_retry)
            reasons.append("load_during")
            details.append(f"load during the run: residual rq {sp.res.rq_ms:.1f} ms, stat {sp.res.stat_ms:.1f} ms "
                           f"over {sp.res.T_s:.3f} s")
    else:
        rc, lead = 0, ""
        end = start
        cpu_guard.log_void(a, "run_r3", run_id(r), "load_before", g, load_retry=load_retry)
        guard = cpu_guard.record(g)
        reasons, details = ["load_before"], [f"load before the run for {g.waited_s}s: residual rq {g.res.rq_ms:.1f} ms, "
                                             f"stat {g.res.stat_ms:.1f} ms over {g.res.T_s:.3f} s"]
    with open(index, "a") as f:
        f.write("\t".join(map(str, [run_id(r), n, rc, r["w"], r["seed"], r["setting"], r["config"],
                                    r["arm"]["name"], r["rep"], int(r["warmup"]), start, end,
                                    int(not reasons), ",".join(reasons), lead,
                                    fp["host"], fp["kernel"], fp["microcode"], fp["disk"], fp["read_ahead_kb"],
                                    fp["harness"], fp["loadavg"], load_retry, *(guard[k] for k in cpu_guard.GUARD_FIELDS)])) + "\n")
    load_void = is_load_void(rc, reasons)
    if (rc == 0 and not load_void) or (load_void and load_retry + 1 >= MAX_ATTEMPTS):
        (d / ".done").touch()        # a void run is recorded, not retried (R3: report the void rate), except for load
    return rc, reasons, details


def cmd_run(args):
    sys.path.insert(0, str(ROOT / "scripts"))
    from bench_lock_held import require_bench_lock
    require_bench_lock("run_r3.py")
    cfg, h = load_config()
    if sh("git", "status", "--porcelain", "--untracked-files=no"):
        sys.exit("run_r3.py: tracked files have uncommitted changes; the git sha must describe the code")
    if not BH.exists():
        sys.exit(f"run_r3.py: {BH} is missing; build it through scripts/bench_lock.sh first")
    out = Path(args.outdir) if args.outdir else \
        ROOT / "results" / f"{datetime.date.today():%Y%m%d}-{sh('git', 'rev-parse', '--short=12', 'HEAD')}-{h}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "diag.txt").write_text(f"runner_cpus={','.join(map(str, sorted(os.sched_getaffinity(0))))}\n"
                                  f"res_root={RES}\ndb={db_path(cfg)}\nbh={BH}\n")
    runs = schedule(cfg, args)
    if not (out / "env.txt").exists():
        (out / "env.txt").write_text("".join(f"{k}={v}\n" for k, v in {
            "date_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "git": sh("git", "rev-parse", "HEAD"), "config_sha256_12": h,
            "harness_sha256": hashlib.sha256(BH.read_bytes()).hexdigest(),
            "argv": " ".join(sys.argv), **fingerprint(cfg["cpu"]),
            "load": Path("/proc/loadavg").read_text().strip()}.items()))
        shutil.copy(CONFIG, out / "r3_dispatch.json")
    for w, seed in sorted({(r["w"], r["seed"]) for r in runs}):
        plan_files(cfg, out, w, seed)        # every plan and oracle exists before the first run
    index = ensure_index(out / "index.tsv")
    SHM.mkdir(exist_ok=True)
    fails = 0
    pending = []        # runs whose latest attempt was a load void and has no .done

    def done(r):
        return (out / "runs" / run_id(r) / ".done").exists()

    def attempt(label, r):
        nonlocal fails
        rc, reasons, details = run_attempt(cfg, out, r, index)
        if rc != 0:
            fails += 1
        print(f"[{label}] {run_id(r)} rc={rc} {'valid' if not reasons else 'void:' + ','.join(reasons)}"
              + "".join(f" ({d})" for d in details), flush=True)
        return is_load_void(rc, reasons) and not done(r)
    for i, r in enumerate(runs, 1):
        if done(r):
            continue
        if attempt(f"{i}/{len(runs)}", r):
            pending.append(r)
    for retry in range(1, cpu_guard.MAX_LOAD_RETRIES + 1):
        pending = [r for r in pending if attempt(f"retry {retry}", r)]
    history = completed_attempts(index)
    unfinished = [r for r in runs if not done(r)]
    for r in runs:
        last = history.get(run_id(r), [])[-1:]
        if done(r) and last and is_load_void(last[0][1], last[0][2]):
            print(f"run_r3.py: {run_id(r)} is void for load after {MAX_ATTEMPTS} load-void attempts", flush=True)
        elif not done(r) and last and last[0][1] != 0:
            print(f"run_r3.py: {run_id(r)} failed (rc={last[0][1]}) at attempt {last[0][0]} and has no .done; a rerun tries it again", flush=True)
    print(f"run_r3.py: {len(runs)} runs, {fails} failed this pass, {len(unfinished)} without .done; output {out}")
    return 1 if unfinished else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["plan", "run"])
    for f in ("workloads", "seeds", "settings", "configs", "arms", "reps", "outdir"):
        ap.add_argument(f"--{f}")
    args = ap.parse_args()
    return cmd_plan(args) if args.cmd == "plan" else cmd_run(args)


if __name__ == "__main__":
    sys.exit(main() or 0)
