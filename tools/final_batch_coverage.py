#!/usr/bin/env python3
"""Two-way coverage of the final-batch plan against the paper's generators, by running them.

The generators are tools/regenerate_paper.sh, run unchanged in a scratch copy of the repository
(a sandbox). Today's results stand in for the final batch's: each plan cell group is matched to
today's rows by (dataset, family, workload, db, strategy, arm, setting), pooled over seeds and reps.
The portability chain (step 5b) reads today's cells from the manifest's rws_* directories, which
the final batch replaces by the head-to-head runs and by family A and K cells: a row there stands
in for the plan cell of the same workload, db, strategy and arm, so one plan cell group can hold
rows in several directories, and withholding it removes them all.

  (b) every cell a generator reads is produced by the plan: a sandbox whose results/ holds only
      the plan's cell groups (plus the directories in EXTERNAL, which are not workstation
      measurements) must give outputs byte-identical to the full-data run.
  (a) every plan cell is read: for each plan cell group, a sandbox without that group must give
      different outputs or make a generator fail. A group whose removal changes nothing is unread.

Outputs compared (OUTPUTS): every figure and table file under paper/, the derived comparison
tables, and the script's exit code and output from "== 5. figures" on (the number check of
main.tex). The per-cell intermediates in the batch directory (summary.csv, uncertainty.*) are
not outputs: they list rows per cell, so they differ whenever any row is removed. Nor are the
portability chain's files under deployment/openwhisk/analysis/comparison, which record the hash
of every summary file read; Figure and Table portability, built from them, are outputs.

  python3 tools/final_batch_coverage.py run [--jobs N] [--only REGEX] [--work DIR]
      writes config/final_batch_coverage.json (the record tests/test_final_batch_coverage.py pins)
  python3 tools/final_batch_coverage.py report      print the record's lists
  python3 tools/final_batch_coverage.py unread      write config/final_batch_unread.tsv from the record:
      the unread groups that stay in the plan, each with the reason no flag removes it

Needs matplotlib on python3 (PATH). CPU only: no benchmark, no lock, nothing written outside
--work and the record. R1's run logs are gitignored (*.log), so they are read from --data-root
(default: the main checkout of this repository).
"""
import argparse
import concurrent.futures
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import final_batch_plan as P  # noqa: E402
import results_manifest  # noqa: E402

RECORD = ROOT / "config/final_batch_coverage.json"
CPUS = "0-7,16-23"                # off the measurement CPUs (scripts/bench_lock.sh)
GENERATOR = "tools/regenerate_paper.sh"
# Copied into every sandbox (generators write here, or resolve the repository root from here).
COPY = ("tools", "scripts", "figures", "paper", "config", "prereg/design", "run_experiment.py",
        "run_experiment_ycsb.py", "churn.py", "churn_ycsb.py", "cadence.py", "cadence_ycsb.py",
        "deployment/openwhisk/analysis")
LINK = ("workloads", "pipeline", "strategies")      # read only
# Linked child by child around the copied deployment/openwhisk/analysis, which step 5b writes and
# whose scripts take the repository root from their own resolved path.
LINK_CHILDREN = ("deployment", "deployment/openwhisk")
# Manifest entries the plan does not produce, with the reason. Kept in the restricted sandbox.
EXTERNAL = {
    "ow_native": "the second host's batch",
    "lambda_b2": "a Lambda batch",
    "matched_budget": "derived from the batch by tools/matched_budget.py; holds its PREREG.md",
    "readahead_pilot": "the pilot scripts/readahead_paper_macros.py reads until the manifest has the batch's readahead check",
}
SUBDIR_FAMILY = {"main": "A", "lp": "B", "layout": "C", "top15": "D", "whole": "E", "k4092": "K"}
OUTPUTS = ("paper/figures/*.pdf", "paper/figures/*.png", "paper/figures/*.svg", "paper/tables/*.tex",
           "figures/out/16_ram_pressure_sweep.png", "figures/out/20_lambda_residency.png")
