#!/usr/bin/env python3
"""Judge predictions/heldout.json against held-out measurements, by prereg/R4.md 判定規則 as amended
by prereg/R4-amend1.md (修訂 a, d).

Measured input
  Level 1, per-seed values per record (JSON):
      {config_id: {"dT": [v_1, ..., v_10], "t_deliver": [v_1, ..., v_10]}}
  Index i holds seed i + 1; null marks a seed without a value. "t_deliver" may be absent. A
  record with no entry, or with fewer than 10 seed values, has no measurement: it is reported
  with the reason and not judged. Nothing is imputed.

  Level 0, a normalized run table (CSV) from which level 1's dT is derived by R4 判定規則〈實測的
  dT〉. Columns: cell, plan, M, seed, rep, T_us, pair.
      cell   the config_id without its plan and M parts ("ws/a/harness/A",
             "lambda/squashfs/m128/harness/A"); "ws/" is the workstation, "lambda/" Lambda
      plan   a plan name of the predictions, or "baseline"
      T_us   workstation: cum(M), t_end of the M-th query from t0; Lambda: T, handler t0 to the
             end of the M-th query. Only valid reps appear in the table.
      pair   Lambda only: the R2a pairing. A pair holds one baseline row and the plan rows paired
             with it.
  Workstation: per seed and arm the median over reps of cum(M), dT_seed = cum_baseline(M) -
  cum_P(M). Lambda: per pair d = T_baseline - T_P, dT_seed = the mean of d over the seed's pairs.
  The table carries no t_deliver; per-seed t_deliver comes from level 1 only.
  Adapters from the R2 and R3 output formats to either level are not written here: they need the
  real formats. An adapter produces the level-0 rows (derive_level1) or a level-1 dict.

Statistics
  Seed mean with equal weights; 95% percentile bootstrap CI, the 10 seeds resampled with
  replacement BOOT_N times from random.Random(BOOT_SEED), the same draws for every quantity, the
  bounds at sorted indices int(0.025 * BOOT_N) and int(0.975 * BOOT_N) as in
  tools/stats_uncertainty.py. BOOT_SEED is this implementation's choice, not registered.

Judgements (verdicts in the prereg's words)
  2 dT, every record: a point is 符合 iff inside the CI (inclusive); an interval with both ends is
    符合 iff it overlaps the CI (inclusive), and `strict` says whether the CI lies inside it;
    otherwise 無預測. 無實測 when the record has no measurement.
  1 best region, per cell (platform, storage, setting, memory or CPU configuration, workload, M),
    request-path plans only: the family of the plan with the largest seed mean, no-prefetch if that
    maximum is <= 0. 不完整 when a request-path plan has no measurement; 平手（實測） when plans of
    two families share the maximum; else 符合, 不符, or 未定（模型）.
  3 M*, per (cell without M, request-path plan), from the seed means on the platform's grid.
  4 t_deliver, every record with a measured t_deliver, as judgement 2.
  Group labels (R4-amend1 修訂 d, labels only): 成立, 不成立, or 不完整 when a cell of the group has
  no complete measurement.

Usage:
  python3 -I model/judge_heldout.py --predictions predictions/heldout.json --measured m.json
      [--runs runs.csv] [--results-dir DIR ...] --out OUTDIR
"""
import argparse
import csv
import json
import math
import random
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from operator import itemgetter
from pathlib import Path

N_SEEDS = 10
BOOT_N = 10_000
BOOT_SEED = 20261223
ALPHA = 0.05
GRIDS = {"lambda": (1, 10, 100), "workstation": (1, 2, 5, 10, 20, 50, 100)}
PREFIX_PLATFORM = {"lambda": "lambda", "ws": "workstation"}
REQUEST_PATH, INTERVAL_ONLY = "request path", "interval only"
NO_PREFETCH, UNDETERMINED = "no-prefetch", "undetermined (model)"
BASELINE = "baseline"
GROUPS = ("T1-sq128", "T1-sq256", "T1-tmp", "T2-a", "T2-sleep")
LABEL_RATE = 0.9

MATCH, MISS, NO_PRED, NO_MEAS = "符合", "不符", "無預測", "無實測"
UNDET, INCOMPLETE, TIE = "未定（模型）", "不完整", "平手（實測）"
HOLDS, FAILS = "成立", "不成立"


