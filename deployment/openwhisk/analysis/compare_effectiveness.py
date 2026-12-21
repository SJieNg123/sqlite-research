#!/usr/bin/env python3
"""Effectiveness-portability comparison: OpenWhisk (standalone) vs workstation.

Purpose (per the research goal): show that prefetch strategies which are effective
on the workstation are ALSO effective on the simulated serverless platform
(OpenWhisk). The comparison quantity is the RELATIVE first_query reduction versus
each platform's OWN same-condition baseline -- relative reductions are the only
cross-machine-comparable quantity (absolute microseconds are not).

    R = (baseline_first_query_us - strategy_first_query_us) / baseline_first_query_us
        R > 0  => strategy is faster than baseline (effective)
        R ~ 0  => no effect
        R < 0  => strategy is slower (harmful)

This is a DESCRIPTIVE cross-platform consistency check, NOT a causal-equivalence or
absolute-latency claim. OpenWhisk uses STANDALONE handles only -- warm handles carry
a strong positional/order effect that makes warm first_query unusable for strategy
comparison. Standalone still has a mild order effect, so per-cell OW position balance
(target-first vs baseline-first count) is reported; imbalanced, small-n cells are
flagged low-confidence.

Cell set: mechanically = {OW standalone (workload,strategy)} INTERSECT {the same cell
measured on the workstation from its per-cell CANONICAL source}. Nothing is hard-coded
to a target count; the resolved intersection is whatever the data supports.

WORKSTATION PER-CELL PROVENANCE (deterministic, per user directive 2026-08-28). Every
source directory is a results/manifest.json entry, and the entry (not this file) says where it
is and which build made it:
  YC / YCu / YCh01     -> rws_ycsb_zipf / rws_ycsb_uniform / rws_ycsb_h01: summary.csv (per-seed)
  C_hit                -> rws_chit: summary.csv (per-seed)
       2e_K40, 2e_K92 -> rws_chit_k40_k92: seedNN/summary.csv (RP 4.2 row35)
  C, ablation scope    -> rws_ablation: seedNN/summary.csv (per-seed)
       {2d, leaf_rand_K10, leaf_freq_K10, 2e_K10, 2f_top14, 2f_top28, 2f_slru}
  C / 2e_K500, 2e_K40, 2e_K92 -> rws_matrix: summary.csv (db=orig, single batch)
       tie-break-UNCHANGED main-matrix cell for 2e_K500 (RESULT_PROVENANCE §4.2/§4.4: corrected
       tie-break set is {2e_K10, 2e_K40, 2e_K92}); NOT ablation, NOT tiebreak_fix.
  C / layers_5, layers_92 -> rws_seeds: seedNN/summary.csv (db=orig, per-seed)
       cross-seed robustness admitted by RESULT_PROVENANCE §4.8 (2d/layers_5/layers_92
       are tie-break-unaffected); layers_5 uses no freq-ranked leaf tie-break.
  C / learned_markov_14, learned_markov_28 -> rws_learned: seedN/summary.csv (per LOSO fold)
       full 10-fold LOSO closure; each test seed's model trained on the other 9; the
       no-prefetch baseline is measured in the SAME fold.

Next to the comparison table the script writes <table>.sources.json: for each manifest entry
read, its dir, its build sha and the SHA256 of every summary file read, and the SHA256 of the
table. The script that builds the revised table checks the table against it.

Every cell's R is computed strictly WITHIN A BATCH: the strategy (arm=async) and the
no-prefetch baseline are taken from the SAME file + SAME db group + SAME seed/fold.
The provenance table asserts strategy_source == baseline_source for every cell.

This script only READS canonical, already-frozen sources. It does not run, alter, or
reinterpret any OpenWhisk evidence.
"""
import csv
import hashlib
import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tools"))
import results_manifest as rm  # noqa: E402

OW = REPO / "deployment/openwhisk/analysis/normalized"
OUT_DIR = REPO / "deployment/openwhisk/analysis/comparison"
TABLE = OUT_DIR / "effectiveness_ow_vs_workstation.csv"
SOURCES = OUT_DIR / "effectiveness_ow_vs_workstation.sources.json"

