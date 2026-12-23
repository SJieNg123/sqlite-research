#!/usr/bin/env python3
"""Adapters from the held-out batches' raw outputs to model/judge_heldout.py's level-0 run table.

  python3 -I model/judge_adapters.py --predictions predictions/heldout.json
      [--r2 R2.jsonl] [--r3 R3_OUTDIR] --out runs.csv
  then: python3 -I model/judge_heldout.py --predictions predictions/heldout.json --runs runs.csv --out OUT

Writes runs.csv (RUN_COLUMNS; the judge reads cell, plan, M, seed, rep, T_us, pair and ignores the rest)
and runs.csv.drops.tsv (batch, reason, arm, count: every record or run left out, and why). Anything the
code below does not define is refused (judge_heldout.Refuse, exit status 2) instead of guessed.

Sources (every field used is read from the code at these commits, not from any batch output)
  r2-lambda 5bf0ec0  deployment/lambda/r2/driver.py: the r2.jsonl row is dict(schedule entry, utc_start,
                     client_rtt_us, function_error, status, code_sha256, retry_attempts, REPORT fields,
                     record, valid) (:158-169); entry = {function, pair_id, position, point} (:95-99);
                     function = "<prefix>-<storage>-m<mem>" (:48-49); pair_id =
                     "<function>|<workload>|<seed>|<arm>|<pragmas>|<rep>" (:91); arm names and plans
                     (:60-67, :73-81); m = M_MAX = 100 (:58); valid = record.measured_valid and REPORT's
                     init_duration and retry_attempts == 0 (:167-168).
  r2-lambda 5bf0ec0  deployment/lambda/r2/lead_grid.json: the L values the lead arms are named by.
  r2-lambda 39fcefa  deployment/lambda/r2/handler.py (byte-identical at 5bf0ec0, the commit R2a pins):
                     t_end_us[i] = end of query i+1 minus t0 (:56-57, :483); fg_deliver_us = t0 to the
                     end of fg delivery (:486); helper_start_us, helper_end_us = the helper's first and
                     last hint relative to t0 (:62-63, :502-503); lead_actual_us (:506); measured_valid
                     (:404-408); mem_mb (:387); point is the parsed R2_POINT (:382).
  main 9b8aedc       scripts/run_r3.py: index.tsv columns (:260-262) and row (:378-382); run id (:118-120);
                     valid = no void reason (:380); warmup = rep < warmup_reps (:105); arm names
                     "<name> L=<L>us" (:74-81); runs/<run>/attempt-<n>/timeline.csv and run-*.log (:190,
                     :337-342, :231). config/r3_dispatch.json (sha256[:12] 74e8a77ed1bb, last changed in
                     cc622e8): arms, settings, cpu_configs, seeds, reps, warmup_reps, m_grid, lead_us_grid.
  main 9b8aedc       pipeline/engine/benchmark_harness/benchmark_harness.c: timeline.csv is
                     "op_no,t_end_ns" with t_end relative to t0, so cum(M) = t_end[M] (:2317-2318,
                     :2607-2609); the record's "dispatch_ns fg_end=.. helper_wake=.. helper_start=..
                     helper_end=.." line, relative to t0 (:2582-2588).
  Rules read from prereg/R4.md (9bff338) 判定規則, prereg/R4-amend1.md (a4ab08f), prereg/R2a.md and R2b.md
  (r2-lambda 5b268f1), prereg/R3.md (778248f), prereg/design/r2_lead_grid.py (5b61b3d).

Interpretations (each one a choice the sources leave to the reader)
  T_us     Lambda: record.t_end_us[M-1], the handler's t0 to the end of query M (R4 判定規則, R2a 指標).
           cum_us is t_end_us[99], the same number at M = 100. Workstation: t_end_ns at op_no M / 1000.
  pair     Lambda: driver.py's pair_id, one baseline point and one arm point (R2a 樣本、執行與有效性).
           An invalid point voids its pair (R2a), so its partner is dropped too; a point whose partner
           has no row is dropped. The workstation has no pairs (pair is empty).
  validity Lambda: driver.py's valid, recomputed from its three parts and refused on disagreement.
           Workstation: index.tsv valid = 1 and warmup = 0; at most one valid attempt per run.
  plans    Lambda's fixed arms and the workstation's fixed arms carry the predictions' names already.
           Workstation "<P> lead L=<L>us" is "<P> lead@<L>us". Lambda "<P> lead@<L>ms" is
           "<P> lead@<x>*t_deliver" where L = round(x * e, 3) ms for x in {0.5, 1, 2} and e an end of
           the predicted t_deliver interval [lo, hi] that rule B used (prereg/design/r2_lead_grid.py:
           hi alone when hi / lo < 2, else lo and hi), and L = 0 is x = 0. Where rule B used both ends,
           two L values feed one x record, and the judge pools their pairs within a seed; lead_end
           (lo, hi) says which, so a filtered table can keep one end. lead_labels() takes
           the L values from lead_grid.json itself (r2-lambda 5bf0ec0, rule B from predictions 17927e6)
           and labels each with its unique (x, end) from the predictions' t_deliver interval.
  t_deliver per row, not aggregated: serial arms the fg delivery (Lambda fg_deliver_us, workstation
           fg_end); lead and hybrid arms the helper's first-to-last hint span (R4 判定規則 item 4,
           which names the helper span for hybrid although the hybrid prediction is fg plus bg;
           fg_deliver_us and bg_span_us are both kept). Baseline rows have none.
  not applied here (rules of R2a/R2b's own verdicts, not of R4): R2a's 20% void-rate rule and R2b's
           init-limit rule; drops.tsv gives the counts they need.
"""
import argparse
import csv
import hashlib
import json
import math
import re
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import astuple, dataclass, fields
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from judge_heldout import BASELINE, GRIDS, Refuse  # noqa: E402