class Refuse(Exception):
    """The input contradicts the prereg's shapes; nothing is judged."""


@dataclass(frozen=True)
class Stat:
    mean: float
    lo: float
    hi: float


# ---- statistics ---------------------------------------------------------------------------------

_rng = random.Random(BOOT_SEED)
_DRAWS = [itemgetter(*[_rng.randrange(N_SEEDS) for _ in range(N_SEEDS)]) for _ in range(BOOT_N)]
_cache = {}


def seed_stat(values):
    """Seed mean and percentile bootstrap CI of exactly N_SEEDS values."""
    key = tuple(values)
    if key not in _cache:
        if len(set(key)) == 1:
            _cache[key] = Stat(key[0], key[0], key[0])
        else:
            means = sorted(math.fsum(g(key)) / N_SEEDS for g in _DRAWS)
            _cache[key] = Stat(math.fsum(key) / N_SEEDS, means[int(ALPHA / 2 * BOOT_N)],
                               means[int((1 - ALPHA / 2) * BOOT_N)])
    return _cache[key]


def measure(values):
    """(Stat, None) for a full set of seeds, else (None, reason)."""
    if values is None:
        return None, "no measurement"
    if len(values) != N_SEEDS:
        raise Refuse(f"{len(values)} seed slots, expected {N_SEEDS}")
    got = [v for v in values if v is not None]
    if any(not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) for v in got):
        raise Refuse(f"non-numeric or non-finite seed value in {values}")
    if len(got) < N_SEEDS:
        return None, f"{len(got)} of {N_SEEDS} seeds measured"
    return seed_stat([float(v) for v in got]), None


# ---- predictions --------------------------------------------------------------------------------

def predicted_dT(rec):
    """A number (point), a (lo, hi) tuple (interval with both ends), or None."""
    if rec["dT_point"] is not None:
        if rec["dT_interval"] is not None:
            raise Refuse(f"{rec['config_id']}: both dT_point and dT_interval")
        return float(rec["dT_point"])
    iv = rec["dT_interval"]
    if iv is None or None in iv:
        return None
    return float(iv[0]), float(iv[1])


def predicted_t_deliver(rec):
    td = rec.get("t_deliver")
    if td is None or td.get("mean") is None:
        return None
    m = td["mean"]
    if isinstance(m, list):
        return None if None in m else (float(m[0]), float(m[1]))
    return float(m)


def prefix_of(rec):
    return rec["config_id"].rsplit("/", 2)[0]


def cell_of(rec):
    return f"{prefix_of(rec)}/M{rec['M']}"


def cell_fields(rec):
    return (rec["platform"], rec["storage"], rec["setting"], rec.get("memory_mb"), rec.get("cpu_config"),
            rec["workload"], rec["M"])


def load_predictions(path):
    records = json.loads(Path(path).read_text())["records"]
    ids, cells = set(), {}
    for r in records:
        cid = r["config_id"]
        if cid in ids:
            raise Refuse(f"duplicate config_id {cid}")
        ids.add(cid)
        if r["role"] not in (REQUEST_PATH, INTERVAL_ONLY):
            raise Refuse(f"{cid}: role {r['role']!r}")
        if r["M"] not in GRIDS[r["platform"]]:
            raise Refuse(f"{cid}: M {r['M']} not on the {r['platform']} grid")
        if cid != f"{prefix_of(r)}/{r['plan']['name']}/M{r['M']}":
            raise Refuse(f"{cid}: config_id is not <cell>/<plan>/M<M>")
        if cells.setdefault(cell_of(r), cell_fields(r)) != cell_fields(r):
            raise Refuse(f"{cid}: cell {cell_of(r)} names two different (platform, storage, setting, "
                         "memory or configuration, workload, M)")
    return records


# ---- level 0 -> level 1 -------------------------------------------------------------------------

