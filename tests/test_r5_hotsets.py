#!/usr/bin/env python3
"""The R5 batch's frozen hotsets (tools/r5_batch_hotsets.py): the references to the final batch's
store, what check_inputs refuses, and `generate` on a fixture tree with a stand-in for
run_experiment.py. Nothing here regenerates a hotset, drops a cache or runs the harness.

  python3 tests/test_r5_hotsets.py
"""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "tools"), str(REPO / "scripts")]
import final_batch  # noqa: E402
import final_batch_hotsets as H  # noqa: E402
import final_batch_plan as FP  # noqa: E402
import frozen_hotsets as F  # noqa: E402
import r5_batch_hotsets as RH  # noqa: E402
import r5_batch_plan as RP  # noqa: E402

PLAN = [i for i in RP.build() if RH.frozen(i)]
# Stands in for run_experiment.py: writes the six files of its seed and reports them as --regen-hotsets
# does, with the backups and the work files it leaves. STUB_MODE makes it also write somewhere else.
STUB = r'''
import os, shutil, sys
from pathlib import Path
a = sys.argv
seed, mode = a[a.index("--seed") + 1], os.environ.get("STUB_MODE", "")
with open(os.environ["STUB_CALLS"], "a") as f:
    f.write(seed + "\n")
if mode == f"fail{seed}":
    sys.exit(1)
if not os.environ.get("PYTHONDONTWRITEBYTECODE"):      # as python does for the modules run_experiment.py imports
    Path("__pycache__").mkdir(exist_ok=True)
    Path("__pycache__/frozen_hotsets.pyc").write_text(seed)
work = Path(a[a.index("--outdir") + 1]) / "regen_work"
work.mkdir(parents=True, exist_ok=True)
(work / "warmup_ops.csv").write_text("ops\n")
def put(path, text):
    if Path(path).exists() and not Path(path + ".orig.bak").exists():
        shutil.copy2(path, path + ".orig.bak")
    Path(path).write_text(text)
for w in "abc":
    if mode == "skip" and w == "c":
        continue
    put(f"strategies/slru/runs/hotpages_{w}_idx_seed{seed}.csv", f"base {w} {seed}\n")
    sys.stderr.write(f"[regen-A] {w.upper()}_idx orig hotpages_{w}_idx_seed{seed}.csv: resident None -> 5\n")
    put(f"strategies/access/runs/hot2e_{w.upper()}_idx_orig_K10_seed{seed}.csv", f"2e {w} {seed}\n")
    sys.stderr.write(f"[regen-B] {w.upper()}_idx orig hot2e_{w.upper()}_idx_orig_K10_seed{seed}.csv: marked None -> 5\n")
if mode == "rowid":
    Path(f"strategies/slru/runs/hotpages_a_seed{seed}.csv").write_text("overwritten\n")
if mode.startswith("write:"):
    Path(mode[6:]).parent.mkdir(parents=True, exist_ok=True)
    Path(mode[6:]).write_text("written by the regeneration\n")
if mode.startswith("remove:"):
    os.unlink(mode[7:])
if mode.startswith("link:"):
    os.unlink(mode[5:])
    os.symlink("elsewhere", mode[5:])
sys.stderr.write("ENV kernel=test\n")
'''
STUB_ENV = {"STUB_MODE", "STUB_CALLS"}


def blob(text):
    data = f"page_number,file_offset\n{text}\n".encode()
    return hashlib.sha256(data).hexdigest(), data


def rowid_blob(inv, f):
    return blob("2,4096" if f.endswith("_2d.csv") else f"{inv.block} {f}")      # one sha256 for every seed's 2d, as in the final batch


def tree(d, generated=True):
    """A checkout's frozen-hotset files under d: the final batch's list and store for the rowid
    hotsets, and (generated) the R5 list and store for a plan that ran `generate`."""
    d = Path(d)
    for sub in ("config", F.STORE, RH.STORE, "results", *RH.REGEN_DIRS):
        (d / sub).mkdir(parents=True, exist_ok=True)
    final, lst = {}, {"delivered": {}, RH.REFS: {}}
    for inv in PLAN:
        src, rowid = RH.final_of(inv), RH.rowid_paths(inv)
        for f in sorted(RH.expected(inv)):
            digest, data = rowid_blob(inv, f) if f in rowid else blob(f"idx {inv.block} {f}")
            (d / (F.STORE if f in rowid else RH.STORE) / f"{digest}.csv").write_bytes(data)
            lst["delivered"].setdefault(inv.id, {})[f] = digest
            if f in rowid:
                final.setdefault(src, {})[f] = digest
                lst[RH.REFS].setdefault(inv.id, {})[f] = f"{src}/{f}"
    (d / F.LIST).write_text(json.dumps({"delivered": final}))
    (d / RH.LIST).write_text(json.dumps(lst if generated else {"delivered": {}, RH.REFS: {}}))
    if not generated:
        for p in (d / RH.STORE).iterdir():
            p.unlink()
    return lst


