"""The repository files the final batch, the paper's generators and the prediction path read.

Each reader runs under `strace -f -y -e trace=open,openat,openat2,creat`, which prints the resolved
path of every file it opens, also for an open relative to a directory descriptor and for one
that strace reports in two halves because another process's call came between. Nothing is measured, no cache is dropped and no lock is taken.

  batch       every invocation of tools/final_batch_plan.py. run_experiment.py, aging and the
              head-to-head runs are made by their own command builders on the frozen hotsets with a
              recorder in place of the harness (tests/fixtures/record_runs.py): the files the runner
              opens, plus the files its harness and warmer commands name. run_r3.py is its `plan`
              call plus its workloads, the database and its frozen page lists; run_r1.sh is its
              dry run plus the workloads and the database its plan names; check_readahead.py is
              not traced (it drops caches) and reads the database its command names. The entry
              script itself is its frozen-hotset check (tools/final_batch_hotsets.py check).
  generators  tools/regenerate_paper.sh in tools/final_batch_coverage.py's sandbox
  prediction  model/heldout.py, by audit/heldout-open-audit.py

A file counts as read when it was there before the reader ran and its first open is read-only,
or is an open for writing that left it as it was (same size and mtime: Python's sqlite3 opens a
database it only reads with O_RDWR|O_CREAT). A file the reader made or changed is not an input.
Code (*.py, *.sh, *.pyc, *.c, *.h), .git and files outside the repository are left out. The
harness binaries are listed as built files: the batch builds them at its commit.

A reader that fails is an error: its trace would be short. run_r1.sh's dry run stops on a tracked
file with uncommitted changes and on a missing harness binary, so the audit runs in a clean
checkout that has the binaries of final_batch_plan.HARNESS_BINARIES.

Usage, from the repository root, with scripts/bench_lock.sh --status free:
    python3 audit/final_batch_inputs.py <out.tsv> [--data-root DIR] [--readers batch,generators,prediction]
"""
import argparse
import collections
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "tools"), str(REPO / "scripts")]
import final_batch_coverage as C  # noqa: E402
import final_batch_hotsets as H  # noqa: E402
import final_batch_plan as P  # noqa: E402

CODE = (".py", ".pyc", ".sh", ".c", ".h")
TRACE = "trace=open,openat,openat2,creat"
# One finished call: pid, the syscall, its arguments, and the path strace -y resolved the new
# descriptor to. That path is right whatever the call named the file by: an absolute path, one
# relative to the working directory, or one relative to a directory descriptor.
CALL = re.compile(r"^(\d+)\s+(open|openat|openat2|creat)\((.*)\)\s+= \d+<(.*)>$")
UNFINISHED = re.compile(r"^(\d+)\s+((?:open|openat|openat2|creat)\(.*) <unfinished \.\.\.>$")
RESUMED = re.compile(r"^(\d+)\s+<\.\.\. (?:open|openat|openat2|creat) resumed>(.*)$")
QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"(?:\.\.\.)?')


def parse_trace(trace):
    """[(resolved path, read only?)] of the opens that succeeded, in the order they finished.
    With -f, strace splits a call another process interrupts into `<unfinished ...>` and
    `<... resumed>`; the two halves are joined per pid before the call is read."""
    out, pending = [], {}
    for line in trace.splitlines():
        m = UNFINISHED.match(line)
        if m:
            pending[m.group(1)] = m.group(2)
            continue
        m = RESUMED.match(line)
        if m:
            if m.group(1) not in pending:
                sys.exit(f"strace: a resumed open without its first half: {line}")
            line = f"{m.group(1)} {pending.pop(m.group(1))}{m.group(2)}"
        m = CALL.match(line)
        if m:
            flags = QUOTED.sub("", m.group(3), count=1)
            out.append((m.group(4), m.group(2) != "creat" and not re.search(r"O_WRONLY|O_RDWR|O_CREAT", flags)))
    return out