# ---- R2 (Lambda), driver.py and handler.py --------------------------------------------------------

R2_FUNCTION = re.compile(r"^r2-(package|tmp)-m(128|256)$")
R2_STORAGE = {"package": "squashfs", "tmp": "tmp"}
R2_TMP_COLD = {"package": "none", "tmp": "dontneed"}
R2_M_MAX = 100
R2_NO_PLAN = {"fg": None, "fg_hint": None, "bg": None, "bg_hint": None, "bg_start": None, "bg_lead_us": 0,
              "chunk_pages": 32}
R2_FIXED_ARMS = {
    "Skel serial-perpage": {"fg": "Skel", "fg_hint": "perpage"},
    "Skel+10 serial-perpage": {"fg": "Skel+10", "fg_hint": "perpage"},
    "Dump-N serial-perpage": {"fg": "Dump-N", "fg_hint": "perpage"},
    "Dump serial-perpage": {"fg": "Dump", "fg_hint": "perpage"},
    "Dump serial-chunked": {"fg": "Dump", "fg_hint": "chunked"},
    "Dump hybrid": {"fg": "Skel", "fg_hint": "perpage", "bg": "Dump-Skel", "bg_hint": "chunked",
                    "bg_start": "request"},
}
R2_LEAD_ARM = re.compile(r"^(Dump|Skel) lead@(\d+(?:\.\d+)?)ms$")
LEAD_FACTORS = (0.5, 1, 2)
WORKLOADS = ("A", "B", "C")
SETTINGS = ("harness", "sqlite_default")

# ---- R3 (workstation), run_r3.py and config/r3_dispatch.json -------------------------------------

R3_CONFIG_SHA12 = "74e8a77ed1bb"
R3_CPU_CONFIGS = ("a", "b100", "b14", "u_w200")
R3_WARMUP_REPS, R3_REPS = 1, 10
R3_M_GRID = (1, 2, 5, 10, 20, 50, 100)
R3_LEAD_GRID_US = (0, 40, 200, 2000, 5000)
R3_ARMS = {"baseline": BASELINE,
           **{n: n for n in ("Skel serial-perpage", "Skel+10 serial-perpage", "Dump serial-perpage",
                             "Dump serial-chunked", "Dump hybrid")},
           **{f"{p} lead L={L}us": f"{p} lead@{L}us" for p in ("Dump", "Skel") for L in R3_LEAD_GRID_US}}
