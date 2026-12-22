#!/usr/bin/env python3
"""Run the workstation final batch (tools/final_batch_plan.py) in seed blocks, at one commit.

  python3 scripts/final_batch.py run --commit <40-hex sha> --quiet-check a|b [--max-blocks N]
  python3 scripts/final_batch.py status [--batch-dir DIR]
  python3 scripts/final_batch.py finalize --commit <sha> [--write-manifest]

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
`git status` by assume-unchanged or skip-worktree.

The databases. Two of the three databases the plan's runs read are gitignored, so no check of the
tracked files sees them. batch.json records the sha256 of each (final_batch_plan.databases) when
the batch is created. `run` hashes them again each time it starts or resumes, under the lock, and
refuses on a difference; finalize does the same. A block compares only os.stat of each (device,
inode, size, mtime, ctime) with the stat taken at that hash, at its start and at its end, because
reading a database there would put it in the page cache before the timed runs. No sha256 is
compared with a reference outside the batch.

A block with a mismatch of any of these is void: its attempt directory is kept and marked void,
no later block starts, and after the build is restored a rerun redoes the block in a new attempt
directory.

The caller's environment. A runner inherits it, so `run` refuses to start, before it waits for
the lock, while a variable is set that changes what a runner runs: EXPERIMENT_HARNESS, PREAD_REPS,
R1_DRY_RUN and the others tools/final_batch_env.py classes as refused. That file lists every
variable the batch's code reads.

Blocks. Block s runs the seed-s invocations in the order final_batch_plan.block_order gives; the
order is written to the attempt's block.json before the first invocation starts. Before each block
the quiet-machine conditions of prereg LG1 are checked (--quiet-check a or b); the block waits
while they fail and block.json records the wait. The readahead check runs before block 1 and
after block 10.

Layout, append-only, under --batch-dir (default results/final-<sha12>):
  batch.json                               commit, binaries, databases, plan hash, order seed
  log.tsv                                  one line per event
  readahead/{start,end}.jsonl
  finalize.json                            what finalize --write-manifest wrote
  blocks/seedNN/attempt-K/block.json       state: running, done, failed, interrupted or void
  blocks/seedNN/attempt-K/<invocation outdir>, logs/
Resume: rerun the same command. A block with a done attempt is skipped; any other block starts a
new attempt directory (a `running` attempt left by a killed batch is marked interrupted), so no
runner ever writes into a directory an earlier attempt wrote.

`finalize` needs every block done at --commit, the output directory of every invocation in its
block's done attempt (for R1 at least one run directory), and the worktree as the blocks had it:
HEAD, the hotset list, the databases, and no tracked file changed but the ones this batch's
finalize staged or wrote. Those are the R1 run logs of the completed attempts, and the files
--write-manifest wrote, whose sha256 it keeps in the batch directory's finalize.json. It links the completed
attempts under view/ in the layout the generators read, and prints the results-manifest entries,
each with the batch's commit as build_sha; --write-manifest adds them to results/manifest.json
under final_* names. Pointing the generators' names (`batch`, `r1`, ...) at them is a separate,
deliberate edit (tools/repoint_manifest.py, on its own branch).
finalize also stages the R1 run logs of the completed attempts with `git add -f`:
scripts/r1_paper_macros.py reads them and *.log is gitignored. It stages exactly those
r1/R1a/<run>/attempt-N/run-*.log files, nothing else that is ignored, and commits nothing.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import signal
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


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def git(*args, root=None):
    return subprocess.run(["git", "-C", str(root or ROOT), *args], capture_output=True, text=True, check=True).stdout.strip()


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Refused(Exception):
    pass


def check_worktree(commit, root=ROOT):
    """The batch runs only in a linked worktree whose detached HEAD is `commit`, tracked files clean."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise Refused(f"--commit must be a full 40-hex sha, got {commit!r}")
    if git("rev-parse", "--path-format=absolute", "--git-dir", root=root) == git("rev-parse", "--path-format=absolute", "--git-common-dir", root=root):
        raise Refused(f"{root} is the main checkout; the final batch runs in a dedicated worktree (git worktree add --detach <dir> {commit})")
    if subprocess.run(["git", "-C", str(root), "symbolic-ref", "-q", "HEAD"], capture_output=True).returncode == 0:
        raise Refused("HEAD is on a branch; the dedicated worktree must have a detached HEAD so a commit elsewhere cannot move it")
    if git("rev-parse", "HEAD", root=root) != commit:
        raise Refused(f"HEAD is {git('rev-parse', 'HEAD', root=root)}, not --commit {commit}")
    if git("status", "--porcelain", "--untracked-files=no", root=root):
        raise Refused("tracked files have uncommitted changes; the commit must describe the code")
    hidden = hidden_tracked(root)
    if hidden:
        raise Refused(f"{HIDDEN}: {', '.join(hidden[:5])}{' ...' if len(hidden) > 5 else ''}")


