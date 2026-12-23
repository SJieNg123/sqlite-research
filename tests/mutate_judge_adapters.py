"""Apply each mutation of model/judge_adapters.py, run model/test_judge_adapters.py, restore. Every
mutation must make the tests fail, and the tests must pass without one.
Run from the repo root: python3 -I tests/mutate_judge_adapters.py"""
import subprocess
import sys

SCRIPT = "model/judge_adapters.py"
MUT = {
    "T is the query after M": ("float(t_end[M - 1])", "float(t_end[min(M, 99)])"),
    "T is cum_us at every M": ("float(t_end[M - 1])", 'float(rec["cum_us"])'),
    "a void pair's valid point is kept": ("if len(pts) == 2 and not any(reasons):", "if len(pts) == 2 and not all(reasons):"),
    "a point without its partner is kept": ("if len(pts) == 2 and not any(reasons):", "if not any(reasons):"),
    "valid is not checked against its parts": ("if bool(row.get(\"valid\")) != (not out):", "if False:"),
    "a retried invoke is valid": ('if row.get("retry_attempts") != 0:', "if False:"),
    "lead_grid.json's source is not checked": ('lead_grid.get("source") != LEAD_GRID_SOURCE', "False"),
    "a predicted lead plan lead_grid.json lacks is not refused": ("if set(ends) - set(grid):", "if False:"),
    "L = 0 is not x = 0": ('found = [("0", "")] if L == 0 else []', "found = []"),
    "lead_end names the other end": ('(("lo", lo), ("hi", hi))', '(("hi", lo), ("lo", hi))'),
    "an L two (x, end) give is not refused": ("if len(found) != 1:", "if not found:"),
    "an x lead_grid.json misses is not refused": ('if xs != {"0"} | {_x_name(f) for f in LEAD_FACTORS}:', "if False:"),
    "hybrid t_deliver is the fg delivery": ('td = fg_us if kind == "serial" else bg_us', 'td = fg_us if kind != "lead" else bg_us'),
    "lead rows carry fg_deliver_us": ('if kind in ("serial", "hybrid") else None', "if kind != BASELINE else None"),
    "the driver's plan is not checked": ('if p.get("plan") != want:', "if False:"),
    "m, dispatch and tmp_cold are not checked": (
        'if p.get("dispatch") != "plan" or p.get("m") != R2_M_MAX or p.get("tmp_cold") != R2_TMP_COLD[storage]:',
        "if False:"),
    "two code builds pass": ('if len({r.get("code_sha256") for r in rows.values()}) > 1:', "if False:"),
    "a point id twice passes": ("            if pid in rows:\n", "            if False:\n"),
    "a pair of two baselines passes": ("if len(pts) > 2 or (len(pts) == 2 and labels != [False, True]):", "if len(pts) > 2:"),
    "r2 cells are not checked against the predictions": (
        "    for M in GRIDS[\"lambda\"]:\n        cov.check(cell, plan, M)\n", "    for M in GRIDS[\"lambda\"]:\n"),
    "a short t_end_us passes": ("len(t_end) != R2_M_MAX or ", ""),
    "r3 warmup reps are kept": ('if r["warmup"] == "1":', "if False:"),
    "r3 void runs are kept": ('if r["valid"] != "1":', "if False:"),
    "r3 two valid attempts pass": ('if r["run"] in seen:', "if False:"),
    "r3 T is the next query": ("t[M], \"\", arm", "t[min(M + 1, 100)], \"\", arm"),
    "r3 config hash is not checked": ("if sha != R3_CONFIG_SHA12:", "if False:"),
    "r3 run id is not checked": ('if r["run"] != r3_run_id(w, seed, setting, config, arm, rep):', "if False:"),
    "r3 cut-short lines are read": ("if len(f) != len(head):", "if len(f) < 3:"),
    "r3 timeline header is not checked": ('if not rows or rows[0] != ["op_no", "t_end_ns"]:', "if not rows:"),
    "r3 hybrid has no fg delivery": ('(arm in R3_SERIAL or "hybrid" in arm)', "arm in R3_SERIAL"),
    "r3 serial t_deliver is the helper span": ("td = fg_us if arm in R3_SERIAL else bg_us", "td = bg_us"),
}


def tests():
    return subprocess.run([sys.executable, "-I", "model/test_judge_adapters.py"], capture_output=True, text=True)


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
