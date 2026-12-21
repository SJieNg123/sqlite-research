"""Apply each mutation of the final-batch plan, entry script, manifest loader and run_r1.sh, run
the tests, restore. Every mutation must make the tests fail.
Run from the repo root: python3 -I tests/mutate_final_batch.py [substring of a mutation name]"""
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
    "aging: the reduction is rounded half to even": (AGE, T_MAC, "rounding=ROUND_HALF_UP", "rounding='ROUND_HALF_EVEN'"),
    "aging: the baseline of the first checkpoint is used": (AGE, T_MAC, '/ mean((w, ck, "baseline")))', '/ mean((w, 0, "baseline")))'),
    "aging: an incomplete cell is accepted": (AGE, T_MAC, "        assert len(cells.get(k, ())) == len(SEEDS)", "        assert True or len(cells.get(k, ())) == len(SEEDS)"),
    "aging: the end is the second checkpoint": (AGE, T_MAC, '    last = {w: max(c for ww, c, _ in cells if ww == w) for w in ("YD", "YE")}', '    last = {w: 1 for w in ("YD", "YE")}'),
    "aging: the drift is rounded down": (AGE, T_MAC, "WORDS[math.ceil(drift)]", "WORDS[math.floor(drift)]"),
    "aging: the drift is of the first set only": (AGE, T_MAC, "for st in STRATEGIES[1:])", "for st in STRATEGIES[1:2])"),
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
    "entry: the frozen hotsets are not checked before the lock": (ENTRY, T_ENTRY, "    frozen_hotsets(plan)                    # before", "    pass                    # before"),
    "entry: a block does not check the frozen hotsets at its start": (ENTRY, T_ENTRY, "    try:\n        hotsets = frozen_hotsets(plan)\n    except Refused as e:\n        bad.append(str(e))\n", "    hotsets = H.load(ROOT)\n"),
    "entry: an invocation that delivered other hotsets passes": (ENTRY, T_ENTRY, "        if rc != 0 or wrong:", "        if rc != 0:"),
    "entry: the delivered hotsets are not recorded": (ENTRY, T_ENTRY, '"outdir": inv.outdir, "hotsets": delivered,', '"outdir": inv.outdir, "hotsets": {},'),
    "entry: the hotset list is not part of batch.json": (ENTRY, T_ENTRY, '                "hotsets_sha256": sha256(ROOT / H.LIST)}', "                }"),
    "entry: finalize does not stage the R1 run logs": (ENTRY, T_ENTRY, """        subprocess.run(["git", "-C", str(ROOT), "add", "-f", "--", *logs[i:i + 500]], check=True)\n""", "        pass\n"),
    "entry: finalize stages every R1 log": (ENTRY, T_ENTRY, '.glob("*/attempt-*/run-*.log"))', '.glob("*/attempt-*/*.log"))'),
    "entry: finalize stages every file of the R1 runs": (ENTRY, T_ENTRY, '.glob("*/attempt-*/run-*.log"))', '.glob("*/attempt-*/*"))'),
    "entry: finalize stages the R1 logs of every attempt": (ENTRY, T_ENTRY, 'for p in (batch.done_attempt(seed) / "r1" / "R1a").glob(', 'for a in batch.attempts(seed) for p in (a / "r1" / "R1a").glob('),
    "hotsets: a page list need not be the prediction commit's": (HOT, T_ENTRY, "    if moved:\n", "    if False:\n"),
    "hotsets: a prediction commit that is not in the repository passes": (HOT, T_ENTRY, 'f"{commit}^{{commit}}"], capture_output=True).returncode != 0:', 'f"{commit}^{{commit}}"], capture_output=True).returncode == -1:'),
    "hotsets: the list names another prediction commit": (HOT, T_HOT, 'PREDICTION_COMMIT = "17927e6c', 'PREDICTION_COMMIT = "b65ebd0c'),
    "hotsets: run_r3 may read a page list the predictions did not": (HOT, T_ENTRY, "    if outside:\n", "    if False:\n"),
    "hotsets: a list for another plan passes": (HOT, T_ENTRY, '    if set(lst["delivered"]) != want:', "    if False:"),
    "hotsets: a missing file passes": (HOT, T_ENTRY, "        if not p.is_file():\n            bad.append", "        if not p.is_file():\n            continue\n            bad.append"),
    "hotsets: a file with other bytes passes": (HOT, T_ENTRY, "        elif sha256(p) != digest:", "        elif False:"),
    "hotsets: the prediction-path files are not hashed": (HOT, T_ENTRY, 'sorted({**lst["sources"], **lst["prediction_path"]}.items()):', 'sorted(lst["sources"].items()):'),
    "hotsets: the sources are not hashed": (HOT, T_ENTRY, 'sorted({**lst["sources"], **lst["prediction_path"]}.items()):', 'sorted(lst["prediction_path"].items()):'),
    "hotsets: a hotset that was not delivered passes": (HOT, T_ENTRY, '    bad += [f"{f} was not delivered" for f in sorted(set(want) - set(found))]\n', ""),
    "hotsets: a delivered hotset outside the list passes": (HOT, T_ENTRY, '    bad += [f"{f} is not a frozen hotset" for f in sorted(set(found) - set(want))]\n', ""),
    "hotsets: a delivered hotset with other bytes passes": (HOT, T_ENTRY, "if found[f] != want[f]]", "if False]"),
    "hotsets: the head-to-head hotsets are not frozen": (HOT, T_ENTRY, '    return inv.runner in ("run_experiment", "ycsb")', '    return inv.runner in ("run_experiment",)'),
    "hotsets: only hotsets directly in the output directory are seen": (HOT, T_ENTRY, 'sorted(out.rglob("hotset_*.csv"))', 'sorted(out.glob("work/hotset_*.csv"))'),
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
    "entry: EXPERIMENT_ROOT reaches the runners": (ENTRY, T_ENTRY, '    env.pop("EXPERIMENT_ROOT", None)\n', ""),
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
    return subprocess.run([sys.executable, "-m", "unittest", module], capture_output=True, text=True, env=env)


def main():
    want = sys.argv[1] if len(sys.argv) > 1 else ""
    mods = sorted({m for name, (_, m, _, _) in MUT.items() if want in name})
    for m in mods:
        if tests(m).returncode != 0:
            sys.exit(f"{m} fails without any mutation")
    missed = 0
    for name, (path, module, old, new) in MUT.items():
        if want not in name:
            continue
        orig = open(path).read()
        assert orig.count(old) == 1, (name, orig.count(old))
        try:
            open(path, "w").write(orig.replace(old, new))
            r = tests(module)
        finally:
            open(path, "w").write(orig)
        tail = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else ""
        missed += r.returncode == 0
        print(f"{'MISSED' if r.returncode == 0 else 'caught'}  {name}: {tail}", flush=True)
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
