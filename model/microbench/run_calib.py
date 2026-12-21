#!/usr/bin/env python3
"""Driver for the #4 calibration microbenchmark (prereg/drafts/R4-calib.md).

  run_calib.py build              compile calib.c into model/microbench/build/calib
  run_calib.py plan               print the schedule's cell counts and a time estimate; runs nothing
  run_calib.py --design amend5 ...  the same for amendment 5 (prereg/R4-calib-amend5.md)
  run_calib.py --design amend6 ...  the same for amendment 6 (prereg/R4-calib-amend6.md)
  run_calib.py --design amend7 ...  amendment 7 (prereg/R4-calib-amend7.md): build stages the pinned R2 handler
                                  and run starts handler_calib.py's worker instead of calib
  run_calib.py --design amend8 ...  amendment 8 (prereg/R4-calib-amend8.md): amendment 7's c_init alone, on the
                                  handler pinned at 39fcefa
  scripts/bench_lock.sh python3 model/microbench/run_calib.py run
                                  measure; refuses to start unless this process holds the bench lock,
                                  on a dirty tree, with a stale binary, or when the results directory
                                  already exists

Each (round, CPU configuration) is one calib process; the configurations rotate in a seeded
order inside every round, and the samples inside a process are shuffled. Results go to
results/<date>-<git-sha>-<config-hash>/ and are never overwritten.
"""
import argparse
import csv
import datetime
import fcntl
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
SRC, BIN = HERE / "calib.c", HERE / "build" / "calib"
DB = ROOT / "pipeline/preparation/layout_rewriter/runs/test.db"
DB_SHA256_PREFIX = "2504a6b1"
HELPER = "/usr/local/sbin/drop-caches"
WARMER = ROOT / "pipeline/engine/prefetch_warmer/src/warmer"
LISTDIR = HERE / "build" / "lists"
BENCH_LOCK = os.environ.get("BENCH_LOCK_FILE") or os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"),
                                                              "sqlite-research-bench.lock")
LOCK_FD = 9   # scripts/bench_lock.sh takes the flock on fd 9 and execs the command with it open
BENCH_CPUS = set(range(8, 16))