# What generators_hash covers: the script and every file it runs or imports.
ANALYSIS = "deployment/openwhisk/analysis"
GENERATOR_FILES = (GENERATOR, f"{ANALYSIS}/compare_effectiveness.py", f"{ANALYSIS}/build_revised_freeze.py",
                   f"{ANALYSIS}/revised_effectiveness_stats.py",
                   "tools/results_manifest.py", "tools/stats_uncertainty.py", "tools/matched_budget.py",
                   "tools/compare_hosts_e2e.py", "tools/paper_refresh.py", "tools/paper_refresh_claims.py",
                   "run_experiment.py", "scripts/r1_paper_macros.py", "scripts/aging_paper_macros.py",
                   "scripts/readahead_paper_macros.py", "scripts/r3_analysis.py", "prereg/design/pager_lru_sim.py",
                   "figures/16_ram_pressure_sweep.py", "figures/20_lambda_residency.py", "figures/plot_utils.py",
                   "figures/pub_style.py")


def output_globs(sb):
    """OUTPUTS plus the derived comparison tables, whose directories the manifest names."""
    mb, batch, ow = (results_manifest.relpath(n, sb) for n in ("matched_budget", "batch", "ow_native"))
    return OUTPUTS + (f"{mb}/{Path(batch).name}.*", f"{ow}/host_comparison.*")
KEY = ("dataset", "family", "workload", "db", "strategy", "arm", "setting")


# A cell's dataset: the manifest name of today's data of that kind, or the runner's name.
DATASET_OF = {"A": "batch", "B": "batch", "C": "batch", "D": "batch", "E": "batch", "K": "batch",
              "grace": "grace_check", "ram": "ram_pressure", "aging": "aging", "R3": "r3", "ycsb": "ycsb",
              "R1a": "r1", "readahead": "readahead"}


def plan_groups(plan, count="runs"):
    """{key: runs} for the plan's cells, pooled over seeds (count="reps": the kept reps)."""
    out = {}
    for i in plan:
        for c in i.cells:
            k = (DATASET_OF[c.family], c.family, c.workload, c.db, c.strategy, c.arm, c.setting)
            out[k] = out.get(k, 0) + getattr(c, count)
    return out


# ------------------------------------------------------------------ today's data, per dataset
def _rows(path):
    with open(path, newline="") as f:
        r = csv.DictReader(f)
        return r.fieldnames, list(r)


def _filter_csv(path, drop):
    """Rewrite path without the rows drop(row) selects; a file that loses no row keeps its bytes."""
    fields, rows = _rows(path)
    kept = [r for r in rows if not drop(r)]
    if len(kept) == len(rows):
        return
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(kept)


class RawCsv:
    """A dataset of run_experiment raw.csv files: (path glob, key of a file's rows)."""

    def __init__(self, name, glob, family_setting, also=()):
        self.name, self.glob, self.family_setting, self.also = name, glob, family_setting, also
        self.dataset = name

    def files(self, d):
        return [p for p in sorted(d.glob(self.glob)) if self.family_setting(p)]

    def key(self, p, r):
        fam, setting = self.family_setting(p)
        return (self.name, fam, r["workload"], r["db"], r["strategy"], r["arm"], setting)

    def groups(self, d):
        return {self.key(p, r) for p in self.files(d) for r in _rows(p)[1]}

    def remove(self, d, keys):
        for p in self.files(d):
            for q in (p,) + tuple(p.with_name(n) for n in self.also if p.with_name(n).exists()):
                _filter_csv(q, lambda r: self.key(p, r) in keys)
            # the hotset a strategy delivered belongs to its cells; it goes when no arm is left
            left = {(r["workload"], r["db"], r["strategy"]) for r in _rows(p)[1]}
            for h in p.parent.glob("work/hotset_*.csv"):
                if not any(h.name == f"hotset_{w}_{db}_{s}.csv" for w, db, s in left):
                    h.unlink()


class Summaries:
    """The summary.csv files the portability chain reads from one manifest entry
    (compare_effectiveness.py's per-cell sources). Their rows stand in for cells of the plan
    dataset `dataset`: the family is the plan's for that (workload, db, strategy, arm), or "-"
    for a row the plan has no cell for."""

    def __init__(self, name, dataset, glob):
        self.name, self.dataset, self.glob = name, dataset, glob

    def files(self, d):
        return sorted(d.glob(self.glob))

    def key(self, r):
        cell = (self.dataset, r["workload"], r["db"], r["strategy"], r["arm"])
        return (self.dataset, _plan_family().get(cell, "-")) + cell[1:] + ("",)

    def groups(self, d):
        return {self.key(r) for p in self.files(d) for r in _rows(p)[1]}

    def remove(self, d, keys):
        for p in self.files(d):
            _filter_csv(p, lambda r: self.key(r) in keys)

    def strip(self, d):
        """Leave only the files the chain is declared to read, so (b) fails if it reads another."""
        keep = set(self.files(d))
        for p in d.rglob("*"):
            if p.is_file() and p not in keep:
                p.unlink()


