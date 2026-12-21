"""tools/native_headtohead.sh and native_headtohead_multi.sh in a sandbox repo with a stub
run_experiment_ycsb and a stub train_markov.py: the argv they give the runner and the trainer is
what the scripts at daaa171 gave them, apart from the harness CPU and where the learned hotsets
live, and they run only under the bench lock and inside its CPU set. They write only into a new
NATIVE_H2H_OUT directory that records its workload: the learned hotsets are trained there for every
run, never read from or written to strategies/access/runs, and the sha256 of every hotset the run
reads is recorded there. A SEEDS entry that is not a positive decimal, a SEEDS with no entry or a
repeated seed, an output directory whose parent does not exist and an EXPERIMENT_ROOT that is not
the script's own checkout are refused before anything runs, and a fold fails unless it has a
baseline row and a row for every strategy its runs were asked for. The real
runner, harness and bench lock are never touched; the sandbox has its own lock file.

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
ROOT = Path(os.environ.get("EXPERIMENT_ROOT") or Path.cwd())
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
    strategies = a[a.index("--strategy") + 1].split(",") + ([] if "--no-baseline" in a else ["baseline"])
    failed = os.environ.get("STUB_FAILED", "").split()
    empty = os.environ.get("STUB_EMPTY") in ("all", out.name)
    rows = "" if empty else "".join(f"{a[a.index('--workload') + 1]},orig,{s},async\\n" for s in strategies
                                    if f"{out.name}:{s}" not in failed)
    for kind in ("raw", "summary"):
        (out / f"{kind}.csv").write_text("workload,db,strategy,arm\\n" + rows)
if __name__ == "__main__":
    main()
'''
TRAIN = '''
import json, os, sys
from pathlib import Path
with open(os.environ["STUB_LOG"], "a") as f:
    f.write(json.dumps({"train": sys.argv}) + "\\n")
a = sys.argv
arg = lambda k: a[a.index(k) + 1]
runs, w, t = Path(arg("--runs-dir")), arg("--w"), arg("--test-seed")
runs.mkdir(parents=True, exist_ok=True)
for n in arg("--budget").split(","):
    for kind in ("learned_markov", "frequency"):
        (runs / f"{kind}_{w}_orig_N{n}_test{t}.csv").write_text(f"trained {kind} {w} N{n} test{t}\\n")
    (runs / f"learned_markov_{w}_orig_N{n}_test{t}.meta.json").write_text("{}\\n")
'''
HOTSETS = "hotsets"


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

    @staticmethod
    def master_hotsets(w):
        """The shared hotsets a run reads, relative to the repo: 2e, 2d (through strategies/access),
        2f_slru and lp, 2f_top14/28."""
        return [f"strategies/access/runs/hot2e_{w}_orig_K10.csv", f"strategies/access/runs/hot2e_{w}_orig_K500.csv",
                f"strategies/access/runs/hotpages_{w.lower()}.csv", f"strategies/slru/runs/hotpages_{w.lower()}.csv",
                f"strategies/access/runs/freqdump_{w}_orig_N14.csv", f"strategies/access/runs/freqdump_{w}_orig_N28.csv"]

    def run_script(self, script, text, args=(), locked=True, env_extra=None, d=None, stale=(), prefix=(), masters=True):
        """stale: (test seed, budget) pairs whose learned hotset is left in strategies/access/runs
        from an earlier run."""
        d = d or self.sandbox(script, text)
        w = args[0] if args else "YC"
        ar = d / "strategies/access/runs"
        for rel in self.master_hotsets(w) if masters else ():
            (d / rel).write_text(f"master {rel}\n")
        for n, b in stale:
            (ar / f"learned_markov_{w}_orig_{b}_test{n}.csv").write_text("stale\n")
        (d / "results").mkdir(exist_ok=True)
        log, lock = d / "log.jsonl", d / "lock"
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONDONTWRITEBYTECODE", "EXPERIMENT_ROOT")}
        env.update(STUB_LOG=str(log), BENCH_LOCK_FILE=str(lock), SEEDS="1 2", PREAD_REPS="3", ASYNC_REPS="4")
        env.update(env_extra or {})
        env = {k: v for k, v in env.items() if v is not None}
        cmd = [*prefix, "bash", str(d / "tools" / script), *args]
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
    def as_old(call, out):
        """The call the daaa171 script made for this one. The differences, all of them: the runner
        gets --cpu 10; Run-C gets --learned-dir <out>/hotsets; train_markov.py gets
        --runs-dir <out>/hotsets instead of strategies/access/runs."""
        hs = f"{out}/{HOTSETS}"
        if "train" in call:
            a = list(call["train"])
            i = a.index("--runs-dir")
            assert a[i + 1] == hs, a
            a[i + 1] = "strategies/access/runs"
            return {"train": a}
        a = list(call["argv"])
        i = a.index("--cpu")
        assert a[i + 1] == "10", a
        del a[i:i + 2]
        if "--learned-dir" in a:
            i = a.index("--learned-dir")
            assert a[i + 1] == hs, a
            del a[i:i + 2]
        return {**call, "argv": a}

    def check(self, script, args):
        d0, r0, old = self.run_script(script, self.old(script), args, locked=False)
        self.assertEqual(r0.returncode, 0, r0.stderr)
        out = "results/native_headtohead" + (f"_{args[0]}" if args else "")
        d1, r1, new = self.run_script(script, self.new(script), args, locked=True, env_extra={"NATIVE_H2H_OUT": out})
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual((d1 / out / "WORKLOAD").read_text(), (args[0] if args else "YC") + "\n")
        runs = [c for c in new if "argv" in c]
        self.assertGreaterEqual(len(runs), 4)          # Run-A and Run-B in-process, Run-C by script, per fold
        self.assertEqual(len([c for c in old if "train" in c]), 2)
        learned = [c["argv"] for c in runs if any(s.startswith("learned_markov") for s in c["argv"])]
        self.assertEqual(len(learned), 2)
        for a in learned:
            self.assertEqual(a[a.index("--learned-dir") + 1], f"{out}/{HOTSETS}")
        self.assertEqual([self.as_old(c, out) for c in new], old)
        own = {"WORKLOAD", "hotsets.sha256"}
        self.assertEqual(sorted(p.relative_to(d1).as_posix() for p in (d1 / "results").rglob("*") if p.is_file()
                                if p.name not in own and p.parent.name != HOTSETS),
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
                self.assertEqual(list((d / "results").iterdir()), [])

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
            for empty in ("all", "main", "lp", "learned"):
                with self.subTest(script=script, empty=empty):
                    d, r, calls = self.run_script(script, self.new(script), args,
                                                  env_extra={"NATIVE_H2H_OUT": "results/x", "STUB_EMPTY": empty})
                    self.assertNotEqual(r.returncode, 0)
                    self.assertIn("no summary row", r.stdout)
                    self.assertFalse((d / "results/x/summary.csv").exists())


    @staticmethod
    def tree(d, out):
        """Every file of the sandbox outside the output directory and the test's own log and lock."""
        return {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*")
                if p.is_file() and not p.is_relative_to(d / out) and p.name not in ("log.jsonl", "lock")}

    def test_nothing_outside_the_output_directory_is_written_or_reused(self):
        """Learned hotsets left in strategies/access/runs by an earlier run (both budgets for fold 1,
        only N28 for fold 2, the case train_markov.py used to overwrite) are neither read nor changed."""
        for script, args in self.SCRIPTS:
            with self.subTest(script=script):
                w = args[0] if args else "YC"
                d = self.sandbox(script, self.new(script))
                stale = [(1, "N14"), (1, "N28"), (2, "N28")]
                for rel in self.master_hotsets(w):
                    (d / rel).write_text(f"master {rel}\n")
                for n, b in stale:
                    (d / f"strategies/access/runs/learned_markov_{w}_orig_{b}_test{n}.csv").write_text("stale\n")
                before = self.tree(d, "results/x")
                d, r, calls = self.run_script(script, None, args, d=d, stale=stale, env_extra={"NATIVE_H2H_OUT": "results/x"})
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.tree(d, "results/x"), before)
                trains = [c["train"] for c in calls if "train" in c]
                self.assertEqual([t[t.index("--test-seed") + 1] for t in trains], ["1", "2"])
                for t in trains:
                    self.assertEqual(t[t.index("--runs-dir") + 1], f"results/x/{HOTSETS}")
                hs = d / "results/x" / HOTSETS
                for n in (1, 2):
                    for b in ("N14", "N28"):
                        self.assertEqual((hs / f"learned_markov_{w}_orig_{b}_test{n}.csv").read_text(),
                                         f"trained learned_markov {w} {b} test{n}\n")

    def test_on_the_frozen_hotsets_nothing_is_trained_and_no_master_hotset_is_read(self):
        """FROZEN_HOTSETS (scripts/final_batch.py sets it): the runner copies its frozen hotsets, so
        the scripts train nothing, need no master hotset and give Run-C no --learned-dir. Every
        other argument of every run is the one of a run that builds its hotsets."""
        for script, args in self.SCRIPTS:
            with self.subTest(script=script):
                _, r0, built = self.run_script(script, self.new(script), args, env_extra={"NATIVE_H2H_OUT": "results/x"})
                self.assertEqual(r0.returncode, 0, r0.stderr)
                d, r, calls = self.run_script(script, self.new(script), args, masters=False,
                                              env_extra={"NATIVE_H2H_OUT": "results/x", "FROZEN_HOTSETS": "s01/ycsb"})
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual([c for c in calls if "train" in c], [])
                self.assertEqual(len(calls), 6)
                want = [dict(c, argv=[a for i, a in enumerate(c["argv"]) if a != "--learned-dir" and c["argv"][i - 1] != "--learned-dir"])
                        for c in built if "argv" in c]
                self.assertEqual(calls, want)
                self.assertTrue(any("--learned-dir" in c.get("argv", ()) for c in built))
                self.assertEqual([p.name for p in (d / "results/x").iterdir() if p.name in (HOTSETS, "models", "hotsets.sha256")], [])
                _, r, calls = self.run_script(script, self.new(script), args, masters=False, env_extra={"NATIVE_H2H_OUT": "results/x"})
                self.assertNotEqual(r.returncode, 0, "without FROZEN_HOTSETS a missing master hotset stops the run")
                self.assertEqual([c for c in calls if "argv" in c], [])

    def test_the_sha256_of_every_hotset_the_run_reads_is_recorded(self):
        import hashlib
        for script, args in self.SCRIPTS:
            with self.subTest(script=script):
                w = args[0] if args else "YC"
                d, r, calls = self.run_script(script, self.new(script), args, env_extra={"NATIVE_H2H_OUT": "results/x"})
                self.assertEqual(r.returncode, 0, r.stderr)
                lines = (d / "results/x/hotsets.sha256").read_text().splitlines()
                recorded = dict(reversed(l.split("  ", 1)) for l in lines)
                learned = [f"results/x/{HOTSETS}/learned_markov_{w}_orig_{b}_test{n}.csv" for n in (1, 2) for b in ("N14", "N28")]
                self.assertEqual(sorted(recorded), sorted(self.master_hotsets(w) + learned))
                for rel, sha in recorded.items():
                    self.assertEqual(sha, hashlib.sha256((d / rel).read_bytes()).hexdigest(), rel)

    def test_a_repeated_seed_is_refused_before_any_run(self):
        for script, args in self.SCRIPTS:
            for seeds in ("1 1", "1 2 1"):
                with self.subTest(script=script, seeds=seeds):
                    d, r, calls = self.run_script(script, self.new(script), args,
                                                  env_extra={"NATIVE_H2H_OUT": "results/x", "SEEDS": seeds})
                    self.assertNotEqual(r.returncode, 0)
                    self.assertIn("SEEDS", r.stderr)
                    self.assertEqual(calls, [])
                    self.assertEqual(list((d / "results").iterdir()), [])

    def refused(self, script, args, env, says, d=None):
        d, r, calls = self.run_script(script, self.new(script), args, d=d, env_extra={"NATIVE_H2H_OUT": "results/x", **env})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(says, r.stderr)
        self.assertEqual(calls, [])
        self.assertEqual(list((d / "results").iterdir()), [])

    def test_without_seeds_the_ten_folds_run(self):
        for script, args in self.SCRIPTS:
            with self.subTest(script=script):
                d, r, calls = self.run_script(script, self.new(script), args,
                                              env_extra={"NATIVE_H2H_OUT": "results/x", "SEEDS": None})
                self.assertEqual(r.returncode, 0, r.stderr)
                trains = [c["train"] for c in calls if "train" in c]
                self.assertEqual([t[t.index("--test-seed") + 1] for t in trains], [str(n) for n in range(1, 11)])
                self.assertEqual(sorted({l.split(",", 1)[0] for l in (d / "results/x/summary.csv").read_text().splitlines()[1:]}, key=int),
                                 [str(n) for n in range(1, 11)])

    def test_a_seed_that_is_not_a_positive_decimal_or_no_seed_at_all_is_refused_before_any_run(self):
        """SEEDS="1 01" used to pass the repeat check and run fold 1 twice (seed1/ and seed01/)."""
        for script, args in self.SCRIPTS:
            for seeds in ("1 01", "01", " ", "\t", "0", "1 -2", "+1", "1.0", "1 x", "*", "1 2,3"):
                with self.subTest(script=script, seeds=seeds):
                    self.refused(script, args, {"SEEDS": seeds}, "SEEDS")

    def test_an_output_directory_whose_parent_is_missing_is_refused(self):
        for script, args in self.SCRIPTS:
            for out in ("results/no/x", "no/x"):
                with self.subTest(script=script, out=out):
                    d = self.sandbox(script, self.new(script))
                    self.refused(script, args, {"NATIVE_H2H_OUT": out}, "parent", d=d)
                    self.assertFalse((d / "no").exists())

    def test_an_experiment_root_other_than_the_scripts_checkout_is_refused(self):
        """The runner reads the database, traces and master hotsets under EXPERIMENT_ROOT, while
        hotsets.sha256 hashes the script's checkout; another checkout would be measured unrecorded."""
        other = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(other)])
        for script, args in self.SCRIPTS:
            for root in (str(other), str(other / "missing")):
                with self.subTest(script=script, root=root):
                    self.refused(script, args, {"EXPERIMENT_ROOT": root}, "EXPERIMENT_ROOT")

    def test_an_experiment_root_that_resolves_to_the_scripts_checkout_runs(self):
        for script, args in self.SCRIPTS:
            d = self.sandbox(script, self.new(script))
            link = Path(tempfile.mkdtemp()) / "link"
            self.addCleanup(subprocess.run, ["rm", "-rf", str(link.parent)])
            link.symlink_to(d)
            for root in (str(d), str(link), str(d / "tools" / "..")):
                with self.subTest(script=script, root=root):
                    subprocess.run(["rm", "-rf", str(d / "results")])
                    d, r, calls = self.run_script(script, None, args, d=d,
                                                  env_extra={"NATIVE_H2H_OUT": "results/x", "EXPERIMENT_ROOT": root})
                    self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_fold_without_its_baseline_or_one_requested_strategy_fails(self):
        """Every (run, strategy) the runner was asked for in a complete run, plus Run-A's baseline,
        is taken out of the summary in turn: the fold fails and nothing is merged."""
        for script, args in self.SCRIPTS:
            d, r, calls = self.run_script(script, self.new(script), args, env_extra={"NATIVE_H2H_OUT": "results/x"})
            self.assertEqual(r.returncode, 0, r.stderr)
            asked = {(Path(a[a.index("--outdir") + 1]).name, s) for a in (c["argv"] for c in calls if "argv" in c)
                     for s in a[a.index("--strategy") + 1].split(",")}
            self.assertEqual(len(asked), 12)
            for run, strategy in sorted(asked | {("main", "baseline")}):
                with self.subTest(script=script, failed=f"{run}:{strategy}"):
                    d, r, _ = self.run_script(script, self.new(script), args,
                                              env_extra={"NATIVE_H2H_OUT": "results/x", "SEEDS": "2",
                                                         "STUB_FAILED": f"{run}:{strategy}"})
                    self.assertNotEqual(r.returncode, 0)
                    self.assertIn(f"fold 2: {run} has no summary row for {strategy}", r.stdout)
                    self.assertFalse((d / "results/x/seed2/summary.csv").exists())
                    self.assertFalse((d / "results/x/summary.csv").exists())

    def test_a_script_started_on_a_wider_mask_under_the_lock_runs_nothing(self):
        for script, args in self.SCRIPTS:
            with self.subTest(script=script):
                d, r, calls = self.run_script(script, self.new(script), args, prefix=("taskset", "-c", "0-15"),
                                              env_extra={"NATIVE_H2H_OUT": "results/x"})
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("bench_lock.sh", r.stderr)
                self.assertEqual(calls, [])
                self.assertEqual(list((d / "results").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
