"""scripts/final_batch.py through a batch as it is operated on this host: stopped while a block
starts, a readahead check that is refused and rerun, a launch with nohup, an editor open in the
worktree, a database that is not the commit's, a batch directory outside the worktree, what
finalize compares a block with, and what the entry script leaves in the page cache.

Scratch repository, stub runners and a private lock, as tests/test_final_batch_entry.py. The tests
that count resident pages (mincore) build theirs under /var/tmp: /tmp is tmpfs here, whose pages
are never dropped.

Run: python3 -m unittest tests.test_final_batch_operation
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "scripts"), str(REPO / "tools")]
import final_batch  # noqa: E402
import final_batch_env as E  # noqa: E402
import final_batch_plan as P  # noqa: E402
from tests.test_final_batch_entry import DATABASES_RECORD, GIT, EntryCase, database_record, run_block  # noqa: E402

RUNNER = "scripts/run_r3.py"
TA, GB = P.DATABASES["ta"], P.DATABASES["1gb"]
DISK = "/var/tmp"


def holding_the_lock(s):
    """Another session that holds the bench lock; kill() it."""
    holder = subprocess.Popen([str(s.wt / "scripts/bench_lock.sh"), "sleep", "60"], env=dict(s.env, BENCH_LOCK_WAIT="0"), stderr=subprocess.PIPE, text=True)
    holder.stderr.readline()
    holder.stderr.close()
    return holder


def in_scratch(s, call):
    """Run `call` with the entry script's ROOT on the scratch worktree."""
    old, final_batch.ROOT = final_batch.ROOT, s.wt
    try:
        return call()
    finally:
        final_batch.ROOT = old


def resident(paths):
    return sum(final_batch.resident_pages(p) for p in paths)


def evict(paths):
    os.sync()
    for p in paths:
        fd = os.open(p, os.O_RDONLY)
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        os.close(fd)


class StoppedWhileABlockStarts(EntryCase):
    def test_an_attempt_directory_without_block_json_is_kept_and_the_resume_takes_the_next_name(self):
        s = self.s
        self.ok(s.run("--max-blocks", "1"))
        (s.batch / "blocks/seed02/attempt-1/logs").mkdir(parents=True)        # new_attempt ran, block.json was not written yet
        self.ok(s.run())
        self.assertEqual(s.attempts(2), ["attempt-1", "attempt-2"])
        self.assertEqual((s.state(2, 1)["state"], s.state(2, 1)["interrupted_while"], s.state(2, 2)["state"]), ("interrupted", "no block.json", "done"))
        self.assertEqual(sorted(p.name for p in (s.batch / "blocks/seed02/attempt-1").iterdir()), ["block.json", "logs"], "nothing ran in it")
        self.ok(s.run(cmd="finalize"))
        self.assertIn("attempt-2", os.readlink(s.batch / "view/unified/seed02"))

    def test_a_batch_stopped_in_a_blocks_start_checks_leaves_a_record(self):
        s = self.s
        self.ok(s.run("--max-blocks", "1"))

        def stopped():
            raise KeyboardInterrupt

        old, final_batch.code_stat = final_batch.code_stat, stopped
        try:
            with self.assertRaises(KeyboardInterrupt):
                run_block(s, 2)
        finally:
            final_batch.code_stat = old
        self.assertEqual((s.state(2)["state"], s.state(2)["order"]), ("starting", [i.id for i in P.block_order(P.build(), 2)]))
        self.ok(s.run("--max-blocks", "1"))
        self.assertEqual((s.state(2, 1)["state"], s.state(2, 1)["interrupted_while"], s.state(2, 2)["state"]), ("interrupted", "starting", "done"))

    def test_a_name_is_not_used_twice_whatever_the_directory_holds(self):
        with tempfile.TemporaryDirectory() as t:
            for name in ("attempt-1", "attempt-5", "attempt-x"):
                (Path(t) / name).mkdir()
            (Path(t) / "run-7.json").write_text("{}")
            self.assertEqual((final_batch.next_number(t, "attempt-"), final_batch.next_number(t, "run-"), final_batch.next_number(t, "start-")), (6, 8, 1))


