"""Cold squashfs blocks each R2 point must decompress on its request path.

Design-time model from the database bytes and the frozen plans only; reads no
Lambda data. It walks the items B-tree from root page 2 to find the pages each
first query reads, then counts distinct blocks, with these assumptions, each
stated in prereg/drafts/R2a.md:

  - init opens the handle and prepares the statement, which reads page 1 (the
    whole schema), so page 1's block is already in the page cache;
  - one cold read of any page decompresses its whole block into the page cache
    (fs/squashfs/file_direct.c, Linux v5.10);
  - MADV_WILLNEED decompresses each cold block of the plan inside the call
    (squashfs has no readahead op in v5.10, so read_pages calls readpage);
  - nothing else evicts during the request.

Per point: delivery = plan blocks not yet cached; query = first-query path blocks
neither cached nor delivered; baseline delivers nothing. Readahead that crosses a
block boundary is not modelled.

Prediction (second table): every cold block on the request path is taken to cost
the same and everything else on it to cost nothing, so per seed
R_pred = total(strategy) / total(baseline) - 1. A cell is "increase" when all 10
seeds have R_pred > +MARGIN, "decrease" when all have R_pred < -MARGIN, "within
margin" when all have |R_pred| < MARGIN, and "undetermined" otherwise. MARGIN is
the 0.10 neutral band R2a registers. Only the class is a prediction; R_pred
itself is a block ratio, not a latency.

Usage: python3 -I prereg/design/r2_block_model.py [bundle.json]
  (default: builds the bundle with deployment/lambda/r2/make_bundle.py)
"""
import json
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DB = ROOT / "pipeline/preparation/layout_rewriter/runs/test.db"
PAGE = 4096
ITEMS_ROOT = 2
BLOCK_SHIFTS = {"1MB": 20, "128KB": 17}
MEASURED = "128KB"  # results/20261207-ccf5b168b104-*/fsdiag_m*.json: statvfs and span probe
MARGIN = 0.10


def varint(b, i):
    v = 0
    for k in range(9):
        c = b[i + k]
        if k == 8:
            return (v << 8) | c, i + 9
        v = (v << 7) | (c & 0x7F)
        if c < 0x80:
            return v, i + k + 1


def path(f, rowid):
    """Pages a rowid lookup reads in the items table B-tree, root first."""
    pages, p = [], ITEMS_ROOT
    while True:
        pages.append(p)
        f.seek((p - 1) * PAGE)
        d = f.read(PAGE)
        if d[0] == 0x0D:
            return pages
        if d[0] != 0x05:
            raise ValueError(f"page {p} is type {d[0]:#x}, not a table B-tree page")
        n = int.from_bytes(d[3:5], "big")
        nxt = int.from_bytes(d[8:12], "big")
        for c in range(n):
            ptr = int.from_bytes(d[12 + 2 * c:14 + 2 * c], "big")
            key, _ = varint(d, ptr + 4)
            if rowid <= key:
                nxt = int.from_bytes(d[ptr:ptr + 4], "big")
                break
        p = nxt


def blocks(offsets, shift):
    return {o >> shift for o in offsets}


def main():
    if len(sys.argv) > 1:
        bundle = json.load(open(sys.argv[1]))
    else:
        with tempfile.NamedTemporaryFile(suffix=".json") as t:
            subprocess.run([sys.executable, "-I", str(ROOT / "deployment/lambda/r2/make_bundle.py"), t.name],
                           check=True, capture_output=True)
            bundle = json.load(open(t.name))
    print("block\tworkload\tlabel\tdelivery_blocks(min/med/max)\tquery_blocks(min/med/max)\ttotal(min/med/max)\tpath_depth")
    totals = {}
    with open(DB, "rb") as f:
        for name, shift in BLOCK_SHIFTS.items():
            for w in ("A", "B", "C"):
                for label in bundle["labels"]:
                    d, q, t, depth = [], [], [], set()
                    for s in map(str, range(1, 11)):
                        pages = path(f, bundle["first_query"][w][s]["key"])
                        depth.add(len(pages))
                        cached = blocks([0], shift)  # page 1, read by the handle's open during init
                        plan = [] if label == "baseline" else bundle["plans"][w][s][label]["offsets"]
                        deliver = blocks(plan, shift) - cached
                        query = blocks([(p - 1) * PAGE for p in pages], shift) - cached - deliver
                        d.append(len(deliver)), q.append(len(query)), t.append(len(deliver) + len(query))
                    fmt = lambda v: f"{min(v)}/{statistics.median(v)}/{max(v)}"
                    print(f"{name}\t{w}\t{label}\t{fmt(d)}\t{fmt(q)}\t{fmt(t)}\t{sorted(depth)}")
                    totals[name, w, label] = t
    print()
    print("prediction\tblock\tworkload\tlabel\tR_pred(min/med/max)\tclass")
    for name in BLOCK_SHIFTS:
        for w in ("A", "B", "C"):
            for label in bundle["labels"][1:]:
                r = [s / b - 1 for s, b in zip(totals[name, w, label], totals[name, w, "baseline"])]
                cls = ("increase" if min(r) > MARGIN else "decrease" if max(r) < -MARGIN
                       else "within margin" if max(abs(x) for x in r) < MARGIN else "undetermined")
                tag = "registered" if name == MEASURED else "reference"
                print(f"{tag}\t{name}\t{w}\t{label}\t{min(r):.2f}/{statistics.median(r):.2f}/{max(r):.2f}\t{cls}")


if __name__ == "__main__":
    main()
