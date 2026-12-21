#!/usr/bin/env python3
"""The frozen hotsets of the final batch: what every runner reads and must deliver.

PI decision 3 of 2026-12-22: the whole batch runs on the hotsets unified_v7 delivered, which are
the page lists #4's predictions used. No hotset comes from this batch. The only new ones are the
per-seed 2e_K40 and 2e_K92 inputs of workloads C and C_hit (family K), committed before the batch.

config/final_batch_hotsets.json (LIST) is the one file that holds the list and its sha256 values:
  prediction_commit                the commit of predictions/heldout.json (17927e6 on r4-predictions)
  prediction_path  {path: sha256}  the 120 unified_v7 hotset files model/heldout.py opened
                                   (audit/heldout-hotset-list.py), each with the sha256 of
                                   `git show <prediction_commit>:<path>`. run_r3 reads its page
                                   lists from these files directly.
  sources          {path: sha256}  every file a runner opens to obtain a hotset: the residency and
                                   selection files under strategies/, the classify CSVs
  delivered        {invocation: {path under its output directory: sha256}}  the warmer-format
                                   hotsets run_experiment.py and the head-to-head scripts write
                                   into work/. For families A to E and the grace and RAM runs they
                                   are unified_v7's delivered files, byte for byte.
  reference        {invocation: what `delivered` was compared with when the list was made}

The runners build the delivered files themselves from `sources` (run_experiment.select_pages and
build_hotset; train_markov.py for the head-to-head's learned hotsets). scripts/final_batch.py
refuses to start unless check_inputs passes, and fails a block whose invocation delivered anything
but its `delivered` entry (check_delivered). The aging runner builds its t = 0 hotsets from its own
first window, which is that experiment's definition; they are recorded, not frozen.

  python3 tools/final_batch_hotsets.py generate [--data-root DIR] [--audit-list FILE]   write LIST
      FILE is audit/heldout-hotset-list.py's output; without it the paths of the current LIST stay
  python3 tools/final_batch_hotsets.py verify [--data-root DIR]     rebuild and compare with LIST
  python3 tools/final_batch_hotsets.py check                        check_inputs on this checkout

generate and verify build every hotset with the runners' own code, in a temporary directory, on
CPUs outside the bench lock's set. They read the gitignored per-seed inputs from --data-root
(default: the main checkout). Nothing is measured and no lock is taken.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tools"), str(ROOT)]      # run_experiment_ycsb.py imports run_experiment
import final_batch_plan as P  # noqa: E402

LIST = "config/final_batch_hotsets.json"
PREDICTION_COMMIT = "17927e6c31360c811a58095c2383549dcce064b8"
V7 = "results/unified_v7"
SOURCE_DIRS = ("strategies/", "pipeline/preparation/layout_rewriter/runs/")
YCSB_RUNS = (("main", P.YCSB_OURS), ("lp", P.STRATS_LP), ("learned", P.YCSB_LEARNED))
BUILD_CPUS = "0-7,16-23"


class HotsetError(Exception):
    pass


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def frozen(inv):
    """Whether the invocation delivers hotsets the list freezes."""
    return inv.runner in ("run_experiment", "ycsb")


def sha256_at(commit, path, root=ROOT):
    """sha256 of `git show <commit>:<path>`; None when the commit has no such file."""
    r = subprocess.run(["git", "-C", str(root), "show", f"{commit}:{path}"], capture_output=True)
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
    """Raise HotsetError unless this checkout holds the frozen hotsets the plan runs on."""
    root, lst = Path(root), load(root)
    commit = lst["prediction_commit"]
    if subprocess.run(["git", "-C", str(root), "cat-file", "-e", f"{commit}^{{commit}}"], capture_output=True).returncode != 0:
        raise HotsetError(f"the prediction commit {commit} is not in this repository, so the page lists cannot be compared with it")
    moved = [f"{p} is not the file of the prediction commit {commit[:7]}" for p, digest in sorted(lst["prediction_path"].items())
             if sha256_at(commit, p, root) != digest]
    if moved:
        raise HotsetError(f"{len(moved)} page list(s) of {LIST} differ from the predictions': " + "; ".join(moved[:3]))
    outside = [f for f in r3_hotsets(plan, root) if f not in lst["prediction_path"]]
    if outside:
        raise HotsetError(f"run_r3 would read page lists the predictions did not: {', '.join(outside[:3])}")
    want = {i.id for i in plan if frozen(i)}
    if set(lst["delivered"]) != want:
        diff = sorted(set(lst["delivered"]) ^ want)
        raise HotsetError(f"{LIST} does not match the plan: {', '.join(diff[:5])}{' ...' if len(diff) > 5 else ''}")
    bad = []
    for path, digest in sorted({**lst["sources"], **lst["prediction_path"]}.items()):
        p = root / path
        if not p.is_file():
            bad.append(f"{path} is missing")
        elif sha256(p) != digest:
            bad.append(f"{path} has sha256 {sha256(p)}, not {digest}")
    if bad:
        raise HotsetError(f"{len(bad)} frozen hotset file(s) differ from {LIST}: " + "; ".join(bad[:5]) + (" ..." if len(bad) > 5 else ""))
    return lst


def delivered_files(out):
    """{path under out: sha256} of every warmer-format hotset a runner wrote there."""
    out = Path(out)
    if not out.is_dir():
        return {}
    return {p.relative_to(out).as_posix(): sha256(p) for p in sorted(out.rglob("hotset_*.csv")) if p.parent.name == "work"}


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
    """run_experiment.cmd_run's hotset step for (workload, db, strategy) cells; {file name: sha256}."""
    out = {}
    for w, db, s in cells:
        cl = classify.get(db) or classify.setdefault(db, rx.load_classify(db))
        st = rx.resolve_strategy(s)
        pages = rx.select_pages(st, w, db, cl)
        f = dest / f"hotset_{w}_{db}_{s}.csv"
        if st["kind"] == "lp":
            rx.build_hotset(pages, cl, f, order=st["order"], seed=st.get("seed"))
        else:
            rx.build_hotset(pages, cl, f)
        out[f.name] = sha256(f)
    return out