class ReadaheadRefused(EntryCase):
    """A check during which files moved is refused; its record must not become the check's result."""

    def refused_then_rerun(self, when):
        s = self.s
        # the first run of the check: its output path, before and after the check got attempt directories
        r = s.run(control={f"readahead/{when}.jsonl": f"rewrite:{RUNNER}", f"{when}-1/{when}.jsonl": f"rewrite:{RUNNER}"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"readahead check ({when}): files were written or replaced while it ran: {RUNNER}", r.stderr)
        self.assertFalse((s.batch / f"readahead/{when}.jsonl").exists(), "the refused check left no result")
        refused = (s.batch / f"readahead/attempts/{when}-1/{when}.jsonl").read_text()
        self.assertEqual(len(refused.splitlines()), 1, "its record is kept")
        self.ok(s.run())
        log = [l.split("\t")[1:] for l in (s.batch / "log.tsv").read_text().splitlines() if l.split("\t")[1:3] == ["readahead", when]]
        self.assertEqual([(l[2], l[4].split(":")[0]) for l in log], [(f"{when}-1", "refused"), (f"{when}-2", "accepted")], "the check ran again")
        self.assertEqual((s.batch / f"readahead/{when}.jsonl").read_text(), (s.batch / f"readahead/attempts/{when}-2/{when}.jsonl").read_text())
        self.assertEqual(sorted(p.name for p in (s.batch / "readahead").iterdir()), ["attempts", "end.jsonl", "start.jsonl"], "only the accepted records lie where the generators read")
        return refused

    def test_at_the_start(self):
        self.refused_then_rerun("start")

    def test_at_the_end_and_finalize_takes_only_the_accepted_record(self):
        s, refused = self.s, self.refused_then_rerun("end")
        self.ok(s.run(cmd="finalize"))
        (s.batch / "readahead/end.jsonl").write_text(refused)
        r = s.run(cmd="finalize")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"{s.batch}/readahead/end.jsonl is not the record of the last readahead check (end)", r.stderr)

    def test_a_failed_check_is_rerun_in_a_new_directory(self):
        s = self.s
        r = s.run(control={"start-1/start.jsonl": "fail"})
        self.assertIn("readahead check (start): it failed (rc=1)", r.stderr)
        self.ok(s.run("--max-blocks", "1"))
        self.assertEqual(sorted(p.name for p in (s.batch / "readahead/attempts").iterdir()), ["start-1", "start-2"])
        self.assertEqual(sorted(p.name for p in (s.batch / "readahead/attempts/start-1").iterdir()), ["readahead_start.err", "readahead_start.out"])


class UntrackedFilesARunnerCannotLoad(EntryCase):
    def test_the_rule(self):
        stops = ["json.py", "scripts/notes.txt", "sitecustomize.pth", "libx.so", "x/__pycache__/m.pyc", "env2.sh", "notes/plan.csv", "a.json", "copy.db",
                 "workloads/new.txt", "workloads_refined/traces/t", "hotsets/final_batch/x", "config/notes", "strategies/x.md", "pipeline/a", "tools/.b.py.swp",
                 "results/final-other/log.tsv"]
        leaves = ["nohup.out", ".final-batch-design.md.swp", "notes/.final-batch-design.md.swp", "notes/draft.md", "typescript", "paper/main.log", "core", "results.txt"]
        self.assertEqual(([f for f in stops if not final_batch.stops_a_batch(f)], [f for f in leaves if final_batch.stops_a_batch(f)]), ([], []))

    def test_every_directory_the_batch_starts_code_from_is_an_input_directory(self):
        tops = {f.split("/")[0] for f in E.STARTED if "/" in f}
        self.assertEqual(sorted(t for t in tops if not t.startswith(final_batch.INPUT_DIRS)), [])

    def test_a_launch_with_nohup_and_an_editor_open_during_a_block_leave_the_batch_alone(self):
        s = self.s
        (s.wt / "nohup.out").write_text("final_batch: ...\n")           # `nohup python3 scripts/final_batch.py run ...` from the worktree root
        self.ok(s.run("--max-blocks", "2", control={"seed02/attempt-1/aging": "drop:.final-batch-design.md.swp"}))
        self.assertTrue((s.wt / ".final-batch-design.md.swp").exists())
        self.assertEqual((s.state(2)["state"], s.state(2)["end"]["untracked"]), ("done", []))

    def test_an_untracked_module_is_refused_before_the_lock(self):
        s = self.s
        (s.wt / "json.py").write_text("raise SystemExit('the worktree copy was loaded')\n")
        holder = holding_the_lock(s)
        try:
            r = s.run()
        finally:
            holder.kill()
            holder.wait()
        self.assertNotEqual(r.returncode, 75, "it waited for the lock first")
        self.assertIn(f"final_batch.py: {final_batch.UNTRACKED}: json.py. Commit, remove or ignore them", r.stderr)


