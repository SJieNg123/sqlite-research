#!/usr/bin/env python3
"""
run_experiment.py — unified cold-start experiment runner (single entry point).

One registry-driven CLI runs any strategy x workload x db combination through the same
cold-start measurement engine. Subcommands:

  run      (default) strategy x workload x db matrix; the bare form implies `run`
  churn    churn-checkpoint experiment (DB mutated between measurements)   [churn.py]
  aging    YCSB D/E self-aging experiment (write workload ages its own DB) [churn.py]
  cadence  background-warmer cadence experiment (multiprocess)             [cadence.py]

For every (workload x db x strategy) cell `run` measures BOTH arms on the SAME hotset:
  - pread  (oracle)  : WARM_METHOD=pread  -> fq_pread, deterministic upper bound
  - async  (realistic): WARM_METHOD=fadvise -> fq_async + delivery_pct
delivery method is held constant (warmer) so pread vs async differ ONLY in sync/async;
their gap (fq_async - fq_pread) = the async delivery loss.

Each cell:
  benchmark_harness --cold-advice dontneed --drop-caches-script /usr/local/sbin/drop-caches
                    --post-cold-script <tmp deliver.sh>  --verify-hotset <hotset>
harness emits (stderr): first_query_latency_us, avg_latency_us, total_majflt/minflt,
verify_cold_pct, verify_delivery_pct; warmer emits warmer_us (preproc).

Strategy hotsets are normalised to warmer format `page_number,file_offset` by joining
the strategy's selected pages with the db's classify CSV (warmer reads col2 as offset).

--db/--workload/--strategy take registry keys only (see DBS/WORKLOADS/STRATEGIES); each
accepts one key, a comma-list, or is omitted (= all). A single combo is just a 1-cell run.

Outputs (under <outdir>, default results/main/):
  raw.csv      one row per (workload,db,strategy,arm,rep)
  summary.csv  median/p95/min/stdev per (workload,db,strategy,arm), warmup dropped
  env.txt      the ENV line captured at start

Usage:
  python3 run_experiment.py                                              # full matrix
  python3 run_experiment.py --db orig --workload A --strategy 2e_K10     # one combo
  python3 run_experiment.py --dry-run        # print the plan + one sample command
  python3 run_experiment.py --list           # list cells and exit
  python3 run_experiment.py run --workload A,C --strategy layers_5,2e_K10 --db orig,ta
  python3 run_experiment.py churn --workload A --db orig
  python3 run_experiment.py cadence --workload A --db orig
"""
import argparse
import functools
import csv
import hashlib
import importlib.util
import os
import random
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# ----------------------------------------------------------------------------- config
# The checkout this file is in; EXPERIMENT_ROOT overrides it. The old default was another
# machine's path (/home/u03/...), so a checkout without the variable could not load its inputs.
ROOT = Path(os.environ.get("EXPERIMENT_ROOT") or Path(__file__).resolve().parent)

# EXPERIMENT_HARNESS picks another harness build (for an interleaved old/new comparison).
BH          = Path(os.environ.get("EXPERIMENT_HARNESS") or ROOT / "pipeline/engine/benchmark_harness/benchmark_harness")
WARMER      = ROOT / "pipeline/engine/prefetch_warmer/src/warmer"
DROP_CACHES = "/usr/local/sbin/drop-caches"
ENV_SH      = ROOT / "env.sh"
PAGE_SIZE   = 4096
# The CPU mask this process started with, which require_bench_lock checks against bench_lock.sh's
# CPU set. Read at import, before cpu_guard.pin_runner takes the harness CPUs out of the runner's affinity.
START_CPUS  = frozenset(os.sched_getaffinity(0))

# --regen-hotsets inputs (cold-clear regeneration of the legacy-provenance hotsets, F7)
RESIDENCY_CHECKER = ROOT / "pipeline/engine/residency_checker/residency_checker"
GEN_HOTLEAVES     = ROOT / "strategies/access/runs/gen_hotleaves.py"
SLRU_RUNS         = ROOT / "strategies/slru/runs"      # canonical base residency (2f/2d source)
ACCESS_RUNS       = ROOT / "strategies/access/runs"    # hot2e curated files (2e source)
FREEZE_PATH       = ROOT / "results/main/hotset_freeze.sha256"

DBS = {
    "orig":   ROOT / "pipeline/preparation/layout_rewriter/runs/test.db",
    "vacuum": ROOT / "pipeline/preparation/layout_rewriter/runs/test_vacuum.db",
    "ta":     ROOT / "pipeline/preparation/layout_rewriter/runs/test_typeaware.db",
    "1gb":    ROOT / "pipeline/preparation/layout_rewriter/runs/test_db_1gb.db",  # 6M-row ~1 GiB size-scaling variant of orig
}
CLASSIFY = {
    "orig":   ROOT / "pipeline/preparation/layout_rewriter/runs/classify_before.csv",
    "vacuum": ROOT / "pipeline/preparation/layout_rewriter/runs/classify_vacuum.csv",
    "ta":     ROOT / "pipeline/preparation/layout_rewriter/runs/classify_after.csv",
    "1gb":    ROOT / "pipeline/preparation/layout_rewriter/runs/classify_1gb.csv",
}
def _base_workload(key):
    """Default (seed-less) workload path. The unseeded base files were renamed to
    seeded copies (workload_<k>_1..10.txt) in dfc7f25; _1 is the original (seed 1),
    the stream results/main was built from. Prefer the unseeded name if it is ever
    restored, else fall back to _1. (--seed N repoints these via apply_seed.)"""
    base = ROOT / f"workloads/workload_{key}.txt"
    return base if base.exists() else ROOT / f"workloads/workload_{key}_1.txt"

WORKLOADS = {
    "A": _base_workload("a"),
    "B": _base_workload("b"),
    "C": _base_workload("c"),
    "C_hit": _base_workload("c_hit"),  # pure-hit tail control for C (all keys exist, no not-found artifact)
    "Z": _base_workload("z"),   # low-key Zipfian (robustness)
    # prereg R5: the keys of A, B, C looked up through idx_items_k2 and then items (`kread`);
    # tools/gen_kread_workloads.py writes them from the rowid traces.
    "A_idx": _base_workload("a_idx"),
    "B_idx": _base_workload("b_idx"),
    "C_idx": _base_workload("c_idx"),
    # Real-YCSB headline (from workload_fixed/, NOT gen_workload.py): 100% read, zipfian,
    # insertorder=hashed, recordcount=600000, ops=80000; string keys mapped to dense rowid
    # 1..600000 (notfound=0). Provenance: workloads/workload_yc_1.txt.manifest.json.
    "YC": _base_workload("yc"),
    # YCSB core D/E: write-containing (insert stream ages the DB). Run via the
    # churn/aging path, NOT the read-only `run` matrix (it forces --readonly).
    "YD": _base_workload("yd"),  # read-latest: 95% read (latest) + 5% insert
    "YE": _base_workload("ye"),  # short-ranges: 95% scan (zipf) + 5% insert
}
# Write-containing workloads: their insert stream ages the DB, so they run through
# the `aging` subcommand (churn.py), never the read-only `run`/`churn` measurement
# path (which forces --readonly and would die on the first insert).
WRITE_WORKLOADS = {"YD", "YE"}
SLRU_SUFFIX = {"orig": "", "vacuum": "_vacuum", "ta": "_ta", "1gb": "_1gb"}

# --seed N: run the whole matrix against the seed-N workload variants
# (workloads/workload_<key>_<N>.txt) with per-seed outputs and per-seed hotset files,
# so a 10-seed workload-sensitivity sweep never clobbers the master (seed-less) data.
# None => default behavior, every path below is unchanged.
SEED = None


def _seed_suffix():
    return f"_seed{SEED}" if SEED is not None else ""


def apply_seed(args):
    """Repoint workloads / outdir / freeze manifest to the --seed N variant, in place.
    No-op when --seed is absent. Hotset filenames pick up the suffix via _seed_suffix()."""
    global SEED, FREEZE_PATH
    seed = getattr(args, "seed", None)
    if seed is None:
        return
    SEED = seed
    # Repoint ONLY the workloads this invocation actually runs (--workload), not every
    # registered key. Registering YC/YD/YE (real-YCSB migration) added workloads that only
    # ship a seed-1 trace; the old all-keys loop then demanded workload_yc_{N}.txt for every
    # single-workload seed-sweep (e.g. --seed 2 --workload C_hit) and spuriously died. Keys
    # not in --workload are validated later by _check_keys, so restricting here is a pure
    # relaxation: any sweep that used to pass still passes.
    run_keys = [x for x in getattr(args, "workload", "").split(",") if x]
    for k in run_keys:
        if k not in WORKLOADS:
            continue                       # unknown key -> _check_keys reports it downstream
        p = ROOT / f"workloads/workload_{k.lower()}_{seed}.txt"
        if not p.exists():
            sys.exit(f"--seed {seed}: missing workload file {p} "
                     f"(generate it with workloads/gen_workload.py)")
        WORKLOADS[k] = p
    if args.outdir == str(ROOT / "results/main"):       # default -> per-seed tree
        args.outdir = str(ROOT / f"results/seeds/seed{seed:02d}")
    FREEZE_PATH = Path(args.outdir) / "hotset_freeze.sha256"

