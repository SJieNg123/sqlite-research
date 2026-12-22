"""audit/final_batch_inputs.py: a reader that fails is not traced as if it had run, every open
strace reports is read, a file opened for writing and left as it was is an input, and the
readahead check's database is the file its command names.

Nothing is measured, no cache is dropped and no lock is taken; check_readahead.py is not run.

Run: python3 -m unittest tests.test_final_batch_inputs
"""
import io
import contextlib
import shutil
import sys
import tempfile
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


    def test_every_file_read_by_processes_that_run_at_once_is_listed(self):
        """With -f, strace cuts a call in two when another process's call comes between."""
        with tempfile.TemporaryDirectory() as t:
            t = Path(t).resolve()
            names = [f"in{i:03d}.csv" for i in range(200)]
            for n in names:
                (t / n).write_text("x\n")
            opens, _ = A.traced(["bash", "-c", f"cd {t} && for f in in*.csv; do cat $f > /dev/null & done; wait"], REPO, A.clean_env())
            self.assertEqual(sorted(A.inputs(opens, [(t, t)])), names)

    def test_a_file_opened_relative_to_a_directory_descriptor_is_listed(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t).resolve()
            (t / "in.csv").write_text("x\n")
            code = f"import os; d = os.open({str(t)!r}, os.O_RDONLY); os.read(os.open('in.csv', os.O_RDONLY, dir_fd=d), 1)"
            opens, _ = A.traced([sys.executable, "-c", code], REPO, A.clean_env())
            self.assertIn("in.csv", A.inputs(opens, [(t, t)]))
            code = f"import os; d = os.open({str(t)!r}, os.O_RDONLY); os.close(os.open('out.csv', os.O_WRONLY | os.O_CREAT, dir_fd=d)); open({str(t / 'out.csv')!r}).read()"
            opens, _ = A.traced([sys.executable, "-c", code], REPO, A.clean_env())
            self.assertNotIn("out.csv", A.inputs(opens, [(t, t)]), "a file the reader made is not an input")


    def test_a_database_that_is_only_read_through_a_writable_open_is_listed(self):
        """Python's sqlite3 opens every database O_RDWR|O_CREAT."""
        import sqlite3
        with tempfile.TemporaryDirectory() as t:
            t = Path(t).resolve()
            c = sqlite3.connect(t / "p.db")
            c.execute("create table t(x)")
            c.commit()
            c.close()
            (t / "notes.txt").write_text("x\n")
            read = f"import sqlite3; c = sqlite3.connect({str(t / 'p.db')!r}); print(c.execute('select count(*) from t').fetchone()); c.close()"
            opens, _ = A.traced([sys.executable, "-c", read], REPO, A.clean_env(), [t])
            self.assertIn((str(t / "p.db"), True), opens)
            self.assertEqual(A.inputs(opens, [(t, t)]), {"p.db"})
            self.assertNotIn((str(t / "p.db"), True), A.traced([sys.executable, "-c", read], REPO, A.clean_env())[0], "outside the watched directories only a read-only open is a read")
            write = read.replace("select count(*) from t", "insert into t values (1)").replace("c.close()", "c.commit(); c.close()")
            opens, _ = A.traced([sys.executable, "-c", write + f"; open({str(t / 'notes.txt')!r}, 'a').close(); open({str(t / 'new.txt')!r}, 'a').close()"], REPO, A.clean_env(), [t])
            self.assertEqual(A.inputs(opens, [(t, t)]), {"notes.txt"}, "a database the reader changed is not an input, nor a file it made; one it opened to append and left is")


class Trace(unittest.TestCase):
    """strace's own lines, so the parser is tested without strace."""

    def test_the_forms_strace_prints(self):
        trace = "\n".join([
            '7 openat(AT_FDCWD</r>, "a.csv", O_RDONLY) = 3</r/a.csv>',
            '7 openat(AT_FDCWD</r>, "b.csv", O_RDONLY|O_CLOEXEC <unfinished ...>',
            '8 openat(AT_FDCWD</r>, "c.csv", O_WRONLY|O_CREAT|O_TRUNC, 0666 <unfinished ...>',
            '7 <... openat resumed>)        = 3</r/b.csv>',
            '8 <... openat resumed>)        = 4</r/c.csv>',
            '9 openat(5</r/d>, "e.csv", O_RDONLY) = 6</r/d/e.csv>',
            '9 openat(AT_FDCWD</r>, "missing.csv", O_RDONLY) = -1 ENOENT (No such file or directory)',
            '9 open("/r/O_CREAT.csv", O_RDONLY) = 3</r/O_CREAT.csv>',
            '9 openat2(AT_FDCWD</r>, "f.csv", {flags=O_RDONLY, resolve=RESOLVE_BENEATH}, 24) = 3</r/f.csv>',
            '9 creat("/r/g.csv", 0644)        = 3</r/g.csv>',
            '9 openat(AT_FDCWD</r>, "h.csv", O_RDONLY <unfinished ...>',
            '9 +++ killed by SIGKILL +++'])
        self.assertEqual(A.parse_trace(trace), [("/r/a.csv", True), ("/r/b.csv", True), ("/r/c.csv", False), ("/r/d/e.csv", True),
                                                ("/r/O_CREAT.csv", True), ("/r/f.csv", True), ("/r/g.csv", False)])
        with self.assertRaises(SystemExit):
            A.parse_trace('7 <... openat resumed>) = 3</r/b.csv>')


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