def frozen_hotsets(plan):
    try:
        return H.check_inputs(plan, ROOT)
    except H.HotsetError as e:
        raise Refused(f"frozen hotsets: {e}") from None


FINALIZE_WRITES = ("results/manifest.json", "results/RESULT_PROVENANCE.md")     # with --write-manifest
FINALIZE_RECORD = "finalize.json"       # in the batch directory: {path: sha256} of the files its finalize --write-manifest wrote


def changed_tracked(root=None, finalize_of=None):
    """`git status` lines of the tracked files that differ from HEAD. With finalize_of, a Batch,
    two kinds of line are left out, by what its finalize does and not by what a path looks like:
    the R1 run logs finalize stages, staged and unchanged since, and a file an earlier
    finalize --write-manifest wrote that still has the bytes it wrote (FINALIZE_RECORD)."""
    root = root or ROOT
    lines = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],       # git() strips the first line's status
                           capture_output=True, text=True, check=True).stdout.splitlines()
    if finalize_of is None:
        return lines
    staged = {p.relative_to(root.resolve()).as_posix() for p in r1_run_logs(finalize_of)}
    wrote = finalize_of.wrote()
    return [l for l in lines if not (l[:2] == "A " and l[3:] in staged) and not (l[:2] == " M" and wrote.get(l[3:]) == sha256(root / l[3:]))]


HIDDEN = "git does not compare these tracked files with the commit (assume-unchanged or skip-worktree)"


def hidden_tracked(root=None):
    """Tracked files whose index entry carries assume-unchanged or skip-worktree. `git status`
    reports no change to them whatever their bytes, so one of them makes changed_tracked blind."""
    lines = subprocess.run(["git", "-C", str(root or ROOT), "ls-files", "-v"], capture_output=True, text=True, check=True).stdout.splitlines()
    return [l[2:] for l in lines if l[:1] != "H"]


def worktree_state(root=None, finalize_of=None):
    """The commit's side of what every block must run on: HEAD, the hotset list, the tracked files."""
    root = root or ROOT
    return {"head": git("rev-parse", "HEAD", root=root), "hotsets_sha256": sha256(root / H.LIST) if (root / H.LIST).is_file() else None,
            "changed_tracked": changed_tracked(root, finalize_of), "hidden_tracked": hidden_tracked(root)}


def database_stat(root=None):
    """{database: [st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns]} of the databases the plan
    reads. A block compares these and never reads a database: the bytes would be in the page cache
    when its first timed run starts."""
    root, out = root or ROOT, {}
    for db in P.databases(P.build(root=root)):
        if not (root / db).is_file():
            raise Refused(f"{db} is missing; the plan's runs read it")
        st = os.stat(root / db)
        out[db] = [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]
    return out


def check_databases(meta, root=None):
    """Hash every database the plan reads and compare it with batch.json. The stat of each, the
    same before and after it was hashed, is what the blocks that follow compare. Called where
    nothing is timed: when `run` starts or resumes, under the lock, and in finalize."""
    root = root or ROOT
    if "databases" not in meta:
        raise Refused("batch.json records no database sha256; it was made before the databases were pinned")
    before = database_stat(root)
    bad = [f"{db} sha256 {sha256(root / db)} != {want}" for db, want in meta["databases"].items() if sha256(root / db) != want]
    if bad:
        raise Refused("a database differs from batch.json: " + "; ".join(bad))
    if database_stat(root) != before:
        raise Refused("a database changed while it was hashed")
    return before


def build_state(root=None):
    """What every block must run on: the worktree, the harness binaries and the databases."""
    root, binaries = root or ROOT, {}
    for b in P.HARNESS_BINARIES:
        if not (root / b).is_file():
            raise Refused(f"{b} is missing; build it at the batch commit first")
        binaries[b] = sha256(root / b)
    return {**worktree_state(root), "binaries": binaries, "databases": database_stat(root)}


def worktree_mismatch(batch, state):
    out = []
    if state["head"] != batch["commit"]:
        out.append(f"HEAD {state['head']} != {batch['commit']}")
    if state.get("hotsets_sha256") != batch["hotsets_sha256"]:
        out.append(f"{H.LIST} sha256 {state.get('hotsets_sha256')} != {batch['hotsets_sha256']}")
    changed = state.get("changed_tracked", ["not recorded"])
    if changed:
        out.append(f"tracked files changed: {', '.join(l.strip() for l in changed[:5])}{' ...' if len(changed) > 5 else ''}")
    hidden = state.get("hidden_tracked", ["not recorded"])
    if hidden:
        out.append(f"{HIDDEN}: {', '.join(hidden[:5])}{' ...' if len(hidden) > 5 else ''}")
    return out


