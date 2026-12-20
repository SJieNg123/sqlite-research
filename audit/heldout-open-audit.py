"""open() audit of one full model/heldout.py run (prereg/R4-note-disclosure.md, point 1).

Records every file the run opens inside the repository (sys.addaudithook, event "open"), writes the
predictions to a temporary directory instead of predictions/, and compares them byte for byte with the
committed predictions/heldout.json and predictions/summary.txt. Prints paths relative to the repository.

Usage, from the repository root, with scripts/bench_lock.sh --status free:
    python3 -I audit/heldout-open-audit.py > audit/heldout-open-audit.out
"""
import collections
import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
opened = []


def hook(event, args):
    if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
        p = os.path.abspath(os.fsdecode(args[0]))
        if p.startswith(str(REPO) + os.sep):
            opened.append(os.path.relpath(p, REPO))


sys.addaudithook(hook)
sys.path.insert(0, str(REPO / "model"))
import heldout as h  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    h.OUT = Path(tmp)
    with contextlib.redirect_stdout(io.StringIO()):      # main() prints the absolute output path
        h.main()
    run_files = sorted({p for p in opened if not p.endswith((".py", ".pyc"))})
    same = {name: (Path(tmp) / name).read_bytes() == (REPO / "predictions" / name).read_bytes()
            for name in ("heldout.json", "summary.txt")}

groups = collections.Counter(p.split("/")[0] + ("/" + p.split("/")[1] if p.startswith("results/") else "")
                             for p in run_files)
print("# open() audit of one model/heldout.py run; paths relative to the repository")
print(f"distinct non-code repository files opened: {len(run_files)}")
for g, n in sorted(groups.items()):
    print(f"  {n:4d}  {g}")
print(f"unified_v7 hotset files: {sum('/work/hotset_' in p for p in run_files)}")
print(f"raw.csv files opened: {[p for p in run_files if p.endswith('raw.csv')]}")
print("result files that are not hotset page lists:")
for p in run_files:
    if p.startswith("results/") and "/work/hotset_" not in p:
        print(f"  {p}")
print("other files:")
for p in run_files:
    if not p.startswith(("results/", "workloads/")):
        print(f"  {p}")
print(f"  workloads/workload_*.txt: {sum(p.startswith('workloads/') for p in run_files)} files")
for name, ok in same.items():
    print(f"output {name} byte-identical to predictions/{name}: {ok}")
