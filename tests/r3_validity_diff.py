#!/usr/bin/env python3
"""Judge the same runs with run_r3.validity at an old revision and in this working tree.

  python3 -I tests/r3_validity_diff.py OLD_REV [RUN_DIR ...]

Each RUN_DIR is a run_r3.py output directory (index.tsv, plans/, runs/, and the
r3_dispatch.json it ran with). Both sides get the same cfg: that directory's config with
lead_checked added (true for configuration a only, which the old code does not read) and any
key an older config lacks taken from the current config.
A synthetic sweep then covers every configuration and arm of config/r3_dispatch.json,
with helper_start and helper_wake missing, negative, zero, near and far from t0 - L.

Only an arm with L > 0 in a configuration without lead_checked may be judged differently, and
only in one direction: the old code voided it for its lead and the new code does not.
Every other difference, and any difference in the recorded lead, is a failure. Exit 1 on
a failure.
"""
import csv
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import run_r3 as new  # noqa: E402


def load_old(rev, where):
    src = subprocess.run(["git", "-C", str(ROOT), "show", f"{rev}:scripts/run_r3.py"],
                         capture_output=True, text=True, check=True).stdout
    path = where / "run_r3_old.py"
    path.write_text(src)
    spec = importlib.util.spec_from_file_location("run_r3_old", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def with_lead_checked(cfg):
    """cfg with lead_checked added; keys an older config lacks are taken from the current one."""
    cfg = json.loads(json.dumps(cfg))
    current = json.loads((ROOT / "config/r3_dispatch.json").read_text())
    for k, v in current.items():
        cfg.setdefault(k, v)
    for name, c in cfg["cpu_configs"].items():
        for k, v in current["cpu_configs"].get(name, current["cpu_configs"]["b100"]).items():
            c.setdefault(k, v)
        c["lead_checked"] = name == "a"
    return cfg


def may_differ(cfg, r):
    return int(r["arm"].get("bg_lead_us", 0)) > 0 and r["arm"].get("bg") and not cfg["cpu_configs"][r["config"]]["lead_checked"]


def compare(old, cfg, r, attempt, plans, rc, ra, label, stats):
    a = old.validity(cfg, r, attempt, plans, rc, ra)
    b = new.validity(cfg, r, attempt, plans, rc, ra)
    stats["n"] += 1
    if a == b:
        return
    allowed = (may_differ(cfg, r) and a[1:] == b[1:] and "lead" in a[0] and "lead" not in b[0]
               and [x for x in a[0] if x != "lead"] == [x for x in b[0] if x != "lead"])
    stats["changed" if allowed else "bad"] += 1
    if not allowed:
        print(f"FAIL {label}: old {a} new {b}")


def real_runs(old, run_dir, stats):
    cfg = with_lead_checked(json.loads((run_dir / "r3_dispatch.json").read_text()))
    arms = {a["name"]: a for a in new.expand_arms(cfg)}
    for row in csv.DictReader((run_dir / "index.tsv").read_text().splitlines(), delimiter="\t"):
        if row["arm"] not in arms or row["config"] not in cfg["cpu_configs"]:
            stats["skipped"] += 1
            continue
        r = {"arm": arms[row["arm"]], "config": row["config"]}
        attempt = run_dir / "runs" / row["run"] / f"attempt-{row['attempt']}"
        plans = run_dir / "plans" / f"{row['w']}-s{int(row['seed']):02d}"
        compare(old, cfg, r, attempt, plans, int(row["rc"]), row.get("read_ahead_kb") or "128",
                f"{run_dir.name}/{row['run']}", stats)


def synthetic(old, stats):
    cfg = with_lead_checked(json.loads((ROOT / "config/r3_dispatch.json").read_text()))
    for c in cfg["cpu_configs"].values():
        c["cpu_max"] = None
    with tempfile.TemporaryDirectory() as d:
        plans, attempt = Path(d) / "plans", Path(d) / "attempt-1"
        plans.mkdir()
        attempt.mkdir()
        sets = {"Skel": [4096], "Skel+10": [4096, 8192], "Dump": [4096, 8192, 12288], "Dump-Skel": [8192, 12288]}
        for name, offs in sets.items():
            (plans / f"{name}.csv").write_text("page_number,file_offset\n" + "".join(f"{o // 4096},{o}\n" for o in offs))
        (plans / "oracle.csv").write_text("op_no,rows_returned,bytes_returned\n1,1,100\n")
        (attempt / "timeline.csv").write_text("op_no,t_end_ns\n1,10\n")
        (attempt / "ops_head.csv").write_text(
            "op_no,op_type,target_id,rows_returned,bytes_returned,elapsed_ns,majflt_delta,minflt_delta\n1,read,5,1,100,9,0,0\n")
        cfg["timeline_ops"] = 1
        values = [None, -50_000_000, -5_011_000, -5_000_000, -2_011_000, -2_000_000, -1_990_000, -200_000, -40_000,
                  -11_000, -9_000, 0, 9_000, 11_000, 3_000_000]
        for config in cfg["cpu_configs"]:
            for arm in new.expand_arms(cfg):
                fg = len(sets[arm["fg"]]) if arm.get("fg") else 0
                bg = len(sets[arm["bg"]]) if arm.get("bg") else 0
                for start in values:
                    for wake in values:
                        line = "dispatch_ns fg_end=1"
                        line += "" if wake is None else f" helper_wake={wake}"
                        line += "" if start is None else f" helper_start={start}"
                        (attempt / "run-1.log").write_text(
                            "verify_cold_pct=0.0 resident=0/3\n"
                            f"dispatch fg_pages={fg} fg_calls=1 bg_pages={bg} bg_calls=1\n"
                            f"{line} helper_end=5 t0_minus_wake=0 fg_errors=0 bg_errors=0\n")
                        compare(old, cfg, {"arm": arm, "config": config}, attempt, plans, 0, "128",
                                f"synthetic {config}/{arm['name']} start={start} wake={wake}", stats)


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    with tempfile.TemporaryDirectory() as d:
        old = load_old(sys.argv[1], Path(d))
        for run_dir in map(Path, sys.argv[2:]):
            stats = dict(n=0, changed=0, bad=0, skipped=0)
            real_runs(old, run_dir, stats)
            print(f"{run_dir.name}: {stats['n']} runs judged, {stats['changed']} changed as allowed, "
                  f"{stats['bad']} failures, {stats['skipped']} skipped (arm or config not in its config)")
            bad = stats["bad"]
            if bad:
                return 1
        stats = dict(n=0, changed=0, bad=0, skipped=0)
        synthetic(old, stats)
        print(f"synthetic: {stats['n']} judgements, {stats['changed']} changed as allowed, {stats['bad']} failures")
        return 1 if stats["bad"] else 0


if __name__ == "__main__":
    sys.exit(main())
