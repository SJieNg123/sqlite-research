#!/usr/bin/env python3
"""The frozen hotsets of the R5 batch: its own list and store, and the final batch's for its rowid controls.

config/r5_batch_hotsets.json (LIST) holds
  delivered         {invocation: {path under its output directory: sha256}}  every hotset file a
                    runner of tools/r5_batch_plan.py puts in its work/
  from_final_batch  {invocation: {path: "<final invocation>/<path>"}}  the paths of `delivered`
                    whose bytes are the final batch's: the hotsets of the rowid controls A, B, C
                    and the baseline's reference list (PI decision of 2026-12-23: the controls
                    run on the hotsets the final batch froze, and none is generated again). Their
                    bytes are hotsets/final_batch/<sha256>.csv, and
                    config/final_batch_hotsets.json must give the named invocation and path that
                    same sha256.
  sources, regen    a record, not an input of the batch: the sha256 of the residency and selection
                    files the hotsets were built from, and each seed's regeneration record
and the bytes of every other entry are hotsets/r5_batch/<sha256>.csv (STORE): the hotsets of
A_idx, B_idx, C_idx. They follow page residency, so they are generated once, after the final batch
and before this one. The list is committed with no entry, and until `generate` has run
check_inputs fails and scripts/final_batch.py --plan r5 refuses to start.

The map is keyed by invocation and path, not by sha256: one sha256 serves several seeds and
workloads in the final batch (hotset_A_orig_2d.csv has the same bytes in all ten seeds), so a
sha256 cannot say which seed, strategy and workload a reference stands for.

This module has the interface scripts/final_batch.py uses of tools/final_batch_hotsets.py. R5 has
no prediction-path files.

  python3 tools/r5_batch_hotsets.py check      check_inputs on this checkout
  scripts/bench_lock.sh python3 tools/r5_batch_hotsets.py generate [--data-root DIR]
      Refuses without the bench lock, in a worktree that differs from its commit, and when the
      final batch's list and store fail their own check. Then it builds the rowid hotsets and
      stops if one is not the final batch's frozen bytes, with nothing regenerated and nothing
      written. Then, for each seed without a record:
      `run_experiment.py run --seed s --regen-hotsets --workload A_idx,B_idx,C_idx --db orig
      --regen-k 10 --no-freeze --yes` (a machine-wide drop-caches and one cold harness run per
      workload), logged under a new results/<date>-<sha12>-<hash12>/ with the seed's record. Then
      it builds every hotset of the plan with the runners' own code
      (tools/final_batch_hotsets.build), compares the rowid hotsets again, writes the index-path
      hotsets into STORE and the list, and runs check_inputs. A seed
      whose record names the files it now has is not regenerated, so a rerun after a stop
      continues, and a rerun after success writes nothing. --data-root is the checkout with the
      gitignored rowid inputs (default: the main checkout).
  python3 tools/r5_batch_hotsets.py generate --dry-run
      No lock, no regeneration, no write: what would stop `generate`, the references it would make
      (the rowid hotsets are built and compared) and the index-path inputs that are missing.
"""
import argparse
import datetime
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import final_batch_hotsets as H  # noqa: E402
import final_batch_plan as FP  # noqa: E402
import r5_batch_plan as P  # noqa: E402
from final_batch_hotsets import E, F, HotsetError, check_delivered, expected, frozen, sha256  # noqa: E402,F401
import bench_lock_held  # noqa: E402  (scripts/, which final_batch_hotsets put on the path)

ROOT = H.ROOT
LIST, STORE, REFS = F.R5_LIST, F.R5_STORE, F.FROM_FINAL
PREDICTION_PATHS = frozenset()
START_CPUS = frozenset(os.sched_getaffinity(0))
REGEN_K = 10
RUN_RECORD = "r5_hotsets_run.json"      # marks a results directory as one of `generate`'s
REGEN_TOOLS = ("pipeline/engine/benchmark_harness/benchmark_harness", "pipeline/engine/residency_checker/residency_checker",
               "pipeline/preparation/layout_rewriter/runs/test.db")
REGEN_DIRS = ("strategies/slru/runs", "strategies/access/runs")      # where --regen-hotsets writes regen_files


def rowid_paths(inv):
    """The hotset files of the invocation's rowid controls, the baseline's reference list included."""
    return expected(inv._replace(cells=[c for c in inv.cells if c.workload in P.ROWID]))


