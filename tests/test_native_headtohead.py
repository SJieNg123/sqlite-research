"""tools/native_headtohead.sh and native_headtohead_multi.sh in a sandbox repo with a stub
run_experiment_ycsb: the argv they give the runner is what the scripts at daaa171 gave it, apart
from the harness CPU, and they run only under the bench lock. They write only into a new
NATIVE_H2H_OUT directory that records its workload, and a fold whose runs left no summary row
fails. The real runner, harness and bench lock are never touched; the sandbox has its own lock file.

Run: python3 -m unittest tests.test_native_headtohead
"""
import json
import os
import fcntl
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "daaa171"
OLD_CD = "cd /home/u03/sqlite-research-project-sharing || exit 1"

STUB = '''
import json, os, sys
from pathlib import Path
ROOT = Path.cwd()
DBS = {"orig": "db"}
CLASSIFY = {"orig": "cl"}
WORKLOADS = {"YC": "wYC", "YCu": "wYCu", "YCh01": "wYCh01"}
def resolve_pointer(p):
    return str(p)
def _log(argv):
    with open(os.environ["STUB_LOG"], "a") as f:
        f.write(json.dumps({"argv": argv, "workloads": {k: str(v) for k, v in WORKLOADS.items()}}) + "\\n")
def main():
    _log(sys.argv)
    a = sys.argv
    out = Path(a[a.index("--outdir") + 1])
    out.mkdir(parents=True, exist_ok=True)
    empty = os.environ.get("STUB_EMPTY") in ("all", out.name)
    for kind in ("raw", "summary"):
        (out / f"{kind}.csv").write_text("workload,db,arm\\n" + ("" if empty else "x,orig,async\\n"))
if __name__ == "__main__":
    main()
'''
TRAIN = '''
import json, os, sys
with open(os.environ["STUB_LOG"], "a") as f:
    f.write(json.dumps({"train": sys.argv}) + "\\n")
'''


