#!/usr/bin/env python3
"""c_fixed of the Lambda R2 handler's request-path delivery (prereg/R4-calib-amend7.md).

The handler code is taken from r2-lambda at the commit pinned in run_calib.AMEND7, never from a
checkout: `build` writes it with `git show` into build/handler-<sha7>/ and compiles libr2deliver.so
there with build.sh's command.

  run_calib.py --design amend7 build | plan | run     stage the handler, print the schedule, measure;
                                                      `run` starts one worker per (round, configuration)
  handler_calib.py worker ...                          one process: the samples of one plan file
  handler_calib.py imports --handler-dir D             import handler.py as the worker does; print what
                                                       its module-level Env() recorded
  scripts/bench_lock.sh python3 -I model/microbench/handler_calib.py check
                                                       code check on a 200 MB random scratch file next to
                                                       the build directory (never test.db), with a fake
                                                       drop-caches helper; keeps nothing

Per sample, as calib.c does for its quantities: build handler.Hints(offsets, form, chunk_pages) (the
handler builds it during init: timed on its own, outside the timed section); open the DB with the
handler's residency.PageMap (the mapping the handler hints through, made before t0 as in
_measure_plan); reset (MADV_COLD, MADV_PAGEOUT, MADV_DONTNEED on a second mapping, then the
drop-caches helper); count resident pages; spin; sleep; then t0, fg.deliver(pm.addr, first, last),
t1; then poll mincore until every hinted page is resident or 2 s pass.
"""
import argparse
import csv
import ctypes
import hashlib
import json
import os
import random
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_calib  # noqa: E402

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


def commit():
    return run_calib.AMEND7["handler_commit"]


def stage_dir():
    return HERE / "build" / f"handler-{commit()[:7]}"


def blob(path):
    return subprocess.run(["git", "show", f"{commit()}:{path}"], cwd=run_calib.ROOT, check=True,
                          capture_output=True).stdout


def compile_so(where):
    subprocess.run(CC, cwd=where, check=True)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Handler:
    """The runner of amendment 7, with the interface of run_calib.Calib."""
    columns = COLUMNS

    @staticmethod
    def build():
        d = stage_dir()
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        for name, path in SOURCES.items():
            (d / name).write_bytes(blob(path))
        compile_so(d)
        print(f"staged {d.relative_to(run_calib.ROOT)} from {commit()}")
        for name in sorted(os.listdir(d)):
            print(f"  {sha256(d / name)}  {name}")

    @staticmethod
    def check():
        """The staged files are the pinned blobs, nothing else is there (no bundle.json, so the
        handler's Env() stops at its first open), and the .so is what build.sh's command makes of
        the staged deliver.c."""
        d = stage_dir()
        want = set(SOURCES) | {SO}
        if not d.is_dir() or set(os.listdir(d)) != want:
            sys.exit(f"handler_calib: {d} must hold exactly {sorted(want)}; run `run_calib.py --design amend7 build`")
        for name, path in SOURCES.items():
            if (d / name).read_bytes() != blob(path):
                sys.exit(f"handler_calib: {d / name} differs from {commit()}:{path}")
        with tempfile.TemporaryDirectory() as t:
            shutil.copy(d / "deliver.c", t)
            compile_so(t)
            if sha256(Path(t) / SO) != sha256(d / SO):
                sys.exit(f"handler_calib: {d / SO} is not what `{' '.join(CC)}` builds from the staged deliver.c")

    @staticmethod
    def env():
        d = stage_dir()
        lines = {"handler_commit": commit(), "handler_dir": str(d.relative_to(run_calib.ROOT))}
        lines.update({f"sha256_{name}": sha256(d / name) for name in sorted(set(SOURCES) | {SO})})
        lines["cc"] = " ".join(CC)
        lines["gcc"] = subprocess.run(["gcc", "--version"], capture_output=True, text=True).stdout.splitlines()[0]
        lines["python"] = sys.version.split()[0]
        lines["handler_import"] = subprocess.run([sys.executable, "-I", "-B", __file__, "imports", "--handler-dir", str(d)],
                                             capture_output=True, text=True, check=True).stdout.strip()
        return lines

    @staticmethod
    def command(plan, raw, cfg, r, db=None, helper=None):
        design = run_calib.DESIGN
        return [sys.executable, "-I", "-B", __file__, "worker",
                "--db", str(db or run_calib.DB), "--plan", str(plan), "--out", str(raw),
                "--helper", str(helper or run_calib.HELPER), "--handler-dir", str(stage_dir()),
                "--chunk-pages", str(design["chunk_pages"]), "--config", cfg, "--round", str(r),
                "--cpu", str(design["cpu"]), "--spin-ms", str(design["spin_ms"]),
                "--wait-ms", str(design["configs"][cfg]["wait_ms"])]


