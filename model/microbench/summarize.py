#!/usr/bin/env python3
"""Calibration values from one run_calib.py results directory (prereg/drafts/R4-calib.md).

  python3 -I model/microbench/summarize.py results/<date>-<sha>-<hash> > <dir>/calibration.tsv

Validity per sample (an invalid sample is dropped and counted by reason):
  rc        the timed syscall or load reported no error
  cold      no page of the file was resident before the timed section
  cpu_max   the scope's cpu.max equals the registered value (b100, b14)
  fault     lmiss on mmap took exactly one major fault
  pages     the event brought in exactly the pages its kind brings in (spec section 4), checked
            over pages p-17..p+16 for lmiss and 1-33 for the header kinds: lmiss on mmap the
            32-page read-around window p-16..p+15; lmiss on pread page p alone; lmiss_hdr4 pages
            1-4; lmiss_hdr1 pages 1-2 (page 2 primed, page 1 read)
            and the whole file holds no other resident page (post_file equals the count)
  primed    lmiss_hdr1: page 2 alone was resident among pages 1-33 before the spin
  minflt    lmiss and the header kinds: no minor fault in the timed section (calib writes its read
            buffer before the spin, so a fault there means something else ran)
  freq      scaling_cur_freq was readable at all three points
  delivered dispatch and cfixed: every hinted page became resident within 2 s
  list_cold cfixed: no page of the page list was resident before the warmer ran
  warmed    cfixed: the warmer reported warmed_pages = n
  (cfixed_handler, amendment 7: rc is the handler's hint calls minus those the kernel accepted, and
  delivered applies; list_cold and warmed do not: the handler holds its page list in memory from init)
  (cinit_handler, amendment 7: rc is 1 when the plan loading raised; cold also requires that no page
  of bundle.json was resident (bundle_resident); delivered does not apply: no hint is sent)

Values per cell, over valid samples:
  L_miss      median t_ns of lmiss, in us, per (storage, config)
  L_hdr,4     median t_ns of lmiss_hdr4 (SQLite's 16-byte header pread, cold over pages 1-4), in us,
              per (storage, config)
  L_hdr,1     median t_ns of lmiss_hdr1 (the same pread with page 2 resident: cold over page 1), in
              us, per (storage, config)
  c_dispatch  median of t_ns / n, in us per call, per (storage, config, k); per page = / k
  fit         per (storage, config), least squares of the three per-call medians on k:
              per-call = a + b * k (a: fixed cost of a call, b: cost per page)
  c_fixed     per (warmer mode, config), least squares of the median parse_us + deliver_us at
              each list size N: send(N) = c_fixed + slope * N; c_fixed is the intercept
  c_fixed_handler  amendment 7: the same fit of the median t_ns of handler.Hints.deliver at each N,
              per (hint form, config), in its own section so that it never stands in for the
              warmer's c_fixed when both files are loaded; the handler's chunked form is printed as
              coalesce, the warmer mode costmodel.ARMS names for window-chunked delivery
  c_init      amendment 7, descriptive, never part of dT: median t_ns of cinit_handler, the handler's
              build of the hint list during init (plan_offsets, bounds check, offset array, Hints), per
              (plan label, hint form, config); the main table's k is the label's index in cinit_labels.
              Its own section gives the median of each build part and, labelled as not c_init, of the
              bundle read and parse, which are harness artefacts (spec v14 section 5). Amendment 8: the
              same on the handler pinned at 39fcefa, whose build is its hint_build lap (each set's offsets
              once, bounds check, integer check, Hints; spec v16 section 5); no c_fixed section
  95% CI      cluster bootstrap over rounds (rounds resampled with replacement, samples pooled,
              median), BOOT resamples. A cell meets the precision target when the half-width is
              at most 5% of the median; cells that miss it are reported as they are, with no
              added samples. A cell whose valid samples come from fewer than two rounds has no
              cluster interval: its CI is printed as n/a and it does not meet the target.
The first line states whether raw.csv holds every sample of the design.
c_warm and the saving (amendment 2), per (storage, config):
  c_warm      median t_ns of warm_page (first touch of a page already in the page cache) and of
              warm_hdr (the header pread with page 1 already in the cache), in us, with CI
  saved       L_miss - c_warm for each cold read kind: median of lmiss minus median of warm_page,
              median of lmiss_hdr4 / lmiss_hdr1 minus median of warm_hdr, in us, both medians over
              the rounds where both cells have valid samples (the row states how many); CI by the
              same cluster bootstrap over those rounds, the two medians taken over the same
              resampled rounds. The c_warm CI is the main table's. One row per (cold kind,
              storage, config), saying so when either cell has no valid sample.
Immediate repeat (described only): per cold read cell, median t_warm_ns (the same read repeated
at once) and median of the per-sample t_ns - t_warm_ns.
Per CPU configuration, over all valid samples: the distribution of scaling_cur_freq after the
spin, before and after the timed section (count per 500 MHz bin, and p10, p50, p90), and the
throttle counters of the spin-and-wait and of the timed section (share of samples with
nr_throttled > 0, total and median throttled_usec).

Mechanism columns (descriptive): resident pages in the 32-page window after an lmiss (pages
1-32 after a header kind), the share of samples throttled during the timed section, per-call
time at each checkpoint j, the median scaling_cur_freq after the spin, before and after the
timed section, and the median idle time before the timed section.
"""
import csv
import random
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_calib  # noqa: E402