CPUS = "0-7,16-23"


def snapshot(roots):
    """{resolved path: (size, mtime_ns)} of every file under the directories, .git left out."""
    out = {}
    for root in roots:
        for d, dirs, files in os.walk(os.path.realpath(root)):
            dirs[:] = [n for n in dirs if n != ".git"]
            for n in files:
                path = os.path.join(d, n)
                try:
                    st = os.stat(path)
                except OSError:                     # a link to nothing
                    continue
                out[os.path.realpath(path) if os.path.islink(path) else path] = (st.st_size, st.st_mtime_ns)
    return out


def untouched(path, before):
    """Whether the file was there before the reader ran and is as it was."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    return before.get(path) == (st.st_size, st.st_mtime_ns)


def traced(argv, cwd, env, roots=()):
    """[(resolved path, read?)] in order, for every file the command and its children opened. An
    open is a read when it is read-only, or when the file is under `roots`, was there before the
    command ran and is as it was after it. A command that fails stops the audit."""
    before = snapshot(roots)
    with tempfile.TemporaryDirectory() as t:
        log = Path(t) / "trace"
        r = subprocess.run(["taskset", "-c", CPUS, "strace", "-f", "-y", "-e", TRACE, "-o", str(log), *argv],
                           cwd=cwd, env=env, capture_output=True, text=True)
        if r.returncode != 0:
            sys.exit(f"{' '.join(map(str, argv))} failed ({r.returncode}), so its trace is short:\n{(r.stderr or r.stdout)[-2000:]}")
        return [(path, ro or untouched(path, before)) for path, ro in parse_trace(log.read_text(errors="replace"))], r


def inputs(opens, roots):
    """Paths relative to the repository whose first open is a read (traced). roots: [(directory,
    the repository directory it stands for)], first match wins."""
    first = {}
    for path, ro in opens:
        first.setdefault(path, ro)
    out = set()
    for path, ro in first.items():
        for root, _ in roots:
            if ro and path.startswith(str(root) + os.sep):
                out.add(os.path.relpath(path, root))
                break
    return {p for p in out if not p.endswith(CODE) and not p.startswith(".git/") and "/.git/" not in p and "__pycache__" not in p}


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if k not in ("EXPERIMENT_ROOT", H.F.ENV_ID, H.F.ENV_OUT)}
    return dict(env, PYTHONDONTWRITEBYTECODE="1", **extra)


def named_files(runs):
    """Repository files the recorded harness commands and delivery scripts name."""
    out = set()
    for _tag, argv, script, _env in runs:
        for word in list(argv) + re.findall(r"[^\s'\"]+", script or ""):
            if word.startswith(str(REPO) + os.sep):         # kept if this checkout or the main one has the file
                out.add(os.path.relpath(os.path.realpath(word), REPO))
    return out


def batch(data):
    """{path: {reader label}} of the batch's invocations."""
    read = collections.defaultdict(set)
    record = REPO / "tests/fixtures/record_runs.py"
    plan = P.build()
    cfg, lst = P.r3_config(), H.load()
    for inv in plan:
        label = {"run_experiment": "run_experiment.py", "ycsb": "head-to-head", "aging": "aging", "run_r3": "run_r3.py",
                 "run_r1": "run_r1.sh", "check_readahead": "check_readahead.py"}[inv.runner]
        files = set()
        with tempfile.TemporaryDirectory(dir=REPO / "results") as t:
            out = Path(t) / "out"
            roots = [(REPO, REPO)]
            env = clean_env(**{H.F.ENV_ID: inv.id, H.F.ENV_OUT: str(out)}) if H.frozen(inv) else clean_env()
            if inv.runner in ("run_experiment", "aging"):
                kind = "run" if inv.runner == "run_experiment" else "aging"
                opens, r = traced([sys.executable, str(record), str(REPO), kind, str(out), "--", *(a.replace("{out}", str(out)) for a in inv.argv[2:])], REPO, env, [REPO])
                files |= inputs(opens, roots) | named_files(json.loads(r.stdout)["runs"])
            elif inv.runner == "ycsb":
                w, n, reps = inv.cells[0].workload, inv.block, str(P.YCSB_REPS)
                trace = ["--trace", f"{w}=workloads_refined/traces/seeds/workload_{w}_{n}.txt"]
                common = ["--cpu", str(P.CPU), "--workload", w, "--db", "orig"]
                for opts, argv in ((trace, ["run", *common, "--strategy", ",".join(P.YCSB_OURS), "--pread-reps", reps, "--async-reps", reps, "--outdir", f"{out}/seed{n}/main"]),
                                   (trace, ["run", *common, "--no-baseline", "--strategy", ",".join(P.STRATS_LP), "--pread-reps", reps, "--async-reps", "0", "--outdir", f"{out}/seed{n}/lp"]),
                                   ([], ["run", "--seed", str(n), *common, "--no-baseline", "--strategy", ",".join(P.YCSB_LEARNED), "--pread-reps", reps, "--async-reps", reps,
                                         "--outdir", f"{out}/seed{n}/learned"])):
                    opens, r = traced([sys.executable, str(record), str(REPO), "ycsb", str(out), *opts, "--", *argv], REPO, env, [REPO])
                    files |= inputs(opens, roots) | named_files(json.loads(r.stdout)["runs"])
            elif inv.runner == "run_r3":       # on the frozen hotsets it copies its page lists from the store
                opens, _ = traced([a.replace("{out}", str(out)) for a in inv.dry_argv], REPO, env, [REPO])
                files |= inputs(opens, roots) | {f for f in P.r3_inputs(inv.block, cfg) if "/work/hotset_" not in f} | {H.LIST}
                files |= {H.F.store_path(d, "").as_posix() for d in lst["delivered"][inv.id].values()}
            elif inv.runner == "run_r1":
                opens, r = traced(list(inv.argv), REPO, dict(env, **{k: v.replace("{out}", str(out)) for k, v in inv.env + inv.dry_argv}), [REPO])
                files |= inputs(opens, roots) | {w for w in re.findall(r"workloads/workload_\w+\.txt", r.stdout)}
                files |= {f"workloads/workload_{c.workload.lower()}_{inv.block}.txt" for c in inv.cells} | {"pipeline/preparation/layout_rewriter/runs/test.db"}
            else:
                script, db = inv.argv[1:3]
                if script != "scripts/check_readahead.py" or not (REPO / db).is_file() and not (Path(data) / db).is_file():
                    sys.exit(f"{inv.id}: {' '.join(inv.argv)} does not name a database as its first argument")
                files.add(db)
        files = {f for f in files if not f.startswith("results/tmp") and ((REPO / f).is_file() or (Path(data) / f).is_file())}
        for f in files:
            read[f].add(f"batch: {label}")
    opens, _ = traced([sys.executable, str(REPO / "tools/final_batch_hotsets.py"), "check"], REPO, clean_env(), [REPO])
    for f in inputs(opens, [(REPO, REPO)]) | set(H.load()["prediction_path"]):
        read[f].add("batch: entry script's frozen-hotset check")
    for b in P.HARNESS_BINARIES:
        read[b].add("batch: binary, built at the batch commit (not an input to commit)")
    return read


