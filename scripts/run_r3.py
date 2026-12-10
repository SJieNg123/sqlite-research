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
"""
import argparse
import datetime
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config/r3_dispatch.json"
BH = ROOT / "pipeline/engine/benchmark_harness/benchmark_harness"
SHM = Path(f"/dev/shm/r3-{os.getuid()}")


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
    pick = lambda key, xs: [x for x in xs if not getattr(args, key) or str(x) in getattr(args, key).split(",")]
    arms = pick("arms", [a["name"] for a in expand_arms(cfg)])
    arms = [a for a in expand_arms(cfg) if a["name"] in arms]
    reps = cfg["warmup_reps"] + (int(args.reps) if args.reps else cfg["reps"])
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


def run_id(r):
    slug = r["arm"]["name"].replace(" ", "_").replace("=", "").replace("+", "p")
    return f"{r['w']}-s{r['seed']:02d}-{r['setting']}-{r['config']}-{slug}-r{r['rep']:02d}"


def plan_files(cfg, out, w, seed):
    """fg/bg page lists for (w, seed): the frozen unified_v7 sets, Dump-Skel, and the union for the cold check."""
    d = out / "plans" / f"{w}-s{seed:02d}"
    if d.exists():
        return d
    d.mkdir(parents=True)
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
    return d


def harness_cmd(cfg, r, plans, rundir, ops_csv):
    c, a = cfg["cpu_configs"][r["config"]], r["arm"]
    cmd = [str(BH), "--db", str(ROOT / cfg["db"]),
           "--workload", str(ROOT / cfg["workload"].format(w=r["w"].lower(), seed=r["seed"])),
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


def cmd_run(args):
    sys.path.insert(0, str(ROOT / "scripts"))
    from bench_lock_held import require_bench_lock
    require_bench_lock("run_r3.py")
    if sh("git", "status", "--porcelain", "--untracked-files=no"):
        sys.exit("run_r3.py: tracked files have uncommitted changes; the git sha must describe the code")
    if not BH.exists():
        sys.exit(f"run_r3.py: {BH} is missing; build it through scripts/bench_lock.sh first")
    cfg, h = load_config()
    out = Path(args.outdir) if args.outdir else \
        ROOT / "results" / f"{datetime.date.today():%Y%m%d}-{sh('git', 'rev-parse', '--short=12', 'HEAD')}-{h}"
    out.mkdir(parents=True, exist_ok=True)
    runs = schedule(cfg, args)
    if not (out / "env.txt").exists():
        (out / "env.txt").write_text("".join(f"{k}={v}\n" for k, v in {
            "date_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "git": sh("git", "rev-parse", "HEAD"), "config_sha256_12": h,
            "harness_sha256": hashlib.sha256(BH.read_bytes()).hexdigest(),
            "argv": " ".join(sys.argv), "kernel": os.uname().release,
            "load": Path("/proc/loadavg").read_text().strip()}.items()))
        shutil.copy(CONFIG, out / "r3_dispatch.json")
    index = out / "index.tsv"
    if not index.exists():
        index.write_text("run\tattempt\trc\tw\tseed\tsetting\tconfig\tarm\trep\twarmup\tstart_utc\tend_utc\n")
    SHM.mkdir(exist_ok=True)
    fails = 0
    for i, r in enumerate(runs, 1):
        d = out / "runs" / run_id(r)
        if (d / ".done").exists():
            continue
        n = 1
        while (d / f"attempt-{n}").exists():
            n += 1
        a = d / f"attempt-{n}"
        a.mkdir(parents=True)
        ops = SHM / f"{run_id(r)}-{n}.csv"
        cmd = harness_cmd(cfg, r, plan_files(cfg, out, r["w"], r["seed"]), a, ops)
        (a / "cmd.txt").write_text(" ".join(cmd) + "\n")
        start = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")
        with open(a / "stdout.txt", "w") as so, open(a / "stderr.txt", "w") as se:
            rc = subprocess.run(cmd, stdout=so, stderr=se, cwd=ROOT).returncode
        end = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")
        for f in SHM.glob(f"{run_id(r)}-{n}*.csv"):
            with open(f) as src, open(a / "ops_head.csv", "w") as dst:
                for k, line in enumerate(src):
                    if k > cfg["timeline_ops"]:
                        break
                    dst.write(line)
            f.unlink()
        with open(index, "a") as f:
            f.write("\t".join(map(str, [run_id(r), n, rc, r["w"], r["seed"], r["setting"], r["config"],
                                        r["arm"]["name"], r["rep"], int(r["warmup"]), start, end])) + "\n")
        if rc == 0:
            (d / ".done").touch()
        else:
            fails += 1
        print(f"[{i}/{len(runs)}] {run_id(r)} rc={rc}", flush=True)
    print(f"run_r3.py: {len(runs)} runs, {fails} failed this pass; output {out}")
    return 1 if fails else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["plan", "run"])
    for f in ("workloads", "seeds", "settings", "configs", "arms", "reps", "outdir"):
        ap.add_argument(f"--{f}")
    args = ap.parse_args()
    return cmd_plan(args) if args.cmd == "plan" else cmd_run(args)


if __name__ == "__main__":
    sys.exit(main() or 0)
