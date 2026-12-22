"""No runner of the final batch generates a hotset (PI decision 1 of 2026-12-22, second round).

BeforeAfter is the proof that reading the frozen files leaves the measurement path alone. Each
run_experiment.py, aging, head-to-head and run_r3.py invocation of the chosen blocks runs twice
with a recorder in place of the harness (tests/fixtures/record_runs.py): once with the runners of
commit BASE, which build their hotsets from the sources, and once with this checkout's runners on
FROZEN_HOTSETS. The harness commands, their order, the environment the harness starts in, the
delivery scripts and the bytes of every hotset file must be the same, and the files must be the
list's. For run_r3.py the files are everything under plans/, oracle.csv included. The head-to-head scripts' three
runs per fold are made as the scripts make them (tests.test_native_headtohead holds their argv).
For aging, the old runner's residency step is replaced by one that marks the frozen set's pages
resident; that the frozen sets are what that step gives is tools/final_batch_hotsets.py's record.

Blocks 1 and 6 by default; FROZEN_PROOF_BLOCKS=all (or 2,3) for others. Needs the gitignored
per-seed inputs (this checkout or the main one); skipped without them.

Generation holds the refusals: with FROZEN_HOTSETS set every step that generates a hotset stops,
and so does a hotset file the list or the store lacks.

Run: python3 -m unittest tests.test_frozen_hotsets
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import final_batch_hotsets as H  # noqa: E402
import final_batch_plan as P  # noqa: E402

BASE = "6eb7022"             # the last commit whose runners build every hotset themselves
RUNNERS = ("run_experiment.py", "run_experiment_ycsb.py", "churn.py", "cadence.py", "churn_ycsb.py", "cadence_ycsb.py", "scripts")
RECORD = REPO / "tests/fixtures/record_runs.py"
LST = H.load()
PLAN = P.build()


def record(code, kind, out, argv, tree, frozen=None, opts=()):
    env = {k: v for k, v in os.environ.items() if k not in (H.F.ENV_ID, H.F.ENV_OUT)}
    env.update(EXPERIMENT_ROOT=str(tree), PYTHONDONTWRITEBYTECODE="1")
    if frozen:
        env.update({H.F.ENV_ID: frozen[0], H.F.ENV_OUT: str(frozen[1])})
    r = subprocess.run([sys.executable, str(RECORD), str(code), kind, str(out), *opts, "--", *argv], env=env, capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"{kind} {' '.join(argv)}: {r.stderr[-1500:]}")
    return json.loads(r.stdout)


def head_to_head(inv, out, learned_dir):
    """[(kind opts, runner argv)] of one fold, as tools/native_headtohead*.sh start run_experiment_ycsb.py."""
    w, n = inv.cells[0].workload, inv.block
    trace = ("--trace", f"{w}=workloads_refined/traces/seeds/workload_{w}_{n}.txt")
    reps = str(P.YCSB_REPS)
    return [(trace, ["run", "--workload", w, "--db", "orig", "--strategy", ",".join(P.YCSB_OURS), "--pread-reps", reps, "--async-reps", reps,
                     "--cpu", str(P.CPU), "--outdir", f"{out}/seed{n}/main"]),
            (trace, ["run", "--workload", w, "--db", "orig", "--no-baseline", "--strategy", ",".join(P.STRATS_LP), "--pread-reps", reps,
                     "--async-reps", "0", "--cpu", str(P.CPU), "--outdir", f"{out}/seed{n}/lp"]),
            ((), ["run", "--seed", str(n), "--workload", w, "--db", "orig", "--no-baseline", "--strategy", ",".join(P.YCSB_LEARNED),
                  "--pread-reps", reps, "--async-reps", reps, *(("--learned-dir", str(learned_dir)) if learned_dir else ()),
                  "--cpu", str(P.CPU), "--outdir", f"{out}/seed{n}/learned"])]


def dry_run(code, inv, tree, frozen):
    """The stdout of the invocation's dry run, which prints each hotset's page count."""
    out = "/nonexistent/out"
    env = {k: v for k, v in os.environ.items() if k not in (H.F.ENV_ID, H.F.ENV_OUT)}
    env.update(EXPERIMENT_ROOT=str(tree), PYTHONDONTWRITEBYTECODE="1", **({H.F.ENV_ID: inv.id, H.F.ENV_OUT: out} if frozen else {}))
    r = subprocess.run([sys.executable, str(Path(code) / inv.dry_argv[1]), *(a.replace("{out}", out) for a in inv.dry_argv[2:])],
                       env=env, capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"dry run of {inv.id}: {r.stderr[-1500:]}")
    return r.stdout


def both(inv, old_code, tree, t):
    """(before, after): the invocation recorded with BASE's runners and with this checkout's on the frozen hotsets."""
    got = []
    for label, code, frozen in (("old", old_code, False), ("new", REPO, True)):
        out = Path(t) / label / "out"
        out.parent.mkdir(parents=True)
        on = (inv.id, out) if frozen else None
        if inv.runner == "ycsb":
            w = inv.cells[0].workload
            learned = None if frozen else H._train(tree, w, inv.block, Path(t) / "trained")
            parts = [record(code, "ycsb", out, argv, tree, on, opts) for opts, argv in head_to_head(inv, out, learned)]
            rec = {"runs": [[*r[:3], p["envs"][r[3]]] for p in parts for r in p["runs"]], "envs": [e for p in parts for e in p["envs"]],
                   "hotsets": parts[-1]["hotsets"]}
        elif inv.runner == "aging":
            t0 = Path(t) / "t0"
            t0.mkdir(exist_ok=True)
            for f, digest in LST["delivered"][inv.id].items():
                shutil.copyfile(H.F.store_path(digest), t0 / Path(f).name)
            rec = record(code, "aging", out, [a.replace("{out}", str(out)) for a in inv.argv[2:]], tree, on, () if frozen else ("--t0", str(t0)))
        elif inv.runner == "run_r3":
            bh = Path(t) / "benchmark_harness"
            bh.write_text("stands for the harness binary\n")
            rec = record(code, "r3", out, [a.replace("{out}", str(out)) for a in inv.argv[2:]], tree, on, ("--root", str(REPO), "--bh", str(bh)))
        else:
            rec = record(code, "run", out, [a.replace("{out}", str(out)) for a in inv.argv[2:]], tree, on)
        got.append(rec)
    return got


class BeforeAfter(unittest.TestCase):
    def test_every_run_has_the_harness_command_and_the_hotset_bytes_it_had(self):
        data = H.data_root()
        missing = [p for p in LST["sources"] if not (REPO / p).is_file() and not (data / p).is_file()]
        if missing or not (REPO / "pipeline/engine/prefetch_warmer/src/warmer").exists():
            self.skipTest(f"needs the gitignored per-seed inputs ({len(missing)} missing) and a built warmer")
        want = os.environ.get("FROZEN_PROOF_BLOCKS", "1,6")
        blocks = P.SEEDS if want == "all" else tuple(int(b) for b in want.split(","))
        invs = [i for i in PLAN if H.frozen(i) and i.block in blocks]
        self.assertEqual({i.runner for i in invs}, {"run_experiment", "ycsb", "aging", "run_r3"})
        runs = 0
        with tempfile.TemporaryDirectory() as t:
            old_code = Path(t) / "base"
            old_code.mkdir()
            tar = subprocess.run(["git", "-C", str(REPO), "archive", BASE, "--", *RUNNERS], capture_output=True, check=True).stdout
            subprocess.run(["tar", "-x", "-C", str(old_code)], input=tar, check=True)
            self.assertNotIn("frozen_hotsets", (old_code / "run_experiment.py").read_text())
            tree = H.merged_inputs(data, Path(t) / "tree")
            for n, inv in enumerate(invs):
                old, new = both(inv, old_code, tree, Path(t) / str(n))
                self.assertEqual(new["envs"], old["envs"], f"{inv.id}: the environment the harness starts in changed")
                self.assertEqual([k for e in new["envs"] for k in e if k.startswith(H.F.ENV_ID)], [], inv.id)
                self.assertEqual(new["runs"], old["runs"], f"{inv.id}: a harness command, its delivery script or the order changed")
                self.assertEqual(new["hotsets"], old["hotsets"], f"{inv.id}: a hotset file's bytes changed")
                self.assertEqual({f: d for f, d in new["hotsets"].items() if not f.endswith("/oracle.csv")}, LST["delivered"][inv.id],
                                 f"{inv.id}: the files are the list's")
                measured = [r for r in new["runs"] if r[0] not in ("age", "drop-caches")]
                self.assertEqual(len(measured), sum(c.runs for c in inv.cells), f"{inv.id}: every run of the plan was recorded")
                self.assertTrue(all("--verify-hotset" not in r[1] or r[1][r[1].index("--verify-hotset") + 1].startswith("{out}/") for r in measured))
                runs += len(measured)
                if inv.runner == "run_experiment":
                    planned = dry_run(REPO, inv, tree, True)
                    self.assertEqual(planned, dry_run(old_code, inv, tree, False), f"{inv.id}: the dry run prints other page counts")
                    self.assertEqual(planned.count(" pages "), len({(c.workload, c.db, c.strategy) for c in inv.cells}), inv.id)
                shutil.rmtree(Path(t) / str(n))
        print(f"\nfrozen-hotset proof: blocks {','.join(map(str, blocks))}, {len(invs)} invocations, {runs} runs identical", file=sys.stderr)


def frozen_python(code, id_="s01/A", out="/nonexistent/out"):
    env = dict(os.environ, **{H.F.ENV_ID: id_, H.F.ENV_OUT: out}, PYTHONDONTWRITEBYTECODE="1")
    env.pop("EXPERIMENT_ROOT", None)
    return subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True)


class Generation(unittest.TestCase):
    def stops(self, r, what):
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn(f"{what}: FROZEN_HOTSETS=s01/A is set, so this run reads the frozen hotsets of {H.LIST} and generates none", r.stderr)

    def test_the_runners_hotset_builders_stop(self):
        for mod in ("run_experiment", "run_experiment_ycsb"):
            with self.subTest(mod):
                self.stops(frozen_python(f"import {mod} as R; R.select_pages(R.resolve_strategy('layers_5'), 'A', 'orig', {{}})"), "select_pages")
                self.stops(frozen_python(f"import {mod} as R; R.build_hotset(set(), {{}}, '/nonexistent/h.csv')"), "build_hotset")
                self.stops(frozen_python(f"import {mod} as R; R.regen_hotsets(None)"), "--regen-hotsets")

    def test_the_aging_runner_does_not_build_its_t0_hotsets(self):
        self.stops(frozen_python("import churn; churn._build_t0_hotsets(None, 'YD', 'orig', {}, None, None)"), "aging t=0 hotsets")

    def test_the_generator_of_the_hot_leaves_stops(self):
        with tempfile.TemporaryDirectory() as t:
            env = dict(os.environ, **{H.F.ENV_ID: "s01/A", H.F.ENV_OUT: t}, PYTHONDONTWRITEBYTECODE="1")
            args = [f"{t}/{name}" for name in ("db", "classify", "hot", "workload")]      # under t: sqlite3 creates a database it is asked to open
            r = subprocess.run([sys.executable, str(REPO / "strategies/access/runs/gen_hotleaves.py"), *args, "10", t + "/out.csv"],
                               cwd=t, env=env, capture_output=True, text=True)
            self.stops(r, "gen_hotleaves.py")
            self.assertEqual(os.listdir(t), [], "nothing was written")

    def test_the_generator_of_the_hot_leaves_stops_when_a_runner_starts_it(self):
        """The runner's own environment has lost the two variables; its call of the generator hands them back."""
        fixture = str(REPO / "tests/fixtures/spawn_gen_hotleaves.py")
        clean = {k: v for k, v in os.environ.items() if k not in (H.F.ENV_ID, H.F.ENV_OUT, "EXPERIMENT_ROOT")}
        for site in ("run_experiment", "run_experiment_ycsb", "churn"):
            with self.subTest(site):
                r = subprocess.run([sys.executable, fixture, site], env=dict(clean, **{H.F.ENV_ID: "s01/A", H.F.ENV_OUT: "/nonexistent/out"}, PYTHONDONTWRITEBYTECODE="1"),
                                   cwd=REPO, capture_output=True, text=True)
                calls = json.loads(r.stdout or "[]")
                self.assertEqual(len(calls), 1, r.stderr[-1500:])
                self.assertNotEqual(calls[0]["rc"], 0)
                self.assertIn(f"gen_hotleaves.py: FROZEN_HOTSETS=s01/A is set, so this run reads the frozen hotsets of {H.LIST} and generates none", calls[0]["stderr"])
                r = subprocess.run([sys.executable, fixture, site], env=dict(clean, PYTHONDONTWRITEBYTECODE="1"), cwd=REPO, capture_output=True, text=True)
                calls = json.loads(r.stdout or "[]")
                self.assertEqual([c["env_given"] for c in calls], [False], "off the frozen hotsets the generator starts as it always did")
                self.assertNotIn("FROZEN_HOTSETS", calls[0]["stderr"])

    def test_the_variables_stop_at_the_runner(self):
        r = frozen_python("import os, run_experiment as R; print(R.frozen_hotsets.invocation(), R.frozen_hotsets.out(), "
                          "[k for k in os.environ if k.startswith('FROZEN_HOTSETS')])")
        self.assertEqual(r.stdout.strip(), "s01/A /nonexistent/out []", r.stderr)
        r = frozen_python("import sys; sys.path.insert(0, 'scripts'); import frozen_hotsets as F, run_experiment as R; "
                          "print(F.active(), R.frozen_hotsets.active(), R.frozen_hotsets.invocation())")
        self.assertEqual(r.stdout.strip(), "True True s01/A", "a second copy of the module is on the frozen hotsets too")
        r = frozen_python("import os, subprocess, run_experiment; print(subprocess.run(['env'], capture_output=True, text=True).stdout.count('FROZEN_HOTSETS'))")
        self.assertEqual(r.stdout.strip(), "0", "a child of the runner inherits neither variable")

    def test_run_r3_copies_its_page_lists_and_builds_none(self):
        """On another seed's entry: run_r3 would build seed 1's page lists from the sources if it built any."""
        with tempfile.TemporaryDirectory() as t:
            r = frozen_python("import sys, pathlib; sys.path.insert(0, 'scripts'); import run_r3 as R; "
                              f"R.plan_files(R.load_config()[0], pathlib.Path({t!r}), 'A', 1)", id_="s02/r3", out=t)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn(f"plans/A-s01/Skel.csv is not a frozen hotset of s02/r3 in {H.LIST}", r.stderr)
            self.assertEqual(list(Path(t).glob("plans/A-s01")), [], "no page list was delivered")

    def test_the_trainer_of_the_learned_hotsets_stops(self):
        with tempfile.TemporaryDirectory() as t:
            r = frozen_python("import runpy, sys; sys.argv = ['train_markov.py', '--db', 'x', '--classify', 'x', '--w', 'YC', '--layout', 'orig', "
                              f"'--test-seed', '1', '--train-seeds', '2', '--workload-pattern', 'x', '--artifact-dir', {t + '/a'!r}, '--runs-dir', {t + '/r'!r}]; "
                              "runpy.run_path('strategies/learned/train_markov.py', run_name='__main__')")
            self.stops(r, "train_markov.py")
            self.assertEqual(os.listdir(t), [], "nothing was written")

    def test_a_hotset_file_the_list_lacks_stops_the_runner(self):
        with tempfile.TemporaryDirectory() as t:
            r = frozen_python(f"import run_experiment as R; R.frozen_hotsets.install({t + '/work/hotset_A_orig_2f_top15.csv'!r})", out=t)
            self.assertIn(f"work/hotset_A_orig_2f_top15.csv is not a frozen hotset of s01/A in {H.LIST}", r.stderr)
            r = frozen_python(f"import run_experiment as R; R.frozen_hotsets.install({t + '/elsewhere.csv'!r})", out=t + "/out")
            self.assertIn("is not under FROZEN_HOTSETS_OUT", r.stderr)

    def test_a_store_file_with_other_bytes_stops_the_runner(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / "repo"
            for f in ("scripts/frozen_hotsets.py", H.LIST):
                (root / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(REPO / f, root / f)
            digest = LST["delivered"]["s01/A"]["work/hotset_A_orig_2d.csv"]
            code = f"import sys; sys.path.insert(0, {str(root / 'scripts')!r}); import frozen_hotsets as F; print(F.install({t + '/out/hotset_A_orig_2d.csv'!r}))"
            os.makedirs(t + "/out/work")
            code = code.replace("/out/hotset_", "/out/work/hotset_")
            self.assertIn(f"{digest}.csv is missing", frozen_python(code, out=t + "/out").stderr)
            H.F.store_path(digest, root).parent.mkdir(parents=True)
            H.F.store_path(digest, root).write_text("page_number,file_offset\n1,0\n")
            self.assertIn("does not have the sha256 in its name", frozen_python(code, out=t + "/out").stderr)
            shutil.copyfile(H.F.store_path(digest), H.F.store_path(digest, root))
            r = frozen_python(code, out=t + "/out")
            self.assertEqual(r.stdout.strip(), str(len(H.F.store_path(digest).read_text().splitlines()) - 1), r.stderr)
            self.assertGreater(int(r.stdout), 10)
            self.assertEqual(H.sha256(t + "/out/work/hotset_A_orig_2d.csv"), digest)


if __name__ == "__main__":
    unittest.main()