def build_mismatch(batch, state):
    """batch: batch.json, and under database_stat the stat check_databases took of the databases."""
    out = worktree_mismatch(batch, state) + [f"{b} sha256 {state['binaries'].get(b)} != {h}" for b, h in batch["binaries"].items()
                                             if state["binaries"].get(b) != h]
    for db, want in batch["database_stat"].items():
        have = state.get("databases", {}).get(db)
        if have != want:
            out.append(f"{db} changed: (dev, ino, size, mtime_ns, ctime_ns) {have} != {want}")
    return out


# ------------------------------------------------------------------------------ batch state
class Batch:
    def __init__(self, d):
        self.dir = Path(d).resolve()
        if (ROOT / "results").resolve() not in self.dir.parents:
            raise Refused(f"the batch directory {self.dir} must be under {ROOT / 'results'}")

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

    def create_or_check(self, commit, plan, quiet):
        """batch.json is written once. A rerun must match it: same commit, same plan."""
        want = {"commit": commit, "plan_hash": P.plan_hash(plan), "order_seed": P.ORDER_SEED, "scope": P.PI._asdict(),
                "hotsets_sha256": sha256(ROOT / H.LIST)}
        if (self.dir / "batch.json").exists():
            have = self.meta()
            diff = [k for k, v in want.items() if have.get(k) != v]
            if diff:
                raise Refused(f"{self.dir}/batch.json was created with another {', '.join(diff)}; one batch is one commit and one plan")
            return have
        meta = dict(want, binaries=build_state()["binaries"], databases={db: sha256(ROOT / db) for db in P.databases(plan)},
                    created_utc=now(), quiet_check=quiet, lock=os.environ.get("BENCH_LOCK_FILE", ""), argv=sys.argv)
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "batch.json").write_text(json.dumps(meta, indent=1) + "\n")
        self.log("created", commit)
        return meta

    def attempts(self, seed):
        d = self.dir / "blocks" / f"seed{seed:02d}"
        return sorted((p for p in d.glob("attempt-*") if (p / "block.json").exists()), key=lambda p: int(p.name.split("-")[1]))

    def done_attempt(self, seed):
        done = [p for p in self.attempts(seed) if json.loads((p / "block.json").read_text())["state"] == "done"]
        return done[-1] if done else None

    def new_attempt(self, seed):
        """Mark a `running` attempt a killed batch left as interrupted, then make the next one."""
        prior = self.attempts(seed)
        for p in prior:
            rec = json.loads((p / "block.json").read_text())
            if rec["state"] == "running":
                write_json(p / "block.json", dict(rec, state="interrupted", marked_utc=now()))
                self.log("interrupted", f"seed{seed:02d}", p.name)
        a = self.dir / "blocks" / f"seed{seed:02d}" / f"attempt-{(int(prior[-1].name.split('-')[1]) + 1) if prior else 1}"
        (a / "logs").mkdir(parents=True)
        return a


def write_json(path, obj):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1) + "\n")
    os.replace(tmp, path)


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
    rec = {"seed": seed, "attempt": a.name, "state": "running", "order_seed": P.ORDER_SEED,
           "order": [i.id for i in order], "invocations": {}}
    start = build_state()
    bad = build_mismatch(meta, start)
    try:
        hotsets = frozen_hotsets(plan)
    except Refused as e:
        bad.append(str(e))
    if bad:
        write_json(a / "block.json", dict(rec, state="void", void_reason="start: " + "; ".join(bad), start={"utc": now(), **start}))
        batch.log("void", f"seed{seed:02d}", a.name, "start: " + "; ".join(bad))
        return "void"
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
    end = build_state()
    bad = build_mismatch(meta, end)
    rec["end"] = {"utc": now(), **end}
    if bad:
        state, rec["void_reason"] = "void", "end: " + "; ".join(bad)
    write_json(a / "block.json", dict(rec, state=state))
    batch.log(state, f"seed{seed:02d}", a.name, rec.get("void_reason", ""))
    return state