def final_of(inv):
    """The final batch's invocation that froze the rowid hotsets of this seed: family A's."""
    return f"s{inv.block:02d}/A"


def also_read(root=ROOT):
    """The files check_inputs reads outside LIST and STORE: the final batch's list and the store
    files the references name."""
    root = Path(root)
    try:
        lst = json.loads((root / LIST).read_text())
    except (FileNotFoundError, ValueError):
        return []
    files = [root / F.LIST, *sorted({F.store_path(lst["delivered"].get(i, {}).get(f, ""), root) for i, m in lst.get(REFS, {}).items() for f in m})]
    return [f for f in files if f.is_file()]


def check_inputs(plan, root=ROOT):
    """Raise HotsetError unless this checkout holds the frozen hotsets the plan runs on, and no others."""
    root = Path(root)
    try:
        lst = json.loads((root / LIST).read_text())
    except FileNotFoundError:
        raise HotsetError(f"{LIST} does not exist") from None
    want = {i.id: expected(i) for i in plan if frozen(i)}
    stray = [i for i in want if F.batch_files(i) != (LIST, STORE)]
    if stray:
        raise HotsetError(f"a runner of {stray[0]} would not read {LIST}: its id does not start with {F.R5_PREFIX}")
    diff = sorted(set(lst["delivered"]) ^ set(want)) or sorted(f"{i}/{f}" for i, files in want.items() for f in files ^ set(lst["delivered"][i]))
    if diff:
        raise HotsetError(f"the plan's runners would read hotsets {LIST} does not freeze, or it freezes others: "
                          f"{', '.join(diff[:5])}{' ...' if len(diff) > 5 else ''}")
    refs, final, final_plan = lst.get(REFS, {}), H.load(root)["delivered"], {i.id: i for i in FP.build()}
    bad, own, hashed = [f"{REFS} names {i}, which is not an invocation of the plan" for i in sorted(set(refs) - set(want))], set(), {}

    def stored(digest, store):
        p = F.store_path(digest, root, store)
        if not p.is_file():
            return [f"{store}/{digest}.csv is missing"]
        return [f"{store}/{digest}.csv has sha256 {hashed[p]}"] if hashed.setdefault(p, sha256(p)) != digest else []

    for inv in plan:
        if inv.id not in want:
            continue
        mine, rowid = refs.get(inv.id, {}), rowid_paths(inv)
        bad += [f"{inv.id}/{f} is a rowid control's hotset and {REFS} does not name it" for f in sorted(rowid - set(mine))]
        bad += [f"{inv.id}/{f} is not a rowid control's hotset and {REFS} names it" for f in sorted(set(mine) - rowid)]
        for f in sorted(want[inv.id]):
            digest = lst["delivered"][inv.id][f]
            if f not in mine:
                own.add(digest)
                continue
            src = mine[f][:-len(f) - 1] if mine[f].endswith(f"/{f}") else None
            fin = final_plan.get(src)
            if fin is None or fin.runner != "run_experiment" or fin.block != inv.block or f not in expected(fin):
                bad.append(f"{inv.id}/{f} names {mine[f]}, which is not that hotset of a run_experiment invocation of the final batch's seed {inv.block}")
            elif final.get(src, {}).get(f) != digest:
                bad.append(f"{inv.id}/{f} has sha256 {digest}, and {F.LIST} gives {mine[f]} {final.get(src, {}).get(f)}")
            else:
                bad += stored(digest, F.STORE)
    for digest in sorted(own):
        bad += stored(digest, STORE)
    bad += [f"{STORE}/{p.name} is not a file {LIST} names" for p in sorted((root / STORE).glob("*")) if p.stem not in own or p.suffix != ".csv"]
    if bad:
        raise HotsetError(f"{len(bad)} frozen hotset file(s) differ from {LIST}: " + "; ".join(bad[:5]) + (" ..." if len(bad) > 5 else ""))
    return lst


# ------------------------------------------------------------- generate
def git(*args, root=ROOT):
    return subprocess.run([*E.GIT, "-C", str(root), *args], env=E.git_env(), capture_output=True, text=True, check=True).stdout


def own_runs(root=ROOT):
    """The results directories earlier runs of `generate` made, oldest first."""
    return sorted((p.parent for p in (Path(root) / "results").glob(f"*/{RUN_RECORD}")), key=lambda d: (d.stat().st_mtime_ns, d.name))


