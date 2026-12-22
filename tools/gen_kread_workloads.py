#!/usr/bin/env python3
"""Write the R5 index-path traces: workloads/workload_{a,b,c}_idx_{1..10}.txt.

Each is workload_{a,b,c}_{s}.txt with every `read <id>` turned into `kread <id>`, the harness op
that looks the same id up through idx_items_k2 and then items (prereg R5). The keys, their order
and the line count are the source's. A source line that is not `read <id>` stops the tool.

workloads/kread_manifest.json records the sha256 of every source and output. A rerun writes the
same bytes.

  python3 tools/gen_kread_workloads.py            write the 30 traces and the manifest
  python3 tools/gen_kread_workloads.py --check    exit 1 unless they are what a run would write
"""
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKLOADS = ("a", "b", "c")
SEEDS = tuple(range(1, 11))
MANIFEST = "workloads/kread_manifest.json"
READ = re.compile(rb"read (\d+)\n")


def convert(data, name="the source"):
    """The kread trace of a read-only trace, as bytes."""
    out = []
    for n, line in enumerate(data.splitlines(keepends=True), 1):
        if not READ.fullmatch(line):
            raise ValueError(f"{name} line {n} is not `read <id>`: {line[:40]!r}")
        out.append(b"k" + line)
    if not out:
        raise ValueError(f"{name} is empty")
    return b"".join(out)


def outputs(root=ROOT):
    """{path under root: bytes} of the 30 traces and the manifest."""
    files, record = {}, {}
    for w in WORKLOADS:
        for s in SEEDS:
            src, dst = f"workloads/workload_{w}_{s}.txt", f"workloads/workload_{w}_idx_{s}.txt"
            data = (Path(root) / src).read_bytes()
            files[dst] = convert(data, src)
            record[dst] = {"source": src, "source_sha256": hashlib.sha256(data).hexdigest(),
                           "sha256": hashlib.sha256(files[dst]).hexdigest(), "ops": files[dst].count(b"\n")}
    files[MANIFEST] = (json.dumps({"generator": "tools/gen_kread_workloads.py", "op": "read <id> -> kread <id>",
                                   "files": record}, indent=1, sort_keys=True) + "\n").encode()
    return files


def main(argv, root=ROOT):
    if argv not in ([], ["--check"]):
        sys.exit(__doc__)
    try:
        files = outputs(root)
    except (ValueError, OSError) as e:
        sys.exit(f"gen_kread_workloads: {e}")
    if argv:
        stale = [p for p, data in files.items() if not (Path(root) / p).is_file() or (Path(root) / p).read_bytes() != data]
        if stale:
            sys.exit(f"gen_kread_workloads: {len(stale)} file(s) are not what the tool writes: {', '.join(stale[:3])}")
        return
    for p, data in files.items():
        (Path(root) / p).write_bytes(data)
    print(f"wrote {len(files) - 1} traces and {MANIFEST}")


if __name__ == "__main__":
    main(sys.argv[1:])