DESIGN = {
    "cpu": 10,
    "spin_ms": 10,
    "seed": 20261210,
    "rounds": 10,
    "storages": ["mmap", "pread"],
    "lmiss_per_block": 30,
    "hdr_kinds": ["lmiss_hdr4", "lmiss_hdr1"],
    "hdr_per_block": 30,
    "warm_read": True,
    "warm_kinds": ["warm_page", "warm_hdr"],
    "warm_per_block": 15,
    "dispatch_per_block": 5,
    "dispatch_kn": [[1, 4096], [8, 512], [32, 128]],
    "cfixed_per_block": 5,
    "cfixed_modes": ["perpage", "coalesce"],
    "cfixed_n": [1, 4, 16, 64],
    "configs": {
        "u":      {"quota": None, "period": None, "wait_ms": 0, "cpu_max": None},
        "u_w100": {"quota": None, "period": None, "wait_ms": 100, "cpu_max": None},
        "u_w200": {"quota": None, "period": None, "wait_ms": 200, "cpu_max": None},
        "b100":   {"quota": "7%", "period": "100ms", "wait_ms": 100, "cpu_max": "7000 100000"},
        "b14":    {"quota": "7%", "period": "10ms", "wait_ms": 100, "cpu_max": "1000 14285"},
    },
}
# Amendment 5 (prereg/R4-calib-amend5.md): c_dispatch at k beyond 32, configuration u only. A hint
# delivers only the first read_ahead_kb / 4 pages of its range, so calib is given that cap and checks it.
AMEND5 = {
    "cpu": 10,
    "spin_ms": 10,
    "seed": 20261212,
    "rounds": 10,
    "storages": ["mmap", "pread"],
    "lmiss_per_block": 0,
    "hdr_kinds": [],
    "hdr_per_block": 0,
    "warm_read": True,
    "warm_kinds": [],
    "warm_per_block": 0,
    "dispatch_per_block": 5,
    "dispatch_kn": [[128, 32], [512, 8], [4096, 1], [4396, 1]],
    "cfixed_per_block": 0,
    "cfixed_modes": [],
    "cfixed_n": [],
    "configs": {"u": {"quota": None, "period": None, "wait_ms": 0, "cpu_max": None}},
    "ra_pages": "read_ahead_kb",
}
# Amendment 6 (prereg/R4-calib-amend6.md): c_dispatch of MADV_WILLNEED on a PROT_READ, MAP_SHARED
# mapping, as the Lambda handler issues its hints; A's k grid, configurations and per-sample procedure.
AMEND6 = {
    "cpu": 10,
    "spin_ms": 10,
    "seed": 20261213,
    "rounds": 10,
    "storages": ["mmap"],
    "lmiss_per_block": 0,
    "hdr_kinds": [],
    "hdr_per_block": 0,
    "warm_read": True,
    "warm_kinds": [],
    "warm_per_block": 0,
    "dispatch_quantity": "dispatch_madv",
    "dispatch_per_block": 5,
    "dispatch_kn": [[1, 4096], [8, 512], [32, 128]],
    "cfixed_per_block": 0,
    "cfixed_modes": [],
    "cfixed_n": [],
    "configs": {c: DESIGN["configs"][c] for c in ("u", "b100", "b14")},
}
# Amendment 7 (prereg/R4-calib-amend7.md): c_fixed of the Lambda R2 handler's request-path delivery,
# handler.Hints(...).deliver on a residency.PageMap, run from r2-lambda at handler_commit by
# handler_calib.py; A's cfixed page sets, N grid, configurations and per-sample procedure. In the same
# processes, c_init (descriptive): the handler's plan loading during init, from reading bundle.json to
# the fg Hints, for each bundle plan label (k = its 1-based index in cinit_labels) and hint form.
AMEND7 = {
    "cpu": 10,
    "spin_ms": 10,
    "seed": 20261214,
    "rounds": 10,
    "storages": [],
    "lmiss_per_block": 0,
    "hdr_kinds": [],
    "hdr_per_block": 0,
    "warm_kinds": [],
    "warm_per_block": 0,
    "dispatch_per_block": 0,
    "dispatch_kn": [],
    "cfixed_quantity": "cfixed_handler",
    "cfixed_per_block": 5,
    "cfixed_modes": ["perpage", "chunked"],
    "cfixed_n": [1, 4, 16, 64],
    "chunk_pages": 32,
    "configs": {c: DESIGN["configs"][c] for c in ("u", "b100", "b14")},
    "cinit_quantity": "cinit_handler",
    "cinit_per_block": 5,
    "cinit_labels": ["Skel", "Skel+10", "Dump-N", "Dump"],
    "cinit_forms": ["perpage", "chunked"],
    "runner": "handler",
    "handler_commit": "3f7da386ee555948a621c524ec362c133b9d431c",
    "bundle_sha256": "cf6457f0169133c380660eaa212b59adf9576694826ac7d65159dd11f61654fd",
}
# Amendment 8 (prereg/R4-calib-amend8.md): amendment 7's c_init again, nothing else, with the handler pinned
# where it times its own init laps. c_init is that handler's hint_build lap (Env.__init__, the lines of
# handler.py that hint_build_lap pins by sha256); amendment 7's method, configurations and timing order.
AMEND8 = {
    "cpu": 10,
    "spin_ms": 10,
    "seed": 20261219,
    "rounds": 10,
    "storages": [],
    "lmiss_per_block": 0,
    "hdr_kinds": [],
    "hdr_per_block": 0,
    "warm_kinds": [],
    "warm_per_block": 0,
    "dispatch_per_block": 0,
    "dispatch_kn": [],
    "cfixed_quantity": None,
    "cfixed_per_block": 0,
    "cfixed_modes": [],
    "cfixed_n": [],
    "chunk_pages": 32,
    "configs": {c: DESIGN["configs"][c] for c in ("u", "b100", "b14")},
    "cinit_quantity": "cinit_handler",
    "cinit_per_block": 5,
    "cinit_labels": ["Skel", "Skel+10", "Dump-N", "Dump"],
    "cinit_forms": ["perpage", "chunked"],
    "runner": "handler",
    "handler_commit": "39fcefa9c274c232bb4c3cd256fbe7fef646fac1",
    "bundle_sha256": "d1d79cb79dd332f00b9f9fe2712c3f72f278a39fade90d702a0d0b05101772cc",
    "hint_build_lap": {"lines": [323, 340],
                       "sha256": "96b0b276794ab2581fb033d3a778c3d134134d2c672c02aeb0f932da8daca123"},
}
# Amendment 9 (prereg/R4-calib-amend9.md): L_hdr,1 in the configurations that idle before timing, which
# A could not calibrate (most samples read pages 1 to 4, failing A's pages rule). A's lmiss_hdr1 method;
# each valid sample is classified by the pages it read (page 1 only, or pages 1 to 4) instead of being
# required to read page 1 only.
AMEND9 = {
    "cpu": 10,
    "spin_ms": 10,
    "seed": 2026121909,
    "rounds": 10,
    "storages": ["mmap", "pread"],
    "lmiss_per_block": 0,
    "hdr_kinds": ["lmiss_hdr1"],
    "hdr_per_block": 30,
    "warm_read": True,
    "warm_kinds": [],
    "warm_per_block": 0,
    "dispatch_per_block": 0,
    "dispatch_kn": [],
    "cfixed_per_block": 0,
    "cfixed_modes": [],
    "cfixed_n": [],
    "configs": {c: DESIGN["configs"][c] for c in ("u_w200", "b100", "b14")},
    "hdr1_by_outcome": True,
}
DESIGNS = {"A": DESIGN, "amend5": AMEND5, "amend6": AMEND6, "amend7": AMEND7, "amend8": AMEND8, "amend9": AMEND9}
# c_init's build per design: what the summary calls it, and its parts in timing order (raw.csv column,
# summary header). The parts are consecutive differences of one set of clock readings, so they sum to t_ns.
CINIT_BUILD = {
    "amend7": ("plan_offsets + bounds check + offset array, then Hints",
               (("offsets_ns", "build: offsets, bounds check, array median us"),
                ("hints_ns", "build: Hints median us"))),
    "amend8": ("the pinned handler's hint_build lap: each set's offsets once, bounds check, integer check, Hints",
               (("offsets_ns", "build: offsets median us"), ("bounds_ns", "build: bounds check median us"),
                ("intcheck_ns", "build: integer check median us"), ("hints_ns", "build: Hints median us"))),
}
NAME = "A"