# --- the pinned handler -------------------------------------------------------------------------

def import_handler(handler_dir):
    """handler.py from handler_dir, with LAMBDA_TASK_ROOT there and no bundle.json, so its module-level
    Env() records the missing bundle and does nothing else. Exits if anything else happened."""
    d = Path(handler_dir).resolve()
    if (d / "bundle.json").exists():
        sys.exit(f"handler_calib: {d}/bundle.json exists; Env() would load a plan")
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
    env = vars(handler.ENV)
    if (set(env) != {"invocations", "error", "point", "init_us", "init_read_bytes"}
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


def worker(a):
    os.sched_setaffinity(0, {a.cpu})
    h = import_handler(a.handler_dir)
    npages = os.stat(a.db).st_size // PAGE
    stat_path, cpu_max = cgroup_files()
    freq_path = Path(f"/sys/devices/system/cpu/cpu{a.cpu}/cpufreq/scaling_cur_freq")
    with open(a.plan) as f:
        rows = list(csv.DictReader(f))
    with open(a.out, "a", newline="") as out:
        w = csv.writer(out)
        for row in rows:
            if row["quantity"] != "cfixed_handler":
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
                        f"{(s1 - s0) / 1000:.1f}", f"{(t0 - s1) / 1000:.1f}", f"{((t0 - s0) - (u1 - u0)) / 1000:.1f}"])
            out.flush()


# pages 13..82 (one run of 70) and 100: chunked at 32 is 32 + 32 + 6 and 1, four calls; the random
# page sets of the schedule seldom hold adjacent pages, so the merge is checked here
RUN_PROBE = list(range(13, 83)) + [100]


def imports(a):
    h = import_handler(a.handler_dir)
    calls = {form: h.Hints([(p - 1) * PAGE for p in RUN_PROBE], form, 32).calls for form in ("perpage", "chunked")}
    print(json.dumps({"sqlite_version": h.sqlite_bridge.libversion(), "env": vars(h.ENV), "run_probe_calls": calls},
                     sort_keys=True))


# --- the scratch code check ---------------------------------------------------------------------