# Each strategy = a rule that selects page numbers; the runner joins them with
# classify to make a warmer-format hotset. kind dispatches in select_pages().
STRATEGIES = [
    {"name": "layers_5",  "kind": "layers", "n": 5},
    {"name": "layers_92", "kind": "layers", "n": 92},
    {"name": "2d",        "kind": "resident_interior"},
    {"name": "2e_K10",    "kind": "hot2e",  "k": 10},
    {"name": "2e_K500",   "kind": "hot2e",  "k": 500},
    {"name": "2f_slru",   "kind": "slru"},
]


# Delivery knobs per arm. Absent == None == the original per-page path, untouched.
# chunk_pages=0 is the uncapped "one hint per contiguous range" baseline; 32 is
# read_ahead_kb/page_size on this host (128 KB / 4096), the largest hint the kernel
# will honour in full.
READAHEAD_WINDOW_PAGES = 32
ARM_DELIVERY = {
    "async_win":  {"mode": "coalesce", "chunk_pages": READAHEAD_WINDOW_PAGES},
    "async_bulk": {"mode": "coalesce", "chunk_pages": 0},
}


def resolve_strategy(name):
    """Map a strategy name to its spec. Named entries above win; otherwise parse
    parameterized forms so N-sweeps / K-sweeps run through the same pipeline:
      layers_<N>  -> first N interior pages (computed from classify, no precomputed file)
      2e_K<K>     -> curated interior + top-K leaves (needs hot2e_*_K<K>.csv; regen first)
    """
    for s in STRATEGIES:
        if s["name"] == name:
            return s
    m = re.fullmatch(r"layers_(\d+)", name)
    if m:
        return {"name": name, "kind": "layers", "n": int(m.group(1))}
    m = re.fullmatch(r"2e_K(\d+)", name)
    if m:
        return {"name": name, "kind": "hot2e", "k": int(m.group(1))}
    # S1 three-lever ablation: split 2e_K's hotset into its two selection levers.
    # leaf_freq = top-K hot leaves only (access-frequency lever); leaf_rand = an
    # equal-count random-leaf control. Both reuse the same frozen hot2e_*_K<K>.csv,
    # so 2e_K = 2d (interior) u leaf_freq_K by construction.
    m = re.fullmatch(r"leaf_freq_K(\d+)", name)
    if m:
        return {"name": name, "kind": "leaf_freq", "k": int(m.group(1))}
    m = re.fullmatch(r"leaf_rand_K(\d+)", name)
    if m:
        return {"name": name, "kind": "leaf_rand", "k": int(m.group(1))}
    # RR1/S4 competitive baseline: frequency-ranked PARTIAL dump (InnoDB dump_pct
    # analog). Ranks the resident working set by traversal frequency, dumps top-N --
    # no page-type knowledge. Tells "targeted mechanism" apart from "dump fewer".
    m = re.fullmatch(r"2f_top(\d+)", name)
    if m:
        return {"name": name, "kind": "freqdump", "n": int(m.group(1))}
    # Chen-inspired transition baseline (first-order Markov) + its analysis frequency twin.
    # Held-out (train seeds != test seed); hotset picked from the model's expected-visit scores
    # (learned_markov) vs from raw page-visit counts (frequency) -- separate code paths.
    # Not in the default STRATEGIES matrix; selected explicitly.
    m = re.fullmatch(r"learned_markov_(\d+)", name)
    if m:
        return {"name": name, "kind": "learned_markov", "n": int(m.group(1))}
    m = re.fullmatch(r"frequency_(\d+)", name)
    if m:
        return {"name": name, "kind": "frequency", "n": int(m.group(1))}
    # libprefetch-style delivery-order arms (baselines_v2). CONTENT == 2f_slru; the arms
    # differ ONLY in warmer pread ORDER. Not in the default STRATEGIES matrix -- selected
    # explicitly (e.g. --strategy lp_sorted,lp_shuf). Primary metric is deliver_us, not fq.
    if name == "lp_sorted":                              # offset-ascending (libprefetch C-LOOK)
        return {"name": name, "kind": "lp", "order": "offset"}
    if name == "lp_shuf":                                # locality-destroying control
        return {"name": name, "kind": "lp", "order": "shuffle", "seed": LP_SHUF_SEED}
    if name == "lp_desc":                                # optional: direction-insensitivity check
        return {"name": name, "kind": "lp", "order": "offset-desc"}
    # Profile-free baseline: every page of the file. Delivered window-chunked (async_win)
    # or synchronously by MAP_POPULATE (populate arm); see results/pilot_whole_file_delivery.
    if name == "whole_file":
        return {"name": name, "kind": "whole"}
    raise ValueError(f"unknown strategy: {name}")

# --------------------------------------------------------------------------- parsing
RE = {
    "first_query_us": re.compile(r"first_query_latency_us=([\d.]+)"),
    "avg_us":         re.compile(r"avg_latency_us=([\d.]+)"),
    "majflt":         re.compile(r"total_majflt=(\d+)"),
    "minflt":         re.compile(r"total_minflt=(\d+)"),
    "cold_pct":       re.compile(r"verify_cold_pct=([\d.]+)"),
    "delivery_pct":   re.compile(r"verify_delivery_pct=([\d.]+)"),
    "preproc_us":     re.compile(r"warmer_us=([\d.]+)"),
    "open_us":        re.compile(r"open_us=([\d.]+)"),       # cold open+setup (excluded in warm-process model)
    "deliver_us":     re.compile(r"deliver_us=([\d.]+)"),    # iterate+prefetch syscalls (~static prefetch_elapsed)
    # Two-phase delivery arms only; absent (-> None) on the per-page path, which the
    # warmer leaves byte-for-byte unchanged.
    "parse_us":       re.compile(r"parse_us=([\d.]+)"),      # CSV parse, split out of deliver_us
    "ranges":         re.compile(r"ranges=(\d+)"),           # hints actually issued (coalesce arms)
}


def parse_metrics(text):
    out = {}
    for key, rx in RE.items():
        m = rx.search(text)
        out[key] = float(m.group(1)) if m else None
    return out


# ------------------------------------------------------------------- hotset building
def resolve_pointer(path, depth=5):
    """Follow the repo's tiny relative-path 'pointer' CSVs (Windows checkout uses
    text pointers where Linux uses symlinks). Returns the real file path."""
    path = Path(path)
    for _ in range(depth):
        try:
            if path.is_file() and path.stat().st_size < 200:
                txt = path.read_text().strip()
                if "\n" not in txt and (txt.startswith("../") or txt.endswith(".csv")):
                    path = (path.parent / txt).resolve()
                    continue
        except OSError:
            break
        break
    return path


def load_classify(layout):
    """page_number -> (type, file_offset) for a layout."""
    d = {}
    with open(resolve_pointer(CLASSIFY[layout]), newline="") as f:
        for r in csv.DictReader(f):
            d[int(r["page_number"])] = (r["page_type"].strip(), int(r["file_offset"]))
    return d


def _resident_pages(path):
    """page numbers with is_resident==1 from a page_number,is_resident CSV."""
    pages = set()
    with open(resolve_pointer(path), newline="") as f:
        for r in csv.DictReader(f):
            if r.get("is_resident", "0").strip() == "1":
                pages.add(int(r["page_number"]))
    return pages


def _require_hotset(src):
    """Fail with an actionable message (not a bare traceback) when a strategy's
    residency input is absent -- the common case for a fresh --seed before regen."""
    if Path(resolve_pointer(src)).exists():
        return src
    hint = ("" if SEED is None else
            f"\n  per-seed hotsets not built yet -- run "
            f"`python3 run_experiment.py run --seed {SEED} --regen-hotsets --yes` first")
    sys.exit(f"missing hotset input: {src}{hint}")