R3_SERIAL = {"Skel serial-perpage", "Skel+10 serial-perpage", "Dump serial-perpage", "Dump serial-chunked"}
R3_INDEX_NEEDS = ("run", "attempt", "rc", "w", "seed", "setting", "config", "arm", "rep", "warmup", "valid",
                  "void_reasons", "lead_actual_us")
DISPATCH_NS = re.compile(r"dispatch_ns fg_end=(-?\d+) helper_wake=(-?\d+) helper_start=(-?\d+) helper_end=(-?\d+)")
assert R3_M_GRID == GRIDS["workstation"] and GRIDS["lambda"] == (1, 10, 100)


@dataclass(frozen=True)
class Run:
    """One level-0 row. The first seven fields are the judge's; the rest are carried for the report."""
    cell: str
    plan: str
    M: int
    seed: int
    rep: int
    T_us: float
    pair: str
    arm: str
    source: str
    t_deliver_us: float | None
    fg_deliver_us: float | None
    bg_span_us: float | None
    lead_actual_us: float | None
    lead_end: str


RUN_COLUMNS = tuple(f.name for f in fields(Run))


LEAD_GRID_REV = "5bf0ec0"   # r2-lambda: the driver.py whose lead arms the batch runs
LEAD_GRID_PATH = "deployment/lambda/r2/lead_grid.json"
LEAD_GRID_SOURCE = "17927e6:predictions/summary.txt"


def load_lead_grid(path=None):
    """lead_grid.json as R2's driver reads it: a file, or by default the blob at LEAD_GRID_REV."""
    if path is not None:
        return json.loads(Path(path).read_text())
    root = Path(__file__).resolve().parents[1]
    return json.loads(subprocess.run(["git", "-C", str(root), "show", f"{LEAD_GRID_REV}:{LEAD_GRID_PATH}"],
                                     capture_output=True, check=True).stdout)


class Coverage:
    """What the predictions define: config_ids, cell prefixes and Lambda's lead arm names by L."""

    def __init__(self, records, lead_grid=None):
        self.ids = {r["config_id"] for r in records}
        self.prefixes = {cid.rsplit("/", 2)[0] for cid in self.ids}
        self.lead = lead_labels(load_lead_grid() if lead_grid is None else lead_grid, records)

    def check(self, cell, plan, M):
        if plan == BASELINE:
            if cell not in self.prefixes:
                raise Refuse(f"baseline of {cell}: no such cell in the predictions")
        elif f"{cell}/{plan}/M{M}" not in self.ids:
            raise Refuse(f"{cell}/{plan}/M{M} is not a config_id of the predictions")


def _x_name(f):
    return f"{f:g}"


def lead_t_deliver_ms(records):
    """{(storage, memory_mb, workload, plan): (lo, hi)} in ms: the predicted t_deliver interval of each
    Lambda "<plan> lead@1*t_deliver" record, the same on every (setting, M) record of that key."""
    ends = {}
    for r in records:
        m = re.fullmatch(r"(Dump|Skel) lead@1\*t_deliver", r["plan"]["name"])
        if r["platform"] == "lambda" and m:
            lo, hi = (v / 1000 for v in r["t_deliver"]["mean"])
            key = (r["storage"], r["memory_mb"], r["workload"], m.group(1))
            if ends.setdefault(key, (lo, hi)) != (lo, hi):
                raise Refuse(f"{key}: lead@1 t_deliver differs between records")
    return ends