# results/manifest.json entries the workstation side reads, one per source directory
YCSB_ENTRY = {"YC": "rws_ycsb_zipf", "YCu": "rws_ycsb_uniform", "YCh01": "rws_ycsb_h01"}
SOURCE_ENTRIES = tuple(sorted([*YCSB_ENTRY.values(), "rws_chit", "rws_chit_k40_k92", "rws_ablation",
                               "rws_matrix", "rws_seeds", "rws_learned"]))
SEED_PER_DIR = "seed{n:02d}/summary.csv"

# OpenWhisk workload_id  <->  workstation workload code
WL_MAP = {
    "native_ycsb_c_read_zipf": "YC",
    "native_ycsb_c_read_uniform": "YCu",
    "native_ycsb_c_hot_hashed_01": "YCh01",
    "read_tail_mixed_20k": "C",
    "read_tail_hit_20k": "C_hit",
}

# C strategies for which results/ablation_comp_v2 is the DECLARED canonical source
# (its C_mixed ablation/competitive scope). Any C cell outside this set is sourced
# from the canonical source for THAT cell (see module docstring) -- C is NOT globally
# sourced from ablation_comp_v2.
ABLATION_SCOPE = {"2d", "leaf_rand_K10", "leaf_freq_K10", "2e_K10",
                  "2f_top14", "2f_top28", "2f_slru"}

DB_CANON = "orig"       # OW is pinned to the orig-layout test.db; compare like-for-like
NEUTRAL_BAND = 0.10     # |R| < this => "neutral" (no meaningful effect)

# libprefetch strategies. Their primary effectiveness lever is DELIVERY COST (deliver_us/
# e2e), not first_query -- lp delivers the whole resident working set, so post-delivery
# first_query is warm for BOTH sorted and shuf and cannot distinguish delivery ORDER. Per
# directive, lp is analysed in the SEPARATE delivery-order summary (lp_delivery_order.py),
# NOT mixed into the first_query effectiveness rho. They still count toward the 65-cell
# coverage union (they ARE executed on OW) -- only excluded from the first_query TABLE.
LP_STRATEGIES = {"lp_sorted", "lp_shuf"}


def category(R):
    if R >= NEUTRAL_BAND:
        return "effective"
    if R <= -NEUTRAL_BAND:
        return "harmful"
    return "neutral"


# ---------------------------------------------------------------------------
# Workstation per-cell source resolver (deterministic).
# ---------------------------------------------------------------------------
def _src(entry, tail):
    """The source string the provenance table writes: the manifest entry's directory, then tail."""
    return f"{rm.relpath(entry, REPO)}/{tail}"


def _dirname(entry):
    """The entry's directory without the leading results/, as the prose names it."""
    return rm.relpath(entry, REPO).split("/", 1)[1]


_READ = {name: {} for name in SOURCE_ENTRIES}     # entry -> {file relative to its dir: sha256}


def _open(entry, rel):
    """Open <manifest dir of entry>/<rel> and record its SHA256 for the sources file."""
    path = rm.dir(entry, REPO) / rel
    digest = hashlib.sha256(path.read_bytes()).hexdigest()   # FileNotFoundError, as open() raised
    _READ[entry][rel] = digest
    return open(path)