def select_pages(strat, w, layout, classify):
    """Return the set of page numbers a strategy selects for this cell."""
    frozen_hotsets.no_generation("select_pages")
    kind = strat["kind"]
    if kind == "layers":              # structural: classify only, seed-independent
        interior = sorted((off, pn) for pn, (t, off) in classify.items()
                          if t.startswith("interior"))
        return {pn for _, pn in interior[: strat["n"]]}
    if kind == "resident_interior":   # 2d: resident interior pages
        # seeded base files live only at the canonical SLRU location (no access-symlink);
        # unseeded 2d keeps reading via the access-runs symlink to the same file.
        root = SLRU_RUNS if SEED is not None else ACCESS_RUNS
        src = root / f"hotpages_{w.lower()}{SLRU_SUFFIX[layout]}{_seed_suffix()}.csv"
        res = _resident_pages(_require_hotset(src))
        return {pn for pn in res if classify.get(pn, ("", 0))[0].startswith("interior")}
    if kind == "hot2e":               # 2e_K: curated interior + top-K leaves
        src = ACCESS_RUNS / f"hot2e_{w}_{layout}_K{strat['k']}{_seed_suffix()}.csv"
        return _resident_pages(_require_hotset(src))
    if kind == "leaf_freq":           # S1 ablation: top-K hot leaves only (no interior)
        src = ACCESS_RUNS / f"hot2e_{w}_{layout}_K{strat['k']}{_seed_suffix()}.csv"
        res = _resident_pages(_require_hotset(src))
        # hot2e marks resident_interior u top_leaves; non-interior == top_leaves.
        return {pn for pn in res if not classify.get(pn, ("", 0))[0].startswith("interior")}
    if kind == "leaf_rand":           # S1 ablation: equal-count random non-hot leaves (control)
        src = ACCESS_RUNS / f"hot2e_{w}_{layout}_K{strat['k']}{_seed_suffix()}.csv"
        res = _resident_pages(_require_hotset(src))
        top_leaves = {pn for pn in res if not classify.get(pn, ("", 0))[0].startswith("interior")}
        # subtype-matched control: draw from the SAME leaf subtype(s) the hot leaves
        # occupy (here leaf_table), so the only difference vs leaf_freq is the frequency
        # signal -- not a table-vs-index confound.
        top_types = {classify[pn][0] for pn in top_leaves if pn in classify}
        pool = sorted(pn for pn, (t, _o) in classify.items()
                      if t in top_types and pn not in top_leaves)
        # deterministic per (seed, workload, layout, K) so the control is frozen/reproducible
        rng = random.Random(f"leafrand|{SEED}|{w}|{layout}|{strat['k']}")
        return set(rng.sample(pool, min(len(top_leaves), len(pool))))
    if kind == "freqdump":            # 2f_topN: frequency-ranked partial dump (RR1/S4)
        src = ACCESS_RUNS / f"freqdump_{w}_{layout}_N{strat['n']}{_seed_suffix()}.csv"
        return _resident_pages(_require_hotset(src))
    if kind == "slru":                # 2f: whole resident working set
        src = SLRU_RUNS / f"hotpages_{w.lower()}{SLRU_SUFFIX[layout]}{_seed_suffix()}.csv"
        return _resident_pages(_require_hotset(src))
    if kind in ("learned_markov", "frequency"):
        # Held-out transition baseline (learned_markov: hotset from the model's expected-visit
        # scores) or its analysis twin (frequency: hotset from raw page-visit counts). Both are
        # keyed by the TEST seed being measured (master == seed 1). No-leakage is enforced against
        # the sidecar metadata's train_seeds -- never measure a seed the model trained on.
        test = SEED if SEED is not None else 1
        src = ACCESS_RUNS / f"{kind}_{w}_{layout}_N{strat['n']}_test{test}.csv"
        meta = ACCESS_RUNS / f"learned_markov_{w}_{layout}_N{strat['n']}_test{test}.meta.json"
        if meta.exists():
            import json as _json
            tr = _json.loads(meta.read_text()).get("train_seeds", [])
            if test in tr:
                sys.exit(f"{kind}: LEAKAGE -- test seed {test} in train_seeds {tr}")
        return _resident_pages(_require_hotset(src))
    if kind == "whole":               # every page of the file, no profile
        return set(classify)
    if kind == "lp":                  # libprefetch-style: CONTENT == 2f_slru resident set;
        # the strategy's delivery order (strat["order"]) is applied later, in build_hotset,
        # NOT here -- selection and delivery are kept strictly separate.
        src = SLRU_RUNS / f"hotpages_{w.lower()}{SLRU_SUFFIX[layout]}{_seed_suffix()}.csv"
        return _resident_pages(_require_hotset(src))
    raise ValueError(f"unknown strategy kind: {kind}")


LP_SHUF_SEED = 424242    # deterministic shuffle seed for the lp_shuf delivery-order control

def build_hotset(pages, classify, dest, order="offset", seed=None):
    """Write warmer-format hotset (page_number,file_offset).

    `order` controls ONLY the LINE ORDER, which is exactly the warmer's pread
    delivery order (warmer.c reads the CSV line-by-line). It never changes WHICH
    pages are written -- selection and delivery are strictly separated (paper
    Sec 4.2), so hotset CONTENT and its checksum are order-invariant.
      offset       (default) ascending file offset -- the historical behavior,
                   byte-for-byte identical to before (every non-lp caller uses this)
      offset-desc  descending (direction-insensitivity control)
      shuffle      deterministic seeded permutation that destroys offset locality
                   (the lp_shuf control; seed logged to stderr for reproducibility)
    """
    frozen_hotsets.no_generation("build_hotset")
    rows = [(classify[pn][1], pn) for pn in pages if pn in classify]
    if order == "offset":
        rows.sort()
    elif order == "offset-desc":
        rows.sort(reverse=True)
    elif order == "shuffle":
        rows.sort()                              # canonicalize first so the shuffle is
        random.Random(seed).shuffle(rows)        # reproducible regardless of set iteration
        sys.stderr.write(f"  lp_shuf: shuffled {len(rows)} rows seed={seed} -> {Path(dest).name}\n")
    else:
        raise ValueError(f"unknown hotset delivery order: {order!r}")
    with open(dest, "w", newline="") as f:
        f.write("page_number,file_offset\n")
        for off, pn in rows:
            f.write(f"{pn},{off}\n")
    return len(rows)


# ------------------------------------------------------------------------- execution
def write_deliver_script(workdir, db, hotset, method, sleep_ms=0, delivery=None):
    """Tiny post-cold-script that warms <hotset> via <method> (paths baked in).

    delivery=None (default) emits the byte-identical script every batch up to
    unified_v4 used. A dict {"mode":..., "chunk_pages":...} instead adds the
    warmer's WARM_DELIVERY/WARM_CHUNK_PAGES knobs for the coalesced-hint arms:
    one posix_fadvise(WILLNEED) per contiguous range, optionally re-cut to
    chunk_pages so each hint fits the kernel's readahead window. Measured on this
    host: a single hint delivers only min(range_pages, read_ahead_kb/page_size)
    pages, so an uncapped bulk hint under-delivers and a 32-page-chunked one does
    not (see pipeline/engine/prefetch_warmer/src/warmer.c).

    sleep_ms>0 (fadvise arm only): sleep that many ms AFTER the async madvise/fadvise
    hints are issued but BEFORE the harness measures the first query, so kernel readahead
    gets time to land. This is the S5 intermediate delivery point between the tight-timing
    lower bound (sleep=0, async readahead has no time) and the pread oracle upper bound. The
    sleep is wall-time the app would spend on other work between prefetch and first query; it
    is NOT counted in deliver_us (the warmer self-times) nor in fq, so e2e_warm is unaffected."""
    fd, path = tempfile.mkstemp(prefix=f"deliver_{method}_", suffix=".sh", dir=workdir)
    warmer_cmd = (f'{shlex.quote(str(WARMER))} '
                  f'{shlex.quote(str(db))} {shlex.quote(str(hotset))} {PAGE_SIZE}')
    env = f"WARM_METHOD={method}"
    if delivery is not None:
        env += (f" WARM_DELIVERY={delivery['mode']}"
                f" WARM_CHUNK_PAGES={delivery['chunk_pages']}")
    with os.fdopen(fd, "w") as f:
        f.write("#!/bin/sh\n")
        if method == "fadvise" and sleep_ms > 0:
            # warmer first (emits open_us/deliver_us on stderr), then let readahead land.
            f.write(f'{env} {warmer_cmd}\n')
            f.write(f'sleep {sleep_ms / 1000.0:.3f}\n')
        else:
            f.write(f'{env} exec {warmer_cmd}\n')
    os.chmod(path, 0o755)
    return path


