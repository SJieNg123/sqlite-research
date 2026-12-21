#!/usr/bin/env python3
"""Judge for probe D (prereg/R4-calib-D.md). Committed before the run; not changed after it.

    python3 -I model/probes/hdr1_delay_judge.py results/<D dir>     # writes <D dir>/judge.txt

Sample validity (invalid samples are dropped and counted by reason):
  rc        the 16-byte pread returned 16 bytes
  cold      no page of the file was resident after the reset (pre_resident 0)
  primed    pages 1-33 just after the hint landed: exactly "2-2"
  freq      the three scaling_cur_freq readings are > 0

Outcome of a valid sample, from pages 1-33 and the file's resident count after the pread:
  P1  "1-2" and 2 pages in the file   (the pread read page 1 only)
  P4  "1-4" and 4 pages in the file   (the pread read pages 1 to 4)
  other                                (anything else; counted and listed)

Gates (verdict withheld for a storage if one fails for it):
  D        raw.csv holds exactly the design's samples (every idx once, every cell its count)
  N        every cell of the storage has at least 80% valid samples
  F_busy   median freq_pre of the cells none/0, busy/1, busy/10, busy/100 is >= 4000 MHz each
  I_busy   median idle_us of busy/1, busy/10, busy/100 is <= 500 us each
  I_sleep  median idle_us of sleep/100 is >= 90,000 us   (needed only for "CPU state" and "not reproduced")
  Frequency in the sleep cells is described, not gated: scaling_cur_freq read right after a wake-up
  can show either the idle or a ramped value (A's u_w100: p50 624, p90 3629 MHz).

Decision per storage, with p4(mode, d) the share of P4 among valid samples and base = p4(none, 0):
  base must be <= 0.15 (d = 0 reads page 1 only, as A's config u); otherwise "undetermined: d=0 differs".
  changes(mode)  p4(mode, 100) - base >= 0.50
  flat(mode)     |p4(mode, d) - base| <= 0.15 for every d in {1, 10, 100}
  "time"            changes(busy)                                (F_busy, I_busy)
  "CPU state"       flat(busy) and changes(sleep)                (F_busy, I_busy, I_sleep)
  "not reproduced"  flat(busy) and flat(sleep)                   (F_busy, I_busy, I_sleep)
  otherwise "undetermined"
Overall: the storages' verdict if both agree; otherwise each storage's verdict and no overall one.
Everything else printed (latency, frequency, time since the hint, idle time, other outcomes) is
described only.
"""
import collections
import csv
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hdr1_delay_run import DESIGN, schedule  # noqa: E402

BASE_MAX, CHANGE_MIN, FLAT_MAX = 0.15, 0.50, 0.15
VALID_MIN = 0.80
F_BUSY_MIN_KHZ, IDLE_BUSY_MAX_US, IDLE_SLEEP_MIN_US = 4_000_000, 500.0, 90_000.0


def invalid(r):
    if int(r["rc"]) != 0:
        return "rc"
    if int(r["pre_resident"]) != 0:
        return "cold"
    if r["primed"] != "2-2":
        return "primed"
    if min(int(r["freq_hint_khz"]), int(r["freq_pre_khz"]), int(r["freq_post_khz"])) <= 0:
        return "freq"
    return None


def outcome(r):
    if r["post_pages"] == "1-2" and int(r["post_file"]) == 2:
        return "P1"
    if r["post_pages"] == "1-4" and int(r["post_file"]) == 4:
        return "P4"
    return "other"


def med(xs):
    return statistics.median(xs) if xs else float("nan")