def fake_build(d):
    """H.build's result for the plan, from the fixture's bytes, with `compare` called as H.build calls it."""
    def build(plan, data, log=lambda *a: None, compare=None):
        delivered, blobs = {}, {}
        for inv in plan:
            if inv.runner != "run_experiment":
                continue
            rowid = RH.rowid_paths(inv)
            got = {f: (rowid_blob(inv, f) if f in rowid else blob(f"idx {inv.block} {f}")) for f in sorted(RH.expected(inv))}
            for f in got:
                if not f.startswith("work/hotset_") or "_idx_" not in f:
                    continue
                w = Path(f).name.split("_")[1].lower()
                if not (Path(d) / f"strategies/slru/runs/hotpages_{w}_idx_seed{inv.block}.csv").is_file():
                    sys.exit(f"missing hotset input: hotpages_{w}_idx_seed{inv.block}.csv")
            delivered[inv.id] = {f: digest for f, (digest, _) in got.items()}
            blobs.update(dict(got.values()))
            compare(inv, delivered[inv.id], None)
        return delivered, {"strategies/x.csv": "0" * 64}, {}, blobs
    return build


class Resolution(unittest.TestCase):
    def read(self, d, inv, rel):
        with mock.patch.multiple(F, ROOT=Path(d), _ID=inv, _OUT=str(Path(d) / "out"), _delivered={}, _from_final={}), \
                mock.patch.object(F.store_path, "__defaults__", (Path(d), F.STORE)):
            return F.frozen_bytes(Path(d) / "out" / rel)

    def test_a_reference_is_read_from_the_final_store_and_any_other_file_from_the_r5_store(self):
        with tempfile.TemporaryDirectory() as d:
            lst = tree(d)
            inv = PLAN[2]
            for f in sorted(RH.expected(inv)):
                digest = lst["delivered"][inv.id][f]
                store = F.STORE if f in RH.rowid_paths(inv) else RH.STORE
                self.assertEqual(self.read(d, inv.id, f), (Path(d) / store / f"{digest}.csv").read_bytes(), f)
                self.assertEqual(hashlib.sha256(self.read(d, inv.id, f)).hexdigest(), digest)
                self.assertFalse((Path(d) / (RH.STORE if store == F.STORE else F.STORE) / f"{digest}.csv").exists(), f)

    def test_a_reference_whose_final_store_file_changed_or_is_gone_stops_the_runner(self):
        with tempfile.TemporaryDirectory() as d:
            lst = tree(d)
            inv, f = PLAN[0], "work/hotset_B_orig_2f_slru.csv"
            p = Path(d) / F.STORE / f"{lst['delivered'][inv.id][f]}.csv"
            p.write_bytes(p.read_bytes() + b"9,9\n")
            with self.assertRaisesRegex(SystemExit, "does not have the sha256"):
                self.read(d, inv.id, f)
            p.unlink()
            with self.assertRaisesRegex(SystemExit, "is missing"):
                self.read(d, inv.id, f)

    def test_the_final_batch_reads_its_own_store_whatever_its_list_says_of_references(self):
        with tempfile.TemporaryDirectory() as d:
            tree(d)
            f = "work/hotset_A_orig_2f_slru.csv"
            final = json.loads((Path(d) / F.LIST).read_text())
            before = self.read(d, "s01/A", f)
            final[F.FROM_FINAL] = {"s01/A": {f: "x"}}
            (Path(d) / F.LIST).write_text(json.dumps(final))
            self.assertEqual(self.read(d, "s01/A", f), before)
            self.assertEqual(F.batch_files("s01/A"), (F.LIST, F.STORE))

    def test_the_entry_script_drops_the_final_list_and_the_referenced_store_files_for_r5_only(self):
        saved = final_batch.P, final_batch.H, final_batch.DIR_PREFIX
        try:
            with tempfile.TemporaryDirectory() as d:
                lst = tree(d)
                d = Path(d)
                self.assertEqual(final_batch.hotset_files(d), [d / F.LIST, *sorted((d / F.STORE).glob("*"))])
                final_batch.select_plan("r5")
                refs = {d / F.STORE / f"{lst['delivered'][i][f]}.csv" for i, m in lst[RH.REFS].items() for f in m}
                self.assertEqual(set(final_batch.hotset_files(d)), {d / RH.LIST, *(d / RH.STORE).glob("*"), d / F.LIST, *refs})
        finally:
            final_batch.P, final_batch.H, final_batch.DIR_PREFIX = saved