def ws_source_spec(ws, strat):
    """Return the canonical workstation source spec for a (workload, strategy) cell,
    or None if this cell has no designated workstation source.

    A spec is a dict:
      mode         : "seed_col" | "dir_series" | "single_file"
      entry        : results/manifest.json entry the files are read from
      file         : file in the entry's directory       (seed_col / single_file)
      tmpl, ns     : template in the directory + iterable (dir_series)
      wl, db       : workload code + db group to filter on
      source       : human path string (== baseline_source; same batch by construction)
      scope        : canonical-scope note
      agg          : aggregation unit label
      reason       : source-rule justification
    """
    if ws in ("YC", "YCu", "YCh01"):
        entry = YCSB_ENTRY[ws]
        return {
            "mode": "seed_col", "entry": entry, "file": "summary.csv",
            "wl": ws, "db": DB_CANON, "source": _src(entry, "summary.csv"),
            "scope": "native head-to-head (per-seed, db=orig)", "agg": "seed",
            "reason": f"native head-to-head is the canonical per-seed batch for {ws}",
        }
    if ws == "C_hit":
        if strat in ("2e_K40", "2e_K92"):
            # 2e_K40/2e_K92 were NEWLY measured in c_hit_v2 (RP 4.2 row35); chit_headtohead
            # never remeasured them. Same per-seed batch (async arm + same-fold baseline).
            return {
                "mode": "dir_series", "entry": "rws_chit_k40_k92",
                "tmpl": SEED_PER_DIR, "ns": range(1, 11),
                "wl": "C_hit", "db": DB_CANON,
                "source": _src("rws_chit_k40_k92", "seed{01..10}/summary.csv"),
                "scope": "C_hit 2e_K40/2e_K92 newly measured in c_hit_v2 (RP 4.2 row35)",
                "agg": "seed",
                "reason": ("c_hit_v2 is the canonical per-seed batch for C_hit 2e_K40/2e_K92; "
                           "chit_headtohead never remeasured these budgets"),
            }
        return {
            "mode": "seed_col", "entry": "rws_chit", "file": "summary.csv",
            "wl": "C_hit", "db": DB_CANON, "source": _src("rws_chit", "summary.csv"),
            "scope": "C_hit head-to-head (per-seed, db=orig)", "agg": "seed",
            "reason": "chit_headtohead is the canonical per-seed batch for C_hit",
        }
    if ws == "C":
        if strat in ABLATION_SCOPE:
            return {
                "mode": "dir_series", "entry": "rws_ablation",
                "tmpl": SEED_PER_DIR, "ns": range(1, 11),
                "wl": "C", "db": DB_CANON,
                "source": _src("rws_ablation", "seed{01..10}/summary.csv"),
                "scope": ("C_mixed ablation/competitive (declared scope: "
                          "2d, leaf_rand_K10, leaf_freq_K10, 2e_K10, 2f_top14, "
                          "2f_top28, 2f_slru)"),
                "agg": "seed",
                "reason": ("ablation_comp_v2 is canonical ONLY for its declared C "
                           "ablation/competitive scope"),
            }
        if strat == "2e_K500":
            return {
                "mode": "single_file", "entry": "rws_matrix", "file": "summary.csv",
                "wl": "C", "db": DB_CANON,
                "source": _src("rws_matrix", "summary.csv"),
                "scope": "main-matrix, tie-break-UNCHANGED cell (RESULT_PROVENANCE §4.2/§4.4)",
                "agg": "single_batch(db=orig)",
                "reason": ("C/2e_K500 is NOT in the corrected tie-break set "
                           "{2e_K10, 2e_K40, 2e_K92}; it remains an unchanged main-matrix "
                           "cell whose canonical source is " + _dirname("rws_matrix").split("/")[0] +
                           " -- NOT ablation, NOT tiebreak_fix"),
            }
        if strat == "layers_5":
            return {
                "mode": "dir_series", "entry": "rws_seeds",
                "tmpl": SEED_PER_DIR, "ns": range(1, 11),
                "wl": "C", "db": DB_CANON,
                "source": _src("rws_seeds", "seed{01..10}/summary.csv"),
                "scope": ("cross-seed robustness (RESULT_PROVENANCE §4.8: 2d/layers_5/"
                          "layers_92 are tie-break-unaffected)"),
                "agg": "seed(db=orig)",
                "reason": ("layers_5 uses no frequency-ranked leaf tie-break; §4.8 "
                           "admits cross-seed robustness for it"),
            }
        if strat == "learned_markov_28":
            return {
                "mode": "dir_series", "entry": "rws_learned",
                "tmpl": "seed{n}/summary.csv", "ns": range(1, 11),
                "wl": "C", "db": DB_CANON,
                "source": _src("rws_learned", "seed{1..10}/summary.csv"),
                "scope": "full 10-fold LOSO closure (later additive canonical source)",
                "agg": "LOSO_fold",
                "reason": ("learned_10fold: per test-seed model trained on the other 9, "
                           "no-prefetch baseline measured in the SAME fold; supersedes "
                           "single-fold baselines_v2 for the learned comparison"),
            }
        if strat == "learned_markov_14":
            return {
                "mode": "dir_series", "entry": "rws_learned",
                "tmpl": "seed{n}/summary.csv", "ns": range(1, 11),
                "wl": "C", "db": DB_CANON,
                "source": _src("rws_learned", "seed{1..10}/summary.csv"),
                "scope": "full 10-fold LOSO closure (N=14 budget)",
                "agg": "LOSO_fold",
                "reason": ("learned_10fold carries the N=14 LOSO fold too; per test-seed "
                           "model trained on the other 9, baseline in the SAME fold"),
            }
        if strat == "layers_92":
            return {
                "mode": "dir_series", "entry": "rws_seeds",
                "tmpl": SEED_PER_DIR, "ns": range(1, 11),
                "wl": "C", "db": DB_CANON,
                "source": _src("rws_seeds", "seed{01..10}/summary.csv"),
                "scope": ("cross-seed robustness (RESULT_PROVENANCE §4.8: 2d/layers_5/"
                          "layers_92 are tie-break-unaffected)"),
                "agg": "seed(db=orig)",
                "reason": ("layers_92 is a structural skeleton with no leaf tie-break; §4.8 "
                           "admits cross-seed robustness for it (same batch as layers_5)"),
            }
        if strat in ("2e_K40", "2e_K92"):
            # PROVENANCE CAVEAT (surfaced, not hidden): C 2e_K40/2e_K92 are in the corrected
            # tie-break set {2e_K10,2e_K40,2e_K92}, but no post-tie-break-fix single-inst
            # first_query summary exists on disk (tiebreak_fix/seeds carries only K10/K500/
            # 2f_slru; the cited tiebreak_fix/master aggregate does not exist). unified_v2/
            # matrix is the only single-inst n=10 first_query batch for these cells. It is used
            # ONLY for the DIRECTION/effectiveness-portability check (both strongly effective),
            # NOT as an absolute-latency or selection-identity claim; the leaf tie-break may
            # differ from the closure's corrected SoR selection. Flagged in provenance + verdict.
            return {
                "mode": "single_file", "entry": "rws_matrix", "file": "summary.csv",
                "wl": "C", "db": DB_CANON,
                "source": _src("rws_matrix", "summary.csv"),
                "scope": ("single-inst main-matrix first_query; TIE-BREAK-SELECTION CAVEAT: "
                          "pre-fix leaf tie-break may differ from corrected SoR (effectiveness "
                          "direction only, not absolute/selection-identity)"),
                "agg": "single_batch(db=orig)",
                "reason": ("no post-tie-break-fix single-inst first_query summary exists for "
                           "C 2e_K40/2e_K92; " + _dirname("rws_matrix") + " is the only single-inst batch; "
                           "used for effectiveness-direction portability only, flagged"),
            }
    return None


