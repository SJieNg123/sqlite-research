#!/usr/bin/env python3
"""What `build.sh r2` checks, before and after it stages the timed package. Touches no AWS resource.

  python3 -I build_gate.py ROOT                 prints the pinned handler commit and exits 0,
                                                or prints why the build is refused and exits 1
  python3 -I build_gate.py ROOT --stage DIR PIN exits 0 if the staged package DIR is the pinned
                                                commit's, or prints why not and exits 1

Before staging, refused unless:
- HEAD's predictions/heldout.json is #4's prediction file with Lambda predictions, and is the same
  blob as in the commit lead_grid.json was derived from (CLAUDE.md: Lambda is the held-out
  platform for #4, so the timed handler is built only after, and from, those predictions);
- HEAD holds registered R2 preregs (prereg/R2*.md, none still marked 未登記) that together name
  exactly one handler commit, on a line R2_HANDLER_COMMIT=<40-hex sha>;
- every file build.sh reads or copies into build/ (SOURCE_FILES) has, in the working tree, the
  same bytes as in that commit. Bytes are compared, not `git status`, which skip-worktree,
  assume-unchanged and clean filters can hide changes from.
After staging (--stage), refused unless every staged code file, every bundle source and the
database have the pinned commit's content (test.db through its Git LFS pointer's oid).
"""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

PIN = re.compile(r"^R2_HANDLER_COMMIT=([0-9a-f]{40})$", re.M)
R2 = "deployment/lambda/r2"
OW = "deployment/openwhisk/action"
STAGED_CODE = {"handler.py": f"{R2}/handler.py", "sqlite_bridge.py": f"{OW}/sqlite_bridge.py",
               "oracle.py": f"{OW}/oracle.py", "residency.py": f"{OW}/residency.py"}
SOURCE_FILES = (*STAGED_CODE.values(), f"{R2}/deliver.c", f"{R2}/make_bundle.py", f"{R2}/build.sh",
                f"{R2}/build_gate.py", f"{R2}/driver.py", f"{R2}/lead_grid.json", f"{R2}/lambda.conf",
                f"{R2}/deploy.sh")
DB = "pipeline/preparation/layout_rewriter/runs/test.db"
LFS_OID = re.compile(rb"^oid sha256:([0-9a-f]{64})$", re.M)


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True)


def _blob(root, rev, path):
    r = _git(root, "cat-file", "blob", f"{rev}:{path}")
    if r.returncode:
        raise SystemExit(f"{path} is not in {rev}")
    return r.stdout


def _content_sha256(blob):
    """sha256 of the file content a blob stands for: a Git LFS pointer's oid, else the blob's own."""
    m = LFS_OID.search(blob) if blob.startswith(b"version https://git-lfs") else None
    return m.group(1).decode() if m else hashlib.sha256(blob).hexdigest()


def pinned_commit(root):
    """The pinned handler commit, or raises SystemExit with the refusal."""
    r = _git(root, "show", "HEAD:predictions/heldout.json")
    if r.returncode:
        raise SystemExit("HEAD has no predictions/heldout.json (Lambda is held out for #4)")
    try:
        records = json.loads(r.stdout)["records"]
    except (ValueError, KeyError, TypeError):
        raise SystemExit("predictions/heldout.json in HEAD is not #4's prediction file")
    if not any(isinstance(x, dict) and x.get("platform") == "lambda" for x in records):
        raise SystemExit("predictions/heldout.json in HEAD has no Lambda prediction")
    grid_rev = json.loads(_blob(root, "HEAD", f"{R2}/lead_grid.json"))["source"].split(":")[0]
    if r.stdout != _blob(root, grid_rev, "predictions/heldout.json"):
        raise SystemExit(f"predictions/heldout.json in HEAD is not the one in {grid_rev}, which lead_grid.json was derived from")
    names = _git(root, "ls-tree", "-r", "-z", "--name-only", "HEAD", "--", "prereg").stdout.decode().split("\0")
    regs = [f for f in names if re.fullmatch(r"prereg/R2[^/]*\.md", f)]
    if not regs:
        raise SystemExit("HEAD has no prereg/R2*.md")
    pins = set()
    for f in regs:
        text = _blob(root, "HEAD", f).decode()
        if "未登記" in text:
            raise SystemExit(f"{f} in HEAD is still marked 未登記")
        pins.update(PIN.findall(text))
    if len(pins) != 1:
        raise SystemExit(f"the R2 preregs in HEAD name {len(pins)} handler commits {sorted(pins)}, not one")
    pin = pins.pop()
    for path in SOURCE_FILES:
        try:
            here = (Path(root) / path).read_bytes()
        except OSError:
            raise SystemExit(f"{path} is missing from the working tree")
        if here != _blob(root, pin, path):
            raise SystemExit(f"{path} in the working tree differs from the pinned commit {pin}")
    return pin


def check_stage(root, stage, pin):
    """Raises SystemExit unless the staged package in stage is the pinned commit's."""
    stage = Path(stage)
    for name, path in STAGED_CODE.items():
        if hashlib.sha256((stage / name).read_bytes()).hexdigest() != _content_sha256(_blob(root, pin, path)):
            raise SystemExit(f"staged {name} is not {path} of the pinned commit {pin}")
    bundle = json.loads((stage / "bundle.json").read_text())
    for path, sha in bundle["sources"].items():
        if sha != _content_sha256(_blob(root, pin, path)):
            raise SystemExit(f"bundle source {path} is not the pinned commit's {pin}")
    want = _content_sha256(_blob(root, pin, DB))
    if bundle["db"]["sha256"] != want or hashlib.sha256((stage / "test.db").read_bytes()).hexdigest() != want:
        raise SystemExit(f"the staged database is not {DB} of the pinned commit {pin}")


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[2] == "--stage":
        check_stage(sys.argv[1], sys.argv[3], sys.argv[4])
    elif len(sys.argv) == 2:
        print(pinned_commit(sys.argv[1]))
    else:
        sys.exit(__doc__)
