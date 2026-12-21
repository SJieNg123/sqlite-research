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
WARM = "warm = cal.median.get((C_WARM[kind], storage, config, 1))"
WARM_HDR1 = 'warm = cal.median.get((C_WARM["hdr1"], storage, config, 1))'
SLEEP_L = "l_miss = cal.median.get((HDR1_SLEEP_ENDS[hdr1_as], storage, config, 1))"
DISPATCH_KS = "if q == quantity and st == storage and c == config)"
DISPATCH_AB = "a, b = (cal.median[quantity, storage, config, x] for x in (lo, hi))"
INTERPOLATE = "    return a if lo == hi else a + (b - a) * (k - lo) / (hi - lo)"
CAP = '    return int(env["read_ahead_kb"]) * 1024 // PAGE'
HDR_KIND = 'return "hdr1" if 2 in resident else "hdr4"'
K_BASELINE = "K = event_kinds(cold_reads(rule, STORAGES[storage].init_pages, paths))"
K_PLAN = "K.subtract(event_kinds(cold_reads(rule, d.resident, paths)))"
L_MISS_ROW = "l_miss = event_cost(cal, kind, storage, config)"
INSAMPLE_POINT = ("predict_dT(cal, paths[w], pages, arm, INSAMPLE_STORAGE,\n"
                  + " " * 55 + "INSAMPLE_CONFIG).point")
SYNC = "sync = sync_hint_events(st.rule, pages, st.init_pages) if st.sync_hints else []"
SHARES = "    return (lo, hi) if isinstance(s, tuple) else (lo,)"
LAMBDA_CONFIGS = 'LAMBDA_CONFIGS = ("u", "b100", "b14")'
LAMBDA_RESIDENT = "    resident = frozenset(pages) | frozenset(st.init_pages)\n"
LAMBDA_CHECK = "    if longest > hint.full_up_to:\n"
LAMBDA_RANGES = "    ranges = hint_ranges(pages, form, WARM_CHUNK_PAGES)\n    longest = max("
LAMBDA_HINT = "LAMBDA_HINT = LambdaHint(128, "
LAMBDA_WARM = '"c_warm": lambda config: cal.median.get((key, read_storage, config, 1))'
LAMBDA_DISPATCH = '"c_dispatch": lambda config: c_dispatch(cal, key, LAMBDA_HINT_CALL[1], config, LAMBDA_HINT_CALL[0])'
LAMBDA_VALUES = "            values[config] = cell(config)\n"
LAMBDA_LOW, LAMBDA_HIGH = "low += a * ends[a < 0]", "high += a * ends[a > 0]"
OTHER_READ = '{"mmap": "pread", "pread": "mmap"}[read_storage]'
FIRST_CELL = "hdr1-page-1-only\tr3\t12\t3\tA / Skel\tpredicted(min/med/max)\t306/628/723\t514/628/723\n"