def _cells(inv, strategies=None):
    return list(dict.fromkeys((c.workload, c.db, c.strategy) for c in inv.cells
                              if c.strategy != "baseline" and (strategies is None or c.strategy in strategies)))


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


def merged_inputs(data, dest):
    """A tree the runners can read: this checkout, with the per-seed inputs it lacks (gitignored)
    taken from `data`, and results/ from `data`. A file both hold must be the same file."""
    data, dest = Path(data), Path(dest)
    for d in INPUT_DIRS:
        (dest / d).mkdir(parents=True)
        for f in sorted({p.name for base in (ROOT, data) for p in (base / d).iterdir() if p.is_file()}):
            mine, theirs = ROOT / d / f, data / d / f
            if mine.is_file() and theirs.is_file() and mine.read_bytes() != theirs.read_bytes():
                raise HotsetError(f"{d}/{f} differs between {ROOT} and {data}")
            (dest / d / f).symlink_to(mine if mine.is_file() else theirs)
    (dest / "strategies/learned").symlink_to(ROOT / "strategies/learned")
    for d in ("pipeline", "workloads", "workloads_refined"):
        (dest / d).symlink_to(ROOT / d)
    (dest / "results").symlink_to(data / "results")
    return dest


def build(plan, data, log=lambda *a: None):
    """(delivered, sources, reference) for the plan, built from this checkout's inputs and the
    gitignored ones under `data`."""
    global _opened
    delivered, reference, opened = {}, {}, set()
    with tempfile.TemporaryDirectory() as t:
        t = Path(t).resolve()
        tree = merged_inputs(Path(data).resolve(), t / "tree")
        for inv in plan:
            if not frozen(inv):
                continue
            _opened = set()
            try:
                if inv.runner == "run_experiment":
                    rx = _runner("run_experiment.py", tree)
                    rx.SEED = inv.block
                    got = {f"work/{n}": h for n, h in _build(rx, _cells(inv), t, {}).items()}
                else:
                    w, got = inv.cells[0].workload, {}
                    for run, strategies in YCSB_RUNS:
                        rx = _runner("run_experiment_ycsb.py", tree)
                        if run == "learned":
                            _opened, keep = None, _opened
                            rx.LEARNED_RUNS = _train(tree, w, inv.block, t / inv.id.replace("/", "_"))
                            _opened = keep
                            rx.SEED = inv.block
                        got.update({f"seed{inv.block}/{run}/work/{n}": h for n, h in _build(rx, _cells(inv, strategies), t, {}).items()})
            finally:
                mine, _opened = _opened, None
            opened |= mine
            delivered[inv.id] = got
            reference[inv.id] = _reference(inv, got, tree)
            log(f"{inv.id}: {len(got)} hotsets, {reference[inv.id]}")
        sources = {}
        for p in sorted(opened):
            rel = next((os.path.relpath(p, b) for b in (tree, ROOT, Path(data).resolve()) if Path(b) in Path(p).parents), "")
            if rel.startswith(SOURCE_DIRS) and Path(p).is_file() and not rel.startswith(str(Path("strategies/learned"))):
                sources[rel] = sha256(p)
    return delivered, sources, reference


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
            if ref[f"hotset_{w}_orig_{s}.csv"] != got[f"seed{inv.block}/learned/work/hotset_{w}_orig_{s}.csv"]:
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