def main():
    d = Path(sys.argv[1])
    rows = list(csv.DictReader(open(d / "raw.csv")))
    out = []
    say = out.append
    cells = [(st, m, w) for st in DESIGN["storages"] for m, w in DESIGN["waits"]]

    want = collections.Counter((st, m, w) for _, rs in schedule() for _, st, m, w in rs)
    got = collections.Counter((r["storage"], r["mode"], int(r["d_ms"])) for r in rows)
    want_idx = sorted(i for _, rs in schedule() for i, *_ in rs)
    got_idx = sorted(int(r["idx"]) for r in rows)
    gate_d = got == want and got_idx == want_idx
    say(f"{d.name}: {len(rows)} samples; design {sum(want.values())} in {len(want)} cells")
    say(f"D  data is the registered design: {'yes' if gate_d else 'no'}")

    by = collections.defaultdict(list)
    bad = collections.defaultdict(collections.Counter)
    for r in rows:
        k = (r["storage"], r["mode"], int(r["d_ms"]))
        why = invalid(r)
        if why:
            bad[k][why] += 1
        else:
            by[k].append(r)

    say("\ncell (storage mode d_ms): valid/total, invalid reasons, P1 P4 other, p4, median freq_pre MHz, "
        "median idle_us, median since_hint_us, median t_ns us by outcome")
    p4 = {}
    for k in cells:
        rs, n = by[k], want[k]
        oc = collections.Counter(outcome(r) for r in rs)
        p4[k] = oc["P4"] / len(rs) if rs else float("nan")
        lat = {o: med([int(r["t_ns"]) / 1000 for r in rs if outcome(r) == o]) for o in ("P1", "P4", "other")}
        say(f"   {k[0]} {k[1]} {k[2]}: {len(rs)}/{n}, {dict(bad[k]) or '-'}, P1 {oc['P1']} P4 {oc['P4']} "
            f"other {oc['other']}, p4 {p4[k]:.2f}, freq {med([int(r['freq_pre_khz']) for r in rs]) / 1000:.0f}, "
            f"idle {med([float(r['idle_us']) for r in rs]):.1f}, since hint {med([float(r['since_hint_us']) for r in rs]):.0f}, "
            f"t_ns P1 {lat['P1']:.1f} P4 {lat['P4']:.1f} other {lat['other']:.1f}")

    say("\nother outcomes (post_pages, post_file): count")
    oth = collections.Counter((r["storage"], r["mode"], r["d_ms"], r["post_pages"], r["post_file"])
                              for k in cells for r in by[k] if outcome(r) == "other")
    for k, v in sorted(oth.items()):
        say(f"   {k}: {v}")
    if not oth:
        say("   none")

    verdicts = {}
    for st in DESIGN["storages"]:
        say(f"\nstorage {st}")
        ks = [k for k in cells if k[0] == st]
        g_n = all(len(by[k]) >= VALID_MIN * want[k] for k in ks)
        fb = [med([int(r["freq_pre_khz"]) for r in by[k]]) for k in ks if k[1] in ("none", "busy")]
        g_fbusy = bool(fb) and all(f >= F_BUSY_MIN_KHZ for f in fb)
        ib = [med([float(r["idle_us"]) for r in by[k]]) for k in ks if k[1] == "busy"]
        g_ibusy = bool(ib) and all(i <= IDLE_BUSY_MAX_US for i in ib)
        isl = med([float(r["idle_us"]) for r in by[(st, "sleep", 100)]])
        g_isleep = isl >= IDLE_SLEEP_MIN_US
        say(f"   N {'yes' if g_n else 'no'}; F_busy {'yes' if g_fbusy else 'no'} (medians MHz "
            f"{[round(f / 1000) for f in fb]}); I_busy {'yes' if g_ibusy else 'no'} (medians us "
            f"{[round(i, 1) for i in ib]}); I_sleep {'yes' if g_isleep else 'no'} ({isl:.0f} us)")
        base = p4[(st, "none", 0)]
        diff = {m: {w: p4[(st, m, w)] - base for w in (1, 10, 100)} for m in ("busy", "sleep")}
        changes = {m: diff[m][100] >= CHANGE_MIN for m in diff}
        flat = {m: all(abs(x) <= FLAT_MAX for x in diff[m].values()) for m in diff}
        say(f"   base p4(none, 0) = {base:.2f}; p4 - base: busy {', '.join(f'{w}: {x:+.2f}' for w, x in diff['busy'].items())}; "
            f"sleep {', '.join(f'{w}: {x:+.2f}' for w, x in diff['sleep'].items())}")
        say(f"   changes: busy {changes['busy']}, sleep {changes['sleep']}; flat: busy {flat['busy']}, sleep {flat['sleep']}")
        if not (gate_d and g_n and g_fbusy and g_ibusy):
            v = "withheld (" + ", ".join(n for n, ok in (("D", gate_d), ("N", g_n), ("F_busy", g_fbusy),
                                                          ("I_busy", g_ibusy)) if not ok) + ")"
        elif not base <= BASE_MAX:
            v = "undetermined: d=0 differs"
        elif changes["busy"]:
            v = "time"
        elif flat["busy"] and changes["sleep"]:
            v = "CPU state" if g_isleep else "withheld (I_sleep)"
        elif flat["busy"] and flat["sleep"]:
            v = "not reproduced" if g_isleep else "withheld (I_sleep)"
        else:
            v = "undetermined"
        verdicts[st] = v
        say(f"   verdict {st}: {v}")

    vs = set(verdicts.values())
    say("\nVERDICT: " + (vs.pop() if len(vs) == 1 else "storages differ, no overall verdict: "
                         + "; ".join(f"{k} {v}" for k, v in verdicts.items())))
    text = "\n".join(out) + "\n"
    print(text, end="")
    (d / "judge.txt").write_text(text)


if __name__ == "__main__":
    main()
