#!/usr/bin/env python3
"""LG1's thresholds and their validation (prereg/LG1.md, "Rule for the thresholds", "Validation",
and the sample counts and halves of "Calibration runs").

  python3 tools/lg1_thresholds.py PERIOD_DIR [PERIOD_DIR ...] --out thresholds.json

Reads every guard record under the period directories (every period, merged; what a void
invocation wrote, under PERIOD_DIR/void/, is left out, and a period whose progress.tsv has no
"period done" is refused: LG1-amend2 a), splits them into
the calibration and validation halves, checks the minimum sample counts, computes the thresholds
from the calibration half, applies them to the validation half and writes the result. It reads
only the guard fields: the residuals, their window lengths, and the labels of each run.

Records (one per run that launched the harness):
  run_r3        every row of each index.tsv: setting, config, arm, rep (warmups have their own rep
                numbers, so "odd reps and odd warmups" is the parity of rep)
  run_experiment, aging, ycsb
                every row of each guard_records.tsv; the tag gives arm and rep
                ({w}/{layout}/{strategy}/{arm}/rep{n}, and aging/{w}/{layout}/ck{k}/{strategy}/rep{n})
A row without a span (load_before) has a gate window but no span. A run_r3 output under a
directory named old/ (guardrail 4's runner from before the guard) has no guard fields and is
skipped.

The rule, for each measure m in rq and stat, on the calibration half only:
  1. b_m = 2 x the 99th percentile of residual / T over the spans with T >= 0.5 s; 0 when there are
     fewer than 200 such spans.
  2. a_m,span = 2 x the maximum over all spans of (residual - b_m x T).
  3. a_m,gate = 2 x the maximum over all gate windows of the residual.
  4. For stat, each a is at least 10 ms.
  5. Every a is rounded up to 1 ms and b up to 1 ms/s.
Limits: a gate window is over when its residual > a_m,gate; a span when its residual >
a_m,span + b_m x T. Either measure over is load. Thresholds are pooled across runners.

Choices LG1 leaves open, made here: the 99th percentile is the nearest-rank one (the
ceil(0.99 n)-th smallest value); step 2 uses b_m before the rounding of step 5, as the steps are
ordered; residuals are in ms and T in s, so b is in ms/s.

Validation: a false positive is a run of the validation half whose gate window or span is over its
limit. The rule fails if any arm's false-positive rate is above 0.5%.

Minimum sample counts: each (runner, CPU configuration, setting) has at least 200 gate windows and
200 spans in the calibration half; each arm has at least 200 runs in each half. Arms: run_r3's arm
names; run_experiment's delivery method (baseline, async, async_win, pread, populate) pooled across
families, with the RAM pressure runs as one arm, mem_limit; aging's strategy; YCSB's delivery
method. The non-r3 runners have no CPU configuration or setting; they are "-".
"""
import argparse
import csv
import json
import math
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

MEASURES = ("rq", "stat")
MIN_SAMPLES = 200
SPAN_T_MIN_S = 0.5
STAT_A_MIN_MS = 10.0
FP_MAX_PER_MILLE = 5          # 0.5 %


@dataclass(frozen=True)
class Record:
    runner: str
    config: str
    setting: str
    arm: str
    rep: int
    gate_T_s: float
    gate: dict          # {"rq": ms, "stat": ms}
    span_T_s: float | None
    span: dict | None   # {"rq": ms, "stat": ms}, None without a span

    @property
    def half(self):
        return "calibration" if self.rep % 2 else "validation"


# ------------------------------------------------------------------------------ reading
def _num(row, key):
    v = row.get(key, "")
    return float(v) if v not in ("", None) else None


def _record(runner, config, setting, arm, rep, row):
    gate = {m: _num(row, f"res_before_{m}_ms") for m in MEASURES}
    if None in gate.values() or _num(row, "window_ms") is None:
        return None
    span_T = _num(row, "span_ms")
    span = {m: _num(row, f"res_during_{m}_ms") for m in MEASURES}
    if span_T is None or None in span.values():
        span_T, span = None, None
    return Record(runner, config, setting, arm, rep, _num(row, "window_ms") / 1000, gate,
                  None if span_T is None else span_T / 1000, span)


TAG = re.compile(r"^(?:aging/[^/]+/[^/]+/ck\d+/(?P<strategy>[^/]+)|[^/]+/[^/]+/[^/]+/(?P<arm>[^/]+))/rep(?P<rep>\d+)$")


def kept(top, pattern):
    """The files under top matching pattern, except those of void invocations (top/void/)."""
    return [f for f in sorted(top.rglob(pattern)) if f.relative_to(top).parts[0] != "void"]


def finished(top):
    """A period counts only when its launcher logged "period done": a period that stopped (STOP,
    a runner that exited non-zero, a launcher that died) may hold an invocation nobody judged."""
    try:
        return any(line.split("\t")[1:2] == ["period done"] for line in (top / "progress.tsv").read_text().splitlines())
    except FileNotFoundError:
        return False


