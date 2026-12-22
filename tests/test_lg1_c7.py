"""tools/lg1_c7.py's limits and LG1's table of outcomes, and tools/lg1_load.py's duration bound,
on synthetic values. No load is started."""
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import lg1_c7 as C  # noqa: E402
import lg1_load as L  # noqa: E402

TH = {"rq": {"a_gate_ms": 4, "a_span_ms": 6, "b_ms_per_s": 2}, "stat": {"a_gate_ms": 10, "a_span_ms": 10, "b_ms_per_s": 0}}


def res(rq=0.0, stat=0.0, T=1.0):
    return types.SimpleNamespace(rq_ms=rq, stat_ms=stat, T_s=T)


def trials(gate=20, span=20, real=True, short=None):
    """Every control and CPU at full counts; short = (control, cpu, what, count) lowers one."""
    out = []
    for p, (_k, cpus) in C.CONTROLS.items():
        for cpu in cpus:
            g, s, r = gate, span, real
            if short and short[:2] == (p, cpu):
                g, s, r = (short[3], s, r) if short[2] == "gate" else (g, short[3], r) if short[2] == "span" else (g, s, short[3])
            out += [{"control": p, "cpu": cpu, "kind": "gate", "over": k < g} for k in range(C.TRIALS)]
            out += [{"control": p, "cpu": cpu, "kind": "span", "over": k < s} for k in range(C.TRIALS)]
            out += [{"control": p, "cpu": cpu, "kind": "real", "over": r}]
    return out


class Limits(unittest.TestCase):
    def test_gate_uses_a_gate_and_span_uses_a_span_plus_b_T(self):
        self.assertFalse(C.gate_over(TH, res(rq=4.0)))
        self.assertTrue(C.gate_over(TH, res(rq=4.5)))
        self.assertTrue(C.gate_over(TH, res(stat=10.5)))
        self.assertFalse(C.span_over(TH, res(rq=8.0, T=1.0)))
        self.assertTrue(C.span_over(TH, res(rq=8.1, T=1.0)))
        self.assertTrue(C.span_over(TH, res(stat=10.1)))

    def test_the_controls_are_lg1s(self):
        self.assertEqual({p: c for p, (_k, c) in C.CONTROLS.items()},
                         {"P1": (10, 26, 13), "P2": (10, 26, 13), "P3": ("all",), "P4": (10, 26)})
        self.assertEqual((C.TRIALS, C.SPAN_S, C.LOAD_DELAY_S), (20, 1.0, 0.2))


class Outcome(unittest.TestCase):
    def test_every_count_full_passes(self):
        self.assertEqual(C.judge(trials())["outcome"], "pass")

    def test_p4_gate_short_is_fallback_ii(self):
        j = C.judge(trials(short=("P4", 26, "gate", 19)))
        self.assertEqual((j["outcome"], j["short"]), ("fallback (ii)", ["P4 CPU 26: gate"]))

    def test_p4_span_short_fails(self):
        self.assertEqual(C.judge(trials(short=("P4", 10, "span", 19)))["outcome"], "fail")

    def test_p1_to_p3_short_fail(self):
        for p, cpu in (("P1", 13), ("P2", 10), ("P3", "all")):
            for what, v in (("gate", 19), ("span", 0), ("real", False)):
                self.assertEqual(C.judge(trials(short=(p, cpu, what, v)))["outcome"], "fail", (p, cpu, what))

    def test_a_span_whose_gate_never_cleared_does_not_count_as_over(self):
        t = trials()
        next(x for x in t if x["control"] == "P2" and x["kind"] == "span").update(over=None)
        self.assertEqual(C.judge(t)["outcome"], "fail")

    def test_a_missing_real_run_fails(self):
        t = [x for x in trials() if not (x["control"] == "P1" and x["cpu"] == 10 and x["kind"] == "real")]
        self.assertEqual(C.judge(t)["short"], ["P1 CPU 10: real"])


class Load(unittest.TestCase):
    def test_a_load_of_10_s_or_more_is_refused(self):
        for s in (10.0, 12.0, 0.0):
            with self.assertRaises(SystemExit):
                L.run("hog", 0, s)

    def test_the_mover_covers_the_16_measurement_cpus(self):
        self.assertEqual(sorted(L.MOVER_CPUS), [*range(8, 16), *range(24, 32)])


if __name__ == "__main__":
    unittest.main()