def cpu_flag(cpu):
    """The harness's --cpu flag. The harness pins itself with sched_setaffinity, which can leave
    the mask it inherited, so a core outside the CPUs the bench lock reserves (bench_lock.sh's
    CPUS= line, 8-15) would measure on a CPU another process may use; such a core stops the run
    here, whatever mask this process has. -1 = no pin."""
    allowed = bench_lock.lock_cpus()
    if cpu >= 0 and cpu not in allowed:
        sys.exit(f"{os.path.basename(sys.argv[0])}: --cpu {cpu} is outside bench_lock.sh's CPUs "
                 f"{sorted(allowed)}; the harness would run on a CPU the bench lock does not reserve.")
    return ["--cpu", str(cpu)]


_HARNESS_SHA = {}
_DISK = []


def _db_disk_dir():
    """/sys/block/<disk> of the whole disk that holds the default database, or None."""
    try:
        st = os.stat(DBS["orig"])
        dev = Path(f"/sys/dev/block/{os.major(st.st_dev)}:{os.minor(st.st_dev)}").resolve()
        return dev if (dev / "device").exists() else dev.parent   # a partition: its disk is the parent
    except (OSError, KeyError):
        return None


def _db_disk():
    """Model and firmware of the disk that holds the default database."""
    if not _DISK:
        dev = _db_disk_dir()
        try:
            read = lambda f: (dev / "device" / f).read_text().strip()
            _DISK.append(f"{dev.name}:{read('model')}:{read('firmware_rev')}".replace(" ", "_"))
        except (OSError, TypeError):
            _DISK.append("unknown")
    return _DISK[0]


def _db_read_ahead_kb():
    """read_ahead_kb of that disk, read at every call: env.sh may change it during a batch. It sets
    the largest WILLNEED hint the kernel fully delivers (read_ahead_kb * 1024 / 4096 pages)."""
    dev = _db_disk_dir()
    try:
        return (dev / "queue" / "read_ahead_kb").read_text().strip()
    except (OSError, TypeError):
        return "unknown"


def system_fingerprint(cpu=-1):
    """Host, kernel release, CPU microcode (of the pinned core), the database's disk (model and
    firmware) and the harness build, recorded with every run so that a change of machine, kernel,
    microcode, disk or binary between batches (for example between #4's calibration and the final
    batch) shows in the data. unified_v7 recorded none of host, microcode or disk model."""
    core = cpu if cpu is not None and cpu >= 0 else 0
    try:
        mc = Path(f"/sys/devices/system/cpu/cpu{core}/microcode/version").read_text().strip()
    except OSError:
        mc = "unknown"
    if BH not in _HARNESS_SHA:
        try:
            _HARNESS_SHA[BH] = hashlib.sha256(Path(BH).read_bytes()).hexdigest()[:16]
        except OSError:
            _HARNESS_SHA[BH] = "missing"
    return {"host": os.uname().nodename, "kernel": os.uname().release, "microcode": mc,
            "disk": _db_disk(), "read_ahead_kb": _db_read_ahead_kb(), "harness": _HARNESS_SHA[BH],
            "loadavg": cpu_guard._loadavg(cpu_guard.PROC)}


def write_fingerprint(outdir, label, cpu=-1):
    """Append one fingerprint line to <outdir>/fingerprint.txt (for outputs without a row per run)."""
    Path(outdir).mkdir(parents=True, exist_ok=True)
    with open(Path(outdir) / "fingerprint.txt", "a") as f:
        f.write(f"{label} {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} "
                + " ".join(f"{k}={v}" for k, v in system_fingerprint(cpu).items()) + "\n")


