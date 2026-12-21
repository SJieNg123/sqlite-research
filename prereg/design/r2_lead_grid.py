#!/usr/bin/env python3
"""Lambda L grid for R2's lead-L arms from #4's committed t_deliver (prereg preparation, not a registration).

  python3 -I prereg/design/r2_lead_grid.py [PRED_REV] [--json PATH]   (default 17927e6, r4-predictions)

Reads predictions/summary.txt at PRED_REV through git, section "t_deliver (us, seed mean; Lambda [lo, hi]...)",
and takes the interval [lo, hi] of each lead plan (Dump lead, Skel lead) per storage, memory and workload.
The rule (R2a draft, Decisions 3) is L in {0, 0.5, 1, 2} x t_deliver. The coverage rule (R3) asks for one L
below the smallest delivery time and one above the largest. A grid from one end e covers both when
0.5 e < lo and 2 e > hi. Taking e = hi does that iff hi / lo < 2. Otherwise no single end covers both,
and the grid is the union of the lo grid and the hi grid. Values in ms, rounded to 0.001 ms. No Lambda
timing is read: t_deliver is a model prediction.
--json also writes rule B's grid as {"source", "rule", "L_ms": {"<storage>/<mem>/<workload>/<plan>": [...]}},
the file deployment/lambda/r2/driver.py schedules the lead arms from.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FACTORS = (0.5, 1, 2)
INIT_LIMIT_MS = 10_000


def intervals(rev):
    text = subprocess.run(["git", "-C", str(ROOT), "show", f"{rev}:predictions/summary.txt"],
                          capture_output=True, text=True, check=True).stdout
    sec = text.split("# t_deliver (us, seed mean; Lambda [lo, hi]; seed range)", 1)[1].split("\n# ", 1)[0]
    out = {}
    for line in sec.splitlines():
        m = re.match(r"(\S+)/(m\d+)/([ABC])/(Dump|Skel) lead@1\*t_deliver\t\[([\d.]+), ([\d.]+)\]", line)
        if m:
            st, mem, w, plan, lo, hi = m.groups()
            out[(st, mem, w, plan)] = (float(lo) / 1000, float(hi) / 1000)
    return out


def grid(ends):
    return sorted({0.0} | {round(f * e, 3) for e in ends for f in FACTORS})


def main():
    args = sys.argv[1:]
    out_json = None
    if "--json" in args:
        i = args.index("--json")
        out_json = args[i + 1]
        del args[i:i + 2]
    rev = args[0] if args else "17927e6"
    iv = intervals(rev)
    if out_json:
        b_grid = {f"{st}/{mem}/{w}/{plan}": grid([hi] if hi / lo < 2 else [lo, hi])
                  for (st, mem, w, plan), (lo, hi) in sorted(iv.items())}
        with open(out_json, "w") as f:
            json.dump({"source": f"{rev}:predictions/summary.txt", "rule": "B", "L_ms": b_grid}, f, indent=1)
            f.write("\n")
    print(f"# t_deliver from {rev}:predictions/summary.txt; L in ms")
    print("storage/mem/workload/plan\tlo\thi\thi/lo\tA: hi only\tB: rule (hi if hi/lo < 2, else lo and hi)")
    extra_b = 0
    worst = 0.0
    for (st, mem, w, plan), (lo, hi) in sorted(iv.items()):
        a = grid([hi])
        b = grid([hi] if hi / lo < 2 else [lo, hi])
        extra_b += len(b) - len(a)
        worst = max(worst, max(b))
        print(f"{st}/{mem}/{w}/{plan}\t{lo:.3f}\t{hi:.3f}\t{hi / lo:.2f}\t{a}\t{b}")
    print(f"# option B adds {extra_b} L values over option A across the {len(iv)} (storage, memory, workload, plan) cells")
    print(f"# largest L in option B: {worst:.3f} ms; Lambda's on-demand init limit is {INIT_LIMIT_MS} ms, and init also reads the bundle, prepares the database and opens the handle")


if __name__ == "__main__":
    main()
