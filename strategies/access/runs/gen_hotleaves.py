#!/usr/bin/env python3
"""Build a hotpages-style CSV that includes:
  - All currently-resident INTERIOR pages (from baseline hotpages)
  - Top-K hottest LEAF pages by workload query frequency

A `kread <id>` line (prereg R5) counts for the idx_items_k2 leaf its seek ends on and, when the
row exists, for the items leaf; the top K are taken over the leaves of both trees together.
idx_items_k2 is not unique, so after a hit SQLite steps to the next index entry. When the key is a
separator, which lives only in an interior cell, that step reads the next leaf too, and it counts.

Output: page_number,is_resident (only listed if is_resident=1; layered with classify
to drive prefetch_access's interior-or-leaf selection).

Usage: gen_hotleaves.py <db> <classify.csv> <baseline_hotpages.csv> <workload.txt> <top_K_leaves> <out.csv>
"""
import sys, sqlite3, csv
from collections import Counter
import bisect
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import frozen_hotsets
frozen_hotsets.no_generation("gen_hotleaves.py")

if len(sys.argv) != 7:
    print(__doc__); sys.exit(1)
DB, CLASSIFY, HOT, WL, TOPK, OUT = sys.argv[1:]
TOPK = int(TOPK)

# ---- 1) Read leaf page rowid ranges via sqlite_dbpage ----
def varint(buf, off):
    v = 0
    for i in range(8):
        b = buf[off+i]
        v = (v << 7) | (b & 0x7F)
        if not (b & 0x80):
            return v, off+i+1
    return (v << 8) | buf[off+8], off+9

def first_rowid(page_bytes):
    if page_bytes[0] != 0x0D: return None
    ncells = (page_bytes[3] << 8) | page_bytes[4]
    if ncells == 0: return None
    cp0 = (page_bytes[8] << 8) | page_bytes[9]
    _, off = varint(page_bytes, cp0)
    rid, _ = varint(page_bytes, off)
    return rid

db = sqlite3.connect(DB)
db.execute("CREATE VIRTUAL TABLE temp.s USING dbstat(main)")
leaf_pages = [pn for (pn,) in db.execute(
    "SELECT pageno FROM temp.s WHERE name='items' AND pagetype='leaf' ORDER BY pageno")]

leaf_first = []   # (first_rowid, pageno) sorted by first_rowid
for pn in leaf_pages:
    data = db.execute("SELECT data FROM sqlite_dbpage WHERE pgno=?", (pn,)).fetchone()[0]
    fr = first_rowid(data)
    if fr is not None:
        leaf_first.append((fr, pn))
leaf_first.sort()
firsts = [fr for fr, _ in leaf_first]
pages  = [pn for _,  pn in leaf_first]
print(f"loaded {len(leaf_first)} leaf pages with rowid ranges", file=sys.stderr)

def page_for_key(k):
    # last leaf whose first_rowid <= k
    i = bisect.bisect_right(firsts, k) - 1
    if i < 0: return None
    return pages[i]

# ---- 2) Count key frequency in workload ----
# Count the target key of every point-read AND the start key of every range scan
# (YCSB E is scan-dominated; counting only 'read' lines would leave keycnt empty
# and divide-by-zero below). A scan's start key maps to the leaf it begins on --
# a reasonable hot-leaf proxy without expanding the whole [start,start+len) range.
keycnt = Counter()
kreadcnt = Counter()
with open(WL) as f:
    for line in f:
        parts = line.split()
        if len(parts) >= 2 and parts[0] in ('read', 'scan'):
            try: keycnt[int(parts[1])] += 1
            except ValueError: pass
        elif len(parts) == 2 and parts[0] == 'kread':
            kreadcnt[int(parts[1])] += 1
print(f"workload has {len(keycnt)} unique keys, {sum(keycnt.values())} ops", file=sys.stderr)

# ---- 3) Aggregate frequency per leaf page ----
leafcnt = Counter()
for k, c in keycnt.items():
    pn = page_for_key(k)
    if pn is not None:
        leafcnt[pn] += c

