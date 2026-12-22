#!/usr/bin/env python3
"""Run the workstation final batch (tools/final_batch_plan.py) in seed blocks, at one commit.

  python3 scripts/final_batch.py run --commit <40-hex sha> --quiet-check a|b [--max-blocks N]
  python3 scripts/final_batch.py status [--batch-dir DIR]
  python3 scripts/final_batch.py finalize --commit <sha> [--write-manifest]

Every command takes --plan final|r5 (default final). --plan r5 runs the R5 batch
(tools/r5_batch_plan.py) into results/r5-<sha12>, on its own frozen hotsets
(config/r5_batch_hotsets.json, hotsets/r5_batch; its rowid controls read the final batch's store
through that list's references); it has run and status, and no finalize yet.

`run` takes the bench lock once for the whole batch: unless it already holds it, it re-executes
itself through scripts/bench_lock.sh with BENCH_LOCK_WAIT (default 7 days, so it queues behind a
holder). Every runner inherits the lock on fd 9.

Frozen hotsets. No hotset is generated in the batch. `run` refuses to start, before it waits for
the lock, unless config/final_batch_hotsets.json lists every hotset file the plan's runners would
read, each listed sha256 has its file under hotsets/final_batch with those bytes, and every
prediction-path file is the file of the prediction commit, `git show 17927e6:<path>`
(tools/final_batch_hotsets.py). The same check runs at the start of every block; a block that
fails it is void. Every runner that reads hotsets (run_experiment.py run and aging, the
head-to-head scripts, run_r3.py) is started with FROZEN_HOTSETS and FROZEN_HOTSETS_OUT, so it
copies the frozen files into its work/ or plans/ and stops if anything would generate one
(scripts/frozen_hotsets.py). Each invocation's hotset files are hashed into block.json; an
invocation that left anything but its frozen set fails the block.

One build. `run` refuses to start unless the checkout is a linked git worktree with a detached
HEAD at --commit and no change to a tracked file. batch.json records the commit, the sha256 of
the harness binaries (final_batch_plan.HARNESS_BINARIES) and the sha256 of the hotset list when
the batch is created. At the start and at the end of every block HEAD, the binaries and the list
are compared with batch.json, and no tracked file may differ from the commit or be hidden from
`git status` by assume-unchanged or skip-worktree. Outside the batch directory the worktree may
hold no file that git neither tracks nor ignores and that a runner could load or read (LOADABLE,
INPUT_DIRS): Python would load a json.py beside a runner. nohup.out of the launch is left alone.
A block also takes os.lstat of every tracked file and binary at both ends and is void when one
moved, because a file rewritten and restored while a runner started has the same bytes at both.

The interpreters. The runners start as `python3 ...` and by their `#!` lines, as at 6eb7022, so
the caller's PATH picks them. batch.json records the file each name resolves to, its sha256 and
its --version, and every `run` records its own in runs/run-N.json with what changed since the run
before. A block compares the path and the file's stat with its run's and is void when they moved;
a change between runs does not stop the batch (a security upgrade during a batch of days), and
finalize writes every change into interpreters.json.

The databases. Two of the three databases the plan's runs read are gitignored, so no check of the
tracked files sees them. config/final_batch_databases.json, a tracked file, records the sha256
each must have. `run` hashes them each time it starts or resumes, under the lock, and refuses
unless each is the recorded one and the one in batch.json; finalize does the same. A block
compares only os.stat of each (device, inode, size, mtime, number of names) with the stat taken
at that hash, at its start and at its end, because reading a database there would put it in the
page cache before the timed runs. A database with a second name (a hard link) is refused: a read
through the other name fills the same page cache.

The page cache. `run` leaves nothing it read there: after each hash under the lock the databases,
the binaries, the hotset list, the store and a sealed attempt's outputs are dropped again
(drop_caches). Before it holds the lock, and in finalize, which takes none, it drops nothing: the
pages may be another session's run's.

Before the lock. Everything `run` can refuse without reading a database it refuses before it
waits for the lock, and checks again under it.

A block with a mismatch of any of these is void: its attempt directory is kept and marked void,
no later block starts, and after the build is restored a rerun redoes the block in a new attempt
directory.

The caller's environment. A runner inherits it, so `run` refuses to start, before it waits for
the lock, while a variable is set that changes what a runner runs: EXPERIMENT_HARNESS, PREAD_REPS,
R1_DRY_RUN and the others tools/final_batch_env.py classes as refused. That file lists every
variable the batch's code reads, and the ones Python, bash, the loader and git read themselves
(PYTHONPATH, LD_PRELOAD, BASH_ENV, GIT_DIR). The entry script's own git calls run without any
GIT_* variable and without a file-system monitor.

Blocks. Block s runs the seed-s invocations in the order final_batch_plan.block_order gives; the
order is written to the attempt's block.json before the first invocation starts. Before each block
the quiet-machine conditions of prereg LG1 are checked (--quiet-check a or b); the block waits
while they fail and block.json records the wait. The readahead check runs before block 1 and
after block 10.

Layout, append-only, under --batch-dir (default results/final-<sha12>):
  batch.json                               commit, binaries, databases, interpreters, plan hash, order seed, quiet check
  log.tsv                                  one line per event
  runs/run-N.json                          one per `run` that passed its checks: the stat of the databases and interpreters
                                           its blocks are compared with, its interpreters, and what changed since the last run
  readahead/attempts/{start,end}-N/        one directory per run of the check: its record and logs
  readahead/{start,end}.jsonl              the record of a check that passed with no file moved under it
  finalize.json                            what finalize --write-manifest wrote
  interpreters.json                        finalize's report: each run's interpreters and blocks, and every change
  blocks/seedNN/attempt-K/block.json       state: starting, running, done, failed, interrupted or void; the run it belongs to
  blocks/seedNN/attempt-K/<invocation outdir>, logs/
  blocks/seedNN/attempt-K/seal.json        sha256 of every file of a done attempt, written when its last invocation ended
Resume: rerun the same command. A block with a done attempt is skipped; any other block starts a
new attempt directory, numbered after the highest there is (an attempt a stopped batch left
without block.json, `starting` or `running` is marked interrupted), so no runner ever writes into
a directory an earlier attempt made. A readahead check that was refused is run again.

`finalize` needs every block done at --commit, the output directory of every invocation in its
block's done attempt (for R1 at least one run directory), every done block's records equal to
what its run hashed (runs/run-N.json), and the worktree as the blocks had it:
HEAD, the hotset list, the databases, no untracked file a runner could load, and no tracked file changed but the ones this batch's
finalize staged or wrote. Those are the R1 run logs of the completed attempts, and the files
--write-manifest wrote, whose sha256 it puts in the batch directory's finalize.json as each is
written. Every done attempt must hold exactly the files of its seal, so nothing added, removed or
changed after a block ended is taken. --write-manifest also needs every submodule of the commit
checked out at its revision (tools/gen_provenance.py reads the paper's generators). It links the completed
attempts under view/ in the layout the generators read, and prints the results-manifest entries,
each with the batch's commit as build_sha; --write-manifest adds them to results/manifest.json
under final_* names. Pointing the generators' names (`batch`, `r1`, ...) at them is a separate,
deliberate edit (tools/repoint_manifest.py, on its own branch).
finalize also stages the R1 run logs of the completed attempts with `git add -f`:
scripts/r1_paper_macros.py reads them and *.log is gitignored. It stages exactly the
r1/R1a/<run>/attempt-N/run-*.log files the seals list, nothing else that is ignored, and commits nothing.
"""
import argparse
import ctypes
import datetime
import hashlib
import json
import os
import mmap
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "scripts"))
import final_batch_env as E  # noqa: E402
import final_batch_hotsets as H  # noqa: E402
import final_batch_plan as P  # noqa: E402
from bench_lock_held import LOCK_FD, holds_bench_lock  # noqa: E402

