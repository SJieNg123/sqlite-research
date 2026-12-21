#!/usr/bin/env python3
"""Point the generators' names in results/manifest.json at the final batch's entries.

  python3 tools/repoint_manifest.py [--dry-run] [name ...]     default: every name in REPOINT

scripts/final_batch.py finalize --write-manifest adds the batch under final_* names and changes
no name a generator reads. This tool makes that change, on a branch of its own: it refuses on
main, on final-batch and on a detached HEAD. The branch merges only after R3 and R2 are judged
(notes/final-batch-design.md), so until then main's paper still reads the batch it cites.

For each name it copies the final entry (dir, build_sha, batch) over the name and keeps the old
entry as pre_final_<name>. It changes nothing unless every requested name can move: the final
entry must exist, and the files the name's readers open (NEEDS) must exist under the new
directory. A name already pointing at its final entry is left as it is. It commits nothing.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import results_manifest  # noqa: E402

# generator name -> final-batch entry (scripts/final_batch.py manifest_entries)
REPOINT = {
    "batch": "final_batch", "grace_check": "final_grace_check", "ram_pressure": "final_ram_pressure",
    "aging": "final_aging", "r1": "final_r1", "r3": "final_r3", "readahead": "final_readahead",
    "rws_ycsb_zipf": "final_ycsb_YC", "rws_ycsb_uniform": "final_ycsb_YCu", "rws_ycsb_h01": "final_ycsb_YCh01",
    # the C and C_hit cells of R_ws are family A and K cells of the batch
    "rws_chit": "final_batch", "rws_chit_k40_k92": "final_batch", "rws_ablation": "final_batch",
    "rws_matrix": "final_batch", "rws_seeds": "final_batch", "rws_learned": "final_batch",
}
# name -> (glob under the new directory, how many files its readers need at least)
NEEDS = {
    "batch": ("seed[0-9][0-9]/main/raw.csv", 10), "grace_check": ("sleep*ms/raw.csv", 3), "ram_pressure": ("cap_*/raw.csv", 5),
    "aging": ("seed[0-9][0-9]/aging_evolution.csv", 10), "r1": ("R1a/B-*-N1000-r*/attempt-*/run-*.log", 150),
    "r3": ("seed[0-9][0-9]/index.tsv", 10), "readahead": ("*.jsonl", 2),
    # deployment/openwhisk/analysis/compare_effectiveness.py ws_source_spec: each source's file or template
    "rws_ycsb_zipf": ("summary.csv", 1), "rws_ycsb_uniform": ("summary.csv", 1), "rws_ycsb_h01": ("summary.csv", 1),
    "rws_chit": ("summary.csv", 1), "rws_matrix": ("summary.csv", 1),
    "rws_chit_k40_k92": ("seed[0-9][0-9]/summary.csv", 10), "rws_ablation": ("seed[0-9][0-9]/summary.csv", 10),
    "rws_seeds": ("seed[0-9][0-9]/summary.csv", 10), "rws_learned": ("seed[1-9]/summary.csv", 9),
}
PROTECTED = ("main", "final-batch")


class Refused(Exception):
    pass


def check_branch(root):
    r = subprocess.run(["git", "-C", str(root), "symbolic-ref", "-q", "--short", "HEAD"], capture_output=True, text=True)
    if r.returncode != 0:
        raise Refused("HEAD is detached; repoint on a branch of its own")
    if r.stdout.strip() in PROTECTED:
        raise Refused(f"this is branch {r.stdout.strip()}; repoint on a branch of its own, which merges after R3 and R2 are judged")
    return r.stdout.strip()


def repoint(entries, names, root):
    """The manifest with `names` moved. Raises Refused, listing every name that cannot move."""
    out, bad = dict(entries), []
    for name in names:
        if name not in REPOINT:
            bad.append(f"{name}: not a name this tool moves ({', '.join(REPOINT)})")
            continue
        final = entries.get(REPOINT[name])
        if final is None:
            bad.append(f"{name}: the manifest has no {REPOINT[name]}; run scripts/final_batch.py finalize --write-manifest")
            continue
        old = entries.get(name)
        if old is not None and (old["dir"], old["build_sha"]) == (final["dir"], final["build_sha"]):
            continue
        glob, n = NEEDS[name]
        have = len(list((Path(root) / final["dir"]).glob(glob)))
        if have < n:
            bad.append(f"{name}: {final['dir']} has {have} of the {n} files {glob} its readers open")
            continue
        if old is not None:
            if f"pre_final_{name}" in entries:
                bad.append(f"{name}: pre_final_{name} already holds an earlier entry")
                continue
            out[f"pre_final_{name}"] = old
        out[name] = {"dir": final["dir"], "build_sha": final["build_sha"], "batch": final["batch"],
                     "note": f"{REPOINT[name]}" + (f"; was {old['dir']} (kept as pre_final_{name})" if old else "")}
    if bad:
        raise Refused("nothing was changed:\n  " + "\n  ".join(bad))
    return out


def main(argv=None, root=ROOT):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("names", nargs="*")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    path = Path(root) / "results/manifest.json"
    try:
        branch = check_branch(root)
        entries = results_manifest.load(root)
        new = repoint(entries, a.names or list(REPOINT), root)
    except (Refused, results_manifest.ManifestError) as e:
        sys.exit(f"repoint_manifest.py: {e}")
    moved = [n for n in new if n in REPOINT and new[n] != entries.get(n)]
    for n in moved:
        print(f"{n}: {entries[n]['dir'] if n in entries else '(new)'} -> {new[n]['dir']}")
    if a.dry_run or not moved:
        print("nothing written" if a.dry_run else "every name already points at the final batch")
        return 0
    path.write_text(json.dumps(new, indent=2) + "\n")
    results_manifest.load(root)
    print(f"wrote {path} on branch {branch}; review, regenerate (tools/regenerate_paper.sh) and commit there")
    return 0


if __name__ == "__main__":
    sys.exit(main())
