#!/usr/bin/env python3
"""c_fixed of the Lambda R2 handler's request-path delivery, and its init-time plan loading c_init
(prereg/R4-calib-amend7.md); c_init alone on a later handler commit (prereg/R4-calib-amend8.md).

The handler code is taken from r2-lambda at the commit pinned in the design (run_calib.AMEND7,
run_calib.AMEND8), never from a checkout: `build` writes it with `git show` into build/handler-<sha7>/
and compiles libr2deliver.so there with build.sh's command. It also writes build/bundle-<sha7>/bundle.json
with that commit's make_bundle.py, run in a detached worktree of the commit (removed afterwards), so the
bundle has the schema the pinned handler parses; its sha256 is pinned in the design.

  run_calib.py --design amend7|amend8 build | plan | run
                                                      stage the handler, print the schedule, measure;
                                                      `run` starts one worker per (round, configuration)
  handler_calib.py worker --design D ...               one process: the samples of one plan file
  handler_calib.py imports --design D --handler-dir H  import handler.py as the worker does; print what
                                                       its module-level Env() recorded
  scripts/bench_lock.sh python3 -I model/microbench/handler_calib.py check [--design amend8]
                                                       code check on a 200 MB random scratch file next to
                                                       the build directory (never test.db), with a fake
                                                       drop-caches helper; keeps nothing (default design:
                                                       amend7, the command its prereg records)

Per sample, as calib.c does for its quantities: build handler.Hints(offsets, form, chunk_pages) (the
handler builds it during init: timed on its own, outside the timed section); open the DB with the
handler's residency.PageMap (the mapping the handler hints through, made before t0 as in
_measure_plan); reset (MADV_COLD, MADV_PAGEOUT, MADV_DONTNEED on a second mapping, then the
drop-caches helper); count resident pages; spin; sleep; then t0, fg.deliver(pm.addr, first, last),
t1; then poll mincore until every hinted page is resident or 2 s pass.

A cinit_handler sample (storage = hint form, k = 1-based index of the plan label in cinit_labels):
open the DB's PageMap; reset as above (the drop-caches helper drops bundle.json's pages too); count
bundle.json's resident pages, then the DB's; read bundle.json (read_ns, cold) and parse it with
json.loads and parse_point (parse_ns), both harness artefacts recorded but not c_init (spec v14
section 5); spin; sleep; then the timed build of the hint list, which alone is c_init (t_ns):
plan_offsets, the bounds check and the offset array (offsets_ns), and _init_plan's Hints (hints_ns).
No hints are sent. Amendment 8 has only cinit_handler samples, taken the same way; its build is the
handler's own hint_build lap at 39fcefa (build_39fcefa), whose source lines the design pins by sha256.
"""
import argparse
import collections
import csv
import ctypes
import hashlib
import json
import operator
import os
import random
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_calib  # noqa: E402

MAKE_BUNDLE = "deployment/lambda/r2/make_bundle.py"

PAGE = 4096
HEAD_PAGES = 12          # calib.c: slots start after the SQLite header area
DELIVER_TIMEOUT_MS = 2000
SOURCES = {"handler.py": "deployment/lambda/r2/handler.py",
           "deliver.c": "deployment/lambda/r2/deliver.c",
           "oracle.py": "deployment/openwhisk/action/oracle.py",
           "residency.py": "deployment/openwhisk/action/residency.py",
           "sqlite_bridge.py": "deployment/openwhisk/action/sqlite_bridge.py"}
SO = "libr2deliver.so"
CC = ["gcc", "-O2", "-shared", "-fPIC", "-fno-stack-protector", "-o", SO, "deliver.c"]   # build.sh line 37
COLUMNS = ["config", "round", "pid", "idx", "quantity", "storage", "k", "n", "seed", "page", "pre_resident",
           "t_ns", "accepted", "calls", "calls_expected", "pages", "c_first_ns", "c_last_ns", "hints_ns",
           "majflt", "minflt", "rc",
           "wait_nr_periods", "wait_nr_throttled", "wait_throttled_usec",
           "timed_nr_periods", "timed_nr_throttled", "timed_throttled_usec",
           "delivered", "post_file", "deliver_ms", "cpu_max",
           "freq_spin_khz", "freq_pre_khz", "freq_post_khz", "spin_us", "wait_us", "idle_us"]
CINIT_COLUMNS = ["workload", "wseed", "bundle_resident", "read_ns", "parse_ns", "offsets_ns"]
COLUMNS += CINIT_COLUMNS
# raw.csv columns per design: amendment 8 adds the parts of its longer build (run_calib.CINIT_BUILD)
COLUMNS_OF = {name: COLUMNS + [c for c, _ in run_calib.CINIT_BUILD[name][1] if c not in COLUMNS]
              for name in ("amend7", "amend8")}
# columns a quantity leaves empty: cfixed_handler loads no plan, cinit_handler sends no hint
NOT_APPLICABLE = {"cfixed_handler": set(CINIT_COLUMNS),
                  "cinit_handler": {"page", "accepted", "c_first_ns", "c_last_ns", "delivered", "post_file",
                                    "deliver_ms"}}
WORKLOADS = ("A", "B", "C")


def stage_dir(design):
    return HERE / "build" / f"handler-{design['handler_commit'][:7]}"


def bundle_path(design):
    return HERE / "build" / f"bundle-{design['handler_commit'][:7]}" / "bundle.json"


def blob(design, path):
    return subprocess.run(["git", "show", f"{design['handler_commit']}:{path}"], cwd=run_calib.ROOT, check=True,
                          capture_output=True).stdout


def lap_error(handler_py, design):
    """Why handler_py's hint_build lap is not the source the design pins (and build_39fcefa mirrors), or
    None. Designs without a pinned lap pass."""
    pin = design.get("hint_build_lap")
    if not pin:
        return None
    first, last = pin["lines"]
    lap = b"".join(Path(handler_py).read_bytes().splitlines(keepends=True)[first - 1:last])
    if hashlib.sha256(lap).hexdigest() != pin["sha256"]:
        return (f"handler_calib: lines {first}-{last} of {handler_py} (sha256 {hashlib.sha256(lap).hexdigest()[:12]}) "
                f"are not the hint_build lap the driver mirrors (sha256 {pin['sha256'][:12]})")
    return None