def derive_level1(rows):
    """rows: dicts with cell, plan, M, seed, rep, T_us, pair (strings or numbers).
    Returns ({config_id: {"dT": [10 slots]}}, notes)."""
    ws = defaultdict(list)                       # (cell, M, seed, plan) -> [T over reps]
    pairs = defaultdict(lambda: defaultdict(list))  # (cell, M, seed, pair) -> plan -> [T]
    for row in rows:
        cell, plan = row["cell"], row["plan"]
        platform = PREFIX_PLATFORM.get(cell.split("/", 1)[0])
        if platform is None or not plan:
            raise Refuse(f"run row with cell {cell!r}, plan {plan!r}")
        M, seed, T = int(row["M"]), int(row["seed"]), float(row["T_us"])
        if not 1 <= seed <= N_SEEDS or not math.isfinite(T):
            raise Refuse(f"run row {row}: seed outside 1..{N_SEEDS} or T_us not finite")
        if platform == "workstation":
            ws[cell, M, seed, plan].append(T)
        else:
            if row.get("pair") in (None, ""):
                raise Refuse(f"Lambda run row without a pair id: {row}")
            pairs[cell, M, seed, row["pair"]][plan].append(T)

    per_seed = defaultdict(dict)                 # config_id -> {seed: dT_seed}
    notes = Counter()
    for (cell, M, seed, plan), ts in ws.items():
        if plan == BASELINE:
            continue
        base = ws.get((cell, M, seed, BASELINE))
        if base is None:
            notes["workstation (cell, M, seed, arm) without a baseline in that seed"] += 1
            continue
        per_seed[f"{cell}/{plan}/M{M}"][seed] = statistics.median(base) - statistics.median(ts)
    ds = defaultdict(list)
    for (cell, M, seed, pair), plans in pairs.items():
        base = plans.get(BASELINE, [])
        if len(base) > 1 or any(len(t) > 1 for t in plans.values()):
            raise Refuse(f"Lambda pair {pair!r} ({cell}, M{M}, seed {seed}) holds an arm twice")
        if not base:
            notes["Lambda pair without a baseline row (its plan rows unpaired)"] += sum(
                1 for p in plans if p != BASELINE)
            continue
        for plan, (t,) in plans.items():
            if plan != BASELINE:
                ds[f"{cell}/{plan}/M{M}", seed].append(base[0] - t)
    for (cid, seed), d in ds.items():
        per_seed[cid][seed] = statistics.fmean(d)
    level1 = {cid: {"dT": [s.get(i) for i in range(1, N_SEEDS + 1)]} for cid, s in per_seed.items()}
    return level1, dict(notes)


def read_runs(path):
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    need = {"cell", "plan", "M", "seed", "rep", "T_us"}
    if rows and not need <= set(rows[0]):
        raise Refuse(f"{path}: columns {sorted(need - set(rows[0]))} missing")
    return rows


def merge_measured(level1, derived):
    out = {cid: dict(v) for cid, v in level1.items()}
    for cid, v in derived.items():
        if "dT" in out.get(cid, {}):
            raise Refuse(f"{cid}: dT given both by --measured and by --runs")
        out.setdefault(cid, {})["dT"] = v["dT"]
    return out


# ---- judgements ---------------------------------------------------------------------------------

def judge_value(pred, stat):
    """(verdict, strict). strict is None for a point or when not judged."""
    if pred is None:
        return NO_PRED, None
    if stat is None:
        return NO_MEAS, None
    if isinstance(pred, tuple):
        lo, hi = pred
        overlap = stat.lo <= hi and lo <= stat.hi
        return (MATCH if overlap else MISS), (lo <= stat.lo and stat.hi <= hi)
    return (MATCH if stat.lo <= pred <= stat.hi else MISS), None


def judge_record(rec, entry):
    entry = entry or {}
    dT, dT_why = measure(entry.get("dT"))
    td, td_why = measure(entry["t_deliver"]) if "t_deliver" in entry else (None, "no measured t_deliver")
    pd, pt = predicted_dT(rec), predicted_t_deliver(rec)
    v2, s2 = judge_value(pd, dT)
    v4, s4 = judge_value(pt, td) if "t_deliver" in entry else (None, None)
    return {"config_id": rec["config_id"], "group": rec["group"], "role": rec["role"], "family": rec["family"],
            "M": rec["M"], "pred_dT": pd, "missing": rec["missing"], "dT": dT, "dT_reason": dT_why,
            "dT_verdict": v2, "dT_strict": s2, "pred_t_deliver": pt, "t_deliver": td,
            "t_deliver_reason": td_why, "t_deliver_verdict": v4, "t_deliver_strict": s4}


