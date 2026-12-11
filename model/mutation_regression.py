"""Mutation regression check of model/test_costmodel_merge.py.

Data shapes:
  MUTATIONS  name -> (file under model/, [(old text, new text), ...]); each old text occurs once
  verdict    caught (the tests fail), missed (they pass), or broken (the tests did not run)

Each mutation is applied to a temporary copy of model/ whose sibling directories (inputs, results,
prereg) are links to the real ones, and the merge test runs there. The unmutated copy must pass.

Usage: python3 -I model/mutation_regression.py [--jobs N] [name ...]
  Exit status 1 if any mutation is missed or broken. Pure computation; --jobs above 1 loads N cores.
"""
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LINKED = ("pipeline", "workloads", "results", "prereg")
COPIED = ("costmodel.py", "rule_changes.py", "test_costmodel_merge.py", "rule_change_cells.tsv",
          "costmodel_insample.out", "reference")
CM, CELLS = "costmodel.py", "rule_change_cells.tsv"

EVENT_COST = "    return cal.median.get((L_MISS[kind], storage, config, 1))"
WARM = "warm = cal.median.get((C_WARM[cost_kind], storage, config, 1))"
DISPATCH_KS = 'ks = sorted(x for (q, st, c, x) in cal.median if q == "dispatch" and st == storage and c == config)'
DISPATCH_AB = 'a, b = (cal.median["dispatch", storage, config, x] for x in (lo, hi))'
INTERPOLATE = "    return a if lo == hi else a + (b - a) * (k - lo) / (hi - lo)"
CAP = '    return int(env["read_ahead_kb"]) * 1024 // PAGE'
HDR_KIND = 'return "hdr1" if 2 in resident else "hdr4"'
K_BASELINE = "K = event_kinds(cold_reads(rule, STORAGES[storage].init_pages, paths))"
K_PLAN = "K.subtract(event_kinds(cold_reads(rule, d.resident, paths)))"
L_MISS_ROW = "l_miss = event_cost(cal, cost_kind, storage, config)"
INSAMPLE_POINT = ("predict_dT(cal, paths[w], pages, arm, INSAMPLE_STORAGE,\n"
                  + " " * 55 + "INSAMPLE_CONFIG).point")
SYNC = "sync = sync_hint_events(st.rule, pages, st.init_pages) if st.sync_hints else []"
FIRST_CELL = "hdr1-page-1-only\tr3\t12\t3\tA / Skel\tpredicted(min/med/max)\t306/628/723\t514/628/723\n"