MUTATIONS = {
    "ignore_s": (CM, [("    total = -s * D\n", "    total = -D\n")]),
    "c_warm_from_config_u": (CM, [(WARM, WARM.replace("config", '"u"')), (WARM_HDR1, WARM_HDR1.replace("config", '"u"'))]),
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
        "storage", '{"mmap": "pread", "pread": "mmap"}.get(storage, storage)')),
        (WARM_HDR1, WARM_HDR1.replace("storage", '{"mmap": "pread", "pread": "mmap"}.get(storage, storage)'))]),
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
    "sleep_end_takes_its_l_from_config_u": (CM, [(SLEEP_L, SLEEP_L.replace("config", '"u"'))]),
    "sleep_end_takes_its_l_from_the_other_storage": (CM, [(SLEEP_L, SLEEP_L.replace(
        "storage", '{"mmap": "pread", "pread": "mmap"}.get(storage, storage)'))]),
    "sleep_interval_ends_both_page1": (CM, [('else tuple(HDR1_SLEEP_ENDS)', 'else ("page1", "page1")')]),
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
    "squashfs_block_fill_reaches_the_next_block": (CM, [("lambda b, kind: (b,)", "lambda b, kind: (b, b + 1)")]),
    "squashfs_delivery_l_miss_not_charged": (CM, [('coefficient["L_miss", e.kind] -= share',
                                                   'coefficient["L_miss", e.kind] -= 0')]),
    "squashfs_delivery_l_miss_of_a_page_event": (CM, [('coefficient["L_miss", e.kind] -= share',
                                                       'coefficient["L_miss", "page"] -= share')]),
    "squashfs_warm_block_cell_ignored": (CM, [('block=C_WARM["block" if block_is_calibrated else "page"]',
                                               'block=C_WARM["page"]')]),
    "squashfs_block_c_warm_from_the_other_read_storage": (CM, [(LAMBDA_WARM, LAMBDA_WARM.replace(
        "read_storage", f'({OTHER_READ} if key == "warm_page" else read_storage)'))]),
    "lambda_c_warm_from_the_other_read_storage": (CM, [(LAMBDA_WARM, LAMBDA_WARM.replace("read_storage", OTHER_READ))]),
    "lambda_c_dispatch_from_posix_fadvise": (CM, [('LAMBDA_HINT_CALL = ("dispatch_madv", "mmap")',
                                                   'LAMBDA_HINT_CALL = ("dispatch", "mmap")')]),
    "lambda_c_dispatch_posix_fadvise_on_the_read_path": (CM, [(LAMBDA_DISPATCH, LAMBDA_DISPATCH.replace(
        "LAMBDA_HINT_CALL[1], config, LAMBDA_HINT_CALL[0]", "read_storage, config"))]),
    "lambda_c_fixed_from_the_warmer": (CM, [('"c_fixed": lambda config: (cal.c_fixed_handler or {}).get((key, config))}',
                                            '"c_fixed": lambda config: cal.c_fixed.get((key, config))}')]),
    "lambda_c_init_added_to_c_fixed": (CM, [('"c_fixed": lambda config: (cal.c_fixed_handler or {}).get((key, config))}',
                                            '"c_fixed": lambda config: (cal.c_fixed_handler or {}).get((key, config)) + '
                                            'sum(v or 0 for (_, _, c), v in (cal.c_init or {}).items() if c == config)}')]),
    "sleep_pages1to4_end_costed_as_lmiss_hdr4": (CM, [('HDR1_SLEEP_ENDS = {"page1": "lmiss_hdr1_p1", "pages1to4": "lmiss_hdr1_p4"}',
                                                      'HDR1_SLEEP_ENDS = {"page1": "lmiss_hdr1_p1", "pages1to4": "lmiss_hdr4"}')]),
    "sleep_page1_end_costed_as_busy_lmiss_hdr1": (CM, [('HDR1_SLEEP_ENDS = {"page1": "lmiss_hdr1_p1", "pages1to4": "lmiss_hdr1_p4"}',
                                                       'HDR1_SLEEP_ENDS = {"page1": "lmiss_hdr1", "pages1to4": "lmiss_hdr1_p4"}')]),
    "sleep_missing_outcome_filled_by_the_other": (CM, [(
        "            l_miss = cal.median.get((HDR1_SLEEP_ENDS[hdr1_as], storage, config, 1))\n",
        "            l_miss = (cal.median.get((HDR1_SLEEP_ENDS[hdr1_as], storage, config, 1))\n"
        "                      or cal.median.get((\"lmiss_hdr1_p4\", storage, config, 1))\n"
        "                      or cal.median.get((\"lmiss_hdr1_p1\", storage, config, 1)))\n")]),
    "sleep_ends_swapped": (CM, [('    headers = ("hdr1",) if CONFIGS[config] == "busy" else tuple(HDR1_SLEEP_ENDS)',
                                '    headers = ("hdr1",) if CONFIGS[config] == "busy" else tuple(reversed(HDR1_SLEEP_ENDS))')]),
    "workstation_calibrations_without_amendment_9": (CM, [("WORKSTATION_CALIBRATIONS = (CALIBRATION_A, CALIBRATION_AMEND9)",
                                                          "WORKSTATION_CALIBRATIONS = (CALIBRATION_A,)")]),
    "lambda_c_init_from_amendment_7": (CM, [("LAMBDA_C_INIT = CALIBRATION_AMEND8", "LAMBDA_C_INIT = CALIBRATION_AMEND7")]),
    "c_init_duplicates_silently_overwritten": (CM, [("""                if (f[0], f[1], f[2]) in c_init:
                    raise ValueError""", """                if False:
                    raise ValueError""")]),
    "lambda_calibrations_without_amendment_7": (CM, [("LAMBDA_CALIBRATIONS = (CALIBRATION_A, CALIBRATION_AMEND6, CALIBRATION_AMEND7, CALIBRATION_AMEND8)",
                                                      "LAMBDA_CALIBRATIONS = (CALIBRATION_A, CALIBRATION_AMEND6, CALIBRATION_AMEND8)")]),
    "c_init_section_read_as_handler_c_fixed": (CM, [('"c_init" if line.startswith("# c_init per") else',
                                                    '"c_fixed_handler" if line.startswith("# c_init per") else')]),
    "lambda_calibrations_without_amendment_6": (CM, [("LAMBDA_CALIBRATIONS = (CALIBRATION_A, CALIBRATION_AMEND6, CALIBRATION_AMEND7, CALIBRATION_AMEND8)",
                                                      "LAMBDA_CALIBRATIONS = (CALIBRATION_A, CALIBRATION_AMEND7, CALIBRATION_AMEND8)")]),
    "s_interval_collapsed_to_s_1": (CM, [(SHARES, "    return (hi,)")]),
    "s_interval_collapsed_to_s_0": (CM, [(SHARES, "    return (lo,)")]),
    "s_interval_collapsed_to_its_midpoint": (CM, [(SHARES, "    return ((lo + hi) / 2,)")]),
    "workstation_s_interval_collapsed_to_s_1": (CM, [("for share in _shares(s) for h in headers)",
                                                      "for share in _shares(s)[-1:] for h in headers)")]),
    "workstation_s_interval_ends_not_ordered": (CM, [("else (min(ends), max(ends)))", "else (ends[0], ends[-1]))")]),
    "workstation_s_interval_drops_a_missing_end": (CM, [
        ("(None, None) if None in ends else (min(ends), max(ends))",
         "(min(e for e in ends if e is not None), max(e for e in ends if e is not None))")]),
    "lambda_s_interval_collapsed_to_s_1": (CM, [("    for share in _shares(s):", "    for share in _shares(s)[-1:]:")]),
    "lambda_s_interval_collapsed_to_s_0": (CM, [("    for share in _shares(s):", "    for share in _shares(s)[:1]:")]),
    "lambda_interval_from_configuration_u_only": (CM, [(LAMBDA_CONFIGS, 'LAMBDA_CONFIGS = ("u",)')]),
    "lambda_b14_left_out": (CM, [(LAMBDA_CONFIGS, 'LAMBDA_CONFIGS = ("u", "b100")')]),
    "lambda_b100_left_out": (CM, [(LAMBDA_CONFIGS, 'LAMBDA_CONFIGS = ("u", "b14")')]),
    "lambda_u_left_out": (CM, [(LAMBDA_CONFIGS, 'LAMBDA_CONFIGS = ("b100", "b14")')]),
    "lambda_u_w100_included": (CM, [(LAMBDA_CONFIGS, 'LAMBDA_CONFIGS = ("u", "u_w100", "b100", "b14")')]),
    "lambda_configuration_without_the_cell_dropped": (CM, [(LAMBDA_VALUES, LAMBDA_VALUES.replace(
        "values[config] = cell(config)", "if cell(config) is not None: values[config] = cell(config)"))]),
    "lambda_c_warm_ends_swapped_when_K_is_negative": (CM, [
        (LAMBDA_LOW, 'low += a * ends[a < 0 or name == "c_warm"]'),
        (LAMBDA_HIGH, 'high += a * ends[a > 0 and name != "c_warm"]')]),
    "lambda_ends_ignore_the_sign_of_the_coefficient": (CM, [(LAMBDA_LOW, "low += a * ends[0]"),
                                                            (LAMBDA_HIGH, "high += a * ends[1]")]),
    "lambda_l_miss_end_chosen_by_the_sign_of_K_alone": (CM, [
        (LAMBDA_LOW, 'low += a * ends[a < 0 and not (name == "L_miss" and K[key] > 0)]'),
        (LAMBDA_HIGH, 'high += a * ends[a > 0 or (name == "L_miss" and K[key] > 0)]')]),
    "lambda_header_c_warm_not_cancelled_between_hdr4_and_hdr1": (CM, [
        ('coefficient["c_warm", c_warm[kind]] -= n', 'coefficient["c_warm", c_warm[kind] + " " * (kind == "hdr1")] -= n'),
        ("cal.median.get((key, read_storage, config, 1))", "cal.median.get((key.strip(), read_storage, config, 1))")]),
    "lambda_hint_capped_at_the_workstation_read_ahead_cap": (CM, [(LAMBDA_RESIDENT, LAMBDA_RESIDENT.replace(
        "frozenset(pages)", "hinted_resident(ranges, cal.cap)"))]),
    "lambda_hint_fills_only_its_first_page": (CM, [(LAMBDA_RESIDENT, LAMBDA_RESIDENT.replace(
        "frozenset(pages)", "frozenset(start for start, _ in ranges)"))]),
    "lambda_hint_longer_than_full_up_to_assumed_resident": (CM, [(LAMBDA_CHECK, "    if False:\n")]),
    "lambda_long_hint_capped_to_its_first_full_up_to_pages": (CM, [
        (LAMBDA_CHECK, "    if False:\n"),
        (LAMBDA_RESIDENT, LAMBDA_RESIDENT.replace("frozenset(pages)", "hinted_resident(ranges, hint.full_up_to)"))]),
    "squashfs_long_hint_not_refused": (CM, [(LAMBDA_CHECK, LAMBDA_CHECK.replace(":", " and not st.sync_hints:"))]),
    "tmp_long_hint_not_refused": (CM, [(LAMBDA_CHECK, LAMBDA_CHECK.replace(":", " and st.sync_hints:"))]),
    "lambda_full_up_to_127": (CM, [(LAMBDA_HINT, "LAMBDA_HINT = LambdaHint(127, ")]),
    "lambda_full_up_to_129": (CM, [(LAMBDA_HINT, "LAMBDA_HINT = LambdaHint(129, ")]),
    "lambda_full_up_to_compared_inclusively": (CM, [(LAMBDA_CHECK, LAMBDA_CHECK.replace(">", ">="))]),
    "lambda_chunk_128": (CM, [(LAMBDA_RANGES, LAMBDA_RANGES.replace("WARM_CHUNK_PAGES", "128"))]),
    "lambda_chunk_64": (CM, [(LAMBDA_RANGES, LAMBDA_RANGES.replace("WARM_CHUNK_PAGES", "64"))]),
    "lambda_chunk_is_the_no_cap_range": (CM, [(LAMBDA_RANGES, LAMBDA_RANGES.replace("WARM_CHUNK_PAGES",
                                                                                     "hint.full_up_to"))]),
    "lambda_async_win_unchunked": (CM, [(LAMBDA_RANGES, LAMBDA_RANGES.replace(
        "form,", '"bulk" if form == "coalesce" else form,'))]),
    "lambda_refusal_does_not_name_the_source": (CM, [("make their range resident ({hint.source})",
                                                      "make their range resident (residency probe)")]),
    "lambda_c_dispatch_refusal_names_only_the_first_configuration": (CM, [
        ("            beyond.append(str(e))\n", "            raise\n")]),
    "workstation_chunk_128": (CM, [("WARM_CHUNK_PAGES = 32", "WARM_CHUNK_PAGES = 128")]),
    "lambda_tmp_rule_is_one_page_per_event": (CM, [("return Storage(STORAGE_RULE[read_storage], (), False)",
                                                    'return Storage("page", (), False)')]),
    "lambda_tmp_page_1_resident_after_init": (CM, [("return Storage(STORAGE_RULE[read_storage], (), False)",
                                                    "return Storage(STORAGE_RULE[read_storage], (1,), False)")]),
    "lambda_missing_parameter_counted_as_zero": (CM, [
        ("    if missing:\n        return Prediction(None, (None, None), tuple(missing))\n", "")]),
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
