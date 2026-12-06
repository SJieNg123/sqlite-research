"""R2 filesystem diagnostic for AWS Lambda. Records no latency of any kind.

Lambda is the held-out platform for the #4 cost model, so this probe answers
only questions that need no clock: what /var/task and /tmp are, what block size
squashfs reports, and what POSIX_FADV_WILLNEED and POSIX_FADV_DONTNEED leave in
the page cache.

mincore returns EPERM on Lambda (deployment/lambda/diag.py), so residency is
read from /proc/self/io read_bytes instead. A 4 KB pread that raises this
task's read_bytes went to the block device and was a miss; one that leaves it
unchanged was served from memory. The `controls` section checks this signal:
a first read of an untouched region must raise read_bytes and an immediate
re-read must not. Every other section is still emitted; when controls.usable is
false the analysis reads those sections as no evidence either way.

squashfs decompresses whole blocks aligned to the file start, so on /var/task
every test uses 1 MB regions that no earlier test in this environment touched,
one probe per region, so no probe can be warmed by another test's read.

Last, `deliver_library` loads libr2deliver.so, the C delivery loop the R2 handler
uses, and calls it on four pages the /tmp copy already read, to show it loads here.

Handler: fsdiag.handler. The result is the invocation's return value and one
FSDIAG log line.
"""
import ctypes
import json
import os
import random
import shutil
import time

PAGE = 4096
REGION = 1 << 20
PKG_DB = os.path.join(os.environ.get("LAMBDA_TASK_ROOT", os.path.dirname(os.path.abspath(__file__))), "test.db")
TMP_DB = os.path.join(os.environ.get("R2_TMP_DIR", "/tmp"), "r2_fsdiag.db")
# Offsets inside a region, chosen to straddle the 128 KB, 256 KB, 512 KB and 1 MB
# boundaries, so the largest offset still served from memory bounds the unit that
# one cold read decompresses.
SPAN_OFFSETS = [4 << 10, 60 << 10, 124 << 10, 132 << 10, 252 << 10, 260 << 10,
                508 << 10, 516 << 10, 1020 << 10, 1028 << 10]
SPAN_REPS = 2
WILLNEED_PROBES = [0, 4 << 10, 132 << 10, 1020 << 10]
WILLNEED_REPS = 2
DONTNEED_REPS = 3

_libc = ctypes.CDLL(None, use_errno=True)


def read_bytes():
    with open("/proc/self/io") as f:
        for line in f:
            if line.startswith("read_bytes:"):
                return int(line.split()[1])
    raise OSError("no read_bytes in /proc/self/io")


def cached_kb():
    with open("/proc/meminfo") as f:
        for line in f:
            if line.startswith("Cached:"):
                return int(line.split()[1])


def probe(fd, off):
    """read_bytes charged to one aligned 4 KB pread at off: 0 means served from memory."""
    off -= off % PAGE
    rb = read_bytes()
    os.pread(fd, PAGE, off)
    return read_bytes() - rb


