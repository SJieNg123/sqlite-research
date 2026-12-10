"""Which pages become resident when SQLite reads through pread (Decision A's SQLite default).

Mechanism probe for prereg/drafts/R3.md: it records page-cache residency with mincore and
takes no timing. It drops the database file from the page cache (POSIX_FADV_DONTNEED), so
it runs only through scripts/bench_lock.sh and stops otherwise (scripts/bench_lock_held.py):

  scripts/bench_lock.sh python3 -I prereg/design/r3_pread_probe.py > prereg/design/r3_pread_probe.out

E1, lone read: on a cold file, one pread of 4096 bytes at page p from a fresh descriptor;
    reports the resident pages relative to p.
E2, SQLite replay: the harness state with SQLite's default settings (mmap_size=0,
    cache_size=-2000). Open the handle and read the schema, drop the file from the page
    cache, then run the first 100 ops of the trace on that handle and snapshot residency
    at each grid M. Each snapshot is compared with what four page models predict:
      page     a miss reads p only
      head12   a miss reads p only, except that the first op makes pages 1..12 resident.
               E1 shows a pread of page 1 alone reads pages 1..4; the 1..12 comes from
               SQLite's own reads at the head of the file and was first seen in E2 at M=1,
               so head12 is fitted there and tested out of sample only at M > 1.
      fwd32    a miss reads p .. p+31 (a forward readahead window of read_ahead_kb=128)
      ctr32    a miss reads p-16 .. p+15 (the mmap read-around of the harness setting)
    The model sets are computed before the reset: the walker reads the file, and reading
    it after the reset would put its own pages in the snapshot.
    SQLite's pager keeps every page it read (100 ops touch far fewer pages than its
    ~500-page capacity), so a page is read from the file at most once.
"""
import csv
import ctypes
import ctypes.util
import mmap
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from bench_lock_held import require_bench_lock  # noqa: E402
from r3_cumulative_model import DB, GRID, M_MAX, ROOT, SEEDS, WORKLOADS, Tree  # noqa: E402

PAGE = 4096
RA = 32
MODELS = ("page", "head12", "fwd32", "ctr32")
E1_PAGES = (2, 3, 100, 2_000, 5_000, 9_001, 13_000, 17_777, 21_000, 25_000, 26_300)

libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
libc.mmap.restype = ctypes.c_void_p
libc.mmap.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long)
libc.mincore.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p)


class Residency:
    """mincore over a never-touched PROT_READ mapping: page-cache residency, no faults."""

    def __init__(self, path):
        self.fd = os.open(path, os.O_RDONLY)
        self.size = os.fstat(self.fd).st_size
        self.npages = self.size // PAGE
        self.addr = libc.mmap(None, self.size, mmap.PROT_READ, mmap.MAP_SHARED, self.fd, 0)
        if self.addr in (None, ctypes.c_void_p(-1).value):
            raise OSError(ctypes.get_errno(), "mmap")
        self.vec = ctypes.create_string_buffer(self.npages)

    def pages(self):
        """1-based SQLite page numbers resident in the page cache."""
        if libc.mincore(self.addr, self.size, self.vec) != 0:
            raise OSError(ctypes.get_errno(), "mincore")
        raw = self.vec.raw
        return {i + 1 for i in range(self.npages) if raw[i] & 1}

    def drop(self):
        os.posix_fadvise(self.fd, 0, 0, os.POSIX_FADV_DONTNEED)
        left = self.pages()
        if left:
            raise SystemExit(f"reset left {len(left)} pages resident; not cold")


def predicted(paths, start, model):
    """Pages read from the file by ops 1..M, under one page model; start = already resident."""
    resident, out = set(start), []
    for pages in paths:
        for p in pages:
            if p in resident:
                continue
            if model == "head12" and p in (1, 2):
                resident.update(range(1, 13))
                continue
            lo, hi = {"page": (p, p + 1), "head12": (p, p + 1), "fwd32": (p, p + RA), "ctr32": (max(1, p - RA // 2), p + RA // 2)}[model]
            resident.update(range(lo, hi))
        out.append(set(resident))
    return out


def e1(res):
    print("# E1: preads of whole pages, in order, from a fresh descriptor on a cold file;")
    print("# resident pages relative to the last page read")
    print("pages\tresident_count\tmin_offset\tmax_offset")
    for seq in [(1,), (1, 2)] + [(p,) for p in E1_PAGES]:
        res.drop()
        fd = os.open(DB, os.O_RDONLY)
        try:
            for p in seq:
                os.pread(fd, PAGE, (p - 1) * PAGE)
        finally:
            os.close(fd)
        got = sorted(q - seq[-1] for q in res.pages())
        print(f"{','.join(map(str, seq))}\t{len(got)}\t{got[0]}\t{got[-1]}")


def e2(res, tree):
    print()
    print("# E2: SQLite default settings, first M ops; resident page count measured vs each model")
    print("# jaccard = |measured & model| / |measured | model|")
    print("workload\tseed\tM\tmeasured\t" + "\t".join(MODELS) + "\t" + "\t".join(f"jaccard_{m}" for m in MODELS))
    for w in WORKLOADS:
        for s in SEEDS:
            keys = [int(l.split()[1]) for _, l in zip(range(M_MAX), open(ROOT / f"workloads/workload_{w.lower()}_{s}.txt"))]
            preds = {m: predicted([tree.path(k) for k in keys], [], m) for m in MODELS}
            con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
            assert con.execute("pragma mmap_size").fetchone()[0] == 0
            assert con.execute("pragma cache_size").fetchone()[0] == -2000
            con.execute("select count(*) from sqlite_master").fetchone()
            res.drop()
            for i, k in enumerate(keys, 1):
                con.execute("SELECT payload FROM items WHERE id = ?", (k,)).fetchall()
                if i in GRID:
                    got = res.pages()
                    row = [len(got)] + [len(preds[m][i - 1]) for m in preds]
                    jac = [len(got & preds[m][i - 1]) / len(got | preds[m][i - 1]) for m in preds]
                    print(f"{w}\t{s}\t{i}\t" + "\t".join(map(str, row)) + "\t" + "\t".join(f"{j:.2f}" for j in jac))
            con.close()


def main():
    require_bench_lock("r3_pread_probe.py")
    res = Residency(DB)
    tree = Tree(open(DB, "rb"))
    print(f"# kernel {os.uname().release}; read_ahead_kb {Path('/sys/block/nvme1n1/queue/read_ahead_kb').read_text().strip()}; "
          f"sqlite {sqlite3.sqlite_version}; db pages {res.npages}")
    e1(res)
    e2(res, tree)
    res.drop()


if __name__ == "__main__":
    main()
