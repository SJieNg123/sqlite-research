"""Distinct squashfs blocks each frozen unified_v7 prefetch set touches.

Design-time calculation from hotset file offsets only; reads no Lambda data.
squashfs compresses each file in blocks aligned to the file start, so a cold
read of one page decompresses its whole block. Lambda's block size is not
verified, so 1 MB (the documented maximum) and 128 KB (mksquashfs default)
are both reported.

Usage: python3 -I prereg/design/squashfs_blocks.py [results/unified_v7]
"""
import csv
import glob
import statistics
import sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else "results/unified_v7"
SETS = {"Skel": "2d", "Skel+10": "2e_K10", "Dump-N": None, "Dump": "2f_slru"}
DUMP_N = {"A": "2f_top28", "B": "2f_top28", "C": "2f_top14"}
BLOCK_SHIFTS = {"1MB": 20, "128KB": 17}

print("workload\tlabel\tseeds\tpages\t" + "\t".join(f"blocks_{k}(min/median/max)" for k in BLOCK_SHIFTS))
for w in "ABC":
    for label, stem in SETS.items():
        stem = stem or DUMP_N[w]
        files = sorted(glob.glob(f"{ROOT}/seed*/main/work/hotset_{w}_orig_{stem}.csv"))
        offsets = [[int(r["file_offset"]) for r in csv.DictReader(open(f))] for f in files]
        pages = sorted({len(o) for o in offsets})
        cols = []
        for shift in BLOCK_SHIFTS.values():
            n = [len({x >> shift for x in o}) for o in offsets]
            cols.append(f"{min(n)}/{statistics.median(n)}/{max(n)}")
        print(f"{w}\t{label}\t{len(files)}\t{pages[0]}-{pages[-1]}\t" + "\t".join(cols))
