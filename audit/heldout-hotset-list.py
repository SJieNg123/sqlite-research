"""The hotset files one model/heldout.py run opens, with sha256: the list behind the line
"unified_v7 hotset files: 120" of audit/heldout-open-audit.out on branch r4-predictions (b65ebd0).

It runs audit/heldout-open-audit.py of an r4-predictions tree unchanged and takes the files from
that run's own `run_files`. The audit's output goes to <audit.out>; compare it with the committed
audit/heldout-open-audit.out, so the list is the one the audit counted.

    python3 -I audit/heldout-hotset-list.py <tree>/audit/heldout-open-audit.py <audit.out> <list.sha256>

<tree> is a copy of the r4-predictions checkout made with its __pycache__ directories (rsync -a
--exclude=.git): without them the run writes bytecode, and the audit counts those two files.
Run 2026-12-22 on a copy of b65ebd0: <audit.out> was byte-identical to the committed
heldout-open-audit.out, whose last two lines say the run's heldout.json and summary.txt equal
predictions/; those two files equal `git show 17927e6:predictions/...` byte for byte. The 120
paths of <list.sha256> went into config/final_batch_hotsets.json with
tools/final_batch_hotsets.py generate --audit-list <list.sha256>, which takes each sha256 from
`git show 17927e6:<path>` and stops if the audit's differs.
"""
import contextlib
import hashlib
import io
import runpy
import sys
from pathlib import Path

tool, out, lst = sys.argv[1:4]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    g = runpy.run_path(tool)
Path(out).write_text(buf.getvalue())
files = [p for p in g["run_files"] if "/work/hotset_" in p]
Path(lst).write_text("".join(f"{hashlib.sha256((g['REPO'] / p).read_bytes()).hexdigest()}  {p}\n" for p in files))