def regen_files(seed):
    """The residency and selection files `--regen-hotsets` writes for one seed's index-path traces."""
    return ([f"{REGEN_DIRS[0]}/hotpages_{w.lower()}_seed{seed}.csv" for w in P.INDEX]
            + [f"{REGEN_DIRS[1]}/hot2e_{w}_orig_K{REGEN_K}_seed{seed}.csv" for w in P.INDEX])


def regenerated(root=ROOT):
    """{seed: its record, under root} for every seed whose regeneration finished and whose files
    still have the sha256 the record gives them. The newest such record wins."""
    root, done = Path(root), {}
    for run in own_runs(root):
        for p in sorted(run.glob("seed??.json")):
            rec = json.loads(p.read_text())
            if rec["rc"] == 0 and all((root / f).is_file() and sha256(root / f) == d for f, d in rec["files"].items()):
                done[rec["seed"]] = p.relative_to(root).as_posix()
    return done


def refusals(root=ROOT):
    """Why `generate` may not regenerate here; empty when it may."""
    root, out = Path(root), []
    lock = bench_lock_held.refusal(START_CPUS)
    if lock:
        out.append(f"{lock}; run it as scripts/bench_lock.sh python3 tools/r5_batch_hotsets.py generate")
    mine = (LIST, f"{STORE}/", *(f"{d.relative_to(root).as_posix()}/" for d in own_runs(root)))
    dirty = [l for l in git("status", "--porcelain", "--untracked-files=all", root=root).splitlines() if not l[3:].startswith(mine)]
    if dirty:
        out.append(f"the worktree differs from its commit, so the commit would not describe what made the hotsets: {', '.join(l[3:] for l in dirty[:5])}")
    out += [f"{t} is missing" for t in REGEN_TOOLS if not (root / t).is_file()]
    tracked = git("ls-files", "--", *(f for s in P.SEEDS for f in regen_files(s)), root=root).split()
    if tracked:
        out.append(f"--regen-hotsets would overwrite tracked files: {', '.join(tracked[:5])}")
    return out


def _state(root):
    """{path: what it holds} of everything under root but git's own files: a file's sha256, a
    link's target, and the kind of anything else. It reads the tree and not `git status`, which
    cannot tell that an ignored or untracked file it already lists has other bytes now."""
    root, state = Path(root), {}
    for d, dirs, names in os.walk(root):
        if Path(d) == root:
            dirs[:], names = [x for x in dirs if x != ".git"], [x for x in names if x != ".git"]
        for p in (Path(d, n) for n in dirs + names):
            mode = p.lstat().st_mode
            state[p.relative_to(root).as_posix()] = (f"link to {os.readlink(p)}" if stat.S_ISLNK(mode) else "directory" if stat.S_ISDIR(mode)
                                                     else sha256(p) if stat.S_ISREG(mode) else f"mode {stat.S_IFMT(mode):o}")
    return state


def regen(seed, out, root=ROOT):
    """Regenerate one seed's index-path residency and selection files, log the run under `out`
    and write the seed's record there. Anything but a complete regeneration is an error and
    leaves no record, and so is a run after which the worktree differs in anything but
    regen_files(seed), their backups and the run's own log and work files under `out`."""
    root, files = Path(root), regen_files(seed)
    logs = out.relative_to(root).as_posix() if out.is_relative_to(root) else None
    argv = [sys.executable, str(root / "run_experiment.py"), "run", "--seed", str(seed), "--regen-hotsets", "--workload", ",".join(P.INDEX),
            "--db", "orig", "--regen-k", str(REGEN_K), "--no-freeze", "--yes", "--cpu", str(P.CPU), "--outdir", str(out / f"seed{seed:02d}")]
    before, start = _state(root), datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    with open(out / f"seed{seed:02d}.stdout", "w") as o, open(out / f"seed{seed:02d}.stderr", "w") as e:
        rc = subprocess.run(argv, cwd=root, stdout=o, stderr=e, pass_fds=(bench_lock_held.LOCK_FD,),
                            env={**{k: v for k, v in os.environ.items() if not k.startswith("EXPERIMENT_")},
                                 "PYTHONDONTWRITEBYTECODE": "1"}).returncode     # or its imports would write __pycache__ here
    after, err = _state(root), (out / f"seed{seed:02d}.stderr").read_text()
    touched = {f for f in before.keys() | after.keys() if before.get(f) != after.get(f)}
    mine = (f"{logs}/seed{seed:02d}.stdout", f"{logs}/seed{seed:02d}.stderr", f"{logs}/seed{seed:02d}") if logs else ()
    other = sorted(f for f in touched - set(files) - {f"{f}.orig.bak" for f in files} if f not in mine and not f.startswith(f"{logs}/seed{seed:02d}/"))
    if other:
        raise HotsetError(f"seed {seed}: --regen-hotsets changed files that are not this seed's index-path inputs: {', '.join(other[:5])}; see {out}")
    made = [l.split()[3].rstrip(":") for l in err.splitlines() if l.startswith(("[regen-A]", "[regen-B]"))]
    if rc != 0 or "ERROR" in err or sorted(made) != sorted(Path(f).name for f in files) or not all((root / f).is_file() for f in files):
        raise HotsetError(f"seed {seed}: --regen-hotsets did not regenerate all of {len(files)} files (rc {rc}, {len(made)} reported); see {out}/seed{seed:02d}.stderr")
    rec = {"seed": seed, "argv": argv, "rc": rc, "start_utc": start, "end_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
           "env": next((l for l in err.splitlines() if l.startswith("ENV")), None), "files": {f: after[f] for f in files}}
    (out / f"seed{seed:02d}.json").write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")


