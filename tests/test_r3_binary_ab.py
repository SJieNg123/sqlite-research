"""scripts/r3_binary_ab.py: two builds named by parameters, the registered constants unchanged.

Nothing here compiles the harness or runs a benchmark: the compiler is a stub, run_experiment.py
is never started, and judge reads a small synthetic directory.

Run: python3 -m unittest tests.test_r3_binary_ab
"""
import contextlib
import hashlib
import io
import os
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import r3_binary_ab as ab  # noqa: E402

CELLS = [(w, st, a, m) for w in "ABC" for st in ("2d", "2e_K10", "2f_slru") for a in ("async", "async_win")
         for m in ("first_query_us", "e2e_warm_us")]


def stub_compiler(tmp, body):
    p = Path(tmp) / "fakegcc"
    p.write_text('#!/bin/sh\nwhile [ "$1" != "-o" ]; do shift; done\nprintf %s "' + body + '" > "$2"\n')
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)


def copying_compiler(tmp):
    """A compiler whose binary is its source file, so two revisions give two binaries."""
    p = Path(tmp) / "fakegcc"
    p.write_text('#!/bin/sh\nwhile [ "$1" != "-o" ]; do shift; done\ncat "$3" > "$2"\nchmod +x "$2"\n')
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)


def binary_sha(rev):
    return hashlib.sha256(f"source at {rev}\n".encode()).hexdigest()


class Parse(unittest.TestCase):
    def parse(self, *argv):
        with contextlib.redirect_stderr(io.StringIO()):
            return ab.parse(list(argv))

    def test_run_needs_both_builds(self):
        for argv in (["run"], ["run", "--old", "a"], ["run", "--new", "b"], ["plan", "--old", "a"]):
            with self.assertRaises(SystemExit):
                self.parse(*argv)

    def test_defaults_and_options(self):
        a = self.parse("run", "--old", "a1", "--new", "b2")
        self.assertEqual((a.old, a.new, a.old_label, a.new_label, a.old_sha256, a.new_sha256), ("a1", "b2", "old", "new", None, None))
        a = self.parse("run", "--old", "a1", "--old-label", "v7", "--new", "HEAD", "--old-sha256", "ab" * 32)
        self.assertEqual((a.old_label, a.new_label, a.old_sha256), ("v7", "new", "ab" * 32))

    def test_an_expected_sha256_is_64_hex_characters_and_is_compared_in_lowercase(self):
        for cmd in ("run", "plan"):
            for opt in ("--old-sha256", "--new-sha256"):
                for bad in ("", " ", "ab", "g" * 64, "a" * 63, "a" * 65, "sha256:" + "a" * 57):
                    with self.assertRaises(SystemExit, msg=(cmd, opt, bad)) as cm:
                        self.parse(cmd, "--old", "a", "--new", "b", opt, bad)
                    self.assertEqual(cm.exception.code, 2)
        a = self.parse("run", "--old", "a", "--new", "b", "--old-sha256", "AB" * 32, "--new-sha256", "Cd" * 32)
        self.assertEqual((a.old_sha256, a.new_sha256), ("ab" * 32, "cd" * 32))

    def test_labels_must_differ_and_be_path_safe(self):
        with self.assertRaises(SystemExit):
            self.parse("run", "--old", "a", "--new", "b", "--new-label", "old")
        with self.assertRaises(SystemExit):
            self.parse("run", "--old", "a", "--new", "b", "--old-label", "../x")

    def test_judge_needs_an_rng_seed(self):
        with self.assertRaises(SystemExit):
            self.parse("judge", "somedir")
        self.assertEqual(self.parse("judge", "somedir", "--rng-seed", "20261211").rng_seed, 20261211)


class Invocations(unittest.TestCase):
    def test_order_by_seed_parity(self):
        self.assertEqual(ab.order(1, "o", "n"), ["o", "n", "n", "o"])
        self.assertEqual(ab.order(2, "o", "n"), ["n", "o", "o", "n"])

    def test_registered_invocations(self):
        inv = list(ab.invocations(Path("/out"), "v7", "new"))
        self.assertEqual(len(inv), 40)
        seed, label, k, d, argv = inv[0]
        self.assertEqual((seed, label, k, d), (1, "v7", 0, Path("/out/seed01/v7-0")))
        self.assertEqual(argv, ["python3", "run_experiment.py", "run", "--seed", "1", "--outdir", "/out/seed01/v7-0",
                                "--discard-records", "--cpu", "10", "--db", "orig", "--workload", "A,B,C",
                                "--strategy", "2d,2e_K10,2f_slru", "--pread-reps", "1", "--async-reps", "3",
                                "--async-win-reps", "3", "--baseline-reps", "3"])
        self.assertEqual([i[1] for i in inv[4:8]], ["new", "v7", "v7", "new"])
        self.assertEqual({i[0] for i in inv}, set(range(1, 11)))

    def test_registered_constants(self):
        self.assertEqual((ab.MARGIN, ab.BOOT, list(ab.SEEDS)), (0.05, 10000, list(range(1, 11))))
        self.assertEqual(ab.REPS, {"pread": 1, "async": 3, "async_win": 3, "baseline": 3})


