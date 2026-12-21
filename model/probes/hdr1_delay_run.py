#!/usr/bin/env python3
"""Driver for probe D (prereg/R4-calib-D.md): time since the page-2 hint vs the CPU's state after
idling, for SQLite's header read with page 2 resident.

  hdr1_delay_run.py build     compile hdr1_delay_probe.c into model/microbench/build/hdr1_delay_probe
  hdr1_delay_run.py plan      print the cells, sample counts and a time estimate; runs nothing
  scripts/bench_lock.sh python3 -I model/probes/hdr1_delay_run.py run
                              measure; refuses to start unless this process holds the bench lock,
                              on a dirty tree, with a stale binary, or when the results directory exists

One probe process per round; inside a round every cell gets the same number of samples, shuffled
with a fixed seed. Results go to results/<date>-<git-sha>-hdr1delay-<config-hash>/, never overwritten.
Judge: python3 -I model/probes/hdr1_delay_judge.py results/<dir>
"""
import argparse
import csv
import datetime
import hashlib
import json
import os
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "model" / "microbench"))
import run_calib  # noqa: E402  (lock check, DB, helper, fingerprint: the same as part A)

SCRATCH_DIR = ROOT / "model" / "microbench" / "build"   # where the code check put its scratch file
SRC, BIN = HERE / "hdr1_delay_probe.c", ROOT / "model" / "microbench" / "build" / "hdr1_delay_probe"   # ignored build dir

DESIGN = {
    "cpu": run_calib.DESIGN["cpu"],
    "spin_ms": 10,
    "seed": 20261212,
    "rounds": 5,
    "per_cell_per_round": 10,
    "storages": ["mmap", "pread"],
    "waits": [["none", 0], ["busy", 1], ["busy", 10], ["busy", 100], ["sleep", 1], ["sleep", 10], ["sleep", 100]],
}
COLUMNS = ["round", "pid", "idx", "storage", "mode", "d_ms", "pre_resident", "primed", "poll_us", "since_hint_us",
           "wait_us", "idle_us", "freq_hint_khz", "freq_pre_khz", "freq_post_khz", "t_ns", "rc", "majflt",
           "minflt", "post_pages", "post_file"]
EST_S_PER_SAMPLE = (0.4, 0.8)   # A ran 0.61 s per sample over all its kinds; not measured for D


def config_hash():
    return hashlib.sha256(json.dumps(DESIGN, sort_keys=True).encode()).hexdigest()[:8]


def schedule():
    """[(round, [(idx, storage, mode, d_ms), ...]), ...] in run order."""
    rng = random.Random(DESIGN["seed"])
    out, idx = [], 0
    for r in range(1, DESIGN["rounds"] + 1):
        block = [(st, m, d) for st in DESIGN["storages"] for m, d in DESIGN["waits"]
                 for _ in range(DESIGN["per_cell_per_round"])]
        rng.shuffle(block)
        rows = []
        for st, m, d in block:
            rows.append((idx, st, m, d))
            idx += 1
        out.append((r, rows))
    return out


def cmd_build(_):
    BIN.parent.mkdir(exist_ok=True)
    subprocess.run(["cc", "-O2", "-Wall", "-Wextra", "-o", str(BIN), str(SRC)], check=True)
    print(f"built {BIN.relative_to(ROOT)}")


def cmd_plan(_):
    sched = schedule()
    cells = {}
    for _, rows in sched:
        for _, st, m, d in rows:
            cells[st, m, d] = cells.get((st, m, d), 0) + 1
    print("storage\tmode\td_ms\tsamples")
    for key in sorted(cells):
        print("\t".join(map(str, key)) + f"\t{cells[key]}")
    total = sum(cells.values())
    lo, hi = (total * s / 60 for s in EST_S_PER_SAMPLE)
    print(f"# {len(sched)} processes, {total} samples, {len(cells)} cells; config hash {config_hash()}")
    print(f"# time: guess {lo:.0f} to {hi:.0f} min (not measured)")


def preflight():
    if os.sched_getaffinity(0) != run_calib.BENCH_CPUS:
        sys.exit(f"hdr1_delay_run: CPU mask {sorted(os.sched_getaffinity(0))} is not 8-15; run under scripts/bench_lock.sh")
    if not run_calib.holds_bench_lock():
        sys.exit("hdr1_delay_run: this process does not hold the bench lock; run under scripts/bench_lock.sh")
    if run_calib.sh("git", "status", "--porcelain", "--untracked-files=no"):
        sys.exit("hdr1_delay_run: the working tree has uncommitted changes; commit first")
    if not BIN.exists() or BIN.stat().st_mtime < SRC.stat().st_mtime:
        sys.exit("hdr1_delay_run: the probe binary is missing or older than its source; run `build` first")
    if not (os.path.exists(run_calib.HELPER) and os.stat(run_calib.HELPER).st_mode & 0o4000):
        sys.exit(f"hdr1_delay_run: {run_calib.HELPER} is missing or not setuid")
    db_sha = hashlib.sha256(run_calib.DB.read_bytes()).hexdigest()
    if not db_sha.startswith(run_calib.DB_SHA256_PREFIX):
        sys.exit(f"hdr1_delay_run: {run_calib.DB} sha256 {db_sha[:8]} is not {run_calib.DB_SHA256_PREFIX}")
    return db_sha


