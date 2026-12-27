#!/usr/bin/env python3
"""Summarize the cpu_guard fields of one LG1 period directory, without reading any latency column.

usage: lg1_guard_summary.py <period dir>  (writes TSV to stdout)

Groups: run_r3 rows (seedNN/r3/index.tsv) by seed and CPU configuration; run_experiment rows
(guard_records.tsv) by seed and the directory under the seed. What a void invocation wrote
(<period dir>/void/, LG1-amend2 a) is left out. Rows: group, field, stat, value.
"""
import csv
import glob
import os
import sys
from collections import Counter, defaultdict

CATEGORICAL = ("outcome", "valid", "void_reasons", "guard_mode", "affinity_ok", "runner_cpus",
               "void_reason", "load_retry", "rc", "attempt")
NUMERIC = ("res_before_rq_ms", "res_before_stat_ms", "res_during_rq_ms", "res_during_stat_ms",
           "waited_s", "memavail_kb_before")


def quantile(sorted_values, q):
    return sorted_values[min(len(sorted_values) - 1, int(q * len(sorted_values)))]


def groups(period):
    out = defaultdict(list)
    for path in sorted(glob.glob(os.path.join(period, "seed*", "r3", "index.tsv"))):
        seed = path.split(os.sep)[-3]
        for row in csv.DictReader(open(path), delimiter="\t"):
            out[f"C1 {seed} config={row['config']}"].append(row)
    for path in sorted(glob.glob(os.path.join(period, "**", "guard_records.tsv"), recursive=True)):
        rel = os.path.relpath(path, period).split(os.sep)
        if rel[0] == "void":
            continue
        out[f"run_experiment {rel[0]}/{rel[1]}"].extend(csv.DictReader(open(path), delimiter="\t"))
    return out


def main(period):
    w = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
    w.writerow(("group", "field", "stat", "value"))
    for name, rows in sorted(groups(period).items()):
        w.writerow((name, "rows", "n", len(rows)))
        for field in CATEGORICAL:
            if field in rows[0]:
                for value, n in sorted(Counter(r[field] for r in rows).items()):
                    w.writerow((name, field, value or "(empty)", n))
        for field in NUMERIC:
            values = sorted(float(r[field]) for r in rows if r.get(field) not in (None, "", "NA", "nan"))
            if values:
                for stat, v in (("min", values[0]), ("p50", quantile(values, 0.5)),
                                ("p99", quantile(values, 0.99)), ("max", values[-1])):
                    w.writerow((name, field, stat, f"{v:.3f}"))


if __name__ == "__main__":
    main(sys.argv[1])