def compile_so(where):
    subprocess.run(CC, cwd=where, check=True)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Handler:
    """The runner of amendments 7 and 8 (run_calib.DESIGNS[name]), with the interface of run_calib.Calib."""

    def __init__(self, name):
        self.name, self.design = name, run_calib.DESIGNS[name]
        self.columns = COLUMNS_OF[name]

    def build(self):
        design, commit = self.design, self.design["handler_commit"]
        d = stage_dir(design)
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        for name, path in SOURCES.items():
            (d / name).write_bytes(blob(design, path))
        compile_so(d)
        print(f"staged {d.relative_to(run_calib.ROOT)} from {commit}")
        for name in sorted(os.listdir(d)):
            print(f"  {sha256(d / name)}  {name}")
        if design.get("hint_build_lap"):
            print(f"  hint_build lap: {lap_error(d / 'handler.py', design) or 'matches the pinned source'}")
        b = bundle_path(design)
        shutil.rmtree(b.parent, ignore_errors=True)
        b.parent.mkdir(parents=True)
        wt = HERE / "build" / f"worktree-{commit[:7]}"
        subprocess.run(["git", "worktree", "add", "--detach", str(wt), commit], cwd=run_calib.ROOT, check=True)
        try:
            subprocess.run([sys.executable, "-I", "-B", str(wt / MAKE_BUNDLE), str(b)], check=True)
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=run_calib.ROOT, check=True)
        print(f"  {sha256(b)}  {b.relative_to(run_calib.ROOT)} ({b.stat().st_size} bytes; "
              f"run_calib.{self.name.upper()} pins {design['bundle_sha256']})")

    def check(self):
        """The staged files are the pinned blobs, nothing else is there (no bundle.json, so the
        handler's Env() stops at its first open), the .so is what build.sh's command makes of the
        staged deliver.c, and handler.py's hint_build lap is the source the driver mirrors."""
        design = self.design
        d = stage_dir(design)
        want = set(SOURCES) | {SO}
        build = f"run `run_calib.py --design {self.name} build`"
        if not d.is_dir() or set(os.listdir(d)) != want:
            sys.exit(f"handler_calib: {d} must hold exactly {sorted(want)}; {build}")
        for name, path in SOURCES.items():
            if (d / name).read_bytes() != blob(design, path):
                sys.exit(f"handler_calib: {d / name} differs from {design['handler_commit']}:{path}")
        with tempfile.TemporaryDirectory() as t:
            shutil.copy(d / "deliver.c", t)
            compile_so(t)
            if sha256(Path(t) / SO) != sha256(d / SO):
                sys.exit(f"handler_calib: {d / SO} is not what `{' '.join(CC)}` builds from the staged deliver.c")
        b = bundle_path(design)
        if not b.is_file() or sha256(b) != design["bundle_sha256"]:
            sys.exit(f"handler_calib: {b} is missing or its sha256 is not {design['bundle_sha256']}; {build}")
        err = lap_error(d / "handler.py", design)
        if err:
            sys.exit(err)

    def env(self):
        design = self.design
        d = stage_dir(design)
        lines = {"handler_commit": design["handler_commit"], "handler_dir": str(d.relative_to(run_calib.ROOT))}
        lines.update({f"sha256_{name}": sha256(d / name) for name in sorted(set(SOURCES) | {SO})})
        lines["cc"] = " ".join(CC)
        b = bundle_path(design)
        lines.update({"bundle": str(b.relative_to(run_calib.ROOT)), "bundle_sha256": sha256(b),
                      "bundle_size": b.stat().st_size})
        if design.get("hint_build_lap"):
            lines["hint_build_lap"] = "handler.py lines {}-{}, sha256 {}".format(
                *design["hint_build_lap"]["lines"], design["hint_build_lap"]["sha256"])
        lines["gcc"] = subprocess.run(["gcc", "--version"], capture_output=True, text=True).stdout.splitlines()[0]
        lines["python"] = sys.version.split()[0]
        lines["handler_import"] = subprocess.run(
            [sys.executable, "-I", "-B", __file__, "imports", "--design", self.name, "--handler-dir", str(d)],
            capture_output=True, text=True, check=True).stdout.strip()
        return lines

    def command(self, plan, raw, cfg, r, db=None, helper=None, bundle=None):
        design = self.design   # run_calib runs as __main__, so this module's run_calib.DESIGN is still A
        return [sys.executable, "-I", "-B", __file__, "worker", "--design", self.name,
                "--db", str(db or run_calib.DB), "--bundle", str(bundle or bundle_path(design)), "--plan", str(plan),
                "--out", str(raw), "--helper", str(helper or run_calib.HELPER), "--handler-dir", str(stage_dir(design)),
                "--chunk-pages", str(design["chunk_pages"]), "--config", cfg, "--round", str(r),
                "--cpu", str(design["cpu"]), "--spin-ms", str(design["spin_ms"]),
                "--wait-ms", str(design["configs"][cfg]["wait_ms"])]


# --- the pinned handler -------------------------------------------------------------------------

# Env() attributes the import leaves besides its init laps; a commit that times its init laps (39fcefa)
# sets each to None before the first open, which fails here
ENV_KEYS = {"invocations", "error", "point", "init_us", "init_read_bytes"}
INIT_LAPS = {"bundle_read_us", "bundle_parse_us", "hint_build_us"}


