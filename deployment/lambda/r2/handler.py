"""R2 handler: end-to-end cost of each prefetch strategy in a fresh Lambda environment.

One measurement point is one execution environment. The driver writes the point
into the function's R2_POINT environment variable, which makes Lambda start a
new environment, then invokes once with that point's id. The handler measures
only that environment's first invocation.

What the first request meets depends on storage:
  package          the squashfs file in a fresh environment, read by nothing but the
                   handle's own open: the state a function that opens its handle
                   during initialization meets on a cold start.
  tmp + dontneed   a /tmp copy, fsync'd and dropped with POSIX_FADV_DONTNEED before the
                   open. The point is valid only if a probe of a page no plan or
                   query reads shows a device read afterwards (tmp_cold_verified).
  tmp + none       a /tmp copy as the copy left it in the page cache (copy-warm). It
                   is not a cold state, and nothing here claims it is.

R2_POINT (JSON):
  point_id   unique per measurement, echoed by the request
  workload   A | B | C
  seed       1..10
  label      baseline | Skel | Skel+10 | Dump-N | Dump  (Table 2 labels)
  pragmas    harness (cache_size=0, mmap_size=file size) | sqlite_default (mmap_size=0)
  dispatch   perpage_madvise
  storage    package (the read-only squashfs /var/task) | tmp (a copy in /tmp)
  tmp_cold   none | dontneed   (tmp only: what happens to the copy's pages before open)

The timed boundary matches deployment/openwhisk/PROTOCOL.md: deliver_us is the
per-page MADV_WILLNEED loop, run in C (deliver.c) as on the workstation, first_query_us is sqlite3_step alone, and
e2e_warm_us is their sum. Initialization, including opening the handle, is
outside both; the platform's Init Duration is taken from the REPORT line by the
driver.
"""
import ctypes
import hashlib
import json
import os
import shutil
import time

import oracle
import residency
import sqlite_bridge

PRAGMAS = {"harness": {"cache_size": 0, "mmap_size": "file_size"},
           "sqlite_default": {"cache_size": None, "mmap_size": 0}}
DISPATCHES = ("perpage_madvise",)
STORAGES = {"package": ("none",), "tmp": ("none", "dontneed")}
TASK_ROOT = os.environ.get("LAMBDA_TASK_ROOT", os.path.dirname(os.path.abspath(__file__)))
TMP_DIR = os.environ.get("R2_TMP_DIR", "/tmp")
_deliver = ctypes.CDLL(os.path.join(TASK_ROOT, "libr2deliver.so")).r2_deliver_willneed
_deliver.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint64), ctypes.c_int]
_deliver.restype = ctypes.c_int


def _read_bytes():
    with open("/proc/self/io") as f:
        for line in f:
            if line.startswith("read_bytes:"):
                return int(line.split()[1])
    return None


def _meminfo():
    with open("/proc/meminfo") as f:
        return {l.split(":")[0] + "_kb": int(l.split()[1]) for l in f
                if l.split(":")[0] in ("MemTotal", "MemAvailable", "Cached")}


def pragma_value(db, name):
    """Read a pragma back from the open handle: the library on Lambda is another
    build, so its default cache_size and its mmap_size ceiling are observed, not assumed."""
    lib = sqlite_bridge._lib
    lib.sqlite3_column_int64.restype = sqlite_bridge.ctypes.c_int64
    lib.sqlite3_column_int64.argtypes = [sqlite_bridge.ctypes.c_void_p, sqlite_bridge.ctypes.c_int]
    st = sqlite_bridge.ctypes.c_void_p()
    sql = f"PRAGMA {name};".encode()
    if lib.sqlite3_prepare_v2(db._db, sql, len(sql), sqlite_bridge.ctypes.byref(st), None) != 0:
        raise ValueError(f"cannot read PRAGMA {name}")
    try:
        if lib.sqlite3_step(st) != sqlite_bridge.SQLITE_ROW:
            raise ValueError(f"PRAGMA {name} returned no row")
        return lib.sqlite3_column_int64(st, 0)
    finally:
        lib.sqlite3_finalize(st)