def data_root(root=ROOT):
    common = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True, check=True).stdout.strip()
    return Path(common).parent


def generate(data, audit_list=None, log=print):
    """The list. The prediction-path sha256 values come from the prediction commit; the audit's own
    list, when given, must agree with them."""
    plan = P.build()
    if audit_list:
        audit = dict(reversed(l.split("  ", 1)) for l in Path(audit_list).read_text().splitlines())
    else:
        audit = dict.fromkeys(load()["prediction_path"])
    pred = {p: sha256_at(PREDICTION_COMMIT, p) for p in sorted(audit)}
    for p, digest in pred.items():
        if digest is None or audit[p] not in (None, digest):
            raise HotsetError(f"{p}: the audit's file is not the one of {PREDICTION_COMMIT[:7]}")
    delivered, sources, reference = build(plan, data, log)
    return {"_doc": "The frozen hotsets of the final batch (tools/final_batch_hotsets.py).", "prediction_commit": PREDICTION_COMMIT,
            "prediction_path": pred, "sources": sources, "delivered": delivered, "reference": reference}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["generate", "verify", "check"])
    ap.add_argument("--data-root")
    ap.add_argument("--audit-list")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "check":
            lst = check_inputs(P.build())
            print(f"{len(lst['sources'])} sources and {len(lst['prediction_path'])} prediction-path files match {LIST}")
            return 0
        os.sched_setaffinity(0, {c for c in os.sched_getaffinity(0) if c < 8 or 16 <= c < 24} or os.sched_getaffinity(0))
        lst = generate(Path(a.data_root) if a.data_root else data_root(), a.audit_list, print if a.cmd == "generate" else lambda *x: None)
        if a.cmd == "generate":
            (ROOT / LIST).write_text(json.dumps(lst, indent=1, sort_keys=True) + "\n")
            print(f"wrote {LIST}: {len(lst['sources'])} sources, {sum(map(len, lst['delivered'].values()))} delivered hotsets")
        elif lst != load():
            sys.exit(f"{LIST} is not what the runners build today")
        else:
            print(f"{LIST} is what the runners build today")
    except HotsetError as e:
        sys.exit(f"final_batch_hotsets.py: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