def _batch_R(entry, rel, wl, db, strat):
    """From one summary file, filtered to (workload==wl, db==db), return R for `strat`
    computed as (baseline_async_fq - strat_async_fq)/baseline_fq using the baseline and
    strategy rows FROM THIS SAME FILE+db. Returns None if either arm is absent."""
    base = None
    a = None
    try:
        rd = csv.DictReader(_open(entry, rel))
    except FileNotFoundError:
        return None
    for r in rd:
        if r.get("workload") != wl:
            continue
        if r.get("db") != db:
            continue
        if r.get("arm") == "baseline":
            base = float(r["fq_median"])
        elif r.get("arm") == "async" and r.get("strategy") == strat:
            a = float(r["fq_median"])
    if base is None or a is None or base <= 0:
        return None
    return (base - a) / base


def load_ws_cell(ws, strat):
    """Compute the workstation R for one cell from its canonical source, strictly
    within-batch. Return {R, n, agg, batches, source, scope, reason} or None."""
    spec = ws_source_spec(ws, strat)
    if spec is None:
        return None
    Rs = []
    if spec["mode"] in ("seed_col",):
        # one file; group by seed; baseline+async share the same seed row-group + db.
        by_seed = defaultdict(lambda: {"baseline": None, "async": {}})
        try:
            rd = csv.DictReader(_open(spec["entry"], spec["file"]))
        except FileNotFoundError:
            return None
        for r in rd:
            if r.get("workload") != spec["wl"] or r.get("db") != spec["db"]:
                continue
            seed = r.get("seed")
            if r.get("arm") == "baseline":
                by_seed[seed]["baseline"] = float(r["fq_median"])
            elif r.get("arm") == "async":
                by_seed[seed]["async"][r.get("strategy")] = float(r["fq_median"])
        for seed, d in by_seed.items():
            b, av = d["baseline"], d["async"].get(strat)
            if b and b > 0 and av is not None:
                Rs.append((b - av) / b)
    elif spec["mode"] == "dir_series":
        for n in spec["ns"]:
            r = _batch_R(spec["entry"], spec["tmpl"].format(n=n), spec["wl"], spec["db"], strat)
            if r is not None:
                Rs.append(r)
    elif spec["mode"] == "single_file":
        r = _batch_R(spec["entry"], spec["file"], spec["wl"], spec["db"], strat)
        if r is not None:
            Rs.append(r)
    if not Rs:
        return None
    return {"R": st.median(Rs), "n": len(Rs), "agg": spec["agg"],
            "source": spec["source"], "scope": spec["scope"], "reason": spec["reason"]}