MUTATIONS = {
    "ignore_s": (CM, [("    total = -s * D\n", "    total = -D\n")]),
    "c_warm_from_config_u": (CM, [(WARM, WARM.replace("config", '"u"'))]),
    "l_miss_from_config_u": (CM, [(EVENT_COST, EVENT_COST.replace("config", '"u"'))]),
    "l_miss_page_and_hdr4_from_config_u": (CM, [(EVENT_COST, EVENT_COST.replace(
        "config", 'config if kind == "hdr1" else "u"'))]),
    "c_dispatch_from_config_u": (CM, [(DISPATCH_KS, DISPATCH_KS.replace("c == config", 'c == "u"')),
                                      (DISPATCH_AB, DISPATCH_AB.replace("config", '"u"'))]),
    "c_fixed_from_config_u": (CM, [("fixed = cal.c_fixed.get((warmer_mode, config))",
                                    'fixed = cal.c_fixed.get((warmer_mode, "u"))')]),
    "l_miss_from_the_other_storage": (CM, [(EVENT_COST, EVENT_COST.replace(
        "storage", '{"mmap": "pread", "pread": "mmap"}.get(storage, storage)'))]),
    "c_warm_from_the_other_storage": (CM, [(WARM, WARM.replace(
        "storage", '{"mmap": "pread", "pread": "mmap"}.get(storage, storage)'))]),
    "c_dispatch_from_mmap": (CM, [(DISPATCH_AB, DISPATCH_AB.replace("storage", '"mmap"'))]),
    "c_fixed_async_win_as_perpage": (CM, [('"async_win": ("hint", "coalesce", "coalesce")',
                                           '"async_win": ("hint", "coalesce", "perpage")')]),
    "c_fixed_async_bulk_as_perpage": (CM, [('"async_bulk": ("hint", "bulk", "coalesce")',
                                            '"async_bulk": ("hint", "bulk", "perpage")')]),
    "cap_hard_coded_32": (CM, [(CAP, "    return 32")]),
    "cap_hard_coded_64": (CM, [(CAP, "    return 64")]),
    "cap_halved": (CM, [(CAP, CAP + " // 2")]),
    "hdr1_when_any_page_is_resident": (CM, [(HDR_KIND, 'return "hdr1" if resident else "hdr4"')]),
    "hdr1_when_page_3_is_resident": (CM, [(HDR_KIND, 'return "hdr1" if 2 in resident or 3 in resident else "hdr4"')]),
    "hdr1_when_any_of_pages_2_to_4_is_resident": (CM, [(HDR_KIND, 'return "hdr1" if resident & {2, 3, 4} else "hdr4"')]),
    "no_interpolation_above_k_32": (CM, [(INTERPOLATE, INTERPOLATE.replace(
        "else a + (b - a) * (k - lo) / (hi - lo)", "else (a + (b - a) * (k - lo) / (hi - lo) if hi <= 32 else b)"))]),
    "no_interpolation_above_k_128": (CM, [(INTERPOLATE, INTERPOLATE.replace(
        "else a + (b - a) * (k - lo) / (hi - lo)", "else (a + (b - a) * (k - lo) / (hi - lo) if hi <= 128 else b)"))]),
    "extrapolation_beyond_the_largest_k": (CM, [("    if not ks[0] <= k <= ks[-1]:", "    if k < ks[0]:"),
                                                ("    hi = next(x for x in ks if x >= k)",
                                                 "    hi = next((x for x in ks if x >= k), ks[-1])")]),
    "K_plan_over_query_1_only": (CM, [(K_PLAN, K_PLAN.replace("paths", "paths[:1]"))]),
    "K_baseline_over_query_1_only": (CM, [(K_BASELINE, K_BASELINE.replace("paths", "paths[:1]"))]),
    "K_over_query_1_only": (CM, [(K_PLAN, K_PLAN.replace("paths", "paths[:1]")),
                                 (K_BASELINE, K_BASELINE.replace("paths", "paths[:1]"))]),
    "plan_events_from_all_hinted_pages": (CM, [(K_PLAN, K_PLAN.replace(
        "d.resident", "d.resident | frozenset(pages)"))]),
    "hint_makes_its_whole_range_resident": (CM, [("range(start, start + min(k, cap))", "range(start, start + k)")]),
    "sleep_hdr4_end_takes_l_hdr4_from_config_u": (CM, [(L_MISS_ROW, L_MISS_ROW.replace(
        "config", '"u" if kind == "hdr1" and cost_kind == "hdr4" else config'))]),
    "sleep_interval_ends_both_hdr1": (CM, [('for h in ("hdr1", "hdr4")))', 'for h in ("hdr1", "hdr1")))')]),
    "insample_measured_sign_flipped": (CM, [('= e2e((w, "baseline", "baseline")) - e2e(key)',
                                             '= e2e(key) - e2e((w, "baseline", "baseline"))')]),
    "insample_predictions_scaled": (CM, [(INSAMPLE_POINT, INSAMPLE_POINT + " * 1.9")]),
    "insample_predictions_shifted_minus_200": (CM, [(INSAMPLE_POINT, INSAMPLE_POINT + " - 200.0")]),
    "insample_conclusion_ignores_same_day_counts": (CM, [("    if same_day_below > GONE_SHARE * same_day_cells:",
                                                          "    if False:")]),
    "insample_gone_threshold_moved": (CM, [("GONE_SHARE = 0.50", "GONE_SHARE = 0.90")]),
    "listed_cell_new_value_wrong": (CELLS, [(FIRST_CELL, FIRST_CELL.replace("514/628/723", "515/628/723"))]),
    "listed_cell_old_value_wrong": (CELLS, [(FIRST_CELL, FIRST_CELL.replace("306/628/723", "305/628/723"))]),
    "listed_cell_removed": (CELLS, [(FIRST_CELL, "")]),
    "listed_cell_under_the_other_change": (CELLS, [(FIRST_CELL, FIRST_CELL.replace("hdr1-page-1-only", "first-window"))]),
    "listed_cell_row_key_wrong": (CELLS, [(FIRST_CELL, FIRST_CELL.replace("A / Skel", "B / Skel"))]),
    "squashfs_u_sync_0": (CM, [(SYNC, "sync = []")]),
    "squashfs_no_cold_block_counted_for_hints": (CM, [
        ("    return cold_reads(rule, init_pages, [sorted(set(pages))])[0]", "    return []")]),
    "squashfs_page_1_block_not_cached_at_init": (CM, [('"squashfs": Storage("block128k", (1,), True)',
                                                       '"squashfs": Storage("block128k", (), True)')]),
    "squashfs_hint_capped_like_the_page_cache": (CM, [
        ("resident = (frozenset(pages) | frozenset(st.init_pages) if st.sync_hints",
         "resident = (frozenset(pages) | frozenset(st.init_pages) if False")]),
    "squashfs_block_fill_reaches_the_next_block": (CM, [("lambda b, kind: (b,)", "lambda b, kind: (b, b + 1)")]),
    "squashfs_block_costed_as_a_page": (CM, [('"block": "lmiss_block"', '"block": "lmiss"')]),
    "squashfs_warm_block_costed_as_a_page": (CM, [('"block": "warm_block"', '"block": "warm_page"')]),
    "squashfs_sleep_configuration_gets_an_interval": (CM, [(
        'if CONFIGS[config] == "busy" or RULES[rule].kind is _block_kind:', 'if CONFIGS[config] == "busy":')]),
    "hdr1_fill_reverted_to_the_window": (CM, [('(p,) if kind == "hdr1" else window(p)', "window(p)")]),
}


