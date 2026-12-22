"""R5 design input: which interior pages a trace's lookups touch, by access path.

Walks the B-tree pages of the reference database for every `read <id>` of each
workload instance, the way SQLite's seek descends, and counts distinct pages:

  rowid  SELECT payload FROM items WHERE id = ?   (what every workload runs now)
  k2     SELECT payload FROM items WHERE k2 = ?   (idx_items_k2, then items by rowid;
                                                   k2 = printf('tag_%06d', id))

A computation over the file, not a measurement. Usage: r5_index_paths.py <test.db> <workloads dir>
"""
import collections, sqlite3, struct, sys

PS = 4096
db, wdir = sys.argv[1], sys.argv[2]
con = sqlite3.connect(f"file:{db}?mode=ro&immutable=1", uri=True)
roots = dict(con.execute("select name, rootpage from sqlite_schema where rootpage > 0"))
assert con.execute("select count(*) from items where k2 != printf('tag_%06d', id)").fetchone()[0] == 0
con.close()
raw = open(db, "rb").read()


def varint(b, i):
    v = 0
    for n in range(9):
        c = b[i + n]
        if n == 8:
            return (v << 8) | c, i + 9
        v = (v << 7) | (c & 0x7F)
        if c < 0x80:
            return v, i + n + 1


def page(pg):
    """(type, [cell keys], [children incl. right pointer]) of an interior page, or (type, None, None)."""
    b = raw[(pg - 1) * PS: pg * PS]
    off = 100 if pg == 1 else 0
    t = b[off]
    if t not in (2, 5):
        return t, None, None
    n = struct.unpack(">H", b[off + 3: off + 5])[0]
    right = struct.unpack(">I", b[off + 8: off + 12])[0]
    keys, kids = [], []
    for i in range(n):
        p = struct.unpack(">H", b[off + 12 + 2 * i: off + 14 + 2 * i])[0]
        kids.append(struct.unpack(">I", b[p: p + 4])[0])
        if t == 5:
            keys.append(varint(b, p + 4)[0])
        else:
            size, q = varint(b, p + 4)
            hlen, h = varint(b, q)
            st, _ = varint(b, h)
            assert st >= 13 and st % 2 == 1 and size < PS // 4, "k2 cell is not inline text"
            tlen = (st - 13) // 2
            keys.append(b[q + hlen: q + hlen + tlen].decode())
    return t, keys, kids + [right]


cache = {}


def walk(root, key):
    """Pages a seek for `key` reads from root to leaf; the first child whose separator is >= key."""
    out, pg = [], root
    while True:
        if pg not in cache:
            cache[pg] = page(pg)
        t, keys, kids = cache[pg]
        out.append(pg)
        if keys is None:
            return out
        lo, hi = 0, len(keys)
        while lo < hi:
            mid = (lo + hi) // 2
            if key <= keys[mid]:
                hi = mid
            else:
                lo = mid + 1
        pg = kids[lo]


def interior(pg):
    return cache[pg][1] is not None


WL = {"a": "Scattered-Zipf-100K", "b": "Uniform-100K", "c": "Tail-Mixed"}
print("workload seed  rowid:int  k2:int(items+idx)  rowid:leaf  k2:leaf(items+idx)  k2 table visits")
for w, name in WL.items():
    for s in range(1, 11):
        ids = [int(l.split()[1]) for l in open(f"{wdir}/workload_{w}_{s}.txt") if l.startswith("read ")]
        rowid, idx, tbl, visits = set(), set(), set(), 0
        for k in ids:
            rowid.update(walk(roots["items"], k))
            idx.update(walk(roots["idx_items_k2"], f"tag_{k:06d}"))
            if 1 <= k <= 600000:
                visits += 1
                tbl.update(walk(roots["items"], k))
        ri = sum(map(interior, rowid))
        ti, ii = sum(map(interior, tbl)), sum(map(interior, idx))
        print(f"{name:20} {s:3}  {ri:9}  {ti + ii:6} ({ti}+{ii})  {len(rowid) - ri:10}  "
              f"{len(tbl) - ti + len(idx) - ii:7} ({len(tbl) - ti}+{len(idx) - ii})  {visits:6}")