def _plan_family(cache={}):
    """{(dataset, workload, db, strategy, arm): family} of the plan's cells without a setting."""
    if not cache:
        for k in plan_groups(P.build()):
            if not k[6]:
                assert cache.setdefault((k[0],) + k[2:6], k[1]) == k[1], k
    return cache


class R1Runs:
    name = dataset = "r1"
    RUN = re.compile(r"^(?P<arm>[BC])-(?P<w>[ABC])-s\d+-N(?P<n>\d+)-r\d+$")

    def key(self, p):
        m = self.RUN.match(p.name) if p.parent.name == "R1a" else None
        return ("r1", "R1a", m["w"], "orig", "N" + m["n"], m["arm"], "sqlite_default") if m and m["arm"] == "B" else \
            ("r1", p.parent.name, p.name, "", "", "", "")

    def groups(self, d):
        return {self.key(p) for sub in ("R1a", "R1b") for p in (d / sub).glob("*")}

    def remove(self, d, keys):
        for sub in ("R1a", "R1b"):
            for p in list((d / sub).glob("*")):
                if self.key(p) in keys:
                    shutil.rmtree(p)


class Aging:
    """seedNN/aging_evolution.csv of the aging batch: one row per (workload, checkpoint, strategy)."""
    name = dataset = "aging"

    def files(self, d):
        return sorted(d.glob("seed[0-9][0-9]/aging_evolution.csv"))

    def key(self, r):
        return ("aging", "aging", r["workload"], r["layout"], r["strategy"], f"ckpt{int(r['checkpoint']):02d}", "")

    def groups(self, d):
        return {self.key(r) for p in self.files(d) for r in _rows(p)[1]}

    def remove(self, d, keys):
        for p in self.files(d):
            _filter_csv(p, lambda r: self.key(r) in keys)


class Absent:
    """A plan dataset with a generator and no data today: the generator reads it once the
    manifest has its entry, and its tests are how its reads are shown until then."""

    def __init__(self, name, why):
        self.name = self.dataset = name
        self.why = why


DATASETS = (
    RawCsv("batch", "seed[0-9][0-9]/*/raw.csv", lambda p: (SUBDIR_FAMILY[p.parent.name], "") if p.parent.name in SUBDIR_FAMILY else None),
    RawCsv("grace_check", "sleep*ms/raw.csv", lambda p: ("grace", p.parent.name)),
    # figures/16 reads cap_*/summary.csv, which no generator rebuilds from raw.csv
    RawCsv("ram_pressure", "cap_*/raw.csv", lambda p: ("ram", p.parent.name), also=("summary.csv",)),
    R1Runs(),
    Summaries("rws_ycsb_zipf", "ycsb", "summary.csv"),
    Summaries("rws_ycsb_uniform", "ycsb", "summary.csv"),
    Summaries("rws_ycsb_h01", "ycsb", "summary.csv"),
    Summaries("rws_chit", "batch", "summary.csv"),
    Summaries("rws_chit_k40_k92", "batch", "seed[0-9][0-9]/summary.csv"),
    Summaries("rws_ablation", "batch", "seed[0-9][0-9]/summary.csv"),
    Summaries("rws_matrix", "batch", "summary.csv"),
    Summaries("rws_seeds", "batch", "seed[0-9][0-9]/summary.csv"),
    Summaries("rws_learned", "batch", "seed[0-9]*/summary.csv"),
    Aging(),
    Absent("r3", "no R3 run exists and none may be read before the batch; scripts/r3_analysis.py reads every scheduled run "
                 "(tests.test_r3_analysis, synthetic runs)"),
    Absent("readahead", "scripts/check_readahead.py has not run in a batch; scripts/readahead_paper_macros.py reads every "
                        "record and needs both (tests.test_paper_macros); today it reads the pilot"),
)
PRESENT = tuple(ds for ds in DATASETS if not isinstance(ds, Absent))


def _dir(sb, ds):
    return sb / results_manifest.relpath(ds.name, sb)


