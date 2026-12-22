#!/usr/bin/env python3
"""The frozen hotsets of the final batch: the files every runner reads, and how they were made.

PI decisions of 2026-12-22: the whole batch runs on the hotsets unified_v7 delivered, which are
the page lists #4's predictions used, and no hotset is generated inside the batch. A set that
follows page residency may not come out byte for byte the same twice, so every runner copies its
hotsets from committed files (scripts/frozen_hotsets.py), as run_r3 always did.

config/final_batch_hotsets.json (LIST) is the one file that holds the list and its sha256 values:
  prediction_commit                the commit of predictions/heldout.json (17927e6 on r4-predictions)
  prediction_path  {path: sha256}  the 120 unified_v7 hotset files model/heldout.py opened
                                   (audit/heldout-hotset-list.py), each with the sha256 of
                                   `git show <prediction_commit>:<path>`. run_r3 reads its page
                                   lists from these files directly.
  delivered        {invocation: {path under its output directory: sha256}}  every hotset file a
                                   runner of the plan puts in its work/: the warmer-format hotsets
                                   of run_experiment.py and the head-to-head scripts, their
                                   baseline reference lists (refhotset_*, read only by
                                   --verify-hotset) and the aging runner's two t = 0 hotsets; and
                                   the page lists run_r3 puts in plans/<W>-s<NN>/: its copies of
                                   the three prediction-path lists, Dump-Skel (the hybrid arm's
                                   --bg-plan) and union (--verify-hotset). The
                                   bytes of an entry are hotsets/final_batch/<sha256>.csv (STORE).
                                   For families A to E and the grace and RAM runs they are
                                   unified_v7's delivered files, byte for byte.
  reference        {invocation: what `delivered` was compared with when the list was made}
  sources          {path: sha256}  a record, not an input of the batch: the residency and
                                   selection files under strategies/ and the classify CSVs the
                                   store was built from

scripts/final_batch.py refuses to start, and voids a block at its start, unless check_inputs
passes: the list names PREDICTION_COMMIT and exactly PREDICTION_PATHS, every hotset file the
plan's runners write (expected) is listed, each listed sha256 has its store file with those
bytes, the store holds no other file, and the prediction-path files are the prediction commit's.
It fails a block whose invocation left anything but its `delivered` entry (check_delivered).

  python3 tools/final_batch_hotsets.py generate [--data-root DIR] [--audit-list FILE] [--aging]
      write LIST and STORE. FILE is audit/heldout-hotset-list.py's output; without it the paths of
      the current LIST stay. Without --aging the aging entries of the current LIST stay.
  python3 tools/final_batch_hotsets.py verify [--data-root DIR]     rebuild and compare with LIST
  python3 tools/final_batch_hotsets.py check                        check_inputs on this checkout

generate and verify build every hotset with the runners' own code (run_experiment.select_pages
and build_hotset; train_markov.py for the head-to-head's learned hotsets; run_r3.plan_files), in a temporary
directory, on CPUs outside the bench lock's set. They read the gitignored per-seed inputs from
--data-root (default: the main checkout). Nothing is measured and no lock is taken.

--aging also builds the aging runner's t = 0 hotsets with churn.py's own steps (aging_t0). They
follow page residency: each one needs a machine-wide drop-caches and one harness run, so --aging
stops while the bench lock is held, and verify does not rebuild them. The harness and
residency_checker binaries are --data-root's, and the harness runs on a CPU outside the bench
lock's set.
"""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "scripts"), str(ROOT)]      # run_experiment_ycsb.py imports run_experiment
import final_batch_env as E  # noqa: E402
import final_batch_plan as P  # noqa: E402
import frozen_hotsets as F  # noqa: E402

LIST, STORE = F.LIST, F.STORE
PREDICTION_COMMIT = "17927e6c31360c811a58095c2383549dcce064b8"
# The 120 files model/heldout.py opened at that commit (audit/heldout-hotset-list.py), fixed here so
# that the list cannot narrow or move them: check_inputs compares the list with these two constants.
PREDICTION_PATHS = frozenset(f"results/unified_v7/seed{n:02d}/main/work/hotset_{w}_orig_{s}.csv"
                             for n in range(1, 11) for w in "ABC"
                             for s in ("2d", "2e_K10", "2f_slru", "2f_top14" if w == "C" else "2f_top28"))