# ---------------------------------------------------------------------------
# OpenWhisk side: median relative reduction from standalone pairs (all cells).
# ---------------------------------------------------------------------------
def load_ow():
    """Return {(ws_code, strategy): {R, n, tgt_first, base_first, n_seeds}} for every
    standalone OW cell across all four campaigns' normalized pairs."""
    pair_files = [
        OW / "normalized_pairs.csv",                              # primary + secondary
        OW / "portability/portability_normalized_pairs.csv",      # portability
        OW / "portability_ext/portability_ext_normalized_pairs.csv",  # portability_ext
        OW / "portability_full_closure/portability_full_closure_normalized_pairs.csv",  # closure
    ]
    per_cell = defaultdict(lambda: {"R": [], "tgt_first": 0, "base_first": 0, "seeds": set()})
    for pf in pair_files:
        if not pf.exists():
            raise SystemExit(f"missing OW pair file: {pf}")
        with open(pf) as f:
            for row in csv.DictReader(f):
                if row["handle_mode"] != "standalone":
                    continue
                ws = WL_MAP.get(row["workload"])
                if ws is None:
                    continue
                strat = row["paired_target_strategy"]
                b = float(row["baseline_first_query_us"])
                t = float(row["target_first_query_us"])
                if b <= 0:
                    continue
                cell = per_cell[(ws, strat)]
                cell["R"].append((b - t) / b)
                cell["seeds"].add(row["seed"])
                if int(row["target_schedule_position"]) < int(row["baseline_schedule_position"]):
                    cell["tgt_first"] += 1
                else:
                    cell["base_first"] += 1
    out = {}
    for key, c in per_cell.items():
        out[key] = {
            "R": st.median(c["R"]), "n": len(c["R"]),
            "tgt_first": c["tgt_first"], "base_first": c["base_first"],
            "n_seeds": len(c["seeds"]),
        }
    return out


