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

R3 dispatch plans (dispatch "plan"). The point adds two keys and is measured by
_measure_plan; points without them keep the path above unchanged.
  plan  {fg, fg_hint, bg, bg_hint, bg_start, bg_lead_us, chunk_pages}, R3's five-field plan:
          fg, bg       a plan label other than baseline, "Dump-Skel" (Dump minus Skel), or null
          fg_hint, bg_hint   perpage (one MADV_WILLNEED per page) | chunked (adjacent pages as
                       one range, cut to at most chunk_pages pages); null with a null set
          bg_start     request: a helper thread, created during init, is woken at t0 (overlap;
                       bg_lead_us must be 0) | init: the helper starts during init and init
                       waits bg_lead_us after its first hint, so the lead is at least L plus
                       whatever the platform adds before the request; null without bg
          chunk_pages  pages per chunked hint; a parameter because how many pages one hint
                       delivers on Lambda is not measured yet
  m     run the first m queries of the trace in this one invocation (R2a's M axis)
  label a free arm name for plan points (not checked against the bundle's labels).
Init also times three laps, each in microseconds and None if init was refused before finishing it.
bundle_read_us is the open and read of bundle.json plus its sha256. bundle_parse_us is json.loads
of the bundle plus parse_point. hint_build_us is, for a plan point, each set's offsets (computed
once), their bounds and integer checks and both Hints objects; for a legacy point, the label's
offsets, their bounds check and offset_array, which only legacy delivery reads. The first_query
lookup, the /proc/self/io reads, MANIFEST hashing, prepare_db, the SQLite handle and the queries
slice fall outside all three laps. hint_build_us is c_init (cost-model spec section 5), descriptive only.
t0 is the request start, before the helper is woken and before fg's first hint. The fg
hints, then the m queries, run on the request thread; t_end_us[i] is query i's end minus
t0, so cum_us = t_end_us[m-1] includes fg delivery and everything between queries. Query
oracles are checked after the last query, outside the timed window, and waiting for the
helper to finish is outside it too. Valid only if every query answers its oracle, every fg
and bg hint call was accepted, the helper finished without error, and (lead_valid) for bg_start request the helper was
woken after t0 and before fg's first hint (or, without fg, before the first query), or for
bg_start init its first hint went out at least bg_lead_us before t0. The helper's start and
end are its first and last hint, timed in C (deliver.c), not the Python thread around them.
"""
import collections
import ctypes
import hashlib
import json
import operator
import os
import shutil
import threading
import time

import oracle
import residency
import sqlite_bridge

PRAGMAS = {"harness": {"cache_size": 0, "mmap_size": "file_size"},
           "sqlite_default": {"cache_size": None, "mmap_size": 0}}
DISPATCHES = ("perpage_madvise",)
PLAN_DISPATCH = "plan"
PLAN_KEYS = {"fg", "fg_hint", "bg", "bg_hint", "bg_start", "bg_lead_us", "chunk_pages"}
HINTS = ("perpage", "chunked")
BG_STARTS = ("request", "init")
STORAGES = {"package": ("none",), "tmp": ("none", "dontneed")}
TASK_ROOT = os.environ.get("LAMBDA_TASK_ROOT", os.path.dirname(os.path.abspath(__file__)))
TMP_DIR = os.environ.get("R2_TMP_DIR", "/tmp")
_deliver = ctypes.CDLL(os.path.join(TASK_ROOT, "libr2deliver.so")).r2_deliver_willneed
_deliver.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint64), ctypes.c_int]
_deliver.restype = ctypes.c_int
_U64P = ctypes.POINTER(ctypes.c_uint64)
_deliver_timed = ctypes.CDLL(os.path.join(TASK_ROOT, "libr2deliver.so")).r2_deliver_willneed_timed
_deliver_timed.argtypes = [ctypes.c_void_p, _U64P, ctypes.c_int, _U64P, _U64P]
_deliver_timed.restype = ctypes.c_int
_deliver_ranges = ctypes.CDLL(os.path.join(TASK_ROOT, "libr2deliver.so")).r2_deliver_willneed_ranges
_deliver_ranges.argtypes = [ctypes.c_void_p, _U64P, _U64P, ctypes.c_int, _U64P, _U64P]
_deliver_ranges.restype = ctypes.c_int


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


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def parse_plan(p, bundle):
    """Checks the plan and m of a plan point. Raises ValueError."""
    pl = p["plan"]
    if not isinstance(pl, dict) or set(pl) != PLAN_KEYS:
        raise ValueError(f"plan keys must be {sorted(PLAN_KEYS)}")
    sets = [label for label in bundle["labels"] if label != "baseline"] + ["Dump-Skel"]
    for side in ("fg", "bg"):
        if (pl[side] is None) != (pl[side + "_hint"] is None):
            raise ValueError(f"{side} and {side}_hint must both be set or both null")
        if pl[side] is not None and (pl[side] not in sets or pl[side + "_hint"] not in HINTS):
            raise ValueError(f"{side} {pl[side]!r} / {side}_hint {pl[side + '_hint']!r} unsupported")
    if pl["bg"] is None:
        if pl["bg_start"] is not None or not _is_int(pl["bg_lead_us"]) or pl["bg_lead_us"] != 0:
            raise ValueError("bg_start must be null and bg_lead_us the integer 0 without bg")
    elif pl["bg_start"] not in BG_STARTS or not _is_int(pl["bg_lead_us"]) or pl["bg_lead_us"] < 0:
        raise ValueError("bg_start must be request or init and bg_lead_us an integer >= 0")
    elif pl["bg_start"] == "request" and pl["bg_lead_us"] != 0:
        raise ValueError("bg_start request has no lead: bg_lead_us must be 0")
    if not _is_int(pl["chunk_pages"]) or pl["chunk_pages"] < 1:
        raise ValueError("chunk_pages must be an integer >= 1")
    queries = bundle.get("queries", {}).get(p["workload"], {}).get(str(p["seed"]), [])
    if not _is_int(p["m"]) or not 1 <= p["m"] <= len(queries):
        raise ValueError(f"m must be an integer from 1 to {len(queries)} (the bundle's queries)")


def parse_point(raw, bundle):
    """The point from R2_POINT, checked against the bundle. Raises ValueError."""
    p = json.loads(raw)
    want = {"point_id", "workload", "seed", "label", "pragmas", "dispatch", "storage", "tmp_cold"}
    plan_point = isinstance(p, dict) and p.get("dispatch") == PLAN_DISPATCH
    if plan_point:
        want = want | {"plan", "m"}
    if set(p) != want:
        raise ValueError(f"R2_POINT keys {sorted(p)} != {sorted(want)}")
    if not isinstance(p["point_id"], str) or not p["point_id"]:
        raise ValueError("point_id must be a non-empty string")
    if p["workload"] not in bundle["first_query"] or str(p["seed"]) not in bundle["first_query"][p["workload"]]:
        raise ValueError(f"no first query for {p['workload']}/{p['seed']}")
    if plan_point:
        if not isinstance(p["label"], str) or not p["label"]:
            raise ValueError("label must be a non-empty arm name")
        parse_plan(p, bundle)
    elif p["label"] not in bundle["labels"]:
        raise ValueError(f"label {p['label']!r} not in {bundle['labels']}")
    if p["pragmas"] not in PRAGMAS or p["dispatch"] not in DISPATCHES + (PLAN_DISPATCH,):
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


def plan_offsets(bundle, w, s, name):
    """Offsets of a plan set: a bundle label, or Dump-Skel (Dump's pages that Skel lacks)."""
    plans = bundle["plans"][w][s]
    if name == "Dump-Skel":
        skel = set(plans["Skel"]["offsets"])
        return [o for o in plans["Dump"]["offsets"] if o not in skel]
    return plans[name]["offsets"]


class Hints:
    """One set's MADV_WILLNEED calls, built during init. perpage: one call per page, in the
    plan's order. chunked: adjacent pages merged into ranges of at most chunk_pages pages.
    deliver() records, in C, the clock just before the first hint and just after the last."""

    def __init__(self, offsets, form, chunk_pages):
        self.pages, self.form = len(offsets), form
        if form == "perpage":
            self.calls = len(offsets)
            self._offsets = (ctypes.c_uint64 * len(offsets))(*offsets)
            return
        starts, lengths = [], []
        for o in sorted(set(offsets)):
            if starts and o == starts[-1] + lengths[-1] and lengths[-1] < chunk_pages * 4096:
                lengths[-1] += 4096
            else:
                starts.append(o)
                lengths.append(4096)
        self.calls = len(starts)
        self._starts = (ctypes.c_uint64 * len(starts))(*starts)
        self._lengths = (ctypes.c_uint64 * len(lengths))(*lengths)

    def deliver(self, addr, first, last):
        """Number of hint calls the kernel accepted; first and last are ctypes.c_uint64 that receive
        the monotonic ns before the first hint and after the last."""
        if self.form == "perpage":
            return _deliver_timed(addr, self._offsets, self.calls, ctypes.byref(first), ctypes.byref(last))
        return _deliver_ranges(addr, self._starts, self._lengths, self.calls, ctypes.byref(first), ctypes.byref(last))


class Helper:
    """The thread that sends the bg hints. Created during init with its own mapping; it waits
    on an event, and the ctypes call releases the GIL while the hints go out. wake_ns is when
    it was woken; start_ns and end_ns are its first and last hint, taken in C."""

    def __init__(self, db_path, hints):
        self.hints, self.accepted, self.error = hints, None, None
        self.wake_ns = None
        self.first, self.last = ctypes.c_uint64(0), ctypes.c_uint64(0)
        self.pm = residency.PageMap(db_path)
        self.go = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        self.go.wait()
        try:
            self.accepted = self.hints.deliver(self.pm.addr, self.first, self.last)
        except Exception as e:  # reported, and the point is not valid
            self.error = f"{type(e).__name__}: {e}"

    @property
    def start_ns(self):
        return self.first.value or None

    @property
    def end_ns(self):
        return self.last.value or None

    def wake(self):
        if self.wake_ns is None:   # the first wake counts; a later one cannot hide an early one
            self.wake_ns = time.monotonic_ns()
        self.go.set()

    def finish(self):
        self.thread.join()
        self.pm.close()


def _lap(t):
    """(microseconds since t, now): consecutive laps share their boundary clock reading."""
    now = time.monotonic_ns()
    return (now - t) / 1000.0, now


class Env:
    """Everything initialization prepares. error is set instead of raising, so the
    handler can return a complete failure record."""

    def __init__(self):
        self.invocations = 0
        self.error = None
        self.point = None
        self.bundle_read_us = self.bundle_parse_us = self.hint_build_us = None
        t0 = time.monotonic_ns()
        rb0 = _read_bytes()
        lap = time.monotonic_ns()
        try:
            with open(os.path.join(TASK_ROOT, "bundle.json"), "rb") as f:
                raw = f.read()
            self.bundle_sha256 = hashlib.sha256(raw).hexdigest()
            self.bundle_read_us, lap = _lap(lap)
            bundle = json.loads(raw)
            self.point = parse_point(os.environ["R2_POINT"], bundle)
            self.bundle_parse_us, lap = _lap(lap)
            w, s, label = self.point["workload"], str(self.point["seed"]), self.point["label"]
            self.first_query = bundle["first_query"][w][s]
            lap = time.monotonic_ns()
            plan = self.point.get("plan")
            if plan is None:
                self.offsets = [] if label == "baseline" else bundle["plans"][w][s][label]["offsets"]
                sets = {"legacy": self.offsets}
            else:      # each set's offsets once, shared by the bounds check and its Hints
                sets = {side: plan_offsets(bundle, w, s, plan[side]) for side in ("fg", "bg") if plan[side]}
            size = bundle["db"]["size"]
            if any(o % 4096 or not 0 <= o < size for offsets in sets.values() for o in offsets):
                raise ValueError("plan offset not a 4 KB page inside the database")
            if plan is None:
                self.offset_array = (ctypes.c_uint64 * len(self.offsets))(*self.offsets)
            else:      # offsets must be integers; a chunked Hints merges pages and would not notice a float
                for offsets in sets.values():
                    collections.deque(map(operator.index, offsets), maxlen=0)
                hint = lambda side: Hints(sets[side], plan[side + "_hint"], plan["chunk_pages"]) if side in sets else None
                self.fg_hints, self.bg_hints = hint("fg"), hint("bg")
            self.hint_build_us, _ = _lap(lap)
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
            if plan is not None:
                self._init_plan(bundle, plan, w, s)
        except Exception as e:  # recorded, returned by every invocation of this environment
            self.error = f"{type(e).__name__}: {e}"
        self.init_us = (time.monotonic_ns() - t0) / 1000.0
        self.init_read_bytes = None if rb0 is None else _read_bytes() - rb0

    def _init_plan(self, bundle, plan, w, s):
        """The queries and the helper of a plan point. With bg_start init the helper
        starts here, after the handle is open, and init returns bg_lead_us after its first hint
        (the time C took just before that hint), not after the thread was woken."""
        self.queries = bundle["queries"][w][s][:self.point["m"]]
        self.helper = Helper(self.db_path, self.bg_hints) if self.bg_hints else None
        if self.helper and plan["bg_start"] == "init":
            self.helper.wake()
            while self.helper.first.value == 0:
                if not self.helper.thread.is_alive():
                    raise RuntimeError(f"helper sent no hint: {self.helper.error}")
                time.sleep(10e-6)
            until = self.helper.first.value + plan["bg_lead_us"] * 1000
            while (left := until - time.monotonic_ns()) > 0:
                time.sleep(left / 1e9)


ENV = Env()


def lambda_handler(event, context):
    t_handler = time.monotonic_ns()
    ENV.invocations += 1
    rec = {"point_id_requested": event.get("point_id"), "point": ENV.point,
           "invocation": ENV.invocations, "init_us": ENV.init_us,
           "bundle_read_us": ENV.bundle_read_us, "bundle_parse_us": ENV.bundle_parse_us,
           "hint_build_us": ENV.hint_build_us,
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
        rec.update(_measure_plan() if ENV.point["dispatch"] == PLAN_DISPATCH else _measure())
    rec["fresh_environment"] = ENV.invocations == 1
    point = ENV.point or {}
    cold_dropped = point.get("tmp_cold") == "dontneed"
    rec["tmp_cold_verified"] = (bool(ENV.tmp_cold_probe) if cold_dropped and ENV.error is None else None)
    rec["measured_valid"] = bool(rec["error"] is None and rec["fresh_environment"]
                                 and rec.get("oracle_passed") and rec.get("delivery_valid")
                                 and (rec["tmp_cold_verified"] or not cold_dropped))
    if rec.get("lead_valid") is False:   # plan points only; the path above has no lead
        rec["measured_valid"] = False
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


def _measure_plan():
    """A plan point's request: t0, wake the helper (bg_start request), fg hints, m queries."""
    plan, helper, fg = ENV.point["plan"], ENV.helper, ENV.fg_hints
    out = {"meminfo_before": _meminfo(), "m": ENV.point["m"]}
    pm = residency.PageMap(ENV.db_path)
    ENV.db.cache_hit_miss(reset=True)
    fg_first, fg_last = ctypes.c_uint64(0), ctypes.c_uint64(0)
    t_end, step_us, answers, sqlite_error = [], [], [], None
    try:
        rb0 = _read_bytes()
        t0 = time.monotonic_ns()
        if helper and plan["bg_start"] == "request":
            helper.wake()
        fg_accepted = fg.deliver(pm.addr, fg_first, fg_last) if fg else 0
        t_fg = time.monotonic_ns()
        for q in ENV.queries:
            try:
                hit, payload, us = ENV.db.query(q["key"])
            except sqlite_bridge.SqliteError as e:
                sqlite_error = f"query {len(t_end) + 1}: {e}"
                break
            t_end.append(time.monotonic_ns())
            step_us.append(us)
            answers.append((hit, payload))
        rb1 = _read_bytes()
    finally:
        pm.close()
    if helper:
        helper.finish()
    rel = lambda ns: (ns - t0) / 1000.0
    out["sqlite_cache_hit"], out["sqlite_cache_miss"] = ENV.db.cache_hit_miss(reset=True)
    out["request_read_bytes"] = None if rb0 is None else rb1 - rb0
    out["t_end_us"] = [rel(t) for t in t_end]
    out["query_step_us"] = step_us
    out["cum_us"] = out["t_end_us"][-1] if len(t_end) == len(ENV.queries) else None
    out["fg_deliver_us"] = rel(t_fg)
    out["sqlite_error"] = sqlite_error
    failed = [i for i, (q, a) in enumerate(zip(ENV.queries, answers), 1)
              if oracle.digest_payload(*a) != (q["expected_hit"], q["expected_digest"])]
    out["oracle_failed"] = failed
    out["oracle_passed"] = sqlite_error is None and len(answers) == len(ENV.queries) and not failed
    out["fg_calls"], out["fg_pages"] = (fg.calls, fg.pages) if fg else (0, 0)
    out["fg_accepted"] = fg_accepted
    if fg:
        out["fg_first_us"], out["fg_last_us"] = rel(fg_first.value), rel(fg_last.value)
    fg_ok = fg_accepted == out["fg_calls"]
    bg_ok, lead_ok = True, True
    if helper:
        bg = ENV.bg_hints
        out.update(bg_calls=bg.calls, bg_pages=bg.pages, bg_accepted=helper.accepted, helper_error=helper.error,
                   helper_wake_us=rel(helper.wake_ns),
                   helper_start_us=rel(helper.start_ns) if helper.start_ns else None,
                   helper_end_us=rel(helper.end_ns) if helper.end_ns else None)
        bg_ok = helper.error is None and helper.accepted == bg.calls
        if plan["bg_start"] == "init":
            out["lead_actual_us"] = -out["helper_start_us"] if helper.start_ns else None
            lead_ok = out["lead_actual_us"] is not None and out["lead_actual_us"] >= plan["bg_lead_us"]
        else:   # woken inside the request, after t0 and before fg's first hint (or the first query)
            before = out["fg_first_us"] if fg else out["fg_deliver_us"]
            lead_ok = 0 <= out["helper_wake_us"] <= before
    out["delivery_valid"] = fg_ok and bg_ok
    out["lead_valid"] = lead_ok
    out["meminfo_after"] = _meminfo()
    return out