def use(name):
    global DESIGN, NAME
    DESIGN, NAME = DESIGNS[name], name


def design_of(results_dir):
    """The design whose config hash names this results directory's env.txt."""
    env = dict(l.split("=", 1) for l in (Path(results_dir) / "env.txt").read_text().splitlines() if "=" in l)
    for name, design in DESIGNS.items():
        if hashlib.sha256(json.dumps(design, sort_keys=True).encode()).hexdigest()[:8] == env["config_hash"]:
            return name
    sys.exit(f"{results_dir}: config_hash {env['config_hash']} matches no design")


def ra_pages():
    return int(Path("/sys/block/nvme1n1/queue/read_ahead_kb").read_text()) * 1024 // 4096


COLUMNS = ["config", "round", "pid", "idx", "quantity", "storage", "k", "n", "seed", "page", "pre_resident",
           "t_ns", "checkpoints", "majflt", "minflt", "rc",
           "wait_nr_periods", "wait_nr_throttled", "wait_throttled_usec",
           "timed_nr_periods", "timed_nr_throttled", "timed_throttled_usec",
           "post_window", "delivered", "post_file", "deliver_ms", "cpu_max",
           "freq_spin_khz", "freq_pre_khz", "freq_post_khz", "spin_us", "wait_us", "idle_us",
           "list_resident", "w_open_us", "w_parse_us", "w_deliver_us", "w_warmed", "w_ranges",
           "post_pages", "primed", "t_warm_ns", "delivered_head", "ra_pages"]