def lead_labels(lead_grid, records):
    """{(storage, memory_mb, workload, plan): {L_ms: (x, end)}}: every L of R2's lead_grid.json, which
    names the lead arms the batch ran, labelled with the predictions' multiple x of t_deliver and the
    end (lo, hi) it was taken from: the unique (x, end) with round(x * end, 3) == L (L = 0 is x = 0).
    Refuses a grid that is not rule B's from predictions 17927e6, a lead plan of the predictions the grid
    has no L values for, an L that no (x, end) or more than one gives, and a key whose L values do not
    cover every x of the predictions (0, 0.5, 1, 2)."""
    if lead_grid.get("rule") != "B" or lead_grid.get("source") != LEAD_GRID_SOURCE:
        raise Refuse(f"lead_grid.json: rule {lead_grid.get('rule')!r}, source {lead_grid.get('source')!r}; "
                     f"want rule 'B' from {LEAD_GRID_SOURCE}")
    ends = lead_t_deliver_ms(records)
    grid = {}
    for name, Ls in lead_grid["L_ms"].items():
        storage, mem, w, plan = name.split("/")
        grid[storage, int(mem.removeprefix("m")), w, plan] = Ls
    if set(ends) - set(grid):
        raise Refuse(f"lead_grid.json has no L values for the predictions' lead plans {sorted(set(ends) - set(grid))}")
    out = {}
    for key, Ls in grid.items():
        if key not in ends:      # a lead plan the given predictions do not hold: its rows are refused later
            continue
        lo, hi = ends[key]
        labels = {}
        for L in Ls:
            found = [("0", "")] if L == 0 else []
            found += [(_x_name(f), end) for end, e in (("lo", lo), ("hi", hi)) for f in LEAD_FACTORS
                      if round(f * e, 3) == L]
            if len(found) != 1:
                raise Refuse(f"lead_grid.json {key}: L = {L} ms is {'no' if not found else 'more than one'} "
                             f"x * t_deliver end of the predictions (t_deliver {lo}, {hi} ms): {found}")
            labels[float(L)] = found[0]
        xs = {x for x, _ in labels.values()}
        if xs != {"0"} | {_x_name(f) for f in LEAD_FACTORS}:
            raise Refuse(f"lead_grid.json {key}: its L values cover x {sorted(xs)}, not every x the predictions have")
        out[key] = labels
    return out