class NativeHeadToHead(unittest.TestCase):
    def sandbox(self, script, text):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(d)])
        for f in ("bench_lock.sh", "bench_lock_held.py"):
            (d / "scripts").mkdir(exist_ok=True)
            (d / "scripts" / f).write_text((ROOT / "scripts" / f).read_text())
            (d / "scripts" / f).chmod(0o755)
        (d / "tools").mkdir()
        (d / "tools" / script).write_text(text.replace(OLD_CD, f"cd {d} || exit 1"))
        (d / "run_experiment_ycsb.py").write_text(STUB)
        (d / "strategies/learned").mkdir(parents=True)
        (d / "strategies/learned/train_markov.py").write_text(TRAIN)
        ar, sr = d / "strategies/access/runs", d / "strategies/slru/runs"
        ar.mkdir(parents=True)
        sr.mkdir(parents=True)
        return d

    def run_script(self, script, text, args=(), locked=True, env_extra=None, d=None):
        d = d or self.sandbox(script, text)
        w = args[0] if args else "YC"
        ar, sr = d / "strategies/access/runs", d / "strategies/slru/runs"
        for k in ("K10", "K500"):
            (ar / f"hot2e_{w}_orig_{k}.csv").write_text("x")
        for n in ("N14", "N28"):
            (ar / f"freqdump_{w}_orig_{n}.csv").write_text("x")
        (sr / f"hotpages_{w.lower()}.csv").write_text("x")
        for n in (1, 2):
            for b in ("N14", "N28"):
                (ar / f"learned_markov_{w}_orig_{b}_test{n}.csv").write_text("x")
        log, lock = d / "log.jsonl", d / "lock"
        env = dict(os.environ, STUB_LOG=str(log), BENCH_LOCK_FILE=str(lock), SEEDS="1 2",
                   PREAD_REPS="3", ASYNC_REPS="4", **(env_extra or {}))
        cmd = ["bash", str(d / "tools" / script), *args]
        if locked:
            cmd = [str(d / "scripts/bench_lock.sh")] + cmd
        r = subprocess.run(cmd, cwd=d, env=env, capture_output=True, text=True)
        calls = [json.loads(l.replace(str(d), "<repo>")) for l in log.read_text().splitlines()] if log.exists() else []
        return d, r, calls

    @staticmethod
    def old(script):
        r = subprocess.run(["git", "show", f"{BASE}:tools/{script}"], cwd=ROOT, capture_output=True, text=True)
        if r.returncode:
            raise unittest.SkipTest(f"{BASE} is not in this repository")
        return r.stdout

    @staticmethod
    def new(script):
        return (ROOT / "tools" / script).read_text()

    @staticmethod
    def without_cpu(call):
        a = call.get("argv")
        if a is None:
            return call
        i = a.index("--cpu")
        assert a[i + 1] == "10"
        return {**call, "argv": a[:i] + a[i + 2:]}

    def check(self, script, args):
        d0, r0, old = self.run_script(script, self.old(script), args, locked=False)
        self.assertEqual(r0.returncode, 0, r0.stderr)
        old_default = "results/native_headtohead" + (f"_{args[0]}" if args else "")
        d1, r1, new = self.run_script(script, self.new(script), args, locked=True,
                                      env_extra={"NATIVE_H2H_OUT": old_default})
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual((d1 / old_default / "WORKLOAD").read_text(), (args[0] if args else "YC") + "\n")
        (d1 / old_default / "WORKLOAD").unlink()
        runs = [c for c in new if "argv" in c]
        self.assertGreaterEqual(len(runs), 4)          # Run-A and Run-B in-process, Run-C by script, per fold
        for c in runs:
            a = c["argv"]
            self.assertEqual(a[a.index("--cpu") + 1], "10", c)
        self.assertEqual([self.without_cpu(c) for c in new], old)
        self.assertEqual(sorted(p.relative_to(d1).as_posix() for p in (d1 / "results").rglob("*") if p.is_file()),
                         sorted(p.relative_to(d0).as_posix() for p in (d0 / "results").rglob("*") if p.is_file()))
        return new, old

    def test_yc_argv_equals_the_old_script_apart_from_cpu_10(self):
        new, old = self.check("native_headtohead.sh", ())
        self.assertTrue(any(c.get("workloads", {}).get("YC", "").endswith("workload_YC_2.txt") for c in new))

    def test_multi_argv_equals_the_old_script_apart_from_cpu_10(self):
        for w in ("YCu", "YCh01"):
            with self.subTest(w=w):
                self.check("native_headtohead_multi.sh", (w,))

    def test_both_stop_without_the_bench_lock_and_run_nothing(self):
        for script, args in (("native_headtohead.sh", ()), ("native_headtohead_multi.sh", ("YCu",))):
            d, r, calls = self.run_script(script, self.new(script), args, locked=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("bench lock", r.stderr)
            self.assertEqual(calls, [])

    def test_a_lock_held_by_someone_else_means_no_run(self):
        d = self.sandbox("native_headtohead.sh", self.new("native_headtohead.sh"))
        fd = os.open(d / "lock", os.O_CREAT | os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            r = subprocess.run([str(d / "scripts/bench_lock.sh"), "bash", str(d / "tools/native_headtohead.sh")],
                               cwd=d, env=dict(os.environ, BENCH_LOCK_FILE=str(d / "lock")),
                               capture_output=True, text=True)
        finally:
            os.close(fd)
        self.assertEqual(r.returncode, 75)
        self.assertFalse((d / "results").exists())

    def test_the_repo_is_found_from_the_script_not_from_a_machine_path(self):
        for script in ("native_headtohead.sh", "native_headtohead_multi.sh"):
            text = self.new(script)
            self.assertNotIn("/home/u03", text)
            self.assertIn('BASH_SOURCE[0]', text)

    SCRIPTS = (("native_headtohead.sh", ()), ("native_headtohead_multi.sh", ("YCu",)))

    def test_without_an_output_directory_nothing_runs(self):
        for script, args in self.SCRIPTS:
            with self.subTest(script=script):
                d, r, calls = self.run_script(script, self.new(script), args)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("NATIVE_H2H_OUT", r.stderr)
                self.assertEqual(calls, [])
                self.assertFalse((d / "results").exists())

    def test_an_existing_output_directory_is_refused_and_left_as_it_was(self):
        for script, args in self.SCRIPTS:
            for files in ({}, {"seed1/summary.csv": "seed rows\n", "summary.csv": "ten seeds\n"}):
                with self.subTest(script=script, files=sorted(files)):
                    d = self.sandbox(script, self.new(script))
                    out = d / "results/native_headtohead"
                    out.mkdir(parents=True)
                    for rel, text in files.items():
                        (out / rel).parent.mkdir(parents=True, exist_ok=True)
                        (out / rel).write_text(text)
                    d, r, calls = self.run_script(script, None, args, d=d,
                                                  env_extra={"NATIVE_H2H_OUT": "results/native_headtohead"})
                    self.assertNotEqual(r.returncode, 0)
                    self.assertIn("exists", r.stderr)
                    self.assertEqual(calls, [])
                    self.assertEqual({p.relative_to(out).as_posix(): p.read_text() for p in out.rglob("*") if p.is_file()},
                                     files)

    def test_a_second_workload_cannot_use_the_first_ones_directory(self):
        d, r, calls = self.run_script("native_headtohead.sh", self.new("native_headtohead.sh"),
                                      env_extra={"NATIVE_H2H_OUT": "results/shared"})
        self.assertEqual(r.returncode, 0, r.stderr)
        (d / "tools/native_headtohead_multi.sh").write_text(self.new("native_headtohead_multi.sh"))
        before = (d / "results/shared/summary.csv").read_text()
        d, r, again = self.run_script("native_headtohead_multi.sh", None, ("YCu",), d=d,
                                      env_extra={"NATIVE_H2H_OUT": "results/shared"})
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(again, calls)
        self.assertEqual((d / "results/shared/WORKLOAD").read_text(), "YC\n")
        self.assertEqual((d / "results/shared/summary.csv").read_text(), before)

    def test_a_fold_without_summary_rows_fails(self):
        for script, args in self.SCRIPTS:
            for empty in ("all", "lp"):
                with self.subTest(script=script, empty=empty):
                    d, r, calls = self.run_script(script, self.new(script), args,
                                                  env_extra={"NATIVE_H2H_OUT": "results/x", "STUB_EMPTY": empty})
                    self.assertNotEqual(r.returncode, 0)
                    self.assertIn("no summary row", r.stdout)
                    self.assertFalse((d / "results/x/summary.csv").exists())


if __name__ == "__main__":
    unittest.main()