def cell_k2(page_bytes, cell):
    """k2 of cell `cell` of an idx_items_k2 leaf, as bytes."""
    assert page_bytes[0] == 0x0A, "not an index leaf"
    cp0 = (page_bytes[8 + 2 * cell] << 8) | page_bytes[9 + 2 * cell]
    _, off = varint(page_bytes, cp0)            # payload size
    hdr, h = varint(page_bytes, off)            # record header size
    serial, _ = varint(page_bytes, h)           # k2's serial type: text
    assert serial >= 13 and serial % 2 == 1, "k2 is not text"
    return bytes(page_bytes[off + hdr: off + hdr + (serial - 13) // 2])

if kreadcnt:
    def first_last(pn):
        data = db.execute("SELECT data FROM sqlite_dbpage WHERE pgno=?", (pn,)).fetchone()[0]
        return cell_k2(data, 0), pn, cell_k2(data, ((data[3] << 8) | data[4]) - 1)
    k2_first = sorted(first_last(pn) for (pn,) in
                      db.execute("SELECT pageno FROM temp.s WHERE name='idx_items_k2' AND pagetype='leaf' AND ncell>0"))
    if not k2_first:
        sys.exit("gen_hotleaves.py: the workload has kread lines and the database has no idx_items_k2 leaf")
    k2_firsts = [k for k, _, _ in k2_first]
    max_rowid = db.execute("SELECT max(id) FROM items").fetchone()[0]
    for k, c in kreadcnt.items():
        # the seek descends to the last leaf whose first key is <= the key (BINARY order)
        key = b"tag_%06d" % k
        i = max(bisect.bisect_right(k2_firsts, key) - 1, 0)
        leafcnt[k2_first[i][1]] += c
        if 1 <= k <= max_rowid:
            leafcnt[page_for_key(k)] += c
            if key > k2_first[i][2] and i + 1 < len(k2_first):     # a separator: the step reads the next leaf
                leafcnt[k2_first[i + 1][1]] += c
    print(f"workload has {len(kreadcnt)} unique kread keys, {sum(kreadcnt.values())} kread ops "
          f"over {len(k2_first)} idx_items_k2 leaves", file=sys.stderr)
# Deterministic, trace-order-INDEPENDENT ranking: frequency descending, then
# page_number ascending. (The old `Counter.most_common(TOPK)` broke ties by
# insertion order = first-seen-leaf order, which on tied-count workloads -- C /
# C_hit, every leaf ~equally hot -- trivially selected the earliest-seen leaves,
# i.e. the measured first-op's leaf: a first-op leakage through tie-breaking.
# Sorting by (-count, pageno) matches gen_freqdump and is invariant to trace order;
# a shuffle of the workload lines yields the identical hotset -- see
# test_gen_hotleaves_tiebreak.py.)
top_leaves = set(pn for pn, _c in sorted(leafcnt.items(), key=lambda kv: (-kv[1], kv[0]))[:TOPK])
_total = sum(leafcnt.values())
_cov = sum(leafcnt[pn] for pn in top_leaves)
print(f"top-{TOPK} hot leaves cover {_cov}/{_total} = "
      f"{(100*_cov/_total if _total else 0):.1f}% of ops", file=sys.stderr)

# ---- 4) Read baseline hotpages for resident interior set ----
ptype = {}
with open(CLASSIFY) as f:
    for row in csv.DictReader(f):
        ptype[int(row['page_number'])] = row['page_type']

resident_interior = set()
all_pages = set()
with open(HOT) as f:
    for row in csv.DictReader(f):
        pn = int(row['page_number'])
        all_pages.add(pn)
        if int(row['is_resident']) == 1 and ptype.get(pn,'').startswith('interior'):
            resident_interior.add(pn)
print(f"resident interior set: {len(resident_interior)} pages", file=sys.stderr)

# ---- 5) Emit hotpages-style CSV ----
with open(OUT, 'w') as f:
    f.write('page_number,is_resident\n')
    for pn in sorted(all_pages):
        is_res = 1 if (pn in resident_interior or pn in top_leaves) else 0
        f.write(f'{pn},{is_res}\n')
print(f"wrote {OUT}: interior={len(resident_interior)} top_leaves={len(top_leaves)} total_marked={len(resident_interior)+len(top_leaves)}",
      file=sys.stderr)