def block_device(path):
    """'<source> <fstype> disk=<whole disk>' of the filesystem holding path, e.g. '/dev/nvme1n1 xfs disk=nvme1n1'."""
    src = run_calib.sh("findmnt", "-no", "SOURCE,FSTYPE", "-T", str(path))
    dev = src.split()[0] if src else ""
    disk = run_calib.sh("lsblk", "-no", "PKNAME", dev).strip() or run_calib.sh("lsblk", "-dno", "NAME", dev).strip()
    return f"{src} disk={disk or 'unknown'}"


def env_text(db_sha):
    def read(p):
        try:
            return Path(p).read_text().strip()
        except OSError as e:
            return f"unreadable ({e.strerror})"
    cpu = DESIGN["cpu"]
    lines = {
        "date_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "git_sha": run_calib.sh("git", "rev-parse", "HEAD"),
        "config_hash": config_hash(),
        "design": json.dumps(DESIGN, sort_keys=True),
        "probe_c_sha256": hashlib.sha256(SRC.read_bytes()).hexdigest(),
        "probe_bin_sha256": hashlib.sha256(BIN.read_bytes()).hexdigest(),
        "db": str(run_calib.DB.relative_to(ROOT)),
        "db_sha256": db_sha,
        "kernel": os.uname().release,
        "governor": read(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_governor"),
        "epp": read(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/energy_performance_preference"),
        "cpufreq_driver": read(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_driver"),
        "read_ahead_kb": read("/sys/block/nvme1n1/queue/read_ahead_kb"),
        # described only (amendment 1): the block devices of the DB and of the code check's scratch file,
        # and the NVMe driver's APST limit
        "db_block_device": block_device(run_calib.DB),
        "scratch_dir": str(SCRATCH_DIR.relative_to(ROOT)),
        "scratch_block_device": block_device(SCRATCH_DIR),
        "nvme_core_default_ps_max_latency_us": read("/sys/module/nvme_core/parameters/default_ps_max_latency_us"),
        "uptime_load": read("/proc/loadavg"),
    }
    return "".join(f"{k}={v}\n" for k, v in lines.items())


def cmd_run(_):
    db_sha = preflight()
    day = datetime.date.today().isoformat()
    out = ROOT / "results" / f"{day}-{run_calib.sh('git', 'rev-parse', '--short=7', 'HEAD')}-hdr1delay-{config_hash()}"
    out.mkdir(parents=True, exist_ok=False)
    (out / "plans").mkdir()
    (out / "env.txt").write_text(env_text(db_sha))
    fingerprint = run_calib.fingerprinter(out)
    fingerprint("run_start")
    raw = out / "raw.csv"
    raw.write_text(",".join(COLUMNS) + "\n")
    sched = schedule()
    for r, rows in sched:
        plan = out / "plans" / f"r{r:02d}.csv"
        with open(plan, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["idx", "storage", "mode", "d_ms"])
            w.writerows(rows)
        cmd = [str(BIN), "--db", str(run_calib.DB), "--plan", str(plan), "--out", str(raw),
               "--helper", run_calib.HELPER, "--round", str(r), "--cpu", str(DESIGN["cpu"]),
               "--spin-ms", str(DESIGN["spin_ms"])]
        print(f"[{r}/{len(sched)}] round {r}: {len(rows)} samples", flush=True)
        fingerprint(f"r{r:02d}_start")
        if subprocess.run(cmd).returncode != 0:
            fingerprint(f"r{r:02d}_failed")
            sys.exit(f"hdr1_delay_run: probe failed in round {r}; partial data kept in {out}")
        fingerprint(f"r{r:02d}_end")
    fingerprint("run_end")
    with open(out / "env.txt", "a") as f:
        f.write(f"end_utc={datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')}\n"
                f"end_load={Path('/proc/loadavg').read_text().strip()}\n")
    print(f"done: {out.relative_to(ROOT)}; next: python3 -I model/probes/hdr1_delay_judge.py {out.relative_to(ROOT)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("build", cmd_build), ("plan", cmd_plan), ("run", cmd_run)):
        sub.add_parser(name).set_defaults(fn=fn)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
