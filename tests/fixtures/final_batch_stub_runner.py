#!/usr/bin/env python3
"""Stands in for every runner in tests/test_final_batch_entry.py. It measures nothing.

It exits 97 unless it holds the inherited bench lock, and 96 if its output directory already holds
a stub's output. A planning call (--dry-run, `plan`, R1_DRY_RUN) writes nothing. STUB_CONTROL names
a JSON file {substring of the output path: action}; actions: fail (exit 1), gatefail (a planning
call exits 1), kill (SIGKILL the entry script), mutate (change a harness binary), commit (move HEAD).
"""
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(sys.argv[0]).resolve()
while not (ROOT / "scripts/bench_lock_held.py").exists():
    ROOT = ROOT.parent
sys.path.insert(0, str(ROOT / "scripts"))
from bench_lock_held import holds_bench_lock  # noqa: E402

argv = sys.argv[1:]
out = next((argv[i + 1] for i, a in enumerate(argv[:-1]) if a in ("--outdir", "--out")), None) \
    or os.environ.get("R1_OUT") or os.environ.get("NATIVE_H2H_OUT") or ""
control = json.loads(Path(os.environ["STUB_CONTROL"]).read_text()) if os.environ.get("STUB_CONTROL") else {}
planning = "--dry-run" in argv or argv[:1] == ["plan"] or os.environ.get("R1_DRY_RUN") == "1"
me = f"{Path(sys.argv[0]).name} {' '.join(argv)} {out}"
action = next((v for k, v in control.items() if k in me), None)
if planning:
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
if action == "commit":
    subprocess.run(["git", "-C", str(ROOT), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "moved"], check=True)
fd9, lock = os.fstat(9), os.stat(os.environ["BENCH_LOCK_FILE"])
held = subprocess.run([str(ROOT / "scripts/bench_lock.sh"), "--status"], capture_output=True, text=True).stdout.strip()
record = {"script": Path(sys.argv[0]).name, "argv": argv, "cwd": os.getcwd(),
          "fd9_is_lock_file": (fd9.st_dev, fd9.st_ino) == (lock.st_dev, lock.st_ino), "lock_status": held,
          "env": {k: v for k, v in os.environ.items() if k.startswith(("R1_", "NATIVE_H2H_", "SEEDS"))}}
if "--out" in argv:
    with open(out, "a") as f:
        f.write(json.dumps(record) + "\n")
    sys.exit(0)
out = Path(out)
if (out / "stub.json").exists() or ("NATIVE_H2H_OUT" in os.environ and out.exists()):
    sys.exit(96)         # the head-to-head scripts refuse an output directory that exists
out.mkdir(parents=True, exist_ok=True)
(out / "stub.json").write_text(json.dumps(record))
if "R1_OUT" in os.environ:
    for w in "ABC":
        (out / "R1a" / f"B-{w}-s{os.environ['R1_SEEDS']}-N1000-r1").mkdir(parents=True)
