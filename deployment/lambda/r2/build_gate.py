#!/usr/bin/env python3
"""What `build.sh r2` checks before it builds the timed package. Touches no AWS resource.

  python3 -I build_gate.py ROOT    prints the pinned handler commit and exits 0, or prints why
                                   the build is refused and exits 1

Refused unless, in ROOT's HEAD:
- predictions/heldout.json holds at least one Lambda prediction (CLAUDE.md: Lambda is the
  held-out platform for #4, so the timed handler is built only after the predictions);
- prereg/ holds registered R2 preregs (prereg/R2*.md, none still marked 未登記), and together
  they name exactly one handler commit, on a line R2_HANDLER_COMMIT=<40-hex sha>;
- the handler's files (PINNED_PATHS) are identical between that commit and HEAD, and
  predictions/, prereg/ and PINNED_PATHS have no uncommitted change.
So the zip is built from the registered handler, and a later edit to it refuses the build.
"""
import json
import re
import subprocess
import sys

PIN = re.compile(r"^R2_HANDLER_COMMIT=([0-9a-f]{40})$", re.M)
PINNED_PATHS = ("deployment/lambda/r2", "deployment/openwhisk/action")


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)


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
    names = _git(root, "ls-tree", "-r", "--name-only", "HEAD", "--", "prereg").stdout.split()
    regs = [f for f in names if re.fullmatch(r"prereg/R2[^/]*\.md", f)]
    if not regs:
        raise SystemExit("HEAD has no prereg/R2*.md")
    pins = set()
    for f in regs:
        text = _git(root, "show", f"HEAD:{f}").stdout
        if "未登記" in text:
            raise SystemExit(f"{f} in HEAD is still marked 未登記")
        pins.update(PIN.findall(text))
    if len(pins) != 1:
        raise SystemExit(f"the R2 preregs in HEAD name {len(pins)} handler commits {sorted(pins)}, not one")
    pin = pins.pop()
    if _git(root, "status", "--porcelain", "--", "predictions", "prereg", *PINNED_PATHS).stdout.strip():
        raise SystemExit("predictions/, prereg/ or the handler files differ from HEAD")
    d = _git(root, "diff", "--quiet", pin, "HEAD", "--", *PINNED_PATHS)
    if d.returncode == 1:
        raise SystemExit(f"the handler files in HEAD differ from the pinned commit {pin}")
    if d.returncode:
        raise SystemExit(f"cannot compare HEAD with the pinned commit {pin}: {d.stderr.strip()}")
    return pin


if __name__ == "__main__":
    print(pinned_commit(sys.argv[1]))
