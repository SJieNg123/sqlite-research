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
                    "inserted keys. The first-query reduction from \\strat{Skel+10-static} falls from 50\\% to 33\\%, while the "
                    "all-interior \\strat{Skel-92-static} remains at 53\\%.")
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
        for used in ("AgingCheckpointsWord", "AgingLatestSkelTenStartPct", "AgingLatestSkelTenEndPct", "AgingLatestSkelNinetyTwoEndPct"):
            self.assertIn("\\" + used, line)
            self.assertIn(used, macros)
        before = line.split("Under Short-Scan Aging")[0]
        self.assertFalse(re.findall(r"(?<![-+\w])\d+", before), "a number typed by hand is left in the Latest-Aging sentences")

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

    def test_the_reduction_is_of_the_instance_means_at_the_same_checkpoint_rounded_half_up(self):
        def value(wl, ck, st, s):
            if st == "baseline":
                return 1000 * (ck + 1) + (s - 5.5) * 100          # mean 1000, 2000, 3000
            if wl == "YD":      # reductions 50.5 -> 51 at the start, 12.5 -> 13 at the end; Skel-92 99.5 -> 100
                return {("2e_K10_static", 0): 495, ("2e_K10_static", 1): 1, ("2e_K10_static", 2): 2625,
                        ("layers_92_static", 0): 1, ("layers_92_static", 1): 1, ("layers_92_static", 2): 15}[(st, ck)] + (0.5 if s % 2 else -0.5) * 2
            return {("2e_K10_static", 0): 500, ("2e_K10_static", 1): 1, ("2e_K10_static", 2): 1410,          # 50 -> 53
                    ("layers_92_static", 0): 500, ("layers_92_static", 1): 1999, ("layers_92_static", 2): 1806}[(st, ck)]   # 50 -> 39.8
        m = self.mod.macros(self.mod.load(self.batch(value)))
        self.assertEqual(m, {"AgingCheckpointsWord": "three", "AgingLatestSkelTenStartPct": "51", "AgingLatestSkelTenEndPct": "13",
                             "AgingLatestSkelNinetyTwoEndPct": "100", "AgingScanEndDriftPointsWord": "eleven"})

    def test_a_cell_a_macro_uses_must_hold_every_instance(self):
        for cell in (("YE", 2, "baseline"), ("YD", 0, "2e_K10_static"), ("YD", 2, "layers_92_static"), ("YE", 0, "layers_92_static")):
            with self.subTest(cell=cell), self.assertRaises(AssertionError):
                self.mod.macros(self.mod.load(self.batch(lambda wl, ck, st, s: None if (wl, ck, st, s) == cell + (7,) else 100)))
        with self.assertRaises(FileNotFoundError):
            self.mod.load(self.batch(lambda *a: 100, seeds=range(1, 10)))

    def test_cells_no_macro_uses_are_not_read(self):
        """The middle checkpoints and Latest-Aging's first Skel-92 cell: the coverage proof lists them as unread."""
        unused = lambda wl, ck, st: ck == 1 or (wl, ck, st) == ("YD", 0, "layers_92_static")      # noqa: E731
        full = self.mod.macros(self.mod.load(self.batch(lambda wl, ck, st, s: 100 + s)))
        self.assertEqual(self.mod.macros(self.mod.load(self.batch(lambda wl, ck, st, s: 7 if unused(wl, ck, st) and s > 3 else 100 + s))), full)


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