def import_handler(handler_dir, design):
    """handler.py from handler_dir, with LAMBDA_TASK_ROOT there and no bundle.json, so its module-level
    Env() records the missing bundle and does nothing else. Exits if anything else happened, or if
    handler.py's hint_build lap is not the source the design pins."""
    d = Path(handler_dir).resolve()
    if (d / "bundle.json").exists():
        sys.exit(f"handler_calib: {d}/bundle.json exists; Env() would load a plan")
    err = lap_error(d / "handler.py", design)
    if err:
        sys.exit(err)
    sys.dont_write_bytecode = True
    os.environ["LAMBDA_TASK_ROOT"] = str(d)
    os.environ.pop("R2_POINT", None)
    sys.path.insert(0, str(d))
    import handler
    if handler.TASK_ROOT != str(d):
        sys.exit(f"handler_calib: handler's TASK_ROOT is {handler.TASK_ROOT}, not {d}")
    for mod in (handler, handler.oracle, handler.residency, handler.sqlite_bridge):
        if Path(mod.__file__).resolve().parent != d:
            sys.exit(f"handler_calib: {mod.__name__} was imported from {mod.__file__}, not {d}")
    laps = INIT_LAPS if design.get("hint_build_lap") else set()
    if laps and (handler.collections is not collections or handler.operator is not operator):
        sys.exit("handler_calib: the handler's collections and operator are not the modules build_39fcefa uses")
    env = vars(handler.ENV)
    if (set(env) != ENV_KEYS | laps or any(env[k] is not None for k in laps)
            or not env["error"].startswith("FileNotFoundError") or "bundle.json" not in env["error"]
            or env["point"] is not None or env["invocations"] != 0):
        sys.exit(f"handler_calib: handler's Env() did more than fail on bundle.json: {env}")
    return handler


# --- one sample, as calib.c takes it ------------------------------------------------------------

M64 = (1 << 64) - 1
LOW_BIT = bytes(b & 1 for b in range(256))
PROT_READ, MAP_SHARED = 0x1, 0x1
MADV_DONTNEED, MADV_COLD, MADV_PAGEOUT = 4, 20, 21
libc = ctypes.CDLL("libc.so.6", use_errno=True)
libc.mmap.restype = ctypes.c_void_p
libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
libc.madvise.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p]


def pick_slots(seed, k, n, npages):
    """calib.c's pick_slots: n distinct k-page slots after the header area, first pages ascending."""
    nslots = (npages - HEAD_PAGES) // k
    if n > nslots:
        sys.exit(f"handler_calib: n={n} k={k} does not fit")
    slot, s = list(range(nslots)), seed
    for i in range(n):
        s = (s + 0x9e3779b97f4a7c15) & M64
        z = ((s ^ (s >> 30)) * 0xbf58476d1ce4e5b9) & M64
        z = ((z ^ (z >> 27)) * 0x94d049bb133111eb) & M64
        j = i + (z ^ (z >> 31)) % (nslots - i)
        slot[i], slot[j] = slot[j], slot[i]
    return sorted(HEAD_PAGES + 1 + x * k for x in slot[:n])


def expected_calls(pages, form, chunk_pages):
    """Hint calls of the page set, counted independently of handler.Hints: one per page, or one per
    run of adjacent pages cut at chunk_pages."""
    if form == "perpage":
        return len(pages)
    calls, run, prev = 0, 0, None
    for p in sorted(set(pages)):
        if prev is not None and p == prev + 1 and run < chunk_pages:
            run += 1
        else:
            calls, run = calls + 1, 1
        prev = p
    return calls


def residency(addr, npages):
    vec = ctypes.create_string_buffer(npages)
    if libc.mincore(ctypes.c_void_p(addr), npages * PAGE, vec) != 0:
        sys.exit(f"handler_calib: mincore: {os.strerror(ctypes.get_errno())}")
    return vec.raw.translate(LOW_BIT)


def reset(fd, npages, helper):
    addr = libc.mmap(None, npages * PAGE, PROT_READ, MAP_SHARED, fd, 0)
    if addr in (None, ctypes.c_void_p(-1).value):
        sys.exit(f"handler_calib: mmap: {os.strerror(ctypes.get_errno())}")
    for advice in (MADV_COLD, MADV_PAGEOUT, MADV_DONTNEED):
        libc.madvise(addr, npages * PAGE, advice)
    libc.munmap(addr, npages * PAGE)
    if subprocess.run([helper]).returncode != 0:
        sys.exit(f"handler_calib: {helper} failed")


def cgroup_files():
    rel = next(l.strip()[3:] for l in open("/proc/self/cgroup") if l.startswith("0::"))
    try:
        cpu_max = Path(f"/sys/fs/cgroup{rel}/cpu.max").read_text().strip()
    except OSError:
        cpu_max = "none"
    return Path(f"/sys/fs/cgroup{rel}/cpu.stat"), cpu_max


def cpustat(path):
    c = {"nr_periods": -1, "nr_throttled": -1, "throttled_usec": -1}
    try:
        for line in path.read_text().splitlines():
            k, v = line.split()
            if k in c:
                c[k] = int(v)
    except OSError:
        pass
    return c


def freq_khz(path):
    try:
        return int(path.read_text())
    except (OSError, ValueError):
        return -1


def spin(ms):
    end = time.monotonic_ns() + ms * 1_000_000
    while time.monotonic_ns() < end:
        pass