def measured_region(plans):
    """plans: [(family, Stat)] of a cell's request-path plans, all measured.
    Returns (region or None for a tie, tied families, best index, separable)."""
    best = max(range(len(plans)), key=lambda i: plans[i][1].mean)
    top = plans[best][1].mean
    if top <= 0:
        return NO_PREFETCH, [NO_PREFETCH], None, all(s.hi < 0 for _, s in plans)
    tied = sorted({f for f, s in plans if s.mean == top})
    fam, b = plans[best]
    separable = b.lo > 0 and all(b.lo > s.hi for f, s in plans if f != fam)
    return (fam if len(tied) == 1 else None), tied, best, separable


def judge_cells(records, rows):
    by_cell = defaultdict(list)
    for rec in records:
        by_cell[cell_of(rec)].append(rec)
    row_of = {r["config_id"]: r for r in rows}
    out = []
    for cell, recs in by_cell.items():
        preds = {(r["best_region"], tuple(r["best_region_candidates"])) for r in recs}
        if len(preds) != 1:
            raise Refuse(f"cell {cell}: records carry different predicted regions {sorted(preds)}")
        (region, cands), = preds
        path = [r for r in recs if r["role"] == REQUEST_PATH]
        if not path:
            raise Refuse(f"cell {cell}: no request-path plan")
        absent = [r["plan"]["name"] for r in path if row_of[r["config_id"]]["dT"] is None]
        row = {"cell": cell, "group": recs[0]["group"], "pred_region": region, "pred_candidates": list(cands),
               "meas_region": None, "meas_tied": None, "best_plan": None, "best_mean": None,
               "separable": None, "in_candidates": None, "unmeasured_plans": absent}
        if absent:
            row["verdict"] = INCOMPLETE
        else:
            got, tied, best, sep = measured_region([(r["family"], row_of[r["config_id"]]["dT"]) for r in path])
            row.update(meas_region=got if got else TIE, meas_tied=tied, separable=sep,
                       in_candidates=all(f in cands for f in tied))
            if best is not None:
                row.update(best_plan=path[best]["plan"]["name"], best_mean=row_of[path[best]["config_id"]]["dT"].mean)
            if region == UNDETERMINED:
                row["verdict"] = UNDET
            elif got is None:
                row["verdict"] = TIE
            else:
                row["verdict"] = MATCH if got == region else MISS
        out.append(row)
    return out


def crossover(means, grid):
    """Smallest grid M from which the value is > 0 at it and every larger grid M; else '>max'."""
    m = None
    for M, v in reversed(list(zip(grid, means))):
        if v > 0:
            m = M
        else:
            break
    return m if m is not None else f">{grid[-1]}"


def _order(x, grid):
    if x == f">{grid[-1]}":
        return len(grid)
    if x in grid:
        return grid.index(x)
    raise Refuse(f"crossover value {x!r} is neither on the grid {grid} nor '>{grid[-1]}'")


def judge_mstar_value(pred, measured, grid):
    if pred is None:
        return NO_PRED
    if measured is None:
        return NO_MEAS
    m = _order(measured, grid)
    if isinstance(pred, dict):
        early, late = _order(pred["early"], grid), _order(pred["late"], grid)
        if early > late:
            raise Refuse(f"crossover {pred}: early after late")
        return MATCH if early <= m <= late else MISS
    return MATCH if _order(pred, grid) == m else MISS


def judge_mstar(records, rows):
    row_of = {r["config_id"]: r for r in rows}
    series = defaultdict(list)
    for rec in records:
        if rec["role"] == REQUEST_PATH:
            series[prefix_of(rec), rec["plan"]["name"]].append(rec)
    out = []
    for (prefix, plan), recs in series.items():
        grid = GRIDS[recs[0]["platform"]]
        recs = sorted(recs, key=lambda r: r["M"])
        if tuple(r["M"] for r in recs) != grid:
            raise Refuse(f"{prefix}/{plan}: M values {[r['M'] for r in recs]}, expected the grid {grid}")
        preds = {json.dumps(r["crossover_M"], sort_keys=True) for r in recs}
        if len(preds) != 1:
            raise Refuse(f"{prefix}/{plan}: crossover_M differs across M: {sorted(preds)}")
        pred = recs[0]["crossover_M"]
        stats = [row_of[r["config_id"]]["dT"] for r in recs]
        meas = None if any(s is None for s in stats) else crossover([s.mean for s in stats], grid)
        out.append({"plan_series": f"{prefix}/{plan}", "group": recs[0]["group"], "pred_M*": pred,
                    "meas_M*": meas, "verdict": judge_mstar_value(pred, meas, grid),
                    "means": [None if s is None else s.mean for s in stats], "grid": grid})
    return out