EST_S_PER_SAMPLE = (0.25, 0.6)   # guess: reset (sync + drop_caches) dominates; not measured


def config_hash():
    return hashlib.sha256(json.dumps(DESIGN, sort_keys=True).encode()).hexdigest()[:8]


def schedule():
    """[(round, config, [(idx, quantity, storage, k, n, seed), ...]), ...] in run order."""
    rng = random.Random(DESIGN["seed"])
    out, idx = [], 0
    for r in range(1, DESIGN["rounds"] + 1):
        for cfg in rng.sample(sorted(DESIGN["configs"]), len(DESIGN["configs"])):
            block = [("lmiss", st, 1, 1) for st in DESIGN["storages"] for _ in range(DESIGN["lmiss_per_block"])]
            block += [(q, st, 1, 1) for q in DESIGN["hdr_kinds"] for st in DESIGN["storages"]
                      for _ in range(DESIGN["hdr_per_block"])]
            block += [(q, st, 1, 1) for q in DESIGN["warm_kinds"] for st in DESIGN["storages"]
                      for _ in range(DESIGN["warm_per_block"])]
            block += [(DESIGN.get("dispatch_quantity", "dispatch"), st, k, n)
                      for st in DESIGN["storages"] for k, n in DESIGN["dispatch_kn"]
                      for _ in range(DESIGN["dispatch_per_block"])]
            block += [(DESIGN.get("cfixed_quantity", "cfixed"), m, 1, n) for m in DESIGN["cfixed_modes"] for n in DESIGN["cfixed_n"]
                      for _ in range(DESIGN["cfixed_per_block"])]
            block += [(DESIGN["cinit_quantity"], form, i, 1) for i in range(1, len(DESIGN.get("cinit_labels", [])) + 1)
                      for form in DESIGN["cinit_forms"] for _ in range(DESIGN["cinit_per_block"])]
            rng.shuffle(block)
            rows = []
            for q, st, k, n in block:
                rows.append((idx, q, st, k, n, rng.getrandbits(63)))
                idx += 1
            out.append((r, cfg, rows))
    return out


class Calib:
    """calib.c, the runner of designs A, amend5 and amend6. handler_calib.Handler has the same interface."""
    columns = COLUMNS

    @staticmethod
    def build():
        BIN.parent.mkdir(exist_ok=True)
        subprocess.run(["cc", "-O2", "-Wall", "-Wextra", "-o", str(BIN), str(SRC)], check=True)
        print(f"built {BIN.relative_to(ROOT)}")

    @staticmethod
    def check():
        if not BIN.exists() or BIN.stat().st_mtime < SRC.stat().st_mtime:
            sys.exit("run_calib: build/calib is missing or older than calib.c; run `run_calib.py build` first")
        warm_env = sorted(k for k in os.environ if k.startswith("WARM_"))
        if warm_env:
            sys.exit(f"run_calib: the environment sets {', '.join(warm_env)}; unset them (calib clears them too)")
        if not WARMER.exists():
            sys.exit(f"run_calib: {WARMER.relative_to(ROOT)} is missing")

    @staticmethod
    def env():
        return {"calib_c_sha256": hashlib.sha256(SRC.read_bytes()).hexdigest(),
                "calib_bin_sha256": hashlib.sha256(BIN.read_bytes()).hexdigest(),
                "warmer_c_sha256": hashlib.sha256((WARMER.parent / "warmer.c").read_bytes()).hexdigest(),
                "warmer_bin_sha256": hashlib.sha256(WARMER.read_bytes()).hexdigest()}

    @staticmethod
    def command(plan, raw, cfg, r):
        LISTDIR.mkdir(parents=True, exist_ok=True)
        cmd = [str(BIN), "--db", str(DB), "--plan", str(plan), "--out", str(raw), "--helper", HELPER,
               "--warmer", str(WARMER), "--listdir", str(LISTDIR),
               "--config", cfg, "--round", str(r), "--cpu", str(DESIGN["cpu"]),
               "--spin-ms", str(DESIGN["spin_ms"]), "--wait-ms", str(DESIGN["configs"][cfg]["wait_ms"])]
        if DESIGN.get("ra_pages") == "read_ahead_kb":
            cmd += ["--ra-pages", str(ra_pages())]
        return cmd