def file_resident(path):
    """Resident pages of a file: mincore on a new read-only mapping, which reads nothing."""
    fd = os.open(path, os.O_RDONLY)
    try:
        npages = -(-os.fstat(fd).st_size // PAGE)
        addr = libc.mmap(None, npages * PAGE, PROT_READ, MAP_SHARED, fd, 0)
        if addr in (None, ctypes.c_void_p(-1).value):
            sys.exit(f"handler_calib: mmap: {os.strerror(ctypes.get_errno())}")
        try:
            return residency(addr, npages).count(1)
        finally:
            libc.munmap(addr, npages * PAGE)
    finally:
        os.close(fd)


def cinit_point(name, idx, label, form, seed, chunk_pages):
    """R2_POINT of a serial plan point: fg = label in the given form, no bg, m = 1. The bundle's
    workload and seed come from the sample's seed."""
    return {"point_id": f"{name}-cinit-{idx}", "workload": WORKLOADS[seed % 3], "seed": seed // 3 % 10 + 1,
            "label": label, "pragmas": "harness", "dispatch": "plan", "storage": "package", "tmp_cold": "none",
            "plan": {"fg": label, "fg_hint": form, "bg": None, "bg_hint": None, "bg_start": None, "bg_lead_us": 0,
                     "chunk_pages": chunk_pages},
            "m": 1}


def read_parse(h, bundle, point_json):
    """The harness part of Env.__init__'s plan loading (spec v14 section 5: not c_init): read
    bundle.json and parse it with json.loads and parse_point. ((t_a, after read, after parse), the
    parsed bundle, the point)."""
    ta = time.monotonic_ns()
    with open(bundle, "rb") as f:
        raw = f.read()
    t1 = time.monotonic_ns()
    parsed = json.loads(raw)
    point = h.parse_point(point_json, parsed)
    t2 = time.monotonic_ns()
    return (ta, t1, t2), parsed, point


def build_3f7da38(h, parsed, point):
    """Amendment 7's c_init: the build of the hint list for a serial plan point, in the handler's order
    at 3f7da38 (Env's plan_offsets over fg and bg, the bounds check and the offset array; then
    _init_plan's Hints). ((t_b0, after the offset array, t_b1), fg, the offsets the bounds check saw)."""
    w, s, plan = point["workload"], str(point["seed"]), point["plan"]
    t0 = time.monotonic_ns()
    offsets = [o for side in ("fg", "bg") if plan[side] for o in h.plan_offsets(parsed, w, s, plan[side])]
    size = parsed["db"]["size"]
    if any(o % 4096 or not 0 <= o < size for o in offsets):
        raise ValueError("plan offset not a 4 KB page inside the database")
    offset_array = (ctypes.c_uint64 * len(offsets))(*offsets)
    t3 = time.monotonic_ns()
    fg = h.Hints(h.plan_offsets(parsed, w, s, plan["fg"]), plan["fg_hint"], plan["chunk_pages"])
    tb = time.monotonic_ns()
    del offset_array
    return (t0, t3, tb), fg, offsets


def build_39fcefa(h, parsed, point):
    """Amendment 8's c_init: Env.__init__'s hint_build lap at 39fcefa (handler.py lines 323-340, pinned
    by sha256 in run_calib.AMEND8) for a plan point, statement for statement and in its order. Left out:
    the two `plan is None` branches (legacy points). self's attributes are locals; w and s are taken
    before the lap, as in the handler. A clock read between the parts. ((t_b0, after the offsets, after
    the bounds check, after the integer check, t_b1), the fg Hints, the fg offsets)."""
    w, s = point["workload"], str(point["seed"])
    lap = time.monotonic_ns()
    plan = point.get("plan")
    sets = {side: h.plan_offsets(parsed, w, s, plan[side]) for side in ("fg", "bg") if plan[side]}
    t1 = time.monotonic_ns()
    size = parsed["db"]["size"]
    if any(o % 4096 or not 0 <= o < size for offsets in sets.values() for o in offsets):
        raise ValueError("plan offset not a 4 KB page inside the database")
    t2 = time.monotonic_ns()
    for offsets in sets.values():
        collections.deque(map(operator.index, offsets), maxlen=0)
    t3 = time.monotonic_ns()
    hint = lambda side: h.Hints(sets[side], plan[side + "_hint"], plan["chunk_pages"]) if side in sets else None
    fg_hints, bg_hints = hint("fg"), hint("bg")
    tb = time.monotonic_ns()
    return (lap, t1, t2, t3, tb), fg_hints, sets["fg"]


BUILD = {"amend7": build_3f7da38, "amend8": build_39fcefa}


def failure(idx, e):
    """The exception of a failed sample and the line that raised it, on stderr."""
    at = traceback.extract_tb(e.__traceback__)[-1]
    print(f"handler_calib: idx {idx}: {type(e).__name__}: {e} [at {Path(at.filename).name}:{at.lineno}: {at.line}]",
          file=sys.stderr)


def cinit_sample(h, a, row, npages, stat_path, cpu_max, freq_path):
    """One cinit_handler row, in COLUMNS order. Read and parse run right after the reset (bundle.json
    is cold then); the build alone is timed after the spin and the wait, the same CPU state as every
    other timed section. In the handler the build follows the parse directly; under b14 the parse of
    the test bundle uses up the quota and would throttle the build, charging a harness artefact to
    c_init (scratch check, 2026-12-18)."""
    design = run_calib.DESIGNS[a.design]
    form, k, seed = row["storage"], int(row["k"]), int(row["seed"])
    p = cinit_point(a.design, row["idx"], design["cinit_labels"][k - 1], form, seed, a.chunk_pages)
    point_json = json.dumps(p)
    pm = h.residency.PageMap(a.db)
    reset(pm.fd, npages, a.helper)
    bundle_resident = file_resident(a.bundle)
    pre = residency(pm.addr, npages).count(1)
    rc, tp, parsed, point, t, fg, offsets = 0, None, None, None, None, None, None
    try:
        tp, parsed, point = read_parse(h, a.bundle, point_json)
    except Exception as e:   # the handler records it as the environment's error; here the sample fails rc
        failure(row["idx"], e)
        rc = 1

    c0 = cpustat(stat_path)
    s0, u0 = time.monotonic_ns(), time.thread_time_ns()
    spin(a.spin_ms)
    s1 = time.monotonic_ns()
    f_spin = freq_khz(freq_path)
    time.sleep(a.wait_ms / 1000)
    f_pre = freq_khz(freq_path)
    c1 = cpustat(stat_path)
    r0 = resource.getrusage(resource.RUSAGE_SELF)
    u1 = time.thread_time_ns()
    if not rc:
        try:
            t, fg, offsets = BUILD[a.design](h, parsed, point)
        except Exception as e:
            failure(row["idx"], e)
            rc = 1
    f_post = freq_khz(freq_path)
    r1 = resource.getrusage(resource.RUSAGE_SELF)
    c2 = cpustat(stat_path)
    pm.close()
    del parsed

    v = {"config": a.config, "round": a.round, "pid": os.getpid(), "idx": row["idx"], "quantity": row["quantity"],
         "storage": form, "k": k, "n": row["n"], "seed": seed, "pre_resident": pre, "rc": rc,
         "majflt": r1.ru_majflt - r0.ru_majflt, "minflt": r1.ru_minflt - r0.ru_minflt,
         **{f"wait_{x}": c1[x] - c0[x] for x in ("nr_periods", "nr_throttled", "throttled_usec")},
         **{f"timed_{x}": c2[x] - c1[x] for x in ("nr_periods", "nr_throttled", "throttled_usec")},
         "cpu_max": cpu_max, "freq_spin_khz": f_spin, "freq_pre_khz": f_pre, "freq_post_khz": f_post,
         "spin_us": f"{(s1 - s0) / 1000:.1f}", "workload": p["workload"], "wseed": p["seed"],
         "bundle_resident": bundle_resident}
    if tp:
        v.update({"read_ns": tp[1] - tp[0], "parse_ns": tp[2] - tp[1]})
    if t:
        b0 = t[0]
        v.update(zip((c for c, _ in run_calib.CINIT_BUILD[a.design][1]), (y - x for x, y in zip(t, t[1:]))))
        v.update({"t_ns": t[-1] - b0, "calls": fg.calls, "pages": fg.pages,
                  "calls_expected": expected_calls([o // PAGE + 1 for o in offsets], form, a.chunk_pages),
                  "wait_us": f"{(b0 - s1) / 1000:.1f}", "idle_us": f"{((b0 - s0) - (u1 - u0)) / 1000:.1f}"})
    return [v.get(c, "") for c in COLUMNS_OF[a.design]]


def worker(a):
    os.sched_setaffinity(0, {a.cpu})
    h = import_handler(a.handler_dir, run_calib.DESIGNS[a.design])
    npages = os.stat(a.db).st_size // PAGE
    stat_path, cpu_max = cgroup_files()
    freq_path = Path(f"/sys/devices/system/cpu/cpu{a.cpu}/cpufreq/scaling_cur_freq")
    with open(a.plan) as f:
        rows = list(csv.DictReader(f))
    with open(a.out, "a", newline="") as out:
        w = csv.writer(out)
        for row in rows:
            if row["quantity"] == "cinit_handler":
                w.writerow(cinit_sample(h, a, row, npages, stat_path, cpu_max, freq_path))
                out.flush()
                continue
            if row["quantity"] != run_calib.DESIGNS[a.design]["cfixed_quantity"]:
                sys.exit(f"handler_calib: quantity {row['quantity']}")
            form, k, n, seed = row["storage"], int(row["k"]), int(row["n"]), int(row["seed"])
            slots = pick_slots(seed, k, n, npages)
            offsets = [(p - 1) * PAGE for p in slots]
            h0 = time.monotonic_ns()
            fg = h.Hints(offsets, form, a.chunk_pages)
            hints_ns = time.monotonic_ns() - h0
            pm = h.residency.PageMap(a.db)
            reset(pm.fd, npages, a.helper)
            pre = residency(pm.addr, npages).count(1)
            first, last = ctypes.c_uint64(0), ctypes.c_uint64(0)

            c0 = cpustat(stat_path)
            s0, u0 = time.monotonic_ns(), time.thread_time_ns()
            spin(a.spin_ms)
            s1 = time.monotonic_ns()
            f_spin = freq_khz(freq_path)
            time.sleep(a.wait_ms / 1000)
            f_pre = freq_khz(freq_path)
            c1 = cpustat(stat_path)
            r0 = resource.getrusage(resource.RUSAGE_SELF)
            u1 = time.thread_time_ns()
            t0 = time.monotonic_ns()
            accepted = fg.deliver(pm.addr, first, last)
            t1 = time.monotonic_ns()
            f_post = freq_khz(freq_path)
            r1 = resource.getrusage(resource.RUSAGE_SELF)
            c2 = cpustat(stat_path)

            w0 = time.monotonic_ns()
            while True:
                vec = residency(pm.addr, npages)
                delivered = sum(vec[p - 1:p - 1 + k].count(1) for p in slots)
                deliver_ms = (time.monotonic_ns() - w0) // 1_000_000
                if delivered == n * k or deliver_ms >= DELIVER_TIMEOUT_MS:
                    break
                time.sleep(0.001)
            post_file = residency(pm.addr, npages).count(1)
            pm.close()

            w.writerow([a.config, a.round, os.getpid(), row["idx"], row["quantity"], form, k, n, seed, slots[0], pre,
                        t1 - t0, accepted, fg.calls, expected_calls(slots, form, a.chunk_pages), fg.pages,
                        first.value - t0, last.value - t0, hints_ns,
                        r1.ru_majflt - r0.ru_majflt, r1.ru_minflt - r0.ru_minflt, fg.calls - accepted,
                        *(c1[x] - c0[x] for x in ("nr_periods", "nr_throttled", "throttled_usec")),
                        *(c2[x] - c1[x] for x in ("nr_periods", "nr_throttled", "throttled_usec")),
                        delivered, post_file, deliver_ms, cpu_max, f_spin, f_pre, f_post,
                        f"{(s1 - s0) / 1000:.1f}", f"{(t0 - s1) / 1000:.1f}", f"{((t0 - s0) - (u1 - u0)) / 1000:.1f}",
                        *[""] * len(CINIT_COLUMNS)])
            out.flush()


# pages 13..82 (one run of 70) and 100: chunked at 32 is 32 + 32 + 6 and 1, four calls; the random
# page sets of the schedule seldom hold adjacent pages, so the merge is checked here
RUN_PROBE = list(range(13, 83)) + [100]


def imports(a):
    h = import_handler(a.handler_dir, run_calib.DESIGNS[a.design])
    calls = {form: h.Hints([(p - 1) * PAGE for p in RUN_PROBE], form, 32).calls for form in ("perpage", "chunked")}
    print(json.dumps({"sqlite_version": h.sqlite_bridge.libversion(), "env": vars(h.ENV), "run_probe_calls": calls},
                     sort_keys=True))


# --- the scratch code check ---------------------------------------------------------------------

FAKE_HELPER_C = r"""
#define _GNU_SOURCE
#include <fcntl.h>
#include <unistd.h>
static int drop(const char *path) {
    int fd = open(path, O_RDONLY);
    if (fd < 0 || fsync(fd) || posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED)) return 1;
    return close(fd);
}
int main(void) {   /* the real helper's sync + drop_caches, for the scratch file and bundle.json only */
    return drop(SCRATCH) || drop(BUNDLE);
}
"""
PICK_SLOTS_C = r"""
#define main calib_main
#include CALIB
#undef main
int main(int argc, char **argv) {   /* argv: npages k n seed; prints calib.c's pick_slots */
    g_npages = atol(argv[1]);
    long k = atol(argv[2]), n = atol(argv[3]);
    long *s = pick_slots(strtoull(argv[4], NULL, 10), k, n);
    for (long i = 0; i < n; i++) printf("%ld%c", s[i], i + 1 < n ? ' ' : '\n');
    return 0;
}
"""
WRITE_SYSCALLS = {"creat", "mkdir", "mkdirat", "rename", "renameat", "renameat2", "unlink", "unlinkat", "link",
                  "linkat", "symlink", "symlinkat", "truncate", "rmdir", "mknod", "mknodat", "chmod", "fchmodat",
                  "chown", "fchownat", "lchown", "utimensat", "setxattr", "lsetxattr", "removexattr"}
WRITE_FLAGS = ("O_CREAT", "O_WRONLY", "O_RDWR", "O_TRUNC")


def modifies_a_file(line):
    """An strace line that creates or changes a file. An open for writing of /dev/null changes nothing."""
    m = re.match(r"\d+\s+(\w+)\((.*)", line)
    if not m:
        return False
    call, rest = m.groups()
    if call in WRITE_SYSCALLS:
        return True
    return call.startswith("open") and any(f in rest for f in WRITE_FLAGS) and '"/dev/null"' not in rest


def check(a):
    if os.sched_getaffinity(0) != run_calib.BENCH_CPUS or not run_calib.holds_bench_lock():
        sys.exit("handler_calib check: run it as scripts/bench_lock.sh python3 -I model/microbench/handler_calib.py check")
    run_calib.use(a.design)
    import summarize
    summarize.DESIGN = run_calib.DESIGN
    Handler(a.design).check()
    work = Path(tempfile.mkdtemp(prefix=f"{a.design}-check-", dir=HERE / "build"))
    try:
        _check(a, work, summarize)
    finally:
        if not a.keep:
            shutil.rmtree(work)
            print(f"removed {work}")


def fake_helper(work, scratch, bundle, name):
    (work / f"{name}.c").write_text(FAKE_HELPER_C)
    subprocess.run(["cc", "-O2", f'-DSCRATCH="{scratch}"', f'-DBUNDLE="{bundle}"', "-o", str(work / name),
                    str(work / f"{name}.c")], check=True)
    return work / name


def _check(a, work, summarize):
    design, runner = run_calib.DESIGN, Handler(a.design)
    columns, parts = COLUMNS_OF[a.design], [c for c, _ in run_calib.CINIT_BUILD[a.design][1]]
    cfixed_q, cinit_q = design["cfixed_quantity"], design["cinit_quantity"]
    scratch = work / "scratch.db"
    with open(scratch, "wb") as f:
        for _ in range(a.mb):
            f.write(os.urandom(1 << 20))
        f.flush()
        os.fsync(f.fileno())
    if os.path.samefile(scratch, run_calib.DB) or sha256(scratch).startswith(run_calib.DB_SHA256_PREFIX):
        sys.exit("handler_calib check: the scratch file is test.db")
    npages = scratch.stat().st_size // PAGE
    print(f"scratch {scratch}: {npages} pages, {run_calib.sh('findmnt', '-no', 'SOURCE,FSTYPE', '-T', str(scratch))}")
    helper = fake_helper(work, scratch, bundle_path(design), "fake-drop-caches")

    print("\n# staged handler (env.txt lines)")
    env = runner.env()
    for k, v in env.items():
        print(f"{k}={v}")

    print("\n# import of handler.py under strace -f: file-creating or -modifying calls, and programs run")
    trace = work / "import.strace"
    subprocess.run(["strace", "-f", "-qq", "-o", str(trace), "-e", "trace=%file,execve",
                    sys.executable, "-I", "-B", __file__, "imports", "--design", a.design,
                    "--handler-dir", str(stage_dir(design))], check=True)
    lines = trace.read_text().splitlines()
    writes = [l for l in lines if modifies_a_file(l)]
    execs = [l for l in lines if "execve(" in l]
    print(f"{len(lines)} traced calls; {len(writes)} create or modify a file")
    for l in writes:
        print(f"  WRITE {l}")
    for l in lines:
        if "/dev/null" in l and any(f in l for f in WRITE_FLAGS):
            print(f"  null  {l}")
    for l in execs:
        print(f"  exec  {l[:200]}")
    if any("bundle.json" in l for l in lines):
        print("  " + next(l for l in lines if "bundle.json" in l))
    probe = json.loads(env["handler_import"])["run_probe_calls"]
    want = {form: expected_calls(RUN_PROBE, form, 32) for form in probe}
    print(f"\n# handler.Hints on a 70-page run plus one page: calls {probe}, expected {want}")
    run_probe_ok = probe == want == {"perpage": 71, "chunked": 4}

    rng = random.Random(a.seed)
    raw = work / "raw.csv"
    raw.write_text(",".join(columns) + "\n")
    plans, idx = {}, 0
    for cfg in a.configs.split(","):
        rows = [(cfixed_q, form, 1, n) for form in design["cfixed_modes"]
                for n in design["cfixed_n"] for _ in range(a.per_cell)]
        rows += [(cinit_q, form, i, 1) for i in range(1, len(design["cinit_labels"]) + 1)
                 for form in design["cinit_forms"] for _ in range(a.per_cell)]
        rng.shuffle(rows)
        plans[cfg] = []
        for q, form, k, n in rows:
            plans[cfg].append((idx, q, form, k, n, rng.getrandbits(63)))
            idx += 1
        plan = work / f"plan_{cfg}.csv"
        with open(plan, "w", newline="") as f:
            csv.writer(f).writerows([["idx", "quantity", "storage", "k", "n", "seed"]] + plans[cfg])
        cmd = run_calib.scoped(runner.command(plan, raw, cfg, 1, db=scratch, helper=helper), design["configs"][cfg])
        t = time.monotonic()
        rc = subprocess.run(cmd).returncode
        el = time.monotonic() - t
        print(f"\nconfig {cfg}: {len(rows)} samples in {el:.1f} s ({el / len(rows):.3f} s per sample, process start "
              f"included), exit {rc}")
        if rc:
            sys.exit(f"handler_calib check: worker failed in {cfg}")

    mismatch = 0
    cfixed_plans = [r for rs in plans.values() for r in rs if r[1] == cfixed_q]
    if cfixed_plans:
        print("\n# calib.c's pick_slots against the Python port, every plan seed, on this file and on test.db's size")
        (work / "slots.c").write_text(PICK_SLOTS_C)
        subprocess.run(["cc", "-O2", f'-DCALIB="{HERE / "calib.c"}"', "-o", str(work / "slots"), str(work / "slots.c")],
                       check=True)
        test_npages = run_calib.DB.stat().st_size // PAGE
        for _, _, _, k, n, seed in cfixed_plans:
            for np_ in (npages, test_npages):
                c = subprocess.run([str(work / "slots"), str(np_), str(k), str(n), str(seed)], capture_output=True,
                                   text=True, check=True).stdout.split()
                mismatch += list(map(int, c)) != pick_slots(seed, k, n, np_)
        print(f"{len(cfixed_plans) * 2} comparisons, {mismatch} differ")

    print("\n# per-sample checks")
    rows = list(csv.DictReader(open(raw)))
    bundle = json.loads(bundle_path(design).read_bytes())
    problems = []
    for r in rows:
        q = r["quantity"]
        empty = {c for c in columns if r[c] == ""}
        why = summarize.invalid_reason(r)
        n = int(r["n"])
        checks = [(empty != NOT_APPLICABLE[q], f"empty columns {sorted(empty)}, want {sorted(NOT_APPLICABLE[q])}"),
                  (why, f"invalid: {why}"),
                  (int(r["calls"]) != int(r["calls_expected"]), "calls != calls_expected")]
        if q == cfixed_q:
            want_calls = n if r["storage"] == "perpage" else int(r["calls_expected"])
            checks += [(int(r["delivered"]) != n, f"delivered {r['delivered']} != N {n}"),
                       (int(r["calls"]) != want_calls, f"calls {r['calls']} != {want_calls}"),
                       (int(r["accepted"]) != int(r["calls"]), "accepted != calls"),
                       (int(r["pages"]) != n, "Hints.pages != N"),
                       (not 0 <= int(r["c_first_ns"]) <= int(r["c_last_ns"]) <= int(r["t_ns"]),
                        "C clock not inside t0..t1")]
        else:
            label = design["cinit_labels"][int(r["k"]) - 1]
            offsets = bundle["plans"][r["workload"]][r["wseed"]][label]["offsets"]
            pages = [o // PAGE + 1 for o in offsets]
            want_calls = expected_calls(pages, r["storage"], design["chunk_pages"])
            checks += [(int(r["bundle_resident"]) != 0, f"bundle_resident {r['bundle_resident']}"),
                       (int(r["pages"]) != len(offsets), f"Hints.pages {r['pages']} != {len(offsets)} in the bundle"),
                       (int(r["calls"]) != want_calls, f"calls {r['calls']} != {want_calls} from the bundle"),
                       (r["storage"] == "perpage" and int(r["calls"]) != len(offsets), "perpage calls != pages"),
                       (sum(int(r[c]) for c in parts) != int(r["t_ns"]), f"{' + '.join(parts)} != t_ns (c_init)")]
        for bad, what in checks:
            if bad:
                problems.append(f"idx {r['idx']} {r['config']} {q} {r['storage']} k={r['k']} N={n}: {what}")
    seeded = []
    cf = next((r for r in rows if r["quantity"] == cfixed_q), None)
    ci = next(r for r in rows if r["quantity"] == cinit_q)
    if cf:
        seeded += [(cf, "rc", {"rc": "1"}), (cf, "cold", {"pre_resident": "1"}), (cf, "freq", {"freq_pre_khz": "-1"}),
                   (cf, "delivered", {"delivered": str(int(cf["n"]) - 1)})]
    seeded += [(ci, "rc", {"rc": "1"}), (ci, "cold", {"pre_resident": "1"}), (ci, "cold", {"bundle_resident": "1"}),
               (ci, "freq", {"freq_post_khz": "-1"})]
    for base in (b for b in (cf, ci) if b):
        quota = next((r for r in rows if r["quantity"] == base["quantity"]
                      and run_calib.DESIGN["configs"][r["config"]]["cpu_max"]), None)
        if quota:
            seeded.append((quota, "cpu_max", {"cpu_max": "max 100000"}))
    for base, name, change in seeded:
        if summarize.invalid_reason({**base, **change}) != name:
            problems.append(f"a seeded {name} failure ({change}) of a {base['quantity']} row was not caught")
    print(f"{len(rows)} samples, {len(problems)} problems; {len(seeded)} seeded failures "
          f"({', '.join(b['quantity'] + ':' + n for b, n, _ in seeded)}) each caught unless listed")
    for p in problems:
        print(f"  {p}")
    if cf:
        print("config\tform\tN\tcalls\tdelivered\tt_ns\tC loop ns\thints_ns\tcpu_max\twait_nr_periods\tidle_us")
        for r in sorted((r for r in rows if r["quantity"] == cfixed_q),
                        key=lambda r: (r["config"], r["storage"], int(r["n"]))):
            print(f"{r['config']}\t{r['storage']}\t{r['n']}\t{r['calls']}\t{r['delivered']}\t{r['t_ns']}\t"
                  f"{int(r['c_last_ns']) - int(r['c_first_ns'])}\t{r['hints_ns']}\t{r['cpu_max']}\t"
                  f"{r['wait_nr_periods']}\t{r['idle_us']}")
        print()
    print("config\tlabel\tform\tpoint\tpages\tcalls\tcalls_expected\tbundle_resident\tpre_resident\t"
          f"read_ns\tparse_ns\t{chr(9).join(parts)}\tc_init (t_ns)\tmajflt\ttimed_nr_throttled")
    for r in sorted((r for r in rows if r["quantity"] == cinit_q),
                    key=lambda r: (r["config"], int(r["k"]), r["storage"])):
        print(f"{r['config']}\t{design['cinit_labels'][int(r['k']) - 1]}\t{r['storage']}\t{r['workload']}/{r['wseed']}\t"
              f"{r['pages']}\t{r['calls']}\t{r['calls_expected']}\t{r['bundle_resident']}\t{r['pre_resident']}\t"
              f"{r['read_ns']}\t{r['parse_ns']}\t{chr(9).join(r[c] for c in parts)}\t{r['t_ns']}\t{r['majflt']}\t"
              f"{r['timed_nr_throttled']}")

    if design.get("hint_build_lap"):
        problems += lap_refusals(a.design, design, work)
        problems += float_offsets(a.design, design, runner, work, scratch, rng)

    print("\n# summarize.py on this scratch directory (scratch data, one round: no CIs)")
    (work / "env.txt").write_text(f"config_hash={run_calib.config_hash()}\n")
    print(subprocess.run([sys.executable, "-I", str(HERE / "summarize.py"), str(work)], capture_output=True,
                         text=True, check=True).stdout)
    if problems or mismatch or writes or not run_probe_ok:
        sys.exit("handler_calib check: FAILED")
    print("handler_calib check: passed")


def lap_refusals(name, design, work):
    """The worker's import refuses handler.py copies whose pinned lines are not the mirrored lap: the
    integer check replaced by `pass`, and the whole file shifted down one line. Problems, if any."""
    staged = stage_dir(design)
    src = (staged / "handler.py").read_bytes()
    check_line = b"                    collections.deque(map(operator.index, offsets), maxlen=0)\n"
    variants = {"integer check replaced by pass": src.replace(check_line, b"                    pass\n"),
                "one line inserted at the top": b"# shifted\n" + src}
    print("\n# hint_build lap pin: the worker's import of a modified handler.py copy")
    problems = []
    for i, (what, text) in enumerate(variants.items()):
        d = work / f"lap-{i}"
        shutil.copytree(staged, d)
        (d / "handler.py").write_bytes(text)
        r = subprocess.run([sys.executable, "-I", "-B", __file__, "imports", "--design", name, "--handler-dir", str(d)],
                           capture_output=True, text=True)
        refused = r.returncode != 0 and "not the hint_build lap" in r.stderr
        print(f"{what}: changed {text != src}, exit {r.returncode}, {'refused' if refused else 'NOT REFUSED'}: "
              f"{r.stderr.strip()}")
        if text == src or not refused:
            problems.append(f"lap pin: {what} was not refused")
    return problems


def float_offsets(name, design, runner, work, scratch, rng):
    """A bundle copy where one offset of every label's plan is the same page as a float (8192.0 for 8192),
    which passes the bounds check; each (label, form) sample on it must fail rc 1 at the integer check
    inside the timed build, after a parse that succeeded. Problems, if any."""
    copy = json.loads(bundle_path(design).read_bytes())
    for seeds in copy["plans"].values():
        for plans in seeds.values():
            for label in design["cinit_labels"]:
                offsets = plans[label]["offsets"]
                offsets[len(offsets) // 2] = float(offsets[len(offsets) // 2])
    fb = work / "float" / "bundle.json"
    fb.parent.mkdir()
    fb.write_text(json.dumps(copy))
    helper = fake_helper(work, scratch, fb, "fake-drop-caches-float")
    plan, raw = work / "plan_float.csv", work / "float.csv"
    rows = [(9000 + i, design["cinit_quantity"], form, k, 1, rng.getrandbits(63))
            for i, (k, form) in enumerate((k, f) for k in range(1, len(design["cinit_labels"]) + 1)
                                          for f in design["cinit_forms"])]
    with open(plan, "w", newline="") as f:
        csv.writer(f).writerows([["idx", "quantity", "storage", "k", "n", "seed"]] + rows)
    raw.write_text(",".join(COLUMNS_OF[name]) + "\n")
    r = subprocess.run(runner.command(plan, raw, "u", 1, db=scratch, helper=helper, bundle=fb),
                       capture_output=True, text=True)
    print(f"\n# a float offset (same page) in every plan of a bundle copy: worker exit {r.returncode}, stderr:")
    print(r.stderr.rstrip())
    problems = [] if r.returncode == 0 else [f"float: worker exit {r.returncode}"]
    print("idx\tlabel\tform\tpoint\trc\tbundle_resident\tread_ns\tparse_ns\tt_ns\traised at")
    for row in csv.DictReader(open(raw)):
        err = next((l for l in r.stderr.splitlines() if l.startswith(f"handler_calib: idx {row['idx']}: ")), "")
        at = err.rpartition("[at ")[2].rstrip("]")
        print(f"{row['idx']}\t{design['cinit_labels'][int(row['k']) - 1]}\t{row['storage']}\t"
              f"{row['workload']}/{row['wseed']}\t{row['rc']}\t{row['bundle_resident']}\t{row['read_ns']}\t"
              f"{row['parse_ns']}\t{row['t_ns'] or '(none)'}\t{at}")
        if not (row["rc"] == "1" and row["t_ns"] == "" and row["parse_ns"] != "" and row["bundle_resident"] == "0"
                and "TypeError: 'float' object cannot be interpreted as an integer" in err
                and at.startswith("handler_calib.py:") and "operator.index" in at):
            problems.append(f"float: idx {row['idx']} did not fail at the integer check inside the build")
    if sum(1 for _ in open(raw)) - 1 != len(rows):
        problems.append("float: a sample is missing")
    return problems


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("worker")
    for flag in ("--design", "--db", "--bundle", "--plan", "--out", "--helper", "--handler-dir", "--config"):
        p.add_argument(flag, required=True)
    for flag in ("--chunk-pages", "--round", "--cpu", "--spin-ms", "--wait-ms"):
        p.add_argument(flag, type=int, required=True)
    p.set_defaults(fn=worker)
    p = sub.add_parser("imports")
    p.add_argument("--design", required=True)
    p.add_argument("--handler-dir", required=True)
    p.set_defaults(fn=imports)
    p = sub.add_parser("check")
    p.add_argument("--design", choices=("amend7", "amend8"), default="amend7")
    p.add_argument("--configs", default="u,b100")
    p.add_argument("--per-cell", type=int, default=2)
    p.add_argument("--mb", type=int, default=200)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--keep", action="store_true", help="keep the scratch directory")
    p.set_defaults(fn=check)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
