#!/usr/bin/env python3
"""Result directories by logical name, from results/manifest.json.

Every generator that reads a results directory gets its path here. The manifest maps a name
to {"dir": path relative to the repo, "build_sha": git sha the runs were made with or
"unknown", "note": optional}. A name the manifest lacks is an error, never a default.

  python3 tools/results_manifest.py dir batch       absolute path
  python3 tools/results_manifest.py relpath batch   as the manifest writes it
  python3 tools/results_manifest.py build_sha batch
  python3 tools/results_manifest.py list
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class ManifestError(Exception):
    pass


def load(root=ROOT):
    path = Path(root) / "results/manifest.json"
    try:
        entries = json.loads(path.read_text())
    except FileNotFoundError:
        raise ManifestError(f"{path} does not exist") from None
    for name, e in entries.items():
        for key in ("dir", "build_sha"):
            if not isinstance(e.get(key), str) or not e[key]:
                raise ManifestError(f"{path}: entry {name!r} has no string {key!r}")
    return entries


def entry(name, root=ROOT):
    entries = load(root)
    if name not in entries:
        raise ManifestError(f"no manifest entry {name!r} in {Path(root) / 'results/manifest.json'}; "
                            f"known: {', '.join(sorted(entries))}")
    return entries[name]


def relpath(name, root=ROOT):
    """The entry's dir as the manifest writes it, relative to the repo."""
    return entry(name, root)["dir"]


def dir(name, root=ROOT):  # noqa: A001 (the loader's public name)
    return Path(root) / relpath(name, root)


def build_sha(name, root=ROOT):
    return entry(name, root)["build_sha"]


def main(argv):
    if len(argv) == 1 and argv[0] == "list":
        for name, e in load().items():
            print(f"{name}\t{e['dir']}\t{e['build_sha']}")
        return 0
    if len(argv) == 2 and argv[0] in ("dir", "relpath", "build_sha"):
        fn = {"dir": dir, "relpath": relpath, "build_sha": build_sha}[argv[0]]
        print(fn(argv[1]))
        return 0
    sys.exit(__doc__)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except ManifestError as e:
        sys.exit(f"error: {e}")
