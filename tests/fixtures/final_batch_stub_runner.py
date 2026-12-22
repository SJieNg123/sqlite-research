#!/usr/bin/env python3
"""Stands in for every runner in tests/test_final_batch_entry.py. It measures nothing.

It exits 97 unless it holds the inherited bench lock, and 96 if its output directory already holds
a stub's output. It refuses what the runners refuse (exit 95, the reason on stderr): an
EXPERIMENT_ROOT in its environment, `run` without --cpu 10, and for the head-to-head scripts a
NATIVE_H2H_OUT whose parent is missing or a SEEDS that is not plain decimals.
A planning call (--dry-run, `plan`, R1_DRY_RUN) writes nothing. STUB_CONTROL names
a JSON file {substring of the output path: action}; actions: fail (exit 1), gatefail (a planning
call exits 1), kill (SIGKILL the entry script), mutate (change a harness binary), commit (move HEAD),
wronghotset, nohotset, extrahotset (see below).
A runner that reads hotsets (run_experiment.py run and aging, the head-to-head scripts, run_r3.py)
does what the real ones do with FROZEN_HOTSETS set: it copies every frozen hotset of its invocation
into its output directory with scripts/frozen_hotsets.py, which stops it (a message, exit 1) on a
file the list or the store lacks; a planning call reads them without writing (run_r3.py plan reads
none). It refuses (95) to run without FROZEN_HOTSETS, and any other runner refuses to run with it.
wronghotset changes one installed file, nohotset removes one, extrahotset adds hotset_extra.csv
beside the first. edit:<tracked file> appends a line to that file of the worktree and leaves it;
hide:<tracked file> does the same after marking the file assume-unchanged;
relist rewrites the hotset list so that two hotsets of the next block trade their store files.
rewrite:<file> writes other bytes into that file of the worktree and then its own bytes again;
drop:<file> makes that file in the worktree; link:<file> gives it a second name outside the
worktree; chmod:<file> changes its mode and so its ctime; shim:<directory> puts a python3 there
that starts this interpreter.
The record's env holds the FROZEN_HOTSETS values the runner was given and what is left of them
in os.environ, which is what a harness it started would inherit.
run_r1.sh leaves three run directories, each with a run log, another log and a trace.
"""
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(sys.argv[0]).resolve()
while not (ROOT / "scripts/bench_lock_held.py").exists():
    ROOT = ROOT.parent
sys.path.insert(0, str(ROOT / "scripts"))
import frozen_hotsets  # noqa: E402
from bench_lock_held import holds_bench_lock  # noqa: E402

argv = sys.argv[1:]
out = next((argv[i + 1] for i, a in enumerate(argv[:-1]) if a in ("--outdir", "--out")), None) \
    or os.environ.get("R1_OUT") or os.environ.get("NATIVE_H2H_OUT") or ""
control = json.loads(Path(os.environ["STUB_CONTROL"]).read_text()) if os.environ.get("STUB_CONTROL") else {}
planning = "--dry-run" in argv or argv[:1] == ["plan"] or os.environ.get("R1_DRY_RUN") == "1"
script = Path(sys.argv[0]).name
me = f"{script} {' '.join(argv)} {out}"
action = next((v for k, v in control.items() if k in me), None)
head_to_head = script.startswith("native_headtohead")
refusal = None
if "EXPERIMENT_ROOT" in os.environ:
    refusal = "EXPERIMENT_ROOT is set"
elif script == "run_experiment.py" and argv[:1] == ["run"] and ("--cpu" not in argv[:-1] or argv[argv.index("--cpu") + 1] != "10"):
    refusal = "run without --cpu 10 (the default, 2, is outside the bench lock's CPUs)"
elif head_to_head and not (out and Path(out).parent.is_dir()):
    refusal = f"the parent of NATIVE_H2H_OUT={out} does not exist"
elif head_to_head and not all(re.fullmatch(r"[1-9][0-9]*", s) for s in os.environ.get("SEEDS", "x").split()):
    refusal = f"SEEDS={os.environ.get('SEEDS')!r} is not plain decimals"
r3_plan = script == "run_r3.py" and planning
reads_hotsets = head_to_head or script == "run_r3.py" or (script == "run_experiment.py" and argv[:1] in (["run"], ["aging"]))
if not refusal and reads_hotsets != frozen_hotsets.active():
    refusal = f"{frozen_hotsets.ENV_ID} is {'not set' if reads_hotsets else 'set'}"