def parse_point(raw, bundle):
    """The point from R2_POINT, checked against the bundle. Raises ValueError."""
    p = json.loads(raw)
    want = {"point_id", "workload", "seed", "label", "pragmas", "dispatch", "storage", "tmp_cold"}
    if set(p) != want:
        raise ValueError(f"R2_POINT keys {sorted(p)} != {sorted(want)}")
    if not isinstance(p["point_id"], str) or not p["point_id"]:
        raise ValueError("point_id must be a non-empty string")
    if p["workload"] not in bundle["first_query"] or str(p["seed"]) not in bundle["first_query"][p["workload"]]:
        raise ValueError(f"no first query for {p['workload']}/{p['seed']}")
    if p["label"] not in bundle["labels"]:
        raise ValueError(f"label {p['label']!r} not in {bundle['labels']}")
    if p["pragmas"] not in PRAGMAS or p["dispatch"] not in DISPATCHES:
        raise ValueError(f"pragmas {p['pragmas']!r} or dispatch {p['dispatch']!r} unsupported")
    if p["tmp_cold"] not in STORAGES.get(p["storage"], ()):
        raise ValueError(f"storage {p['storage']!r} with tmp_cold {p['tmp_cold']!r} unsupported")
    return p


def probe_read_bytes(path, offset):
    """read_bytes charged to one 4 KB pread at offset, readahead off: > 0 means it was not cached."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)
        rb = _read_bytes()
        os.pread(fd, 4096, offset)
        return None if rb is None else _read_bytes() - rb
    finally:
        os.close(fd)


def prepare_db(point, sentinel):
    """(path of the database this environment queries, sentinel probe or None)."""
    src = os.path.join(TASK_ROOT, "test.db")
    if point["storage"] == "package":
        return src, None
    dst = os.path.join(TMP_DIR, "r2.db")
    shutil.copyfile(src, dst)
    fd = os.open(dst, os.O_RDWR)
    try:
        os.fsync(fd)
        if point["tmp_cold"] == "dontneed":
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)
    return dst, probe_read_bytes(dst, sentinel)


class Env:
    """Everything initialization prepares. error is set instead of raising, so the
    handler can return a complete failure record."""

    def __init__(self):
        self.invocations = 0
        self.error = None
        self.point = None
        t0 = time.monotonic_ns()
        rb0 = _read_bytes()
        try:
            with open(os.path.join(TASK_ROOT, "bundle.json"), "rb") as f:
                raw = f.read()
            self.bundle_sha256 = hashlib.sha256(raw).hexdigest()
            bundle = json.loads(raw)
            self.point = parse_point(os.environ["R2_POINT"], bundle)
            w, s, label = self.point["workload"], str(self.point["seed"]), self.point["label"]
            self.first_query = bundle["first_query"][w][s]
            self.offsets = [] if label == "baseline" else bundle["plans"][w][s][label]["offsets"]
            size = bundle["db"]["size"]
            if any(o % 4096 or not 0 <= o < size for o in self.offsets):
                raise ValueError("plan offset not a 4 KB page inside the database")
            self.offset_array = (ctypes.c_uint64 * len(self.offsets))(*self.offsets)
            with open(os.path.join(TASK_ROOT, "MANIFEST.txt"), "rb") as f:
                self.manifest_sha256 = hashlib.sha256(f.read()).hexdigest()
            self.db_path, self.tmp_cold_probe = prepare_db(self.point, bundle["cold_sentinel_offset"])
            if os.path.getsize(self.db_path) != size:
                raise ValueError("database size differs from the bundle")
            prag = PRAGMAS[self.point["pragmas"]]
            mmap_size = size if prag["mmap_size"] == "file_size" else prag["mmap_size"]
            rb1 = _read_bytes()
            self.db = sqlite_bridge.WarmDb(self.db_path, cache_size=prag["cache_size"], mmap_size=mmap_size)
            self.open_read_bytes = None if rb1 is None else _read_bytes() - rb1
            self.pragma_readback = {n: pragma_value(self.db, n) for n in ("cache_size", "mmap_size")}
        except Exception as e:  # recorded, returned by every invocation of this environment
            self.error = f"{type(e).__name__}: {e}"
        self.init_us = (time.monotonic_ns() - t0) / 1000.0
        self.init_read_bytes = None if rb0 is None else _read_bytes() - rb0


ENV = Env()


def lambda_handler(event, context):
    t_handler = time.monotonic_ns()
    ENV.invocations += 1
    rec = {"point_id_requested": event.get("point_id"), "point": ENV.point,
           "invocation": ENV.invocations, "init_us": ENV.init_us,
           "init_read_bytes": ENV.init_read_bytes, "error": ENV.error,
           "mem_mb": int(context.memory_limit_in_mb) if context else None,
           "log_stream": context.log_stream_name if context else None,
           "sqlite_version": sqlite_bridge.libversion(), "kernel": os.uname().release}
    if ENV.error is None:
        rec.update({"bundle_sha256": ENV.bundle_sha256, "manifest_sha256": ENV.manifest_sha256,
                    "open_read_bytes": ENV.open_read_bytes, "pragma_readback": ENV.pragma_readback,
                    "tmp_cold_probe_read_bytes": ENV.tmp_cold_probe})
        if event.get("point_id") != ENV.point["point_id"]:
            rec["error"] = "request point_id does not match this environment's R2_POINT"
        elif event.get("bundle_sha256") != ENV.bundle_sha256:
            rec["error"] = "request bundle_sha256 does not match the packaged bundle"
    if rec["error"] is None:
        rec.update(_measure())
    rec["fresh_environment"] = ENV.invocations == 1
    point = ENV.point or {}
    cold_dropped = point.get("tmp_cold") == "dontneed"
    rec["tmp_cold_verified"] = (bool(ENV.tmp_cold_probe) if cold_dropped and ENV.error is None else None)
    rec["measured_valid"] = bool(rec["error"] is None and rec["fresh_environment"]
                                 and rec.get("oracle_passed") and rec.get("delivery_valid")
                                 and (rec["tmp_cold_verified"] or not cold_dropped))
    rec["handler_total_us"] = (time.monotonic_ns() - t_handler) / 1000.0
    print("R2 " + json.dumps(rec))
    return rec


def _measure():
    out = {"meminfo_before": _meminfo()}
    pm = residency.PageMap(ENV.db_path)
    try:
        rb0 = _read_bytes()
        t0 = time.monotonic_ns()
        delivered = _deliver(pm.addr, ENV.offset_array, len(ENV.offsets))
        out["deliver_us"] = (time.monotonic_ns() - t0) / 1000.0
        rb1 = _read_bytes()
    finally:
        pm.close()
    out["delivered_page_count"] = delivered
    out["selected_page_count"] = len(ENV.offsets)
    out["delivery_valid"] = delivered == len(ENV.offsets)
    out["deliver_read_bytes"] = None if rb0 is None else rb1 - rb0

    fq = ENV.first_query
    ENV.db.cache_hit_miss(reset=True)
    rb2 = _read_bytes()
    try:
        hit, payload, q_us = ENV.db.query(fq["key"])
        sqlite_error = None
    except sqlite_bridge.SqliteError as e:
        hit, payload, q_us, sqlite_error = 0, None, None, str(e)
    rb3 = _read_bytes()
    out["sqlite_cache_hit"], out["sqlite_cache_miss"] = ENV.db.cache_hit_miss(reset=True)
    out["query_read_bytes"] = None if rb2 is None else rb3 - rb2
    out["first_query_us"] = q_us
    out["sqlite_error"] = sqlite_error
    hit, digest = oracle.digest_payload(hit, payload)
    out["oracle_passed"] = (sqlite_error is None and hit == fq["expected_hit"]
                            and digest == fq["expected_digest"])
    out["e2e_warm_us"] = None if q_us is None else out["deliver_us"] + q_us
    out["meminfo_after"] = _meminfo()
    return out