class Regions:
    """Hands out 1 MB regions no test has touched yet, in a seeded order.

    take(n) reserves n adjacent regions, so a probe that crosses into the next
    region still lands in untouched data.
    """

    def __init__(self, size, seed):
        self.free = set(range(size // REGION))
        self.order = random.Random(seed).sample(sorted(self.free), len(self.free))

    def take(self, n=1):
        for r in self.order:
            if all(r + i in self.free for i in range(n)):
                for i in range(n):
                    self.free.discard(r + i)
                return r * REGION
        raise RuntimeError("out of untouched regions")


def _mincore(path):
    """Expected to fail with EPERM on Lambda; recorded so the claim is re-checked."""
    _libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p]
    _libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    _libc.mmap.restype = ctypes.c_void_p
    _libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
    vec = ctypes.create_string_buffer(1)
    fd = os.open(path, os.O_RDONLY)
    try:
        a = _libc.mmap(None, PAGE, 1, 1, fd, 0)  # PROT_READ, MAP_SHARED
        rc = _libc.mincore(ctypes.c_void_p(a), PAGE, vec)
        err = ctypes.get_errno() if rc else 0
        _libc.munmap(ctypes.c_void_p(a), PAGE)
    finally:
        os.close(fd)
    return "ok" if rc == 0 else os.strerror(err)


def environment():
    out = {"uname": list(os.uname()), "page_size": os.sysconf("SC_PAGE_SIZE"),
           "cpu_count": os.cpu_count()}
    dirs = {"package": os.path.dirname(os.path.realpath(PKG_DB)), "tmp": os.path.dirname(TMP_DB)}
    with open("/proc/mounts") as f:
        mounts = [l.split() for l in f]
    for name, d in dirs.items():
        best = max((m for m in mounts if d == m[1] or d.startswith(m[1].rstrip("/") + "/")),
                   key=lambda m: len(m[1]))
        s = os.statvfs(d)
        out[f"{name}_fs"] = {"dir": d, "mount": " ".join(best[:4]), "f_bsize": s.f_bsize,
                             "f_frsize": s.f_frsize, "f_blocks": s.f_blocks}
    st = os.stat(PKG_DB)
    out["db"] = {"size": st.st_size, "st_blksize": st.st_blksize, "st_dev": st.st_dev}
    with open("/proc/self/status") as f:
        out.update({l.split(":")[0]: l.split(":", 1)[1].strip() for l in f
                    if l.startswith(("Seccomp:", "NoNewPrivs:"))})
    with open("/proc/self/io") as f:
        out["proc_self_io"] = f.read().split("\n")
    with open("/proc/meminfo") as f:
        out["meminfo_kb"] = {l.split(":")[0]: int(l.split()[1]) for l in f
                             if l.split(":")[0] in ("MemTotal", "MemAvailable", "Cached")}
    with open("/proc/filesystems") as f:
        out["filesystems"] = [l.split()[-1] for l in f]
    ra = {}
    for dev in sorted(os.listdir("/sys/block")) if os.path.isdir("/sys/block") else []:
        try:
            with open(f"/sys/block/{dev}/queue/read_ahead_kb") as f:
                ra[dev] = int(f.read())
        except OSError as e:
            ra[dev] = str(e)
    out["read_ahead_kb"] = ra
    try:
        out["mincore_var_task"] = _mincore(PKG_DB)
    except OSError as e:
        out["mincore_var_task"] = str(e)
    return out


def controls(fd, regions, reps=4):
    """Is read_bytes a usable miss signal on this file? first > 0, second == 0 expected."""
    rows = []
    for _ in range(reps):
        off = regions.take()
        rows.append({"region_off": off, "first": probe(fd, off), "second": probe(fd, off)})
    return {"rows": rows,
            "usable": all(r["first"] > 0 and r["second"] == 0 for r in rows)}


def span(fd, regions):
    """After a cold read at a region's start, which offsets are already in memory?"""
    rows = []
    for d in SPAN_OFFSETS:
        for _ in range(SPAN_REPS):
            base = regions.take(2)
            first = probe(fd, base)
            rows.append({"offset": d, "first_read_bytes": first, "probe_read_bytes": probe(fd, base + d)})
    return rows


def willneed(fd, regions):
    """WILLNEED on one page: what reaches the page cache, and is it charged in the call?

    cached_kb is read before the call, right after it returns, and 0.5 s later. A
    rise after return means the call left work outstanding; read_bytes charged to
    this task during the call means the I/O was issued from the caller's context.
    """
    rows = []
    for d in WILLNEED_PROBES:
        for _ in range(WILLNEED_REPS):
            base = regions.take(2)
            c0, rb0 = cached_kb(), read_bytes()
            os.posix_fadvise(fd, base, PAGE, os.POSIX_FADV_WILLNEED)
            rb1, c1 = read_bytes(), cached_kb()
            time.sleep(0.5)
            c2 = cached_kb()
            rows.append({"probe_offset": d, "read_bytes_in_call": rb1 - rb0,
                         "cached_kb_delta_at_return": c1 - c0,
                         "cached_kb_delta_after_500ms": c2 - c0,
                         "probe_read_bytes": probe(fd, base + d)})
    return rows


def dontneed(fd, regions, other):
    """Read a whole region, DONTNEED it, then probe its first page.

    `other` reads the first page of two untouched regions in between, so a
    filesystem-internal block cache cannot serve the probe. The paired control
    does the same without DONTNEED.
    """
    rows = []
    for arm in ("dontneed", "control"):
        for _ in range(DONTNEED_REPS):
            base = regions.take()
            os.pread(fd, REGION, base)
            warm = probe(fd, base)
            c0 = cached_kb()
            if arm == "dontneed":
                os.posix_fadvise(fd, base, REGION, os.POSIX_FADV_DONTNEED)
            c1 = cached_kb()
            for _ in range(2):
                os.pread(fd, PAGE, other.take())
            rows.append({"arm": arm, "warm_probe_read_bytes": warm, "cached_kb_delta": c1 - c0,
                         "probe_read_bytes_after": probe(fd, base)})
    return rows


def tmp_copy_state(sample=16):
    """The /tmp arm's starting state: copy, then probe pages spread over the copy,
    then fsync + whole-file DONTNEED and probe a disjoint spread."""
    shutil.copyfile(PKG_DB, TMP_DB)
    size = os.path.getsize(TMP_DB)
    stride = size // (2 * sample)
    after_copy_offs = [i * 2 * stride for i in range(sample)]
    after_dn_offs = [o + stride for o in after_copy_offs]
    fd = os.open(TMP_DB, os.O_RDONLY)
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)
        after_copy = [probe(fd, o) for o in after_copy_offs]
        wfd = os.open(TMP_DB, os.O_WRONLY)
        os.fsync(wfd)
        os.close(wfd)
        c0 = cached_kb()
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        c1 = cached_kb()
        after_dn = [probe(fd, o) for o in after_dn_offs]
    finally:
        os.close(fd)
    return {"after_copy_probe_read_bytes": after_copy,
            "after_fsync_dontneed_probe_read_bytes": after_dn,
            "whole_file_dontneed_cached_kb_delta": c1 - c0}


