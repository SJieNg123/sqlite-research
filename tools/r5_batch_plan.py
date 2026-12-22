#!/usr/bin/env python3
"""The R5 batch as data (prereg R5, review point 5): the plan scripts/final_batch.py runs with
--plan r5. It has the interface of tools/final_batch_plan.py and that module's types.

Block s is one `run_experiment.py run --seed s`: the rowid traces A, B, C and the index-path
traces A_idx, B_idx, C_idx (tools/gen_kread_workloads.py), each with the baseline, Skel (2d),
Skel+10 (2e_K10) and Dump (2f_slru), per-page (async) and window-chunked (async_win) delivery,
10 kept reps, on the harness setting only. The rowid cells are the batch's own controls: R5
compares numbers of this batch only. The readahead check runs before block 1 and after block 10,
as in the final batch.

Hotsets are frozen (tools/r5_batch_hotsets.py): the index-path cells' in the batch's own list and
store, and the rowid cells' are the final batch's frozen files, which that list references.

  python3 tools/r5_batch_plan.py summary       runs and estimated hours
  python3 tools/r5_batch_plan.py invocations   one line per invocation
  python3 tools/r5_batch_plan.py cells         one TSV row per cell
"""
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import final_batch_plan as F  # noqa: E402
from final_batch_plan import (CPU, HARNESS_BINARIES, PI, ROOT, SEEDS, Cell, Invocation,  # noqa: E402,F401
                              block, databases, durations, plan_hash, r3_config, r3_inputs)

NAME = "r5"
ROWID = ("A", "B", "C")
INDEX = ("A_idx", "B_idx", "C_idx")
STRATEGIES = ("2d", "2e_K10", "2f_slru")
ARMS = {"pread": 0, "async": 10, "async_win": 10}       # pread 0 still launches the arm's warmup
BASELINE_REPS = 10
# Registered with R5, before the batch: block_order shuffles block s with this seed.
ORDER_SEED = 20261223


def build(scope=PI, root=ROOT):
    """Every invocation: readahead start, one runner call per seed block, readahead end. Its ids
    start with r5/, which is how a runner finds this batch's hotset list (scripts/frozen_hotsets.py)."""
    blocks = [F._run(f"r5/s{s:02d}/main", "R5", s, "r5/main", ROWID + INDEX, ("orig",), STRATEGIES, ARMS, BASELINE_REPS,
                     extra=("--discard-records",)) for s in SEEDS]
    return [F._readahead("start"), *blocks, F._readahead("end")]


def block_order(plan, seed):
    """Block s's invocations in the order they run."""
    inv = sorted(block(plan, seed), key=lambda i: i.id)
    random.Random(f"{ORDER_SEED}:{seed}").shuffle(inv)
    return inv


def main(argv):
    plan = build()
    if argv == ["summary"]:
        for label, runs, hours in durations(plan):
            print(f"{label:16} {runs:7d} runs  {hours:5.1f} h")
    elif argv == ["invocations"]:
        for i in plan:
            print(f"{i.id}\t{i.block}\t{sum(c.runs for c in i.cells)}\t{i.outdir}\t{' '.join(i.argv)}")
    elif argv == ["cells"]:
        print("\t".join(("invocation",) + Cell._fields))
        for i in plan:
            for c in i.cells:
                print("\t".join(map(str, (i.id,) + c)))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