def run(name, tmp):
    """(verdict, failing test names) of one mutation; name None runs the unmutated copy."""
    tree = Path(tmp) / (name or "unmutated")
    (tree / "model").mkdir(parents=True)
    for d in LINKED:
        (tree / d).symlink_to(ROOT / d)
    for f in COPIED:
        (shutil.copytree if (HERE / f).is_dir() else shutil.copy)(HERE / f, tree / "model" / f)
    if name:
        target, edits = MUTATIONS[name]
        text = (tree / "model" / target).read_text()
        for old, new in edits:
            if text.count(old) != 1:
                return "broken", [f"old text occurs {text.count(old)} times in {target}: {old!r}"]
            text = text.replace(old, new)
        (tree / "model" / target).write_text(text)
    r = subprocess.run([sys.executable, "-I", str(tree / "model/test_costmodel_merge.py")],
                       capture_output=True, text=True)
    shutil.rmtree(tree)
    ran = re.search(r"^Ran (\d+) tests", r.stderr, re.M)
    if not ran or int(ran.group(1)) == 0:
        return "broken", r.stderr.strip().splitlines()[-1:]
    failing = sorted(set(re.findall(r"^(?:FAIL|ERROR): (\w+)", r.stderr, re.M)))
    return ("caught" if r.returncode else "missed"), failing


def main(argv):
    jobs = 1
    if argv[:1] == ["--jobs"]:
        jobs, argv = int(argv[1]), argv[2:]
    names = argv or list(MUTATIONS)
    unknown = [n for n in names if n not in MUTATIONS]
    if unknown:
        sys.exit(f"unknown mutation: {', '.join(unknown)}")
    with tempfile.TemporaryDirectory() as tmp:
        verdict, failing = run(None, tmp)
        if verdict != "missed":
            sys.exit(f"the unmutated copy does not pass ({verdict}): {failing}")
        print("unmutated copy: tests pass", flush=True)
        counts = {"caught": [], "missed": [], "broken": []}
        with ThreadPoolExecutor(jobs) as pool:
            for name, (verdict, failing) in zip(names, pool.map(lambda n: run(n, tmp), names)):
                counts[verdict].append(name)
                print(f"{verdict}\t{name}\t{', '.join(failing)}", flush=True)
    print(f"{len(counts['caught'])} of {len(names)} mutations caught; "
          f"missed: {', '.join(counts['missed']) or 'none'}; broken: {', '.join(counts['broken']) or 'none'}")
    return 1 if counts["missed"] or counts["broken"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