V7 = "results/unified_v7"
SOURCE_DIRS = ("strategies/", "pipeline/preparation/layout_rewriter/runs/")
YCSB_RUNS = (("main", P.YCSB_OURS), ("lp", P.STRATS_LP), ("learned", P.YCSB_LEARNED))
AGING_T0_CPU = 4                    # outside bench_lock.sh's 8-15
HOTSET_FILES = ("hotset_*.csv", "refhotset_*.csv", "aging_2e_*.csv", "aging_l92_*.csv")
R3_DERIVED = ("Dump-Skel", "union")     # the page lists run_r3.plan_files derives from the three it copies


class HotsetError(Exception):
    pass


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def r3_plans(inv, cfg):
    """{page list run_r3 puts under its output directory: the prediction-path file it is a copy
    of, or None for a list run_r3 derives}."""
    return {f"plans/{w}-s{inv.block:02d}/{name}.csv": cfg["plan_source"].format(w=w, seed=inv.block, stem=cfg["plans"][name]) if name in cfg["plans"] else None
            for w in cfg["workloads"] for name in (*cfg["plans"], *R3_DERIVED)}


def expected(inv, cfg=None):
    """The hotset files the invocation's runner puts under its output directory."""
    def run(prefix, cells):
        return {f"{prefix}work/refhotset_{c.db}.csv" if c.strategy == "baseline" else f"{prefix}work/hotset_{c.workload}_{c.db}_{c.strategy}.csv"
                for c in cells}
    if inv.runner == "run_experiment":
        return run("", inv.cells)
    if inv.runner == "ycsb":
        return set().union(*(run(f"seed{inv.block}/{name}/", [c for c in inv.cells if c.strategy in strategies + ("baseline",) * (name == "main")])
                             for name, strategies in YCSB_RUNS))
    if inv.runner == "aging":
        return {f"work/aging_{kind}_{c.workload}_{c.db}.csv" for c in inv.cells for kind in ("2e", "l92")}
    if inv.runner == "run_r3":
        return set(r3_plans(inv, cfg or P.r3_config()))
    return set()


def frozen(inv):
    """Whether the invocation's runner reads hotsets, which the list then freezes."""
    return bool(expected(inv))


def sha256_at(commit, path, root=ROOT):
    """sha256 of `git show <commit>:<path>`; None when the commit has no such file."""
    r = subprocess.run([*E.GIT, "-C", str(root), "show", f"{commit}:{path}"], env=E.git_env(), capture_output=True)
    return hashlib.sha256(r.stdout).hexdigest() if r.returncode == 0 else None


def load(root=ROOT):
    try:
        return json.loads((Path(root) / LIST).read_text())
    except FileNotFoundError:
        raise HotsetError(f"{LIST} does not exist; make it with tools/final_batch_hotsets.py generate") from None


def r3_hotsets(plan, root=ROOT):
    cfg = P.r3_config(root)
    return sorted({f for i in plan if i.runner == "run_r3" for f in P.r3_inputs(i.block, cfg) if "/work/hotset_" in f})