def _rate(n, d):
    return None if d == 0 else n / d


def group_labels(rows, cells):
    out = {}
    for g in GROUPS:
        gc = [c for c in cells if c["group"] == g]
        gr = [r for r in rows if r["group"] == g]
        if not gc:
            continue
        det = [c for c in gc if c["pred_region"] != UNDETERMINED]
        path = [r for r in gr if r["role"] == REQUEST_PATH and r["pred_dT"] is not None]
        path_judged = [r for r in path if r["dT_verdict"] in (MATCH, MISS)]
        path_iv = [r for r in path_judged if isinstance(r["pred_dT"], tuple)]
        side = [r for r in gr if r["role"] == INTERVAL_ONLY and r["dT_verdict"] in (MATCH, MISS)]
        n_match = sum(r["dT_verdict"] == MATCH for r in path_judged)
        counts = {
            "cells": len(gc), "cells determined": len(det),
            "determined 符合": sum(c["verdict"] == MATCH for c in det),
            "determined 不符": sum(c["verdict"] == MISS for c in det),
            "determined 平手（實測）": sum(c["verdict"] == TIE for c in det),
            "determined 不完整": sum(c["verdict"] == INCOMPLETE for c in det),
            "cells 未定（模型）": sum(c["verdict"] == UNDET for c in gc),
            "未定 with measured region in candidates": sum(c["verdict"] == UNDET and c["in_candidates"] for c in gc),
            "cells 不完整": sum(c["verdict"] == INCOMPLETE for c in gc),
            "request-path records": sum(r["role"] == REQUEST_PATH for r in gr),
            "request-path with dT prediction": len(path),
            "request-path judged": len(path_judged), "request-path 符合": n_match,
            "request-path 符合 rate": _rate(n_match, len(path_judged)),
            "request-path interval judged": len(path_iv),
            "request-path strict": sum(bool(r["dT_strict"]) for r in path_iv),
            "request-path strict rate": _rate(sum(bool(r["dT_strict"]) for r in path_iv), len(path_iv)),
            "interval-only judged": len(side),
            "interval-only 符合": sum(r["dT_verdict"] == MATCH for r in side),
            "interval-only 符合 rate": _rate(sum(r["dT_verdict"] == MATCH for r in side), len(side)),
            "interval-only strict rate": _rate(sum(bool(r["dT_strict"]) for r in side), len(side)),
            "interval-only 無實測": sum(r["role"] == INTERVAL_ONLY and r["dT_verdict"] == NO_MEAS for r in gr),
        }
        if counts["cells 不完整"] or len(path_judged) < len(path):
            label = INCOMPLETE
        elif not path:
            label = NO_PRED
        else:
            ok = all(c["verdict"] == MATCH for c in det) and n_match >= LABEL_RATE * len(path_judged)
            label = HOLDS if ok else FAILS
        out[g] = {"label": label, **counts}
    return out


def judge(records, measured):
    """records: prediction records; measured: level-1 dict. Returns rows, cells, M* rows, labels."""
    unknown = sorted(set(measured) - {r["config_id"] for r in records})
    if unknown:
        raise Refuse(f"{len(unknown)} measured config_ids not in the predictions, e.g. {unknown[:3]}")
    rows = [judge_record(r, measured.get(r["config_id"])) for r in records]
    cells = judge_cells(records, rows)
    mstar = judge_mstar(records, rows)
    return {"records": rows, "cells": cells, "mstar": mstar, "groups": group_labels(rows, cells)}


# ---- order check (prereg/R4.md 判定規則, spec §7 step 4) ---------------------------------------

def _git_log(repo, path):
    out = subprocess.run(["git", "-C", str(repo), "log", "--format=%H %ci", "--", str(path)],
                         check=True, capture_output=True, text=True).stdout
    return [(line[:40], datetime.strptime(line[41:], "%Y-%m-%d %H:%M:%S %z")) for line in out.splitlines()]