def generators(data):
    read = collections.defaultdict(set)
    with tempfile.TemporaryDirectory() as t:
        sb = C.make_sandbox(Path(t) / "sb", data=Path(data))
        before = {p.relative_to(sb).as_posix() for p in sb.rglob("*") if p.is_file()}
        opens, _ = traced(["bash", C.GENERATOR], sb, clean_env(SOURCE_DATE_EPOCH="0", MPLBACKEND="Agg"), [sb, REPO, data])
        roots = [(sb, REPO), (REPO, REPO), (Path(data), REPO)]
        for f in inputs(opens, roots):
            if f in before or (REPO / f).is_file() or (Path(data) / f).is_file():
                read[f].add("generators: tools/regenerate_paper.sh")
    return read


def prediction(data):
    read = collections.defaultdict(set)
    opens, _ = traced([sys.executable, "-I", str(REPO / "audit/heldout-open-audit.py")], REPO, clean_env(), [REPO])
    for f in inputs(opens, [(REPO, REPO)]):
        if (REPO / f).is_file() and not f.startswith("predictions/"):      # the audit compares its output with predictions/
            read[f].add("prediction path: model/heldout.py")
    return read


def group(path):
    parts = path.split("/")
    if path.startswith("results/"):
        return "/".join(parts[:2]) + ("/**/work (hotsets)" if "/work/" in path else "")
    if path.startswith(("strategies/", "pipeline/", "deployment/")):
        return "/".join(parts[:-1])
    return parts[0] if len(parts) == 1 else "/".join(parts[:2]) if parts[0] in ("paper", "workloads_refined", "hotsets") else parts[0]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out")
    ap.add_argument("--data-root", default=str(H.data_root()))
    ap.add_argument("--readers", default="batch,generators,prediction")
    a = ap.parse_args()
    if subprocess.run([str(REPO / "scripts/bench_lock.sh"), "--status"], capture_output=True, text=True).stdout.split("\n", 1)[0] != "free":
        sys.exit("the bench lock is held")
    read = collections.defaultdict(set)
    for name in a.readers.split(","):
        for f, who in {"batch": batch, "generators": generators, "prediction": prediction}[name](a.data_root).items():
            read[f] |= who
    tracked = set(subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True, text=True, check=True).stdout.split("\0"))
    tracked |= {"paper/" + f for f in subprocess.run(["git", "-C", str(REPO / "paper"), "ls-files", "-z"], capture_output=True, text=True, check=True).stdout.split("\0")}
    lfs = set(subprocess.run(["git", "-C", str(REPO), "lfs", "ls-files", "-n"], capture_output=True, text=True).stdout.splitlines())
    rows = []
    for f in sorted(read):
        here = (REPO / f).is_file()
        if Path(f).name == ".git" or not (here or (Path(a.data_root) / f).is_file()):
            continue
        size = (REPO / f if here else Path(a.data_root) / f).stat().st_size
        rows.append((group(f), f, size, "tracked" + (" (LFS)" if f in lfs else " (paper submodule)" if f.startswith("paper/") else "") if f in tracked else "untracked",
                     "this worktree" if here else "main checkout only", "; ".join(sorted(read[f]))))
    with open(a.out, "w") as o:
        o.write("# Files the final batch (on the frozen hotsets), the generators (tools/regenerate_paper.sh) and the prediction path\n"
                "# (model/heldout.py) read, by audit/final_batch_inputs.py. Code files are left out.\n")
        o.write("group\tpath\tbytes\tgit (final-batch)\ton disk\tread by\n")
        o.writelines("\t".join(map(str, r)) + "\n" for r in rows)
    summary = collections.defaultdict(lambda: [0, 0, 0, 0, set()])
    for g, _f, size, git, _disk, who in rows:
        s = summary[g]
        s[0] += 1
        s[1] += size
        s[2] += git.startswith("tracked")
        s[3] += git == "untracked"
        s[4] |= {w.split(":")[0] for w in who.split("; ")}
    print("group\tfiles\tbytes\ttracked\tuntracked\treaders")
    for g, (n, size, t, u, who) in sorted(summary.items()):
        print(f"{g}\t{n}\t{size}\t{t}\t{u}\t{', '.join(sorted(who))}")
    print(f"total\t{len(rows)}\t{sum(r[2] for r in rows)}\t{sum(r[3].startswith('tracked') for r in rows)}\t{sum(r[3] == 'untracked' for r in rows)}\t")


if __name__ == "__main__":
    main()