class Build(unittest.TestCase):
    def build(self, tmp, expect):
        with mock.patch.object(ab, "GCC", stub_compiler(tmp, "BINARY")), mock.patch.object(ab, "sh", return_value="int main(){}"):
            return ab.build(Path(tmp) / "out", "old", "abc123", expect)

    def test_matching_sha_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = hashlib.sha256(b"BINARY").hexdigest()
            self.assertTrue(self.build(tmp, good).is_file())

    def test_no_expected_sha_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(self.build(tmp, None).is_file())

    def test_sha_mismatch_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(SystemExit) as cm:
            self.build(tmp, "0" * 64)
        self.assertIn("abc123", str(cm.exception))
        self.assertIn("0" * 64, str(cm.exception))


class Run(unittest.TestCase):
    def run_it(self, root, *argv, same_source=False):
        """cmd_run under root with a stub compiler and no run_experiment.py; [(outdir, harness)] it launched."""
        launched = []
        real_run = ab.subprocess.run

        def fake_run(cmd, **kw):
            launched.append((cmd[cmd.index("--outdir") + 1], kw["env"]["EXPERIMENT_HARNESS"]))
            return types.SimpleNamespace(returncode=0)

        def sh(*c):
            if c[:2] == ("git", "status"):
                return ""
            return "source" if same_source and c[:2] == ("git", "show") else f"source at {c[2].split(':')[0]}" if c[:2] == ("git", "show") else "text"

        sys.modules["bench_lock_held"] = types.SimpleNamespace(require_bench_lock=lambda name: None)
        self.addCleanup(sys.modules.pop, "bench_lock_held", None)
        (root / "scripts").mkdir(exist_ok=True)
        with mock.patch.object(ab, "ROOT", root), mock.patch.object(ab, "GCC", copying_compiler(root.parent)), mock.patch.object(ab, "sh", sh), \
                mock.patch.object(ab.subprocess, "run", side_effect=lambda cmd, **kw: real_run(cmd, **kw)
                                  if cmd[0] == ab.GCC else fake_run(cmd, **kw)), \
                contextlib.redirect_stdout(io.StringIO()):
            ab.cmd_run(ab.parse(["run", *argv]))
        return launched

    def root(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        (Path(tmp.name) / "repo").mkdir()
        return Path(tmp.name) / "repo"

    def test_labels_reach_env_txt_and_directories(self):
        root = self.root()
        launched = self.run_it(root, "--old", "rev_o", "--old-label", "base", "--new", "rev_n", "--new-label", "cand")
        (out,) = (root / "results").iterdir()
        lines = (out / "env.txt").read_text().splitlines()
        builds = [line for line in lines if line.startswith("build ")]
        self.assertEqual([b.split()[1:] for b in builds], [["base", "rev=rev_o", f"sha256={binary_sha('rev_o')}"],
                                                           ["cand", "rev=rev_n", f"sha256={binary_sha('rev_n')}"]])
        self.assertEqual(len(launched), 40)
        self.assertTrue(all(Path(d).parent.name.startswith("seed") and Path(d).name.split("-")[0] in ("base", "cand")
                            for d, _ in launched))
        self.assertEqual({h for _, h in launched}, {str(out / "build" / n / "benchmark_harness") for n in ("base", "cand")})
        for n, rev in (("base", "rev_o"), ("cand", "rev_n")):
            self.assertEqual(hashlib.sha256((out / "build" / n / "benchmark_harness").read_bytes()).hexdigest(), binary_sha(rev))
            self.assertTrue(os.access(out / "build" / n / "benchmark_harness", os.X_OK))
            self.assertEqual((out / "build" / n / "benchmark_harness.c").read_text(), f"source at {rev}\n")

    def test_a_sha_refusal_of_either_build_leaves_nothing_and_a_corrected_retry_runs(self):
        root = self.root()
        good = ("--old-sha256", binary_sha("rev_o"), "--new-sha256", binary_sha("rev_n").upper())
        for wrong in (("--old-sha256", "0" * 64, *good[2:]), (*good[:2], "--new-sha256", "0" * 64)):
            with self.assertRaisesRegex(SystemExit, "hashes .* expected 0{64}"):
                self.run_it(root, "--old", "rev_o", "--new", "rev_n", *wrong)
            self.assertEqual([p.name for p in root.iterdir()], ["scripts"])
        self.assertEqual(len(self.run_it(root, "--old", "rev_o", "--new", "rev_n", *good)), 40)
        self.assertEqual(len(list((root / "results").iterdir())), 1)

    def test_two_revisions_that_compile_to_one_binary_are_refused_with_nothing_left(self):
        root = self.root()
        with self.assertRaisesRegex(SystemExit, "rev_o.*rev_n|rev_n.*rev_o") as cm:
            self.assertEqual(self.run_it(root, "--old", "rev_o", "--new", "rev_n", same_source=True), [])
        self.assertIn(hashlib.sha256(b"source\n").hexdigest(), str(cm.exception))
        self.assertEqual([p.name for p in root.iterdir()], ["scripts"])


def write_run(d, old, new, ratio):
    """A run directory in the layout cmd_run writes: env.txt and one raw.csv per invocation."""
    sha = {old: "a" * 64, new: "b" * 64}
    d.mkdir(parents=True)
    (d / "env.txt").write_text("".join(f"build {n} rev=r_{n} sha256={h}\n" for n, h in sha.items()))
    for s in range(1, 11):
        for k, n in enumerate(ab.order(s, old, new)):
            rows = ["warmup,harness,workload,strategy,arm,first_query_us,e2e_warm_us"]
            for w, st, a, _ in dict.fromkeys(c[:3] + (0,) for c in CELLS):
                for v in (100 + s, 101 + s, 102 + s):
                    t = ratio(s) if n == new else 1.0
                    rows.append(f"0,{sha[n][:16]},{w},{st},{a},{v * t},{v * t * 2}")
            rows.append(f"1,{sha[n][:16]},A,2d,async,999999,999999")
            p = d / f"seed{s:02d}" / f"{n}-{k}"
            p.mkdir(parents=True)
            (p / "raw.csv").write_text("\n".join(rows) + "\n")


class Judge(unittest.TestCase):
    def judge(self, d, seed=7):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = ab.cmd_judge(d, seed)
        return rc, buf.getvalue()

    def test_pass_and_labels_come_from_env_txt(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_run(Path(tmp) / "r", "base", "cand", lambda s: 1.0 + 0.001 * s)
            rc, out = self.judge(Path(tmp) / "r")
        self.assertEqual(rc, 0)
        self.assertIn("# 36/36 cells inside +-5%: guardrail 4 PASSES", out)
        self.assertEqual(len(out.splitlines()), 38)

    def test_fail_when_new_is_slower_than_the_margin(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_run(Path(tmp) / "r", "base", "cand", lambda s: 1.10)
            rc, out = self.judge(Path(tmp) / "r")
        self.assertEqual(rc, 1)
        self.assertIn("+10.00%\t+10.00%\t+10.00%\tNO", out)
        self.assertIn("0/36 cells inside +-5%: guardrail 4 FAILS", out)

    def test_direction_is_second_build_over_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_run(Path(tmp) / "r", "cand", "base", lambda s: 0.90)
            _, out = self.judge(Path(tmp) / "r")
        self.assertIn("-10.00%", out)

    def test_row_from_another_harness_stops_judge(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "r"
            write_run(d, "base", "cand", lambda s: 1.0)
            raw = d / "seed01" / "base-0" / "raw.csv"
            raw.write_text(raw.read_text().replace("a" * 16, "c" * 16))
            with self.assertRaises(SystemExit) as cm:
                self.judge(d)
        self.assertIn("ran harness " + "c" * 16, str(cm.exception))

    def test_same_rng_seed_same_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_run(Path(tmp) / "r", "base", "cand", lambda s: 1.0 + 0.01 * (s % 3))
            self.assertEqual(self.judge(Path(tmp) / "r", 5), self.judge(Path(tmp) / "r", 5))


if __name__ == "__main__":
    unittest.main()