def order_check(repo, predictions, result_dirs):
    """Is the last commit of the predictions file earlier than the first commit of every result
    directory, with the file unchanged since that commit?"""
    pred = _git_log(repo, predictions)
    dirty = subprocess.run(["git", "-C", str(repo), "diff", "--quiet", "HEAD", "--", str(predictions)]).returncode != 0
    dirs = []
    for d in result_dirs:
        log = _git_log(repo, d)
        first = log[-1] if log else None
        dirs.append({"dir": str(d), "first_commit": first,
                     "later": bool(pred and first and pred[0][1] < first[1])})
    ok = bool(pred) and not dirty and bool(dirs) and all(d["later"] for d in dirs)
    return {"ok": ok, "predictions": str(predictions), "predictions_commit": pred[0] if pred else None,
            "predictions_dirty": dirty, "dirs": dirs}


def format_order(oc):
    if oc is None:
        return ["order check: not run (no --results-dir given)"]
    pc = oc["predictions_commit"]
    lines = [f"order check: {'ok' if oc['ok'] else 'FAILED'}",
             f"  {oc['predictions']}: " + (f"{pc[0]} {pc[1]:%Y-%m-%d %H:%M:%S %z}" if pc else "not committed")
             + (" (working copy differs from that commit)" if oc["predictions_dirty"] else "")]
    if not oc["dirs"]:
        lines.append("  no result directory given")
    for d in oc["dirs"]:
        fc = d["first_commit"]
        lines.append(f"  {d['dir']}: first commit " + (f"{fc[0]} {fc[1]:%Y-%m-%d %H:%M:%S %z}" if fc else "none")
                     + ("" if d["later"] else "  <- not later than the predictions"))
    return lines


# ---- output -------------------------------------------------------------------------------------

def _fmt(x):
    if x is None:
        return "-"
    if isinstance(x, bool):
        return "yes" if x else "no"
    if isinstance(x, float):
        return f"{x:.3f}"
    if isinstance(x, tuple):
        return "[" + ", ".join(_fmt(v) for v in x) + "]"
    if isinstance(x, list):
        return "|".join(_fmt(v) for v in x)
    if isinstance(x, dict):
        return json.dumps(x, ensure_ascii=False)
    return str(x)


def _stat_cols(s):
    return [None, None, None] if s is None else [s.mean, s.lo, s.hi]


def write_tsv(path, header, rows):
    with open(path, "w", newline="") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\n")
        w.writerow(header)
        w.writerows([_fmt(v) for v in row] for row in rows)


def write_outputs(out, result, order, notes):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    write_tsv(out / "records.tsv",
              ["config_id", "group", "role", "family", "M", "pred_dT", "missing", "dT_mean", "dT_ci_lo",
               "dT_ci_hi", "dT_reason", "dT_verdict", "dT_strict", "pred_t_deliver", "t_deliver_mean",
               "t_deliver_ci_lo", "t_deliver_ci_hi", "t_deliver_reason", "t_deliver_verdict", "t_deliver_strict"],
              [[r["config_id"], r["group"], r["role"], r["family"], r["M"], r["pred_dT"], r["missing"] or None,
                *_stat_cols(r["dT"]), r["dT_reason"], r["dT_verdict"], r["dT_strict"], r["pred_t_deliver"],
                *_stat_cols(r["t_deliver"]), r["t_deliver_reason"], r["t_deliver_verdict"], r["t_deliver_strict"]]
               for r in result["records"]])
    write_tsv(out / "cells.tsv",
              ["cell", "group", "pred_region", "pred_candidates", "meas_region", "meas_tied", "best_plan",
               "best_mean", "separable", "verdict", "in_candidates", "unmeasured_plans"],
              [[c["cell"], c["group"], c["pred_region"], c["pred_candidates"], c["meas_region"], c["meas_tied"],
                c["best_plan"], c["best_mean"], c["separable"], c["verdict"], c["in_candidates"],
                c["unmeasured_plans"] or None] for c in result["cells"]])
    write_tsv(out / "mstar.tsv", ["plan_series", "group", "grid", "pred_M*", "meas_M*", "verdict", "seed_means"],
              [[m["plan_series"], m["group"], list(m["grid"]), m["pred_M*"], m["meas_M*"], m["verdict"], m["means"]]
               for m in result["mstar"]])
    (out / "summary.txt").write_text("\n".join(summary_lines(result, order, notes)) + "\n")