class BatchDirectory(EntryCase):
    def test_a_batch_directory_outside_the_worktree_is_refused(self):
        s = self.s
        r = s.run("--batch-dir", str(Path(s.tmp.name) / "outside-batch"))
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("final_batch.py: the batch directory", r.stderr)

    def test_results_linked_out_of_the_worktree_is_refused(self):
        s = self.s
        outside = Path(s.tmp.name) / "elsewhere"
        shutil.move(s.wt / "results", outside)
        (s.wt / "results").symlink_to(outside)
        r = s.run()
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("final_batch.py: the batch directory", r.stderr)
        self.assertIn(f"is not inside the worktree {s.wt}", r.stderr)

    def test_the_untracked_check_refuses_it_too(self):
        with self.assertRaisesRegex(final_batch.Refused, "is not inside the worktree"):
            final_batch.untracked(self.s.wt, Path(self.s.tmp.name) / "outside-batch")


class FinalizeComparesABlockWithItsRun(EntryCase):
    def test_a_block_whose_two_records_agree_with_each_other_and_not_with_what_its_run_hashed(self):
        s = self.s
        self.ok(s.run())
        path = s.batch / "blocks/seed05/attempt-1/block.json"
        rec = json.loads(path.read_text())
        for when in ("start", "end"):
            rec[when]["databases"][TA][1] += 1          # another inode, at both ends
        path.write_text(json.dumps(rec))
        r = s.run(cmd="finalize")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"seed05 attempt-1 is marked done but its start build differs: {TA} changed", r.stderr)

    def test_the_stats_a_run_took_are_on_record(self):
        s = self.s
        self.ok(s.run("--max-blocks", "1"))
        self.ok(s.run("--max-blocks", "1"))
        one, two = (json.loads((s.batch / f"runs/run-{n}.json").read_text()) for n in (1, 2))
        st = os.stat(s.wt / TA)
        self.assertEqual(one["database_stat"][TA], [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, 1])
        self.assertEqual((s.state(1)["run"], s.state(2)["run"]), (1, 2))
        self.assertEqual((s.state(1)["start"]["databases"], s.state(1)["start"]["interpreters"]), (one["database_stat"], one["interpreter_stat"]))
        self.assertEqual(two["interpreter_changes"], {})

    def test_a_block_that_names_no_run(self):
        s = self.s
        self.ok(s.run())
        path = s.batch / "blocks/seed03/attempt-1/block.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), run=7)))
        r = s.run(cmd="finalize")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("seed03 attempt-1 names no run of", r.stderr)

    def test_finalize_refuses_an_untracked_module_as_a_block_does(self):
        s = self.s
        self.ok(s.run())
        (s.wt / "json.py").write_text("x = 1\n")
        r = s.run(cmd="finalize")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"the worktree is not the one the blocks ran on: {final_batch.UNTRACKED}: json.py", r.stderr)
        (s.wt / "json.py").unlink()
        self.ok(s.run(cmd="finalize"))
        self.ok(s.run(cmd="finalize"))