def todays_groups(sb):
    """{key: [manifest entries holding rows of it]} over every dataset."""
    out = {}
    for ds in PRESENT:
        for k in ds.groups(_dir(sb, ds)):
            out.setdefault(k, []).append(ds.name)
    return out


# ------------------------------------------------------------------------------- sandbox
def _git_files(root, path):
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", path], capture_output=True, text=True, check=True).stdout
    return [f for f in out.split("\0") if f]


def _copy_tracked(root, path, sb):
    for f in _git_files(root, path):
        if (root / f).is_file():
            (sb / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / f, sb / f)


def data_root(root=ROOT):
    """The main checkout: it holds the gitignored R1 run logs."""
    common = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True, check=True).stdout.strip()
    return Path(common).parent


def make_sandbox(sb, root=ROOT, data=None):
    """A copy of the tracked files the generators touch, with results/ whole. paper/ is its own
    repository; its tracked files are copied the same way."""
    sb = Path(sb)
    for p in COPY:
        _copy_tracked(root, p, sb)
    for f in _git_files(root / "paper", "."):
        (sb / "paper" / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / "paper" / f, sb / "paper" / f)
    for p in LINK:
        (sb / p).symlink_to(root / p)
    for d in LINK_CHILDREN:
        for p in (root / d).iterdir():
            if not (sb / d / p.name).exists():
                (sb / d / p.name).symlink_to(p)
    _copy_tracked(root, "results", sb)
    r1 = results_manifest.relpath("r1", root)
    src = (data or data_root(root)) / r1
    logs = [p for p in src.glob("R1a/*/attempt-*/run-*.log")]
    if not logs:
        raise SystemExit(f"no R1 run logs under {src}: scripts/r1_paper_macros.py cannot run (they are gitignored; pass --data-root)")
    for p in logs:
        dest = sb / r1 / p.relative_to(src)
        if dest.parent.is_dir():
            shutil.copy2(p, dest)
    for d in (sb, sb / "paper"):
        subprocess.run(["git", "init", "-q", str(d)], check=True)     # the script ends with git status
    return sb