def runner():
    if DESIGN.get("runner") == "handler":
        sys.path.insert(0, str(HERE))
        import handler_calib
        return handler_calib.Handler(NAME)
    return Calib


def scoped(cmd, c):
    """cmd inside a transient systemd scope with the configuration's CPU quota, if it has one."""
    if not c["quota"]:
        return cmd
    return ["systemd-run", "--user", "--scope", "--quiet", "-p", f"CPUQuota={c['quota']}",
            "-p", f"CPUQuotaPeriodSec={c['period']}", "--"] + cmd


def cmd_build(_):
    runner().build()


def cmd_plan(_):
    sched = schedule()
    cells = {}
    for _, cfg, rows in sched:
        for _, q, st, k, n, _ in rows:
            size = n if q.startswith("cfixed") else k      # the summarizer's cell axis: N for cfixed, k otherwise
                                                           # (cinit_handler: the label's index in cinit_labels)
            cells[cfg, q, st, size] = cells.get((cfg, q, st, size), 0) + 1
    print("config\tquantity\tstorage\tk or N\tsamples")
    for key in sorted(cells):
        print("\t".join(map(str, key)) + f"\t{cells[key]}")
    total = sum(cells.values())
    lo, hi = (total * s / 60 for s in EST_S_PER_SAMPLE)
    print(f"# {len(sched)} processes, {total} samples, {len(cells)} cells; config hash {config_hash()}")
    print(f"# time: guess {lo:.0f} to {hi:.0f} min at {EST_S_PER_SAMPLE[0]}-{EST_S_PER_SAMPLE[1]} s per sample (not measured)")


def sh(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT).stdout.strip()