class DatabasesOfTheCommit(EntryCase):
    """config/final_batch_databases.json records the sha256 each plan database must have."""

    def test_a_database_that_is_not_the_recorded_one_is_refused(self):
        s = self.s
        (s.wt / TA).write_bytes(b"built from another test.db\n")
        r = s.run()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"final_batch.py: a database is not the one {DATABASES_RECORD} records: {TA} sha256 "
                      f"{hashlib.sha256(b'built from another test.db' + bytes([10])).hexdigest()} != {hashlib.sha256(f'database {TA}'.encode() + bytes([10])).hexdigest()}", r.stderr)
        self.assertIn("tools/build_typeaware_db.py", r.stderr)
        self.assertFalse(s.batch.exists(), "no batch was made on it")

    def test_a_record_without_a_database_of_the_plan_is_refused_before_the_lock(self):
        s = self.s
        record = json.loads(database_record())
        del record["databases"][GB]
        s.recommit({DATABASES_RECORD: json.dumps(record).encode()})
        holder = holding_the_lock(s)
        try:
            r = s.run()
        finally:
            holder.kill()
            holder.wait()
        self.assertNotEqual(r.returncode, 75, "it waited for the lock first")
        self.assertIn(f"final_batch.py: {DATABASES_RECORD} records no sha256 for {GB}; the plan's runs read it", r.stderr)
        self.assertFalse(s.batch.exists())

    def test_no_record(self):
        self.s.recommit({DATABASES_RECORD: None})
        self.assertIn(f"final_batch.py: {DATABASES_RECORD} is missing", self.s.run().stderr)

    def test_finalize_compares_with_the_record_too(self):
        good = {TA: "a" * 64}
        final_batch.check_databases(good, {"databases": dict(good)}, dict(good))
        with self.assertRaisesRegex(final_batch.Refused, f"a database is not the one {DATABASES_RECORD} records: {TA} sha256 a+ != b+"):
            final_batch.check_databases(good, {"databases": dict(good)}, {TA: "b" * 64})
        with self.assertRaisesRegex(final_batch.Refused, "a database differs from batch.json"):
            final_batch.check_databases(good, {"databases": {TA: "b" * 64}}, dict(good))

    def test_the_repositorys_record_names_every_database_of_the_plan(self):
        self.assertEqual(sorted(final_batch.reference_databases(P.build(), REPO)), P.databases(P.build()))


class LoaderAndShellVariables(EntryCase):
    def test_glibc_tunables_malloc_settings_and_bash_compat_stop_the_batch(self):
        s = self.s
        s.env.update(GLIBC_TUNABLES="glibc.malloc.arena_max=1", MALLOC_ARENA_MAX="1", MALLOC_PERTURB_="165", BASH_COMPAT="4.4")
        r = s.run()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("final_batch.py: unset BASH_COMPAT, GLIBC_TUNABLES, MALLOC_ARENA_MAX, MALLOC_PERTURB_: a runner would inherit them", r.stderr)
        self.assertFalse(s.batch.exists())


class PageCacheOnDisk(EntryCase):
    """`run` leaves nothing it read in the page cache; finalize, and `run` before it holds the lock, take nothing out."""
    tmp = DISK

    def setUp(self):
        super().setUp()
        probe = Path(self.s.tmp.name) / "probe"
        probe.write_bytes(os.urandom(8 * 4096))
        evict([probe])
        probe.read_bytes()
        if final_batch.resident_pages(probe) != 8:
            self.skipTest("this file system does not keep read pages in the page cache")

    def hotsets(self):
        return in_scratch(self.s, final_batch.hotset_files)

    def test_a_blocks_hotset_check_leaves_the_store_and_the_page_lists_out_of_the_page_cache(self):
        s, files = self.s, self.hotsets()
        self.assertGreater(len(files), 900, "the list, the store and the 120 page lists")
        evict(files)
        in_scratch(s, lambda: final_batch.frozen_hotsets(P.build()))
        self.assertGreater(resident(files), 900, "the check read them")
        in_scratch(s, lambda: final_batch.frozen_hotsets(P.build(), drop=True))
        self.assertEqual(resident(files), 0)

    def test_a_blocks_build_check_leaves_the_binaries_and_the_list_out_of_the_page_cache(self):
        s = self.s
        files = [s.wt / b for b in P.HARNESS_BINARIES] + [s.wt / final_batch.H.LIST]
        evict(files)
        for f in files:
            f.read_bytes()
        self.assertGreaterEqual(resident(files), 3)
        final_batch.build_state(s.wt)
        self.assertEqual(resident(files), 0)

    def test_the_seal_leaves_the_attempts_outputs_out_of_the_page_cache(self):
        a = Path(self.s.tmp.name) / "attempt-1"
        (a / "aging/work").mkdir(parents=True)
        (a / "aging/work/aging_YD_orig.db").write_bytes(os.urandom(4 << 20))           # as a runner leaves it: written, not yet on disk
        (a / "logs").mkdir()
        (a / "logs/s01_aging.out").write_text("x\n")
        os.symlink("aging", a / "link")
        rec = final_batch.seal(a)
        self.assertEqual((rec["files"], rec["resident_pages"], resident([a / "aging/work/aging_YD_orig.db", a / "logs/s01_aging.out"])), (3, 0, 0))
        self.assertEqual(rec["sha256"], hashlib.sha256((a / "seal.json").read_bytes()).hexdigest())
        self.assertEqual(final_batch.sealed(a, {"seal": rec, "invocations": {}}, "x"), json.loads((a / "seal.json").read_text()))

    def test_run_takes_nothing_out_of_the_page_cache_before_it_holds_the_lock(self):
        s, files = self.s, self.hotsets()
        time.sleep(1.1)
        s.git("status")             # the index is settled: git reads a tracked file again while its entry is as young as the file
        evict(files)
        for f in files:
            f.read_bytes()
        before = resident(files)
        self.assertGreater(before, 900)
        holder = holding_the_lock(s)
        try:
            r = s.run()
        finally:
            holder.kill()
            holder.wait()
        self.assertEqual((r.returncode, resident(files)), (75, before), "it waited for the lock and gave up; the hotsets another session may be reading are still resident")

    def test_finalize_takes_no_database_out_of_the_page_cache(self):
        """Another session holds the lock and its run has a database resident; finalize takes no lock."""
        s = self.s
        db = s.wt / TA
        db.write_bytes(os.urandom(64 * 4096))
        s.recommit({DATABASES_RECORD: database_record({TA: db.read_bytes()})})
        self.ok(s.run())
        self.assertEqual(final_batch.resident_pages(db), 0, "`run` left it out of the page cache")
        holder = holding_the_lock(s)
        try:
            db.read_bytes()
            before = final_batch.resident_pages(db)
            r = s.run(cmd="finalize")
        finally:
            holder.kill()
            holder.wait()
        self.assertEqual((r.returncode, before, final_batch.resident_pages(db)), (0, 64, 64), r.stderr)


