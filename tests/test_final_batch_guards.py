"""scripts/final_batch.py against accidents of the shell and the worktree it is started in: a
file changed and changed back while a block runs, the caller's GIT_*, interpreter and loader
variables and PATH, an untracked file, an attempt directory touched after its block ended, a
finalize that stopped half way, another quiet check on a resume, a database given a second name,
the page cache after the databases are hashed, and a worktree without its submodule.

Scratch repository, stub runners and a private lock, as tests/test_final_batch_entry.py.

Run: python3 -m unittest tests.test_final_batch_guards
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "scripts"), str(REPO / "tools")]
import final_batch  # noqa: E402
import final_batch_env as E  # noqa: E402
import final_batch_plan as P  # noqa: E402
from tests.test_final_batch_entry import GIT, EntryCase  # noqa: E402

RUNNER, HARNESS = "scripts/run_r3.py", P.HARNESS_BINARIES[0]
TA, GB = P.DATABASES["ta"], P.DATABASES["1gb"]
MOVED = "files were written or replaced during the block, whatever their bytes are now"


def block_json(s, seed, attempt=1):
    return s.batch / "blocks" / f"seed{seed:02d}" / f"attempt-{attempt}" / "block.json"


class ChangedAndChangedBack(EntryCase):
    """The content checks at a block's two ends see the same bytes; a runner started in between."""

    def test_a_tracked_file_rewritten_inside_a_block_voids_it(self):
        s = self.s
        r = s.run(control={"seed02/attempt-1/aging": f"rewrite:{RUNNER}"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        rec = s.state(2)
        self.assertEqual((s.state(1)["state"], rec["state"]), ("done", "void"))
        self.assertEqual(rec["void_reason"], f"end: {MOVED}: {RUNNER}")
        self.assertEqual((rec["end"]["changed_tracked"], s.git("status", "--porcelain")), ([], ""), "the bytes are the commit's again")
        self.assertNotEqual(rec["start"]["code_stat"], rec["end"]["code_stat"])
        self.assertFalse(s.attempts(3), "no block starts after a void one")
        self.ok(s.run())
        self.assertEqual(s.state(2, 2)["state"], "done")

    def test_a_binary_rebuilt_to_the_same_bytes_inside_a_block_voids_it(self):
        s = self.s
        r = s.run(control={"seed01/attempt-1/aging": f"rewrite:{HARNESS}"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        rec = s.state(1)
        self.assertEqual(rec["void_reason"], f"end: {MOVED}: {HARNESS}")
        self.assertEqual(rec["end"]["binaries"], rec["start"]["binaries"], "the sha256 is batch.json's again")

    def test_finalize_refuses_a_done_block_whose_files_moved(self):
        s = self.s
        self.ok(s.run())
        rec = json.loads(block_json(s, 6).read_text())
        rec["end"]["code_stat"]["sha256"] = "0" * 64
        block_json(s, 6).write_text(json.dumps(rec))
        r = s.run(cmd="finalize")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("seed06 attempt-1 is marked done but files were written or replaced during the block", r.stderr)

    def test_the_stat_of_every_tracked_file_and_binary_is_taken(self):
        stats = final_batch.code_stat(self.s.wt)
        tracked = self.s.git("ls-files").splitlines()
        self.assertEqual(sorted(stats), sorted({*tracked, *P.HARNESS_BINARIES}))
        st = os.stat(self.s.wt / RUNNER)
        self.assertEqual(stats[RUNNER], [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns])


class GitEnvironment(EntryCase):
    """The caller's GIT_* variables and git settings must not decide what the tracked-file check sees."""

    def edit(self):
        with open(self.s.wt / RUNNER, "a") as f:
            f.write("# edited after the commit\n")

    def other_worktree(self):
        wt2 = Path(self.s.tmp.name) / "wt2"
        self.s.git("worktree", "add", "-q", "--detach", str(wt2), self.s.commit, cwd=self.s.origin)
        return {"GIT_DIR": str(self.s.origin / ".git/worktrees/wt2"), "GIT_WORK_TREE": str(wt2)}

    def test_run_refuses_a_callers_git_variables(self):
        s = self.s
        s.env.update(self.other_worktree())
        self.edit()
        r = s.run()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("final_batch.py: unset GIT_DIR, GIT_WORK_TREE: a runner would inherit them", r.stderr)
        self.assertFalse(s.batch.exists(), "nothing ran")
        for var in ("GIT_INDEX_FILE", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_GLOBAL", "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE"):
            self.assertEqual(E.refused({var: "x"}), [var])

    def test_the_entry_scripts_own_git_calls_do_not_read_them(self):
        s = self.s
        self.edit()
        old = dict(os.environ)
        os.environ.update(self.other_worktree())
        try:
            seen = final_batch.changed_tracked(s.wt)
            head = final_batch.git("rev-parse", "--show-toplevel", root=s.wt)
        finally:
            os.environ.clear()
            os.environ.update(old)
        self.assertEqual(seen, [f" M {RUNNER}"])
        self.assertEqual(head, str(s.wt.resolve()))

    def test_a_file_system_monitor_that_reports_no_change_is_not_asked(self):
        s = self.s
        hook = Path(s.tmp.name) / "fsmonitor-hook"
        hook.write_text("#!/bin/sh\nprintf 'tok\\0'\n")          # protocol version 2: a token and no changed path
        hook.chmod(0o755)
        s.git("config", "core.fsmonitor", str(hook), cwd=s.origin)
        s.git("config", "core.fsmonitorHookVersion", "2", cwd=s.origin)
        s.git("status")
        s.git("status")
        self.edit()
        self.assertEqual(s.git("status", "--porcelain", "--untracked-files=no"), "", "git status with the monitor sees no change")
        r = s.run()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("tracked files have uncommitted changes", r.stderr)
        self.assertFalse(s.batch.exists(), "nothing ran")

    def test_a_git_variable_that_names_no_repository_or_setting_is_not_refused(self):
        s = self.s
        s.env.update(GIT_EDITOR="true", GIT_PAGER="cat", GIT_ASKPASS="/bin/true", GIT_TERMINAL_PROMPT="0")
        self.ok(s.run("--max-blocks", "1"))


class InterpreterVariables(EntryCase):
    def test_a_module_path_of_the_caller_stops_the_batch(self):
        s = self.s
        site, marker = Path(s.tmp.name) / "pp", Path(s.tmp.name) / "sitecustomize-ran"
        site.mkdir()
        (site / "sitecustomize.py").write_text(f"open({str(marker)!r}, 'a').write('x')\n")
        s.env["PYTHONPATH"] = str(site)
        r = s.run()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"final_batch.py: unset PYTHONPATH: a runner would inherit it. PYTHONPATH: {E.RUNTIME['PYTHONPATH'][1]}", r.stderr)
        self.assertFalse(s.batch.exists(), "no runner started")
        self.assertEqual(marker.read_text(), "x", "only the entry script's own interpreter loaded it")

    def test_a_loader_or_shell_variable_stops_the_batch(self):
        s = self.s
        s.env.update(LD_LIBRARY_PATH="/nonexistent/lib", BASH_ENV="/nonexistent/rc", PYTHONHASHSEED="0")
        r = s.run()
        self.assertIn("unset BASH_ENV, LD_LIBRARY_PATH, PYTHONHASHSEED: a runner would inherit them", r.stderr)
        self.assertFalse(s.batch.exists())


def shim(directory):
    """A python3 that is another file and starts this interpreter."""
    directory.mkdir(exist_ok=True)
    (directory / "python3").write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')
    (directory / "python3").chmod(0o755)
    return directory / "python3"


class Interpreters(EntryCase):
    """The runners start as `python3 ...` and by `#!/usr/bin/env ...`: the caller's PATH picks them."""

    def setUp(self):
        super().setUp()
        self.bin = Path(self.s.tmp.name) / "otherbin"
        self.bin.mkdir()
        self.s.env["PATH"] = f"{self.bin}:{self.s.env['PATH']}"       # first on PATH, empty

    def test_batch_json_records_every_interpreter_the_plan_starts_by_name(self):
        s = self.s
        self.ok(s.run("--max-blocks", "1"))
        meta = json.loads((s.batch / "batch.json").read_text())
        self.assertEqual(sorted(meta["interpreters"]), ["bash", "python3", "sh"])
        for name, rec in meta["interpreters"].items():
            path = subprocess.run(["which", name], env=s.env, capture_output=True, text=True).stdout.strip()
            self.assertEqual((rec["path"], rec["realpath"], rec["sha256"]),
                             (path, os.path.realpath(path), hashlib.sha256(Path(path).read_bytes()).hexdigest()), name)
        self.assertRegex(meta["interpreters"]["python3"]["version"], r"^Python 3\.\d+")
        self.assertEqual(meta["PATH"], s.env["PATH"])
        st = os.stat(meta["interpreters"]["python3"]["realpath"])
        self.assertEqual(s.state(1)["end"]["interpreters"]["python3"],
                         [meta["interpreters"]["python3"]["path"], meta["interpreters"]["python3"]["realpath"], st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns])

    def test_the_plans_own_scripts_are_read_for_the_program_they_start(self):
        plan = P.build()
        self.assertEqual(final_batch.interpreter_names(plan, REPO), ["/bin/bash", "bash", "python3", "sh"], "run_r1.sh and the head-to-head scripts say #!/bin/bash")
        with tempfile.TemporaryDirectory() as t:
            for inv in plan:
                if inv.argv[0] != "python3":
                    (Path(t) / inv.argv[0]).parent.mkdir(parents=True, exist_ok=True)
                    (Path(t) / inv.argv[0]).write_text("#!/usr/bin/env -S zsh -e\n" if inv.runner == "run_r1" else "#!/opt/x/ksh\n")
            self.assertEqual(final_batch.interpreter_names(plan, Path(t)), ["/opt/x/ksh", "bash", "python3", "sh", "zsh"])

    def test_another_python3_on_the_path_of_a_resume_is_recorded_and_the_batch_goes_on(self):
        """Until the PI decision of 2026-12-22 a resume refused it. A security upgrade replaces an
        interpreter during a batch of several days, and the batch could then neither resume nor
        finalize; now the change is on record and in finalize's report."""
        s = self.s
        self.ok(s.run("--max-blocks", "1"))
        first = json.loads((s.batch / "batch.json").read_text())["interpreters"]["python3"]
        other = shim(self.bin)
        r = self.ok(s.run("--max-blocks", "1"))
        self.assertIn("interpreters changed since the last run", r.stdout)
        self.assertIn("interpreters as the last run", self.ok(s.run()).stdout)
        one, two, three = (json.loads((s.batch / f"runs/run-{n}.json").read_text()) for n in (1, 2, 3))
        self.assertEqual((one["interpreter_changes"], sorted(two["interpreter_changes"]), three["interpreter_changes"]), ({}, ["python3"], {}))
        change = two["interpreter_changes"]["python3"]
        self.assertEqual(change["old"], first)
        self.assertEqual((change["new"]["path"], change["new"]["realpath"], change["new"]["sha256"]),
                         (str(other), str(other), hashlib.sha256(other.read_bytes()).hexdigest()))
        self.assertRegex(change["new"]["version"], r"^Python 3\.\d+")
        self.assertEqual([s.state(n)["run"] for n in (1, 2, 3, 10)], [1, 2, 3, 3])
        self.assertEqual(s.state(2)["start"]["interpreters"]["python3"][:2], [str(other), str(other)], "the blocks of the second run are compared with its interpreter")
        self.assertEqual(json.loads((s.batch / "batch.json").read_text())["interpreters"]["python3"], first, "batch.json is written once")
        fin = self.ok(s.run(cmd="finalize"))
        self.assertIn(f"final_batch: interpreters: 1 change(s) during the batch, 3 run(s); {s.batch}/interpreters.json", fin.stderr)
        report = json.loads((s.batch / "interpreters.json").read_text())
        self.assertEqual(report["changes"], [{"run": 2, "first_seen_utc": two["utc"], "changed": two["interpreter_changes"]}])
        self.assertEqual([(r["run"], r["interpreters"]["python3"]["path"], r["blocks"]) for r in report["runs"]],
                         [(1, first["path"], ["seed01 attempt-1 done"]), (2, str(other), ["seed02 attempt-1 done"]),
                          (3, str(other), [f"seed{n:02d} attempt-1 done" for n in range(3, 11)])])
        self.assertEqual((report["first"], report["since_last_run"]), (json.loads((s.batch / "batch.json").read_text())["interpreters"], {}))

    def test_a_batch_without_a_change_reports_none(self):
        s = self.s
        self.ok(s.run())
        fin = self.ok(s.run(cmd="finalize"))
        self.assertIn("final_batch: interpreters: 0 change(s) during the batch, 1 run(s)", fin.stderr)
        self.assertEqual(json.loads((s.batch / "interpreters.json").read_text())["changes"], [])

    def test_another_python3_that_appears_inside_a_block_voids_it_and_the_resume_goes_on(self):
        s = self.s
        r = s.run(control={"seed01/attempt-1/aging": f"shim:{self.bin}"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn(f"end: python3 changed: (path, file, dev, ino, size, mtime_ns) ['{self.bin / 'python3'}'", s.state(1)["void_reason"])
        self.ok(s.run("--max-blocks", "1"))
        self.assertEqual([(s.state(1, n)["state"], s.state(1, n)["run"]) for n in (1, 2)], [("void", 1), ("done", 2)])
        self.assertEqual(sorted(json.loads((s.batch / "runs/run-2.json").read_text())["interpreter_changes"]), ["python3"])

    def test_finalize_reports_an_interpreter_that_is_no_longer_the_file_the_last_run_hashed(self):
        """It refused until the PI decision of 2026-12-22; finalize starts no runner, so the report is enough."""
        s = self.s
        other = shim(self.bin)
        self.ok(s.run())
        before = hashlib.sha256(other.read_bytes()).hexdigest()
        other.write_text(other.read_text() + "# another build\n")
        self.ok(s.run(cmd="finalize"))
        self.assertEqual(json.loads((s.batch / "interpreters.json").read_text())["since_last_run"],
                         {"python3": {"realpath": str(other), "sha256": before, "sha256_now": hashlib.sha256(other.read_bytes()).hexdigest()}})


class UntrackedFiles(EntryCase):
    """Python loads json.py from a runner's directory before the standard library's."""

    def test_run_refuses_an_untracked_file_git_does_not_ignore(self):
        s = self.s
        (s.wt / "json.py").write_text("raise SystemExit('the worktree copy was loaded')\n")
        (s.wt / "scripts/notes.txt").write_text("x\n")
        r = s.run()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"final_batch.py: {final_batch.UNTRACKED}: json.py, scripts/notes.txt. Commit, remove or ignore them", r.stderr)
        self.assertFalse(s.batch.exists(), "nothing ran")
        (s.wt / "json.py").unlink()
        (s.wt / "scripts/notes.txt").unlink()
        self.ok(s.run("--max-blocks", "1"))

    def test_an_untracked_file_that_appears_inside_a_block_voids_it(self):
        s = self.s
        r = s.run(control={"seed02/attempt-1/aging": "drop:scripts/stray_module.py"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(s.state(2)["void_reason"], f"end: {final_batch.UNTRACKED}: scripts/stray_module.py")
        self.assertEqual(s.state(2)["end"]["changed_tracked"], [], "no tracked file changed")
        self.assertIn(f"{final_batch.UNTRACKED}: scripts/stray_module.py", s.run().stderr)
        self.assertEqual(s.attempts(2), ["attempt-1"])

    def test_the_batch_directory_is_the_batchs_own_where_git_does_not_ignore_it(self):
        s = self.s
        s.recommit({".gitignore": b"pipeline/engine/\n__pycache__/\n*.db\n"})          # results/final-*/ is not ignored, as in the repository
        self.ok(s.run("--max-blocks", "2"))
        self.assertEqual(s.state(2)["state"], "done")
        self.assertIn(f"?? {s.batch.relative_to(s.wt).as_posix()}/", s.git("status", "--porcelain"))
        self.assertEqual(s.state(2)["end"]["untracked"], [])
        other = s.wt / "results/final-second"
        r = s.run("--batch-dir", str(other))
        self.assertIn(f"{final_batch.UNTRACKED}: {s.batch.relative_to(s.wt).as_posix()}/", r.stderr, "another batch's files are not this batch's")


class Sealed(EntryCase):
    """finalize takes what the blocks produced: nothing added, removed or changed after a block ended."""

    def setUp(self):
        super().setUp()
        self.ok(self.s.run())
        self.a = self.s.batch / "blocks/seed03/attempt-1"

    def refused(self, why):
        r = self.s.run(cmd="finalize")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(why, r.stderr)
        self.assertFalse((self.s.batch / "view").exists(), "nothing was linked")
        self.assertEqual(self.s.git("diff", "--cached", "--name-only"), "", "nothing was staged")

    def test_the_seal_lists_every_file_of_the_attempt(self):
        seal = json.loads((self.a / "seal.json").read_text())
        files = {p.relative_to(self.a).as_posix() for p in self.a.rglob("*") if p.is_file()} - {"block.json", "seal.json"}
        self.assertEqual(set(seal), files)
        self.assertTrue({"unified/main/stub.json", "logs/s03_A.out"} <= files)
        self.assertEqual(seal["unified/main/stub.json"], hashlib.sha256((self.a / "unified/main/stub.json").read_bytes()).hexdigest())
        seal = self.s.state(3)["seal"]
        self.assertEqual((seal["files"], seal["sha256"]), (len(files), hashlib.sha256((self.a / "seal.json").read_bytes()).hexdigest()))
        self.assertIn("resident_pages", seal, "what the seal's read left in the page cache (tmpfs here: never dropped)")

    def test_an_output_rewritten_after_the_block(self):
        (self.a / "unified/main/stub.json").write_text('{"edited": "after the block was marked done"}\n')
        self.refused("seed03 attempt-1 is not as its block left it: changed unified/main/stub.json")

    def test_a_run_log_the_batch_did_not_write(self):
        run = sorted((self.a / "r1/R1a").glob("*"))[0]
        (run / "attempt-1/run-29990101T000000Z.log").write_text("not from the batch\n")
        self.refused(f"seed03 attempt-1 is not as its block left it: added r1/R1a/{run.name}/attempt-1/run-29990101T000000Z.log")

    def test_an_output_removed_after_the_block(self):
        (self.a / "aging/stub.json").unlink()
        self.refused("seed03 attempt-1 is not as its block left it: removed aging/stub.json")

    def test_a_seal_that_is_not_the_blocks(self):
        seal = json.loads((self.a / "seal.json").read_text())
        (self.a / "unified/main/stub.json").write_text("{}\n")
        seal["unified/main/stub.json"] = hashlib.sha256(b"{}\n").hexdigest()
        (self.a / "seal.json").write_text(json.dumps(seal, indent=1) + "\n")
        self.refused("seed03 attempt-1: seal.json is not the one block.json records")
        (self.a / "seal.json").unlink()
        self.refused("seed03 attempt-1: seal.json is not the one block.json records")

    def test_a_done_block_without_a_seal(self):
        rec = self.s.state(3)
        del rec["seal"]
        block_json(self.s, 3).write_text(json.dumps(rec))
        self.refused("seed03 attempt-1 has no seal")

    def test_finalize_stages_the_run_logs_the_seals_list(self):
        self.ok(self.s.run(cmd="finalize"))
        staged = self.s.git("diff", "--cached", "--name-only").splitlines()
        self.assertEqual(len(staged), 30)
        sealed = [f for f in json.loads((self.a / "seal.json").read_text()) if "/run-" in f]
        self.assertEqual(sorted(f for f in staged if "/seed03/" in f), sorted(f"{self.a.relative_to(self.s.wt).as_posix()}/{f}" for f in sealed))


class DeliveredThenChanged(EntryCase):
    def test_a_hotset_changed_by_a_later_invocation_of_its_block_stops_finalize(self):
        s = self.s
        order = P.block_order(P.build(), 1)
        first = next(i for i in order if final_batch.H.frozen(i))
        last = order[-1]
        self.assertNotEqual(first.id, last.id)
        f = sorted(final_batch.H.expected(first))[0]
        rel = f"results/final-{s.commit[:12]}/blocks/seed01/attempt-1/{first.outdir}/{f}"
        self.ok(s.run(control={f"seed01/attempt-1/{last.outdir}": f"edit:{rel}"}))
        rec = s.state(1)
        seal = json.loads((s.batch / "blocks/seed01/attempt-1/seal.json").read_text())
        self.assertNotEqual(seal[f"{first.outdir}/{f}"], rec["invocations"][first.id]["hotsets"][f], "the seal has the later bytes")
        r = s.run(cmd="finalize")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"seed01 attempt-1: a delivered hotset changed after its invocation ended: {first.id} {f}", r.stderr)


class FinalizeStoppedHalfWay(EntryCase):
    def test_a_finalize_whose_provenance_step_failed_can_be_rerun(self):
        s = self.s
        real = (s.origin / "tools/gen_provenance.py").read_bytes()
        s.recommit({"tools/gen_provenance.py": b"import os, sys\nif os.environ.get('FAIL_PROV'):\n    sys.exit(3)\n" + real})
        self.ok(s.run())
        s.env["FAIL_PROV"] = "1"
        r = s.run("--write-manifest", cmd="finalize")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("tools/gen_provenance.py failed (3)", r.stderr)
        self.assertEqual(s.git("status", "--porcelain", "--untracked-files=no", "--", "results/manifest.json"), "M results/manifest.json")
        record = json.loads((s.batch / "finalize.json").read_text())
        self.assertEqual(record, {"results/manifest.json": hashlib.sha256((s.wt / "results/manifest.json").read_bytes()).hexdigest()})
        del s.env["FAIL_PROV"]
        self.ok(s.run(cmd="finalize"))
        self.ok(s.run("--write-manifest", cmd="finalize"))
        self.assertEqual(sorted(json.loads((s.batch / "finalize.json").read_text())), ["results/RESULT_PROVENANCE.md", "results/manifest.json"])
        self.assertIn("final_batch", json.loads((s.wt / "results/manifest.json").read_text()))


    def test_a_later_finalize_accepts_the_provenance_file_the_first_one_rewrote(self):
        s, prov = self.s, "results/RESULT_PROVENANCE.md"
        s.recommit({prov: b"# Result provenance\n\nof the commit\n"})          # tracked, as in the repository
        self.ok(s.run())
        self.ok(s.run("--write-manifest", cmd="finalize"))
        self.assertEqual(s.git("status", "--porcelain", "--untracked-files=no", "--", prov), f"M {prov}")
        self.assertEqual(json.loads((s.batch / "finalize.json").read_text())[prov], hashlib.sha256((s.wt / prov).read_bytes()).hexdigest())
        self.ok(s.run(cmd="finalize"))
        self.ok(s.run("--write-manifest", cmd="finalize"))
        with open(s.wt / prov, "a") as f:
            f.write("edited by hand\n")
        self.assertIn(f"tracked files changed: M {prov}", s.run(cmd="finalize").stderr)


class QuietCheck(EntryCase):
    def test_a_resume_with_another_quiet_check_is_refused(self):
        s = self.s
        self.ok(s.run("--max-blocks", "1"))
        self.assertEqual(json.loads((s.batch / "batch.json").read_text())["quiet_check"], "off")
        r = s.run(quiet="a")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("batch.json was created with another quiet_check", r.stderr)
        self.assertFalse(s.attempts(2), "block 2 did not start")
        self.ok(s.run("--max-blocks", "1"))


class SecondName(EntryCase):
    """A hard link shares the page cache: a read through the other name makes the batch's database
    resident. Round 3 expected a link made inside a block to leave it done, because the link
    changes no byte; round 4 voids the block for that reason (session lead, 2026-12-22)."""

    def test_a_hard_link_to_a_database_made_inside_a_block_voids_it_and_a_resume_is_refused(self):
        s = self.s
        before = os.stat(s.wt / GB)
        r = s.run("--max-blocks", "1", control={"seed01/attempt-1/aging": f"link:{GB}"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        after = os.stat(s.wt / GB)
        self.assertEqual((after.st_nlink, after.st_ino, after.st_mtime_ns), (2, before.st_ino, before.st_mtime_ns))
        self.assertIn(f"end: {GB} changed: (dev, ino, size, mtime_ns, names) [{after.st_dev}, {after.st_ino}, {after.st_size}, {after.st_mtime_ns}, 2] != ",
                      s.state(1)["void_reason"])
        r = s.run()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"final_batch.py: a database is a hard link: {GB} has 2 names. A read through the other name", r.stderr)
        self.assertIn("The batch worktree must hold its own copy of each database (cp, not ln)", r.stderr)
        self.assertEqual(s.attempts(1), ["attempt-1"], "nothing runs while the other name is there")
        (Path(s.tmp.name) / "second-name.db").unlink()
        self.ok(s.run("--max-blocks", "1"))
        self.assertEqual(s.state(1, 2)["state"], "done")

    def test_a_linked_database_is_refused_before_the_lock(self):
        s = self.s
        os.link(s.wt / GB, Path(s.tmp.name) / "second-name.db")
        holder = subprocess.Popen([str(s.wt / "scripts/bench_lock.sh"), "sleep", "30"], env=dict(s.env, BENCH_LOCK_WAIT="0"), stderr=subprocess.PIPE, text=True)
        try:
            holder.stderr.readline()
            r = s.run()
        finally:
            holder.kill()
            holder.wait()
            holder.stderr.close()
        self.assertNotEqual(r.returncode, 75, "it waited for the lock first")
        self.assertIn(f"a database is a hard link: {GB} has 2 names", r.stderr)
        self.assertFalse(s.batch.exists())

    def test_a_chmod_of_a_database_inside_a_block_does_not_void_it(self):
        s = self.s
        before = os.stat(s.wt / GB)
        self.ok(s.run("--max-blocks", "1", control={"seed01/attempt-1/aging": f"chmod:{GB}"}))
        after = os.stat(s.wt / GB)
        self.assertGreater(after.st_ctime_ns, before.st_ctime_ns, "the chmod moved st_ctime and no byte")
        self.assertEqual((after.st_nlink, s.state(1)["state"]), (1, "done"))


class HarmlessVariables(EntryCase):
    def test_variables_no_run_of_the_plan_reads_do_not_stop_the_batch(self):
        s = self.s
        s.env.update(RA_KB="128", R1_SCRATCH="/home/someone/r1-scratch", SQLITE_FORCE_PROXY_LOCKING="0", ENV="/nonexistent/rc", PYTHONDONTWRITEBYTECODE="1")
        self.ok(s.run("--max-blocks", "1"))


class PageCache(unittest.TestCase):
    """Hashing a database reads all of it; it must not stay resident for the first timed run."""

    def setUp(self):
        if not os.path.isdir("/var/tmp"):
            self.skipTest("needs a directory on a disk: /tmp is tmpfs here, whose pages are never dropped")
        self.tmp = tempfile.TemporaryDirectory(dir="/var/tmp")
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "test.db"
        with open(self.db, "wb") as f:
            f.write(os.urandom(4 << 20))
            f.flush()
            os.fsync(f.fileno())                # clean pages: DONTNEED leaves dirty ones

    def test_a_hashed_database_is_out_of_the_page_cache_again(self):
        digest = final_batch.sha256(self.db)
        if final_batch.resident_pages(self.db) != 1024:
            self.skipTest("this file system does not keep read pages in the page cache")
        self.assertEqual(final_batch.sha256_uncached(self.db), (digest, 0))
        self.assertEqual(final_batch.resident_pages(self.db), 0)

    def hash_databases(self, **kw):
        old_build, old_databases = final_batch.P.build, final_batch.P.databases
        final_batch.P.build, final_batch.P.databases = (lambda root=None: []), (lambda plan: ["test.db"])
        try:
            return final_batch.hash_databases([], Path(self.tmp.name), **kw)
        finally:
            final_batch.P.build, final_batch.P.databases = old_build, old_databases

    def test_the_hash_of_the_databases_under_the_lock_leaves_none_resident(self):
        digest = final_batch.sha256(self.db)
        if final_batch.resident_pages(self.db) != 1024:
            self.skipTest("this file system does not keep read pages in the page cache")
        digests, stat, left = self.hash_databases(drop=True)
        self.assertEqual((digests, sorted(stat), left, final_batch.resident_pages(self.db)), ({"test.db": digest}, ["test.db"], {"test.db": 0}, 0))

    def test_finalizes_hash_of_the_databases_takes_nothing_out_of_the_page_cache(self):
        digest = final_batch.sha256(self.db)
        if final_batch.resident_pages(self.db) != 1024:
            self.skipTest("this file system does not keep read pages in the page cache")
        self.assertEqual((self.hash_databases()[0], final_batch.resident_pages(self.db)), ({"test.db": digest}, 1024))


class Submodule(EntryCase):
    """tools/gen_provenance.py drops a reader whose file is missing; some are in the paper submodule."""

    def setUp(self):
        super().setUp()
        s = self.s
        paper = s.origin / "paper"
        paper.mkdir()
        (paper / "main.tex").write_text("x\n")
        s.git("init", "-q", "-b", "main", cwd=paper)
        s.git("add", "-A", cwd=paper)
        s.git("commit", "-q", "-m", "paper", cwd=paper)
        self.paper_commit = s.git("rev-parse", "HEAD", cwd=paper)
        s.git("add", "paper", cwd=s.origin)
        s.git("commit", "-q", "-m", "the paper submodule", cwd=s.origin)
        s.commit = s.git("rev-parse", "HEAD", cwd=s.origin)
        s.git("checkout", "-q", "--detach", s.commit)
        self.assertEqual(s.git("ls-files", "-s", "paper").split()[:2], ["160000", self.paper_commit])
        self.ok(s.run())

    def test_write_manifest_needs_the_submodule_at_the_commits_revision(self):
        s = self.s
        r = s.run("--write-manifest", cmd="finalize")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--write-manifest: the submodule paper is not checked out", r.stderr)
        self.assertEqual(s.git("status", "--porcelain", "--untracked-files=no"), "", "nothing was written or staged")
        self.assertFalse((s.batch / "view").exists())
        (s.wt / "paper").rmdir() if (s.wt / "paper").exists() else None
        subprocess.run([*GIT, "clone", "-q", str(s.origin / "paper"), str(s.wt / "paper")], check=True, capture_output=True)
        subprocess.run([*GIT, "commit", "-q", "--allow-empty", "-m", "later"], cwd=s.wt / "paper", check=True, capture_output=True)
        r = s.run("--write-manifest", cmd="finalize")
        self.assertIn(f"--write-manifest: the submodule paper is not at the commit's {self.paper_commit[:12]}", r.stderr)
        s.git("checkout", "-q", "--detach", self.paper_commit, cwd=s.wt / "paper")
        self.ok(s.run("--write-manifest", cmd="finalize"))


if __name__ == "__main__":
    unittest.main()
