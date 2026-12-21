"""audit/final_batch_inputs.py: a reader that fails is not traced as if it had run, and the
readahead check's database is the file its command names.

Nothing is measured, no cache is dropped and no lock is taken; check_readahead.py is not run.

Run: python3 -m unittest tests.test_final_batch_inputs
"""
import io
import contextlib
import shutil
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "audit"))
import final_batch_inputs as A  # noqa: E402

DB = "pipeline/preparation/layout_rewriter/runs/test.db"


@unittest.skipUnless(shutil.which("strace"), "needs strace")
class Traced(unittest.TestCase):
    def test_a_reader_that_fails_stops_the_audit(self):
        with self.assertRaises(SystemExit) as e:
            A.traced(["sh", "-c", f"cat {REPO / 'CLAUDE.md'} > /dev/null; echo no harness >&2; exit 1"], REPO, A.clean_env())
        self.assertIn("failed (1), so its trace is short", str(e.exception))
        self.assertIn("no harness", str(e.exception))

    def test_a_reader_that_succeeds_gives_the_files_it_opened(self):
        opens, _ = A.traced(["cat", str(REPO / "CLAUDE.md")], REPO, A.clean_env())
        self.assertIn("CLAUDE.md", A.inputs(opens, [(REPO, REPO)]))


class Readahead(unittest.TestCase):
    def batch(self, plan):
        build, traced = A.P.build, A.traced
        A.P.build, A.traced = lambda: plan, lambda *a, **k: ([], None)       # the entry check's trace is not what is tested
        try:
            return A.batch(REPO)
        finally:
            A.P.build, A.traced = build, traced

    def test_the_readahead_check_reads_the_database_its_command_names(self):
        plan = [i for i in A.P.build() if i.runner == "check_readahead"]
        self.assertEqual(len(plan), 2)
        if not (REPO / DB).is_file():
            self.skipTest(f"{DB} is not in this checkout")
        self.assertEqual(self.batch(plan)[DB], {"batch: check_readahead.py"})

    def test_a_readahead_command_without_a_database_stops_the_audit(self):
        inv = next(i for i in A.P.build() if i.runner == "check_readahead")
        moved = inv._replace(argv=(*inv.argv[:2], "--out", "{out}", inv.argv[2]))
        with self.assertRaises(SystemExit) as e, contextlib.redirect_stderr(io.StringIO()):
            self.batch([moved])
        self.assertIn("does not name a database as its first argument", str(e.exception))


if __name__ == "__main__":
    unittest.main()