def new_run(pending, root=ROOT):
    """A new results/<date>-<sha12>-<hash12>[-N]/ with the run's record."""
    root = Path(root)
    base = f"{datetime.date.today():%Y%m%d}-{git('rev-parse', '--short=12', 'HEAD', root=root).strip()}-{sha256(__file__)[:12]}"
    n = 1
    while (root / "results" / (base + (f"-{n}" if n > 1 else ""))).exists():
        n += 1
    out = root / "results" / (base + (f"-{n}" if n > 1 else ""))
    out.mkdir(parents=True)
    rec = {"tool": "tools/r5_batch_hotsets.py generate", "git": git("rev-parse", "HEAD", root=root).strip(), "seeds": pending,
           "sha256": {t: sha256(root / t) for t in REGEN_TOOLS}}
    (out / RUN_RECORD).write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")
    return out


def against_final(root=ROOT):
    """The `compare` of H.build: a rowid hotset built today must be the bytes the final batch froze
    for the same seed, strategy and workload."""
    final = H.load(root)["delivered"]

    def compare(inv, got, _tree):
        src = final_of(inv)
        for f in sorted(rowid_paths(inv)):
            if final.get(src, {}).get(f) != got[f]:
                raise HotsetError(f"{inv.id}: {f} built today has sha256 {got[f]}, and the final batch froze {src}/{f} as {final.get(src, {}).get(f)}")
        return f"rowid hotsets byte-identical to {src} of {F.LIST}"
    return compare


def build(plan, data, root=ROOT, log=lambda *a: None):
    """(the list without its regen record, {sha256: bytes} of STORE), built with the runners' code."""
    try:
        delivered, sources, _, blobs = H.build(plan, data, log, compare=against_final(root))
    except SystemExit as e:         # run_experiment._require_hotset: an input is missing
        raise HotsetError(str(e.code)) from None
    refs = {i.id: {f: f"{final_of(i)}/{f}" for f in sorted(rowid_paths(i))} for i in plan if i.id in delivered}
    own = {d for i, files in delivered.items() for f, d in files.items() if f not in refs[i]}
    return ({"_doc": "The frozen hotsets of the R5 batch (tools/r5_batch_hotsets.py).", "delivered": delivered, REFS: refs, "sources": sources},
            {d: blobs[d] for d in own})


def rowid_only(plan):
    return [i._replace(cells=[c for c in i.cells if c.workload in P.ROWID]) for i in plan if frozen(i)]


def write(lst, blobs, root=ROOT):
    """Make LIST and STORE hold exactly these; what changed."""
    root, changed = Path(root), []
    (root / STORE).mkdir(parents=True, exist_ok=True)
    for p in sorted((root / STORE).iterdir()):
        if p.stem not in blobs or p.suffix != ".csv":
            p.unlink()
            changed.append(f"removed {STORE}/{p.name}")
    for digest, data in sorted(blobs.items()):
        p = F.store_path(digest, root, STORE)
        if not p.is_file() or p.read_bytes() != data:
            p.write_bytes(data)
            changed.append(f"wrote {STORE}/{p.name}")
    text = json.dumps(lst, indent=1, sort_keys=True) + "\n"
    if not (root / LIST).is_file() or (root / LIST).read_text() != text:
        (root / LIST).write_text(text)
        changed.append(f"wrote {LIST}")
    return changed