def summary_lines(result, order, notes):
    rows, cells, mstar = result["records"], result["cells"], result["mstar"]
    lines = ["# held-out judgement (model/judge_heldout.py; prereg/R4.md 判定規則 + R4-amend1.md 修訂 a, d)",
             f"bootstrap: {BOOT_N} resamples of the {N_SEEDS} seeds, random.Random({BOOT_SEED}) "
             "(implementation's choice, not registered), percentile 95% CI", ""]
    lines += format_order(order)
    if notes:
        lines += ["", "# run-table notes (level 0)"] + [f"{n}\t{k}" for k, n in sorted(notes.items())]

    def tally(title, items, key):
        lines.extend(["", f"# {title}"])
        for g in ("all",) + GROUPS:
            sel = [x for x in items if g == "all" or x["group"] == g]
            if sel:
                lines.append(f"{g}\t{len(sel)}\t" + ", ".join(f"{k} {v}" for k, v in sorted(Counter(map(key, sel)).items())))

    tally("judgement 2, dT per record: group, records, verdicts", rows, lambda r: r["dT_verdict"])
    for role in (REQUEST_PATH, INTERVAL_ONLY):
        tally(f"judgement 2, {role}", [r for r in rows if r["role"] == role], lambda r: r["dT_verdict"])
    tally("judgement 2, strict (interval predictions judged)",
          [r for r in rows if r["dT_strict"] is not None], lambda r: f"strict {_fmt(r['dT_strict'])}")
    tally("judgement 1, best region per cell", cells, lambda c: c["verdict"])
    tally("judgement 1, measured separable (complete cells)", [c for c in cells if c["separable"] is not None],
          lambda c: f"separable {_fmt(c['separable'])}")
    tally("judgement 1, 未定（模型） cells: measured region in candidates", [c for c in cells if c["verdict"] == UNDET],
          lambda c: f"in candidates {_fmt(c['in_candidates'])}")
    tally("judgement 3, M* per request-path plan", mstar, lambda m: m["verdict"])
    tally("judgement 4, t_deliver (records with a measured t_deliver)",
          [r for r in rows if r["t_deliver_verdict"] is not None], lambda r: r["t_deliver_verdict"])
    tally("judgement 4, strict", [r for r in rows if r["t_deliver_strict"] is not None],
          lambda r: f"strict {_fmt(r['t_deliver_strict'])}")
    tally("no measurement: dT reason", [r for r in rows if r["dT"] is None], lambda r: r["dT_reason"])
    tally("no prediction: dT missing reason", [r for r in rows if r["pred_dT"] is None],
          lambda r: "; ".join(r["missing"]) or "(no reason recorded)")

    lines += ["", "# group labels (R4-amend1 修訂 d; labels, not tests)"]
    for g, lab in result["groups"].items():
        lines.append(f"{g}\t{lab['label']}")
        lines += [f"\t{k}\t{_fmt(v)}" for k, v in lab.items() if k != "label"]
    lines += ["", "# misses (every 不符)"]
    lines += [f"dT\t{r['config_id']}" for r in rows if r["dT_verdict"] == MISS]
    lines += [f"region\t{c['cell']}\tpredicted {c['pred_region']}\tmeasured {c['meas_region']}"
              for c in cells if c["verdict"] in (MISS, TIE)]
    lines += [f"M*\t{m['plan_series']}\tpredicted {_fmt(m['pred_M*'])}\tmeasured {m['meas_M*']}"
              for m in mstar if m["verdict"] == MISS]
    lines += [f"t_deliver\t{r['config_id']}" for r in rows if r["t_deliver_verdict"] == MISS]
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--predictions", required=True)
    ap.add_argument("--measured", help="level-1 JSON")
    ap.add_argument("--runs", help="level-0 CSV")
    ap.add_argument("--results-dir", action="append", default=[], help="a held-out result directory (repeat)")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if not a.measured and not a.runs:
        ap.error("give --measured, --runs, or both")
    try:
        records = load_predictions(a.predictions)
        level1 = json.loads(Path(a.measured).read_text()) if a.measured else {}
        derived, notes = derive_level1(read_runs(a.runs)) if a.runs else ({}, {})
        result = judge(records, merge_measured(level1, derived))
    except Refuse as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    order = None
    if a.results_dir:
        repo = Path(a.repo).resolve()
        order = order_check(repo, Path(a.predictions).resolve().relative_to(repo), a.results_dir)
    write_outputs(a.out, result, order, notes)
    print("\n".join(format_order(order)))
    print(f"wrote {a.out}/records.tsv, cells.tsv, mstar.tsv, summary.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
