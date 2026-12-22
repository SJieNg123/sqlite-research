"""Apply each mutation of the final-batch plan, entry script, manifest loader and run_r1.sh, run
the tests, restore. Every mutation must make the tests fail.
Run from the repo root: python3 -I tests/mutate_final_batch.py [substring of a mutation name]
A mutation edits a file of the checkout in place, so one checkout runs one copy of this script.
MUTATE_SHARD=i/n takes every n-th chosen mutation from the i-th (0-based), to run the table in
n worktrees of one commit at once."""
import os
import subprocess
import sys

PLAN, ENTRY, MAN, R1, COV = ("tools/final_batch_plan.py", "scripts/final_batch.py", "tools/results_manifest.py",
                             "scripts/run_r1.sh", "tools/final_batch_coverage.py")
HOT = "tools/final_batch_hotsets.py"
T_PLAN, T_ENTRY, T_MAN, T_COV = ("tests.test_final_batch_plan", "tests.test_final_batch_entry",
                                 "tests.test_final_batch_manifest", "tests.test_final_batch_coverage")
T_HOT = "tests.test_final_batch_hotsets"
REP, T_REP = "tools/repoint_manifest.py", "tests.test_repoint_manifest"
R3A, T_R3A = "scripts/r3_analysis.py", "tests.test_r3_analysis"
AGE, RA, T_MAC = "scripts/aging_paper_macros.py", "scripts/readahead_paper_macros.py", "tests.test_paper_macros"
RX, RY, CH, TM, FRZ = "run_experiment.py", "run_experiment_ycsb.py", "churn.py", "strategies/learned/train_markov.py", "scripts/frozen_hotsets.py"
H2H, H2M = "tools/native_headtohead.sh", "tools/native_headtohead_multi.sh"
T_FRZ, T_H2H = "tests.test_frozen_hotsets", "tests.test_native_headtohead"
T_DB = "tests.test_final_batch_entry.Databases"
T_FH = "tests.test_final_batch_entry.FrozenHotsets tests.test_final_batch_entry.DeliveredHotsets"      # the entry tests of the frozen hotsets
T_VOID, T_WHOLE, T_GEN = "tests.test_final_batch_entry.VoidBlocks", "tests.test_final_batch_entry.WholeBatch", "tests.test_frozen_hotsets.Generation"
R3, LEAVES, INP, T_INP = "scripts/run_r3.py", "strategies/access/runs/gen_hotleaves.py", "audit/final_batch_inputs.py", "tests.test_final_batch_inputs"
MUT = {
    "r3: lower includes a CI that ends on the margin": (R3A, T_R3A, "    if hi < -MARGIN:", "    if hi <= -MARGIN:"),
    "r3: higher includes a CI that starts on the margin": (R3A, T_R3A, "    if lo > MARGIN:", "    if lo >= MARGIN:"),
    "r3: equivalent includes a CI that touches the margin": (R3A, T_R3A, "    if -MARGIN < lo and hi < MARGIN:", "    if -MARGIN <= lo and hi <= MARGIN:"),
    "r3: equivalent looks at one end": (R3A, T_R3A, "    if -MARGIN < lo and hi < MARGIN:", "    if hi < MARGIN:"),
    "r3: the margin is 0.05": (R3A, T_R3A, "MARGIN = 0.10", "MARGIN = 0.05"),
    "r3: warmup reps are read": (R3A, T_R3A, '                if row["warmup"] == "1":\n                    continue\n', ""),
    "r3: void runs are read": (R3A, T_R3A, '    return row["rc"] == "0" and row["valid"] == "1"', '    return row["rc"] == "0"'),
    "r3: a failed harness counts": (R3A, T_R3A, '    return row["rc"] == "0" and row["valid"] == "1"', '    return row["valid"] == "1" or row["void_reasons"] == "rc"'),
    "r3: the first attempt of a run is read, not the last": (R3A, T_R3A, "                last[key] = dict(row,", "                last.setdefault(key, {}) or last.__setitem__(key, dict(row,"),
    "r3: reps are averaged": (R3A, T_R3A, "{seed: [statistics.median(col) for col in zip(*rs)]", "{seed: [statistics.mean(col) for col in zip(*rs)]"),
    "r3: R is the median over instances": (R3A, T_R3A, "mean, (lo, hi) = sum(rs) / len(rs), bootstrap_ci(rs)", "mean, (lo, hi) = statistics.median(rs), bootstrap_ci(rs)"),
    "r3: the swap point is the first lower M": (R3A, T_R3A, '        if verdicts[m] != "lower":\n            break\n', '        if verdicts[m] != "lower":\n            continue\n'),
    "r3: the swap point is the largest lower M": (R3A, T_R3A, "    for m in sorted(grid, reverse=True):", "    for m in sorted(grid, reverse=True)[:1]:"),
    "r3: the prediction's sign is turned": (R3A, T_R3A, "lo, hi = (q[0] - p[1]) / t, (q[1] - p[0]) / t", "lo, hi = (p[0] - q[1]) / t, (p[1] - q[0]) / t"),
    "r3: the ref's dT is left out of the prediction": (R3A, T_R3A, '    q = (0.0, 0.0) if ref == "baseline" else pred.get(cell + (ref, m))', "    q = (0.0, 0.0)"),
    "r3: the prediction is scaled by the mean time": (R3A, T_R3A, "    t = statistics.median(ref_cum)", "    t = statistics.mean(ref_cum)"),
    "r3: the prediction is scaled by the arm's time": (R3A, T_R3A, "    ref_cum = [seed[m - 1] for seed in med.get(cell + (ref,), {}).values()]", "    ref_cum = [seed[m - 1] for seed in med.get(cell + (arm,), {}).values()]"),
    "r3: an interval takes the class of its low end": (R3A, T_R3A, '    cls = classes.pop() if len(classes) == 1 else "undetermined (model)"', "    cls = sorted(classes)[0]"),
    "r3: a prediction on the margin is equivalent": (R3A, T_R3A, 'else "equivalent" if abs(r) < MARGIN else "edge"', 'else "equivalent"'),
    "r3: an undetermined measurement is compared": (R3A, T_R3A, '    if measured in ("undetermined", "no verdict"):\n        return "undetermined"\n', ""),
    "r3: Lambda's predictions are read": (R3A, T_R3A, '        if r["platform"] != "workstation":\n            continue\n', ""),
    "r3: another configuration's runs are accepted": (R3A, T_R3A, '        if (d / "r3_dispatch.json").read_bytes() != config_bytes:', "        if False:"),
    "r3: an incomplete batch is analysed": (R3A, T_R3A, "    if set(last) != want:", "    if False:"),
    "r3: a short timeline is accepted": (R3A, T_R3A, "    if len(t) < ops:", "    if False:"),
    "r3: cum is read one query late": (R3A, T_R3A, "    return t[:ops]", "    return t[1:ops] + t[-1:]"),
    "r3: missing predictions are ignored": (R3A, T_R3A, "    except FileNotFoundError:\n        raise Stop", "    except FileNotFoundError:\n        return {}\n        raise Stop"),
    "r3: the bootstrap uses another seed": (R3A, T_R3A, "BOOT_N, BOOT_SEED, ALPHA = 10000, 42, 0.05", "BOOT_N, BOOT_SEED, ALPHA = 10000, 43, 0.05"),
    "r3: a 90% interval": (R3A, T_R3A, "BOOT_N, BOOT_SEED, ALPHA = 10000, 42, 0.05", "BOOT_N, BOOT_SEED, ALPHA = 10000, 42, 0.10"),
    "r3: an absent manifest entry is an error": (R3A, T_R3A, '    if "r3" not in results_manifest.load(root):', '    if False:'),
    "r3: void runs are not counted": (R3A, T_R3A, "                    bad = [row for row in mine if not is_valid(row)]", "                    bad = []"),
    "aging: the reduction is rounded half to even": (AGE, T_MAC, "Decimal(1), rounding=ROUND_HALF_UP", "Decimal(1), rounding='ROUND_HALF_EVEN'"),
    "aging: the baseline of the first checkpoint is used": (AGE, T_MAC, '/ mean((w, ck, "baseline")))', '/ mean((w, 0, "baseline")))'),
    "aging: an incomplete cell is accepted": (AGE, T_MAC, "        assert len(cells.get(k, ())) == len(SEEDS)", "        assert True or len(cells.get(k, ())) == len(SEEDS)"),
    "aging: the end is the second checkpoint": (AGE, T_MAC, '    last = {w: max(c for ww, c, _ in cells if ww == w) for w in ("YD", "YE")}', '    last = {w: 1 for w in ("YD", "YE")}'),
    "aging: the largest departure is the size of the end drift": (AGE, T_MAC, "    return max(abs(x - r[0]) for x in r), r[last] - r[0]", "    return abs(r[last] - r[0]), r[last] - r[0]"),
    "aging: the departure is signed": (AGE, T_MAC, "    return max(abs(x - r[0]) for x in r), r[last] - r[0]", "    return max(x - r[0] for x in r), r[last] - r[0]"),
    "aging: the departure is from the second checkpoint": (AGE, T_MAC, "    return max(abs(x - r[0]) for x in r), r[last] - r[0]", "    return max(abs(x - r[1]) for x in r), r[last] - r[0]"),
    "aging: the end drift's sign is turned": (AGE, T_MAC, "    return max(abs(x - r[0]) for x in r), r[last] - r[0]", "    return max(abs(x - r[0]) for x in r), r[0] - r[last]"),
    "aging: the end drift stops at the second checkpoint": (AGE, T_MAC, "    return max(abs(x - r[0]) for x in r), r[last] - r[0]", "    return max(abs(x - r[0]) for x in r), r[1] - r[0]"),
    "aging: points are rounded half to even": (AGE, T_MAC, 'quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)', 'quantize(Decimal("0.1"), rounding="ROUND_HALF_EVEN")'),
    "aging: points are whole numbers": (AGE, T_MAC, 'quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)', 'quantize(Decimal("1"), rounding=ROUND_HALF_UP)'),
    "aging: a negative zero is printed": (AGE, T_MAC, "    return str(abs(d) if d == 0 else d)", "    return str(d)"),
    "aging: the two sets are swapped": (AGE, T_MAC, 'SETS = {"SkelTen": "2e_K10_static", "SkelNinetyTwo": "layers_92_static"}', 'SETS = {"SkelTen": "layers_92_static", "SkelNinetyTwo": "2e_K10_static"}'),
    "aging: Short-Scan's statistics are Latest's": (AGE, T_MAC, 'WORKLOADS = {"Latest": "YD", "Scan": "YE"}', 'WORKLOADS = {"Latest": "YD", "Scan": "YD"}'),
    "aging: the stability statistics come from the rounded reductions": (AGE, T_MAC, "    r = [reduction(cells, w, ck, strategy) for ck in range(last + 1)]", "    r = [float(pct(reduction(cells, w, ck, strategy))) for ck in range(last + 1)]"),
    "readahead: disagreeing records are accepted": (RA, T_MAC, "    if len(pages) != 1:", "    if False:"),
    "readahead: one record is enough": (RA, T_MAC, "    if len(records) < 2:", "    if len(records) < 1:"),
    "readahead: a partial range is accepted": (RA, T_MAC, 'if r["offset"] != 0 or r["length"] != r["size"] or r["cold_before"] != 0:', 'if r["offset"] != 0 or r["cold_before"] != 0:'),
    "readahead: a warm file is accepted": (RA, T_MAC, 'if r["offset"] != 0 or r["length"] != r["size"] or r["cold_before"] != 0:', 'if r["offset"] != 0 or r["length"] != r["size"]:'),
    "readahead: the pilot wins over the check": (RA, T_MAC, 'for n in ("readahead", "readahead_pilot")', 'for n in ("readahead_pilot", "readahead")'),
    "readahead: the pilot's fadvise row is read": (RA, T_MAC, '    row = [r for r in rows if r[:1] == ["readahead_whole"]]', '    row = [r for r in rows if r[:1] == ["fadvise_whole"]]'),
    "readahead: the pilot's count right after the call is read": (RA, T_MAC, 'header.index("res@1s")', 'header.index("res@0")'),
    "repoint: main and final-batch are accepted": (REP, T_REP, "    if r.stdout.strip() in PROTECTED:", "    if False:"),
    "repoint: a detached HEAD is accepted": (REP, T_REP, '    if r.returncode != 0:\n        raise Refused("HEAD is detached', '    if False:\n        raise Refused("HEAD is detached'),
    "repoint: a directory without its readers' files is accepted": (REP, T_REP, "        if have < n:", "        if False:"),
    "repoint: the old entry is dropped": (REP, T_REP, '            out[f"pre_final_{name}"] = old\n', ""),
    "repoint: an earlier kept entry is overwritten": (REP, T_REP, '            if f"pre_final_{name}" in entries:', "            if False:"),
    "repoint: the names that can move do, beside one that cannot": (REP, T_REP, '    if bad:\n        raise Refused("nothing was changed', '    if bad and len(bad) == len(names):\n        raise Refused("nothing was changed'),
    "repoint: --dry-run writes": (REP, T_REP, "    if a.dry_run or not moved:", "    if not moved:"),
    "repoint: the new entry keeps the old build sha": (REP, T_REP, '"build_sha": final["build_sha"], "batch": final["batch"],', '"build_sha": (old or final)["build_sha"], "batch": final["batch"],'),
    "repoint: a name outside the table is ignored": (REP, T_REP, '            bad.append(f"{name}: not a name this tool moves', '            (f"{name}: not a name this tool moves'),
    "entry: the frozen hotsets are not checked before the lock": (ENTRY, T_FH, "    frozen_hotsets(plan)                    # before", "    pass                    # before"),
    "entry: a block does not check the frozen hotsets at its start": (ENTRY, T_FH, "    try:\n        hotsets = frozen_hotsets(plan)\n    except Refused as e:\n        bad.append(str(e))\n", "    hotsets = H.load(ROOT)\n"),
    "entry: an invocation that delivered other hotsets passes": (ENTRY, T_FH, "        if rc != 0 or wrong:", "        if rc != 0:"),
    "entry: the delivered hotsets are not recorded": (ENTRY, T_FH, '"outdir": inv.outdir, "hotsets": delivered,', '"outdir": inv.outdir, "hotsets": {},'),
    "entry: the hotset list is not part of batch.json": (ENTRY, T_FH, '                "hotsets_sha256": sha256(ROOT / H.LIST)}', "                }"),
    "entry: finalize does not stage the R1 run logs": (ENTRY, T_ENTRY, """        subprocess.run(["git", "-C", str(ROOT), "add", "-f", "--", *logs[i:i + 500]], check=True)\n""", "        pass\n"),
    "entry: finalize stages every R1 log": (ENTRY, T_ENTRY, '.glob("*/attempt-*/run-*.log"))', '.glob("*/attempt-*/*.log"))'),
    "entry: finalize stages every file of the R1 runs": (ENTRY, T_ENTRY, '.glob("*/attempt-*/run-*.log"))', '.glob("*/attempt-*/*"))'),
    "entry: finalize stages the R1 logs of every attempt": (ENTRY, T_ENTRY, 'for p in (batch.done_attempt(seed) / "r1" / "R1a").glob(', 'for a in batch.attempts(seed) for p in (a / "r1" / "R1a").glob('),
    "hotsets: a page list need not be the prediction commit's": (HOT, T_FH, "    if moved:\n", "    if False:\n"),
    "hotsets: a prediction commit that is not in the repository passes": (HOT, T_FH, 'f"{commit}^{{commit}}"], capture_output=True).returncode != 0:', 'f"{commit}^{{commit}}"], capture_output=True).returncode == -1:'),
    "hotsets: the list names another prediction commit": (HOT, T_HOT, 'PREDICTION_COMMIT = "17927e6c', 'PREDICTION_COMMIT = "b65ebd0c'),
    "hotsets: run_r3 may read a page list the predictions did not": (HOT, T_FH, "    if outside:\n", "    if False:\n"),
    "hotsets: a missing file passes": (HOT, T_FH, "        if not p.is_file():\n            bad.append", "        if not p.is_file():\n            continue\n            bad.append"),
    "hotsets: a file with other bytes passes": (HOT, T_FH, "        elif sha256(p) != digest:", "        elif False:"),
    "hotsets: a hotset that was not delivered passes": (HOT, T_FH, '    bad += [f"{f} was not delivered" for f in sorted(set(want) - set(found))]\n', ""),
    "hotsets: a delivered hotset outside the list passes": (HOT, T_FH, '    bad += [f"{f} is not a frozen hotset" for f in sorted(set(found) - set(want))]\n', ""),
    "hotsets: a delivered hotset with other bytes passes": (HOT, T_FH, "if found[f] != want[f]]", "if False]"),
    "hotsets: the list need not hold what the runners read": (HOT, T_FH, "    if diff:\n        raise HotsetError(f\"the plan's runners", "    if False:\n        raise HotsetError(f\"the plan's runners"),
    "hotsets: a list for another plan passes": (HOT, T_FH, 'diff = sorted(set(lst["delivered"]) ^ set(want)) or sorted(', 'diff = set(lst["delivered"]) >= set(want) and sorted('),
    "hotsets: the store files are not checked": (HOT, T_FH, "           if not F.store_path(d, root).is_file() or sha256(F.store_path(d, root)) != d]", "           if False]"),
    "hotsets: a missing store file passes": (HOT, T_FH, "           if not F.store_path(d, root).is_file() or sha256(F.store_path(d, root)) != d]", "           if F.store_path(d, root).is_file() and sha256(F.store_path(d, root)) != d]"),
    "hotsets: a store file with other bytes passes": (HOT, T_FH, "           if not F.store_path(d, root).is_file() or sha256(F.store_path(d, root)) != d]", "           if not F.store_path(d, root).is_file()]"),
    "hotsets: family A need not deliver the prediction path": (HOT, T_FH, "        elif a != digest:", "        elif False:"),
    "hotsets: the head-to-head hotsets are not frozen": (HOT, T_FH, '    if inv.runner == "ycsb":\n        return set().union', '    if inv.runner == "ycsb-":\n        return set().union'),
    "hotsets: the aging t0 hotsets are not frozen": (HOT, T_FH, '    if inv.runner == "aging":\n        return {', '    if inv.runner == "aging-":\n        return {'),
    "hotsets: the baseline's reference list is not frozen": (HOT, T_HOT, 'f"{prefix}work/refhotset_{c.db}.csv" if c.strategy == "baseline" else', 'f"{prefix}work/hotset_{c.workload}_{c.db}_{c.strategy}.csv" if c.strategy == "baseline" else'),
    "hotsets: only hotsets directly in the output directory are seen": (HOT, T_FH, "for p in sorted(out.rglob(pat))", 'for p in sorted(out.glob("work/" + pat))'),
    "hotsets: the aging runner's hotset files are not looked at": (HOT, T_FH, 'HOTSET_FILES = ("hotset_*.csv", "refhotset_*.csv", "aging_2e_*.csv", "aging_l92_*.csv")', 'HOTSET_FILES = ("hotset_*.csv", "refhotset_*.csv")'),
    "hotsets: the list's own prediction commit is trusted": (HOT, T_HOT, "    if commit != PREDICTION_COMMIT:", "    if False:"),
    "hotsets: the list's own set of prediction paths is trusted": (HOT, T_HOT, '    if set(lst["prediction_path"]) != PREDICTION_PATHS:', "    if False:"),
    "hotsets: the entry check trusts the list's prediction commit": (HOT, T_FH, "    if commit != PREDICTION_COMMIT:", "    if False:"),
    "hotsets: the entry check trusts the list's prediction paths": (HOT, T_FH, '    if set(lst["prediction_path"]) != PREDICTION_PATHS:', "    if False:"),
    "hotsets: a store file the list does not name passes": (HOT, T_FH, "if p.name not in named]", "if False]"),
    "hotsets: run_r3's page lists are not frozen": (HOT, T_FH, '    if inv.runner == "run_r3":\n        return set(r3_plans', '    if inv.runner == "run_r3-":\n        return set(r3_plans'),
    "hotsets: run_r3's page lists are not looked at after it ran": (HOT, T_FH, 'files += [p for p in sorted(out.glob("plans/*/*.csv")) if p.name != "oracle.csv"]', "files += []"),
    "hotsets: run_r3 need not deliver the prediction path": (HOT, T_FH, 'if src and lst["delivered"][inv.id][f] != lst["prediction_path"][src]]', "if False]"),
    "hotsets: the list says run_r3 derives nothing": (HOT, T_HOT, 'R3_DERIVED = ("Dump-Skel", "union")', "R3_DERIVED = ()"),
    "frozen: run_r3 builds its page lists in the batch": (R3, T_GEN, "    if frozen_hotsets.active():      # the final batch: the frozen files, at the paths built ones have", "    if False:"),
    "frozen: run_r3 builds Dump-Skel and union in the batch": (R3, T_FRZ, 'for name in (*cfg["plans"], "Dump-Skel", "union"):', 'for name in (*cfg["plans"],):'),
    "frozen: FROZEN_HOTSETS reaches the harness, in the proof": (FRZ, T_FRZ, "(os.environ.pop(ENV_ID, None), os.environ.pop(ENV_OUT, None))", "(os.environ.get(ENV_ID), os.environ.get(ENV_OUT))"),
    "frozen: FROZEN_HOTSETS reaches the harness and, from the caller, a runner that reads none": (FRZ, T_WHOLE, "(os.environ.pop(ENV_ID, None), os.environ.pop(ENV_OUT, None))", "(os.environ.get(ENV_ID), os.environ.get(ENV_OUT))"),
    "frozen: FROZEN_HOTSETS_OUT reaches the harness": (FRZ, T_GEN, "(os.environ.pop(ENV_ID, None), os.environ.pop(ENV_OUT, None))", "(os.environ.pop(ENV_ID, None), os.environ.get(ENV_OUT))"),
    "frozen: a second copy of the module is off the frozen hotsets": (FRZ, T_GEN, '_ID, _OUT = sys.modules.setdefault("frozen_hotsets claim", (', '_ID, _OUT = (lambda k, v: v)("frozen_hotsets claim", ('),
    "frozen: gen_hotleaves.py generates on the frozen hotsets": (LEAVES, T_GEN, 'frozen_hotsets.no_generation("gen_hotleaves.py")\n', ""),
    "entry: a tracked file that changed is not noticed": (ENTRY, T_VOID, '    if changed:\n        out.append(f"tracked files changed', '    if False:\n        out.append(f"tracked files changed'),
    "entry: the hotset list is not compared with batch.json": (ENTRY, T_VOID, '    if state.get("hotsets_sha256") != batch["hotsets_sha256"]:', "    if False:"),
    "entry: finalize does not look at the worktree": (ENTRY, T_VOID, '    if bad:\n        raise Refused("the worktree is not', '    if False:\n        raise Refused("the worktree is not'),
    "entry: finalize takes the files it wrote and staged for changes": (ENTRY, T_ENTRY, "    if finalize_of is None:\n        return lines\n", "    return lines\n"),
    "entry: finalize overlooks any staged file": (ENTRY, T_VOID, 'if not (l[:2] == "A " and l[3:] in staged)', 'if not (l[:2] == "A ")'),
    "entry: finalize overlooks any modified file": (ENTRY, T_VOID, 'and not (l[:2] == " M" and wrote.get(l[3:]) == sha256(root / l[3:]))]', 'and not (l[:2] == " M")]'),
    "entry: finalize overlooks any staged R1 run log": (ENTRY, T_WHOLE, 'if not (l[:2] == "A " and l[3:] in staged)', 'if not (l[:2] == "A " and re.search(r"/r1/R1a/[^/]+/attempt-\\d+/run-[^/]*\\.log$", l[3:]))'),
    "entry: finalize overlooks a staged R1 run log that changed since": (ENTRY, T_WHOLE, 'if not (l[:2] == "A " and l[3:] in staged)', 'if not (l[0] == "A" and l[3:] in staged)'),
    "entry: finalize overlooks a manifest it did not write": (ENTRY, T_WHOLE, 'and not (l[:2] == " M" and wrote.get(l[3:]) == sha256(root / l[3:]))]', 'and not (l[:2] == " M" and l[3:] in FINALIZE_WRITES)]'),
    "entry: finalize does not record what it wrote": (ENTRY, T_WHOLE, "        write_json(batch.dir / FINALIZE_RECORD, {f: sha256(ROOT / f) for f in FINALIZE_WRITES if (ROOT / f).is_file()})\n", ""),
    "entry: a tracked file hidden from git status is accepted at the start": (ENTRY, T_VOID, "    if hidden:\n        raise Refused(", "    if False:\n        raise Refused("),
    "entry: a tracked file hidden from git status is not noticed in a block": (ENTRY, T_VOID, "    if hidden:\n        out.append(", "    if False:\n        out.append("),
    "entry: only assume-unchanged is looked for": (ENTRY, T_VOID, 'return [l[2:] for l in lines if l[:1] != "H"]', "return [l[2:] for l in lines if l[:1].islower()]"),
    "entry: only skip-worktree is looked for": (ENTRY, T_VOID, 'return [l[2:] for l in lines if l[:1] != "H"]', 'return [l[2:] for l in lines if l[:1] == "S"]'),
    "entry: the databases are not compared at a block's start and end": (ENTRY, T_DB, "        if have != want:\n            out.append(f\"{db} changed", "        if False:\n            out.append(f\"{db} changed"),
    "entry: batch.json records no database": (ENTRY, T_DB, "databases={db: sha256(ROOT / db) for db in P.databases(plan)},", "databases={},"),
    "entry: a run that starts or resumes does not hash the databases": (ENTRY, T_DB, '    if bad:\n        raise Refused("a database differs from batch.json', '    if False:\n        raise Refused("a database differs from batch.json'),
    "entry: finalize does not hash the databases": (ENTRY, T_DB, '"; ".join(bad))\n    check_databases(meta)\n', '"; ".join(bad))\n'),
    "entry: finalize trusts a done block's database records": (ENTRY, T_DB, "            bad = build_mismatch(at_start, rec[when])", '            bad = build_mismatch(dict(meta, database_stat={}), rec[when])'),
    "entry: a database's size is all a block compares": (ENTRY, T_DB, "out[db] = [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]", "out[db] = [st.st_size]"),
    "entry: a block hashes the databases": (ENTRY, T_DB, "        out[db] = [st.st_dev,", "        sha256(root / db)\n        out[db] = [st.st_dev,"),
    "entry: a missing database is accepted": (ENTRY, T_DB, "        if not (root / db).is_file():\n            raise Refused(f\"{db} is missing; the plan's", "        if not (root / db).is_file():\n            continue\n            raise Refused(f\"{db} is missing; the plan's"),
    "plan: only the first cell's database is in the plan's set": (PLAN, T_DB + " tests.test_final_batch_plan.Databases", "return sorted({DATABASES[c.db] for i in plan for c in i.cells})", "return sorted({DATABASES[c.db] for i in plan for c in i.cells[:1]})"),
    "plan: family C's type-aware database is another file": (PLAN, "tests.test_final_batch_plan.Databases", '"ta": f"{_RUNS}/test_typeaware.db"', '"ta": f"{_RUNS}/test_vacuum.db"'),
    "inputs: a reader that fails is traced as if it had run": (INP, T_INP, "        if r.returncode != 0:\n            sys.exit(f\"{' '.join(map(str, argv))} failed", "        if False:\n            sys.exit(f\"{' '.join(map(str, argv))} failed"),
    "inputs: the readahead check's database is the word after --out": (INP, T_INP, "script, db = inv.argv[1:3]", "script, db = inv.argv[1], inv.argv[3]"),
    "inputs: a readahead command that names no database passes": (INP, T_INP, "                    sys.exit(f\"{inv.id}: {' '.join(inv.argv)} does not name", "                    (f\"{inv.id}: {' '.join(inv.argv)} does not name"),
    "entry: the runners are not put on the frozen hotsets": (ENTRY, T_FH, "    if H.frozen(inv):\n        env.update", "    if False:\n        env.update"),
    "entry: the runner is told another output directory": (ENTRY, T_FH, "env.update({H.F.ENV_ID: inv.id, H.F.ENV_OUT: str(out)})", "env.update({H.F.ENV_ID: inv.id, H.F.ENV_OUT: str(out.parent)})"),
    "frozen: run_experiment builds its hotsets in the batch": (RX, T_FRZ, "        if frozen_hotsets.active():      # the final batch: the frozen file, at the path a built one has", "        if False:"),
    "frozen: the head-to-head runner builds its hotsets in the batch": (RY, T_FRZ, "        if frozen_hotsets.active():      # the final batch: the frozen file, at the path a built one has", "        if False:"),
    "frozen: run_experiment builds the reference list in the batch": (RX, T_FRZ, "            if not ref.exists() and frozen_hotsets.active():", "            if False:"),
    "frozen: the head-to-head runner builds the reference list in the batch": (RY, T_FRZ, "            if not ref.exists() and frozen_hotsets.active():", "            if False:"),
    "frozen: aging builds its t0 hotsets in the batch": (CH, T_FRZ, "            if R.frozen_hotsets.active():    # the final batch", "            if False:    # the final batch"),
    "frozen: aging installs one of its two hotsets": (CH, T_FRZ, "                R.frozen_hotsets.install(hot_l92)\n", ""),
    "frozen: run_experiment's select_pages runs on the frozen hotsets": (RX, T_FRZ, '    frozen_hotsets.no_generation("select_pages")\n', ""),
    "frozen: run_experiment's build_hotset runs on the frozen hotsets": (RX, T_FRZ, '    frozen_hotsets.no_generation("build_hotset")\n', ""),
    "frozen: run_experiment's --regen-hotsets runs on the frozen hotsets": (RX, T_FRZ, '    frozen_hotsets.no_generation("--regen-hotsets")\n', ""),
    "frozen: the head-to-head runner's select_pages runs on the frozen hotsets": (RY, T_FRZ, '    frozen_hotsets.no_generation("select_pages")\n', ""),
    "frozen: the head-to-head runner's build_hotset runs on the frozen hotsets": (RY, T_FRZ, '    frozen_hotsets.no_generation("build_hotset")\n', ""),
    "frozen: the head-to-head runner's --regen-hotsets runs on the frozen hotsets": (RY, T_FRZ, '    frozen_hotsets.no_generation("--regen-hotsets")\n', ""),
    "frozen: aging's t0 builder runs on the frozen hotsets": (CH, T_FRZ, '    R.frozen_hotsets.no_generation("aging t=0 hotsets")\n', ""),
    "frozen: train_markov.py trains on the frozen hotsets": (TM, T_FRZ, '    frozen_hotsets.no_generation("train_markov.py")\n', ""),
    "frozen: no_generation stops nothing": (FRZ, T_FRZ, "    if active():\n        sys.exit(f\"{what}:", "    if False:\n        sys.exit(f\"{what}:"),
    "frozen: a file the list lacks is not refused": (FRZ, T_FRZ, "    if digest is None:\n", "    if False:\n"),
    "frozen: a file outside the output directory is looked up by name": (FRZ, T_FRZ, "    except ValueError:\n        sys.exit(f\"{dest} is not under", "    except ValueError:\n        rel = 'work/' + Path(dest).name\n    if False:\n        sys.exit(f\"{dest} is not under"),
    "frozen: the store file's bytes are not checked": (FRZ, T_FRZ, "    if hashlib.sha256(data).hexdigest() != digest:", "    if False:"),
    "frozen: another invocation's hotsets are installed": (FRZ, T_FRZ, "    digest = _delivered.get(inv, {}).get(rel)", "    digest = _delivered.get('s02/A', {}).get(rel)"),
    "frozen: the page count is one too many": (FRZ, T_FRZ, '    return data.count(b"\\n") - 1', '    return data.count(b"\\n")'),
    "head-to-head: the YC script trains on the frozen hotsets": (H2H, T_H2H, 'if [[ -n "${FROZEN_HOTSETS:-}" ]]; then\n  echo "--- frozen', 'if false; then\n  echo "--- frozen'),
    "head-to-head: the multi script trains on the frozen hotsets": (H2M, T_H2H, 'if [[ -n "${FROZEN_HOTSETS:-}" ]]; then\n  echo "--- frozen', 'if false; then\n  echo "--- frozen'),
    "head-to-head: Run-C of the YC script still gets --learned-dir": (H2H, T_H2H, "  LEARNED_DIR=()\n", ""),
    "head-to-head: Run-C of the multi script still gets --learned-dir": (H2M, T_H2H, "  LEARNED_DIR=()\n", ""),
    "head-to-head: the YC script makes a models directory on the frozen hotsets": (H2H, T_H2H, '[[ -n "${FROZEN_HOTSETS:-}" ]] || mkdir "$OUT/models"', 'mkdir "$OUT/models"'),
    "hotsets: an input that differs from the data root's is built from": (HOT, T_HOT, "            if f.endswith(INPUT_FILES) and mine.is_file() and theirs.is_file() and mine.read_bytes() != theirs.read_bytes():", "            if False:"),
    "hotsets: a script must equal the data root's": (HOT, T_HOT, "            if f.endswith(INPUT_FILES) and mine.is_file()", "            if mine.is_file()"),
    "hotsets: lp_shuf is built in offset order": (HOT, T_HOT, '        if st["kind"] == "lp":', '        if False:'),
    "hotsets: every block is built with seed 1": (HOT, T_HOT, "                    rx.SEED = inv.block\n                    got = {", "                    rx.SEED = 1\n                    got = {"),
    "plan: the unread arms stay": (PLAN, T_PLAN, "k40_k92=True, r1_full=False, unread_arms=False)", "k40_k92=True, r1_full=False, unread_arms=True)"),
    "plan: family D keeps its pread arm": (PLAN, T_PLAN, '("2f_top15",), no_pread(bulk), 0', '("2f_top15",), bulk, 0'),
    "plan: family K keeps its pread arm": (PLAN, T_PLAN, "STRATS_K, no_pread(arms), 0", "STRATS_K, arms, 0"),
    "plan: the RAM pressure runs keep their pread arm": (PLAN, T_PLAN, '{"pread": 2 if scope.unread_arms else 0, "async": 5}', '{"pread": 2, "async": 5}'),
    "plan: family B keeps C_hit": (PLAN, T_PLAN, "WL_A if scope.unread_arms else WL_C, (\"orig\",), STRATS_LP", "WL_A, (\"orig\",), STRATS_LP"),
    "plan: family A loses its pread arm too": (PLAN, T_PLAN, 'WL_A, ("orig",), STRATS_A, bulk, REPS["baseline"]', 'WL_A, ("orig",), STRATS_A, no_pread(bulk), REPS["baseline"]'),
    "plan: vacuum stays in family C": (PLAN, T_PLAN, "PI = Scope(vacuum=False,", "PI = Scope(vacuum=True,"),
    "plan: async_bulk stays in families A and D": (PLAN, T_PLAN, "async_bulk=False, k40_k92=True, r1_full=False", "async_bulk=True, k40_k92=True, r1_full=False"),
    "plan: the K40 and K92 cells are missing": (PLAN, T_PLAN, "k40_k92=True, r1_full=False, unread_arms=False)", "k40_k92=False, r1_full=False, unread_arms=False)"),
    "plan: R1 runs its whole registration": (PLAN, T_PLAN, "k40_k92=True, r1_full=False, unread_arms=False)", "k40_k92=True, r1_full=True, unread_arms=False)"),
    "plan: the harness CPU is 2": (PLAN, T_PLAN, "CPU = 10\n", "CPU = 2\n"),
    "plan: the block order is not shuffled": (PLAN, T_PLAN, '    random.Random(f"{ORDER_SEED}:{seed}").shuffle(inv)\n', ""),
    "plan: every block gets the same order": (PLAN, T_PLAN, 'random.Random(f"{ORDER_SEED}:{seed}")', 'random.Random(f"{ORDER_SEED}")'),
    "plan: the order seed changes": (PLAN, T_PLAN, "ORDER_SEED = 20261221", "ORDER_SEED = 1"),
    "plan: baseline warmups are not counted": (PLAN, T_PLAN, "setting, seed, baseline, baseline + 1))", "setting, seed, baseline, baseline))"),
    "plan: warmup-only arms are not counted": (PLAN, T_PLAN, 'if k > 0 or a in ("pread", "async")}', "if k > 0}"),
    "plan: the R1 filter lets every N through": (PLAN, T_PLAN, "-N1000-r[0-9]+$", "-N[0-9]+-r[0-9]+$"),
    "plan: the R1 filter lets group C through": (PLAN, T_PLAN, "^R1a/B-[ABC]-s", "^R1a/[BC]-[ABC]-s"),
    "plan: the grace check and RAM pressure run in every block": (PLAN, T_PLAN, "        if s == 1:\n", "        if True:\n"),
    "plan: the guard's time is left out": (PLAN, T_PLAN, "else PER_RUN_S[cell.family]) + GUARD_S", "else PER_RUN_S[cell.family])"),
    "plan: K runs on all four workloads": (PLAN, T_PLAN, 'WL_K = ("C", "C_hit")', "WL_K = WL_A"),
    "plan: family C loses the 1gb database": (PLAN, T_PLAN, '+ ("ta", "1gb")', '+ ("ta",)'),
    "plan: family E loses the populate arm": (PLAN, T_PLAN, '"populate": REPS["populate"]}, 0', "}, 0"),
    "plan: aging runs 3 reps": (PLAN, T_PLAN, "AGING_REPS = 10", "AGING_REPS = 3"),
    "plan: the readahead check runs only at the start": (PLAN, T_PLAN, '    return out + [_readahead("end")]', "    return out"),
    "plan: two families share an output directory": (PLAN, T_PLAN, '"unified/k4092"', '"unified/main"'),
    "plan: the YCSB lp arms lose their async warmup": (PLAN, T_PLAN, 'STRATS_LP, {"pread": YCSB_REPS}, 0, runner="ycsb")', 'STRATS_LP, {"pread": YCSB_REPS, "async": -1}, 0, runner="ycsb")[:2]'),
    "plan: LG1 C4 takes family C from two seeds": (PLAN, T_PLAN, '"B": (1, 2), "C": (1,)', '"B": (1, 2), "C": (1, 2)'),
    "run_r1: R1_ONLY is not applied": (R1, T_PLAN, '  PLAN=("${KEPT[@]}")\n', "  :\n"),
    "run_r1: R1_OUT is ignored": (R1, T_PLAN, 'OUT="${R1_OUT:-${EXISTING:-results/$(date +%Y%m%d)-$SHA-$CONFIG_HASH}}"', 'OUT="${EXISTING:-results/$(date +%Y%m%d)-$SHA-$CONFIG_HASH}"'),
    "run_r1: R1_SEEDS is ignored": (R1, T_PLAN, "SEEDS=${R1_SEEDS:-$(seq 1 10)}", "SEEDS=$(seq 1 10)"),
    "run_r1: an empty filter result runs nothing silently": (R1, T_PLAN, '  [ "${#KEPT[@]}" -gt 0 ] || die "R1_ONLY=$ONLY matches no run"\n', ""),
    "entry: the end-of-block check is skipped": (ENTRY, T_ENTRY, "    end = build_state()\n    bad = build_mismatch(meta, end)", "    end = build_state()\n    bad = []"),
    "entry: the start-of-block check is skipped": (ENTRY, T_ENTRY, "    start = build_state()\n    bad = build_mismatch(meta, start)", "    start = build_state()\n    bad = []"),
    "entry: HEAD is not compared": (ENTRY, T_ENTRY, '    if state["head"] != batch["commit"]:', "    if False:"),
    "entry: the binaries are not compared": (ENTRY, T_ENTRY, 'if state["binaries"].get(b) != h]', "if False]"),
    "entry: only the first binary is hashed": (ENTRY, T_ENTRY, "    for b in P.HARNESS_BINARIES:\n        if not (root / b)", "    for b in P.HARNESS_BINARIES[:1]:\n        if not (root / b)"),
    "entry: the main checkout is accepted": (ENTRY, T_ENTRY, 'git("rev-parse", "--path-format=absolute", "--git-common-dir", root=root):', 'git("rev-parse", "--path-format=absolute", "--git-common-dir", root=root) + "x":'),
    "entry: a worktree on a branch is accepted": (ENTRY, T_ENTRY, '"symbolic-ref", "-q", "HEAD"], capture_output=True).returncode == 0:', '"symbolic-ref", "-q", "HEAD"], capture_output=True).returncode == -1:'),
    "entry: another HEAD is accepted at the start": (ENTRY, T_ENTRY, '    if git("rev-parse", "HEAD", root=root) != commit:', "    if False:"),
    "entry: a short sha is accepted": (ENTRY, T_ENTRY, '    if not re.fullmatch(r"[0-9a-f]{40}", commit):', "    if False:"),
    "entry: a changed tracked file is accepted": (ENTRY, T_ENTRY, '    if git("status", "--porcelain", "--untracked-files=no", root=root):', "    if False:"),
    "entry: a missing binary is accepted": (ENTRY, T_ENTRY, "        if not (root / b).is_file():\n            raise Refused", "        if not (root / b).is_file():\n            continue\n            raise Refused"),
    "entry: the runners do not inherit the lock": (ENTRY, T_ENTRY, "pass_fds=(LOCK_FD,)", "pass_fds=()"),
    "entry: EXPERIMENT_ROOT reaches the runners": (ENTRY, T_ENTRY, '    env.pop("EXPERIMENT_ROOT", None)\n    if H.frozen(inv):', "    if H.frozen(inv):"),
    "entry: the output's parent is not made": (ENTRY, T_ENTRY, "    out.parent.mkdir(parents=True, exist_ok=True)\n", ""),
    "plan: run_experiment.py gets no --cpu": (PLAN, T_ENTRY, '"--outdir", "{out}", "--cpu", str(CPU),', '"--outdir", "{out}",'),
    "plan: the head-to-head SEEDS has a leading zero": (PLAN, T_ENTRY, 'env = (("SEEDS", str(seed)),', 'env = (("SEEDS", f"{seed:02d}"),'),
    "plan: two head-to-head workloads share NATIVE_H2H_OUT": (PLAN, T_ENTRY, 'CPU, f"ycsb/{w}", cells, None))', 'CPU, "ycsb/YC", cells, None))'),
    "entry: the lock is not taken": (ENTRY, T_ENTRY, "    if not holds_bench_lock():\n        if os.environ", "    if False:\n        if os.environ"),
    "entry: a redone block reuses attempt-1": (ENTRY, T_ENTRY, "(int(prior[-1].name.split('-')[1]) + 1) if prior else 1", "1"),
    "entry: a killed attempt stays `running`": (ENTRY, T_ENTRY, '            if rec["state"] == "running":', "            if False:"),
    "entry: the batch goes on after a void block": (ENTRY, T_ENTRY, '        if state == "void":\n            return VOID_EXIT\n', ""),
    "entry: a void block counts as done": (ENTRY, T_ENTRY, '        state, rec["void_reason"] = "void", "end: "', '        state, rec["void_reason"] = state, "end: "'),
    "entry: a void attempt is taken as the completed one": (ENTRY, T_ENTRY, '["state"] == "done"]', '["state"] in ("done", "void")]'),
    "entry: the block runs in plan order": (ENTRY, T_ENTRY, "    order = P.block_order(plan, seed)", "    order = sorted(P.block(plan, seed), key=lambda i: i.id)"),
    "entry: the recorded order is not the order run": (ENTRY, T_ENTRY, "    for inv in order:\n        t0 = now()", "    for inv in reversed(order):\n        t0 = now()"),
    "entry: a failed invocation is ignored": (ENTRY, T_ENTRY, "        if rc != 0 or wrong:", "        if wrong:"),
    "entry: the batch goes on after a failed block": (ENTRY, T_ENTRY, '        if state != "done":\n            return 1\n', ""),
    "entry: the input gate is skipped": (ENTRY, T_ENTRY, "    gate(plan, batch)\n", ""),
    "entry: the R3 inputs are not checked": (ENTRY, T_ENTRY, "            if missing:\n", "            if False:\n"),
    "entry: a batch directory continues at another commit": (ENTRY, T_ENTRY, "            if diff:\n                raise Refused", "            if False:\n                raise Refused"),
    "entry: --max-blocks is ignored": (ENTRY, T_ENTRY, "        if a.max_blocks is not None and ran >= a.max_blocks:", "        if False:"),
    "entry: the readahead check does not run at the end": (ENTRY, T_ENTRY, '    run_readahead(batch, meta, plan, "end")\n', ""),
    "entry: the readahead check reruns on resume": (ENTRY, T_ENTRY, "    if out.exists() and out.read_text().strip():\n        return\n", ""),
    "entry: finalize accepts a batch with a missing block": (ENTRY, T_ENTRY, '            raise Refused(f"block seed{seed:02d} has no done attempt")', "            continue"),
    "entry: the manifest entries say unknown": (ENTRY, T_ENTRY, '"dir": f"{rel}/view/{t}", "build_sha": meta["commit"]', '"dir": f"{rel}/view/{t}", "build_sha": "unknown"'),
    "entry: the readahead entry has no build sha": (ENTRY, T_MAN, '"dir": f"{rel}/readahead", "build_sha": meta["commit"]', '"dir": f"{rel}/readahead", "build_sha": "unknown"'),
    "entry: the R1 runs are not linked": (ENTRY, T_ENTRY, 'links[f"r1/R1a/{run.name}"] = f"{arel}/r1/R1a/{run.name}"', "pass"),
    "entry: the manifest is not written": (ENTRY, T_ENTRY, '        path.write_text(json.dumps({**manifest, **entries}, indent=2) + "\\n")\n', ""),
    "entry: the invocation runs outside the worktree": (ENTRY, T_ENTRY, "p = subprocess.Popen(argv, cwd=ROOT, env=env", "p = subprocess.Popen(argv, cwd='/', env=env"),
    "manifest: any build sha loads": (MAN, T_MAN, '            if not re.fullmatch(r"[0-9a-f]{40}", e["build_sha"]):', "            if False:"),
    "manifest: only the name marks a final-batch entry": (MAN, T_MAN, '        if "batch" in e or name.startswith("final_"):', '        if name.startswith("final_"):'),
    "manifest: only the batch key marks a final-batch entry": (MAN, T_MAN, '        if "batch" in e or name.startswith("final_"):', '        if "batch" in e:'),
    "manifest: a dir outside the batch loads": (MAN, T_MAN, 'or not e["dir"].startswith(e["batch"] + "/"):', "or False:"),
    "coverage: a plan cell group leaves the plan": (PLAN, T_COV, 'RAM_STRATS = ("layers_5", "2d",', 'RAM_STRATS = ("layers_5",'),
    "coverage: a portability source is not a dataset": (COV, T_COV, '    Summaries("rws_learned", "batch", "seed[0-9]*/summary.csv"),\n', ""),
    "coverage: a portability generator is not hashed": (COV, T_COV, 'f"{ANALYSIS}/build_revised_freeze.py",', ""),
    "coverage: the portability sources keep their other files": (COV, T_COV, "            ds.strip(_dir(sb, ds))\n", "            pass\n"),
    "coverage: rows outside the plan stay in a portability source": (COV, T_COV, "        ds.remove(_dir(sb, ds), extra)\n", "        isinstance(ds, Summaries) or ds.remove(_dir(sb, ds), extra)\n"),
    "coverage: files outside the manifest's directories stay": (COV, T_COV, "        if p.is_file() or p.is_symlink():\n            p.unlink()\n", "        if p.is_symlink():\n            p.unlink()\n"),
    "coverage: withholding skips the portability sources": (COV, T_COV, "    for ds in PRESENT:\n        ds.remove(_dir(sb, ds), {key})\n", "    for ds in PRESENT[:4]:\n        ds.remove(_dir(sb, ds), {key})\n"),
    "coverage: a file that loses no row is rewritten": (COV, T_COV, "    if len(kept) == len(rows):\n        return\n", ""),
    "coverage: a row the plan lacks takes family A": (COV, T_COV, '_plan_family().get(cell, "-")', '_plan_family().get(cell, "A")'),
    "regenerate: family K is not merged into the seed summaries": ("tools/regenerate_paper.sh", T_COV, 'FAMILIES="main lp layout top15 whole k4092"', 'FAMILIES="main lp layout top15 whole"'),
    "coverage: a generator changes": (COV, T_COV, "GENERATOR_FILES = (GENERATOR,", "GENERATOR_FILES = ("),
    "coverage: an unread group is taken as read": (COV, T_COV, 'return {k for k, v in rec["a_groups"].items() if not v["read"]}', 'return {k for k, v in rec["a_groups"].items() if not v["read"] and "pread" not in k}'),
    "coverage: (b) may differ": (COV, T_COV, 'if not rec["b_restricted_identical"]:', "if False:"),
    "coverage: a partial record passes": (COV, T_COV, '    if rec["partial"]:', "    if False:"),
    "coverage: a record of another plan passes": (COV, T_COV, '    if rec["plan_hash"] != P.plan_hash(P.build()):', "    if False:"),
}


def tests(module):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, "-m", "unittest", *module.split()], capture_output=True, text=True, env=env)


def status():
    return subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, check=True).stdout.splitlines()


def main():
    want = sys.argv[1] if len(sys.argv) > 1 else ""
    i, n = map(int, os.environ.get("MUTATE_SHARD", "0/1").split("/"))
    picked = [name for name in MUT if want in name][i::n]
    mods = sorted({MUT[name][1] for name in picked})
    for m in mods:
        if tests(m).returncode != 0:
            sys.exit(f"{m} fails without any mutation")
    missed, clean = 0, status()
    for name in picked:
        path, module, old, new = MUT[name]
        orig = open(path).read()
        assert orig.count(old) == 1, (name, orig.count(old))
        try:
            open(path, "w").write(orig.replace(old, new))
            r = tests(module)
        finally:
            open(path, "w").write(orig)
        tail = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else ""
        left = sorted(set(status()) - set(clean))        # a test that writes into the checkout when the code is wrong
        missed += r.returncode == 0 or bool(left)
        print(f"{'MISSED' if r.returncode == 0 else 'LEFT ' + ', '.join(left) if left else 'caught'}  {name}: {tail}", flush=True)
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
