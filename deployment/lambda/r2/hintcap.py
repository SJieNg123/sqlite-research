"""How many pages one MADV_WILLNEED range hint brings in on AWS Lambda. Records no time of any kind.

The R2 handler's chunked delivery sends one madvise(MADV_WILLNEED) per range of adjacent pages,
cut to chunk_pages pages (deployment/lambda/r2/handler.py, deliver.c). On the workstation one
hint delivers at most read_ahead_kb * 1024 / 4096 pages and still returns success. This probe
measures the same cap on Lambda, for the storage named by HINTCAP_STORAGE:
  package  the squashfs /var/task copy of the database, in a fresh environment
  tmp      a /tmp copy, fsync'd and dropped with POSIX_FADV_DONTNEED before the trials

Lambda is the held-out platform for the #4 cost model, so nothing here reads a clock into the
result: residency only. mincore returns EPERM on Lambda, so, as in fsdiag.py, a page is
resident when a 4 KB pread of it on a POSIX_FADV_RANDOM descriptor leaves this task's
/proc/self/io read_bytes unchanged, and missing when it raises it.

Each trial takes an untouched 2 MB slot, sends one range hint of k pages through
r2_deliver_willneed_ranges (the handler's own C loop) on a mapping of the file, lets the
asynchronous fill land (SETTLE_S, not recorded), then probes:
  tmp      every page from 4 pages before the range to 64 pages after it, one pread each
           (readahead is off on the probing descriptor, so a probe reads only its own page)
  package  one page per 128 KB squashfs block over the same span, because a miss decompresses
           its whole block and would warm the rest of the block for later probes; a block the
           range overlaps is probed at its first page inside the range, others at their start
k is 0 (control: no hint, every probe must miss), 1, 8, 32, 64 and 128 pages; the range starts
on a 128 KB boundary (aligned) or 4 pages before one (cross); REPS trials of each. Each trial and
each read_bytes control owns an untouched aligned 2 MB slot, and the probed span stays inside it
(40 of the 51 slots in test.db). After its probes a trial drops its slot with POSIX_FADV_DONTNEED,
so probed pages do not crowd a 128 MB function.

Handler: hintcap.handler. The result is the invocation's return value; nothing is logged.
"""
import ctypes
import hashlib
import os
import random
import shutil
import time

PAGE = 4096
BLOCK = 128 << 10
SLOT = 2 << 20
KS = (0, 1, 8, 32, 64, 128)
STARTS = {"aligned": BLOCK, "cross": 2 * BLOCK - 4 * PAGE}   # offsets into a trial's 2 MB
BEFORE_PAGES, AFTER_PAGES = 4, 64
REPS = 3
SETTLE_S = 0.5
TASK_ROOT = os.environ.get("LAMBDA_TASK_ROOT", os.path.dirname(os.path.abspath(__file__)))
PKG_DB = os.path.join(TASK_ROOT, "test.db")
TMP_DB = os.path.join(os.environ.get("R2_TMP_DIR", "/tmp"), "r2_hintcap.db")
INVOCATIONS = [0]

_libc = ctypes.CDLL(None, use_errno=True)
_libc.mmap.restype = ctypes.c_void_p
_libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
_libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]


def read_bytes():
    with open("/proc/self/io") as f:
        for line in f:
            if line.startswith("read_bytes:"):
                return int(line.split()[1])
    raise OSError("no read_bytes in /proc/self/io")


def probe(fd, off):
    """read_bytes charged to one aligned 4 KB pread at off: 0 means it was resident."""
    rb = read_bytes()
    os.pread(fd, PAGE, off - off % PAGE)
    return read_bytes() - rb