FAKE_HELPER_C = r"""
#define _GNU_SOURCE
#include <fcntl.h>
#include <unistd.h>
int main(void) {   /* the real helper's sync + drop_caches, for one scratch file only */
    int fd = open(SCRATCH, O_RDONLY);
    if (fd < 0 || fsync(fd) || posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED)) return 1;
    return close(fd);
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
    run_calib.use("amend7")
    import summarize
    summarize.DESIGN = run_calib.DESIGN
    Handler.check()
    work = Path(tempfile.mkdtemp(prefix="amend7-check-", dir=HERE / "build"))
    try:
        _check(a, work, summarize)
    finally:
        if not a.keep:
            shutil.rmtree(work)
            print(f"removed {work}")


def _check(a, work, summarize):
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
    helper = work / "fake-drop-caches"
    (work / "fake.c").write_text(FAKE_HELPER_C)
    subprocess.run(["cc", "-O2", f'-DSCRATCH="{scratch}"', "-o", str(helper), str(work / "fake.c")], check=True)

    print("\n# staged handler (env.txt lines)")
    env = Handler.env()
    for k, v in env.items():
        print(f"{k}={v}")

    print("\n# import of handler.py under strace -f: file-creating or -modifying calls, and programs run")
    trace = work / "import.strace"
    subprocess.run(["strace", "-f", "-qq", "-o", str(trace), "-e", "trace=%file,execve",
                    sys.executable, "-I", "-B", __file__, "imports", "--handler-dir", str(stage_dir())], check=True)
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
    raw.write_text(",".join(COLUMNS) + "\n")
    design = run_calib.DESIGN
    plans, idx = {}, 0
    for cfg in a.configs.split(","):
        rows = [(design["cfixed_quantity"], form, 1, n) for form in design["cfixed_modes"]
                for n in design["cfixed_n"] for _ in range(a.per_cell)]
        rng.shuffle(rows)
        plans[cfg] = []
        for q, form, k, n in rows:
            plans[cfg].append((idx, q, form, k, n, rng.getrandbits(63)))
            idx += 1
        plan = work / f"plan_{cfg}.csv"
        with open(plan, "w", newline="") as f:
            csv.writer(f).writerows([["idx", "quantity", "storage", "k", "n", "seed"]] + plans[cfg])
        cmd = run_calib.scoped(Handler.command(plan, raw, cfg, 1, db=scratch, helper=helper), design["configs"][cfg])
        t = time.monotonic()
        rc = subprocess.run(cmd).returncode
        el = time.monotonic() - t
        print(f"\nconfig {cfg}: {len(rows)} samples in {el:.1f} s ({el / len(rows):.3f} s per sample, process start "
              f"included), exit {rc}")
        if rc:
            sys.exit(f"handler_calib check: worker failed in {cfg}")

    print("\n# calib.c's pick_slots against the Python port, every plan seed, on this file and on test.db's size")
    (work / "slots.c").write_text(PICK_SLOTS_C)
    subprocess.run(["cc", "-O2", f'-DCALIB="{HERE / "calib.c"}"', "-o", str(work / "slots"), str(work / "slots.c")],
                   check=True)
    test_npages = run_calib.DB.stat().st_size // PAGE
    mismatch = 0
    for _, _, _, k, n, seed in (r for rs in plans.values() for r in rs):
        for np_ in (npages, test_npages):
            c = subprocess.run([str(work / "slots"), str(np_), str(k), str(n), str(seed)], capture_output=True,
                               text=True, check=True).stdout.split()
            mismatch += list(map(int, c)) != pick_slots(seed, k, n, np_)
    print(f"{sum(len(rs) for rs in plans.values()) * 2} comparisons, {mismatch} differ")

    print("\n# per-sample checks")
    rows = list(csv.DictReader(open(raw)))
    problems = []
    for r in rows:
        empty = [c for c in COLUMNS if r[c] == ""]
        why = summarize.invalid_reason(r)
        n = int(r["n"])
        want_calls = n if r["storage"] == "perpage" else int(r["calls_expected"])
        for bad, what in ((empty, f"empty columns {empty}"), (why, f"invalid: {why}"),
                          (int(r["delivered"]) != n, f"delivered {r['delivered']} != N {n}"),
                          (int(r["calls"]) != want_calls, f"calls {r['calls']} != {want_calls}"),
                          (int(r["calls"]) != int(r["calls_expected"]), "calls != calls_expected"),
                          (int(r["accepted"]) != int(r["calls"]), "accepted != calls"),
                          (int(r["pages"]) != n, "Hints.pages != N"),
                          (not 0 <= int(r["c_first_ns"]) <= int(r["c_last_ns"]) <= int(r["t_ns"]),
                           "C clock not inside t0..t1")):
            if bad:
                problems.append(f"idx {r['idx']} {r['config']} {r['storage']} N={n}: {what}")
    seeded = {"rc": {"rc": "1"}, "cold": {"pre_resident": "1"}, "freq": {"freq_pre_khz": "-1"},
              "delivered": {"delivered": str(int(rows[0]["n"]) - 1)}}
    quota = next((r for r in rows if run_calib.DESIGN["configs"][r["config"]]["cpu_max"]), None)
    for name, change in seeded.items():
        if summarize.invalid_reason({**rows[0], **change}) != name:
            problems.append(f"a seeded {name} failure was not caught")
    if quota and summarize.invalid_reason({**quota, "cpu_max": "max 100000"}) != "cpu_max":
        problems.append("a seeded cpu_max failure was not caught")
    print(f"{len(rows)} samples, {len(problems)} problems (seeded failures rc, cold, freq, delivered"
          f"{', cpu_max' if quota else ''} each caught unless listed)")
    for p in problems:
        print(f"  {p}")
    print("config\tform\tN\tsamples\tcalls\tdelivered\tt_ns\tC loop ns\thints_ns\tcpu_max\twait_nr_periods\tidle_us")
    for r in sorted(rows, key=lambda r: (r["config"], r["storage"], int(r["n"]))):
        print(f"{r['config']}\t{r['storage']}\t{r['n']}\t1\t{r['calls']}\t{r['delivered']}\t{r['t_ns']}\t"
              f"{int(r['c_last_ns']) - int(r['c_first_ns'])}\t{r['hints_ns']}\t{r['cpu_max']}\t"
              f"{r['wait_nr_periods']}\t{r['idle_us']}")

    print("\n# summarize.py on this scratch directory (scratch data, one round: no CIs)")
    (work / "env.txt").write_text(f"config_hash={run_calib.config_hash()}\n")
    print(subprocess.run([sys.executable, "-I", str(HERE / "summarize.py"), str(work)], capture_output=True,
                         text=True, check=True).stdout)
    if problems or mismatch or writes or not run_probe_ok:
        sys.exit("handler_calib check: FAILED")
    print("handler_calib check: passed")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("worker")
    for flag in ("--db", "--plan", "--out", "--helper", "--handler-dir", "--config"):
        p.add_argument(flag, required=True)
    for flag in ("--chunk-pages", "--round", "--cpu", "--spin-ms", "--wait-ms"):
        p.add_argument(flag, type=int, required=True)
    p.set_defaults(fn=worker)
    p = sub.add_parser("imports")
    p.add_argument("--handler-dir", required=True)
    p.set_defaults(fn=imports)
    p = sub.add_parser("check")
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
