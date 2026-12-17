#!/usr/bin/env python3
"""Run the same points through the R2 handler at two revisions and diff the records.

  python3 -I tests/r2_record_diff.py OLD_REV legacy|plan

OLD_REV runs from a detached worktree of its own, with its own handler.py, deliver.c,
OpenWhisk modules and bundle (its own make_bundle.py). The new side is this working
tree. Each point runs once on each side, the two back to back, the side that goes first
alternating.

legacy  A, B, C x seeds 1-2 x the five Table 2 labels x both pragmas (60 points)
plan    A, B, C x tests.test_r2_handler PLANS x both pragmas, seed 1, m 10 (36 points)

Timing fields (names ending in _us) are not compared when both sides have them. bundle_sha256 and manifest_sha256
name the package, so they are reported once, not per point. meminfo_before and
meminfo_after read the host's /proc/meminfo, which other processes move, so they are
checked for their keys only. Every other key must be
present on both sides with the same value. A key only one side has is a difference,
except a timing field only the new side has. Exit status 1 if any point differs.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import test_r2_handler as t  # noqa: E402

IDENTITY = {"bundle_sha256", "manifest_sha256"}
HOST = {"meminfo_before", "meminfo_after"}
LABELS = ("baseline", "Skel", "Skel+10", "Dump-N", "Dump")


def is_timing(key):
    return key.endswith("_us")


def make_task(src, where):
    """A Lambda task root built only from files under src (a checkout of one revision)."""
    task = where / "task"
    task.mkdir(parents=True)
    r2, ow = src / "deployment/lambda/r2", src / "deployment/openwhisk/action"
    for f in (r2 / "handler.py", ow / "residency.py", ow / "oracle.py", ow / "sqlite_bridge.py"):
        shutil.copy(f, task)
    subprocess.run(["gcc", "-O2", "-shared", "-fPIC", "-o", str(task / "libr2deliver.so"), str(r2 / "deliver.c")],
                   check=True)
    os.symlink(src / "pipeline/preparation/layout_rewriter/runs/test.db", task / "test.db")
    (task / "MANIFEST.txt").write_text("local test\n")
    subprocess.run([sys.executable, "-I", str(r2 / "make_bundle.py"), str(task / "bundle.json")],
                   check=True, capture_output=True)
    return task


def run(task, point):
    raw = (task / "bundle.json").read_bytes()
    env = dict(os.environ, LAMBDA_TASK_ROOT=str(task), R2_TMP_DIR=str(task.parent), R2_POINT=json.dumps(point))
    req = {"point_id": point["point_id"], "bundle_sha256": hashlib.sha256(raw).hexdigest()}
    r = subprocess.run([sys.executable, "-I", "-c", t.RUN, json.dumps(req), "1"],
                       cwd=task, env=env, capture_output=True, text=True, check=True)
    line = next(l for l in r.stdout.splitlines() if l.startswith("RESULT "))
    return json.loads(line[len("RESULT "):])[0]


def points(kind):
    if kind == "legacy":
        for w in "ABC":
            for seed in (1, 2):
                for label in LABELS:
                    for pragmas in ("harness", "sqlite_default"):
                        yield t.R2Handler.point(point_id=f"{w}{seed}-{label}-{pragmas}", workload=w, seed=seed,
                                                label=label, pragmas=pragmas)
    else:
        for w in "ABC":
            for name, plan in t.R2Handler.PLANS.items():
                for pragmas in ("harness", "sqlite_default"):
                    yield t.R2Handler.point(point_id=f"{w}-{name}-{pragmas}", workload=w, seed=1, label=name,
                                            pragmas=pragmas, dispatch="plan", m=10, plan=dict(plan, chunk_pages=32))


def diff(old, new):
    out = []
    for k in sorted(set(old) | set(new)):
        if k in IDENTITY:
            continue
        if k not in old or k not in new:
            if k not in old and is_timing(k):
                continue
            out.append(f"{k}: only in {'new' if k in new else 'old'}")
        elif k in HOST:
            if sorted(old[k]) != sorted(new[k]):
                out.append(f"{k}: keys old {sorted(old[k])} new {sorted(new[k])}")
        elif is_timing(k):
            continue
        elif old[k] != new[k]:
            out.append(f"{k}: old {old[k]!r} new {new[k]!r}")
    return out


def main():
    if len(sys.argv) != 3 or sys.argv[2] not in ("legacy", "plan"):
        print(__doc__)
        return 2
    rev, kind = sys.argv[1], sys.argv[2]
    tmp = Path(tempfile.mkdtemp(prefix="r2diff"))
    wt = tmp / "old-src"
    subprocess.run(["git", "-C", str(ROOT), "worktree", "add", "-q", "--detach", str(wt), rev], check=True)
    try:
        old_task, new_task = make_task(wt, tmp / "old"), make_task(ROOT, tmp / "new")
        bad = n = 0
        only_new, only_old, identity = set(), set(), {}
        for i, p in enumerate(points(kind)):
            sides = [("old", old_task), ("new", new_task)]
            recs = dict((name, run(task, p)) for name, task in (sides if i % 2 == 0 else sides[::-1]))
            n += 1
            only_new |= {k for k in recs["new"] if k not in recs["old"]}
            only_old |= {k for k in recs["old"] if k not in recs["new"]}
            for k in IDENTITY:
                identity.setdefault(k, set()).add((recs["old"].get(k), recs["new"].get(k)))
            d = diff(recs["old"], recs["new"])
            for side in ("old", "new"):
                if recs[side]["error"] is not None or not recs[side]["measured_valid"]:
                    d.append(f"{side} record not valid: error={recs[side]['error']!r}")
            bad += bool(d)
            print(("DIFF " if d else "same ") + p["point_id"] + "".join("\n    " + x for x in d))
        print(f"{n} points, {bad} differ outside timing fields; keys only in new: {sorted(only_new)}; keys only in old: {sorted(only_old)}")
        for k, pairs in identity.items():
            print(f"{k}: " + ("same on both sides" if all(a == b for a, b in pairs) else "differs (package changed)"))
        return 1 if bad else 0
    finally:
        subprocess.run(["git", "-C", str(ROOT), "worktree", "remove", "--force", str(wt)], check=True)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