BOOT = 10000
PRECISION = 0.05
DESIGN = run_calib.DESIGN
rng = random.Random(DESIGN["seed"])


COLD_KINDS = ("lmiss", "lmiss_hdr4", "lmiss_hdr1")
DISPATCH_KINDS = ("dispatch", "dispatch_madv")
# Amendment 9: what an lmiss_hdr1 sample read, from the pages 1-33 and the file's resident count after it.
HDR1_OUTCOME_QUANTITY = {"page1": "lmiss_hdr1_p1", "pages1to4": "lmiss_hdr1_p4", "other": "lmiss_hdr1_other"}


def hdr1_outcome(r):
    if r["post_pages"] == "1-2" and int(r["post_file"]) == 2:
        return "page1"
    if r["post_pages"] == "1-4" and int(r["post_file"]) == 4:
        return "pages1to4"
    return "other"
CFIXED_KINDS = ("cfixed", "cfixed_handler")
DELIVERY_KINDS = DISPATCH_KINDS + CFIXED_KINDS
# c_fixed section per cfixed quantity: title, descriptive column header(s), each column's value per sample
CFIXED_SECTION = {
    "cfixed": ("# c_fixed per (warmer mode, config): send us (parse + deliver) = c_fixed + slope * N over the cell medians",
               "median parse_us at each N", (lambda r: float(r["w_parse_us"]),)),
    "cfixed_handler": ("# c_fixed_handler per (warmer mode, config): handler.Hints.deliver us = c_fixed + slope * N "
                       "over the cell medians; chunked is printed as coalesce",
                       "median Hints() construction us (init, not timed) at each N\tmedian C loop us at each N",
                       (lambda r: int(r["hints_ns"]) / 1000, lambda r: (int(r["c_last_ns"]) - int(r["c_first_ns"])) / 1000)),
}
MODE_NAME = {"chunked": "coalesce"}
WARM_OF = {"lmiss": "warm_page", "lmiss_hdr4": "warm_hdr", "lmiss_hdr1": "warm_hdr"}
EXPECTED_COUNT = {"lmiss": lambda r: 32 if r["storage"] == "mmap" else 1,
                  "lmiss_hdr4": lambda r: 4, "lmiss_hdr1": lambda r: 2,
                  "warm_page": lambda r: 1, "warm_hdr": lambda r: 1}
EXPECTED_PRIMED = {"lmiss_hdr1": lambda r: "2-2", "warm_page": lambda r: f"{r['page']}-{r['page']}",
                   "warm_hdr": lambda r: "1-1"}
EXPECTED_MINFLT = {"warm_page": lambda r: 1 if r["storage"] == "mmap" else 0}
EXPECTED_PAGES = {
    "lmiss": lambda r: (f"{int(r['page']) - 16}-{int(r['page']) + 15}" if r["storage"] == "mmap"
                        else f"{r['page']}-{r['page']}"),
    "lmiss_hdr4": lambda r: "1-4",
    "lmiss_hdr1": lambda r: "1-2",
    "warm_page": lambda r: f"{r['page']}-{r['page']}",
    "warm_hdr": lambda r: "1-1",
}


