"""Apply each mutation of model/judge_heldout.py, run model/test_judge_heldout.py and
model/test_judge_adapters.py, restore. Every mutation must make the tests fail, and the tests must
pass without one. Run from the repo root: python3 -I tests/mutate_judge_heldout.py"""
import subprocess
import sys

SCRIPT = "model/judge_heldout.py"
TESTS = ("model/test_judge_heldout.py", "model/test_judge_adapters.py")
MUT = {
    # statistics and dT (R4 判定規則, R4-judge 1, 2)
    "another bootstrap seed": ("BOOT_SEED = 20261223", "BOOT_SEED = 20261224"),
    "a point on the CI bound misses": ("stat.lo <= pred <= stat.hi", "stat.lo < pred < stat.hi"),
    "Lambda dT is the median within a seed": ("per_seed[uid][seed] = statistics.fmean(d)",
                                              "per_seed[uid][seed] = statistics.median(d)"),
    "workstation cum(M) is the mean over reps": ("per_seed[uid][seed] = (statistics.median(float(r[\"T_us\"]) for r in base)",
                                                 "per_seed[uid][seed] = (statistics.fmean(float(r[\"T_us\"]) for r in base)"),
    # t_deliver (R4-judge 3, 5, 6)
    "t_deliver is the mean over reps": ("med[seed] = statistics.median(vs)", "med[seed] = statistics.fmean(vs)"),
    "workstation t_deliver is judged": ('if rec["platform"] == "workstation":', "if False:"),
    "hybrid t_deliver is judged": ("if plan_kind(rec) == HYBRID:", "if False:"),
    "lead_actual stands in for dT": ('dT, dT_why = measure(entry.get("dT"))',
                                     'dT, dT_why = measure(entry.get("lead_actual", entry.get("dT")))'),
    # each L its own record (R4-judge 4)
    "two ends pool into one record": ('return f"{config_id}@{end}" if end else config_id', "return config_id"),
    "a record keeps one end only": ("for end, L in sorted((e, L) for L, (x, e) in got.items() if x == lx[1])]",
                                    "for end, L in sorted((e, L) for L, (x, e) in got.items() if x == lx[1])][:1]"),
    "an end without data is skipped": ('for r in records for u in units[r["config_id"]]]',
                                       'for r in records for u in units[r["config_id"]] if u[0] in measured or not u[1]]'),
    "an unknown end is accepted": ("known = {u for us in units.values() for u, _, _ in us}", "known = set(measured)"),
    "two ends in one pair pass": ("if len(base) > 1 or max(per_plan.values()) > 1:", "if len(base) > 1:"),
    "lead_end on a baseline or workstation row passes": (
        '(end and (plan == BASELINE or platform != "lambda"))', "False"),
    "M* pools the ends": ('series[row["prefix"], row["plan"], row["lead_end"]]', 'series[row["prefix"], row["plan"], ""]'),
    "the region drops the lo end": ('path = [r for r in rows_of[cell] if r["role"] == REQUEST_PATH]',
                                    'path = [r for r in rows_of[cell] if r["role"] == REQUEST_PATH and r["lead_end"] != "lo"]'),
    # lead_grid.json labels (moved from judge_adapters.py with lead_labels)
    "lead_grid.json's source is not checked": ('lead_grid.get("source") != LEAD_GRID_SOURCE', "False"),
    "a predicted lead plan lead_grid.json lacks is not refused": ("if set(ends) - set(grid):", "if False:"),
    "L = 0 is not x = 0": ('found = [("0", "")] if L == 0 else []', "found = []"),
    "lead_end names the other end": ('(("lo", lo), ("hi", hi))', '(("hi", lo), ("lo", hi))'),
    "an L two (x, end) give is not refused": ("if len(found) != 1:", "if not found:"),
    "an x lead_grid.json misses is not refused": ('if xs != {"0"} | {_x_name(f) for f in LEAD_FACTORS}:', "if False:"),
}


def tests():
    for t in TESTS:
        r = subprocess.run([sys.executable, "-I", t], capture_output=True, text=True)
        if r.returncode != 0:
            return r
    return r


def main():
    if tests().returncode != 0:
        sys.exit("the tests fail without any mutation, so a failure under a mutation would prove nothing")
    missed = 0
    for name, (old, new) in MUT.items():
        orig = open(SCRIPT).read()
        assert orig.count(old) == 1, (name, old)
        try:
            open(SCRIPT, "w").write(orig.replace(old, new))
            r = tests()
        finally:
            open(SCRIPT, "w").write(orig)
        tail = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else ""
        missed += r.returncode == 0
        print(f"{'MISSED' if r.returncode == 0 else 'caught'}  {name}: {tail}")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