if not refusal and reads_hotsets and not r3_plan and frozen_hotsets.out() != out:
    refusal = f"{frozen_hotsets.ENV_OUT} is not the output directory {out}"
mine = sorted(json.loads((ROOT / frozen_hotsets.LIST).read_text())["delivered"].get(frozen_hotsets.invocation(), {})) if reads_hotsets and not r3_plan else []
if refusal:
    print(f"stub runner {me}: {refusal}", file=sys.stderr)
    sys.exit(95)
if planning:
    for f in mine:
        frozen_hotsets.count(Path(out) / f)
    sys.exit(1 if action == "gatefail" else 0)
if not holds_bench_lock():
    sys.exit(97)
if action == "fail":
    sys.exit(1)
if action == "kill":
    os.kill(os.getppid(), signal.SIGKILL)
    sys.exit(0)
if action == "mutate":
    with open(ROOT / "pipeline/engine/benchmark_harness/benchmark_harness", "a") as f:
        f.write("changed\n")
if action and action.startswith("edit:"):
    with open(ROOT / action[5:], "a") as f:
        f.write("999999,4095995904\n")
if action and action.startswith("hide:"):
    subprocess.run(["git", "-C", str(ROOT), "update-index", "--assume-unchanged", action[5:]], check=True)
    with open(ROOT / action[5:], "a") as f:
        f.write("# edit\n")
if action and action.startswith("rewrite:"):
    same = (ROOT / action[8:]).read_bytes()
    (ROOT / action[8:]).write_bytes(b"another build\n")
    (ROOT / action[8:]).write_bytes(same)
if action and action.startswith("drop:"):
    (ROOT / action[5:]).write_text("import sys\n")
if action and action.startswith("link:"):
    os.link(ROOT / action[5:], Path(os.environ["STUB_CONTROL"]).with_name("second-name.db"))
if action and action.startswith("chmod:"):
    os.chmod(ROOT / action[6:], 0o640)
if action and action.startswith("shim:"):
    Path(action[5:], "python3").write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')
    Path(action[5:], "python3").chmod(0o755)
if action == "relist":
    lst = json.loads((ROOT / frozen_hotsets.LIST).read_text())
    b, shuf, srt = lst["delivered"]["s02/B"], "work/hotset_A_orig_lp_shuf.csv", "work/hotset_A_orig_lp_sorted.csv"
    b[shuf], b[srt] = b[srt], b[shuf]
    (ROOT / frozen_hotsets.LIST).write_text(json.dumps(lst))
if action == "commit":
    subprocess.run(["git", "-C", str(ROOT), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "moved"], check=True)
fd9, lock = os.fstat(9), os.stat(os.environ["BENCH_LOCK_FILE"])
held = subprocess.run([str(ROOT / "scripts/bench_lock.sh"), "--status"], capture_output=True, text=True).stdout.split("\n", 1)[0]
record = {"script": script, "argv": argv, "cwd": os.getcwd(),
          "fd9_is_lock_file": (fd9.st_dev, fd9.st_ino) == (lock.st_dev, lock.st_ino), "lock_status": held,
          "env": {k: v for k, v in os.environ.items() if k.startswith(("R1_", "NATIVE_H2H_", "SEEDS", "FROZEN_HOTSETS"))},
          "frozen": [frozen_hotsets.invocation(), frozen_hotsets.out()]}
if "--out" in argv:
    with open(out, "a") as f:
        f.write(json.dumps(record) + "\n")
    sys.exit(0)
out = Path(out)
if (out / "stub.json").exists() or ("NATIVE_H2H_OUT" in os.environ and out.exists()):
    sys.exit(96)         # the head-to-head scripts refuse an output directory that exists
out.mkdir(parents=True, exist_ok=True)
(out / "stub.json").write_text(json.dumps(record))
for f in mine:
    (out / f).parent.mkdir(parents=True, exist_ok=True)
    frozen_hotsets.install(out / f)
if action == "wronghotset":
    (out / mine[0]).write_text("built by the run\n")
if action == "nohotset":
    (out / mine[0]).unlink()
if action == "extrahotset":
    (out / mine[0]).with_name("hotset_extra.csv").write_text("x\n")
if "R1_OUT" in os.environ:           # a run directory as scripts/run_r1.sh leaves it, all of it gitignored
    for w in "ABC":
        a = out / "R1a" / f"B-{w}-s{os.environ['R1_SEEDS']}-N1000-r1" / "attempt-1"
        a.mkdir(parents=True)
        for name in ("run-20261222T000000Z.log", "guard.log", "ops.csv.gz"):
            (a / name).write_text("stub\n")