def invalid_reason(r):
    cfg = DESIGN["configs"][r["config"]]
    if int(r["rc"]) != 0:
        return "rc"
    if int(r["pre_resident"]) != 0 or (r["quantity"] == "cinit_handler" and int(r["bundle_resident"]) != 0):
        return "cold"
    if cfg["cpu_max"] and r["cpu_max"] != cfg["cpu_max"]:
        return "cpu_max"
    if r["quantity"] == "lmiss" and r["storage"] == "mmap" and int(r["majflt"]) != 1:
        return "fault"
    if r["quantity"] in ("warm_page", "warm_hdr") and int(r["majflt"]) != 0:
        return "fault"
    if r["quantity"] in EXPECTED_PRIMED and r["primed"] != EXPECTED_PRIMED[r["quantity"]](r):
        return "primed"
    by_outcome = DESIGN.get("hdr1_by_outcome") and r["quantity"] == "lmiss_hdr1"
    if r["quantity"] in EXPECTED_PAGES and not by_outcome and (
            r["post_pages"] != EXPECTED_PAGES[r["quantity"]](r)
            or int(r["post_file"]) != EXPECTED_COUNT[r["quantity"]](r)):
        return "pages"
    if r["quantity"] in EXPECTED_PAGES and int(r["minflt"]) != EXPECTED_MINFLT.get(r["quantity"], lambda r: 0)(r):
        return "minflt"
    if min(int(r["freq_spin_khz"]), int(r["freq_pre_khz"]), int(r["freq_post_khz"])) <= 0:
        return "freq"
    cap = int(r.get("ra_pages") or 0)
    if cap > 0:
        want = int(r["n"]) * min(int(r["k"]), cap)
        if r["quantity"] in DELIVERY_KINDS and not int(r["delivered"]) == int(r["delivered_head"]) == want:
            return "delivered"
    elif r["quantity"] in DELIVERY_KINDS and int(r["delivered"]) != int(r["n"]) * int(r["k"]):
        return "delivered"
    if r["quantity"] == "cfixed" and int(r["list_resident"]) != 0:
        return "list_cold"
    if r["quantity"] == "cfixed" and int(r["w_warmed"]) != int(r["n"]):
        return "warmed"
    return None


def size(r):
    """The cell's size axis: k pages per hint for dispatch, list size N for cfixed, else 1."""
    return int(r["n"]) if r["quantity"] in CFIXED_KINDS else int(r["k"])


def value_us(r):
    t = int(r["t_ns"]) / 1000
    return t / int(r["n"]) if r["quantity"] in DISPATCH_KINDS else t


def fit(pts):
    """Least squares v = a + b * x over [(x, v)]; (a, b)."""
    mx = statistics.fmean(x for x, _ in pts)
    mv = statistics.fmean(v for _, v in pts)
    b = sum((x - mx) * (v - mv) for x, v in pts) / sum((x - mx) ** 2 for x, _ in pts)
    return mv - b * mx, b


def cluster_ci(by_round):
    rounds = list(by_round)
    if len(rounds) < 2:
        return None
    meds = sorted(statistics.median([v for rr in rng.choices(rounds, k=len(rounds)) for v in by_round[rr]])
                  for _ in range(BOOT))
    return meds[int(0.025 * BOOT)], meds[int(0.975 * BOOT) - 1]


def cluster_ci_diff(a_by_round, b_by_round):
    """CI of median(a) - median(b), resampling the rounds both have, the same rounds for both."""
    rounds = sorted(set(a_by_round) & set(b_by_round))
    if len(rounds) < 2:
        return None
    diffs = []
    for _ in range(BOOT):
        pick = rng.choices(rounds, k=len(rounds))
        diffs.append(statistics.median([v for rr in pick for v in a_by_round[rr]])
                     - statistics.median([v for rr in pick for v in b_by_round[rr]]))
    diffs.sort()
    return diffs[int(0.025 * BOOT)], diffs[int(0.975 * BOOT) - 1]


def fmt_ci(ci):
    return ("n/a", "n/a") if ci is None else (f"{ci[0]:.3f}", f"{ci[1]:.3f}")


