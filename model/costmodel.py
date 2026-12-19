"""Predictive cost model for cold-start prefetch (notes/costmodel-spec.md, review item #4).

Data shapes:
  path         pages one rowid lookup reads: page 1 (header), then root-to-leaf from page 2
  plan         the pages a strategy hints, as frozen in a unified_v7 hotset file
  Event        one cold read on the request path: (kind, unit); kind is hdr4, hdr1, page or block
  RULES        what one cold read makes resident
  STORAGES     storage type -> its rule, what init leaves resident, whether its hints fill inside the call
  Calibration  medians keyed (quantity, storage, config, k) and c_fixed keyed (warmer mode, config)
  CONFIGS      CPU configuration -> whether the core is busy or asleep before the first query
  Prediction   dT as a point or as an interval, and why an interval end is None
  LambdaHint   what one hint call does on Lambda: the longest k measured to make its whole range
               resident, and where it was measured (window chunks are WARM_CHUNK_PAGES on both
               platforms, spec section 5)
  parameter    on Lambda, (name, key) with an interval instead of a value: L_miss per event kind
               (given by the caller), c_warm per calibration quantity, c_dispatch per k, c_fixed
               per warmer mode (each over LAMBDA_CONFIGS); dT is a sum of coefficient * parameter

Subcommands:
  r3        design-time report of prereg/design/r3_cumulative_model.py (spec section 8)
  r2        design-time report of prereg/design/r2_block_model.py (spec section 8)
  insample  spec model with calibration A against unified_v7, an in-sample diagnostic (section 4)

Usage: python3 -I model/costmodel.py {r3,r2,insample}
"""
import bisect
import csv
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Callable, Iterable, NamedTuple, Optional

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "pipeline/preparation/layout_rewriter/runs/test.db"
V7 = ROOT / "results/unified_v7"
CALIBRATION_A = ROOT / "results/2026-12-11-46e7a4a-235199cd/calibration.tsv"
PAGE = 4096
ITEMS_ROOT = 2
RA = 32
SEEDS = range(1, 11)


class Event(NamedTuple):
    kind: str
    unit: int


class Rule(NamedTuple):
    unit: Callable[[int], int]
    fill: Callable[[int, str], Iterable[int]]
    kind: Callable[[int, set], str]


def _page_kind(p, resident):
    if p != 1:
        return "page"
    return "hdr1" if 2 in resident else "hdr4"


def _page_rule(window):
    """An hdr1 event (page 1 cold, page 2 resident) brings in page 1 only, whatever window another
    cold read brings in (spec section 3; prereg/R4-costmodel-hdr1.md)."""
    return Rule(lambda p: p, lambda p, kind: (p,) if kind == "hdr1" else window(p), _page_kind)


def _block_kind(b, resident):
    return "block"


def _block_rule(shift):
    return Rule(lambda p: (p - 1) * PAGE >> shift, lambda b, kind: (b,), _block_kind)