def check_inputs(plan, root=ROOT):
    """Raise HotsetError unless this checkout holds the frozen hotsets the plan runs on, and no others."""
    root, lst = Path(root), load(root)
    commit = lst["prediction_commit"]
    if commit != PREDICTION_COMMIT:
        raise HotsetError(f"{LIST} names the prediction commit {commit}, not {PREDICTION_COMMIT}")
    if set(lst["prediction_path"]) != PREDICTION_PATHS:
        odd = sorted(set(lst["prediction_path"]) ^ PREDICTION_PATHS)
        raise HotsetError(f"{LIST} does not list the 120 page lists of the predictions: {', '.join(odd[:3])}")
    if subprocess.run([*E.GIT, "-C", str(root), "cat-file", "-e", f"{commit}^{{commit}}"], env=E.git_env(), capture_output=True).returncode != 0:
        raise HotsetError(f"the prediction commit {commit} is not in this repository, so the page lists cannot be compared with it")
    moved = [f"{p} is not the file of the prediction commit {commit[:7]}" for p, digest in sorted(lst["prediction_path"].items())
             if sha256_at(commit, p, root) != digest]
    if moved:
        raise HotsetError(f"{len(moved)} page list(s) of {LIST} differ from the predictions': " + "; ".join(moved[:3]))
    outside = [f for f in r3_hotsets(plan, root) if f not in lst["prediction_path"]]
    if outside:
        raise HotsetError(f"run_r3 would read page lists the predictions did not: {', '.join(outside[:3])}")
    cfg = P.r3_config(root)
    want = {i.id: expected(i, cfg) for i in plan if frozen(i)}
    diff = sorted(set(lst["delivered"]) ^ set(want)) or sorted(f"{i}/{f}" for i, files in want.items() for f in files ^ set(lst["delivered"][i]))
    if diff:
        raise HotsetError(f"the plan's runners would read hotsets {LIST} does not freeze, or it freezes others: "
                          f"{', '.join(diff[:5])}{' ...' if len(diff) > 5 else ''}")
    bad = [f"{STORE}/{d}.csv is missing" if not F.store_path(d, root).is_file() else f"{STORE}/{d}.csv has sha256 {sha256(F.store_path(d, root))}"
           for d in sorted({d for files in lst["delivered"].values() for d in files.values()})
           if not F.store_path(d, root).is_file() or sha256(F.store_path(d, root)) != d]
    named = {f"{d}.csv" for files in lst["delivered"].values() for d in files.values()}
    bad += [f"{STORE}/{p.name} is not a file {LIST} names" for p in sorted((root / STORE).glob("*")) if p.name not in named]
    for inv in plan:
        if inv.runner == "run_r3":
            bad += [f"run_r3 would deliver {lst['delivered'][inv.id][f]} as {inv.id}/{f}, not the prediction path's {lst['prediction_path'][src]}"
                    for f, src in sorted(r3_plans(inv, cfg).items()) if src and lst["delivered"][inv.id][f] != lst["prediction_path"][src]]
    for path, digest in sorted(lst["prediction_path"].items()):
        p, a = root / path, lst["delivered"].get(f"s{int(path.split('/')[2][4:]):02d}/A", {}).get(f"work/{Path(path).name}")
        if not p.is_file():
            bad.append(f"{path} is missing")
        elif sha256(p) != digest:
            bad.append(f"{path} has sha256 {sha256(p)}, not {digest}")
        elif a != digest:
            bad.append(f"family A would deliver {a} as {Path(path).name}, not the prediction path's {digest}")
    if bad:
        raise HotsetError(f"{len(bad)} frozen hotset file(s) differ from {LIST}: " + "; ".join(bad[:5]) + (" ..." if len(bad) > 5 else ""))
    return lst


def delivered_files(out):
    """{path under out: sha256} of every hotset file a runner left there."""
    out = Path(out)
    if not out.is_dir():
        return {}
    files = [p for pat in HOTSET_FILES for p in sorted(out.rglob(pat)) if p.parent.name == "work"]
    files += [p for p in sorted(out.glob("plans/*/*.csv")) if p.name != "oracle.csv"]      # run_r3's page lists
    return {p.relative_to(out).as_posix(): sha256(p) for p in files}


def check_delivered(inv, out, lst):
    """(what the invocation delivered, [why it is not the frozen set])."""
    found = delivered_files(out)
    if not frozen(inv):
        return found, []
    want, bad = lst["delivered"][inv.id], []
    bad += [f"{f} was not delivered" for f in sorted(set(want) - set(found))]
    bad += [f"{f} is not a frozen hotset" for f in sorted(set(found) - set(want))]
    bad += [f"{f} has sha256 {found[f]}, not {want[f]}" for f in sorted(set(want) & set(found)) if found[f] != want[f]]
    return found, bad


# ------------------------------------------------------------- building, with the runners' code
_opened = None


def _hook(event, args):
    if _opened is not None and event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
        _opened.add(os.path.abspath(os.fsdecode(args[0])))


sys.addaudithook(_hook)