def clone_sandbox(base, sb):
    shutil.copytree(base, sb, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    return Path(sb)


def restrict(sb, keep):
    """Leave in results/ only the plan's groups of each dataset, and EXTERNAL. Of the portability
    chain's source directories only the declared summary files stay."""
    entries = results_manifest.load(sb)
    kept_dirs = {entries[n]["dir"] for n in [ds.name for ds in PRESENT] + list(EXTERNAL)}
    removed = {}
    for ds in PRESENT:
        extra = ds.groups(_dir(sb, ds)) - keep
        ds.remove(_dir(sb, ds), extra)
        removed[ds.name] = sorted(extra)
        if isinstance(ds, Summaries):
            ds.strip(_dir(sb, ds))
    for p in sorted((sb / "results").rglob("*"), reverse=True):      # children before their directory
        rel = p.relative_to(sb).as_posix()
        if any(rel == k or rel.startswith(k + "/") for k in kept_dirs) or rel == "results/manifest.json":
            continue
        if p.is_file() or p.is_symlink():
            p.unlink()
        elif not any(p.iterdir()):
            p.rmdir()
    return removed


def run_generators(sb, cpus=CPUS):
    """Run the generators in sb; {output: sha256} with the exit code and the checked output."""
    env = dict(os.environ, SOURCE_DATE_EPOCH="0", PYTHONDONTWRITEBYTECODE="1", MPLBACKEND="Agg")
    env.pop("EXPERIMENT_ROOT", None)
    r = subprocess.run(["taskset", "-c", cpus, "bash", GENERATOR], cwd=sb, env=env, capture_output=True, text=True)
    text = (r.stdout + "\n--stderr--\n" + "\n".join(l for l in r.stderr.splitlines() if "findfont" not in l)).replace(str(sb), "<sb>")
    tail = text[text.find("== 5. figures"):] if "== 5. figures" in r.stdout else text
    tail = tail.split("== files that did not reproduce")[0]
    fp = {"rc": str(r.returncode), "log": hashlib.sha256(tail.encode()).hexdigest()}
    for pat in output_globs(sb):
        for p in sorted(sb.glob(pat)):
            fp[p.relative_to(sb).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return fp, tail


def diff(full, other):
    return sorted(k for k in set(full) | set(other) if full.get(k) != other.get(k))


def _error_line(tail):
    lines = [l for l in tail.splitlines() if l.strip() and not l.startswith(" ")]
    err = [l for l in lines if re.match(r"^\w*(Error|Exception)\b|^error:|^MISMATCH|^FAIL", l)]
    return (err or lines[-1:] or [""])[-1][:200]


def withhold(sb, key):
    """Remove one cell group's rows from every directory that holds some."""
    for ds in PRESENT:
        ds.remove(_dir(sb, ds), {key})


def _withhold(args):
    base, work, key, full, cpus = args
    with tempfile.TemporaryDirectory(dir=work) as t:
        sb = clone_sandbox(base, Path(t) / "sb")
        withhold(sb, key)
        fp, tail = run_generators(sb, cpus)
    changed = diff(full, fp)
    if not changed:
        return key, {"read": False}
    return key, {"read": True, "changed": changed, **({"failed": _error_line(tail)} if fp["rc"] != "0" else {})}


def unread(rec):
    return {k for k, v in rec["a_groups"].items() if not v["read"]}


UNREAD = ROOT / "config/final_batch_unread.tsv"
WHY_KEPT = {
    "warmup": "0 kept reps: run_experiment.py launches the pread and async warmup at --pread-reps 0 and --async-reps 0",
    "head-to-head": "tools/native_headtohead*.sh have no flag for it: with PREAD_REPS=0 Run-B leaves no summary row and the fold fails its own check",
    "aging": "the runner measures every checkpoint on the way to the last; no flag skips one",
    "shared arm": "its arm is read for another cell of the same invocation; removing the cell needs a second invocation, "
                  "which takes strategies out of the rotation with the baseline and the strategies they are compared with",
}


def why_kept(key, kept_reps):
    """The reason an unread group cannot be dropped with a flag of its invocation."""
    dataset = key.split("/")[0]
    if kept_reps == 0:
        return "warmup"
    return {"ycsb": "head-to-head", "aging": "aging"}.get(dataset, "shared arm")


def unread_list(rec, plan):
    """{group: (runs, reason key)} for the record's unread groups."""
    kept = {"/".join(k): reps for k, reps in plan_groups(plan, "reps").items()}
    return {k: (rec["a_groups"][k]["runs"], why_kept(k, kept[k])) for k in sorted(unread(rec))}


def write_unread(rec, plan, path=UNREAD):
    rows = unread_list(rec, plan)
    lines = ["# Plan cell groups no generator reads (tools/final_batch_coverage.py unread, from config/final_batch_coverage.json)",
             "# and that no flag of an existing invocation removes. The unread arms a flag does remove are out of the plan",
             "# (tools/final_batch_plan.py, Scope.unread_arms). Columns: dataset/family/workload/db/strategy/arm/setting, runs over",
             "# the batch, why it stays."] + [f"# {k}: {v}" for k, v in WHY_KEPT.items()]
    lines += [f"{k}\t{runs}\t{why}" for k, (runs, why) in rows.items()]
    Path(path).write_text("\n".join(lines) + "\n")
    return rows


def stale(rec, root=ROOT):
    """Why the record does not prove coverage of the current plan by the current generators."""
    out = []
    if rec["plan_hash"] != P.plan_hash(P.build()):
        out.append("the plan changed since the record was made")
    if rec["generators_hash"] != generators_hash(root):
        out.append("a generator changed since the record was made")
    if rec["partial"]:
        out.append("the record covers only some cell groups (--only)")
    if not rec["b_restricted_identical"]:
        out.append(f"(b) fails: outputs differ on the plan's cells alone: {rec['b_restricted_diff']}")
    return out


def generators_hash(root=ROOT):
    """Hash of GENERATOR_FILES and the paper repository's generators."""
    h = hashlib.sha256()
    files = list(GENERATOR_FILES) + ["paper/" + f for f in _git_files(root / "paper", ".") if f.endswith(".py")]
    for f in sorted(files):
        h.update(f.encode() + b"\0" + (root / f).read_bytes())
    return h.hexdigest()


def coverage(work, jobs=6, only=None, root=ROOT, data=None, log=lambda *a: print(*a, flush=True)):
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    plan = P.build()
    pg = plan_groups(plan)
    base = make_sandbox(work / "base", root, data)
    today = todays_groups(base)
    full, tail = run_generators(clone_sandbox(base, work / "full"))
    if full["rc"] != "0":
        raise SystemExit("the generators fail on today's full data:\n" + tail)
    again, _ = run_generators(clone_sandbox(base, work / "full2"))
    if diff(full, again):
        raise SystemExit(f"the generators are not deterministic: {diff(full, again)}")
    log(f"full run: {len(full) - 2} outputs, deterministic")

    rsb = clone_sandbox(base, work / "restricted")
    removed = restrict(rsb, set(pg))
    rfp, rtail = run_generators(rsb)
    b_diff = diff(full, rfp)
    log(f"(b) restricted to the plan: {'byte-identical' if not b_diff else 'DIFFERS: ' + ', '.join(b_diff)}")

    testable = sorted(k for k in pg if k in today)
    if only:
        testable = [k for k in testable if re.search(only, "/".join(k))]
    groups = {}
    with concurrent.futures.ProcessPoolExecutor(jobs) as ex:
        for n, (key, res) in enumerate(ex.map(_withhold, [(base, work, k, full, CPUS) for k in testable]), 1):
            groups["/".join(key)] = dict(res, runs=pg[key], data=today[key])
            log(f"(a) [{n}/{len(testable)}] {'/'.join(key)}: {'read' if res['read'] else 'UNREAD'}")
    handled = {k for k in pg if k[0] in {ds.dataset for ds in DATASETS}}
    return {
        "plan_hash": P.plan_hash(plan),
        "generators_hash": generators_hash(root),
        "generator": GENERATOR,
        "full_fingerprint": full,
        "b_restricted_identical": not b_diff,
        "b_restricted_diff": b_diff,
        "b_restricted_error": _error_line(rtail) if rfp["rc"] != "0" else "",
        "b_removed_as_outside_plan": {n: ["/".join(k) for k in ks] for n, ks in removed.items()},
        "a_groups": groups,
        "a_no_data_today": {"/".join(k): pg[k] for k in sorted(handled) if k not in today},
        "a_no_data_reason": {ds.name: ds.why for ds in DATASETS if isinstance(ds, Absent)},
        # datasets the restricted sandbox does not hold at all: (b) identical means no generator reads them
        "a_dataset_without_generator": {n: sum(r for k, r in pg.items() if k[0] == n)
                                        for n in sorted({k[0] for k in pg} - {ds.dataset for ds in DATASETS})},
        "partial": bool(only),
    }


def report(rec, out=print):
    out(f"(b) restricted to the plan: {'byte-identical' if rec['b_restricted_identical'] else 'DIFFERS ' + str(rec['b_restricted_diff'])}")
    g = rec["a_groups"]
    not_read = {k: g[k] for k in unread(rec)}
    failed = {k: v for k, v in g.items() if v.get("failed")}
    out(f"(a) {len(g)} cell groups with data today: {len(g) - len(not_read)} read ({len(failed)} of them by a generator failing), {len(not_read)} unread")
    for k, v in sorted(not_read.items()):
        out(f"  unread  {k}  runs={v['runs']}")
    by_dataset = {}
    for k in rec["a_no_data_today"]:
        by_dataset.setdefault(k.split("/")[0], []).append(k)
    for ds, ks in sorted(by_dataset.items()):
        out(f"(a) no data today, {ds}: {len(ks)} groups" + (f" ({rec['a_no_data_reason'][ds]})" if ds in rec.get("a_no_data_reason", {})
                                                             else ": " + ", ".join(sorted(ks))))
    out(f"(a) datasets no generator reads: {rec['a_dataset_without_generator']}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["run", "report", "unread"])
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--only")
    ap.add_argument("--work")
    ap.add_argument("--data-root")
    ap.add_argument("--out", default=str(RECORD))
    a = ap.parse_args(argv)
    if a.cmd == "report":
        return report(json.loads(Path(a.out).read_text()))
    if a.cmd == "unread":
        rows = write_unread(json.loads(Path(a.out).read_text()), P.build())
        by = {}
        for runs, why in rows.values():
            by[why] = (by.get(why, (0, 0))[0] + 1, by.get(why, (0, 0))[1] + runs)
        for why, (n, runs) in sorted(by.items()):
            print(f"{why}: {n} groups, {runs} runs")
        return None
    with tempfile.TemporaryDirectory() as t:
        rec = coverage(a.work or t, a.jobs, a.only, data=Path(a.data_root) if a.data_root else None)
    Path(a.out).write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")
    report(rec)


if __name__ == "__main__":
    main()