RULES = {
    "page": _page_rule(lambda p: (p,)),
    "readaround": _page_rule(lambda p: range(max(1, p - RA // 2), p + RA // 2)),
    "head12": _page_rule(lambda p: range(1, 13) if p == 1 else (p,)),
    "block128k": _block_rule(17),
    "block1m": _block_rule(20),
}


class Storage(NamedTuple):
    rule: str
    init_pages: tuple
    sync_hints: bool


# squashfs (spec sections 2 and 3, assumptions of R2a): the handle's open during init has read
# page 1, so its block is resident before the first query; a hint decompresses each cold block of
# its range inside the call (U_sync) and fills that block, for hints of up to LambdaHint.full_up_to
# pages. It exists only on Lambda, so only predict_lambda costs it.
STORAGES = {"mmap": Storage("readaround", (), False),
            "pread": Storage("head12", (), False),
            "squashfs": Storage("block128k", (1,), True)}
STORAGE_RULE = {name: st.rule for name, st in STORAGES.items()}


def cold_reads(rule, resident, paths):
    """Cold read events of each query in turn, given the pages resident before the first."""
    unit, fill, kind = RULES[rule]
    resident, out = {unit(p) for p in resident}, []
    for pages in paths:
        events = []
        for p in pages:
            u = unit(p)
            if u in resident:
                continue
            events.append(Event(kind(u, resident), u))
            resident.update(fill(u, events[-1].kind))
        out.append(events)
    return out


def cold_counts(rule, resident, paths):
    return [len(q) for q in cold_reads(rule, resident, paths)]


def sync_hint_events(rule, pages, init_pages):
    """U_sync where hints fill inside the call: the cold units the plan's pages lie in (spec section 2)."""
    return cold_reads(rule, init_pages, [sorted(set(pages))])[0]


def varint(b, i):
    v = 0
    for k in range(9):
        c = b[i + k]
        if k == 8:
            return (v << 8) | c
        v = (v << 7) | (c & 0x7F)
        if c < 0x80:
            return v


class Tree:
    def __init__(self, f):
        self.f, self.nodes, self.paths = f, {}, {}

    def node(self, p):
        """(keys, children, rightmost) of an interior page, or None for a leaf."""
        if p not in self.nodes:
            self.f.seek((p - 1) * PAGE)
            d = self.f.read(PAGE)
            if d[0] == 0x0D:
                self.nodes[p] = None
            elif d[0] != 0x05:
                raise ValueError(f"page {p} is type {d[0]:#x}, not a table B-tree page")
            else:
                ptrs = [int.from_bytes(d[12 + 2 * c:14 + 2 * c], "big")
                        for c in range(int.from_bytes(d[3:5], "big"))]
                self.nodes[p] = ([varint(d, q + 4) for q in ptrs],
                                 [int.from_bytes(d[q:q + 4], "big") for q in ptrs],
                                 int.from_bytes(d[8:12], "big"))
        return self.nodes[p]

    def path(self, rowid):
        if rowid not in self.paths:
            pages, p = [1], ITEMS_ROOT
            while (n := self.node(p)) is not None:
                pages.append(p)
                i = bisect.bisect_left(n[0], rowid)
                p = n[1][i] if i < len(n[0]) else n[2]
            self.paths[rowid] = pages + [p]
        return self.paths[rowid]


def trace_paths(tree, w, s, limit=None):
    with open(ROOT / f"workloads/workload_{w.lower()}_{s}.txt") as f:
        lines = f if limit is None else [next(f) for _ in range(limit)]
        return [tree.path(int(l.split()[1])) for l in lines]


def hotset_file(w, s, stem):
    return V7 / f"seed{s:02d}/main/work/hotset_{w}_orig_{stem}.csv"


def plan_pages(w, s, stem):
    pages = []
    with open(hotset_file(w, s, stem)) as f:
        for r in csv.DictReader(f):
            p = int(r["page_number"])
            if int(r["file_offset"]) != (p - 1) * PAGE:
                raise ValueError(f"{f.name}: page {p} at offset {r['file_offset']}")
            pages.append(p)
    return pages


def v7_rows(s):
    """Timed (non-warmup) rows of one seed's main family, by (workload, strategy, arm)."""
    cells = {}
    with open(V7 / f"seed{s:02d}/main/raw.csv") as f:
        for r in csv.DictReader(f):
            if r["warmup"] == "0":
                cells.setdefault((r["workload"], r["strategy"], r["arm"]), []).append(r)
    return cells


class Calibration(NamedTuple):
    median: dict
    c_fixed: dict
    cap: int
    c_fixed_handler: Optional[dict] = None   # (warmer mode, config) -> us: the R2 handler's request path (amend 7)
    c_init: Optional[dict] = None            # (label, form, config) -> us: descriptive, never in dT (amend 7)


class NotCalibrated(ValueError):
    """A prediction needs a value outside what the calibration measured (spec section 2)."""


CONFIGS = {"u": "busy", "u_w100": "sleep", "u_w200": "sleep", "b100": "sleep", "b14": "sleep"}
L_MISS = {"page": "lmiss", "hdr4": "lmiss_hdr4", "hdr1": "lmiss_hdr1"}
C_WARM = {"page": "warm_page", "hdr4": "warm_hdr", "hdr1": "warm_hdr", "block": "warm_block"}
WARM_CHUNK_PAGES = 32
DELIVERY = ("perpage", "coalesce")
# harness arm -> (how the warmer delivers, pages per call, warmer mode whose c_fixed applies)
ARMS = {"async": ("hint", "perpage", "perpage"),
        "async_win": ("hint", "coalesce", "coalesce"),
        "async_bulk": ("hint", "bulk", "coalesce"),
        "pread": ("read", "perpage", "perpage")}
READ_STORAGE = "pread"
# The R3 final batch delivers only through hints (r3-overlap config/r3_dispatch.json). pread delivery
# is computed (spec section 2) but its section 3 rule is not checked for the warmer's ascending reads.
OUT_OF_SCOPE = {"pread": "pread delivery: not in the R3 final batch (hints only); rule not checked for sequential reads",
                "async_bulk": "async_bulk: not used by the paper or R3 (#3, 2026-12-12: per-page and window-chunked "
                              "only; run_experiment.py calls it the naive whole-range WILLNEED)"}


def read_ahead_pages(results_dir):
    """cap: the pages one hint makes resident at most, read_ahead_kb * 1024 / PAGE (R4-calib amendment 5)."""
    env = dict(l.split("=", 1) for l in (Path(results_dir) / "env.txt").read_text().splitlines() if "=" in l)
    return int(env["read_ahead_kb"]) * 1024 // PAGE


def load_calibration(*paths, c_init_from=None):
    """Medians of one or more calibration.tsv files; None where a cell has no median. L_hdr,1 is
    calibrated only for configurations busy up to the first query (spec section 3, from probe D);
    in the configurations that sleep first it is not calibrated yet (user decision 2026-12-11,
    pending the PI on configuration b), so those cells are None whatever the file holds."""
    median, c_fixed, c_fixed_handler, c_init = {}, {}, {}, {}
    caps = {read_ahead_pages(Path(path).parent) for path in paths}
    if len(caps) != 1:
        raise ValueError(f"calibrations disagree on read_ahead_kb: {caps}")
    for path in paths:
        section = "main"
        for line in Path(path).read_text().splitlines():
            f = line.split("\t")
            if line.startswith("#") or not line.strip():
                section = ("c_fixed" if line.startswith("# c_fixed per") else
                           "c_fixed_handler" if line.startswith("# c_fixed_handler per") else
                           "c_init" if line.startswith("# c_init per") else
                           "main" if line.startswith("# raw.csv") else "other")
            elif section == "main" and f[0] != "quantity":
                if f[0] == "cinit_handler" and c_init_from is not None and Path(path) != Path(c_init_from):
                    continue
                key = f[0], f[1], f[2], int(f[3])
                if key in median:
                    if f[6] in ("", "n/a"):      # a row with no valid sample defines no value
                        continue
                    raise ValueError(f"{path}: {key} is already calibrated by an earlier file")
                median[key] = float(f[6]) if f[6] not in ("", "n/a") else None
            elif section == "c_fixed" and f[0] != "mode":
                c_fixed[f[0], f[1]] = float(f[2])
            elif section == "c_fixed_handler" and f[0] != "mode":
                c_fixed_handler[f[0], f[1]] = float(f[2]) if f[2] not in ("", "n/a") else None
            elif section == "c_init" and f[0] != "label" and (c_init_from is None or Path(path) == Path(c_init_from)):
                if (f[0], f[1], f[2]) in c_init:
                    raise ValueError(f"{path}: c_init {f[:3]} is already given by an earlier file; name one with c_init_from")
                c_init[f[0], f[1], f[2]] = float(f[6]) if len(f) > 6 and f[6] not in ("", "n/a") else None
    for (q, storage, config, k) in list(median):
        if q == L_MISS["hdr1"] and CONFIGS[config] == "sleep":
            median[q, storage, config, k] = None
    return Calibration(median, c_fixed, caps.pop(), c_fixed_handler, c_init)


def hint_ranges(pages, form, chunk_pages):
    """(first page, pages covered) of each hint call, as warmer.c issues them: one page per call,
    runs of offset-adjacent pages cut at chunk_pages (coalesce), or one call per run (bulk)."""
    pages = sorted(set(pages))
    if form == "perpage":
        return [(p, 1) for p in pages]
    if form not in ("coalesce", "bulk"):
        raise ValueError(f"unknown hint form {form!r}")
    runs = []
    for p in pages:
        if runs and p == runs[-1][1] + 1:
            runs[-1][1] = p
        else:
            runs.append([p, p])
    step = None if form == "bulk" else chunk_pages
    return [(start, min(step or hi - lo + 1, hi - start + 1))
            for lo, hi in runs for start in range(lo, hi + 1, step or hi - lo + 1)]


def hint_calls(pages, form, chunk_pages):
    return [k for _, k in hint_ranges(pages, form, chunk_pages)]


def hinted_resident(ranges, cap):
    """A hint makes only the first min(k, cap) pages of its range resident (R4-calib amendment 5)."""
    return frozenset(p for start, k in ranges for p in range(start, start + min(k, cap)))


def c_dispatch(cal, k, storage, config, quantity="dispatch"):
    """Linear between calibrated k, never extrapolated (spec section 2). None when the storage and
    configuration have no c_dispatch cell at all. quantity: dispatch (posix_fadvise, the workstation's
    warmer) or dispatch_madv (madvise on a mapping, the Lambda handler; R4-calib amendment 6)."""
    ks = sorted(x for (q, st, c, x) in cal.median if q == quantity and st == storage and c == config)
    if not ks:
        return None
    if not ks[0] <= k <= ks[-1]:
        raise NotCalibrated(f"c_dispatch ({quantity}) for k = {k} is not calibrated on {storage} in configuration "
                            f"{config} (calibrated k: {ks})")
    hi = next(x for x in ks if x >= k)
    lo = max(x for x in ks if x <= k)
    a, b = (cal.median[quantity, storage, config, x] for x in (lo, hi))
    if a is None or b is None:
        return None
    return a if lo == hi else a + (b - a) * (k - lo) / (hi - lo)


def event_cost(cal, kind, storage, config):
    return cal.median.get((L_MISS[kind], storage, config, 1))


class Delivery(NamedTuple):
    cost: Optional[float]
    resident: frozenset
    calls: int
    u_sync: int


def deliver(cal, pages, arm, storage, config):
    """D(P) and the pages resident when the first query starts.

    Workstation storages only (predict_lambda costs squashfs). Hints: c_fixed + one c_dispatch(k)
    per call; the fill is asynchronous, so U_sync = 0 and a hint leaves the first min(k, cap) pages
    of its range resident. Synchronous reads (spec section 2):
    the warmer preads each listed page once, in list order; N counts those calls and each read that
    is a cold read event under the pread rule of section 3 is in U_sync and charged its L_miss. A
    read call is charged c_dispatch = the pread c_warm (first touch of a resident page), the time a
    read call holds the caller when it does not miss; this value is an interpretation, the
    calibration has no read-form c_dispatch. None when a needed cell is not calibrated."""
    method, form, warmer_mode = ARMS[arm]
    if STORAGES[storage].sync_hints:
        raise ValueError(f"{storage} has no workstation calibration: use predict_lambda")
    fixed = cal.c_fixed.get((warmer_mode, config))
    if method == "hint":
        ranges = hint_ranges(pages, form, WARM_CHUNK_PAGES)
        costs = [c_dispatch(cal, k, storage, config) for _, k in ranges]
        cost = None if fixed is None or None in costs else fixed + sum(costs)
        return Delivery(cost, hinted_resident(ranges, cal.cap), len(ranges), 0)
    order = list(dict.fromkeys(pages))
    rule = RULES[STORAGE_RULE[READ_STORAGE]]
    events = cold_reads(STORAGE_RULE[READ_STORAGE], [], [order])[0]
    resident = set(order)
    for e in events:
        resident.update(rule.fill(e.unit, e.kind))
    per_call = cal.median.get((C_WARM["page"], READ_STORAGE, config, 1))
    misses = [event_cost(cal, e.kind, READ_STORAGE, config) for e in events]
    cost = (None if fixed is None or per_call is None or None in misses
            else fixed + len(order) * per_call + sum(misses))
    return Delivery(cost, frozenset(resident), len(order), len(events))


def event_kinds(events_per_query):
    return Counter(e.kind for q in events_per_query for e in q)


# Configurations that sleep before the first query: an hdr1 event (page 2 resident) is not one fixed
# kind (spec section 3). R4-calib amendment 9 measured it there and classified each sample by what
# it read; each interval end costs the hdr1 events with one outcome's own L. No other value stands in.
HDR1_SLEEP_ENDS = {"page1": "lmiss_hdr1_p1", "pages1to4": "lmiss_hdr1_p4"}


def _dT(cal, K, D, storage, config, hdr1_as, s):
    if D is None:
        return None
    total = -s * D
    for kind, n in K.items():
        if n == 0:
            continue
        if kind == "hdr1" and hdr1_as in HDR1_SLEEP_ENDS:
            l_miss = cal.median.get((HDR1_SLEEP_ENDS[hdr1_as], storage, config, 1))
            warm = cal.median.get((C_WARM["hdr1"], storage, config, 1))
        else:
            l_miss = event_cost(cal, kind, storage, config)
            warm = cal.median.get((C_WARM[kind], storage, config, 1))
        if l_miss is None or warm is None:
            return None
        total += n * (l_miss - warm)
    return total


class Prediction(NamedTuple):
    point: Optional[float]
    interval: Optional[tuple]
    missing: tuple = ()


def _ends(x):
    """(lo, hi) of a value or of an interval given as a pair."""
    lo, hi = x if isinstance(x, tuple) else (x, x)
    if lo > hi:
        raise ValueError(f"interval ends out of order: {x}")
    return lo, hi


def _shares(s):
    """The ends of s: one share for a serial plan (s = 1), two for the interval that overlap,
    hybrid and init-lead plans register (spec section 2)."""
    lo, hi = _ends(s)
    if not 0 <= lo <= hi <= 1:
        raise ValueError(f"s must lie in [0, 1]: {s}")
    return (lo, hi) if isinstance(s, tuple) else (lo,)


def predict_dT(cal, paths, pages, arm, storage, config, s=1.0, rule=None):
    """dT = sum over kinds of K_kind * (L_kind - c_warm_kind) - s * D (spec section 2), on the
    workstation storages (mmap, pread).

    With s a number: a busy configuration gets a point; a configuration that sleeps before the
    first query gets the interval (hdr1 events costed with amendment 9's "page 1 only" outcome, then
    with its "pages 1 to 4" outcome), in that order, and no
    point (spec section 3). With s an interval (lo, hi), for overlap, hybrid and init-lead plans:
    every configuration gets an interval (smallest, largest) over the ends of s and of the header
    kind, and no point; dT is linear in s, so these ends are exact. If one of those ends has no
    value, neither bound is known and both are None.
    None marks a value whose calibration cell is missing; no other configuration's value
    stands in for it (spec section 4). Raises NotCalibrated when a hint call needs a k beyond
    the calibrated range.
    """
    rule = rule or STORAGE_RULE[storage]
    d = deliver(cal, pages, arm, storage, config)
    K = event_kinds(cold_reads(rule, STORAGES[storage].init_pages, paths))
    K.subtract(event_kinds(cold_reads(rule, d.resident, paths)))
    headers = ("hdr1",) if CONFIGS[config] == "busy" else tuple(HDR1_SLEEP_ENDS)
    ends = tuple(_dT(cal, K, d.cost, storage, config, h, share) for share in _shares(s) for h in headers)
    if len(ends) == 1:
        return Prediction(ends[0], None)
    if not isinstance(s, tuple):
        return Prediction(None, ends)
    return Prediction(None, (None, None) if None in ends else (min(ends), max(ends)))


LAMBDA_CONFIGS = ("u", "b100", "b14")
# The Lambda handler hints with madvise(MADV_WILLNEED) on its PROT_READ, MAP_SHARED mapping
# (r2-lambda deployment/lambda/r2/deliver.c), so its c_dispatch is the workstation's madvise
# calibration (R4-calib amendment 6, spec section 5), whatever path SQLite reads through.
LAMBDA_HINT_CALL = ("dispatch_madv", "mmap")
CALIBRATION_AMEND6 = ROOT / "results/2026-12-13-053827e-219acba9/calibration.tsv"
CALIBRATION_AMEND7 = ROOT / "results/2026-12-18-0a4d402-d6786cb9/calibration.tsv"
CALIBRATION_AMEND8 = ROOT / "results/2026-12-18-5c9fb41-23daead3/calibration.tsv"
LAMBDA_CALIBRATIONS = (CALIBRATION_A, CALIBRATION_AMEND6, CALIBRATION_AMEND7, CALIBRATION_AMEND8)
# c_init: amendment 8 (handler 39fcefa, spec v16: offsets once, bounds and integer checks, Hints) replaces
# amendment 7's (handler 3f7da38, which also built the legacy offset array and computed offsets twice).
LAMBDA_C_INIT = CALIBRATION_AMEND8


def load_lambda_calibration():
    """Calibration A, amendment 6 (madvise c_dispatch), 7 (handler c_fixed) and 8 (c_init) for Lambda."""
    return load_calibration(*LAMBDA_CALIBRATIONS, c_init_from=LAMBDA_C_INIT)
WORKSTATION_READS = ("mmap", "pread")


class LambdaHint(NamedTuple):
    full_up_to: int
    source: str


# HC1 measured hints of up to 128 pages only; a longer hint is not predicted (spec section 5).
LAMBDA_HINT = LambdaHint(128, "r2-lambda results/20261212-1f9096479050-163031abaf6c/ "
                              "(HC1 residency probe, no timing; user 2026-12-12)")


def lambda_storage(storage, read_storage):
    """squashfs as in STORAGES. Lambda /tmp is a page cache file read through the SQLite read path:
    that path's page rule, nothing resident after init, asynchronous hints (spec section 5)."""
    if read_storage not in WORKSTATION_READS:
        raise ValueError(f"read_storage must be one of {WORKSTATION_READS}: {read_storage!r}")
    if storage == "squashfs":
        return STORAGES["squashfs"]
    if storage == "tmp":
        return Storage(STORAGE_RULE[read_storage], (), False)
    raise ValueError(f"unknown Lambda storage {storage!r}")


def lambda_parameter(cal, name, key, read_storage, l_miss):
    """((lo, hi), None) of one parameter on Lambda, or (None, why it has no interval).

    L_miss of an event kind is the caller's interval. c_warm is [smallest, largest] over
    LAMBDA_CONFIGS of the workstation value for read_storage, c_dispatch(k) of the workstation's
    madvise value (LAMBDA_HINT_CALL) whatever read_storage is, and c_fixed of the R2 handler's
    request path from t0 (R4-calib amendment 7), never the warmer's (spec section 5);
    c_dispatch is interpolated within each configuration first. A configuration
    without the cell is named in the reason, and the others never stand in for it. A k beyond the
    calibrated c_dispatch range raises NotCalibrated naming every configuration it is beyond."""
    if name == "L_miss":
        if key not in l_miss:
            return None, f"L_miss of a {key} event is not given"
        return l_miss[key], None
    cell = {"c_warm": lambda config: cal.median.get((key, read_storage, config, 1)),
            "c_dispatch": lambda config: c_dispatch(cal, key, LAMBDA_HINT_CALL[1], config, LAMBDA_HINT_CALL[0]),
            "c_fixed": lambda config: (cal.c_fixed_handler or {}).get((key, config))}[name]
    values, beyond = {}, []
    for config in LAMBDA_CONFIGS:
        try:
            values[config] = cell(config)
        except NotCalibrated as e:
            beyond.append(str(e))
    if beyond:
        raise NotCalibrated("; ".join(beyond))
    lacking = [config for config, v in values.items() if v is None]
    if lacking:
        where = {"c_fixed": " (R2 handler)", "c_dispatch": f" ({LAMBDA_HINT_CALL[0]}) on {LAMBDA_HINT_CALL[1]}"}.get(
            name, f" on {read_storage}")
        return None, f"{name} {key}{where} is not calibrated in configuration {', '.join(lacking)}"
    return (min(values.values()), max(values.values())), None


def lambda_c_init(cal, label, form):
    """c_init on Lambda, descriptive only (spec section 5, R4-calib amendment 7): [smallest, largest]
    over LAMBDA_CONFIGS of the R2 handler's build of the hint list for a plan label and hint form
    (chunked plans are keyed "chunked"). Reported beside the predictions; predict_lambda never reads
    it. ((lo, hi), None), or (None, why)."""
    values = {config: (cal.c_init or {}).get((label, form, config)) for config in LAMBDA_CONFIGS}
    lacking = [config for config, v in values.items() if v is None]
    if lacking:
        return None, f"c_init {label} {form} is not calibrated in configuration {', '.join(lacking)}"
    return (min(values.values()), max(values.values())), None


def predict_lambda(cal, paths, pages, arm, storage, read_storage, l_miss, hint, s=1.0):
    """The interval of dT on Lambda (spec sections 2 and 5); always an interval, never a point.

    storage       squashfs or tmp (lambda_storage)
    read_storage  mmap or pread: the SQLite read path on Lambda, which picks the workstation
                  calibration cells and, on /tmp, the page rule
    l_miss        event kind -> L_miss on Lambda, a value or an interval (lo, hi)
    hint          LambdaHint, as the residency probe measured it (LAMBDA_HINT): a hint call of
                  k <= hint.full_up_to makes its whole range resident (on squashfs every block its
                  pages lie in); window-chunked delivery cuts runs at WARM_CHUNK_PAGES (W = 32) on
                  both platforms (spec section 5), so every chunked call stays within k <= 32
    s             1 for a serial plan; (0, 1) for overlap, hybrid and init-lead plans

    dT = sum over kinds of K_kind * (L_kind - c_warm_kind) - s * (c_fixed + sum over calls of
    c_dispatch(k) + sum over the U_sync events of L_kind). At a fixed s this is a sum of
    coefficient * parameter (lambda_parameter), so each bound takes, for every parameter, the end
    its coefficient's sign selects: the bound is exact, not one configuration's values. The
    coefficient of L_kind is K_kind - s * U_sync,kind, so its sign can change with s. dT is linear
    in s too, so with s an interval the bounds are the smallest and largest over its two ends.

    Interpretations, none of them fixed by the spec:
    - Two terms that read the same calibration cell are one parameter. hdr4 and hdr1 events share
      the header c_warm, so when the baseline pays hdr4 and the plan pays hdr1 that cell cancels,
      as it does on the workstation.
    - A block event on squashfs takes the page c_warm of read_storage (the query's first touch of
      a page of a hinted block is a first touch of a resident page), unless the calibration holds
      a warm_block cell for read_storage in some configuration of LAMBDA_CONFIGS.
    - On /tmp an hdr1 event brings in page 1 only, as on the workstation; what it costs is the
      caller's l_miss["hdr1"], which can be an interval.
    - Delivery by synchronous reads is not modelled on Lambda (hint arms only).

    If a parameter with a non-zero coefficient has no interval, neither bound is known: the result
    is (None, None) with every reason in .missing. Raises NotCalibrated when a hint call covers more
    than hint.full_up_to pages, or needs a k beyond the calibrated c_dispatch range of one of
    LAMBDA_CONFIGS.
    """
    method, form, warmer_mode = ARMS[arm]
    if method != "hint":
        raise ValueError(f"{arm}: delivery by synchronous reads is not modelled on Lambda")
    st = lambda_storage(storage, read_storage)
    l_miss = {kind: _ends(v) for kind, v in l_miss.items()}
    ranges = hint_ranges(pages, form, WARM_CHUNK_PAGES)
    longest = max((k for _, k in ranges), default=0)
    if longest > hint.full_up_to:
        raise NotCalibrated(f"a hint call of k = {longest} pages on Lambda {storage}: only hints of up to "
                            f"{hint.full_up_to} pages are measured to make their range resident ({hint.source})")
    sync = sync_hint_events(st.rule, pages, st.init_pages) if st.sync_hints else []
    resident = frozenset(pages) | frozenset(st.init_pages)
    K = event_kinds(cold_reads(st.rule, st.init_pages, paths))
    K.subtract(event_kinds(cold_reads(st.rule, resident, paths)))
    block_is_calibrated = any((C_WARM["block"], read_storage, c, 1) in cal.median for c in LAMBDA_CONFIGS)
    c_warm = dict(C_WARM, block=C_WARM["block" if block_is_calibrated else "page"])
    lows, highs, missing = [], [], []
    for share in _shares(s):
        coefficient = Counter()
        for kind, n in K.items():
            coefficient["L_miss", kind] += n
            coefficient["c_warm", c_warm[kind]] -= n
        coefficient["c_fixed", warmer_mode] -= share
        for _, k in ranges:
            coefficient["c_dispatch", k] -= share
        for e in sync:
            coefficient["L_miss", e.kind] -= share
        low = high = 0.0
        for (name, key), a in coefficient.items():
            if a == 0:
                continue
            ends, reason = lambda_parameter(cal, name, key, read_storage, l_miss)
            if ends is None:
                if reason not in missing:
                    missing.append(reason)
                continue
            low += a * ends[a < 0]
            high += a * ends[a > 0]
        lows.append(low)
        highs.append(high)
    if missing:
        return Prediction(None, (None, None), tuple(missing))
    return Prediction(None, (min(lows), max(highs)))


# Design-time (r3) cost source: c_warm, F, c_miss and D(mode) are unified_v7 medians of the
# same seed. In-sample, kept only to reproduce the registered R3 design report; predictions
# use predict_dT with calibration A.

MARGIN = 0.10
GRID = (1, 2, 5, 10, 20, 50, 100)
M_MAX = GRID[-1]
WORKLOADS = ("A", "B", "C")
PLANS = {"Skel": "2d", "Skel+10": "2e_K10", "Dump": "2f_slru"}
DUMP_N = {"A": "2f_top28", "B": "2f_top28", "C": "2f_top14"}
SERIAL = {"perpage": "async", "chunked": "async_win"}
C_MISS_SCALE = (0.5, 1.0, 2.0)
SETTINGS = {"harness": ("readaround", (1.0,)), "sqlite_default": ("head12", C_MISS_SCALE)}


def v7_medians(s):
    med = lambda rows, f: statistics.median(f(r) for r in rows)
    return {k: {"fq": med(v, lambda r: float(r["first_query_us"])),
                "D": med(v, lambda r: float(r["e2e_warm_us"]) - float(r["first_query_us"])),
                "avg": med(v, lambda r: float(r["avg_us"])),
                "majflt": med(v, lambda r: float(r["majflt"]))} for k, v in v7_rows(s).items()}


def curve(D, c_warm, c_miss, miss):
    out, t = [], D
    for m in miss:
        t += c_warm + c_miss * m
        out.append(t)
    return out


def classify(rs):
    if min(rs) > MARGIN:
        return "increase"
    if max(rs) < -MARGIN:
        return "decrease"
    if max(abs(r) for r in rs) < MARGIN:
        return "within margin"
    return "undetermined"


def crossover(arm, ref):
    """Smallest M from which arm < ref at every M' <= M_MAX; None if never."""
    m = None
    for i in range(len(arm) - 1, -1, -1):
        if arm[i] < ref[i]:
            m = i + 1
        else:
            break
    return m


def r3_curves():
    """curves[w, seed, setting, c_miss scale][arm] = cum(1..M_MAX) in us, plus the two calibration tables."""
    tree = Tree(open(DB, "rb"))
    v7 = {s: v7_medians(s) for s in SEEDS}
    curves, calib, calib_fq = {}, [], []
    for w in WORKLOADS:
        for s in SEEDS:
            paths_all = trace_paths(tree, w, s)
            paths = paths_all[:M_MAX]
            stems = dict(PLANS, **{"Dump-N": DUMP_N[w]})
            plans = {lab: plan_pages(w, s, st) for lab, st in stems.items()}
            t = v7[s]
            base = t[(w, "baseline", "baseline")]
            c_warm = t[(w, "2f_slru", "async")]["avg"]
            F = t[(w, "2f_slru", "async")]["fq"] - c_warm
            for model in ("page", "readaround"):
                full = sum(cold_counts(model, [], paths_all))
                calib.append((w, s, model, full, base["majflt"]))
            c_miss_h = (base["fq"] - c_warm - F) / cold_counts("readaround", [], paths[:1])[0]
            for lab, pages in plans.items():
                fq_pred = F + c_warm + c_miss_h * cold_counts("readaround", pages, paths[:1])[0]
                calib_fq.append((w, s, lab, fq_pred, t[(w, stems[lab], "async")]["fq"]))
            for setting, model, k in ((st, mo, k) for st, (mo, ks) in SETTINGS.items() for k in ks):
                c_miss = c_miss_h * k
                C = lambda D, res: curve(D + F, c_warm, c_miss, cold_counts(model, res, paths))
                cv = {"baseline": C(0.0, [])}
                for lab, pages in plans.items():
                    for mode, arm in SERIAL.items():
                        cv[f"{lab} serial-{mode}"] = C(t[(w, stems[lab], arm)]["D"], pages)
                    cv[f"{lab} overlap@lo"] = C(0.0, pages)
                    cv[f"{lab} overlap@hi"] = cv["baseline"]
                skel_D = t[(w, "2d", "async")]["D"]
                cv["Dump hybrid@lo"] = C(skel_D, plans["Dump"] + plans["Skel"])
                cv["Dump hybrid@hi"] = cv["Skel serial-perpage"]
                curves[w, s, setting, k] = cv
    return curves, calib, calib_fq


def report_r3():
    curves, calib, calib_fq = r3_curves()
    print("# calibration: major faults over the whole 100,000-op trace, model vs unified_v7 baseline median")
    print("workload\tmodel\tpredicted(min/med/max)\tmeasured(min/med/max)")
    for w in WORKLOADS:
        for model in ("page", "readaround"):
            rows = [c for c in calib if c[0] == w and c[2] == model]
            f = lambda v: f"{min(v):.0f}/{statistics.median(v):.0f}/{max(v):.0f}"
            print(f"{w}\t{model}\t{f([r[3] for r in rows])}\t{f([r[4] for r in rows])}")

    print()
    print("# calibration 2: first-query latency (us) of each plan under per-page delivery, model vs unified_v7")
    print("workload\tplan\tpredicted(min/med/max)\tmeasured(min/med/max)\tmedian |pred/meas - 1|")
    for w in WORKLOADS:
        for lab in ("Skel", "Skel+10", "Dump-N", "Dump"):
            rows = [c for c in calib_fq if c[0] == w and c[2] == lab]
            f = lambda v: f"{min(v):.0f}/{statistics.median(v):.0f}/{max(v):.0f}"
            err = statistics.median(abs(r[3] / r[4] - 1) for r in rows)
            print(f"{w}\t{lab}\t{f([r[3] for r in rows])}\t{f([r[4] for r in rows])}\t{err:.2f}")

    arms = [a for a in curves["A", 1, "harness", 1.0] if not a.endswith("@hi") and a != "baseline"]
    refs = ("baseline", "Skel serial-perpage")
    print()
    print("# cumulative latency (us), median over seeds, c_miss scale 1")
    print("setting\tworkload\tarm\t" + "\t".join(f"M={m}" for m in GRID))
    for setting in SETTINGS:
        for w in WORKLOADS:
            cv1 = curves[w, 1, setting, 1.0]
            for a in ["baseline"] + [x for x in cv1 if x != "baseline"]:
                vals = [statistics.median(curves[w, s, setting, 1.0][a][m - 1] for s in SEEDS) for m in GRID]
                print(f"{setting}\t{w}\t{a}\t" + "\t".join(f"{v:.0f}" for v in vals))

    print()
    print("# registered classes (R vs reference, all 10 seeds, margin 0.10)")
    print("setting\tworkload\treference\tarm\t" + "\t".join(f"M={m}" for m in GRID)
          + "\tcrossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends)")
    for setting, scales, w in ((st, ks, w) for st, (_, ks) in SETTINGS.items() for w in WORKLOADS):
        for ref in refs:
            for a in arms:
                name = a.removesuffix("@lo")
                if name.startswith("Skel serial-perpage") and ref != "baseline":
                    continue
                ends = [a, a.replace("@lo", "@hi")] if a.endswith("@lo") else [a]
                cells = []
                for m in GRID:
                    cls = {classify([curves[w, s, setting, k][e][m - 1] / curves[w, s, setting, k][ref][m - 1] - 1
                                     for s in SEEDS])
                           for k in scales for e in ends}
                    cells.append(cls.pop() if len(cls) == 1 else "undetermined (model)")
                fx = lambda x: ">100" if x is None else str(x)
                spans = []
                for e in ends:
                    xs = sorted((crossover(curves[w, s, setting, k][e], curves[w, s, setting, k][ref])
                                 for k in scales for s in SEEDS), key=lambda x: M_MAX + 1 if x is None else x)
                    spans.append(f"{fx(xs[0])}/{fx(xs[len(xs) // 2])}/{fx(xs[-1])}")
                xr = spans[0] if len(spans) == 1 else f"bracket lo {spans[0]}, hi {spans[1]}"
                print(f"{setting}\t{w}\t{ref}\t{name}\t" + "\t".join(cells) + f"\t{xr}")


# Design-time (r2) block model: every cold block on the request path costs the same. Delivery and
# query blocks are counted as the squashfs storage counts them (init pages, U_sync), at the
# measured 128 KiB block and at the 1 MiB block kept as the reference table.

R2_BLOCKS = {"1MB": "block1m", "128KB": "block128k"}
R2_MEASURED = "128KB"
R2_LABELS = ("baseline", "Skel", "Skel+10", "Dump-N", "Dump")


def report_r2():
    tree = Tree(open(DB, "rb"))
    print("block\tworkload\tlabel\tdelivery_blocks(min/med/max)\tquery_blocks(min/med/max)\ttotal(min/med/max)\tpath_depth")
    totals = {}
    for name, rule in R2_BLOCKS.items():
        init = STORAGES["squashfs"].init_pages
        for w in WORKLOADS:
            stems = dict(PLANS, **{"Dump-N": DUMP_N[w]})
            for label in R2_LABELS:
                d, q, t, depth = [], [], [], set()
                for s in SEEDS:
                    first = trace_paths(tree, w, s, limit=1)
                    depth.add(len(first[0]) - 1)
                    plan = [] if label == "baseline" else plan_pages(w, s, stems[label])
                    delivered = len(sync_hint_events(rule, plan, init))
                    query = cold_counts(rule, [*init, *plan], first)[0]
                    d.append(delivered), q.append(query), t.append(delivered + query)
                fmt = lambda v: f"{min(v)}/{statistics.median(v)}/{max(v)}"
                print(f"{name}\t{w}\t{label}\t{fmt(d)}\t{fmt(q)}\t{fmt(t)}\t{sorted(depth)}")
                totals[name, w, label] = t
    print()
    print("prediction\tblock\tworkload\tlabel\tR_pred(min/med/max)\tclass")
    for name in R2_BLOCKS:
        for w in WORKLOADS:
            for label in R2_LABELS[1:]:
                r = [s / b - 1 for s, b in zip(totals[name, w, label], totals[name, w, "baseline"])]
                tag = "registered" if name == R2_MEASURED else "reference"
                print(f"{tag}\t{name}\t{w}\t{label}\t{min(r):.2f}/{statistics.median(r):.2f}/{max(r):.2f}\t{classify(r)}")


INSAMPLE_WORKLOADS = ("A", "B", "C", "C_hit")
INSAMPLE_STORAGE, INSAMPLE_CONFIG, INSAMPLE_M = "mmap", "u", 1
CALIBRATIONS = (CALIBRATION_A,)
CALIBRATION_AMEND9 = ROOT / "results/2026-12-19-57dee0e-e523dd4d/calibration.tsv"
WORKSTATION_CALIBRATIONS = (CALIBRATION_A, CALIBRATION_AMEND9)


def load_workstation_calibration():
    """Calibration A and amendment 9 (L_hdr,1 by outcome in u_w200, b100, b14). The in-sample report
    (configuration u) keeps CALIBRATIONS, calibration A alone."""
    return load_calibration(*WORKSTATION_CALIBRATIONS)
AMENDMENT_5 = ROOT / "results/2026-12-12-4751e2d-ea5c186d/calibration.tsv"
BULK_DESCRIBED = ("2f_slru", "async_bulk")
# Thresholds of the descriptive conclusion, on the share of compared cells whose median error is
# below 0. Written 2026-12-12 after the counts had been seen; they label, they do not test.
SYSTEMATIC_SHARE = 0.90
GONE_SHARE = 0.50
GUARDRAIL_AB = ROOT / "results/20261211-6d7759bde2c7-4ff28f1d6853"


def guardrail_rows(build):
    """#3's guardrail 4 (r3-overlap 90f1df5): timed rows of the two runs of one harness build per seed."""
    def rows(s):
        cells = {}
        for f in sorted((GUARDRAIL_AB / f"seed{s:02d}").glob(f"{build}-*/raw.csv")):
            with open(f) as fh:
                for r in csv.DictReader(fh):
                    if r["warmup"] == "0":
                        cells.setdefault((r["workload"], r["strategy"], r["arm"]), []).append(r)
        return cells
    return rows


SOURCES = {
    "v7": ("unified_v7 main family; ran 2026-10-08", v7_rows),
    "ab-v7build": ("#3 guardrail 4, v7 harness build (24e9496); ran 2026-12-10T20:47Z-21:07Z, "
                   "same machine and day as calibration A", guardrail_rows("v7")),
    "ab-newbuild": ("#3 guardrail 4, new harness build; same run", guardrail_rows("new")),
}


def insample_rows(cal):
    """predicted[w, strategy, arm] = per-seed dT; measured[source][w, strategy, arm] = per-seed dT;
    skipped[w, strategy, arm] = why there is no prediction; calls[source] = (async_win rows whose
    recorded call count equals the model's, rows)."""
    tree, rule = Tree(open(DB, "rb")), STORAGE_RULE[INSAMPLE_STORAGE]
    predicted, measured, skipped = {}, {src: {} for src in SOURCES}, {}
    calls = {src: [0, 0] for src in SOURCES}
    ra_mismatch = Counter()
    for s in SEEDS:
        paths = {w: trace_paths(tree, w, s, limit=INSAMPLE_M) for w in INSAMPLE_WORKLOADS}
        for src, (_, load) in SOURCES.items():
            cells = load(s)
            e2e = lambda key: statistics.median(float(r["e2e_warm_us"]) for r in cells[key])
            for (w, strategy, arm) in sorted(cells):
                ra_mismatch[src] += sum(int(r["ra_kb"]) * 1024 // PAGE != cal.cap for r in cells[w, strategy, arm])
                if w not in INSAMPLE_WORKLOADS or strategy == "baseline":
                    continue
                key = w, strategy, arm
                if not hotset_file(w, s, strategy).exists():
                    skipped[key] = "plan page set not committed under results/unified_v7"
                    continue
                pages = plan_pages(w, s, strategy)
                if arm == "async_win":
                    want = len(hint_calls(pages, "coalesce", WARM_CHUNK_PAGES))
                    for r in cells[key]:
                        calls[src][0] += r["ranges"] != "" and int(float(r["ranges"])) == want
                        calls[src][1] += 1
                if (key, s) not in predicted:
                    try:
                        predicted[key, s] = predict_dT(cal, paths[w], pages, arm, INSAMPLE_STORAGE,
                                                       INSAMPLE_CONFIG).point
                    except NotCalibrated as e:
                        predicted[key, s] = None
                        skipped[key] = ("out of scope; " if arm in OUT_OF_SCOPE else "") + f"not calibrated: {e}"
                measured[src].setdefault(key, {})[s] = e2e((w, "baseline", "baseline")) - e2e(key)
    return predicted, measured, skipped, calls, ra_mismatch


def report_insample():
    cal = load_calibration(*CALIBRATIONS)
    predicted, measured, skipped, calls, ra_mismatch = insample_rows(cal)
    print("# IN-SAMPLE DIAGNOSTIC (spec section 4). Not used to fit or adjust any value.")
    print(f"# Model: spec section 2 with calibration {', '.join(str(c.relative_to(ROOT)) for c in CALIBRATIONS)}")
    print("# (calibration A ran 2026-12-10T21:56Z-12-11T00:34Z; amendment 5's c_dispatch at k > 32 is descriptive only),")
    print(f"# storage {INSAMPLE_STORAGE} (rule {STORAGE_RULE[INSAMPLE_STORAGE]}), configuration {INSAMPLE_CONFIG}, "
          f"M = {INSAMPLE_M}, s = 1; pread delivery through U_sync (spec section 2).")
    print("# Measured sources (each: per seed, median e2e_warm_us of baseline - median of the arm, timed reps):")
    for src, (desc, _) in SOURCES.items():
        print(f"#   {src}: {desc}")
    print("# This machine drifts between batches (CLAUDE.md); only the ab-* sources share calibration A's day.")
    print("# Per source: measured dT, median signed error (predicted - measured), sign agreement over seeds.")
    print("# Plans come from the unified_v7 hotsets; async_win rows whose recorded hint calls equal the model's:")
    for src, (ok, n) in calls.items():
        print(f"#   {src}: {ok}/{n}")
    print(f"# Hint cap {cal.cap} pages (read_ahead_kb of the calibration); rows whose ra_kb gives another cap: "
          + ", ".join(f"{src} {n}" for src, n in ra_mismatch.items()))
    keys = sorted({k for src in measured for k in measured[src]} - set(skipped),
                  key=lambda k: (INSAMPLE_WORKLOADS.index(k[0]), k[1:]))
    header = "workload\tstrategy\tarm\tpredicted dT\t" + "\t".join(
        f"{src} measured\t{src} error\t{src} sign" for src in SOURCES)
    totals, errors = {}, {}
    for scope in ("in scope", "out of scope"):
        print()
        print(f"# {scope}" + ("" if scope == "in scope" else
                              ": " + "; ".join(OUT_OF_SCOPE.values()) + " (shown, not summarized)"))
        print(header)
        for key in keys:
            if (key[2] in OUT_OF_SCOPE) != (scope == "out of scope"):
                continue
            _insample_line(key, predicted, measured, skipped, totals, errors, scope == "in scope")
    _summary(totals, errors, skipped, bulk_sign_agreement(measured["v7"]))


def sign(x):
    return (x > 0) - (x < 0)


def bulk_sign_agreement(measured_v7):
    """{workload: (seeds whose predicted and v7 dT agree in sign, seeds)} for async_bulk 2f_slru,
    costed with calibration A plus amendment 5's c_dispatch at k > 32. Descriptive only: the arm
    is out of scope and amendment 5 is not part of the model's calibration."""
    cal, tree, out = load_calibration(CALIBRATION_A, AMENDMENT_5), Tree(open(DB, "rb")), {}
    for w in INSAMPLE_WORKLOADS:
        m = measured_v7.get((w, *BULK_DESCRIBED), {})
        pred = {s: predict_dT(cal, trace_paths(tree, w, s, limit=INSAMPLE_M), plan_pages(w, s, BULK_DESCRIBED[0]),
                              BULK_DESCRIBED[1], INSAMPLE_STORAGE, INSAMPLE_CONFIG).point for s in m}
        if m:
            out[w] = (sum(sign(pred[s]) == sign(m[s]) for s in m), len(m))
    return out


def drift_sentence(v7_below, v7_cells, same_day_below, same_day_cells):
    """The conclusion the counts support, by SYSTEMATIC_SHARE and GONE_SHARE."""
    if not v7_cells or not same_day_cells:
        return "A source has no compared cell, so no statement about the underprediction is made."
    if v7_below < SYSTEMATIC_SHARE * v7_cells:
        return ("The underprediction on unified_v7 is not systematic by this threshold, so no statement "
                "about machine drift is made.")
    if same_day_below > GONE_SHARE * same_day_cells:
        return ("The underprediction is systematic on unified_v7 and is not gone on the data measured the same "
                "day as calibration A, so it is not attributed to machine drift between the batches.")
    return ("The underprediction is systematic on unified_v7 and gone on the data measured the same day as "
            "calibration A, so it is attributed to machine drift between the batches.")


def _insample_line(key, predicted, measured, skipped, totals, errors, count):
    med = lambda v: f"{statistics.median(v):.1f}"
    pred = {s: predicted[key, s] for s in SEEDS if (key, s) in predicted}
    if any(v is None for v in pred.values()):
        skipped[key] = "a calibration cell the prediction needs is not calibrated"
        return
    cols = []
    for src in SOURCES:
        m = measured[src].get(key)
        if not m:
            cols += ["-", "-", "-"]
            continue
        seeds = sorted(m)
        err = [pred[s] - m[s] for s in seeds]
        agree = sum(sign(pred[s]) == sign(m[s]) for s in seeds)
        if count:
            errors[src, key] = statistics.median(err)
            t = totals.setdefault((src, key[2]), Counter())
            t["cells"] += 1
            t["below"] += statistics.median(err) < 0
            t["all agree"] += agree == len(seeds)
            t["seed agree"] += agree
            t["seeds"] += len(seeds)
        cols += [med([m[s] for s in seeds]), med(err), f"{agree}/{len(seeds)}"]
    print(f"{key[0]}\t{key[1]}\t{key[2]}\t{med(list(pred.values()))}\t" + "\t".join(cols))


def _summary(totals, errors, skipped, bulk):
    print()
    print("# summary per source and arm, in-scope cells (counts only)")
    print("source\tarm\tcells compared\tcells with median error < 0\tcells where every seed agrees in sign"
          "\tseed-level sign agreements")
    for (src, arm), t in sorted(totals.items(), key=lambda kv: (list(SOURCES).index(kv[0][0]), kv[0][1])):
        print(f"{src}\t{arm}\t{t['cells']}\t{t['below']}\t{t['all agree']}\t{t['seed agree']}/{t['seeds']}")
    print()
    print("# descriptive conclusion (user 2026-12-12; numbers computed above, nothing adjusted)")
    share = lambda srcs: (sum(t["below"] for (s, _), t in totals.items() if s in srcs),
                          sum(t["cells"] for (s, _), t in totals.items() if s in srcs))
    same_day = [s for s in SOURCES if s.startswith("ab-")]
    counts = (*share(["v7"]), *share(same_day))
    print("# Predicted dT below measured (median error < 0): v7 %d of %d cells; same-day sources %d of %d." % counts)
    print(f"# Thresholds (written after these counts had been seen; labels, not a test): 'systematic' when at least {SYSTEMATIC_SHARE:.0%} of the v7 cells are below; 'gone on the "
          f"same-day data' when at most {GONE_SHARE:.0%} of the same-day cells are.")
    print(f"# {drift_sentence(*counts)}")
    for w in INSAMPLE_WORKLOADS:
        e = [errors[s, k] for s in same_day for k in [(w, "2f_slru", a) for a in ("async", "async_win")]
             if (s, k) in errors]
        if e:
            print(f"# 2f_slru {w}, async and async_win, same-day median errors (predicted - measured): "
                  f"{min(e):+.1f} to {max(e):+.1f} us.")
    print("# Where these errors are positive the measured cost exceeds the prediction: listed as a known")
    print("# deviation, no parameter adjusted.")
    print(f"# {' '.join(reversed(BULK_DESCRIBED))}: out of scope, not used by the paper or R3, and not predicted by the model.")
    print(f"# Descriptive data only: costed with calibration A plus amendment 5's c_dispatch at k > 32 "
          f"({AMENDMENT_5.relative_to(ROOT)}),")
    print("# seeds whose predicted dT agrees in sign with v7: "
          + ", ".join(f"{w} {ok}/{n}" for w, (ok, n) in bulk.items()) + ".")
    print()
    print("# not modelled")
    print("reason\tarm\tworkload\tstrategies")
    groups = {}
    for (w, strategy, arm), reason in skipped.items():
        groups.setdefault((reason.split(":")[0] if "not calibrated:" in reason else reason, arm, w),
                          []).append(strategy)
    for (reason, arm, w), strategies in sorted(groups.items()):
        print(f"{reason}\t{arm}\t{w}\t{' '.join(sorted(strategies))}")


REPORTS = {"r3": report_r3, "r2": report_r2, "insample": report_insample}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in REPORTS:
        sys.exit(f"usage: python3 -I model/costmodel.py {{{','.join(REPORTS)}}}")
    REPORTS[sys.argv[1]]()