class CheckInputs(unittest.TestCase):
    def refused(self, why, change):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            lst = tree(d)
            self.assertEqual(RH.check_inputs(RP.build(), d), lst)
            change(d, lst)
            (d / RH.LIST).write_text(json.dumps(lst))
            with self.assertRaisesRegex(RH.HotsetError, why):
                RH.check_inputs(RP.build(), d)

    def test_a_reference_whose_sha256_is_not_the_final_lists(self):
        def change(d, lst):
            final = json.loads((d / F.LIST).read_text())
            final["delivered"]["s04/A"]["work/hotset_C_orig_2e_K10.csv"] = "0" * 64
            (d / F.LIST).write_text(json.dumps(final))
        self.refused(r"r5/s04/main/work/hotset_C_orig_2e_K10.csv has sha256 \w+, and config/final_batch_hotsets.json gives s04/A/\S+ 0{64}", change)

    def test_a_reference_whose_final_store_file_is_missing_or_changed(self):
        f = "work/hotset_A_orig_2f_slru.csv"
        self.refused(r"hotsets/final_batch/\w+.csv is missing", lambda d, lst: (d / F.STORE / f"{lst['delivered']['r5/s01/main'][f]}.csv").unlink())
        self.refused(r"hotsets/final_batch/\w+.csv has sha256", lambda d, lst: (d / F.STORE / f"{lst['delivered']['r5/s01/main'][f]}.csv").write_bytes(b"x"))

    def test_a_reference_on_an_index_path_hotset(self):
        f = "work/hotset_A_idx_orig_2d.csv"
        self.refused(f"r5/s03/main/{f} is not a rowid control's hotset", lambda d, lst: lst[RH.REFS]["r5/s03/main"].update({f: f"s03/A/{f}"}))

    def test_a_reference_to_another_seed_another_path_or_no_run_experiment_invocation(self):
        f = "work/hotset_A_orig_2d.csv"        # the same sha256 in every seed, so only the name can tell the seed
        for ref in (f"s01/A/{f}", "s02/A/work/hotset_B_orig_2d.csv", f"s02/r3/{f}", f"s99/A/{f}", "s02/A"):
            self.refused(f"r5/s02/main/{f} names {ref}, which is not that hotset", lambda d, lst, ref=ref: lst[RH.REFS]["r5/s02/main"].update({f: ref}))

    def test_a_rowid_hotset_without_a_reference_even_with_its_bytes_in_the_r5_store(self):
        f = "work/refhotset_orig.csv"

        def change(d, lst):
            del lst[RH.REFS]["r5/s05/main"][f]
            digest = lst["delivered"]["r5/s05/main"][f]
            (d / RH.STORE / f"{digest}.csv").write_bytes((d / F.STORE / f"{digest}.csv").read_bytes())
        self.refused(f"r5/s05/main/{f} is a rowid control's hotset and from_final_batch does not name it", change)

    def test_a_stray_file_in_the_r5_store_and_a_reference_of_no_invocation(self):
        self.refused("hotsets/r5_batch/other.csv is not a file", lambda d, lst: (d / RH.STORE / "other.csv").write_bytes(b"x"))
        self.refused("from_final_batch names r5/s11/main", lambda d, lst: lst[RH.REFS].update({"r5/s11/main": {}}))

    def test_an_index_path_hotset_whose_r5_store_file_changed_or_is_in_the_final_store_only(self):
        f = "work/hotset_C_idx_orig_2e_K10.csv"
        self.refused(r"hotsets/r5_batch/\w+.csv has sha256", lambda d, lst: (d / RH.STORE / f"{lst['delivered']['r5/s09/main'][f]}.csv").write_bytes(b"x"))
        self.refused(r"hotsets/r5_batch/\w+.csv is missing",
                     lambda d, lst: (d / RH.STORE / f"{lst['delivered']['r5/s09/main'][f]}.csv").rename(d / F.STORE / f"{lst['delivered']['r5/s09/main'][f]}.csv"))

    def test_a_final_store_file_copied_into_the_r5_store_is_a_stray(self):
        def change(d, lst):
            digest = lst["delivered"]["r5/s01/main"]["work/hotset_A_orig_2f_slru.csv"]
            (d / RH.STORE / f"{digest}.csv").write_bytes((d / F.STORE / f"{digest}.csv").read_bytes())
        self.refused("is not a file config/r5_batch_hotsets.json names", change)


