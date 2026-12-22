#!/usr/bin/env python3
"""The frozen hotsets of the R5 batch: its own list and store, apart from the final batch's.

config/r5_batch_hotsets.json (LIST) holds
  delivered  {invocation: {path under its output directory: sha256}}  every hotset file a runner
             of tools/r5_batch_plan.py puts in its work/
and the bytes of an entry are hotsets/r5_batch/<sha256>.csv (STORE). The list is committed with
no entry: R5's hotsets follow page residency, so they are generated once, after the final batch
and before this one, and until then check_inputs fails and scripts/final_batch.py --plan r5
refuses to start. No tool here generates them yet.

This module has the interface scripts/final_batch.py uses of tools/final_batch_hotsets.py. R5 has
no prediction-path files.

  python3 tools/r5_batch_hotsets.py check      check_inputs on this checkout
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import final_batch_hotsets as H  # noqa: E402
import r5_batch_plan as P  # noqa: E402
from final_batch_hotsets import F, HotsetError, check_delivered, expected, frozen, sha256  # noqa: E402,F401

ROOT = H.ROOT
LIST, STORE = F.R5_LIST, F.R5_STORE
PREDICTION_PATHS = frozenset()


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
    digests = sorted({d for files in lst["delivered"].values() for d in files.values()})
    paths = {d: F.store_path(d, root, STORE) for d in digests}
    bad = [f"{STORE}/{d}.csv is missing" if not p.is_file() else f"{STORE}/{d}.csv has sha256 {sha256(p)}"
           for d, p in paths.items() if not p.is_file() or sha256(p) != d]
    bad += [f"{STORE}/{p.name} is not a file {LIST} names" for p in sorted((root / STORE).glob("*")) if p.stem not in paths or p.suffix != ".csv"]
    if bad:
        raise HotsetError(f"{len(bad)} frozen hotset file(s) differ from {LIST}: " + "; ".join(bad[:5]) + (" ..." if len(bad) > 5 else ""))
    return lst


if __name__ == "__main__":
    if sys.argv[1:] != ["check"]:
        sys.exit(__doc__)
    try:
        check_inputs(P.build())
    except HotsetError as e:
        sys.exit(f"r5_batch_hotsets: {e}")
    print("ok")
