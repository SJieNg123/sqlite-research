"""The aging and readahead macro generators (scripts/aging_paper_macros.py, scripts/readahead_paper_macros.py).

Today's data must give the committed macro files, and main.tex with the macros expanded must read
as it did when the numbers were typed by hand. The rules of each generator are tested on synthetic
inputs.

Run: python3 -m unittest tests.test_paper_macros
"""
import contextlib
import csv
import importlib.util
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import results_manifest  # noqa: E402

HAND_TYPED_AGING = ("We freeze each profile before eleven aging checkpoints. Under Latest-Aging, the read hotspot follows newly "
                    "inserted keys. The first-query reduction from \\strat{Skel+10-static} falls from 50\\% to 33\\%.")
STABILITY_MACROS = [f"Aging{w}{s}{k}Points" for w in ("Latest", "Scan") for s in ("SkelTen", "SkelNinetyTwo") for k in ("MaxDepart", "EndDrift")]
HAND_TYPED_READAHEAD = "so it is capped at $W$ pages and in a pilot delivered 32."


def module(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_main(mod, root=None, out=None):
    """mod.main() with its output file (and repository) redirected; (stdout, the file's text or None)."""
    with tempfile.TemporaryDirectory() as t:
        mod.OUT = str(out or Path(t) / "macros.tex")
        if root is not None:
            mod.ROOT = str(root)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            mod.main()
        return buf.getvalue(), Path(mod.OUT).read_text() if Path(mod.OUT).exists() else None


def expand(tex, macro_file):
    macros = dict(re.findall(r"\\newcommand\{\\(\w+)\}\{(.*)\}", (REPO / macro_file).read_text()))
    return re.sub(r"\\([A-Za-z]+)(\{\})?", lambda m: macros.get(m.group(1), m.group(0)), tex), macros


class Aging(unittest.TestCase):
    def setUp(self):
        self.mod = module("aging_paper_macros")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_todays_batch_gives_the_committed_file(self):
        _, text = run_main(self.mod)
        self.assertEqual(text, (REPO / "paper/tables/aging_macros.tex").read_text())

    def test_main_tex_reads_as_it_did_with_the_numbers_typed(self):
        tex = (REPO / "paper/main.tex").read_text()
        self.assertIn("\\input{tables/aging_macros}", tex)
        line = next(l for l in tex.splitlines() if l.startswith("We freeze each profile"))
        expanded, macros = expand(line, "paper/tables/aging_macros.tex")
        self.assertTrue(expanded.startswith(HAND_TYPED_AGING), expanded)
        for used in ("AgingCheckpointsWord", "AgingLatestSkelTenStartPct", "AgingLatestSkelTenEndPct"):
            self.assertIn("\\" + used, line)
            self.assertIn(used, macros)
        self.assertFalse(re.findall(r"(?<![-+\w])\d+", line), "a number typed by hand is left in the Hotspot Drift paragraph")
        outside = re.sub(r"\\todo\{.*\} A leaf profile", "A leaf profile", line)
        self.assertNotIn("\\todo", outside)
        for claim in ("remain", "four", "percentage points"):
            self.assertNotIn(claim, outside, "a stability sentence is worded before the final batch's numbers exist")

    def test_the_stability_sentences_are_a_todo_that_names_the_macros_they_will_use(self):
        """PI, 2026-12-22: `within four percentage points` contradicts the data; the wording waits for the final batch."""
        tex = (REPO / "paper/main.tex").read_text()
        line = next(l for l in tex.splitlines() if l.startswith("We freeze each profile"))
        todo = re.search(r"\\todo\{(.*)\} A leaf profile", line).group(1)
        generated = dict(re.findall(r"\\newcommand\{\\(\w+)\}\{(.*)\}", (REPO / "paper/tables/aging_macros.tex").read_text()))
        named = re.findall(r"\\textbackslash (Aging\w+)", todo)
        self.assertEqual(sorted(named), sorted(STABILITY_MACROS + ["AgingLatestSkelNinetyTwoEndPct"]))
        self.assertLessEqual(set(named), set(generated))
        self.assertEqual(set(generated) - set(named), {"AgingCheckpointsWord", "AgingLatestSkelTenStartPct", "AgingLatestSkelTenEndPct"},
                         "every generated macro is used by the paragraph or named for the sentences to come")
        self.assertFalse(re.findall(r"(?<![-+\w])\d+", todo), "no number in the todo: the sentence is worded from the final batch's macros")
        self.assertNotIn("AgingScanEndDriftPointsWord", tex + "".join(generated))

    def batch(self, value, checkpoints=3, seeds=range(1, 11)):
        """A synthetic batch: value(workload, checkpoint, strategy, seed) -> first_query_us."""
        d = Path(tempfile.mkdtemp(dir=self.tmp.name))
        for s in seeds:
            (d / f"seed{s:02d}").mkdir(exist_ok=True)
            with open(d / f"seed{s:02d}" / "aging_evolution.csv", "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["workload", "layout", "checkpoint", "strategy", "first_query_us"])
                for wl in ("YD", "YE"):
                    for ck in range(checkpoints):
                        for st in self.mod.STRATEGIES:
                            v = value(wl, ck, st, s)
                            if v is not None:
                                w.writerow([wl, "orig", ck, st, v])
        return str(d)

    @staticmethod
    def synthetic(wl, ck, st, s):
        """Baseline means 1000, 2000, 3000. R(k), unrounded:
        YD Skel+10 50.5, 5.0, 12.5; YD Skel-92 99.0, 95.0, 99.5; YE Skel+10 50.0, 80.0, 53.0; YE Skel-92 50.0, 0.5, 39.8."""
        if st == "baseline":
            return 1000 * (ck + 1) + (s - 5.5) * 100
        v = {("YD", "2e_K10_static"): (495, 1900, 2625), ("YD", "layers_92_static"): (10, 100, 15),
             ("YE", "2e_K10_static"): (500, 400, 1410), ("YE", "layers_92_static"): (500, 1990, 1806)}[(wl, st)][ck]
        return v + (1 if s % 2 else -1) * (wl == "YD")

    def test_the_reduction_is_of_the_instance_means_at_the_same_checkpoint_rounded_half_up(self):
        m = self.mod.macros(self.mod.load(self.batch(self.synthetic)))
        self.assertEqual({k: v for k, v in m.items() if not k.endswith("Points")},
                         {"AgingCheckpointsWord": "three", "AgingLatestSkelTenStartPct": "51", "AgingLatestSkelTenEndPct": "13",
                          "AgingLatestSkelNinetyTwoEndPct": "100"})

    def test_the_stability_statistics_are_the_largest_departure_and_the_signed_end_drift_in_points(self):
        m = self.mod.macros(self.mod.load(self.batch(self.synthetic)))
        self.assertEqual({k: v for k, v in m.items() if k.endswith("Points")},
                         {"AgingLatestSkelTenMaxDepartPoints": "45.5", "AgingLatestSkelTenEndDriftPoints": "-38.0",
                          "AgingLatestSkelNinetyTwoMaxDepartPoints": "4.0", "AgingLatestSkelNinetyTwoEndDriftPoints": "0.5",
                          "AgingScanSkelTenMaxDepartPoints": "30.0", "AgingScanSkelTenEndDriftPoints": "3.0",
                          "AgingScanSkelNinetyTwoMaxDepartPoints": "49.5", "AgingScanSkelNinetyTwoEndDriftPoints": "-10.2"})
        self.assertEqual(sorted(k for k in m if k.endswith("Points")), sorted(STABILITY_MACROS))

    def test_points_round_half_up_to_one_decimal_and_have_no_negative_zero(self):
        self.assertEqual([self.mod.points(x) for x in (12.49, 0.25, -0.25, 0.75, -1.35, -0.04, 0.04, 5.0)],
                         ["12.5", "0.3", "-0.3", "0.8", "-1.4", "0.0", "0.0", "5.0"])

    def test_a_flat_series_has_no_departure_and_no_drift(self):
        m = self.mod.macros(self.mod.load(self.batch(lambda wl, ck, st, s: 1000 if st == "baseline" else 400)))
        self.assertEqual({v for k, v in m.items() if k.endswith("Points")}, {"0.0"})

    def test_every_cell_must_hold_every_instance(self):
        """The largest departure looks at every checkpoint, so no cell of the batch is unread."""
        for wl in ("YD", "YE"):
            for ck in range(3):
                for st in self.mod.STRATEGIES:
                    with self.subTest(cell=(wl, ck, st)), self.assertRaises(AssertionError):
                        self.mod.macros(self.mod.load(self.batch(lambda w, c, t, s: None if (w, c, t, s) == (wl, ck, st, 7) else 100)))
        with self.assertRaises(FileNotFoundError):
            self.mod.load(self.batch(lambda *a: 100, seeds=range(1, 10)))


class Readahead(unittest.TestCase):
    def setUp(self):
        self.mod = module("readahead_paper_macros")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def repo(self, entries, records=None):
        (self.root / "results/check").mkdir(parents=True, exist_ok=True)
        (self.root / "results/pilot").mkdir(parents=True, exist_ok=True)
        (self.root / "results/manifest.json").write_text(json.dumps(
            {n: {"dir": f"results/{'check' if n == 'readahead' else 'pilot'}", "build_sha": "unknown"} for n in entries}))
        (self.root / "results/pilot/output.txt").write_text(
            "kernel 6.17\n\nmethod call_us res@0 res@10ms res@100ms res@1s\nfadvise_whole 44 0 31 31 31\nreadahead_whole 51 0 7 8 9\n")
        for name, recs in (records or {}).items():
            (self.root / "results/check" / name).write_text("".join(json.dumps(r) + "\n" for r in recs))
        return self.root

    @staticmethod
    def record(pages, **kw):
        return dict({"offset": 0, "length": 4096 * 100, "size": 4096 * 100, "cold_before": 0, "pages_resident": pages}, **kw)

    def test_todays_manifest_gives_the_committed_file_from_the_pilot(self):
        self.assertNotIn("readahead", results_manifest.load(REPO), "once the final batch's check is in the manifest, update this test")
        out, text = run_main(self.mod)
        self.assertEqual(text, (REPO / "paper/tables/readahead_macros.tex").read_text())
        self.assertIn("\\newcommand{\\ReadaheadWholeFilePages}{32}", text)

    def test_main_tex_reads_as_it_did_with_the_number_typed(self):
        tex = (REPO / "paper/main.tex").read_text()
        self.assertIn("\\input{tables/readahead_macros}", tex)
        self.assertNotIn(HAND_TYPED_READAHEAD, tex)
        self.assertIn(HAND_TYPED_READAHEAD, expand(tex, "paper/tables/readahead_macros.tex")[0])

    def test_the_checks_records_win_over_the_pilot(self):
        recs = {"start.jsonl": [self.record(17)], "end.jsonl": [self.record(17)]}
        _, text = run_main(self.mod, self.repo(["readahead", "readahead_pilot"], recs))
        self.assertIn("{\\ReadaheadWholeFilePages}{17}", text)
        self.assertIn("from check (2 records", text)

    def test_the_pilot_is_the_readahead_whole_row_after_one_second(self):
        _, text = run_main(self.mod, self.repo(["readahead_pilot"]))
        self.assertIn("{\\ReadaheadWholeFilePages}{9}", text)

    def test_without_either_entry_nothing_is_written(self):
        out, text = run_main(self.mod, self.repo([]))
        self.assertIsNone(text)
        self.assertIn("nothing written", out)

    def test_records_that_cannot_stand_for_one_number_stop_the_generator(self):
        for why, recs in (("disagree", {"start.jsonl": [self.record(32)], "end.jsonl": [self.record(64)]}),
                          ("1 record(s)", {"start.jsonl": [self.record(32)]}),
                          ("not a whole-file call", {"start.jsonl": [self.record(32)], "end.jsonl": [self.record(32, length=4096)]}),
                          ("not a whole-file call", {"start.jsonl": [self.record(32)], "end.jsonl": [self.record(32, offset=4096)]}),
                          ("not a whole-file call", {"start.jsonl": [self.record(32)], "end.jsonl": [self.record(32, cold_before=3)]})):
            with self.subTest(why=why):
                for f in (self.root / "results/check").glob("*.jsonl") if (self.root / "results/check").exists() else ():
                    f.unlink()
                with self.assertRaises(SystemExit) as e:
                    run_main(self.mod, self.repo(["readahead", "readahead_pilot"], recs))
                self.assertIn(why, str(e.exception))


if __name__ == "__main__":
    unittest.main()