def _runner(script, data):
    """A fresh copy of a runner module that reads its inputs under `data`."""
    old = os.environ.get("EXPERIMENT_ROOT")
    os.environ["EXPERIMENT_ROOT"] = str(data)
    try:
        spec = importlib.util.spec_from_file_location(script.replace(".py", "_frozen"), ROOT / script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        os.environ.pop("EXPERIMENT_ROOT") if old is None else os.environ.update(EXPERIMENT_ROOT=old)
    return mod


def _build(rx, cells, dest, classify):
    """run_experiment.cmd_run's hotset step for (workload, db, strategy) cells, the baseline's
    reference list included; {file name: bytes}."""
    out = {}
    for w, db, s in cells:
        cl = classify.get(db) or classify.setdefault(db, rx.load_classify(db))
        if s == "baseline":
            f = dest / f"refhotset_{db}.csv"
            rx.build_hotset(set(cl.keys()), cl, f)
        else:
            st = rx.resolve_strategy(s)
            pages = rx.select_pages(st, w, db, cl)
            f = dest / f"hotset_{w}_{db}_{s}.csv"
            if st["kind"] == "lp":
                rx.build_hotset(pages, cl, f, order=st["order"], seed=st.get("seed"))
            else:
                rx.build_hotset(pages, cl, f)
        out[f.name] = f.read_bytes()
    return out


def _cells(inv, strategies=None):
    return list(dict.fromkeys((c.workload, c.db, c.strategy) for c in inv.cells if strategies is None or c.strategy in strategies))


def _train(data, w, seed, dest):
    """The head-to-head scripts' learned LOSO hotsets of one fold, as they train them."""
    R = _runner("run_experiment_ycsb.py", data)
    train = [str(s) for s in P.SEEDS if s != seed]
    subprocess.run([sys.executable, str(ROOT / "strategies/learned/train_markov.py"),
                    "--db", str(R.resolve_pointer(R.DBS["orig"])), "--classify", str(R.resolve_pointer(R.CLASSIFY["orig"])),
                    "--w", w, "--layout", "orig", "--test-seed", str(seed), "--train-seeds", *train, "--budget", "14,28",
                    "--workload-pattern", f"workloads_refined/traces/seeds/workload_{w}_{{s}}.txt",
                    "--artifact-dir", str(dest / "models"), "--runs-dir", str(dest / "hotsets")],
                   cwd=data, check=True, capture_output=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    return dest / "hotsets"


INPUT_DIRS = ("strategies/access/runs", "strategies/slru/runs")
INPUT_FILES = (".csv", ".json")


def merged_inputs(data, dest):
    """A tree the runners can read: this checkout, with the per-seed inputs it lacks (gitignored)
    taken from `data`, and results/ from `data`. An input both hold (INPUT_FILES) must be the same
    file. The scripts and the links to binaries in those directories are this checkout's."""
    data, dest = Path(data), Path(dest)
    for d in INPUT_DIRS:
        (dest / d).mkdir(parents=True)
        for f in sorted({p.name for base in (ROOT, data) for p in (base / d).iterdir() if p.is_file()}):
            mine, theirs = ROOT / d / f, data / d / f
            if f.endswith(INPUT_FILES) and mine.is_file() and theirs.is_file() and mine.read_bytes() != theirs.read_bytes():
                raise HotsetError(f"{d}/{f} differs between {ROOT} and {data}")
            (dest / d / f).symlink_to(mine if mine.is_file() else theirs)
    (dest / "strategies/learned").symlink_to(ROOT / "strategies/learned")
    for d in ("pipeline", "workloads", "workloads_refined"):
        (dest / d).symlink_to(ROOT / d)
    (dest / "results").symlink_to(data / "results")
    return dest


def build(plan, data, log=lambda *a: None, compare=None):
    """(delivered, sources, reference, {sha256: bytes}) for the plan's run_experiment and
    head-to-head invocations, built from this checkout's inputs and the gitignored ones under `data`.
    `compare` compares a built set with the files frozen before the batch, as _reference does
    for the final batch; tools/r5_batch_hotsets.py passes its own."""
    global _opened
    if F.active():
        raise HotsetError(f"{F.ENV_ID} is set: the runners' builders stop on it")
    delivered, reference, opened, blobs = {}, {}, set(), {}
    with tempfile.TemporaryDirectory() as t:
        t = Path(t).resolve()
        tree = merged_inputs(Path(data).resolve(), t / "tree")
        for inv in plan:
            if inv.runner not in ("run_experiment", "ycsb"):
                continue
            _opened = set()
            try:
                if inv.runner == "run_experiment":
                    rx = _runner("run_experiment.py", tree)
                    rx.SEED = inv.block
                    got = {f"work/{n}": b for n, b in _build(rx, _cells(inv), t, {}).items()}
                else:
                    w, got = inv.cells[0].workload, {}
                    for run, strategies in YCSB_RUNS:
                        rx = _runner("run_experiment_ycsb.py", tree)
                        if run == "learned":
                            _opened, keep = None, _opened
                            rx.LEARNED_RUNS = _train(tree, w, inv.block, t / inv.id.replace("/", "_"))
                            _opened = keep
                            rx.SEED = inv.block
                        got.update({f"seed{inv.block}/{run}/work/{n}": b
                                    for n, b in _build(rx, _cells(inv, strategies + ("baseline",) * (run == "main")), t, {}).items()})
            finally:
                mine, _opened = _opened, None
            opened |= mine
            delivered[inv.id] = {f: hashlib.sha256(b).hexdigest() for f, b in got.items()}
            blobs.update({hashlib.sha256(b).hexdigest(): b for b in got.values()})
            reference[inv.id] = (compare or _reference)(inv, delivered[inv.id], tree)
            log(f"{inv.id}: {len(got)} hotsets, {reference[inv.id]}")
        sources = {}
        for p in sorted(opened):
            rel = next((os.path.relpath(p, b) for b in (tree, ROOT, Path(data).resolve()) if Path(b) in Path(p).parents), "")
            if rel.startswith(SOURCE_DIRS) and Path(p).is_file() and not rel.startswith(str(Path("strategies/learned"))):
                sources[rel] = sha256(p)
    return delivered, sources, reference, blobs


def _reference(inv, got, data):
    """Compare a built set with the files frozen before the batch; a difference is an error."""
    if inv.runner == "ycsb":
        w = inv.cells[0].workload
        for s in P.YCSB_LEARNED:
            n = s.rsplit("_", 1)[1]
            old = data / f"strategies/access/runs/learned_markov_{w}_orig_N{n}_test{inv.block}.csv"
            rx = _runner("run_experiment_ycsb.py", data)
            rx.LEARNED_RUNS, rx.SEED = old.parent, inv.block
            with tempfile.TemporaryDirectory() as t:
                ref = _build(rx, [(w, "orig", s)], Path(t), {})
            if hashlib.sha256(ref[f"hotset_{w}_orig_{s}.csv"]).hexdigest() != got[f"seed{inv.block}/learned/work/hotset_{w}_orig_{s}.csv"]:
                raise HotsetError(f"{inv.id}: the learned hotset trained today differs from {old}")
        return "learned hotsets equal those of strategies/access/runs; master hotsets built from the sources"
    fam = inv.outdir.split("/")[1] if inv.outdir.startswith("unified/") else "main"
    if fam == "k4092":
        return "built from the sources; unified_v7 has no K40 or K92 cells"
    v7 = data / V7 / f"seed{inv.block:02d}" / fam / "work"
    for rel, digest in got.items():
        ref = v7 / Path(rel).name
        if not ref.is_file():
            raise HotsetError(f"{inv.id}: unified_v7 has no {ref}")
        if sha256(ref) != digest:
            raise HotsetError(f"{inv.id}: {rel} built today differs from {ref}")
    return f"byte-identical to {V7}/seed{inv.block:02d}/{fam}/work"


def build_r3(plan, data, pred, log=lambda *a: None):
    """(delivered, reference, {sha256: bytes}) of the run_r3 invocations: the page lists
    run_r3.plan_files writes from this checkout's prediction-path files. `pred` is the list's
    prediction_path; a copy that is not its source's bytes is an error."""
    if F.active():
        raise HotsetError(f"{F.ENV_ID} is set: run_r3 would copy its page lists, not build them")
    cfg = P.r3_config()
    spec = importlib.util.spec_from_file_location("run_r3_frozen", ROOT / "scripts/run_r3.py")
    r3 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(r3)
    delivered, reference, blobs = {}, {}, {}
    with tempfile.TemporaryDirectory() as t:
        r3.ROOT = Path(t) / "tree"
        for inv in plan:
            if inv.runner != "run_r3":
                continue
            for f in P.r3_inputs(inv.block, cfg):
                if not (r3.ROOT / f).exists():
                    (r3.ROOT / f).parent.mkdir(parents=True, exist_ok=True)
                    (r3.ROOT / f).symlink_to(ROOT / f if (ROOT / f).is_file() else Path(data) / f)
            out = Path(t) / inv.id
            for w in cfg["workloads"]:
                r3.plan_files(cfg, out, w, inv.block)
            got = {f: (out / f).read_bytes() for f in sorted(r3_plans(inv, cfg))}
            delivered[inv.id] = {f: hashlib.sha256(b).hexdigest() for f, b in got.items()}
            for f, src in r3_plans(inv, cfg).items():
                if src and delivered[inv.id][f] != pred[src]:
                    raise HotsetError(f"{inv.id}: run_r3's {f} does not have the bytes of {src}")
            blobs.update({hashlib.sha256(b).hexdigest(): b for b in got.values()})
            reference[inv.id] = (f"{', '.join(cfg['plans'])}: byte-identical to the prediction-path files; "
                                 f"{', '.join(R3_DERIVED)}: as run_r3.plan_files derives them from those")
            log(f"{inv.id}: {len(got)} page lists, {reference[inv.id]}")
    return delivered, reference, blobs


# ------------------------------------------------------------- the aging runner's t = 0 hotsets
AGING_V2 = "results/aging_v2"


def aging_t0(seed, dest, data):
    """Run in a process of its own (main's aging-t0): churn.py's own steps up to the t = 0
    hotsets of one seed, written under dest. The database, workloads and classify CSV are this
    checkout's; the two binaries are `data`'s; the harness runs on AGING_T0_CPU."""
    import churn
    R = churn.R
    R.BH = Path(data) / R.BH.relative_to(R.ROOT)
    R.RESIDENCY_CHECKER = Path(data) / R.RESIDENCY_CHECKER.relative_to(R.ROOT)
    R.cpu_flag = lambda cpu: ["--cpu", str(AGING_T0_CPU)]
    dest = Path(dest)
    classify = R.load_classify("orig")
    for w in P.AGING_WORKLOADS:
        status = subprocess.run([str(ROOT / "scripts/bench_lock.sh"), "--status"], capture_output=True, text=True).stdout.strip()
        if status != "free":
            sys.exit(f"the bench lock is {status}: drop-caches would disturb the benchmark that holds it")
        workdb, _chunks, probes = churn._aging_setup(dest, R.resolve_pointer(R.DBS["orig"]), w, "orig", seed, P.AGING_CHECKPOINTS)
        churn._build_t0_hotsets(workdb, w, "orig", classify, probes[0], dest)
        if not (dest / f"aging_warm_{w}_orig" / "warm_ops.csv").is_file() or not (dest / f"aging_base_{w}_orig.csv").is_file():
            sys.exit(f"aging t = 0, seed {seed} {w}: the harness or residency_checker left no output")   # churn.py does not check them
        workdb.unlink()


def build_aging(plan, data, log=lambda *a: None):
    """(delivered, reference, {sha256: bytes}) of the aging invocations, generated now."""
    delivered, reference, blobs = {}, {}, {}
    ra = sorted({p.read_text().strip() for p in Path("/sys/block").glob("nvme*/queue/read_ahead_kb")})
    for inv in plan:
        if inv.runner != "aging":
            continue
        with tempfile.TemporaryDirectory(dir=ROOT / "results") as t:      # the disk the batch's copies are on
            subprocess.run([sys.executable, __file__, "aging-t0", str(inv.block), t, "--data-root", str(data)], check=True,
                           env={k: v for k, v in os.environ.items() if k != "EXPERIMENT_ROOT"})
            got = {f: (Path(t) / Path(f).name).read_bytes() for f in sorted(expected(inv))}
        if any(F.pages(b) < 1 for b in got.values()):
            raise HotsetError(f"{inv.id}: an aging t = 0 hotset came out empty")
        delivered[inv.id] = {f: hashlib.sha256(b).hexdigest() for f, b in got.items()}
        blobs.update({hashlib.sha256(b).hexdigest(): b for b in got.values()})
        old = Path(data) / AGING_V2 / f"seed{inv.block:02d}" / "work"
        same = [f for f, d in delivered[inv.id].items() if (old / Path(f).name).is_file() and sha256(old / Path(f).name) == d]
        reference[inv.id] = (f"generated {datetime.date.today()} by churn._build_t0_hotsets from this seed's probe_0, read_ahead_kb {'/'.join(ra)}; "
                             f"{len(same)} of {len(got)} byte-identical to {AGING_V2}/seed{inv.block:02d}/work")
        log(f"{inv.id}: {len(got)} hotsets, {reference[inv.id]}")
    return delivered, reference, blobs


def data_root(root=ROOT):
    common = subprocess.run([*E.GIT, "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            env=E.git_env(), capture_output=True, text=True, check=True).stdout.strip()
    return Path(common).parent


def generate(data, audit_list=None, log=print, aging=False):
    """(the list, {sha256: bytes} of its store). The prediction-path sha256 values come from the
    prediction commit; the audit's own list, when given, must agree with them. The aging entries
    are generated when `aging`, else they stay as the current list and store have them."""
    plan = P.build()
    if audit_list:
        audit = dict(reversed(l.split("  ", 1)) for l in Path(audit_list).read_text().splitlines())
    else:
        audit = dict.fromkeys(load()["prediction_path"])
    pred = {p: sha256_at(PREDICTION_COMMIT, p) for p in sorted(audit)}
    for p, digest in pred.items():
        if digest is None or audit[p] not in (None, digest):
            raise HotsetError(f"{p}: the audit's file is not the one of {PREDICTION_COMMIT[:7]}")
    delivered, sources, reference, blobs = build(plan, data, log)
    if aging:
        d, r, b = build_aging(plan, data, log)
    else:
        ids = [i.id for i in plan if i.runner == "aging"]
        d, r = ({i: load()[k][i] for i in ids} for k in ("delivered", "reference"))
        b = {h: F.store_path(h).read_bytes() for files in d.values() for h in files.values()}
    delivered.update(d), reference.update(r), blobs.update(b)
    d, r, b = build_r3(plan, data, pred, log)
    delivered.update(d), reference.update(r), blobs.update(b)
    return {"_doc": "The frozen hotsets of the final batch (tools/final_batch_hotsets.py).", "prediction_commit": PREDICTION_COMMIT,
            "prediction_path": pred, "sources": sources, "delivered": delivered, "reference": reference}, blobs


def write_store(blobs, root=ROOT):
    """Make STORE hold exactly `blobs`, one <sha256>.csv each."""
    store = Path(root) / STORE
    store.mkdir(parents=True, exist_ok=True)
    for p in store.iterdir():
        if p.stem not in blobs:
            p.unlink()
    for digest, data in blobs.items():
        if not F.store_path(digest, root).is_file() or F.store_path(digest, root).read_bytes() != data:
            F.store_path(digest, root).write_bytes(data)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["generate", "verify", "check", "aging-t0"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--data-root")
    ap.add_argument("--audit-list")
    ap.add_argument("--aging", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "aging-t0":
            return aging_t0(int(a.args[0]), a.args[1], a.data_root)
        if a.cmd == "check":
            lst = check_inputs(P.build())
            print(f"{len({d for f in lst['delivered'].values() for d in f.values()})} store files and {len(lst['prediction_path'])} prediction-path files match {LIST}")
            return 0
        os.sched_setaffinity(0, {c for c in os.sched_getaffinity(0) if c < 8 or 16 <= c < 24} or os.sched_getaffinity(0))
        lst, blobs = generate(Path(a.data_root) if a.data_root else data_root(), a.audit_list, print if a.cmd == "generate" else lambda *x: None,
                              aging=a.aging and a.cmd == "generate")
        if a.cmd == "generate":
            write_store(blobs)
            (ROOT / LIST).write_text(json.dumps(lst, indent=1, sort_keys=True) + "\n")
            print(f"wrote {LIST} and {STORE}: {sum(map(len, lst['delivered'].values()))} hotset files of the runners, "
                  f"{len(blobs)} store files, {sum(map(len, blobs.values()))} bytes")
        elif lst != load() or any(F.store_path(d).read_bytes() != b for d, b in blobs.items()):
            sys.exit(f"{LIST} and {STORE} are not what the runners build today")
        else:
            print(f"{LIST} and {STORE} are what the runners build today (the aging t = 0 hotsets are not rebuilt)")
    except HotsetError as e:
        sys.exit(f"final_batch_hotsets.py: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