class Regions:
    """Aligned 2 MB slots no trial or control has touched yet, handed out in a seeded order."""

    def __init__(self, size, seed):
        self.free = random.Random(seed).sample(range(size // SLOT), size // SLOT)

    def take(self):
        if not self.free:
            raise RuntimeError("out of untouched slots")
        return self.free.pop() * SLOT


def environment(path):
    out = {"uname": list(os.uname()), "page_size": os.sysconf("SC_PAGE_SIZE"), "db_size": os.path.getsize(path),
           "libc": os.confstr("CS_GNU_LIBC_VERSION")}
    with open("/proc/mounts") as f:
        mounts = [l.split() for l in f]
    d = os.path.dirname(os.path.realpath(path))
    best = max((m for m in mounts if d == m[1] or d.startswith(m[1].rstrip("/") + "/")), key=lambda m: len(m[1]))
    out["mount"] = " ".join(best[:4])
    ra = {}
    for dev in sorted(os.listdir("/sys/block")) if os.path.isdir("/sys/block") else []:
        try:
            with open(f"/sys/block/{dev}/queue/read_ahead_kb") as f:
                ra[dev] = int(f.read())
        except OSError as e:
            ra[dev] = str(e)
    out["read_ahead_kb"] = ra
    return out


def prepare_tmp():
    """The /tmp arm's start: copy, fsync, whole-file DONTNEED (as the R2 handler's tmp + dontneed)."""
    shutil.copyfile(PKG_DB, TMP_DB)
    fd = os.open(TMP_DB, os.O_RDWR)
    try:
        os.fsync(fd)
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


def controls(fd, regions, reps=4):
    """Is read_bytes a usable miss signal here? first read > 0, immediate re-read == 0."""
    rows = []
    for _ in range(reps):
        off = regions.take()
        rows.append({"slot_off": off, "first": probe(fd, off), "second": probe(fd, off)})
    return {"rows": rows, "usable": all(r["first"] > 0 and r["second"] == 0 for r in rows)}


def probe_offsets(storage, start, k):
    """Offsets to probe after a hint at start of k pages: every page (tmp) or one per block (package)."""
    lo, hi = start - BEFORE_PAGES * PAGE, start + (k + AFTER_PAGES) * PAGE
    if storage == "tmp":
        return list(range(lo, hi, PAGE))
    end = start + k * PAGE   # a block the range overlaps is probed at its first hinted page
    return [max(b * BLOCK, start) if b * BLOCK < end and (b + 1) * BLOCK > start else b * BLOCK
            for b in range(lo // BLOCK, (hi - 1) // BLOCK + 1)]


def trials(storage, path, deliver, regions):
    fd = os.open(path, os.O_RDONLY)
    size = os.fstat(fd).st_size
    addr = _libc.mmap(None, size, 1, 1, fd, 0)   # PROT_READ, MAP_SHARED: the handler's PageMap
    if addr in (None, ctypes.c_void_p(-1).value):
        os.close(fd)
        raise OSError(ctypes.get_errno(), "mmap failed")
    u64 = ctypes.c_uint64
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)   # probes read only their own page
        out = {"controls": controls(fd, regions), "trials": []}
        for rep in range(REPS):
            for k in KS:
                for where, shift in STARTS.items():
                    base = regions.take()
                    start = base + shift
                    row = {"k": k, "start": where, "rep": rep, "start_offset": start, "accepted": None,
                           "read_bytes_in_call": None}
                    if k:
                        first, last = u64(0), u64(0)   # filled by the C loop; never read into the result
                        rb0 = read_bytes()
                        row["accepted"] = deliver(ctypes.c_void_p(addr), (u64 * 1)(start), (u64 * 1)(k * PAGE), 1,
                                                  ctypes.byref(first), ctypes.byref(last))
                        row["read_bytes_in_call"] = read_bytes() - rb0
                        time.sleep(SETTLE_S)
                    row["probes"] = [[(o - start) // PAGE, probe(fd, o)] for o in probe_offsets(storage, start, k)]
                    os.posix_fadvise(fd, base, SLOT, os.POSIX_FADV_DONTNEED)
                    out["trials"].append(row)
        out["slots_left"] = len(regions.free)
        return out
    finally:
        _libc.munmap(ctypes.c_void_p(addr), size)
        os.close(fd)


def manifest():
    try:
        with open(os.path.join(TASK_ROOT, "MANIFEST.txt"), "rb") as f:
            raw = f.read()
    except OSError:
        return None
    head = [l.split()[1] for l in raw.decode().splitlines() if l.startswith("git_head")]
    return {"sha256": hashlib.sha256(raw).hexdigest(), "git_head": head[0] if head else None}


def handler(event, context):
    INVOCATIONS[0] += 1
    storage = os.environ.get("HINTCAP_STORAGE")
    out = {"schema": 1, "storage": storage, "invocation": INVOCATIONS[0], "fresh_environment": INVOCATIONS[0] == 1,
           "mem_mb": int(context.memory_limit_in_mb) if context else None,
           "function": context.function_name if context else None,
           "page": PAGE, "block": BLOCK, "ks": list(KS), "starts": STARTS, "reps": REPS,
           "probe_span_pages": [BEFORE_PAGES, AFTER_PAGES], "manifest": manifest(), "error": None}
    try:
        if storage not in ("package", "tmp"):
            raise ValueError(f"HINTCAP_STORAGE must be package or tmp, not {storage!r}")
        lib = ctypes.CDLL(os.path.join(TASK_ROOT, "libr2deliver.so"))
        deliver = lib.r2_deliver_willneed_ranges
        p = ctypes.POINTER(ctypes.c_uint64)
        deliver.argtypes = [ctypes.c_void_p, p, p, ctypes.c_int, p, p]
        deliver.restype = ctypes.c_int
        path = PKG_DB
        if storage == "tmp":
            prepare_tmp()
            path = TMP_DB
        out["environment"] = environment(path)
        out.update(trials(storage, path, deliver, Regions(os.path.getsize(path), seed=7 if storage == "tmp" else 3)))
    except Exception as e:  # returned, so the record says why it is not valid
        out["error"] = f"{type(e).__name__}: {e}"
    finally:
        if storage == "tmp" and os.path.exists(TMP_DB):
            os.remove(TMP_DB)
    return out
