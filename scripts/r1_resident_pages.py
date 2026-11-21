#!/usr/bin/env python3
"""List the DB pages resident just before the probe in R1b hot-arm runs.

Descriptive follow-up, not pre-registered. Reads results/ only; writes nothing.

Source per run: the harness log's "after madvise resident range[i]=a-b" lines.
In --reset cgroup-pressure mode no madvise is applied; that line is the mincore
snapshot taken after the last idle and right before the probe
(benchmark_harness.c:2423). The script cross-checks its page count against the
same run's "layer_residency point=after-reset" line.

Usage: python3 -I scripts/r1_resident_pages.py <results-dir> [level ...]
"""
import csv
import glob
import os
import re
import sys

PAGE = 4096
WINDOW = 64 * 1024  # "within 64 KB of page 1": page starts at file offset < 65536, so pgno <= 16

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLASSIFY = os.path.join(ROOT, "pipeline/preparation/layout_rewriter/runs/classify_before.csv")


def page_types():
    with open(CLASSIFY, newline="") as f:
        return {int(r["page_number"]): r["page_type"] for r in csv.DictReader(f)}


def parse_run(log_path):
    text = open(log_path).read()
    ranges = re.findall(r"^after madvise resident range\[\d+\]=(\d+)-(\d+)$", text, re.M)
    count = re.search(r"^resident SQLite pages after madvise:\s+(\d+)/", text, re.M)
    layer = re.search(r"^layer_residency point=after-reset .*?root=(\d+)/\d+ interior=(\d+)/\d+ "
                      r"path_interior=\d+/\d+ leaf=(\d+)/\d+", text, re.M)
    roots = re.search(r"^layer_map roots=\d+ .*items_root=(\d+)", text, re.M)
    pages = [p for a, b in ranges for p in range(int(a), int(b) + 1)]
    assert count and int(count.group(1)) == len(pages), f"{log_path}: range lines do not add up"
    assert layer and sum(map(int, layer.groups())) == len(pages), f"{log_path}: after-reset layers disagree"
    return pages, layer.groups()


def main():
    res = sys.argv[1]
    levels = sys.argv[2:] or ["0.5", "0.1"]
    types = page_types()
    print("| run | resident pgnos | count | after-reset root/interior/leaf | all within 64 KB of page 1 (pgno <= 16) |")
    print("|---|---|---|---|---|")
    union = set()
    for lv in levels:
        runs = sorted(glob.glob(os.path.join(res, f"R1b/hot-A-r{lv}-s*")),
                      key=lambda d: int(d.rsplit("-s", 1)[1]))
        for d in runs:
            logs = sorted(glob.glob(os.path.join(d, "attempt-*", "run-*.log")))
            assert len(logs) == 1, f"{d}: expected one attempt, found {len(logs)}"
            pages, layers = parse_run(logs[0])
            union.update(pages)
            within = all((p - 1) * PAGE < WINDOW for p in pages)
            shown = ", ".join(map(str, pages))
            print(f"| {os.path.basename(d)} | {shown} | {len(pages)} | {'/'.join(layers)} | {'yes' if within else 'NO'} |")
    print()
    print("| pgno | file offset | page type (classify_before.csv) | within 64 KB of page 1 |")
    print("|---|---|---|---|")
    for p in sorted(union):
        off = (p - 1) * PAGE
        print(f"| {p} | {off} | {types.get(p, '?')} | {'yes' if off < WINDOW else 'no'} |")


if __name__ == "__main__":
    main()
