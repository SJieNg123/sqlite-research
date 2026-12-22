"""A runner's side of the frozen hotsets (config/final_batch_hotsets.json).

PI decision 1 of 2026-12-22 (second round): no hotset is generated inside the final batch. A set
that follows page residency may not come out byte for byte the same twice, and a set regenerated
in the batch that differed would void the block.

scripts/final_batch.py starts every runner that delivers hotsets with
  FROZEN_HOTSETS      the invocation's id in the list's `delivered` map, e.g. s03/A
  FROZEN_HOTSETS_OUT  the invocation's output directory
With FROZEN_HOTSETS set, a runner writes each hotset file it used to build by copying the frozen
file: the entry for the file's path under FROZEN_HOTSETS_OUT names a sha256, and the bytes are
those of hotsets/final_batch/<sha256>.csv. The file lands at the path the runner always used, so
the harness and warmer commands do not change. Anything that would generate a hotset stops the
run (no_generation). Without FROZEN_HOTSETS the runners build their hotsets as before.

The two variables stop at the runner. Loading this module takes them out of os.environ, so the
harness, the warmer and drop-caches, which inherit the runner's environment, get the environment
they had before the hotsets were frozen. invocation() and out() give the values. The runners'
three calls of gen_hotleaves.py pass child_env(), so that generator still sees the variables and
refuses.

The R5 batch (tools/r5_batch_plan.py) has its own list and store, R5_LIST and R5_STORE. Its
invocation ids start with R5_PREFIX, and that prefix is how a runner knows which list it is on.
Its rowid controls run on the final batch's frozen hotsets: the R5 list's FROM_FINAL map,
{invocation: {path: "<final invocation>/<path>"}}, names the paths whose bytes are in the final
batch's store, under the sha256 the R5 list's `delivered` gives them (tools/r5_batch_hotsets.py).
"""
import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIST = "config/final_batch_hotsets.json"
STORE = "hotsets/final_batch"
R5_PREFIX, R5_LIST, R5_STORE = "r5/", "config/r5_batch_hotsets.json", "hotsets/r5_batch"
FROM_FINAL = "from_final_batch"
ENV_ID, ENV_OUT = "FROZEN_HOTSETS", "FROZEN_HOTSETS_OUT"

_delivered, _from_final = {}, {}
# One claim per process, whichever copy of this module loads first: run_experiment.py loads its
# own copy by path, and a second copy would find the variables gone.
_ID, _OUT = sys.modules.setdefault("frozen_hotsets claim", (os.environ.pop(ENV_ID, None), os.environ.pop(ENV_OUT, None)))


def invocation():
    return _ID


def out():
    return _OUT


def active():
    return bool(_ID)


def child_env():
    """The environment for a child that must know the run is on the frozen hotsets, which is
    gen_hotleaves.py and its refusal: this process's environment with the two variables back.
    None when the run is not on them, so the child starts as it always did."""
    if not active():
        return None
    return dict(os.environ, **{ENV_ID: _ID}, **({ENV_OUT: _OUT} if _OUT else {}))


def batch_files(inv):
    """(list, store) of the batch the invocation id belongs to."""
    return (R5_LIST, R5_STORE) if (inv or "").startswith(R5_PREFIX) else (LIST, STORE)


def store_path(digest, root=ROOT, store=STORE):
    return Path(root) / store / f"{digest}.csv"


def no_generation(what):
    """Stop a step that generates a hotset when the run is on the frozen ones."""
    if active():
        sys.exit(f"{what}: {ENV_ID}={_ID} is set, so this run reads the frozen hotsets of {batch_files(_ID)[0]} "
                 f"and generates none")


def frozen_bytes(dest):
    """The frozen bytes of the hotset file a runner is about to write at `dest`."""
    inv, out = _ID, _OUT
    if not out:
        sys.exit(f"{ENV_ID}={inv} is set without {ENV_OUT}")
    try:
        rel = Path(os.path.abspath(dest)).relative_to(os.path.abspath(out)).as_posix()
    except ValueError:
        sys.exit(f"{dest} is not under {ENV_OUT}={out}")
    lst, store = batch_files(inv)
    if not _delivered:
        listed = json.loads((ROOT / lst).read_text())
        _delivered.update(listed["delivered"])
        _from_final.update(listed.get(FROM_FINAL, {}))
    digest = _delivered.get(inv, {}).get(rel)
    if digest is None:
        sys.exit(f"{rel} is not a frozen hotset of {inv} in {lst}; the batch generates no hotset")
    path = store_path(digest, store=STORE if rel in _from_final.get(inv, {}) else store)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        sys.exit(f"{path} is missing: the frozen hotset {rel} of {inv}")
    if hashlib.sha256(data).hexdigest() != digest:
        sys.exit(f"{path} does not have the sha256 in its name: the frozen hotset {rel} of {inv}")
    return data


def pages(data):
    """Rows of a warmer-format hotset: every line after the header."""
    return data.count(b"\n") - 1


def count(dest):
    return pages(frozen_bytes(dest))


def install(dest):
    """Write the frozen hotset at `dest`; its page count."""
    data = frozen_bytes(dest)
    Path(dest).write_bytes(data)
    return pages(data)