@unittest.skipUnless(shutil.which("git-lfs") and os.path.isdir(DISK), "needs git-lfs and a directory on a disk")
class TrackedLfsDatabase(unittest.TestCase):
    """test.db is tracked through Git LFS. `git status` reads a tracked file again when its stat is
    not the index's, and for an LFS file that is the whole database through the clean filter.
    It also reads one whose index entry was written in the same second as the file, until a
    `git status` a second later has settled the index; `run` checks the worktree before it hashes
    the databases, so that read is over by then."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=DISK)
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.wt, self.db = t / "wt", t / "wt/test.db"
        (t / "origin").mkdir()
        run = lambda *a: subprocess.run([*GIT, "-c", "filter.lfs.clean=git-lfs clean -- %f", "-c", "filter.lfs.smudge=git-lfs smudge -- %f",  # noqa: E731
                                         "-c", "filter.lfs.process=git-lfs filter-process", "-c", "filter.lfs.required=true", "-C", str(t / "origin"), *a],
                                        check=True, capture_output=True)
        run("init", "-q", "-b", "main")
        (t / "origin/.gitattributes").write_text("test.db filter=lfs diff=lfs merge=lfs -text\n")
        (t / "origin/test.db").write_bytes(os.urandom(8 << 20))
        run("add", "-A")
        run("commit", "-q", "-m", "c")
        run("worktree", "add", "-q", "--detach", str(self.wt))
        self.assertTrue(subprocess.run(["git", "-C", str(self.wt), "cat-file", "-p", ":test.db"], capture_output=True, text=True).stdout.startswith("version https://git-lfs"))

    def test_the_entry_scripts_git_status_does_not_read_a_database_whose_ctime_moved(self):
        time.sleep(1.1)
        self.assertEqual(final_batch.changed_tracked(self.wt), [])
        self.assertEqual(final_batch.changed_tracked(self.wt), [], "the index is settled, as after check_worktree")
        evict([self.db])
        self.assertEqual(final_batch.resident_pages(self.db), 0)
        before = os.stat(self.db).st_ctime_ns
        os.chmod(self.db, 0o640)
        self.assertGreater(os.stat(self.db).st_ctime_ns, before)
        self.assertEqual((final_batch.changed_tracked(self.wt), final_batch.resident_pages(self.db)), ([], 0))


if __name__ == "__main__":
    unittest.main()