def main():
    global DESIGN, rng
    d = Path(sys.argv[1])
    run_calib.use(run_calib.design_of(d))
    DESIGN = run_calib.DESIGN
    rng = random.Random(DESIGN["seed"])
    rows = list(csv.DictReader(open(d / "raw.csv")))
    design = sum(len(rs) for _, _, rs in run_calib.schedule())
    print(f"# raw.csv holds {len(rows)} of the design's {design} samples: "
          f"{'complete' if len(rows) == design else 'INCOMPLETE'}")
    cells, bad = {}, {}
    for r in rows:
        key = (r["quantity"], r["storage"], r["config"], size(r))
        why = invalid_reason(r)
        if why:
            bad.setdefault(key, {}).setdefault(why, 0)
            bad[key][why] += 1
        else:
            if DESIGN.get("hdr1_by_outcome") and r["quantity"] == "lmiss_hdr1":
                key = (HDR1_OUTCOME_QUANTITY[hdr1_outcome(r)],) + key[1:]
            cells.setdefault(key, []).append(r)

    print("quantity\tstorage\tconfig\tk or N\tvalid\tinvalid (reason:count)\tmedian us\tCI lo\tCI hi\t"
          "hw/median\tmeets 5%\tp10\tp90\tthrottled share\twindow resident median\t"
          "MHz after spin\tMHz before timed\tMHz after timed\tidle ms\tper-call us at checkpoints j")
    medians, cis = {}, {}
    for key in sorted(set(cells) | set(bad)):
        q, st, cfg, k = key
        rs = cells.get(key, [])
        inv = ";".join(f"{w}:{n}" for w, n in sorted(bad.get(key, {}).items())) or "0"
        if not rs:
            print(f"{q}\t{st}\t{cfg}\t{k}\t0\t{inv}" + "\t" * 14)
            continue
        vals = [value_us(r) for r in rs]
        by_round = {}
        for r, v in zip(rs, vals):
            by_round.setdefault(r["round"], []).append(v)
        med = statistics.median(vals)
        ci = cluster_ci(by_round)
        cis[key] = ci
        lo, hi = fmt_ci(ci)
        hw = None if ci is None else (ci[1] - ci[0]) / 2 / med
        dec = statistics.quantiles(vals, n=10)
        thr = sum(int(r["timed_nr_throttled"]) > 0 for r in rs) / len(rs)
        win = statistics.median(int(r["post_window"]) for r in rs) if q in EXPECTED_PAGES else ""
        mhz = [statistics.median(int(r[c]) for r in rs) / 1000
               for c in ("freq_spin_khz", "freq_pre_khz", "freq_post_khz")]
        idle = statistics.median(float(r["idle_us"]) for r in rs) / 1000
        cps = ""
        if q in DISPATCH_KINDS:
            per_j = {}
            for r in rs:
                for item in r["checkpoints"].split(";"):
                    j, ns = map(int, item.split(":"))
                    per_j.setdefault(j, []).append(ns / 1000 / j)
            cps = " ".join(f"{j}:{statistics.median(v):.2f}" for j, v in sorted(per_j.items()))
        medians[key] = med
        print(f"{q}\t{st}\t{cfg}\t{k}\t{len(rs)}\t{inv}\t{med:.3f}\t{lo}\t{hi}\t"
              f"{'n/a' if hw is None else f'{hw:.3f}'}\t"
              f"{'no (fewer than 2 rounds)' if hw is None else ('yes' if hw <= PRECISION else 'no')}\t{dec[0]:.3f}\t{dec[-1]:.3f}\t{thr:.2f}\t{win}\t"
              f"{mhz[0]:.0f}\t{mhz[1]:.0f}\t{mhz[2]:.0f}\t{idle:.1f}\t{cps}")

    print()
    print("# saving per avoided cold read: L_miss - c_warm, c_warm = first touch of a page already in the cache")
    print("cold kind\tstorage\tconfig\tL_miss median us\tc_warm kind\tc_warm median us\tc_warm CI lo\tc_warm CI hi\t"
          "saved median us\tsaved CI lo\tsaved CI hi\trounds used (cold, warm)")
    for q in COLD_KINDS:
        for st in DESIGN["storages"]:
            for cfg in sorted(DESIGN["configs"]):
                key, wkey = (q, st, cfg, 1), (WARM_OF[q], st, cfg, 1)
                if key not in cells or wkey not in cells:
                    which = "cold" if key not in cells else "warm"
                    print(f"{q}\t{st}\t{cfg}\t\t{WARM_OF[q]}\t\t\t\tno valid {which} samples")
                    continue
                wl, wh = fmt_ci(cis[wkey])
                cold_r, warm_r = {}, {}
                for r in cells[key]:
                    cold_r.setdefault(r["round"], []).append(value_us(r))
                for r in cells[wkey]:
                    warm_r.setdefault(r["round"], []).append(value_us(r))
                common = sorted(set(cold_r) & set(warm_r))
                if not common:
                    print(f"{q}\t{st}\t{cfg}\t{medians[key]:.3f}\t{WARM_OF[q]}\t{medians[wkey]:.3f}\t{wl}\t{wh}\t"
                          f"no round with both\t\t\t0 ({len(cold_r)}, {len(warm_r)})")
                    continue
                saved = (statistics.median([v for rr in common for v in cold_r[rr]])
                         - statistics.median([v for rr in common for v in warm_r[rr]]))
                sl, shi = fmt_ci(cluster_ci_diff(cold_r, warm_r))
                print(f"{q}\t{st}\t{cfg}\t{medians[key]:.3f}\t{WARM_OF[q]}\t{medians[wkey]:.3f}\t{wl}\t{wh}\t"
                      f"{saved:.3f}\t{sl}\t{shi}\t{len(common)} ({len(cold_r)}, {len(warm_r)})")

    print()
    print("# immediate repeat (described only): the same read repeated at once after the cold read")
    print("quantity\tstorage\tconfig\tvalid\tL_miss median us\trepeat median us\tCI lo\tCI hi\t"
          "t_ns - repeat median us\tCI lo\tCI hi")
    for key in sorted(cells):
        q, st, cfg, _ = key
        if q not in COLD_KINDS:
            continue
        rs = cells[key]
        warm, saved = {}, {}
        for r in rs:
            warm.setdefault(r["round"], []).append(int(r["t_warm_ns"]) / 1000)
            saved.setdefault(r["round"], []).append((int(r["t_ns"]) - int(r["t_warm_ns"])) / 1000)
        wl, wh = fmt_ci(cluster_ci(warm))
        sl, shi = fmt_ci(cluster_ci(saved))
        print(f"{q}\t{st}\t{cfg}\t{len(rs)}\t{medians[key]:.3f}\t"
              f"{statistics.median(v for vs in warm.values() for v in vs):.3f}\t{wl}\t{wh}\t"
              f"{statistics.median(v for vs in saved.values() for v in vs):.3f}\t{sl}\t{shi}")

    valid = [r for rs in cells.values() for r in rs]
    print()
    print("# scaling_cur_freq per configuration over valid samples: count per 500 MHz bin, p10 p50 p90 (MHz)")
    print("config\tpoint\tn\tp10\tp50\tp90\tbins (lower MHz:count)")
    for cfg in sorted(DESIGN["configs"]):
        rs = [r for r in valid if r["config"] == cfg]
        for col, name in (("freq_spin_khz", "after spin"), ("freq_pre_khz", "before timed"), ("freq_post_khz", "after timed")):
            mhz = sorted(int(r[col]) / 1000 for r in rs)
            if len(mhz) < 2:
                print(f"{cfg}\t{name}\t{len(mhz)}")
                continue
            q = statistics.quantiles(mhz, n=10)
            bins = {}
            for v in mhz:
                bins[int(v // 500) * 500] = bins.get(int(v // 500) * 500, 0) + 1
            print(f"{cfg}\t{name}\t{len(mhz)}\t{q[0]:.0f}\t{statistics.median(mhz):.0f}\t{q[-1]:.0f}\t"
                  + " ".join(f"{b}:{n}" for b, n in sorted(bins.items())))

    print()
    print("# throttle counters per configuration over valid samples")
    print("config\tsection\tn\tshare nr_throttled>0\ttotal nr_throttled\ttotal throttled_usec\tmedian throttled_usec")
    for cfg in sorted(DESIGN["configs"]):
        rs = [r for r in valid if r["config"] == cfg]
        for sec in ("wait", "timed"):
            nt = [int(r[f"{sec}_nr_throttled"]) for r in rs]
            tu = [int(r[f"{sec}_throttled_usec"]) for r in rs]
            if not rs:
                print(f"{cfg}\t{sec}\t0")
                continue
            print(f"{cfg}\t{sec}\t{len(rs)}\t{sum(x > 0 for x in nt) / len(rs):.3f}\t{sum(nt)}\t{sum(tu)}\t"
                  f"{statistics.median(tu):.0f}")

    print()
    print("# c_dispatch fit per (storage, config): per-call us = a + b * k over the cell medians")
    print("storage\tconfig\ta (us per call)\tb (us per page)")
    for st in DESIGN["storages"]:
        for cfg in sorted(DESIGN["configs"]):
            dq = DESIGN.get("dispatch_quantity", "dispatch")
            pts = [(k, medians[(dq, st, cfg, k)]) for k, _ in DESIGN["dispatch_kn"] if (dq, st, cfg, k) in medians]
            if len(pts) < 2:
                print(f"{st}\t{cfg}\t\t")
                continue
            a, b = fit(pts)
            print(f"{st}\t{cfg}\t{a:.3f}\t{b:.4f}")

    q = DESIGN.get("cfixed_quantity", "cfixed")
    if q in CFIXED_SECTION:    # amendment 8 measures no c_fixed (cfixed_quantity None)
        title, extra, values = CFIXED_SECTION[q]
        print()
        print(title)
        print(f"mode\tconfig\tc_fixed (us)\tslope (us per page)\t{extra}")
        for mode in DESIGN["cfixed_modes"]:
            for cfg in sorted(DESIGN["configs"]):
                keys = [(q, mode, cfg, n) for n in DESIGN["cfixed_n"] if (q, mode, cfg, n) in medians]
                if len(keys) < 2:
                    print(f"{MODE_NAME.get(mode, mode)}\t{cfg}\t\t\t" + "\t" * (len(values) - 1))
                    continue
                a, b = fit([(k[3], medians[k]) for k in keys])
                desc = "\t".join(" ".join(f"{k[3]}:{statistics.median(v(r) for r in cells[k]):.2f}" for k in keys)
                                 for v in values)
                print(f"{MODE_NAME.get(mode, mode)}\t{cfg}\t{a:.3f}\t{b:.4f}\t{desc}")

    if DESIGN.get("cinit_labels"):
        q = DESIGN["cinit_quantity"]
        what, parts = run_calib.CINIT_BUILD[run_calib.NAME]
        print()
        print(f"# c_init per (label, form, config): median us over valid samples; c_init is the build of the hint "
              f"list ({what}); read and parse of bundle.json are harness artefacts, not c_init")
        print("label\tform\tconfig\tvalid\tpages median\tcalls median\tc_init median us\t"
              + "".join(f"{header}\t" for _, header in parts)
              + "not c_init: read median us\tnot c_init: parse median us")
        for i, label in enumerate(DESIGN["cinit_labels"], 1):
            for form in DESIGN["cinit_forms"]:
                for cfg in sorted(DESIGN["configs"]):
                    rs = cells.get((q, form, cfg, i), [])
                    if not rs:
                        print(f"{label}\t{form}\t{cfg}\t0" + "\t" * (5 + len(parts)))
                        continue
                    med = lambda c, scale=1000: statistics.median(int(r[c]) for r in rs) / scale
                    print(f"{label}\t{form}\t{cfg}\t{len(rs)}\t{med('pages', 1):g}\t{med('calls', 1):g}\t"
                          f"{med('t_ns'):.3f}\t" + "".join(f"{med(c):.3f}\t" for c, _ in parts)
                          + f"{med('read_ns'):.3f}\t{med('parse_ns'):.3f}")

    if DESIGN.get("hdr1_by_outcome"):
        print()
        print("# L_hdr,1 by outcome (amendment 9): each valid lmiss_hdr1 sample classified by the pages it read; "
              "page1 = pages 1-2 resident and 2 in the file, pages1to4 = pages 1-4 and 4, other = anything else "
              "(counted, not costed)")
        print("storage\tconfig\tvalid\tpage1\tpages1to4\tother\tpage1 share\tpages1to4 share\t"
              "page1 median us\tpage1 CI\tpages1to4 median us\tpages1to4 CI")
        for st in DESIGN["storages"]:
            for cfg in sorted(DESIGN["configs"]):
                n = {o: len(cells.get((q, st, cfg, 1), [])) for o, q in HDR1_OUTCOME_QUANTITY.items()}
                total = sum(n.values())
                cost = []
                for o in ("page1", "pages1to4"):
                    key = (HDR1_OUTCOME_QUANTITY[o], st, cfg, 1)
                    ci = cis.get(key)
                    cost += [f"{medians[key]:.3f}" if key in medians else "",
                             f"{ci[0]:.3f}-{ci[1]:.3f}" if ci else ""]
                share = lambda o: f"{n[o] / total:.3f}" if total else ""
                print(f"{st}\t{cfg}\t{total}\t{n['page1']}\t{n['pages1to4']}\t{n['other']}\t{share('page1')}\t"
                      f"{share('pages1to4')}\t" + "\t".join(cost))


if __name__ == "__main__":
    main()