def holds_bench_lock():
    """True only if this process's inherited fd 9 is the lock file and holds its flock.

    `bench_lock.sh --status` cannot answer this: it reports "held" whenever any process holds
    the lock, so a run started with only `taskset -c 8-15` passes it while another benchmark runs.
    """
    try:
        fd, lock = os.fstat(LOCK_FD), os.stat(BENCH_LOCK)
    except OSError:
        return False
    if (fd.st_dev, fd.st_ino) != (lock.st_dev, lock.st_ino):
        return False
    try:
        fcntl.flock(LOCK_FD, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def preflight():
    if os.sched_getaffinity(0) != BENCH_CPUS:
        sys.exit(f"run_calib: CPU mask {sorted(os.sched_getaffinity(0))} is not 8-15; run under scripts/bench_lock.sh")
    if not holds_bench_lock():
        sys.exit(f"run_calib: this process does not hold the bench lock ({BENCH_LOCK} on fd {LOCK_FD}); "
                 "run under scripts/bench_lock.sh")
    if sh("git", "status", "--porcelain", "--untracked-files=no"):
        sys.exit("run_calib: the working tree has uncommitted changes; commit first so the sha names the code")
    runner().check()
    if not (os.path.exists(HELPER) and os.stat(HELPER).st_mode & 0o4000):
        sys.exit(f"run_calib: {HELPER} is missing or not setuid")
    if shutil.which("systemd-run") is None:
        sys.exit("run_calib: systemd-run not found")
    db_sha = hashlib.sha256(DB.read_bytes()).hexdigest()
    if not db_sha.startswith(DB_SHA256_PREFIX):
        sys.exit(f"run_calib: {DB} sha256 {db_sha[:8]} is not {DB_SHA256_PREFIX}")
    return db_sha


def env_text(db_sha):
    def read(p):
        try:
            return Path(p).read_text().strip()
        except OSError as e:
            return f"unreadable ({e.strerror})"
    cpu = DESIGN["cpu"]
    lines = {
        "date_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "git_sha": sh("git", "rev-parse", "HEAD"),
        "config_hash": config_hash(),
        "design": json.dumps(DESIGN, sort_keys=True),
        **runner().env(),
        "freq_source": f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_cur_freq",
        "db": str(DB.relative_to(ROOT)),
        "db_sha256": db_sha,
        "kernel": os.uname().release,
        "governor": read(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_governor"),
        "epp": read(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/energy_performance_preference"),
        "cpufreq_driver": read(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_driver"),
        "device": sh("findmnt", "-no", "SOURCE,FSTYPE", "-T", str(DB)),
        "nvme_model": read("/sys/block/nvme1n1/device/model"),
        "nr_requests": read("/sys/block/nvme1n1/queue/nr_requests"),
        "read_ahead_kb": read("/sys/block/nvme1n1/queue/read_ahead_kb"),
        "systemd": sh("systemd-run", "--version").splitlines()[0],
        "uptime_load": read("/proc/loadavg"),
    }
    return "".join(f"{k}={v}\n" for k, v in lines.items())


def fingerprinter(out):
    """main's per-run fingerprint (run_experiment.write_fingerprint: host, kernel, microcode of the
    pinned core, the DB's disk model and firmware, harness build), one line per call in
    <out>/fingerprint.txt. Imported here, not at module level, so summarize.py does not load it."""
    sys.path.insert(0, str(ROOT))
    import run_experiment
    return lambda label: run_experiment.write_fingerprint(out, label, DESIGN["cpu"])


def cmd_run(_):
    db_sha = preflight()
    day = datetime.date.today().isoformat()
    out = ROOT / "results" / f"{day}-{sh('git', 'rev-parse', '--short=7', 'HEAD')}-{config_hash()}"
    out.mkdir(parents=True, exist_ok=False)
    (out / "plans").mkdir()
    (out / "env.txt").write_text(env_text(db_sha))
    fingerprint = fingerprinter(out)
    fingerprint("run_start")
    raw = out / "raw.csv"
    raw.write_text(",".join(runner().columns) + "\n")
    sched = schedule()
    for i, (r, cfg, rows) in enumerate(sched, 1):
        c = DESIGN["configs"][cfg]
        plan = out / "plans" / f"r{r:02d}_{cfg}.csv"
        with open(plan, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["idx", "quantity", "storage", "k", "n", "seed"])
            w.writerows(rows)
        cmd = scoped(runner().command(plan, raw, cfg, r), c)
        print(f"[{i}/{len(sched)}] round {r} config {cfg}: {len(rows)} samples", flush=True)
        fingerprint(f"r{r:02d}_{cfg}_start")
        if subprocess.run(cmd).returncode != 0:
            fingerprint(f"r{r:02d}_{cfg}_failed")
            sys.exit(f"run_calib: the runner failed in round {r}, config {cfg}; partial data kept in {out}")
        fingerprint(f"r{r:02d}_{cfg}_end")
    fingerprint("run_end")
    with open(out / "env.txt", "a") as f:
        f.write(f"end_utc={datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')}\n"
                f"end_load={Path('/proc/loadavg').read_text().strip()}\n")
    print(f"done: {out.relative_to(ROOT)}; next: python3 model/microbench/summarize.py {out.relative_to(ROOT)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--design", choices=sorted(DESIGNS), default="A", help="A, or an amendment's design")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("build", cmd_build), ("plan", cmd_plan), ("run", cmd_run)):
        sub.add_parser(name).set_defaults(fn=fn)
    args = ap.parse_args()
    use(args.design)
    args.fn(args)


if __name__ == "__main__":
    main()