class Generate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name) / "repo"
        self.want = tree(self.d, generated=False)
        (self.d / "run_experiment.py").write_text(STUB)
        for t in RH.REGEN_TOOLS:
            (self.d / t).parent.mkdir(parents=True, exist_ok=True)
            (self.d / t).write_text(t)
        for s in RP.SEEDS:
            (self.d / f"strategies/slru/runs/hotpages_a_seed{s}.csv").write_text("rowid\n")
        self.lock = os.open(os.devnull, os.O_RDONLY)       # regen passes fd 9 on, as under bench_lock.sh
        self.saved9 = None
        try:
            self.saved9 = os.dup(9)
        except OSError:
            pass
        os.dup2(self.lock, 9)
        patches = [mock.patch.object(RH, "refusals", lambda root: []), mock.patch.object(RH, "git", lambda *a, root=None: "abcdef012345\n"),
                   mock.patch.object(H, "check_inputs", lambda plan, root: None), mock.patch.object(H, "build", fake_build(self.d))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(lambda: (os.dup2(self.saved9, 9), os.close(self.saved9)) if self.saved9 is not None else os.close(9))
        self.addCleanup(os.close, self.lock)

    def run_it(self, mode="", **kw):
        out = []
        with mock.patch.dict(os.environ, {"STUB_MODE": mode, "STUB_CALLS": str(self.d.parent / "calls")}):
            RH.generate(self.d, root=self.d, log=out.append, **kw)
        return out

    def state(self):
        return {p.relative_to(self.d).as_posix(): p.read_bytes() for p in sorted(self.d.rglob("*")) if p.is_file()}

    def calls(self):
        return (self.d.parent / "calls").read_text().split() if (self.d.parent / "calls").exists() else []

    def test_it_writes_the_index_path_hotsets_and_references_the_rowid_ones(self):
        self.run_it()
        lst = RH.check_inputs(RP.build(), self.d)
        self.assertEqual((lst["delivered"], lst[RH.REFS]), (self.want["delivered"], self.want[RH.REFS]))
        self.assertEqual(self.calls(), [str(s) for s in RP.SEEDS])
        own = {d for i, files in lst["delivered"].items() for f, d in files.items() if f not in lst[RH.REFS][i]}
        self.assertEqual({p.stem for p in (self.d / RH.STORE).iterdir()}, own)
        self.assertEqual(len(own), 90)
        run, = RH.own_runs(self.d)
        self.assertEqual(lst["regen"], {str(s): f"results/{run.name}/seed{s:02d}.json" for s in RP.SEEDS})
        rec = json.loads((run / "seed03.json").read_text())
        self.assertEqual((rec["env"], rec["argv"][2:13]), ("ENV kernel=test", ["run", "--seed", "3", "--regen-hotsets", "--workload", "A_idx,B_idx,C_idx",
                                                                               "--db", "orig", "--regen-k", "10", "--no-freeze"]))
        self.assertIn("--yes", rec["argv"])
        self.assertIn("[regen-A] A_idx", (run / "seed03.stderr").read_text())

    def test_a_rerun_after_success_changes_nothing_and_says_so(self):
        self.run_it()
        before = self.state()
        out = self.run_it()
        self.assertEqual(self.state(), before)
        self.assertEqual(len(self.calls()), 10)
        self.assertIn("already generated, nothing changed", out[-1])

    def test_a_rerun_after_a_stop_regenerates_only_the_seeds_left_in_a_new_directory(self):
        with self.assertRaisesRegex(RH.HotsetError, "seed 4: --regen-hotsets did not regenerate"):
            self.run_it("fail4")
        self.assertEqual(json.loads((self.d / RH.LIST).read_text())["delivered"], {})
        self.assertEqual(list((self.d / RH.STORE).iterdir()), [])
        first = self.state()
        self.run_it()
        self.assertEqual(self.calls(), ["1", "2", "3", "4", "4", "5", "6", "7", "8", "9", "10"])
        self.assertEqual(len(RH.own_runs(self.d)), 2)
        self.assertEqual({f: b for f, b in self.state().items() if f in first and not f.startswith((RH.LIST, "results/"))},
                         {f: b for f, b in first.items() if not f.startswith((RH.LIST, "results/"))})
        self.assertEqual({f: b for f, b in self.state().items() if f in first and f.startswith("results/")}, {f: b for f, b in first.items() if f.startswith("results/")})
        self.assertEqual(RH.check_inputs(RP.build(), self.d)["delivered"], self.want["delivered"])

    def test_a_rowid_hotset_that_is_not_the_final_batchs_stops_it_before_any_regeneration_with_nothing_written(self):
        final = json.loads((self.d / F.LIST).read_text())
        final["delivered"]["s07/A"]["work/hotset_B_orig_2f_slru.csv"] = "1" * 64
        (self.d / F.LIST).write_text(json.dumps(final))
        before = self.state()
        with self.assertRaisesRegex(RH.HotsetError, "r5/s07/main: work/hotset_B_orig_2f_slru.csv built today has sha256 .* the final batch froze s07/A/"):
            self.run_it()
        self.assertEqual(self.calls(), [], "a seed was regenerated before the rowid hotsets were compared")
        self.assertEqual(self.state(), before)
        self.assertEqual(list((self.d / "results").iterdir()), [])

    def test_it_refuses_without_the_bench_lock_before_any_regeneration(self):
        self.assertIn("does not hold the bench lock", REAL_REFUSALS(REPO)[0])
        with mock.patch.object(RH, "refusals", lambda root: ["this process does not hold the bench lock"]):
            before = self.state()
            with self.assertRaisesRegex(RH.HotsetError, "does not hold the bench lock"):
                self.run_it()
        self.assertEqual((self.state(), self.calls()), (before, []))

    def test_it_refuses_when_the_final_batchs_own_check_fails(self):
        def fails(plan, root):
            raise RH.HotsetError("hotsets/final_batch/x.csv is missing")
        with mock.patch.object(H, "check_inputs", fails):
            with self.assertRaisesRegex(RH.HotsetError, "the final batch's frozen hotsets fail their own check: hotsets/final_batch/x.csv"):
                self.run_it()
        self.assertEqual(self.calls(), [])

    def test_a_regeneration_that_touches_a_rowid_input_or_leaves_a_file_out_is_an_error_with_no_record(self):
        for mode, why in (("rowid", "changed files that are not this seed's index-path inputs: strategies/slru/runs/hotpages_a_seed1.csv"),
                          ("skip", "did not regenerate all of 6 files")):
            with self.assertRaisesRegex(RH.HotsetError, why):
                self.run_it(mode)
            self.assertEqual(RH.regenerated(self.d), {})
            self.assertEqual(json.loads((self.d / RH.LIST).read_text())["delivered"], {})

    def test_it_will_not_regenerate_under_a_list_that_already_freezes_hotsets(self):
        self.run_it()
        (self.d / "strategies/slru/runs/hotpages_b_idx_seed6.csv").write_text("another residency\n")
        before = self.state()
        with self.assertRaisesRegex(RH.HotsetError, r"already freezes hotsets and seed\(s\) 6 have no regeneration record"):
            self.run_it()
        self.assertEqual((self.state(), len(self.calls())), (before, 10))

    def test_dry_run_regenerates_and_writes_nothing(self):
        before = self.state()
        out = self.run_it(dry_run=True)
        self.assertEqual((self.state(), self.calls()), (before, []))
        self.assertIn("index-path inputs missing: 60 of 60", "\n".join(out))
        self.assertIn("would reference 100 files", out[-1])
        line, = (o for o in out if o.startswith("seeds to regenerate"))
        self.assertEqual(line, "seeds to regenerate: 1, 2, 3, 4, 5, 6, 7, 8, 9, 10 (10 run_experiment.py --regen-hotsets processes, one per seed; "
                               "each makes 3 machine-wide drop-caches and 3 cold harness runs, one of each per workload: "
                               "30 drop-caches and 30 cold harness runs in all)")

    def test_dry_run_counts_only_the_seeds_left(self):
        with self.assertRaises(RH.HotsetError):
            self.run_it("fail9")
        line, = (o for o in self.run_it(dry_run=True) if o.startswith("seeds to regenerate"))
        self.assertIn("seeds to regenerate: 9, 10 (2 run_experiment.py --regen-hotsets processes", line)
        self.assertIn("6 drop-caches and 6 cold harness runs in all", line)


REAL_REFUSALS = RH.refusals


class CommandLine(unittest.TestCase):
    def main(self, *argv):
        """(exit code or None, what was called, stderr) of the command line, with nothing behind it run."""
        called, err = [], io.StringIO()
        with mock.patch.object(RH, "generate", lambda data, dry_run=False: called.append(("generate", data, dry_run))), \
                mock.patch.object(RH, "check_inputs", lambda plan: called.append(("check",))), \
                mock.patch.object(H, "data_root", lambda: Path("/the/main/checkout")), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            try:
                RH.main(list(argv))
            except SystemExit as e:
                return e.code, called, err.getvalue()
        return None, called, err.getvalue()

    def test_data_root_without_a_value_is_a_usage_error_of_the_real_command(self):
        r = subprocess.run([sys.executable, str(REPO / "tools/r5_batch_hotsets.py"), "generate", "--dry-run", "--data-root"], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (2, ""), r.stderr[-300:])
        self.assertIn("--data-root: expected one argument", r.stderr)

    def test_what_is_not_a_command_runs_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            for argv in (["generate", "--dry-run", "--data-root"], ["generate", "--data-root"], ["generate", "--data-root", ""],
                         ["generate", "--data-root", f"{d}/missing"], ["generate", "--data-root", d, "--data-root"], ["generate", "--dry"],
                         ["generate", "--data", d], ["generate", "extra"], ["check", "--dry-run"], ["check", "extra"], ["--dry-run"], ["regen"], []):
                with self.subTest(argv=argv):
                    code, called, err = self.main(*argv)
                    self.assertEqual((code, called), (2, []), err)

    def test_commands(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.main("check")[:2], (None, [("check",)]))
            self.assertEqual(self.main("generate")[:2], (None, [("generate", Path("/the/main/checkout"), False)]))
            self.assertEqual(self.main("generate", "--dry-run")[:2], (None, [("generate", Path("/the/main/checkout"), True)]))
            self.assertEqual(self.main("generate", "--data-root", d)[:2], (None, [("generate", Path(d), False)]))
            self.assertEqual(self.main("--data-root", d, "generate", "--dry-run")[0], 2)

    def test_a_refusal_is_one_line_and_a_failure_exit(self):
        def refuse(data, dry_run=False):
            raise RH.HotsetError("no bench lock")
        with mock.patch.object(RH, "generate", refuse), self.assertRaisesRegex(SystemExit, "^r5_batch_hotsets: no bench lock$"):
            RH.main(["generate"])


class RegenScope(unittest.TestCase):
    """regen() on a git checkout with a tracked, an untracked and an ignored file: the run may
    change its seed's six files, their backups and its own log files, and nothing else."""
    TRACKED, UNTRACKED, IGNORED = "config/final_batch_hotsets.json", "notes/untracked.txt", "pipeline/test.db"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d, self.calls = Path(tmp.name) / "repo", Path(tmp.name) / "calls"
        for f in (self.TRACKED, ".gitignore", "hotsets/final_batch/aa.csv", self.UNTRACKED, self.IGNORED, "run_experiment.py",
                  "strategies/slru/runs/hotpages_a_seed1.csv", "strategies/access/runs/hot2e_A_orig_K10_seed1.csv"):
            (self.d / f).parent.mkdir(parents=True, exist_ok=True)
            (self.d / f).write_text({".gitignore": "*.db\n*.pyc\nresults/\nstrategies/*/runs/*_idx_*\n", "run_experiment.py": STUB}.get(f, f"{f} as committed\n"))
        os.symlink("hotpages_a_seed1.csv", self.d / "strategies/slru/runs/link.csv")
        git = ["git", "-C", str(self.d), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        for c in (["init", "-q"], ["add", "-A"], ["reset", "-q", "--", self.UNTRACKED], ["commit", "-qm", "fixture"]):
            subprocess.run([*git, *c], check=True, env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        status = subprocess.run([*git, "status", "--porcelain", "--ignored", "-uall"], capture_output=True, text=True, check=True).stdout.split("\n")
        self.assertEqual(sorted(filter(None, status)), [f"!! {self.IGNORED}", f"?? {self.UNTRACKED}"])
        self.out = self.d / "results/run"
        self.out.mkdir(parents=True)
        lock = os.open(os.devnull, os.O_RDONLY)       # regen passes fd 9 on, as under bench_lock.sh
        try:
            saved = os.dup(9)
            self.addCleanup(lambda: (os.dup2(saved, 9), os.close(saved)))
        except OSError:
            self.addCleanup(os.close, 9)
        os.dup2(lock, 9)
        os.close(lock)

    def regen(self, mode="", seed=1):
        with mock.patch.dict(os.environ, {"STUB_MODE": mode, "STUB_CALLS": str(self.calls)}):
            RH.regen(seed, self.out, self.d)

    def test_a_run_that_changes_only_its_own_files_gets_a_record(self):
        self.regen()
        rec = json.loads((self.out / "seed01.json").read_text())
        self.assertEqual(sorted(rec["files"]), sorted(RH.regen_files(1)))
        self.assertTrue((self.out / "seed01/regen_work/warmup_ops.csv").is_file())
        self.regen()                                    # a second run backs its six files up, as _backup_once does
        self.assertTrue((self.d / "strategies/slru/runs/hotpages_a_idx_seed1.csv.orig.bak").is_file())

    def test_a_change_anywhere_else_is_an_error_and_leaves_no_record(self):
        other_seed = "strategies/slru/runs/hotpages_a_idx_seed2.csv"
        (self.d / other_seed).write_text("seed 2, already regenerated\n")
        (self.out / "seed02.json").write_text("{}")
        for what, mode, path in (("a tracked file's content", f"write:{self.TRACKED}", self.TRACKED),
                                 ("a new file beside tracked ones", "write:hotsets/final_batch/bb.csv", "hotsets/final_batch/bb.csv"),
                                 ("a tracked file removed", "remove:hotsets/final_batch/aa.csv", "hotsets/final_batch/aa.csv"),
                                 ("an untracked file's content", f"write:{self.UNTRACKED}", self.UNTRACKED),
                                 ("an ignored file's content", f"write:{self.IGNORED}", self.IGNORED),
                                 ("a new ignored file", "write:pipeline/other.db", "pipeline/other.db"),
                                 ("a rowid input", "write:strategies/slru/runs/hotpages_a_seed1.csv", "strategies/slru/runs/hotpages_a_seed1.csv"),
                                 ("a link's target", "link:strategies/slru/runs/link.csv", "strategies/slru/runs/link.csv"),
                                 ("another seed's index-path input", f"write:{other_seed}", other_seed),
                                 ("another seed's backup", f"write:{other_seed}.orig.bak", f"{other_seed}.orig.bak"),
                                 ("another seed's record", "write:results/run/seed02.json", "results/run/seed02.json"),
                                 ("another run's directory", "write:results/earlier/seed01.json", "results/earlier/seed01.json")):
            with self.subTest(what):
                with self.assertRaisesRegex(RH.HotsetError, f"seed 1: --regen-hotsets changed files that are not this seed's .*{path}"):
                    self.regen(mode)
                self.assertFalse((self.out / "seed01.json").exists())

    def test_the_run_is_told_not_to_write_bytecode_into_the_worktree(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
            self.regen()
        self.assertFalse((self.d / "__pycache__").exists())
        self.assertTrue((self.out / "seed01.json").is_file())


class Final(unittest.TestCase):
    def test_the_final_batchs_build_compares_with_unified_v7_unless_told_otherwise(self):
        self.assertIsNone(H.build.__defaults__[-1])
        self.assertNotIn(F.FROM_FINAL, json.loads((REPO / F.LIST).read_text()))

    def test_the_committed_final_list_passes_and_the_r5_rowid_paths_are_in_family_a(self):
        final = json.loads((REPO / F.LIST).read_text())["delivered"]
        ids = {i.id: i for i in FP.build()}
        for inv in PLAN:
            src = RH.final_of(inv)
            self.assertEqual((ids[src].runner, ids[src].block), ("run_experiment", inv.block))
            self.assertLessEqual(RH.rowid_paths(inv), set(final[src]))
            self.assertEqual(len(RH.rowid_paths(inv)), 10)


if __name__ == "__main__":
    unittest.main()