def run_file(path, seed):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)  # no readahead on this fd's reads
        regions = Regions(os.fstat(fd).st_size, seed)
        out = {"controls": controls(fd, regions)}
        out["span"] = span(fd, regions)
        out["willneed"] = willneed(fd, regions)
        out["dontneed"] = dontneed(fd, regions, regions)
        out["regions_left"] = len(regions.free)
        return out
    finally:
        os.close(fd)


def deliver_library():
    try:
        lib = ctypes.CDLL(os.path.join(os.path.dirname(PKG_DB), "libr2deliver.so"))
    except OSError as e:
        return {"loaded": False, "error": str(e)}
    _libc.mmap.restype = ctypes.c_void_p
    _libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
    _libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    lib.r2_deliver_willneed.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint64), ctypes.c_int]
    size = os.path.getsize(PKG_DB)
    fd = os.open(PKG_DB, os.O_RDONLY)
    try:
        addr = _libc.mmap(None, size, 1, 1, fd, 0)
        offs = (ctypes.c_uint64 * 4)(4096, 8192, 12288, 16384)  # tmp_copy_state already read the whole file
        accepted = lib.r2_deliver_willneed(addr, offs, 4)
        _libc.munmap(ctypes.c_void_p(addr), size)
    finally:
        os.close(fd)
    return {"loaded": True, "accepted": accepted, "of": 4}


def handler(event, context):
    out = {"mem_mb": int(context.memory_limit_in_mb) if context else None,
           "function": context.function_name if context else None,
           "environment": environment()}
    out["var_task"] = run_file(PKG_DB, seed=1)
    out["tmp"] = tmp_copy_state()
    out["tmp_file"] = run_file(TMP_DB, seed=2)
    os.remove(TMP_DB)
    out["deliver_library"] = deliver_library()
    print("FSDIAG " + json.dumps(out))
    return out