def _finite(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def r2_void_reasons(row):
    """driver.py:167-168's valid, as reasons."""
    rec = row.get("record")
    out = []
    if not isinstance(rec, dict):
        out.append("no handler record")
    elif not rec.get("measured_valid"):
        out.append("measured_valid false")
    if "init_duration" not in row:
        out.append("no REPORT Init Duration")
    if row.get("retry_attempts") != 0:
        out.append("invoke retried")
    if bool(row.get("valid")) != (not out):
        raise Refuse(f"point {row['point']['point_id']}: valid {row.get('valid')!r} but reasons {out}")
    return out


def r2_identity(row, cov):
    """(cell, plan, seed, rep, arm, lead_end, kind) of an r2.jsonl row, after checking that its point is
    one driver.py schedules. kind: baseline, serial, lead or hybrid."""
    fn, pair_id, p = row.get("function"), row.get("pair_id"), row.get("point")
    m = R2_FUNCTION.fullmatch(str(fn))
    if not m or not isinstance(p, dict):
        raise Refuse(f"r2 row with function {fn!r}: not a registered R2 function")
    storage, mem = m.group(1), int(m.group(2))
    parts = str(pair_id).split("|")
    if len(parts) != 6 or parts[0] != fn:
        raise Refuse(f"pair_id {pair_id!r} is not <function>|<workload>|<seed>|<arm>|<pragmas>|<rep>")
    _, w, s, arm, prag, rep = parts
    label = p.get("label")
    if (p.get("workload"), str(p.get("seed")), p.get("pragmas"), p.get("storage")) != (w, s, prag, storage) \
            or label not in (BASELINE, arm) or not rep.isdigit():
        raise Refuse(f"point {p.get('point_id')}: fields disagree with pair_id {pair_id!r}")
    if w not in WORKLOADS or prag not in SETTINGS or p.get("seed") not in range(1, 11):
        raise Refuse(f"point {p.get('point_id')}: workload {w!r}, pragmas {prag!r} or seed {p.get('seed')!r}")
    if p.get("dispatch") != "plan" or p.get("m") != R2_M_MAX or p.get("tmp_cold") != R2_TMP_COLD[storage]:
        raise Refuse(f"point {p.get('point_id')}: dispatch, m or tmp_cold is not the registered schedule's")
    cell = f"lambda/{R2_STORAGE[storage]}/m{mem}/{prag}/{w}"
    lead = R2_LEAD_ARM.fullmatch(arm)
    if arm in R2_FIXED_ARMS:
        want, plan, end = dict(R2_NO_PLAN, **R2_FIXED_ARMS[arm]), arm, ""
    elif lead:
        bg, L = lead.group(1), float(lead.group(2))
        us = round(L * 1000)
        want = dict(R2_NO_PLAN, bg=bg, bg_hint="chunked", bg_start="init" if us else "request", bg_lead_us=us)
        grid = cov.lead.get((R2_STORAGE[storage], mem, w, bg), {})
        if L not in grid:
            raise Refuse(f"arm {arm!r} of {cell}: L is not in lead_grid.json {sorted(grid)}")
        x, end = grid[L]
        plan = f"{bg} lead@{x}*t_deliver"
    else:
        raise Refuse(f"pair_id {pair_id!r}: arm {arm!r} is not one driver.py schedules")
    if label == BASELINE:
        want, plan, end = R2_NO_PLAN, BASELINE, ""
    if p.get("plan") != want:
        raise Refuse(f"point {p.get('point_id')} ({label}): plan {p.get('plan')} is not driver.py's {want}")
    kind = BASELINE if label == BASELINE else ("hybrid" if want["fg"] and want["bg"] else
                                               "lead" if want["bg"] else "serial")
    return cell, plan, int(s), int(rep), arm, end, kind


def _r2_runs(row, ident, cov):
    cell, plan, seed, rep, arm, end, kind = ident
    rec, p = row["record"], row["point"]
    if rec.get("point") != p:
        raise Refuse(f"point {p['point_id']}: the handler's point differs from the driver's")
    if rec.get("mem_mb") != int(row["function"].rsplit("-m", 1)[1]):
        raise Refuse(f"point {p['point_id']}: mem_mb {rec.get('mem_mb')!r} differs from the function's")
    t_end = rec.get("t_end_us")
    if not isinstance(t_end, list) or len(t_end) != R2_M_MAX or not all(map(_finite, t_end)) \
            or any(b < a for a, b in zip(t_end, t_end[1:])):
        raise Refuse(f"point {p['point_id']}: t_end_us is not {R2_M_MAX} non-decreasing numbers")
    fg_us = rec.get("fg_deliver_us") if kind in ("serial", "hybrid") else None
    start, stop = rec.get("helper_start_us"), rec.get("helper_end_us")
    bg_us = stop - start if kind in ("lead", "hybrid") and _finite(start) and _finite(stop) else None
    td = fg_us if kind == "serial" else bg_us
    for M in GRIDS["lambda"]:
        cov.check(cell, plan, M)
        yield Run(cell, plan, M, seed, rep, float(t_end[M - 1]), row["pair_id"], arm, p["point_id"], td,
                  fg_us, bg_us, rec.get("lead_actual_us"), end)


def r2_runs(path, cov):
    """(runs, drops) from driver.py's r2.jsonl. drops: Counter of (reason, arm)."""
    rows = {}
    with open(path) as f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            pid = row.get("point", {}).get("point_id") if isinstance(row, dict) else None
            if not isinstance(pid, str):
                raise Refuse(f"{path} line {n}: no point id")
            if pid in rows:
                raise Refuse(f"{path} line {n}: point {pid} appears twice")
            rows[pid] = row
    if len({r.get("code_sha256") for r in rows.values()}) > 1:
        raise Refuse(f"{path}: rows from more than one code build")
    pairs = defaultdict(list)
    for row in rows.values():
        pairs[row["pair_id"]].append((row, r2_identity(row, cov)))
    runs, drops = [], Counter()
    for pair_id, pts in pairs.items():
        labels = sorted(ident[1] == BASELINE for _, ident in pts)
        if len(pts) > 2 or (len(pts) == 2 and labels != [False, True]):
            raise Refuse(f"pair {pair_id!r} holds {len(pts)} points, not one baseline and one arm")
        reasons = [r2_void_reasons(row) for row, _ in pts]
        if len(pts) == 2 and not any(reasons):
            for row, ident in pts:
                runs.extend(_r2_runs(row, ident, cov))
            continue
        for (row, ident), why in zip(pts, reasons):
            own = ", ".join(why) if why else ("pair partner void" if len(pts) == 2 else "pair partner has no row")
            drops[own, ident[4]] += 1
    return runs, drops


def r3_run_id(w, seed, setting, config, arm, rep):
    slug = arm.replace(" ", "_").replace("=", "").replace("+", "p")
    return f"{w}-s{seed:02d}-{setting}-{config}-{slug}-r{rep:02d}"


def _int(v, what):
    if not re.fullmatch(r"-?\d+", v):
        raise Refuse(f"index.tsv {what} {v!r} is not an integer")
    return int(v)


def _r3_dispatch(attempt):
    logs = sorted(attempt.glob("run-*.log"))
    m = DISPATCH_NS.search(logs[0].read_text()) if logs else None
    return None if m is None else [int(v) / 1000 for v in m.groups()]


def _r3_timeline(path):
    with open(path, newline="") as f:
        rows = list(csv.reader(f))
    if not rows or rows[0] != ["op_no", "t_end_ns"]:
        raise Refuse(f"{path}: header is not op_no,t_end_ns")
    t = {}
    for i, r in enumerate(rows[1:], 1):
        if len(r) != 2 or r[0] != str(i) or not r[1].isdigit():
            raise Refuse(f"{path}: row {i} is {r}, expected op_no {i} and an integer t_end_ns")
        t[i] = int(r[1]) / 1000
    if len(t) < R3_M_GRID[-1]:
        raise Refuse(f"{path}: {len(t)} queries, fewer than M = {R3_M_GRID[-1]}")
    return t


def r3_runs(outdir, cov):
    """(runs, drops) from run_r3.py's outdir: index.tsv, runs/<run>/attempt-<n>/timeline.csv and
    run-*.log, and the r3_dispatch.json copy. drops: Counter of (reason, arm)."""
    outdir = Path(outdir)
    sha = hashlib.sha256((outdir / "r3_dispatch.json").read_bytes()).hexdigest()[:12]
    if sha != R3_CONFIG_SHA12:
        raise Refuse(f"{outdir}/r3_dispatch.json hash {sha}, not {R3_CONFIG_SHA12}: other arms or grid")
    lines = (outdir / "index.tsv").read_text().splitlines()
    head = lines[0].split("\t")
    missing = [c for c in R3_INDEX_NEEDS if c not in head]
    if missing:
        raise Refuse(f"{outdir}/index.tsv lacks columns {missing}")
    runs, drops, seen = [], Counter(), set()
    for ln in lines[1:]:
        f = ln.split("\t")
        if len(f) != len(head):
            drops["index line cut short (not a completed attempt)", ""] += 1
            continue
        r = dict(zip(head, f))
        seed, rep = _int(r["seed"], "seed"), _int(r["rep"], "rep")
        w, setting, config, arm = r["w"], r["setting"], r["config"], r["arm"]
        if w not in WORKLOADS or setting not in SETTINGS or config not in R3_CPU_CONFIGS or arm not in R3_ARMS \
                or seed not in range(1, 11) or rep not in range(R3_WARMUP_REPS + R3_REPS):
            raise Refuse(f"index.tsv run {r['run']!r}: w, setting, config, arm, seed or rep outside the config")
        if r["run"] != r3_run_id(w, seed, setting, config, arm, rep):
            raise Refuse(f"index.tsv run {r['run']!r} is not run_r3.py's id of its own fields")
        if r["warmup"] != str(int(rep < R3_WARMUP_REPS)) or r["valid"] != str(int(not r["void_reasons"])):
            raise Refuse(f"index.tsv run {r['run']!r}: warmup or valid disagrees with rep or void_reasons")
        if r["warmup"] == "1":
            drops["warmup rep", arm] += 1
            continue
        if r["valid"] != "1":
            drops[f"void: {r['void_reasons']}", arm] += 1
            continue
        if r["run"] in seen:
            raise Refuse(f"index.tsv: run {r['run']!r} has two valid attempts")
        seen.add(r["run"])
        attempt = outdir / "runs" / r["run"] / f"attempt-{_int(r['attempt'], 'attempt')}"
        t = _r3_timeline(attempt / "timeline.csv")
        cell, plan = f"ws/{config}/{setting}/{w}", R3_ARMS[arm]
        d = _r3_dispatch(attempt)
        fg_us = d[0] if d and (arm in R3_SERIAL or "hybrid" in arm) else None
        bg_us = d[3] - d[2] if d and ("lead" in arm or "hybrid" in arm) else None
        td = fg_us if arm in R3_SERIAL else bg_us
        lead = float(r["lead_actual_us"]) if r["lead_actual_us"] else None
        for M in R3_M_GRID:
            cov.check(cell, plan, M)
            runs.append(Run(cell, plan, M, seed, rep, t[M], "", arm, f"{r['run']}/attempt-{r['attempt']}", td,
                            fg_us, bg_us, lead, ""))
    return runs, drops


def write_runs(path, runs):
    with open(path, "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(RUN_COLUMNS)
        w.writerows(["" if v is None else v for v in astuple(r)] for r in runs)


def write_drops(path, drops):
    with open(path, "w", newline="") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\n")
        w.writerow(["batch", "reason", "arm", "count"])
        w.writerows([b, reason, arm, n] for (b, reason, arm), n in sorted(drops.items()))


def adapt(records, r2=None, r3=None, lead_grid=None):
    """(runs, drops) for the given batch outputs; drops keyed (batch, reason, arm). lead_grid: the
    parsed lead_grid.json, by default the blob at LEAD_GRID_REV."""
    cov = Coverage(records, lead_grid)
    runs, drops = [], Counter()
    for batch, src, fn in (("r2", r2, r2_runs), ("r3", r3, r3_runs)):
        if src is not None:
            got, d = fn(src, cov)
            runs += got
            drops.update({(batch, *k): n for k, n in d.items()})
    return runs, drops


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--predictions", required=True)
    ap.add_argument("--r2", help="driver.py run's r2.jsonl")
    ap.add_argument("--r3", help="run_r3.py's output directory (index.tsv, runs/, r3_dispatch.json)")
    ap.add_argument("--out", required=True, help="level-0 CSV for judge_heldout.py --runs")
    ap.add_argument("--lead-grid", help=f"lead_grid.json (default: {LEAD_GRID_PATH} at r2-lambda {LEAD_GRID_REV})")
    a = ap.parse_args(argv)
    if not a.r2 and not a.r3:
        ap.error("give --r2, --r3, or both")
    try:
        runs, drops = adapt(json.loads(Path(a.predictions).read_text())["records"], a.r2, a.r3,
                            load_lead_grid(a.lead_grid))
    except Refuse as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    write_runs(a.out, runs)
    write_drops(f"{a.out}.drops.tsv", drops)
    print(f"wrote {len(runs)} rows to {a.out}; {sum(drops.values())} records or runs dropped "
          f"(by reason in {a.out}.drops.tsv)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