def run_readahead(batch, meta, plan, when):
    inv = next(i for i in plan if i.block == when)
    out = batch.dir / inv.outdir
    if out.exists() and out.read_text().strip():
        return
    bad = build_mismatch(meta, build_state())
    if bad:
        raise Refused("readahead check: " + "; ".join(bad))
    rc = launch(inv, out, batch.dir / "readahead")
    batch.log("readahead", when, f"rc={rc}")
    if rc != 0:
        raise Refused(f"the readahead check ({when}) failed; see {batch.dir}/readahead/")


def cmd_run(a):
    caller = E.refused(os.environ)
    if caller:
        raise Refused("unset " + ", ".join(caller) + ": a runner would inherit " + ("it" if len(caller) == 1 else "them") + ". "
                      + "; ".join(f"{k}: {E.VARS[k][1]}" for k in caller) + " (tools/final_batch_env.py)")
    plan = P.build()
    frozen_hotsets(plan)                    # before the lock: a batch that cannot start does not queue
    if not holds_bench_lock():
        if os.environ.get("FINAL_BATCH_LOCKED"):
            sys.exit("final_batch.py: scripts/bench_lock.sh ran but this process does not hold the lock")
        env = dict(os.environ, FINAL_BATCH_LOCKED="1", BENCH_LOCK_WAIT=os.environ.get("BENCH_LOCK_WAIT", str(7 * 86400)))
        os.execve(str(ROOT / "scripts/bench_lock.sh"), [str(ROOT / "scripts/bench_lock.sh"), sys.executable, *sys.argv], env)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    check_worktree(a.commit)
    batch = Batch(a.batch_dir or ROOT / "results" / f"final-{a.commit[:12]}")
    meta = batch.create_or_check(a.commit, plan, a.quiet_check)
    meta = dict(meta, database_stat=check_databases(meta))
    batch.log("databases", "sha256 as batch.json", json.dumps(meta["database_stat"], sort_keys=True))
    bad = build_mismatch(meta, build_state())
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
    """The R1 run logs of the completed attempts, the only ignored files finalize stages."""
    return sorted(p for seed in P.SEEDS for p in (batch.done_attempt(seed) / "r1" / "R1a").glob("*/attempt-*/run-*.log"))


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
    batch = Batch(a.batch_dir or ROOT / "results" / f"final-{a.commit[:12]}")
    meta, plan = batch.meta(), P.build()
    if meta["commit"] != a.commit or meta["plan_hash"] != P.plan_hash(plan):
        raise Refused("batch.json was made at another commit or plan")
    links = view_links(batch, plan)
    for when in ("start", "end"):
        if not (batch.dir / "readahead" / f"{when}.jsonl").exists():
            raise Refused(f"the readahead check ({when}) has not run")
    for seed in P.SEEDS:
        rec = json.loads((batch.done_attempt(seed) / "block.json").read_text())
        at_start = dict(meta, database_stat=rec["start"].get("databases") or dict.fromkeys(meta.get("databases", ()), "not recorded"))
        for when in ("start", "end"):
            bad = build_mismatch(at_start, rec[when])
            if bad:
                raise Refused(f"seed{seed:02d} {rec['attempt']} is marked done but its {when} build differs: {'; '.join(bad)}")
    bad = worktree_mismatch(meta, worktree_state(finalize_of=batch))
    if bad:
        raise Refused("the worktree is not the one the blocks ran on: " + "; ".join(bad))
    check_databases(meta)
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
        subprocess.run(["git", "-C", str(ROOT), "add", "-f", "--", *logs[i:i + 500]], check=True)
    print(f"final_batch: staged {len(logs)} R1 run logs (git add -f); nothing is committed", file=sys.stderr)
    entries = manifest_entries(batch, meta, links)
    print(json.dumps(entries, indent=2))
    if a.write_manifest:
        path = ROOT / "results/manifest.json"
        manifest = json.loads(path.read_text())
        clash = [n for n, e in entries.items() if n in manifest and manifest[n] != e]
        if clash:
            raise Refused(f"results/manifest.json already has other entries named {clash}")
        path.write_text(json.dumps({**manifest, **entries}, indent=2) + "\n")
        subprocess.run([sys.executable, str(ROOT / "tools/gen_provenance.py")], check=True)
        write_json(batch.dir / FINALIZE_RECORD, {f: sha256(ROOT / f) for f in FINALIZE_WRITES if (ROOT / f).is_file()})
    return 0


def cmd_status(a):
    dirs = [Path(a.batch_dir)] if a.batch_dir else sorted((ROOT / "results").glob("final-*"))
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
    a = ap.parse_args(argv)
    try:
        return {"run": cmd_run, "finalize": cmd_finalize, "status": cmd_status}[a.cmd](a)
    except Refused as e:
        sys.exit(f"final_batch.py: {e}")


if __name__ == "__main__":
    sys.exit(main())