def read(period_dirs):
    out = []
    for top in map(Path, period_dirs):
        if not finished(top):
            raise SystemExit(f"{top}: progress.tsv has no \"period done\"; only a finished period is read")
        for idx in kept(top, "index.tsv"):
            if "old" in idx.relative_to(top).parts:
                continue
            with open(idx, newline="") as f:
                for row in csv.DictReader(f, delimiter="\t"):
                    r = _record("run_r3", row["config"], row["setting"], row["arm"], int(row["rep"]), row)
                    if r:
                        out.append(r)
        for gr in kept(top, "guard_records.tsv"):
            parts = gr.relative_to(top).parts
            runner = "aging" if "aging" in parts else "ycsb" if "ycsb" in parts else "run_experiment"
            with open(gr, newline="") as f:
                for row in csv.DictReader(f, delimiter="\t"):
                    m = TAG.match(row["tag"])
                    if not m:
                        raise SystemExit(f"{gr}: tag {row['tag']!r} names no arm and rep")
                    arm = m["strategy"] if runner == "aging" else "mem_limit" if "ram" in parts else m["arm"]
                    r = _record(runner, "-", "-", arm, int(m["rep"]), row)
                    if r:
                        out.append(r)
    return out


# ------------------------------------------------------------------------------ the rule
def percentile99(values):
    """Nearest rank: the ceil(0.99 n)-th smallest value."""
    s = sorted(values)
    return s[math.ceil(0.99 * len(s)) - 1]


def raw_thresholds(cal):
    """Steps 1-4, before rounding: {m: {"b", "a_span", "a_gate"}} from calibration records."""
    spans = [r for r in cal if r.span is not None]
    gates = list(cal)
    out = {}
    for m in MEASURES:
        long_spans = [r for r in spans if r.span_T_s >= SPAN_T_MIN_S]
        b = 2 * percentile99([r.span[m] / r.span_T_s for r in long_spans]) if len(long_spans) >= MIN_SAMPLES else 0.0
        a_span = 2 * max(r.span[m] - b * r.span_T_s for r in spans)
        a_gate = 2 * max(r.gate[m] for r in gates)
        if m == "stat":
            a_span, a_gate = max(a_span, STAT_A_MIN_MS), max(a_gate, STAT_A_MIN_MS)
        out[m] = {"b_ms_per_s": b, "a_span_ms": a_span, "a_gate_ms": a_gate, "long_spans": len(long_spans)}
    return out


def round_up(raw):
    """Step 5: every a up to 1 ms, b up to 1 ms/s."""
    return {m: {"a_gate_ms": math.ceil(v["a_gate_ms"]), "a_span_ms": math.ceil(v["a_span_ms"]),
                "b_ms_per_s": math.ceil(v["b_ms_per_s"])} for m, v in raw.items()}


def gate_over(th, r):
    return any(r.gate[m] > th[m]["a_gate_ms"] for m in MEASURES)


def span_over(th, r):
    return r.span is not None and any(r.span[m] > th[m]["a_span_ms"] + th[m]["b_ms_per_s"] * r.span_T_s for m in MEASURES)


def arm_key(r):
    return f"{r.runner}/{r.arm}"


def validate(th, val):
    """{arm: {"runs", "false_positives", "rate", "pass"}} on the validation half."""
    per = defaultdict(lambda: [0, 0])
    for r in val:
        per[arm_key(r)][0] += 1
        per[arm_key(r)][1] += gate_over(th, r) or span_over(th, r)
    return {a: {"runs": n, "false_positives": fp, "rate": fp / n, "pass": fp * 1000 <= FP_MAX_PER_MILLE * n}
            for a, (n, fp) in sorted(per.items())}


def sample_counts(cal, val):
    """The minimum sample counts: [problem, ...], empty when every count is met."""
    problems = []
    cells = defaultdict(lambda: [0, 0])
    for r in cal:
        c = cells[(r.runner, r.config, r.setting)]
        c[0] += 1
        c[1] += r.span is not None
    for (runner, config, setting), (gates, spans) in sorted(cells.items()):
        if gates < MIN_SAMPLES or spans < MIN_SAMPLES:
            problems.append(f"{runner} {config} {setting}: {gates} gate windows and {spans} spans in the calibration half")
    for name, half in (("calibration", cal), ("validation", val)):
        arms = defaultdict(int)
        for r in half:
            arms[arm_key(r)] += 1
        problems += [f"arm {a}: {n} runs in the {name} half" for a, n in sorted(arms.items()) if n < MIN_SAMPLES]
    for a in sorted({arm_key(r) for r in cal} ^ {arm_key(r) for r in val}):
        problems.append(f"arm {a}: has runs in one half only")
    return problems


def evaluate(records):
    cal = [r for r in records if r.half == "calibration"]
    val = [r for r in records if r.half == "validation"]
    problems = sample_counts(cal, val)
    raw = raw_thresholds(cal)
    th = round_up(raw)
    v = validate(th, val)
    return {"thresholds": th, "raw": raw, "sample_count_problems": problems, "validation": v,
            "records": {"calibration": len(cal), "validation": len(val)},
            "rule_passes": not problems and all(x["pass"] for x in v.values())}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("periods", nargs="+")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    res = evaluate(read(a.periods))
    Path(a.out).write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
    print(json.dumps({k: res[k] for k in ("thresholds", "records", "rule_passes")}, sort_keys=True))
    for p in res["sample_count_problems"]:
        print("sample count:", p)
    for arm, x in res["validation"].items():
        if not x["pass"]:
            print(f"validation: {arm} {x['false_positives']}/{x['runs']} false positives")
    return 0 if res["rule_passes"] else 1


if __name__ == "__main__":
    sys.exit(main())