MIN_MEMAVAIL_KB = 16 * 1024 * 1024          # LG1, quiet-machine conditions
OTHER_USERS_MAX_SHARE = 0.05                # LG1 version b: of one CPU, over 10 s
QUIET_RETRY_S = 60
VOID_EXIT = 3
MANIFEST_NAMES = {"unified": "final_batch"}  # view directory -> manifest name; default final_<dir>
DIR_PREFIX = "final"                         # the default batch directory is results/<DIR_PREFIX>-<sha12>


def select_plan(name):
    """--plan r5: run the R5 batch (tools/r5_batch_plan.py) with its own hotset list and store
    (tools/r5_batch_hotsets.py), in results/r5-<sha12>. The two modules have the interface this
    script uses of the final batch's, so every check below is the same code."""
    global P, H, DIR_PREFIX
    if name == "r5":
        import r5_batch_hotsets
        import r5_batch_plan
        P, H, DIR_PREFIX = r5_batch_plan, r5_batch_hotsets, "r5"


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def git_run(*args, root=None, check=True):
    """One git call of the entry script, as tools/final_batch_env.py says they run: no GIT_* variable
    of the caller, no file-system monitor, no untracked cache."""
    return subprocess.run([*E.GIT, "-C", str(root or ROOT), *args], env=E.git_env(), capture_output=True, text=True, check=check)


def git(*args, root=None):
    return git_run(*args, root=root).stdout.strip()


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Refused(Exception):
    pass


def check_worktree(commit, root=ROOT, batch_dir=None):
    """The batch runs only in a linked worktree whose detached HEAD is `commit`, tracked files clean,
    with no untracked file outside its own directory."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise Refused(f"--commit must be a full 40-hex sha, got {commit!r}")
    if git("rev-parse", "--path-format=absolute", "--git-dir", root=root) == git("rev-parse", "--path-format=absolute", "--git-common-dir", root=root):
        raise Refused(f"{root} is the main checkout; the final batch runs in a dedicated worktree (git worktree add --detach <dir> {commit})")
    if git_run("symbolic-ref", "-q", "HEAD", root=root, check=False).returncode == 0:
        raise Refused("HEAD is on a branch; the dedicated worktree must have a detached HEAD so a commit elsewhere cannot move it")
    if git("rev-parse", "HEAD", root=root) != commit:
        raise Refused(f"HEAD is {git('rev-parse', 'HEAD', root=root)}, not --commit {commit}")
    if git("status", "--porcelain", "--untracked-files=no", root=root):
        raise Refused("tracked files have uncommitted changes; the commit must describe the code")
    hidden = hidden_tracked(root)
    if hidden:
        raise Refused(f"{HIDDEN}: {some(hidden)}")
    stray = untracked(root, batch_dir)
    if stray:
        raise Refused(f"{UNTRACKED}: {some(stray)}. Commit, remove or ignore them")


def some(items):
    return f"{', '.join(items[:5])}{' ...' if len(items) > 5 else ''}"


def hotset_files(root=None):
    """The files H.check_inputs reads: the list, the store and the prediction-path page lists; for
    --plan r5 also the final batch's list and the store files its rowid controls come from."""
    root = root or ROOT
    files = [root / H.LIST, *sorted((root / H.STORE).glob("*")), *(root / f for f in sorted(H.PREDICTION_PATHS)),
             *getattr(H, "also_read", lambda _root: ())(root)]
    return [f for f in files if f.is_file()]


def frozen_hotsets(plan, drop=False):
    """drop: under the lock, at `run`'s start and at every block's."""
    try:
        return H.check_inputs(plan, ROOT)
    except H.HotsetError as e:
        raise Refused(f"frozen hotsets: {e}") from None
    finally:
        if drop:
            drop_caches(hotset_files())


FINALIZE_WRITES = ("results/manifest.json", "results/RESULT_PROVENANCE.md")     # with --write-manifest
FINALIZE_RECORD = "finalize.json"       # in the batch directory: {path: sha256} of the files its finalize --write-manifest wrote


def changed_tracked(root=None, finalize_of=None):
    """`git status` lines of the tracked files that differ from HEAD. With finalize_of, a Batch,
    two kinds of line are left out, by what its finalize does and not by what a path looks like:
    the R1 run logs finalize stages, staged and unchanged since, and a file an earlier
    finalize --write-manifest wrote that still has the bytes it wrote (FINALIZE_RECORD)."""
    root = root or ROOT
    lines = git_run("status", "--porcelain", "--untracked-files=no", root=root).stdout.splitlines()      # git() strips the first line's status
    if finalize_of is None:
        return lines
    staged = {p.relative_to(root.resolve()).as_posix() for p in r1_run_logs(finalize_of)}
    wrote = finalize_of.wrote()
    return [l for l in lines if not (l[:2] == "A " and l[3:] in staged) and not (l[:2] == " M" and wrote.get(l[3:]) == sha256(root / l[3:]))]


HIDDEN = "git does not compare these tracked files with the commit (assume-unchanged or skip-worktree)"


def hidden_tracked(root=None):
    """Tracked files whose index entry carries assume-unchanged or skip-worktree. `git status`
    reports no change to them whatever their bytes, so one of them makes changed_tracked blind."""
    lines = git_run("ls-files", "-v", root=root).stdout.splitlines()
    return [l[2:] for l in lines if l[:1] != "H"]


UNTRACKED = "untracked files that git does not ignore (a runner could load or read one)"
# Which untracked files stop a batch. Git ignores neither kind, and the batch's own directory is left out.
#   a file with one of LOADABLE's suffixes, anywhere    Python, bash and the loader load it by name (json.py beside a runner),
#                                                       or a runner reads it as data
#   any file under a top-level directory whose name     the directories the batch starts code from or reads inputs in
#   starts with one of INPUT_DIRS
#   any other file                                      left alone: nohup.out of the launch, an editor's swap file
LOADABLE = (".py", ".pyc", ".so", ".sh", ".pth", ".csv", ".json", ".db")
INPUT_DIRS = ("scripts", "tools", "strategies", "pipeline", "config", "hotsets", "results", "workloads")       # workloads_refined too


def stops_a_batch(path):
    return path.endswith(LOADABLE) or ("/" in path and path.startswith(INPUT_DIRS))


def inside(root, batch_dir):
    """The batch directory relative to the worktree, with a closing slash."""
    try:
        return Path(batch_dir).resolve().relative_to(Path(root).resolve()).as_posix() + "/"
    except ValueError:
        raise Refused(f"the batch directory {batch_dir} is not inside the worktree {root}") from None


def untracked(root=None, batch_dir=None):
    """The files of the worktree that are neither tracked nor ignored and that a runner could load
    or read (stops_a_batch), but for the batch's own directory, the one place the batch writes
    that git may not ignore. No tracked-file check sees one."""
    root = root or ROOT
    files = git_run("ls-files", "--others", "--exclude-standard", "-z", root=root).stdout.split("\0")[:-1]
    own = inside(root, batch_dir) if batch_dir else None
    return sorted(f for f in files if stops_a_batch(f) and not (own and f.startswith(own)))


