#!/usr/bin/env python3
"""Mechanism check for paper/main.tex section 3: one readahead(2) call over a file delivers how many pages?

Record only, not a timing measurement. It repeats what tools/pilot_whole_file_delivery.c measured
for its readahead_whole method (results/pilot_whole_file_delivery/): drop the file's pages with
posix_fadvise(DONTNEED), make one readahead(2) call over the range (default: the whole file),
and count the resident pages with mincore over an mmap of the file, right after the call and
again after 10 ms, 100 ms and 1 s, so a call that keeps loading after it returns is not
undercounted. The pilot found 32 pages for the 26,331-page test.db, the number section 3 quotes.

  scripts/bench_lock.sh python3 scripts/check_readahead.py <file> --out <records.jsonl> [--offset N] [--length N]

Prints one JSON line and appends it to --out. Fields: utc, path, size, page_size, offset, length,
pages_requested (the pages the range touches, up to the end of the file), cold_before (pages
resident after DONTNEED: always 0, since the check refuses a file that does not drop, such as one
another process maps or one on tmpfs), readahead_ret, pages_resident_0ms/10ms/100ms/1s,
pages_resident (the 1 s count), read_ahead_kb (of the device holding the file, "" when unknown),
kernel. Exit 0 unless a system call fails, the range is not inside the file, or the file is not cold;
then no record is written. Never point it at a database that is in use: it drops
that file's page cache.

It must run under scripts/bench_lock.sh (require_bench_lock) and pins itself with pin_runner.
"""
import argparse
import ctypes
import json
import os
import platform
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
DELAYS_MS = (0, 10, 100, 1000)
PROT_READ, MAP_SHARED = 1, 1
_libc = ctypes.CDLL(None, use_errno=True)
_libc.readahead.argtypes = [ctypes.c_int, ctypes.c_int64, ctypes.c_size_t]
_libc.mmap.restype = ctypes.c_void_p
_libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int64]
_libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
_libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p]


def _check(rc, what):
    if rc not in (0,):
        e = ctypes.get_errno()
        raise OSError(e, f"{what}: {os.strerror(e)}")


def device_read_ahead_kb(st_dev):
    """read_ahead_kb of the block device with this st_dev; for a partition, of its parent. "" if unknown."""
    d = Path(f"/sys/dev/block/{os.major(st_dev)}:{os.minor(st_dev)}").resolve()
    for p in (d, d.parent):
        try:
            return (p / "queue" / "read_ahead_kb").read_text().strip()
        except OSError:
            continue
    return ""


def readahead(fd, offset, length):
    return _libc.readahead(fd, offset, length)


class NotCold(Exception):
    """Pages of the file stay resident after DONTNEED, so a count would not be what the call delivered."""


def check(path, offset=0, length=None, delays_ms=DELAYS_MS):
    fd = os.open(path, os.O_RDONLY)
    try:
        st = os.fstat(fd)
        page = os.sysconf("SC_PAGE_SIZE")
        npages = (st.st_size + page - 1) // page
        if length is None:
            length = st.st_size - offset
        if not 0 <= offset < st.st_size or length <= 0:
            raise ValueError(f"the range offset {offset} length {length} is not inside the {st.st_size}-byte file")
        end = min(offset + length, st.st_size)
        requested = (end - 1) // page - offset // page + 1
        addr = _libc.mmap(None, st.st_size, PROT_READ, MAP_SHARED, fd, 0)
        if addr in (None, ctypes.c_void_p(-1).value):
            raise OSError(ctypes.get_errno(), "mmap")
        vec = ctypes.create_string_buffer(npages)

        def resident():
            _check(_libc.mincore(addr, st.st_size, vec), "mincore")
            return sum(b & 1 for b in vec.raw)
        try:
            for _ in range(5):
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                cold = resident()
                if cold == 0:
                    break
                time.sleep(0.01)
            if cold:
                raise NotCold(f"{cold} pages of {path} stay resident after DONTNEED (another process maps them, "
                              f"or they cannot be dropped): not cold, no record")
            ret = readahead(fd, offset, length)
            _check(ret, "readahead")
            t0, counts = time.monotonic(), []
            for d in delays_ms:
                time.sleep(max(0.0, t0 + d / 1000 - time.monotonic()))
                counts.append(resident())
        finally:
            _libc.munmap(addr, st.st_size)
    finally:
        os.close(fd)
    rec = {"utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "path": str(path), "size": st.st_size,
           "page_size": page, "offset": offset, "length": length,
           "pages_requested": requested, "cold_before": cold, "readahead_ret": ret}
    rec.update({f"pages_resident_{d}ms" if d < 1000 else "pages_resident_1s": n for d, n in zip(delays_ms, counts)})
    rec.update(pages_resident=counts[-1], read_ahead_kb=device_read_ahead_kb(st.st_dev), kernel=platform.release())
    return rec


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("file")
    ap.add_argument("--out", required=True)
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--length", type=int)
    a = ap.parse_args(argv)
    from bench_lock_held import require_bench_lock
    from cpu_guard import pin_runner
    require_bench_lock("check_readahead.py")
    pin_runner(set())
    try:
        rec = check(a.file, a.offset, a.length)
    except (OSError, ValueError, NotCold) as e:
        sys.exit(f"check_readahead: {e}")
    line = json.dumps(rec)
    print(line)
    with open(a.out, "a") as f:
        f.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