def generate(data, dry_run=False, root=ROOT, log=print):
    root, plan = Path(root), P.build()
    stop = refusals(root)
    try:
        H.check_inputs(FP.build(), root)
    except HotsetError as e:
        stop.append(f"the final batch's frozen hotsets fail their own check: {e}")
    done = regenerated(root)
    pending = [s for s in P.SEEDS if s not in done]
    if pending and json.loads((root / LIST).read_text())["delivered"]:
        stop.append(f"{LIST} already freezes hotsets and seed(s) {', '.join(map(str, pending))} have no regeneration record whose files are here: "
                    f"regenerating would replace frozen hotsets")
    if dry_run:
        for s in stop:
            log(f"would refuse: {s}")
        n, k = len(pending), len(P.INDEX)     # run_experiment.regen_hotsets: per workload one drop-caches, then one cold harness run
        log(f"seeds to regenerate: {', '.join(map(str, pending)) or 'none'} ({n} run_experiment.py --regen-hotsets processes, one per seed; "
            f"each makes {k} machine-wide drop-caches and {k} cold harness runs, one of each per workload: "
            f"{n * k} drop-caches and {n * k} cold harness runs in all)")
        missing = [f for s in P.SEEDS for f in regen_files(s) if not (root / f).is_file()]
        log(f"index-path inputs missing: {len(missing)} of {len(P.SEEDS) * len(regen_files(1))}" + (f" ({missing[0]} ...)" if missing else ""))
        lst, _ = build(rowid_only(plan), data, root)
        for i, m in lst[REFS].items():
            log(f"{i}: {len(m)} references to {final_of(next(p for p in plan if p.id == i))}, byte-identical to today's build: {' '.join(Path(f).name for f in m)}")
        log(f"would reference {sum(map(len, lst[REFS].values()))} files of {F.STORE} ({len({d for f in lst['delivered'].values() for d in f.values()})} distinct); nothing written")
        return 0
    if stop:
        raise HotsetError("; ".join(stop))
    build(rowid_only(plan), data, root)     # a rowid hotset that is not the final batch's stops it here, before any regeneration
    if pending:
        out = new_run(pending, root)
        for s in pending:
            regen(s, out, root)
            log(f"seed {s}: regenerated, {out.relative_to(root)}/seed{s:02d}.json")
    lst, blobs = build(plan, data, root, log)
    lst["regen"] = {str(s): r for s, r in sorted(regenerated(root).items())}
    changed = write(lst, blobs, root)
    check_inputs(plan, root)
    for c in changed:
        log(c)
    own = sum(len(f) for f in lst["delivered"].values()) - sum(map(len, lst[REFS].values()))
    log(f"{LIST}: {own} index-path hotset files in {len(blobs)} store files, {sum(map(len, lst[REFS].values()))} references to {F.STORE}; "
        + (f"{len(changed)} file(s) written or removed" if changed else "already generated, nothing changed"))
    return 0


def directory(x):
    if not x or not Path(x).is_dir():
        raise argparse.ArgumentTypeError(f"{x!r} is not a directory")
    return Path(x)


def main(argv):
    p = argparse.ArgumentParser(prog="r5_batch_hotsets.py", description=__doc__.split("\n")[0], allow_abbrev=False)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", allow_abbrev=False, help="check_inputs on this checkout")
    g = sub.add_parser("generate", allow_abbrev=False, help="regenerate and freeze the index-path hotsets (under scripts/bench_lock.sh)")
    g.add_argument("--dry-run", action="store_true", help="no lock, no regeneration, no write: what generate would do")
    g.add_argument("--data-root", type=directory, help="the checkout with the gitignored rowid inputs (default: the main checkout)")
    a = p.parse_args(argv)
    try:
        if a.cmd == "check":
            check_inputs(P.build())
            print("ok")
        else:
            generate(a.data_root or H.data_root(), dry_run=a.dry_run)
    except HotsetError as e:
        sys.exit(f"r5_batch_hotsets: {e}")


if __name__ == "__main__":
    main(sys.argv[1:])