def worktree_state(root=None, finalize_of=None, batch_dir=None):
    """The commit's side of what every block must run on: HEAD, the hotset list, the tracked
    files, and no untracked file outside the batch directory."""
    root = root or ROOT
    wrote = finalize_of.wrote() if finalize_of else {}      # a file --write-manifest wrote is untracked where the commit lacks it
    return {"head": git("rev-parse", "HEAD", root=root), "hotsets_sha256": sha256(root / H.LIST) if (root / H.LIST).is_file() else None,
            "changed_tracked": changed_tracked(root, finalize_of), "hidden_tracked": hidden_tracked(root),
            "untracked": [f for f in untracked(root, batch_dir) if f not in wrote or wrote[f] != sha256(root / f)]}


def stat_of(path, follow=True):
    """[st_dev, st_ino, st_size, st_mtime_ns]; None for a missing file, "dir" for a directory. A
    write, a replacement and a `git checkout` each move one of the four. st_ctime_ns is left out:
    a chmod moves it and changes no byte."""
    try:
        st = os.stat(path) if follow else os.lstat(path)
    except FileNotFoundError:
        return None
    return "dir" if stat.S_ISDIR(st.st_mode) else [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


def database_stat(root=None):
    """{database: [*stat_of, st_nlink]} of the databases the plan reads. A block compares these
    and never reads a database: the bytes would be in the page cache when its first timed run
    starts. A change of content that keeps the first four is left to the sha256 of `run`, a resume
    and finalize. st_nlink is there because a second name shares the page cache: a read through
    it, by anyone, makes the batch's database resident (own_databases)."""
    root, out = root or ROOT, {}
    for db in P.databases(P.build(root=root)):
        if not (root / db).is_file():
            raise Refused(f"{db} is missing; the plan's runs read it")
        out[db] = [*stat_of(root / db), os.stat(root / db).st_nlink]
    return out


DATABASE_STAT = "(dev, ino, size, mtime_ns, names)"


def own_databases(stats):
    """Refuse a database that has another name. `run` calls it when it starts or resumes; inside
    a block the count is part of database_stat, so a link made there voids the block."""
    linked = [f"{db} has {st[4]} names" for db, st in sorted(stats.items()) if st[4] != 1]
    if linked:
        raise Refused("a database is a hard link: " + "; ".join(linked) + ". A read through the other name puts the batch's database "
                      "in the page cache. The batch worktree must hold its own copy of each database (cp, not ln); remove the other name")


def code_stat(root=None):
    """{path: stat_of} of every tracked file and harness binary, without opening one. The content
    checks at a block's two ends miss a file that changed and changed back in between, while a
    runner started; this map, taken at both ends, differs."""
    root = root or ROOT
    out = {f: stat_of(root / f, follow=False) for f in git_run("ls-files", "-z", root=root).stdout.split("\0")[:-1]}
    out = {f: st for f, st in out.items() if st != "dir"}           # a submodule's directory changes with its files
    out.update({b: stat_of(root / b) for b in P.HARNESS_BINARIES})
    return out


def stat_digest(stats):
    return {"files": len(stats), "sha256": hashlib.sha256(json.dumps(stats, sort_keys=True).encode()).hexdigest()}


INSIDE = ("python3", "bash", "sh")      # the names the runners start themselves


def interpreter_names(plan, root=None):
    """The programs the plan's commands start by name: each argv's first word, or the program
    its `#!` line names when that word is a script of the checkout, and INSIDE."""
    root, names = root or ROOT, set(INSIDE)
    for first in sorted({inv.argv[0] for inv in plan}):
        if (root / first).is_file():
            with open(root / first, "rb") as f:
                words = f.readline().decode(errors="replace")[2:].split()
            first = next(w for w in words[1:] if not w.startswith("-")) if Path(words[0]).name == "env" else words[0]
        names.add(first)
    return sorted(names)


def which(name):
    path = name if "/" in name else shutil.which(name)
    if not path or not Path(path).is_file():
        raise Refused(f"{name} is not on PATH; the plan's commands start it")
    return os.path.abspath(path)


def interpreter_stat(root=None):
    """{name: [path on PATH, the file it resolves to, *stat_of that file]}: what a block compares.
    A program put earlier on PATH moves the first, a replaced link the second, a rewrite the rest."""
    return {n: [which(n), os.path.realpath(which(n)), *stat_of(os.path.realpath(which(n)))] for n in interpreter_names(P.build(root=root or ROOT), root)}


def interpreters(root=None):
    """({name: path, realpath, sha256, version}, interpreter_stat) of this `run`. The runners are
    started as `python3 ...` and by `#!/usr/bin/env bash`, as at 6eb7022, so the caller's PATH
    picks them. The stat, the same before and after the hash, is what the run's blocks compare."""
    before, out = interpreter_stat(root), {}
    for n, (path, real, *_st) in before.items():
        r = subprocess.run([path, "--version"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        out[n] = {"path": path, "realpath": real, "sha256": sha256(real), "version": ((r.stdout or r.stderr).strip().splitlines() or [""])[0]}
    drop_caches(v["realpath"] for v in out.values())
    if interpreter_stat(root) != before:
        raise Refused("an interpreter changed while it was hashed")
    return out, before


def interpreter_changes(old, new):
    """{name: {old, new}} of the interpreters that differ between two records: the path PATH
    gives, the file, its sha256 or its version. A security upgrade does this during a batch of
    several days. The block it happens in is void; the batch goes on and keeps the record
    (PI decision of 2026-12-22)."""
    return {n: {"old": old.get(n), "new": new.get(n)} for n in sorted(set(old) | set(new)) if old.get(n) != new.get(n)}


_libc = ctypes.CDLL(None, use_errno=True)
_libc.mmap.restype = ctypes.c_void_p
_libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
_libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p]
_libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]


def resident_pages(path):
    """How many pages of the file are in the page cache (mincore). Mapping a file reads no page."""
    size = os.path.getsize(path)
    if size == 0:
        return 0
    fd = os.open(path, os.O_RDONLY)
    try:
        addr = _libc.mmap(None, size, mmap.PROT_READ, mmap.MAP_SHARED, fd, 0)
        if addr in (None, ctypes.c_void_p(-1).value):
            raise OSError(ctypes.get_errno(), f"mmap {path}")
        try:
            vec = ctypes.create_string_buffer((size + mmap.PAGESIZE - 1) // mmap.PAGESIZE)
            if _libc.mincore(addr, size, vec) != 0:
                raise OSError(ctypes.get_errno(), f"mincore {path}")
            return sum(b & 1 for b in vec.raw)
        finally:
            _libc.munmap(addr, size)
    finally:
        os.close(fd)


def drop_cache(path, tries=1):
    """Take the file out of the page cache (POSIX_FADV_DONTNEED, as scripts/check_readahead.py does
    before its cold read) and return the pages still resident. A dirty page stays, and so does
    one another process has mapped, as an interpreter's are."""
    fd = os.open(path, os.O_RDONLY)
    try:
        for n in range(tries):
            time.sleep(0.01 if n else 0)
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            left = resident_pages(path)
            if left == 0:
                break
    finally:
        os.close(fd)
    return left


def drop_caches(paths):
    """`run` leaves nothing it read in the page cache: whatever the entry script hashed or compared
    under the lock is still resident when the next harness starts, until that harness's own
    drop-caches. Every reader of `run` ends with this call on the files it read. The pages left.
    Never called without the lock, nor by finalize: the pages may be another session's run's."""
    return sum(drop_cache(p) for p in paths)


def sha256_uncached(path):
    """(sha256, pages left in the page cache)."""
    digest = sha256(path)
    return digest, drop_cache(path, tries=5)


DATABASES_RECORD = "config/final_batch_databases.json"


def reference_databases(plan, root=None):
    """{database: sha256} the commit says each plan database must have (DATABASES_RECORD)."""
    root = root or ROOT
    if not (root / DATABASES_RECORD).is_file():
        raise Refused(f"{DATABASES_RECORD} is missing; it records the sha256 each database of the plan must have")
    record = json.loads((root / DATABASES_RECORD).read_text())["databases"]
    missing = [db for db in P.databases(plan) if "sha256" not in record.get(db, {})]
    if missing:
        raise Refused(f"{DATABASES_RECORD} records no sha256 for {', '.join(missing)}; the plan's runs read " + ("it" if len(missing) == 1 else "them"))
    return {db: record[db]["sha256"] for db in P.databases(plan)}


def hash_databases(plan, root=None, drop=False):
    """({database: sha256}, database_stat, {database: pages still in the page cache}) of the plan's
    databases. The stat, the same before and after the hash, is what the blocks that follow
    compare. Called where nothing is timed: when `run` starts or resumes, under the lock and
    with drop, and in finalize, which takes no lock and must leave the page cache alone."""
    root = root or ROOT
    before = database_stat(root)
    have = {db: sha256_uncached(root / db) if drop else (sha256(root / db), None) for db in P.databases(plan)}
    if database_stat(root) != before:
        raise Refused("a database changed while it was hashed")
    return {db: digest for db, (digest, _left) in have.items()}, before, {db: left for db, (_digest, left) in have.items()}


def check_databases(have, meta, reference):
    """Compare the hashed databases with batch.json, when there is one, and with the commit's record."""
    if meta is not None:
        if "databases" not in meta:
            raise Refused("batch.json records no database sha256; it was made before the databases were pinned")
        bad = [f"{db} sha256 {have.get(db)} != {want}" for db, want in meta["databases"].items() if have.get(db) != want]
        if bad:
            raise Refused("a database differs from batch.json: " + "; ".join(bad))
    bad = [f"{db} sha256 {have[db]} != {want}" for db, want in reference.items() if have[db] != want]
    if bad:
        raise Refused(f"a database is not the one {DATABASES_RECORD} records: " + "; ".join(bad)
                      + ". test_typeaware.db is built from test.db by tools/build_typeaware_db.py; test.db comes from git LFS")


def binaries_built(root=None):
    for b in P.HARNESS_BINARIES:
        if not ((root or ROOT) / b).is_file():
            raise Refused(f"{b} is missing; build it at the batch commit first")


def build_state(root=None, batch_dir=None):
    """What every block must run on: the worktree, the harness binaries, the databases and the
    interpreters. Only `run` calls it, under the lock: what it read is dropped from the page cache."""
    root = root or ROOT
    binaries_built(root)
    state = {**worktree_state(root, batch_dir=batch_dir), "binaries": {b: sha256(root / b) for b in P.HARNESS_BINARIES},
             "databases": database_stat(root), "interpreters": interpreter_stat(root)}
    drop_caches([root / b for b in P.HARNESS_BINARIES] + [root / H.LIST] * (root / H.LIST).is_file())
    return state


def worktree_mismatch(batch, state):
    out = []
    if state["head"] != batch["commit"]:
        out.append(f"HEAD {state['head']} != {batch['commit']}")
    if state.get("hotsets_sha256") != batch["hotsets_sha256"]:
        out.append(f"{H.LIST} sha256 {state.get('hotsets_sha256')} != {batch['hotsets_sha256']}")
    changed = state.get("changed_tracked", ["not recorded"])
    if changed:
        out.append(f"tracked files changed: {some([l.strip() for l in changed])}")
    hidden = state.get("hidden_tracked", ["not recorded"])
    if hidden:
        out.append(f"{HIDDEN}: {some(hidden)}")
    stray = state.get("untracked", ["not recorded"])
    if stray:
        out.append(f"{UNTRACKED}: {some(stray)}")
    return out


def build_mismatch(batch, state):
    """batch: batch.json, and under database_stat and interpreter_stat the stats check_databases
    and check_interpreters took."""
    out = worktree_mismatch(batch, state) + [f"{b} sha256 {state['binaries'].get(b)} != {h}" for b, h in batch["binaries"].items()
                                             if state["binaries"].get(b) != h]
    for db, want in batch["database_stat"].items():
        have = state.get("databases", {}).get(db)
        if have != want:
            out.append(f"{db} changed: {DATABASE_STAT} {have} != {want}")
    for name, want in batch["interpreter_stat"].items():
        have = state.get("interpreters", {}).get(name)
        if have != want:
            out.append(f"{name} changed: (path, file, dev, ino, size, mtime_ns) {have} != {want}")
    return out


def moved_files(before, after):
    """The files whose stat differs between two code_stat maps."""
    return sorted(f for f in set(before) | set(after) if before.get(f) != after.get(f))


# ------------------------------------------------------------------------------ batch state
class Batch:
    def __init__(self, d):
        self.dir = Path(d).resolve()
        if (ROOT / "results").resolve() not in self.dir.parents:
            raise Refused(f"the batch directory {self.dir} must be under {ROOT / 'results'}")
        inside(ROOT, self.dir)              # results/ may be a link that leads out of the worktree

    def log(self, *fields):
        with open(self.dir / "log.tsv", "a") as f:
            f.write("\t".join([now(), *map(str, fields)]) + "\n")
        print("final_batch:", *fields, flush=True)

    def meta(self):
        return json.loads((self.dir / "batch.json").read_text())

    def wrote(self):
        """{path: sha256} of the files this batch's finalize --write-manifest wrote."""
        record = self.dir / FINALIZE_RECORD
        return json.loads(record.read_text()) if record.exists() else {}

    @staticmethod
    def identity(commit, plan, quiet):
        return {"commit": commit, "plan_hash": P.plan_hash(plan), "order_seed": P.ORDER_SEED, "scope": P.PI._asdict(),
                "hotsets_sha256": sha256(ROOT / H.LIST), "quiet_check": quiet}

    def existing(self, commit, plan, quiet):
        """batch.json, written once, or None before the first `run`. A rerun must match it: same
        commit, same plan, same quiet check. Reads nothing large, so it also runs before the lock."""
        if not (self.dir / "batch.json").exists():
            return None
        have = self.meta()
        diff = [k for k, v in self.identity(commit, plan, quiet).items() if have.get(k) != v]
        if diff:
            raise Refused(f"{self.dir}/batch.json was created with another {', '.join(diff)}; one batch is one commit, one plan and one quiet check")
        return have

    def create(self, commit, plan, quiet, databases, interpreters):
        meta = dict(self.identity(commit, plan, quiet), binaries=build_state(batch_dir=self.dir)["binaries"], databases=databases,
                    interpreters=interpreters, PATH=os.environ.get("PATH", ""),
                    created_utc=now(), lock=os.environ.get("BENCH_LOCK_FILE", ""), argv=sys.argv)
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "batch.json").write_text(json.dumps(meta, indent=1) + "\n")
        self.log("created", commit)
        return meta

    def runs(self):
        """The record of every `run` that got past its checks, in order (runs/run-N.json)."""
        files = sorted((self.dir / "runs").glob("run-*.json"), key=lambda p: number(p, "run-"))
        return [json.loads(p.read_text()) for p in files]

    def new_run(self, record):
        """Write runs/run-N.json: what this `run` compared its blocks with. batch.json is written
        once and holds the first run's; finalize compares each block with the record of its run."""
        (self.dir / "runs").mkdir(exist_ok=True)
        record = dict(run=next_number(self.dir / "runs", "run-"), utc=now(), argv=sys.argv, PATH=os.environ.get("PATH", ""), **record)
        write_json(self.dir / "runs" / f"run-{record['run']}.json", record)
        return record

    def attempts(self, seed):
        d = self.dir / "blocks" / f"seed{seed:02d}"
        return sorted((p for p in d.glob("attempt-*") if (p / "block.json").exists()), key=lambda p: number(p, "attempt-"))

    def done_attempt(self, seed):
        done = [p for p in self.attempts(seed) if json.loads((p / "block.json").read_text())["state"] == "done"]
        return done[-1] if done else None

    def new_attempt(self, seed):
        """Mark every attempt a stopped batch left unfinished as interrupted, then make the next
        one. An attempt directory without block.json is one too: the batch stopped between making
        the directory and writing the record. No name is used twice."""
        d = self.dir / "blocks" / f"seed{seed:02d}"
        for p in sorted(d.glob("attempt-*"), key=lambda p: number(p, "attempt-")):
            rec = json.loads((p / "block.json").read_text()) if (p / "block.json").exists() else {"seed": seed, "attempt": p.name, "state": "no block.json"}
            if rec["state"] in ("no block.json", "starting", "running"):
                write_json(p / "block.json", dict(rec, state="interrupted", interrupted_while=rec["state"], marked_utc=now()))
                self.log("interrupted", f"seed{seed:02d}", p.name, f"was {rec['state']}")
        a = d / f"attempt-{next_number(d, 'attempt-')}"
        (a / "logs").mkdir(parents=True)
        return a


def number(path, prefix):
    """N of <prefix>N or <prefix>N.<suffix>; 0 for another name."""
    m = re.fullmatch(re.escape(prefix) + r"(\d+)(\..*)?", Path(path).name)
    return int(m.group(1)) if m else 0


def next_number(parent, prefix):
    """One more than the highest <prefix>N in `parent`, whatever that entry holds: a name is never
    used twice, so an attempt a stopped batch left half made is kept and not written into."""
    return max((number(p, prefix) for p in Path(parent).glob(prefix + "*")), default=0) + 1


def write_text(path, text):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def write_json(path, obj):
    write_text(path, json.dumps(obj, indent=1) + "\n")


# ------------------------------------------------------------------------------ the seal of an attempt
SEAL = "seal.json"
OUTSIDE_SEAL = ("block.json", "block.json.tmp", SEAL, SEAL + ".tmp")       # the block's own record, and the seal
R1_RUN_LOG = re.compile(r"r1/R1a/[^/]+/attempt-[^/]+/run-[^/]+\.log")


def tree(a):
    """{path under the attempt directory: sha256, or "-> target" for a link} of all it holds."""
    out = {}
    for d, dirs, files in os.walk(a):
        for name in files + [n for n in dirs if os.path.islink(os.path.join(d, n))]:
            path = os.path.join(d, name)
            rel = os.path.relpath(path, a)
            if rel not in OUTSIDE_SEAL:
                out[rel] = f"-> {os.readlink(path)}" if os.path.islink(path) else sha256(path)
    return out


def seal(a):
    """Write the attempt's seal, after its last invocation: what the block produced, file by file.
    {files, sha256 of the seal, pages of the attempt left in the page cache} goes into block.json.
    Hashing reads every output, aging's two copies of a database among them, so all of it is
    dropped again; os.sync() first, as drop-caches does, because a page not yet written stays."""
    files = tree(a)
    text = json.dumps(files, indent=1) + "\n"
    write_text(a / SEAL, text)
    os.sync()
    left = drop_caches(a / f for f, digest in files.items() if not digest.startswith("-> "))
    return {"files": len(files), "sha256": hashlib.sha256(text.encode()).hexdigest(), "resident_pages": left}


def sealed(a, rec, name):
    """The seal of a done attempt, {path: sha256}, once the attempt directory holds exactly that:
    finalize takes nothing that was added, removed or changed after the block ended. A delivered
    hotset must also be the one block.json hashed when its invocation ended."""
    if "seal" not in rec:
        raise Refused(f"{name} has no seal; it ran before attempts were sealed")
    if not (a / SEAL).is_file() or sha256(a / SEAL) != rec["seal"]["sha256"]:
        raise Refused(f"{name}: {SEAL} is not the one block.json records")
    want, have = json.loads((a / SEAL).read_text()), tree(a)
    diff = [f"{what} {some(files)}" for what, files in (("added", sorted(set(have) - set(want))), ("removed", sorted(set(want) - set(have))),
                                                        ("changed", sorted(f for f in set(want) & set(have) if want[f] != have[f]))) if files]
    if diff:
        raise Refused(f"{name} is not as its block left it: {'; '.join(diff)}")
    late = [f"{inv} {f}" for inv, v in rec["invocations"].items() for f, digest in v["hotsets"].items() if want.get(f"{v['outdir']}/{f}") != digest]
    if late:
        raise Refused(f"{name}: a delivered hotset changed after its invocation ended: {some(late)}")
    return want


# ------------------------------------------------------------------------------ quiet machine
def quiet_conditions(version, proc=Path("/proc")):
    """LG1's quiet-machine conditions. ([failed condition, ...], record)."""
    import cpu_guard
    psi = cpu_guard._pressure(proc)
    mem = int(cpu_guard._memavail_kb(proc) or 0)
    failed = []
    if mem < MIN_MEMAVAIL_KB:
        failed.append(f"MemAvailable {mem} kB < {MIN_MEMAVAIL_KB}")
    failed += [f"{k}={v}" for k, v in sorted(psi.items()) if k.endswith("_avg10") and not k.startswith("cpu_") and float(v) != 0]
    cpus, me = set(cpu_guard.measurement_cpus()), os.getuid()
    a = cpu_guard._scan(proc)
    if version == "a":
        others = sorted({t["uid"] for t in a.values() if t["uid"] >= 1000 and t["uid"] != me and t["cpu"] in cpus})
        if others:
            failed.append(f"processes of uid {others} are on the measurement CPUs")
        share = None
    else:
        time.sleep(10)
        busy = cpu_guard.busy_threads(a, cpu_guard._scan(proc), cpus, 10, os.getpid())
        share = round(sum(t["share"] for t in busy if t["user"] not in ("own", "root", cpu_guard._user(me))), 3)
        if share >= OTHER_USERS_MAX_SHARE:
            failed.append(f"other users use {share} of one CPU on the measurement CPUs")
    return failed, {"utc": now(), "version": version, "memavail_kb": mem, "psi": psi, "other_users_share": share,
                    "loadavg": (proc / "loadavg").read_text().strip()}


def wait_quiet(version, batch, label, sleep=time.sleep):
    if version == "off":
        return {"version": "off", "waited_s": 0}
    start = time.time()
    while True:
        failed, rec = quiet_conditions(version)
        if not failed:
            return dict(rec, waited_s=round(time.time() - start))
        batch.log("not quiet", label, "; ".join(failed))
        sleep(QUIET_RETRY_S)


# ------------------------------------------------------------------------------ running
def runner_env(inv, out, *extra):
    """The environment of the invocation's runner, whose output is `out`: the caller's, so that
    the harness starts in the environment it always had, with the invocation's variables.
    EXPERIMENT_ROOT is dropped: the runners read the database, traces and hotsets under it, and
    the batch reads this checkout's. A runner that reads hotsets is put on the frozen ones
    (scripts/frozen_hotsets.py); loading that module took the caller's FROZEN_HOTSETS out of this
    process's environment. cmd_run refused every other variable of the caller that changes what
    a runner runs (tools/final_batch_env.py)."""
    env = dict(os.environ, **{k: v.replace("{out}", str(out)) for pairs in extra for k, v in pairs})
    env.pop("EXPERIMENT_ROOT", None)
    if H.frozen(inv):
        env.update({H.F.ENV_ID: inv.id, H.F.ENV_OUT: str(out)})
    return env


def launch(inv, out, logdir):
    """Run one invocation; rc, or raises on a signal after stopping it. pass_fds keeps fd 9, the
    lock scripts/bench_lock.sh took: subprocess closes every other descriptor by default, and a
    runner without it fails require_bench_lock. The output's parent is made here: the head-to-head
    scripts create their own directory and refuse one whose parent is missing."""
    argv = [a.replace("{out}", str(out)) for a in inv.argv]
    env = runner_env(inv, out, inv.env)
    out.parent.mkdir(parents=True, exist_ok=True)
    stem = logdir / inv.id.replace("/", "_")
    with open(f"{stem}.out", "w") as o, open(f"{stem}.err", "w") as e:
        p = subprocess.Popen(argv, cwd=ROOT, env=env, stdout=o, stderr=e, pass_fds=(LOCK_FD,))
        try:
            return p.wait()
        except BaseException:
            p.terminate()
            p.wait()
            raise


def gate(plan, batch):
    """Every runner's own dry run, before anything is measured: it stops on a missing input."""
    scratch = batch.dir / "gate-not-written"
    cfg = P.r3_config()
    for inv in plan:
        if inv.runner == "run_r3":
            missing = [f for f in P.r3_inputs(inv.block, cfg) if not (ROOT / f).is_file()]
            if missing:
                raise Refused(f"input gate: {inv.id} lacks {', '.join(missing)}")
        if inv.dry_argv is None:
            continue
        is_env = bool(inv.dry_argv) and isinstance(inv.dry_argv[0], tuple)
        argv = inv.argv if is_env else inv.dry_argv
        env = runner_env(inv, scratch, inv.env, inv.dry_argv if is_env else ())
        r = subprocess.run([a.replace("{out}", str(scratch)) for a in argv], cwd=ROOT, env=env, capture_output=True, text=True)
        if r.returncode != 0:
            raise Refused(f"input gate: the dry run of {inv.id} failed:\n{(r.stderr or r.stdout).strip()[-800:]}")
    batch.log("gate ok", sum(i.dry_argv is not None for i in plan), "dry runs")


def run_block(batch, meta, plan, seed, quiet):
    a = batch.new_attempt(seed)
    order = P.block_order(plan, seed)
    rec = {"seed": seed, "attempt": a.name, "state": "starting", "run": meta.get("run"), "order_seed": P.ORDER_SEED,
           "order": [i.id for i in order], "invocations": {}}
    write_json(a / "block.json", rec)                       # before the start checks: a batch stopped in them leaves a record
    stats = code_stat()
    start = dict(build_state(batch_dir=batch.dir), code_stat=stat_digest(stats))
    bad = build_mismatch(meta, start)
    try:
        hotsets = frozen_hotsets(plan, drop=True)
    except Refused as e:
        bad.append(str(e))
    if bad:
        write_json(a / "block.json", dict(rec, state="void", void_reason="start: " + "; ".join(bad), start={"utc": now(), **start}))
        batch.log("void", f"seed{seed:02d}", a.name, "start: " + "; ".join(bad))
        return "void"
    rec["state"] = "running"
    write_json(a / "block.json", rec)                       # the order is on disk before the first run
    rec["quiet"] = wait_quiet(quiet, batch, f"seed{seed:02d}")
    rec["start"] = {"utc": now(), **start}
    write_json(a / "block.json", rec)
    batch.log("block start", f"seed{seed:02d}", a.name)
    state = "done"
    for inv in order:
        t0 = now()
        rc = launch(inv, a / inv.outdir, a / "logs")
        delivered, wrong = H.check_delivered(inv, a / inv.outdir, hotsets) if rc == 0 else ({}, [])
        rec["invocations"][inv.id] = {"rc": rc, "start_utc": t0, "end_utc": now(), "outdir": inv.outdir, "hotsets": delivered,
                                      **({"hotsets_not_frozen": wrong} if wrong else {})}
        write_json(a / "block.json", rec)
        batch.log("invocation", inv.id, a.name, f"rc={rc}", *([f"hotsets not frozen: {'; '.join(wrong[:3])}"] if wrong else []))
        if rc != 0 or wrong:
            state = "failed"
            break
    if state == "done":
        rec["seal"] = seal(a)                               # after the last invocation: nothing timed follows in this block
    end_stats = code_stat()
    end = dict(build_state(batch_dir=batch.dir), code_stat=stat_digest(end_stats))
    bad = build_mismatch(meta, end)
    moved = moved_files(stats, end_stats)
    if moved:
        bad.append(f"files were written or replaced during the block, whatever their bytes are now: {some(moved)}")
    rec["end"] = {"utc": now(), **end}
    if bad:
        state, rec["void_reason"] = "void", "end: " + "; ".join(bad)
    write_json(a / "block.json", dict(rec, state=state))
    batch.log(state, f"seed{seed:02d}", a.name, rec.get("void_reason", ""))
    return state


def readahead_attempts(batch, when):
    """readahead/attempts/<when>-N, in order: one directory per run of the check, never reused."""
    d = batch.dir / "readahead" / "attempts"
    return sorted(d.glob(f"{when}-*"), key=lambda p: number(p, f"{when}-"))


def readahead_result(batch, when):
    """readahead/<when>.jsonl once it is the record of the last run of the check, else None. The
    entry script copies a record there only after the check passed with no file moved under it, so
    a record of a refused check, which stays in its attempt directory, is never the result."""
    final = batch.dir / "readahead" / f"{when}.jsonl"
    if not final.exists():
        return None
    last = readahead_attempts(batch, when)[-1:]
    if not last or not (last[0] / final.name).is_file() or (last[0] / final.name).read_bytes() != final.read_bytes():
        raise Refused(f"{final} is not the record of the last readahead check ({when}) under {final.parent}/attempts")
    return final


def run_readahead(batch, meta, plan, when):
    inv = next(i for i in plan if i.block == when)
    if readahead_result(batch, when):
        return
    final = batch.dir / inv.outdir
    stats = code_stat()
    bad = build_mismatch(meta, build_state(batch_dir=batch.dir))
    if bad:
        raise Refused("readahead check: " + "; ".join(bad))
    (final.parent / "attempts").mkdir(parents=True, exist_ok=True)
    a = final.parent / "attempts" / f"{when}-{next_number(final.parent / 'attempts', f'{when}-')}"
    a.mkdir()
    rc = launch(inv, a / final.name, a)
    moved = moved_files(stats, code_stat())
    refused = f"files were written or replaced while it ran: {some(moved)}" if moved else f"it failed (rc={rc})" if rc != 0 else \
        "it left no record" if not ((a / final.name).is_file() and (a / final.name).read_text().strip()) else None
    batch.log("readahead", when, a.name, f"rc={rc}", f"refused: {refused}" if refused else "accepted")
    if refused:
        raise Refused(f"readahead check ({when}): {refused}; its record stays in {a} and is not the result")
    write_text(final, (a / final.name).read_text())


def cmd_run(a):
    caller = E.refused(os.environ)
    if caller:
        raise Refused("unset " + ", ".join(caller) + ": a runner would inherit " + ("it" if len(caller) == 1 else "them") + ". "
                      + "; ".join(f"{k}: {E.why(k)[1]}" for k in caller) + " (tools/final_batch_env.py)")
    plan = P.build()
    # Before the lock, and again under it: every refusal that reads no database, so a batch that
    # cannot start does not queue for days first. Nothing is dropped from the page cache without the lock.
    locked = holds_bench_lock()
    frozen_hotsets(plan, drop=locked)
    batch = Batch(a.batch_dir or ROOT / "results" / f"{DIR_PREFIX}-{a.commit[:12]}")
    check_worktree(a.commit, batch_dir=batch.dir)
    reference = reference_databases(plan)
    own_databases(database_stat())
    binaries_built()
    meta = batch.existing(a.commit, plan, a.quiet_check)
    if not locked:
        if os.environ.get("FINAL_BATCH_LOCKED"):
            sys.exit("final_batch.py: scripts/bench_lock.sh ran but this process does not hold the lock")
        env = dict(os.environ, FINAL_BATCH_LOCKED="1", BENCH_LOCK_WAIT=os.environ.get("BENCH_LOCK_WAIT", str(7 * 86400)))
        os.execve(str(ROOT / "scripts/bench_lock.sh"), [str(ROOT / "scripts/bench_lock.sh"), sys.executable, *sys.argv], env)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    digests, database_stats, resident = hash_databases(plan, drop=True)
    check_databases(digests, meta, reference)
    have, interpreter_stats = interpreters()
    meta = meta or batch.create(a.commit, plan, a.quiet_check, digests, have)
    if "interpreters" not in meta:
        raise Refused("batch.json records no interpreter; it was made before they were pinned")
    changed = interpreter_changes((batch.runs() or [meta])[-1]["interpreters"], have)
    run = batch.new_run({"interpreters": have, "interpreter_changes": changed, "interpreter_stat": interpreter_stats,
                         "database_stat": database_stats, "database_pages_left": resident})
    meta = dict(meta, run=run["run"], database_stat=database_stats, interpreter_stat=interpreter_stats)
    batch.log("databases", f"sha256 as batch.json and {DATABASES_RECORD}", json.dumps(database_stats, sort_keys=True),
              "pages left in the page cache: " + json.dumps(resident, sort_keys=True))
    batch.log("interpreters", "changed since the last run: " + json.dumps(changed, sort_keys=True) if changed else "as the last run",
              json.dumps(interpreter_stats, sort_keys=True))
    bad = build_mismatch(meta, build_state(batch_dir=batch.dir))
    if bad:
        raise Refused("the build differs from batch.json: " + "; ".join(bad))
    gate(plan, batch)
    run_readahead(batch, meta, plan, "start")
    ran = 0
    for seed in P.SEEDS:
        if batch.done_attempt(seed):
            continue
        if a.max_blocks is not None and ran >= a.max_blocks:
            batch.log("paused", f"before seed{seed:02d}")
            return 0
        state = run_block(batch, meta, plan, seed, a.quiet_check)
        ran += 1
        if state == "void":
            return VOID_EXIT
        if state != "done":
            return 1
    run_readahead(batch, meta, plan, "end")
    batch.log("complete")
    return 0


# ------------------------------------------------------------------------------ finalize
def view_links(batch, plan):
    """{view path: target}, both relative to the batch directory: each completed attempt's outputs
    in the layout the generators read."""
    links = {}
    for seed in P.SEEDS:
        a = batch.done_attempt(seed)
        if a is None:
            raise Refused(f"block seed{seed:02d} has no done attempt")
        arel = a.relative_to(batch.dir).as_posix()
        for inv in P.block(plan, seed):
            if not (a / inv.outdir).exists():
                raise Refused(f"{inv.id} left no {inv.outdir} in its done attempt {arel}")
            top, _, leaf = inv.outdir.partition("/")
            if top == "unified":
                links[f"unified/seed{seed:02d}"] = f"{arel}/unified"
            elif top in ("grace", "ram"):
                links[f"{'grace_check' if top == 'grace' else 'ram_pressure'}/{leaf}"] = f"{arel}/{inv.outdir}"
            elif top == "ycsb":
                links[f"ycsb_{leaf}/seed{seed}"] = f"{arel}/{inv.outdir}"
            elif top == "r1":                       # scripts/r1_paper_macros.py reads one R1a/ of run directories
                runs = sorted((a / "r1" / "R1a").glob("*"))
                if not runs:
                    raise Refused(f"{inv.id} left no run directory in {arel}/r1/R1a")
                for run in runs:
                    links[f"r1/R1a/{run.name}"] = f"{arel}/r1/R1a/{run.name}"
            else:
                links[f"{top}/seed{seed:02d}"] = f"{arel}/{inv.outdir}"
    return links


def r1_run_logs(batch):
    """The R1 run logs the completed attempts' seals list, the only ignored files finalize stages."""
    out = []
    for seed in P.SEEDS:
        a = batch.done_attempt(seed)
        files = json.loads((a / SEAL).read_text()) if (a / SEAL).is_file() else {}
        out += [a / f for f in files if R1_RUN_LOG.fullmatch(f)]
    return sorted(out)


def check_submodules(root=None):
    """tools/gen_provenance.py names a generator as a reader only if its file exists, and some are
    in the paper submodule: without it the provenance table would lose those readers."""
    root = root or ROOT
    for line in git_run("ls-files", "-s", "-z", root=root).stdout.split("\0")[:-1]:
        head, path = line.split("\t", 1)
        mode, want = head.split()[:2]
        if mode != "160000":
            continue
        if not (root / path / ".git").exists():
            raise Refused(f"--write-manifest: the submodule {path} is not checked out (git submodule update --init {path})")
        have = git("rev-parse", "HEAD", root=root / path)
        if have != want or git("status", "--porcelain", "--untracked-files=no", root=root / path):
            raise Refused(f"--write-manifest: the submodule {path} is not at the commit's {want[:12]} with its tracked files unchanged (HEAD {have[:12]})")


INTERPRETER_REPORT = "interpreters.json"       # in the batch directory, written by finalize


def interpreter_report(batch, meta):
    """What the batch's report says about its interpreters: each `run`'s python3, bash and sh (the
    path PATH gave, the file, sha256, version), the attempts that ran in it, and every change
    between one run and the next with the time the later run first saw it. A change does not
    stop a resume or finalize; the block it happened in is void. `since_last_run` is what differs
    now, at finalize, in the files the last run recorded."""
    blocks = {}
    for seed in P.SEEDS:
        for p in batch.attempts(seed):
            rec = json.loads((p / "block.json").read_text())
            blocks.setdefault(rec.get("run"), []).append(f"seed{seed:02d} {p.name} {rec['state']}")
    runs = batch.runs()
    last = (runs or [meta])[-1]["interpreters"]
    now_sha = {n: sha256(v["realpath"]) if os.path.isfile(v["realpath"]) else None for n, v in last.items()}
    return {"first": meta["interpreters"],
            "runs": [{"run": r["run"], "utc": r["utc"], "interpreters": r["interpreters"], "blocks": blocks.get(r["run"], [])} for r in runs],
            "changes": [{"run": r["run"], "first_seen_utc": r["utc"], "changed": r["interpreter_changes"]} for r in runs if r["interpreter_changes"]],
            "since_last_run": {n: {"realpath": v["realpath"], "sha256": v["sha256"], "sha256_now": now_sha[n]} for n, v in last.items() if now_sha[n] != v["sha256"]}}


def manifest_entries(batch, meta, links, root=ROOT):
    rel = batch.dir.relative_to(root.resolve()).as_posix()
    tops = sorted({k.split("/")[0] for k in links})
    out = {MANIFEST_NAMES.get(t, f"final_{t}"): {
        "dir": f"{rel}/view/{t}", "build_sha": meta["commit"], "batch": rel,
        "note": f"final batch, completed block attempts; plan {meta['plan_hash'][:12]}"} for t in tops}
    out["final_readahead"] = {"dir": f"{rel}/readahead", "build_sha": meta["commit"], "batch": rel,
                              "note": "readahead(2) mechanism check before block 1 and after block 10"}
    return out


def cmd_finalize(a):
    if DIR_PREFIX != "final":
        # view_links, the manifest names and the R1 run logs below are the final batch's
        raise Refused("finalize is written for the final batch only; --plan r5 has no finalize yet")
    batch = Batch(a.batch_dir or ROOT / "results" / f"{DIR_PREFIX}-{a.commit[:12]}")
    meta, plan = batch.meta(), P.build()
    if meta["commit"] != a.commit or meta["plan_hash"] != P.plan_hash(plan):
        raise Refused("batch.json was made at another commit or plan")
    if a.write_manifest:
        check_submodules()
    links = view_links(batch, plan)
    for when in ("start", "end"):
        if not readahead_result(batch, when):
            raise Refused(f"the readahead check ({when}) has not run")
    runs = {r["run"]: r for r in batch.runs()}
    for seed in P.SEEDS:
        attempt = batch.done_attempt(seed)
        rec = json.loads((attempt / "block.json").read_text())
        name = f"seed{seed:02d} {rec['attempt']}"
        if rec.get("run") not in runs:
            raise Refused(f"{name} names no run of {batch.dir}/runs; its records cannot be compared with what that run hashed")
        # the stats the block's own `run` took when it hashed the databases and the interpreters, not the block's
        as_hashed = dict(meta, database_stat=runs[rec["run"]]["database_stat"], interpreter_stat=runs[rec["run"]]["interpreter_stat"])
        for when in ("start", "end"):
            bad = build_mismatch(as_hashed, rec[when])
            if bad:
                raise Refused(f"{name} is marked done but its {when} build differs: {'; '.join(bad)}")
        if not rec["start"].get("code_stat") or rec["start"]["code_stat"] != rec["end"].get("code_stat"):
            raise Refused(f"{name} is marked done but files were written or replaced during the block (code_stat)")
        sealed(attempt, rec, name)
    bad = worktree_mismatch(meta, worktree_state(finalize_of=batch, batch_dir=batch.dir))
    if bad:
        raise Refused("the worktree is not the one the blocks ran on: " + "; ".join(bad))
    # no lock is held here and no harness follows: a plain read, and nothing is taken out of the page cache
    check_databases(hash_databases(plan)[0], meta, reference_databases(plan))
    report = interpreter_report(batch, meta)
    write_json(batch.dir / INTERPRETER_REPORT, report)
    print(f"final_batch: interpreters: {len(report['changes'])} change(s) during the batch, {len(report['runs'])} run(s); "
          f"{batch.dir / INTERPRETER_REPORT}", file=sys.stderr)
    for view, target in links.items():
        link = batch.dir / "view" / view
        want = os.path.relpath(batch.dir / target, link.parent)
        if link.is_symlink():
            if os.readlink(link) != want:
                raise Refused(f"{link} already points at {os.readlink(link)}, not {want}")
            continue
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(want)
    logs = [str(p) for p in r1_run_logs(batch)]
    for i in range(0, len(logs), 500):
        git_run("add", "-f", "--", *logs[i:i + 500])
    print(f"final_batch: staged {len(logs)} R1 run logs (git add -f); nothing is committed", file=sys.stderr)
    entries = manifest_entries(batch, meta, links)
    print(json.dumps(entries, indent=2))
    if a.write_manifest:
        path = ROOT / "results/manifest.json"
        manifest = json.loads(path.read_text())
        clash = [n for n, e in entries.items() if n in manifest and manifest[n] != e]
        if clash:
            raise Refused(f"results/manifest.json already has other entries named {clash}")
        text = json.dumps({**manifest, **entries}, indent=2) + "\n"
        # Each file's sha256 is on record as soon as the file is there, so a finalize that stops
        # half way leaves nothing the next one takes for a stranger's edit. The manifest's goes
        # first: until the file follows, it is the commit's and needs no record.
        wrote = dict(batch.wrote(), **{FINALIZE_WRITES[0]: hashlib.sha256(text.encode()).hexdigest()})
        write_json(batch.dir / FINALIZE_RECORD, wrote)
        write_text(path, text)
        try:
            r = subprocess.run([sys.executable, str(ROOT / "tools/gen_provenance.py")])
        finally:
            if (ROOT / FINALIZE_WRITES[1]).is_file():
                write_json(batch.dir / FINALIZE_RECORD, dict(wrote, **{FINALIZE_WRITES[1]: sha256(ROOT / FINALIZE_WRITES[1])}))
        if r.returncode != 0:
            raise Refused(f"tools/gen_provenance.py failed ({r.returncode}); {FINALIZE_WRITES[0]} has the entries, and finalize --write-manifest can be rerun")
    return 0


def cmd_status(a):
    dirs = [Path(a.batch_dir)] if a.batch_dir else sorted((ROOT / "results").glob(f"{DIR_PREFIX}-*"))
    for d in dirs:
        batch = Batch(d)
        print(d, batch.meta()["commit"])
        for seed in P.SEEDS:
            states = [f"{p.name}={json.loads((p / 'block.json').read_text())['state']}" for p in batch.attempts(seed)]
            print(f"  seed{seed:02d}: {', '.join(states) or 'not started'}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--commit", required=True)
    run.add_argument("--quiet-check", required=True, choices=["a", "b", "off"],
                     help="LG1 quiet-machine version; off is for tests and is recorded in batch.json")
    run.add_argument("--max-blocks", type=int, help="stop at a block boundary after this many blocks")
    fin = sub.add_parser("finalize")
    fin.add_argument("--commit", required=True)
    fin.add_argument("--write-manifest", action="store_true")
    st = sub.add_parser("status")
    for p in (run, fin, st):
        p.add_argument("--batch-dir")
        p.add_argument("--plan", choices=["final", "r5"], default="final",
                       help="final: tools/final_batch_plan.py (default). r5: tools/r5_batch_plan.py")
    a = ap.parse_args(argv)
    select_plan(a.plan)
    try:
        return {"run": cmd_run, "finalize": cmd_finalize, "status": cmd_status}[a.cmd](a)
    except Refused as e:
        sys.exit(f"final_batch.py: {e}")


if __name__ == "__main__":
    sys.exit(main())