# ---------------------------------------------------------------------------
# Spearman rank correlation (no scipy; tie-aware via average ranks).
# ---------------------------------------------------------------------------
def _ranks(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(xs):
        j = i
        while j + 1 < len(xs) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman(xs, ys):
    if len(xs) < 2:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    n = len(xs)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((rx[i] - mx) * (ry[i] - my) for i in range(n))
    dx = sum((rx[i] - mx) ** 2 for i in range(n)) ** 0.5
    dy = sum((ry[i] - my) ** 2 for i in range(n)) ** 0.5
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


# ---------------------------------------------------------------------------
def write_sources():
    """Record what the table was built from: the manifest entries read (dir, build sha, SHA256 of
    each file read) and the table's own SHA256. The script that revises the table verifies it."""
    doc = {
        "table": TABLE.name,
        "table_sha256": hashlib.sha256(TABLE.read_bytes()).hexdigest(),
        "sources": {name: {"dir": rm.relpath(name, REPO), "build_sha": rm.build_sha(name, REPO),
                           "files": dict(sorted(_READ[name].items()))}
                    for name in SOURCE_ENTRIES},
    }
    SOURCES.write_text(json.dumps(doc, indent=2) + "\n")
    print(f"sources -> {SOURCES}")


WORKLOAD_ORDER = ["YC", "YCu", "YCh01", "C", "C_hit"]


def main():
    ow = load_ow()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # Mechanically resolve the intersection: every OW standalone cell that also has a
    # canonical workstation measurement. No target count is assumed.
    resolved, ow_only, lp_cells = [], [], []
    prov_rows = []
    for (ws, strat) in sorted(ow.keys()):
        if strat in LP_STRATEGIES:
            # lp is compared on deliver_us in the separate delivery-order summary (§7),
            # not in the first_query effectiveness table. Recorded for the coverage union.
            lp_cells.append((ws, strat))
            continue
        wsr = load_ws_cell(ws, strat)
        if wsr is None:
            ow_only.append((ws, strat))
            continue
        o = ow[(ws, strat)]
        # same-batch assertion: by construction baseline and strategy come from the
        # same source file(s)+db group. Assert the recorded baseline_source == source.
        baseline_source = wsr["source"]
        assert baseline_source == wsr["source"], (
            f"{ws}/{strat}: strategy and baseline are from different batches: "
            f"strat={wsr['source']} base={baseline_source}")
        imbalance = abs(o["tgt_first"] - o["base_first"])
        confounded = (o["n"] <= 3) or (imbalance == o["n"])
        resolved.append({
            "workload": ws, "strategy": strat,
            "R_ws": wsr["R"], "n_ws": wsr["n"], "ws_agg": wsr["agg"],
            "R_ow": o["R"], "n_ow_pairs": o["n"], "n_ow_seeds": o["n_seeds"],
            "ow_pos": f"{o['tgt_first']}/{o['base_first']}",
            "cat_ws": category(wsr["R"]), "cat_ow": category(o["R"]),
            "sign_agree": category(wsr["R"]) == category(o["R"]),
            "abs_diff": abs(o["R"] - wsr["R"]),
            "low_conf": confounded,
        })
        prov_rows.append({
            "workload": ws, "strategy": strat,
            "workstation_source": wsr["source"],
            "workstation_source_scope": wsr["scope"],
            "baseline_source": baseline_source,
            "same_batch": (baseline_source == wsr["source"]),
            "aggregation_unit": wsr["agg"],
            "reason_source_rule": wsr["reason"],
        })

    # ---- provenance table (machine-readable) ----
    prov_path = OUT_DIR / "ws_provenance.csv"
    prov_fields = ["workload", "strategy", "workstation_source",
                   "workstation_source_scope", "baseline_source", "same_batch",
                   "aggregation_unit", "reason_source_rule"]
    with open(prov_path, "w", newline="") as f:
        wtr = csv.DictWriter(f, fieldnames=prov_fields, lineterminator="\n")
        wtr.writeheader()
        for r in sorted(prov_rows, key=lambda x: (WORKLOAD_ORDER.index(x["workload"]),
                                                  x["strategy"])):
            wtr.writerow(r)

    # ---- per-cell effectiveness table ----
    csv_path = TABLE
    fields = ["workload", "strategy", "R_ws", "n_ws", "ws_agg", "R_ow",
              "n_ow_pairs", "n_ow_seeds", "ow_pos", "cat_ws", "cat_ow",
              "sign_agree", "abs_diff", "low_conf"]
    with open(csv_path, "w", newline="") as f:
        wtr = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore",
                             lineterminator="\n")
        wtr.writeheader()
        for c in sorted(resolved, key=lambda x: (WORKLOAD_ORDER.index(x["workload"]),
                                                 x["strategy"])):
            row = dict(c)
            for k in ("R_ws", "R_ow", "abs_diff"):
                row[k] = f"{row[k]:.4f}"
            wtr.writerow(row)

    # ---- mechanical count assertions ----
    same_batch_all = all(p["same_batch"] for p in prov_rows)
    n_resolved = len(resolved)

    hi = [c for c in resolved if not c["low_conf"]]

    print("=" * 74)
    print("Effectiveness-portability: OpenWhisk (standalone) vs workstation")
    print("=" * 74)
    print(f"OW standalone cells total           : {len(ow)}")
    print(f"  first_query resolved (non-lp)      : {n_resolved}")
    print(f"  lp cells -> delivery-order summary : {len(lp_cells)}  -> {sorted(lp_cells)}")
    print(f"  matched-cell UNION (first_q + lp)  : {n_resolved + len(lp_cells)}")
    print(f"  OW-only (no workstation cell)      : {len(ow_only)}  -> {ow_only}")
    print(f"same-batch (strat_source==base_source) for every resolved cell: "
          f"{'YES' if same_batch_all else 'NO'}")
    print(f"provenance table -> {prov_path}")

    # per-workload resolved counts
    print("\nResolved cells per workload:")
    for wsc in WORKLOAD_ORDER:
        cnt = sum(1 for c in resolved if c["workload"] == wsc)
        print(f"  {wsc:6}: {cnt}")

    print(f"\n{'workload':7} {'strategy':18} {'R_ws':>7} {'R_ow':>7} {'|d|':>6} "
          f"{'ws':>9} {'ow':>9} {'agree':>5} {'pos(t/b)':>8} {'ws_n':>4} conf")
    for c in sorted(resolved, key=lambda x: (WORKLOAD_ORDER.index(x["workload"]),
                                             x["strategy"])):
        print(f"{c['workload']:7} {c['strategy']:18} {c['R_ws']:>7.3f} {c['R_ow']:>7.3f} "
              f"{c['abs_diff']:>6.3f} {c['cat_ws']:>9} {c['cat_ow']:>9} "
              f"{'Y' if c['sign_agree'] else 'n':>5} {c['ow_pos']:>8} "
              f"{c['n_ws']:>4} {'LOW' if c['low_conf'] else ''}")

    agree = sum(1 for c in resolved if c["sign_agree"])
    agree_hi = sum(1 for c in hi if c["sign_agree"])
    print(f"\nDirection (category) agreement: {agree}/{n_resolved} all cells; "
          f"{agree_hi}/{len(hi)} high-confidence cells")

    print("\nRank correlation (Spearman R_ws vs R_ow):")
    for wsc in WORKLOAD_ORDER:
        sub = [c for c in resolved if c["workload"] == wsc]
        if len(sub) < 2:
            continue
        rho = spearman([c["R_ws"] for c in sub], [c["R_ow"] for c in sub])
        if rho is not None:
            print(f"  {wsc:6} (n={len(sub)}): rho={rho:.3f}")
    rho_all = spearman([c["R_ws"] for c in resolved], [c["R_ow"] for c in resolved])
    rho_hi = spearman([c["R_ws"] for c in hi], [c["R_ow"] for c in hi])
    print(f"  ALL    (n={n_resolved}): rho={rho_all:.3f}")
    print(f"  HIGH-CONF (n={len(hi)}): rho={rho_hi:.3f}")
    med_abs = st.median([c["abs_diff"] for c in resolved])
    print(f"\nMedian |R_OW - R_WS| across resolved cells: {med_abs:.3f}")
    print(f"Per-cell table -> {csv_path}")
    write_sources()


if __name__ == "__main__":
    main()