def _load_script(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


bench_lock = _load_script("bench_lock_held")
cpu_guard = _load_script("cpu_guard")
frozen_hotsets = _load_script("frozen_hotsets")


def require_bench_lock():
    """Measuring commands run only under scripts/bench_lock.sh. The lock counts as held when the
    inherited fd 9 is the lock file and the kernel lists bench_lock.sh's FLOCK on that fd, and the
    process must have started (START_CPUS) inside bench_lock.sh's CPU set
    (scripts/bench_lock_held.py, which says what this cannot tell apart); `bench_lock.sh --status`
    cannot tell the holder from anyone else. Each subcommand calls this after its planning-only
    exits (--list, --dry-run, --regen-hotsets without --yes) and before its first directory,
    environment pin, cache drop or harness run, so it never runs inside a timed section."""
    reason = bench_lock.refusal(START_CPUS)
    if reason:
        prog = os.path.basename(sys.argv[0])
        sys.exit(f"{prog}: {reason}; run it as scripts/bench_lock.sh python3 {prog} ...")


def _harness_hardening(args):
    """Flags every measurement run carries: read-only open, F8 assert, freq ramp, and
    self-pinning to one core (harness sched_setaffinity, so the warmed core == op[0]'s core
    without depending on an external taskset wrapper)."""
    return ["--readonly", "--require-read-first",
            "--warm-cpu-ms", str(args.warm_cpu_ms)] + cpu_flag(args.cpu)


def _mem_prefix(args):
    """RAM-pressure: run the harness inside a transient user-scope cgroup with a memory cap
    (systemd-run --user --scope, no root needed). 'none' => unconfined. Used for fig 06."""
    spec = getattr(args, "mem_limit", "none")
    if not spec or spec == "none":
        return []
    return ["systemd-run", "--user", "--scope", "-q",
            "-p", f"MemoryMax={spec}", "-p", "MemorySwapMax=0", "--"]


def _sys_load():
    """(loadavg_1m, MemAvailable_kB) captured at call time; '' on failure."""
    load = mem = ""
    try:
        load = open("/proc/loadavg").read().split()[0]
    except OSError:
        pass
    try:
        for ln in open("/proc/meminfo"):
            if ln.startswith("MemAvailable"):
                mem = ln.split()[1]
                break
    except OSError:
        pass
    return load, mem


def _has_first_query(r):
    return parse_metrics(r.stderr + "\n" + r.stdout)["first_query_us"] is not None


def _harness(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=300)


def run_one(db, workload, hotset, method, recdir, args, use_drop_caches=True, delivery=None, tag="", load_retry=0):
    """One harness invocation for one arm; returns parsed metrics, None on failure, or
    cpu_guard.LOAD_VOID when the load guard (scripts/cpu_guard.py) voids the run: load_before
    (the harness is not run) or load_during. A void goes to <recdir>/load_void.tsv with tag, which names the run. The metrics
    carry the load record under "guard"."""
    deliver = write_deliver_script(recdir, db, hotset, method,
                                   sleep_ms=getattr(args, "deliver_sleep_ms", 0),
                                   delivery=delivery)
    cmd = _mem_prefix(args) + [str(BH), "--db", str(db), "--workload", str(workload),
           "--output", str(Path(recdir) / "ops.csv"),
           "--record-dir", str(recdir),
           "--cold-advice", "dontneed",
           "--post-cold-script", deliver,
           "--verify-hotset", str(hotset)] + _harness_hardening(args)
    if use_drop_caches:
        cmd += ["--drop-caches-script", DROP_CACHES]
    try:
        r, guard = cpu_guard.guarded(lambda: _harness(cmd), recdir, "run_one", tag, load_retry, ok=_has_first_query)
        if guard["void_reason"]:
            return cpu_guard.void_outcome(r, guard)
        m = parse_metrics(r.stderr + "\n" + r.stdout)
        if m["first_query_us"] is None:
            sys.stderr.write(f"  WARN no first_query in output:\n{r.stderr[-400:]}\n")
            return None
        m["guard"] = guard
        return m
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        sys.stderr.write(f"  ERROR {e}\n")
        return None
    finally:
        try:
            os.unlink(deliver)
        except OSError:
            pass
        _discard_records(recdir, args)


def _discard_records(recdir, args):
    """--discard-records: delete the harness's per-run records (ops-N.csv, about 3 MB, and
    run-*.log) as soon as it returns. `run` parses every metric from the harness output and
    never reads them back, and kept they fill the NVMe it measures: unified_v7 attempts 1
    and 2 wrote about 16 GB per seed, and cold reads stalled for milliseconds once the drive
    had absorbed a few hours of it. Deleted within a second, the data never leaves the page
    cache."""
    if not getattr(args, "discard_records", False):
        return
    for pattern in ("ops*.csv", "run-*.log", "run-*.memstat.csv"):
        for p in Path(recdir).glob(pattern):
            p.unlink(missing_ok=True)


def run_baseline(db, workload, recdir, args, verify_hotset=None, tag="", load_retry=0):
    """No-prefetch cold first-query = the improvement-% denominator.
    Drops caches, runs the workload with NO post-cold-script (nothing warmed).
    preproc=0, e2e=fq. A reference hotset is passed to --verify-hotset so the baseline
    also emits verify_cold_pct -> the SAME cold gate applies to the denominator (otherwise a
    warm baseline silently inflates every strategy's improvement-%); delivery_pct then
    reports what kernel readahead alone delivered. Gated and recorded like run_one."""
    cmd = _mem_prefix(args) + [str(BH), "--db", str(db), "--workload", str(workload),
           "--output", str(Path(recdir) / "ops.csv"),
           "--record-dir", str(recdir),
           "--cold-advice", "dontneed",
           "--drop-caches-script", DROP_CACHES] + _harness_hardening(args)
    if verify_hotset is not None:
        cmd += ["--verify-hotset", str(verify_hotset)]
    try:
        r, guard = cpu_guard.guarded(lambda: _harness(cmd), recdir, "run_baseline", tag, load_retry, ok=_has_first_query)
        if guard["void_reason"]:
            return cpu_guard.void_outcome(r, guard)
        m = parse_metrics(r.stderr + "\n" + r.stdout)
        if m["first_query_us"] is None:
            sys.stderr.write(f"  WARN no first_query (baseline):\n{r.stderr[-400:]}\n")
            return None
        m["guard"] = guard
        return m
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        sys.stderr.write(f"  ERROR baseline {e}\n")
        return None
    finally:
        _discard_records(recdir, args)


RAW_COLS = ["workload", "db", "strategy", "arm", "ra_kb", "rep", "warmup",
            "cold_pct", "delivery_pct", "first_query_us", "preproc_us",
            "open_us", "deliver_us", "parse_us", "ranges", "e2e_us", "e2e_warm_us",
            "avg_us", "majflt", "minflt", "load", "memavail_kb", "ts", "host", "kernel", "microcode", "disk", "read_ahead_kb", "harness",
            "loadavg", "load_retry", *cpu_guard.GUARD_FIELDS]


def raw_row(m, w, ly, strat, arm, rep, warmup, ra_kb, cpu, preproc_override=None, load_retry=0):
    """One raw.csv row (RAW_COLS) from run_one's or run_baseline's metrics."""
    preproc = preproc_override if preproc_override is not None else m["preproc_us"]
    fq = m["first_query_us"]
    if preproc_override is not None:           # baseline: no warmer ran
        open_us, deliver_us = 0.0, 0.0
    else:                                      # may be None on a pre-instrumentation warmer
        open_us, deliver_us = m.get("open_us"), m.get("deliver_us")
    e2e = (preproc + fq) if (preproc is not None and fq is not None) else None
    # warm-process / integrated model: handle already open -> drop cold open(db),
    # preproc = deliver only (~ static effective_first_query). The two-phase arms
    # bill reading the hotset to parse_us instead of deliver_us, while perpage keeps
    # it inside deliver_us, so add it back or the two mechanisms are charged unequally.
    parse_us = m.get("parse_us") or 0.0
    e2e_warm = (deliver_us + parse_us + fq) if (deliver_us is not None and fq is not None) else None
    load, mem = _sys_load()
    return {"workload": w, "db": ly, "strategy": strat, "arm": arm,
            "ra_kb": ra_kb, "rep": rep, "warmup": warmup,
            "cold_pct": _fmt(m["cold_pct"]), "delivery_pct": _fmt(m["delivery_pct"]),
            "first_query_us": _fmt(fq), "preproc_us": _fmt(preproc),
            "open_us": _fmt(open_us), "deliver_us": _fmt(deliver_us),
            "parse_us": _fmt(m.get("parse_us")), "ranges": _fmt(m.get("ranges")),
            "e2e_us": _fmt(e2e), "e2e_warm_us": _fmt(e2e_warm), "avg_us": _fmt(m["avg_us"]),
            "majflt": _fmt(m["majflt"]), "minflt": _fmt(m["minflt"]),
            "load": load, "memavail_kb": mem,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **system_fingerprint(cpu),
            "load_retry": load_retry, **m["guard"]}


# ------------------------------------------------------------------------ aggregation
def pctl(data, q):
    """qth percentile (0..100) by linear interpolation; safe for small n."""
    if not data:
        return None
    s = sorted(data)
    if len(s) == 1:
        return s[0]
    pos = (len(s) - 1) * q / 100.0
    lo = int(pos)
    frac = pos - lo
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * frac


def aggregate(raw_rows, summary_path, cold_pct_max=1.0):
    """Aggregate kept reps per (workload,db,strategy,arm). Rows whose cold check exceeds
    cold_pct_max are CONTAMINATED (cache wasn't cold) and excluded from the summary (F7/§3.3);
    they stay in raw.csv. p95 is suppressed when n<4 (meaningless on a tiny sample)."""
    groups = {}
    dropped = 0
    for row in raw_rows:
        if row["warmup"] == "1":
            continue
        cp = row.get("cold_pct", "")
        if cp not in ("", None) and float(cp) > cold_pct_max:
            dropped += 1
            continue
        key = (row["workload"], row["db"], row["strategy"], row["arm"])
        groups.setdefault(key, []).append(row)
    if dropped:
        sys.stderr.write(f"aggregate: excluded {dropped} contaminated row(s) "
                         f"(cold_pct>{cold_pct_max}) from summary\n")
    with open(summary_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["workload", "db", "strategy", "arm", "n", "ra_kb",
                    "fq_median", "fq_p95", "fq_min", "fq_stdev",
                    "delivery_pct_median", "preproc_us_median",
                    "open_us_median", "deliver_us_median",
                    "parse_us_median", "ranges_median",
                    "e2e_median", "e2e_warm_median", "cold_pct_max"])
        def _med(rows, col):
            v = [float(r[col]) for r in rows if r.get(col)]
            return f"{statistics.median(v):.2f}" if v else ""
        for key, rows in sorted(groups.items()):
            fq = [float(r["first_query_us"]) for r in rows if r["first_query_us"]]
            deliv = [float(r["delivery_pct"]) for r in rows if r["delivery_pct"]]
            cold = [float(r["cold_pct"]) for r in rows if r["cold_pct"]]
            w.writerow([*key, len(fq), rows[0]["ra_kb"],
                        f"{statistics.median(fq):.2f}" if fq else "",
                        f"{pctl(fq, 95):.2f}" if len(fq) >= 4 else "",
                        f"{min(fq):.2f}" if fq else "",
                        f"{statistics.pstdev(fq):.2f}" if len(fq) > 1 else "0",
                        f"{statistics.median(deliv):.1f}" if deliv else "",
                        _med(rows, "preproc_us"),
                        _med(rows, "open_us"), _med(rows, "deliver_us"),
                        _med(rows, "parse_us"), _med(rows, "ranges"),
                        _med(rows, "e2e_us"), _med(rows, "e2e_warm_us"),
                        f"{max(cold):.1f}" if cold else ""])


# --------------------------------------------------------------- regen / freeze (F7)
def capture_env_line(target):
    """Run env.sh (record-only is fine) and return its single ENV line."""
    try:
        r = subprocess.run(["sh", str(ENV_SH), str(target)],
                           capture_output=True, text=True, timeout=60)
        for ln in (r.stdout + r.stderr).splitlines():
            if ln.startswith("ENV"):
                return ln
    except (subprocess.SubprocessError, OSError):
        pass
    return "ENV (capture failed)"


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _resident_count(path):
    """Count is_resident==1 rows in a residency CSV; None if the file is absent."""
    real = resolve_pointer(path)
    if not Path(real).exists():
        return None
    n = 0
    with open(real, newline="") as f:
        for r in csv.DictReader(f):
            if r.get("is_resident", "0").strip() == "1":
                n += 1
    return n


def _backup_once(path):
    """Copy <path> content to <path>.orig.bak once (preserve original provenance, never clobber)."""
    bak = Path(str(path) + ".orig.bak")
    if bak.exists():
        return bak
    real = resolve_pointer(path)
    if Path(real).exists():
        shutil.copy2(real, bak)
        return bak
    return None


def regen_hotsets(args):
    """Cold-clear regeneration of the 2d/2e/2f residency inputs (F7).

    Only the base residency file (strategies/slru/runs/hotpages_{w}{suffix}.csv) carries legacy
    provenance:
      - 2f reads it directly; 2d reads it via the strategies/access symlink -> both auto-update.
      - 2e = resident-interior(base) U top-K-leaves(workload freq, deterministic) -> re-run gen_hotleaves.
    Step A drops the page cache full-machine (echo 3) once per (w,layout); gated behind --yes.
    """
    frozen_hotsets.no_generation("--regen-hotsets")
    wls = [x for x in args.workload.split(",") if x]
    layouts = [x for x in args.db.split(",") if x]
    ks = [int(x) for x in args.regen_k.split(",") if x]

    base_for = lambda w, ly: SLRU_RUNS / f"hotpages_{w.lower()}{SLRU_SUFFIX[ly]}{_seed_suffix()}.csv"
    hot2e_for = lambda w, ly, k: ACCESS_RUNS / f"hot2e_{w}_{ly}_K{k}{_seed_suffix()}.csv"

    print(f"# regen cold-clear hotsets  workloads={wls} layouts={layouts} K={ks}")
    print(f"{'cell':10} {'base file':28} {'old_resident':>12}")
    for w in wls:
        for ly in layouts:
            base = base_for(w, ly)
            print(f"{w+'/'+ly:10} {base.name:28} {str(_resident_count(base)):>12}")

    if not args.yes:
        print("\n[dry-run] --regen-hotsets without --yes: nothing dropped or overwritten.")
        print("  Step A (per cell): full-machine drop-caches -> run workload (cold-advice none,")
        print("                     mmap full, no prefetch) -> residency_checker snapshot.")
        print(f"  Step B (per cell x K={ks}): re-run gen_hotleaves.py with the new base.")
        print("  Originals are backed up to *.orig.bak; freeze manifest written to")
        print(f"  {FREEZE_PATH}. Re-run with --yes during the announced window.")
        return 0
    require_bench_lock()
    harness_cpu = cpu_flag(args.cpu)
    cpu_guard.pin_runner({args.cpu})

    # sanity: tools present
    for tool in (BH, RESIDENCY_CHECKER, GEN_HOTLEAVES):
        if not Path(tool).exists():
            sys.stderr.write(f"regen: missing required tool {tool}\n")
            return 1

    env_line = capture_env_line(DBS[layouts[0]])
    (Path(args.outdir)).mkdir(parents=True, exist_ok=True)
    workdir = Path(args.outdir) / "regen_work"
    workdir.mkdir(parents=True, exist_ok=True)
    sys.stderr.write(env_line + "\n")

    results = []   # (w, ly, kind, path, old, new)

    # --- Step A: cold-clear base residency ---
    for w in wls:
        for ly in layouts:
            base = base_for(w, ly)
            db, wl = DBS[ly], WORKLOADS[w]
            if not Path(db).exists():
                sys.stderr.write(f"  ERROR db missing: {db}\n"); continue
            old = _resident_count(base)
            _backup_once(base)
            try:
                subprocess.run([DROP_CACHES], check=True, timeout=120)
                subprocess.run(
                    [str(BH), "--db", str(db), "--workload", str(wl),
                     "--output", str(workdir / "warmup_ops.csv"),
                     "--record-dir", str(workdir / "warmup_rec"),
                     "--cold-advice", "none", "--mmap-size", str(Path(db).stat().st_size)] + harness_cpu,
                    capture_output=True, text=True, timeout=600, check=True)
                subprocess.run([str(RESIDENCY_CHECKER), str(db), str(resolve_pointer(base))],
                               capture_output=True, text=True, timeout=300, check=True)
            except (subprocess.SubprocessError, OSError) as e:
                sys.stderr.write(f"  ERROR Step A {w}/{ly}: {e}\n"); continue
            new = _resident_count(base)
            results.append((w, ly, "2f_base", base, old, new))
            sys.stderr.write(f"[regen-A] {w} {ly} {base.name}: resident {old} -> {new}\n")

    # --- Step B: 2e curated files (deterministic; no cache clear) ---
    for w in wls:
        for ly in layouts:
            base = base_for(w, ly)
            db, wl = DBS[ly], WORKLOADS[w]
            classify = resolve_pointer(CLASSIFY[ly])
            for k in ks:
                out = hot2e_for(w, ly, k)
                old2e = _resident_count(out)
                _backup_once(out)
                try:
                    subprocess.run(
                        [sys.executable, str(GEN_HOTLEAVES), str(db), str(classify),
                         str(resolve_pointer(base)), str(wl), str(k), str(out)],
                        capture_output=True, text=True, timeout=600, check=True, env=frozen_hotsets.child_env())
                except (subprocess.SubprocessError, OSError) as e:
                    sys.stderr.write(f"  ERROR Step B {w}/{ly}/K{k}: {e}\n"); continue
                new2e = _resident_count(out)
                results.append((w, ly, f"2e_K{k}", out, old2e, new2e))
                sys.stderr.write(f"[regen-B] {w} {ly} {out.name}: marked {old2e} -> {new2e}\n")

    if not results:
        sys.stderr.write("regen: nothing regenerated.\n")
        return 1

    # also freeze the upstream inputs that deterministically generate the structure-path
    # (layers_*) hotsets and feed 2e/2d: classify CSVs + workload files (threats audit gap).
    # --no-freeze skips this so a supplementary regen (e.g. one extra workload) does not
    # clobber the master A/B/C freeze manifest.
    if not getattr(args, "no_freeze", False):
        extra = [resolve_pointer(CLASSIFY[ly]) for ly in layouts]
        extra += [resolve_pointer(WORKLOADS[w]) for w in wls]
        _write_freeze(results, env_line, args, extra_files=extra)
    else:
        sys.stderr.write("regen: --no-freeze -> freeze manifest left unchanged\n")

    print("\n=== regen summary (old -> new resident/marked counts) ===")
    print(f"{'cell':22} {'file':32} {'old':>6} {'new':>6}")
    for w, ly, kind, path, old, new in results:
        print(f"{w+'/'+ly+'/'+kind:22} {Path(path).name:32} {str(old):>6} {str(new):>6}")
    return 0


def _write_freeze(results, env_line, args, extra_files=None):
    """Write the checksum-freeze manifest over every regenerated hotset plus the upstream
    inputs (classify CSVs, workload files) that generate the structure-path hotsets, deduped
    by real path."""
    FREEZE_PATH.parent.mkdir(parents=True, exist_ok=True)
    files, seen = [], set()
    candidates = [path for _, _, _, path, _, _ in results] + list(extra_files or [])
    for path in candidates:
        real = Path(resolve_pointer(path))
        if str(real) in seen or not real.exists():
            continue
        seen.add(str(real))
        files.append(real)
    lines = ["# freeze manifest (F7) -- sha256  <path-relative-to-repo-root>",
             f"# {env_line}",
             f"# regen workloads={args.workload} layouts={args.db} K={args.regen_k}"]
    for p in sorted(files):
        try:
            rel = p.relative_to(ROOT)
        except ValueError:
            rel = p
        lines.append(f"{_sha256(p)}  {rel}")
    FREEZE_PATH.write_text("\n".join(lines) + "\n")
    sys.stderr.write(f"froze {len(files)} files (hotsets + classify + workloads) -> {FREEZE_PATH}\n")


def verify_frozen(args):
    """Re-hash every file in the freeze manifest and diff against it (master-batch gate)."""
    if not FREEZE_PATH.exists():
        sys.stderr.write(f"verify-frozen: no manifest at {FREEZE_PATH}; run --regen-hotsets --yes first\n")
        return 1
    bad = n = 0
    for ln in FREEZE_PATH.read_text().splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        try:
            want, rel = ln.split(None, 1)
        except ValueError:
            continue
        n += 1
        real = Path(resolve_pointer(ROOT / rel))
        if not real.exists():
            sys.stderr.write(f"  MISSING {rel}\n"); bad += 1; continue
        got = _sha256(real)
        if got != want:
            sys.stderr.write(f"  CHANGED {rel}\n    want {want}\n    got  {got}\n"); bad += 1
    if bad:
        sys.stderr.write(f"verify-frozen: {bad}/{n} hotset(s) differ from freeze manifest\n")
        return 1
    sys.stderr.write(f"verify-frozen: OK, all {n} frozen hotsets match\n")
    return 0


# ----------------------------------------------------------------------- run subcommand
def _check_keys(kind, keys, registry):
    """Registry-keys-only: abort if any key is not a known db/workload key."""
    bad = [k for k in keys if k not in registry]
    if bad:
        sys.exit(f"unknown {kind}: {','.join(bad)} (known: {','.join(registry)})")


def resolve_strategy_checked(name):
    try:
        return resolve_strategy(name)
    except ValueError:
        names = ",".join(s["name"] for s in STRATEGIES)
        sys.exit(f"unknown strategy: {name} (known: {names}, layers_<N>, 2e_K<K>)")


def add_run_parser(sub):
    ap = sub.add_parser("run", help="strategy x workload x db matrix (default)",
                        description="Two-arm cold-start matrix runner.")
    ap.add_argument("--workload", default="A,B,C",
                    help="workload key(s): comma-list of A,B,C,Z (YD,YE are write/aging workloads -- use `churn`)")
    ap.add_argument("--db", default="orig,vacuum,ta", help="db key(s): comma-list of orig,vacuum,ta")
    ap.add_argument("--strategy", default=",".join(s["name"] for s in STRATEGIES),
                    help="strategy key(s): baseline auto-runs; layers_<N>, 2d, 2e_K<K>, 2f_slru")
    ap.add_argument("--pread-reps", type=int, default=5, help="oracle arm reps (bumped 3->5 so p95 is meaningful)")
    ap.add_argument("--async-reps", type=int, default=10)
    ap.add_argument("--async-win-reps", type=int, default=0,
                    help="coalesced fadvise arm, each hint cut to the readahead window "
                         f"({READAHEAD_WINDOW_PAGES} pages); 0 = arm off (default)")
    ap.add_argument("--async-bulk-reps", type=int, default=0,
                    help="coalesced fadvise arm, one uncapped hint per contiguous range "
                         "(the naive whole-range WILLNEED); 0 = arm off (default)")
    ap.add_argument("--discard-records", action="store_true",
                    help="delete the harness's per-run ops/log records after each run "
                         "(they are never read back and otherwise fill the measured disk)")
    ap.add_argument("--populate-reps", type=int, default=0,
                    help="synchronous MAP_POPULATE of the whole file (whole_file strategy "
                         "only); 0 = arm off (default)")
    ap.add_argument("--baseline-reps", type=int, default=10, help="no-prefetch baseline reps per (workload,db)")
    ap.add_argument("--no-baseline", action="store_true", help="skip the no-prefetch baseline arm")
    ap.add_argument("--outdir", default=str(ROOT / "results/main"))
    ap.add_argument("--seed", type=int, default=None,
                    help="run against seed-N workload variants (workloads/workload_<k>_<N>.txt); "
                         "default outdir -> results/seeds/seedNN, per-seed hotsets + freeze manifest")
    ap.add_argument("--ra-kb", type=int, default=128, help="read_ahead_kb to pin via env.sh")
    ap.add_argument("--deliver-sleep-ms", type=int, default=0,
                    help="S5 intermediate delivery point: sleep this many ms after the async "
                         "(fadvise) warmer, before first query, so kernel readahead can land "
                         "(0=tight-timing lower bound; pread arm=upper bound). fadvise arm only.")
    ap.add_argument("--cpu", type=int, default=2, help="core the harness pins itself to via sched_setaffinity; must be one of "
                         "bench_lock.sh's CPUs (8-15), else the run stops (-1 = no pin)")
    ap.add_argument("--warm-cpu-ms", type=int, default=10, help="busy-spin the pinned core this long before op[0]")
    ap.add_argument("--mem-limit", default="none", help="RAM-pressure: run harness in a systemd --user scope with MemoryMax (e.g. 20M); 'none'=unconfined")
    ap.add_argument("--cold-pct-max", type=float, default=1.0, help="exclude cells whose cold check exceeds this %% from summary")
    ap.add_argument("--no-pin-env", action="store_true", help="skip env.sh (still records)")
    ap.add_argument("--dry-run", action="store_true", help="print the plan + sample cmd, run nothing")
    ap.add_argument("--list", action="store_true", help="list cells and exit")
    ap.add_argument("--regen-hotsets", action="store_true",
                    help="cold-clear regen of 2d/2e/2f residency inputs (F7); dry-run unless --yes")
    ap.add_argument("--regen-k", default="10,500", help="K values for 2e regen (matrix uses 10,500)")
    ap.add_argument("--no-freeze", action="store_true", help="--regen-hotsets: don't rewrite the freeze manifest (supplementary regen)")
    ap.add_argument("--yes", action="store_true",
                    help="actually perform --regen-hotsets (full-machine drop-caches per cell)")
    ap.add_argument("--verify-frozen", action="store_true",
                    help="re-hash hotsets against the freeze manifest and exit (master-batch gate)")
    ap.set_defaults(func=cmd_run)


def cmd_run(args):
    apply_seed(args)          # --seed N: repoint workloads/outdir/freeze/hotsets (no-op if unset)
    if args.verify_frozen:
        return verify_frozen(args)
    if args.regen_hotsets:
        return regen_hotsets(args)

    wls = [x for x in args.workload.split(",") if x]
    layouts = [x for x in args.db.split(",") if x]
    _check_keys("workload", wls, WORKLOADS)
    _check_keys("db", layouts, DBS)
    strats = [resolve_strategy_checked(x) for x in args.strategy.split(",") if x]
    cells = [(w, ly, s) for w in wls for ly in layouts for s in strats]

    if args.list:
        for w, ly, s in cells:
            print(f"{w:2} {ly:6} {s['name']}")
        nwl = len({(w, ly) for w, ly, _ in cells})
        base = "" if args.no_baseline else f" + {nwl} baseline cells"
        print(f"\n{len(cells)} cells x 2 arms (pread/async){base}; "
              f"pread {args.pread_reps} reps, async {args.async_reps} reps (+1 warmup each)")
        return

    if not args.dry_run:
        require_bench_lock()
        cpu_flag(args.cpu)
        cpu_guard.pin_runner({args.cpu})
    outdir = Path(args.outdir)
    workdir = outdir / "work"
    if not args.dry_run:
        workdir.mkdir(parents=True, exist_ok=True)

    # capture / pin environment once
    env_line = "ENV (not captured: dry-run)"
    ra_kb = args.ra_kb
    if not args.dry_run:
        try:
            ev = os.environ.copy()
            ev["RA_KB"] = str(args.ra_kb)
            cmd = ["sh", str(ENV_SH)] if args.no_pin_env else ["sh", str(ENV_SH), str(DBS[layouts[0]])]
            r = subprocess.run(cmd, capture_output=True, text=True, env=ev, timeout=60)
            for ln in (r.stdout + r.stderr).splitlines():
                if ln.startswith("ENV"):
                    env_line = ln
            (outdir / "env.txt").write_text(env_line + "\n")
            m = re.search(r"ra_kb=(\d+)", env_line)
            if m:
                ra_kb = int(m.group(1))
        except (subprocess.SubprocessError, OSError) as e:
            sys.stderr.write(f"env.sh failed ({e}); recording ra_kb={args.ra_kb} unpinned\n")
        sys.stderr.write(env_line + "\n")

    # pre-build hotsets per cell (frozen inputs; reused across reps/arms)
    hotsets = {}
    classify_cache = {}
    for w, ly, s in cells:
        dest = workdir / f"hotset_{w}_{ly}_{s['name']}.csv"
        if frozen_hotsets.active():      # the final batch: the frozen file, at the path a built one has
            hotsets[(w, ly, s["name"])] = (None, frozen_hotsets.count(dest)) if args.dry_run else (dest, frozen_hotsets.install(dest))
            continue
        classify = classify_cache.get(ly) or classify_cache.setdefault(ly, load_classify(ly))
        pages = select_pages(s, w, ly, classify)
        if args.dry_run:
            hotsets[(w, ly, s["name"])] = (None, len(pages))
            continue
        if s["kind"] == "lp":            # libprefetch-style arms carry a delivery order
            npg = build_hotset(pages, classify, dest, order=s["order"], seed=s.get("seed"))
        else:                            # every other kind: unchanged (offset-sorted, bit-identical)
            npg = build_hotset(pages, classify, dest)
        if npg == 0:
            sys.stderr.write(f"  WARN empty hotset for {w}/{ly}/{s['name']} "
                             f"-> verify_cold_pct won't emit, cold gate skipped\n")
        hotsets[(w, ly, s["name"])] = (dest, npg)

    # baseline reference hotset per (workload,layout) = ALL db pages, used only for the
    # baseline's --verify-hotset so the denominator gets the same cold_pct gate as the arms.
    ref_hotsets = {}
    if not args.dry_run and not args.no_baseline:
        for w, ly in dict.fromkeys((w, ly) for w, ly, _ in cells):
            classify = classify_cache.get(ly) or classify_cache.setdefault(ly, load_classify(ly))
            ref = workdir / f"refhotset_{ly}.csv"
            if not ref.exists() and frozen_hotsets.active():
                frozen_hotsets.install(ref)
            elif not ref.exists():
                build_hotset(set(classify.keys()), classify, ref)
            ref_hotsets[(w, ly)] = ref

    # arm = how the pages are delivered (strategy = which pages). The two coalesced
    # arms answer the "why not one bulk posix_fadvise(WILLNEED)?" question: async_bulk
    # is that naive version, async_win re-cuts each range to the kernel's readahead
    # window so the hints actually land. Both default to 0 reps, so every pre-existing
    # invocation keeps the exact (pread, async) matrix it had. Built before the dry-run
    # exit so --dry-run reports the real arm list and trips the lp guard below.
    arms = [("pread", args.pread_reps), ("async", args.async_reps),
            ("async_win", args.async_win_reps), ("async_bulk", args.async_bulk_reps),
            ("populate", args.populate_reps)]
    arms = [(a, k) for a, k in arms if k > 0 or a in ("pread", "async")]
    # populate maps the whole file whatever the hotset says, so on any other strategy it
    # would silently measure the whole file under that strategy's name.
    partial = sorted({s["name"] for _w, _ly, s in cells if s["kind"] != "whole"})
    if args.populate_reps > 0 and partial:
        sys.exit(f"refusing to run the populate arm with {partial}: MAP_POPULATE maps the "
                 f"whole file, so only whole_file is meaningful under it.")
    # lp_* differ from 2f_slru ONLY in pread delivery order, and the coalesce path
    # sorts offsets -- which would silently turn lp_shuf into lp_sorted. Fail loud
    # rather than publish two identical arms under different names.
    coalesced = [a for a, k in arms if a.startswith("async_")]
    lp_cells = sorted({s["name"] for _w, _ly, s in cells if s["kind"] == "lp"})
    if coalesced and lp_cells:
        sys.exit(f"refusing to run {lp_cells} with coalesced arm(s) {coalesced}: "
                 f"coalescing sorts offsets and destroys the delivery order these "
                 f"strategies exist to measure. Run them in their own invocation "
                 f"(--async-win-reps 0 --async-bulk-reps 0), as tools/archive/run_unified_v5.sh does.")

    if args.dry_run:
        print(env_line)
        nwl = len({(w, ly) for w, ly, _ in cells})
        base = "" if args.no_baseline else f" + {nwl} baseline cells"
        arm_names = [a for a, _k in arms]
        print(f"\n{len(cells)} cells x {len(arms)} arms{base}. plan:")
        if not args.no_baseline:
            for w, ly in dict.fromkeys((w, ly) for w, ly, _ in cells):
                print(f"  {w} {ly:6} {'baseline':10} hotset=0 pages   arm=[baseline] (no prefetch)")
        for w, ly, s in cells:
            _, npg = hotsets[(w, ly, s["name"])]
            print(f"  {w} {ly:6} {s['name']:10} hotset={npg} pages  arms={arm_names}")
        w, ly, s = cells[0]
        print("\nsample command (async arm, one rep):")
        print(f"  {BH} --db {DBS[ly]} --workload {WORKLOADS[w]} \\")
        print(f"    --cold-advice dontneed --drop-caches-script {DROP_CACHES} \\")
        print(f"    --post-cold-script <tmp: WARM_METHOD=fadvise warmer DB hotset {PAGE_SIZE}> \\")
        print(f"    --verify-hotset <hotset_{w}_{ly}_{s['name']}.csv>")
        base_note = "off" if args.no_baseline else f"{args.baseline_reps}+1warmup per (w,layout)"
        arm_reps = ", ".join(f"{a} {k}+1warmup" for a, k in arms)
        print(f"\nreps: {arm_reps}, baseline {base_note}, rep-major.")
        print(f"hardening: pin cpu={args.cpu} (sched_setaffinity), warm-cpu-ms={args.warm_cpu_ms}, "
              f"readonly+require-read-first, cold-pct-max={args.cold_pct_max}.")
        return

    # baseline = per (workload,layout), strategy-independent -> dedupe the cell list
    wl_layouts, seen_wl = [], set()
    for w, ly, _s in cells:
        if (w, ly) not in seen_wl:
            seen_wl.add((w, ly)); wl_layouts.append((w, ly))
    baseline_keep = 0 if args.no_baseline else args.baseline_reps
    max_keep = max([k for _a, k in arms] + [baseline_keep])
    raw_rows = []
    raw_path = outdir / "raw.csv"
    # ts is wall-clock at emit: this batch spans hours, so drift across the window has
    # to be measurable after the fact rather than assumed small. parse_us/ranges are
    # empty on the per-page arms, which do not emit them.
    rawf = open(raw_path, "w", newline="")
    rw = csv.DictWriter(rawf, fieldnames=RAW_COLS)
    rw.writeheader()

    def emit(m, w, ly, strat, arm, rep, warmup, preproc_override=None, load_retry=0):
        row = raw_row(m, w, ly, strat, arm, rep, warmup, ra_kb, args.cpu, preproc_override, load_retry)
        rw.writerow(row); rawf.flush(); raw_rows.append(row)
        sys.stderr.write(
            f"[rep{rep} {'warm' if warmup=='1' else 'keep'}] {w} {ly} "
            f"{strat} {arm}: fq={m['first_query_us']} delivery={m['delivery_pct']} cold={m['cold_pct']}\n")

    # Jobs in rep-major order (outer rep, inner cells: spreads slow machine drift across cells).
    # run_passes runs them in that order, then retries the ones the load guard voided in later
    # passes, so a retried run's row comes after the rows of the pass it was voided in; its
    # load_retry column says how often it was retried (0 = first attempt).
    jobs = []
    for rep in range(1, 1 + max_keep + 1):   # rep 1 = warmup (dropped in aggregate)
        warmup = "1" if rep == 1 else "0"
        # baseline (no-prefetch denominator), once per (workload,layout)
        if not args.no_baseline and rep <= 1 + baseline_keep:
            for w, ly in wl_layouts:
                recdir = workdir / f"rec_baseline_{w}_{ly}"
                recdir.mkdir(exist_ok=True)
                jobs.append((functools.partial(run_baseline, DBS[ly], WORKLOADS[w], recdir, args,
                                               verify_hotset=ref_hotsets.get((w, ly)),
                                               tag=f"{w}/{ly}/baseline/baseline/rep{rep}"),
                             (w, ly, "baseline", "baseline", rep, warmup), {"preproc_override": 0.0}))
        for w, ly, s in cells:
            hotset, npg = hotsets[(w, ly, s["name"])]
            db, wl = DBS[ly], WORKLOADS[w]
            recdir = workdir / f"rec_{w}_{ly}_{s['name']}"
            recdir.mkdir(exist_ok=True)
            for arm, keep in arms:
                if rep > 1 + keep:
                    continue
                method = arm if arm in ("pread", "populate") else "fadvise"
                jobs.append((functools.partial(run_one, db, wl, hotset, method, recdir, args,
                                               delivery=ARM_DELIVERY.get(arm),
                                               tag=f"{w}/{ly}/{s['name']}/{arm}/rep{rep}"),
                             (w, ly, s["name"], arm, rep, warmup), {}))
    voided = cpu_guard.run_passes(jobs, lambda job, retry: job[0](load_retry=retry),
                                  lambda job, m, retry: emit(m, *job[1], load_retry=retry, **job[2]))
    for job in voided:
        sys.stderr.write(f"  VOID FOR GOOD after {cpu_guard.MAX_LOAD_RETRIES} retries: {job[1]}\n")
    rawf.close()

    aggregate(raw_rows, outdir / "summary.csv", cold_pct_max=args.cold_pct_max)
    sys.stderr.write(f"\ndone. raw={raw_path}  summary={outdir/'summary.csv'}\n")
    return 0


def _fmt(x):
    return "" if x is None else (f"{x:.2f}" if isinstance(x, float) else str(x))


# ------------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(
        prog="run_experiment.py",
        description="Unified cold-start experiment runner (single entry point). "
                    "Subcommands: run (default) / churn / aging / cadence.")
    sub = ap.add_subparsers(dest="cmd")
    add_run_parser(sub)
    # churn/cadence live in their own modules (they import this one) -> lazy import here
    # to register their subparsers without a circular import at load time.
    import churn, cadence
    churn.add_parser(sub)
    churn.add_aging_parser(sub)
    cadence.add_parser(sub)

    argv = sys.argv[1:]
    known = {"run", "churn", "aging", "cadence"}
    if not argv or (argv[0] not in known and argv[0] not in ("-h", "--help")):
        argv = ["run"] + argv          # `run` is the default subcommand
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main() or 0)
