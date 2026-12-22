"""scripts/final_batch.py end to end, with stub runners, in a scratch repository and a private lock.

Each test builds a repository holding the real entry script, plan and lock scripts, and
tests/fixtures/final_batch_stub_runner.py at every runner's path; commits it; adds a detached
worktree at that commit; and runs the entry script there. Nothing is measured and the real bench
lock is never taken (BENCH_LOCK_FILE).

The prediction path is the real one. The scratch repository borrows this repository's objects
(objects/info/alternates), so it has the prediction commit, and its 120 page lists are that
commit's files. The other hotsets are stand-ins.

Run: python3 -m unittest tests.test_final_batch_entry
"""
import hashlib
import json
import os
import functools
import io
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import final_batch_env as E  # noqa: E402
import final_batch_hotsets as H  # noqa: E402
import final_batch_plan as P  # noqa: E402

REAL = ("scripts/final_batch.py", "tools/final_batch_plan.py", "scripts/bench_lock.sh", "scripts/bench_lock_held.py",
        "config/r3_dispatch.json", "tools/results_manifest.py", "tools/gen_provenance.py", "tools/final_batch_hotsets.py",
        "scripts/frozen_hotsets.py", "tools/final_batch_env.py")
STUBS = ("run_experiment.py", "scripts/run_r3.py", "scripts/run_r1.sh", "scripts/check_readahead.py",
         "tools/native_headtohead.sh", "tools/native_headtohead_multi.sh")
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


CFG = json.loads((REPO / "config/r3_dispatch.json").read_text())


@functools.cache
def prediction_files():
    """{path: bytes} of the 120 page lists as the prediction commit has them."""
    tar = subprocess.run(["git", "-C", str(REPO), "archive", H.PREDICTION_COMMIT, "--", *sorted(H.PREDICTION_PATHS)], capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        return {m.name: t.extractfile(m).read() for m in t.getmembers() if m.isfile()}


def stub_hotset(inv, f):
    """The scratch repository's frozen bytes of one hotset file: the prediction commit's page list
    where family A or run_r3 delivers one, a stand-in elsewhere."""
    path = H.r3_plans(inv, CFG)[f] if inv.runner == "run_r3" else f"{H.V7}/seed{inv.block:02d}/main/{f}" if inv.id.endswith("/A") else None
    return prediction_files()[path] if path in H.PREDICTION_PATHS else f"page_number,file_offset\n{inv.id} {f}\n".encode()


def store_file(inv, f):
    return H.F.store_path(hashlib.sha256(stub_hotset(inv, f)).hexdigest(), "").as_posix()


def frozen_list():
    """The scratch repository's frozen hotsets: the store files, and the list. Every hotset file a
    runner of the plan reads has its entry and its store file."""
    sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731
    plan = [i for i in P.build() if H.frozen(i)]
    delivered = {i.id: {f: sha(stub_hotset(i, f)) for f in H.expected(i)} for i in plan}
    return {store_file(i, f): stub_hotset(i, f) for i in plan for f in H.expected(i)}, {
        "prediction_commit": H.PREDICTION_COMMIT, "prediction_path": {f: sha(b) for f, b in prediction_files().items()},
        "sources": {}, "delivered": delivered}


DATABASES_RECORD = "config/final_batch_databases.json"


def database_bytes(db):
    return f"database {db}\n".encode()


def database_record(changed=None):
    """The scratch commit's record of its databases: the stand-ins' sha256, or `changed`'s bytes."""
    have = {db: database_bytes(db) for db in P.databases(P.build())}
    have.update(changed or {})
    return json.dumps({"databases": {db: {"sha256": hashlib.sha256(b).hexdigest()} for db, b in have.items()}}).encode()


class Scratch:
    """origin/ (the main checkout) and wt/ (the dedicated worktree, detached at self.commit)."""

    def __init__(self, branch=False, tmp=None):
        self.tmp = tempfile.TemporaryDirectory(dir=tmp)
        t = Path(self.tmp.name)
        self.origin, self.wt, self.control = t / "origin", t / "wt", t / "control.json"
        # EXPERIMENT_ROOT names another checkout, as a shell that ran the generators leaves it
        self.env = dict(os.environ, BENCH_LOCK_FILE=str(t / "lock"), BENCH_LOCK_WAIT="5", STUB_CONTROL=str(self.control),
                        EXPERIMENT_ROOT=str(self.origin), FROZEN_HOTSETS="s01/A", FROZEN_HOTSETS_OUT=str(t))    # and FROZEN_HOTSETS, as a shell that ran one runner by hand
        self.env.pop("FINAL_BATCH_LOCKED", None)
        files = {f: (REPO / f).read_bytes() for f in REAL}
        files.update({f: (REPO / "tests/fixtures/final_batch_stub_runner.py").read_bytes() for f in STUBS})
        files.update({f: b"x\n" for s in P.SEEDS for f in P.r3_inputs(s, CFG)})
        files.update(prediction_files())
        files["results/manifest.json"] = b"{}\n"
        more, lst = frozen_list()
        files.update(more)
        files[H.LIST] = json.dumps(lst).encode()
        files[DATABASES_RECORD] = database_record()
        files[".gitignore"] = b"pipeline/engine/\nresults/final-*/\n__pycache__/\n*.db\n"      # the databases are ignored, as in the repository
        for f, data in files.items():
            (self.origin / f).parent.mkdir(parents=True, exist_ok=True)
            (self.origin / f).write_bytes(data)
            (self.origin / f).chmod(0o755)
        self.git("init", "-q", "-b", "main", cwd=self.origin)
        objects = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                 capture_output=True, text=True, check=True).stdout.strip() + "/objects"
        self.alternates = self.origin / ".git/objects/info/alternates"
        self.alternates.write_text(objects + "\n")
        self.git("add", "-A", cwd=self.origin)
        self.git("commit", "-q", "-m", "batch commit", cwd=self.origin)
        self.commit = self.git("rev-parse", "HEAD", cwd=self.origin)
        self.git("worktree", "add", "-q", *(("-b", "side") if branch else ("--detach",)), str(self.wt), self.commit, cwd=self.origin)
        for root in (self.origin, self.wt):
            self.build(root)
        for db in P.databases(P.build()):
            (self.wt / db).parent.mkdir(parents=True, exist_ok=True)
            (self.wt / db).write_bytes(database_bytes(db))

    def git(self, *args, cwd=None):
        return subprocess.run([*GIT, *args], cwd=cwd or self.wt, capture_output=True, text=True, check=True).stdout.strip()

    def build(self, root=None):
        for b in P.HARNESS_BINARIES:
            p = (root or self.wt) / b
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"binary {b}\n")

    def run(self, *args, root=None, control=None, commit=None, cmd="run", quiet="off"):
        self.control.write_text(json.dumps(control or {}))
        argv = [sys.executable, str((root or self.wt) / "scripts/final_batch.py"), cmd, "--commit", commit or self.commit, *args]
        if cmd == "run":
            argv += ["--quiet-check", quiet]
        return subprocess.run(argv, env=self.env, capture_output=True, text=True)

    def recommit(self, changes):
        """Commit {path: new bytes, or None to delete} in origin and move the worktree there."""
        for f, data in changes.items():
            (self.origin / f).write_bytes(data) if data is not None else (self.origin / f).unlink()
        self.git("add", "-A", cwd=self.origin)
        self.git("commit", "-q", "-m", "changed", cwd=self.origin)
        self.commit = self.git("rev-parse", "HEAD", cwd=self.origin)
        self.git("checkout", "-q", "--detach", self.commit)
        return self.commit

    def frozen(self):
        return json.loads((self.origin / H.LIST).read_text())

    @property
    def batch(self):
        return self.wt / "results" / f"final-{self.commit[:12]}"

    def state(self, seed, attempt=1):
        return json.loads((self.batch / "blocks" / f"seed{seed:02d}" / f"attempt-{attempt}" / "block.json").read_text())

    def attempts(self, seed):
        return sorted(p.name for p in (self.batch / "blocks" / f"seed{seed:02d}").glob("attempt-*"))

    def close(self):
        self.tmp.cleanup()


def run_block(s, seed, database_stat=None):
    """final_batch.run_block in this process, on the scratch worktree: the next block of a `run`
    that hashed the databases when their stat was database_stat (default: now)."""
    sys.path.insert(0, str(REPO / "scripts"))
    import final_batch
    batch = final_batch.Batch.__new__(final_batch.Batch)
    batch.dir = s.batch
    old = final_batch.ROOT
    final_batch.ROOT = s.wt
    try:
        meta = dict(batch.meta(), database_stat=database_stat or final_batch.database_stat(), interpreter_stat=final_batch.interpreter_stat())
        return final_batch.run_block(batch, meta, P.build(), seed, "off")
    finally:
        final_batch.ROOT = old


class EntryCase(unittest.TestCase):
    branch = False
    tmp = None          # a directory on a disk, for a test that counts pages in the page cache: /tmp is tmpfs here

    def setUp(self):
        if self.tmp and not os.path.isdir(self.tmp):
            self.skipTest(f"needs {self.tmp}")
        self.s = Scratch(self.branch, self.tmp)
        self.addCleanup(self.s.close)

    def ok(self, r):
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r


class WholeBatch(EntryCase):
    def test_runs_every_invocation_in_the_registered_order_then_finalizes(self):
        s = self.s
        self.ok(s.run())
        plan = P.build()
        for seed in P.SEEDS:
            rec = s.state(seed)
            self.assertEqual(rec["state"], "done")
            self.assertEqual(rec["order"], [i.id for i in P.block_order(plan, seed)])
            self.assertEqual(list(rec["invocations"]), rec["order"], "the invocations ran in the recorded order")
            self.assertEqual(rec["start"]["head"], s.commit)
            self.assertEqual(rec["end"]["binaries"], rec["start"]["binaries"])
            for inv in P.block(plan, seed):
                got = json.loads((s.batch / "blocks" / f"seed{seed:02d}" / "attempt-1" / inv.outdir / "stub.json").read_text())
                want = [a.replace("{out}", str(s.batch / "blocks" / f"seed{seed:02d}" / "attempt-1" / inv.outdir)) for a in inv.argv[1:]]
                self.assertEqual(got["argv"], want[1:] if inv.argv[0] == "python3" else want)
                self.assertEqual(got["cwd"], str(s.wt))
                out = str(s.batch / "blocks" / f"seed{seed:02d}" / "attempt-1" / inv.outdir)
                frozen = inv.runner in ("run_experiment", "ycsb", "aging", "run_r3")
                self.assertEqual(got["frozen"], [inv.id, out] if frozen else [None, None], inv.id)
                if inv.runner == "ycsb":
                    self.assertEqual(got["env"], {"SEEDS": str(seed), "NATIVE_H2H_OUT": out})
                self.assertEqual([k for k in got["env"] if k.startswith("FROZEN_HOTSETS")], [], f"{inv.id}: its harness would inherit them")
                self.assertEqual((got["fd9_is_lock_file"], got["lock_status"]), (True, "held"),
                                 f"{inv.id} did not get fd 9 holding the bench lock")
        for when in ("start", "end"):
            self.assertEqual(len((s.batch / "readahead" / f"{when}.jsonl").read_text().splitlines()), 1)
        self.assertNotEqual(P.block_order(plan, 1), sorted(P.block(plan, 1), key=lambda i: i.id), "the order is shuffled")

        again = self.ok(s.run())
        self.assertEqual(s.attempts(3), ["attempt-1"], "a finished batch reruns nothing")
        for when in ("start", "end"):
            self.assertEqual(len((s.batch / "readahead" / f"{when}.jsonl").read_text().splitlines()), 1)

        fin = self.ok(s.run("--write-manifest", cmd="finalize"))
        entries = json.loads(fin.stdout)
        manifest = json.loads((s.wt / "results/manifest.json").read_text())
        self.assertEqual(manifest, entries)
        self.assertEqual({e["build_sha"] for e in entries.values()}, {s.commit})
        self.assertEqual(sorted(entries), ["final_aging", "final_batch", "final_grace_check", "final_r1", "final_r3",
                                           "final_ram_pressure", "final_readahead", "final_ycsb_YC", "final_ycsb_YCh01",
                                           "final_ycsb_YCu"])
        for e in entries.values():
            self.assertTrue((s.wt / e["dir"]).is_dir(), e["dir"])
        self.ok(s.run("--write-manifest", cmd="finalize"))       # the files finalize wrote and staged do not stop the next one
        s.git("reset", "-q")
        self.assertEqual(s.git("status", "--porcelain", "--untracked-files=no"), "M results/manifest.json")
        self.ok(s.run(cmd="finalize"))
        v = s.batch / "view"
        self.assertEqual(len(list(v.glob("unified/seed[0-9][0-9]/main/stub.json"))), 10)
        self.assertEqual(len(list(v.glob("unified/seed[0-9][0-9]/k4092/stub.json"))), 10)
        self.assertEqual(len(list(v.glob("grace_check/sleep*ms/stub.json"))), 3)
        self.assertEqual(len(list(v.glob("ram_pressure/cap_*/stub.json"))), 5)
        self.assertEqual(len(list(v.glob("r1/R1a/B-[ABC]-s*-N1000-r1"))), 30)
        self.assertEqual(len(list(v.glob("ycsb_YCu/seed*/stub.json"))), 10)
        self.assertEqual(len(list(v.glob("r3/seed[0-9][0-9]/stub.json"))), 10)
        self.assertEqual(len(list(v.glob("aging/seed[0-9][0-9]/stub.json"))), 10)
        del again

    def test_finalize_stages_the_r1_run_logs_of_the_completed_attempts_and_nothing_else(self):
        s = self.s
        order = P.block_order(P.build(), 2)
        after_r1 = order[[i.id for i in order].index("s02/r1") + 1]       # block 2 fails once R1 has left its logs
        r = s.run(control={f"seed02/attempt-1/{after_r1.outdir}": "fail"})
        self.assertEqual(r.returncode, 1)
        self.assertTrue(list((s.batch / "blocks/seed02/attempt-1/r1").rglob("run-*.log")), "the failed attempt has R1 logs")
        self.ok(s.run())
        ignored = s.git("status", "--porcelain", "--ignored", "--", "results")
        self.assertIn("!! results/", ignored, "the batch directory is gitignored in this repository")
        self.ok(s.run(cmd="finalize"))
        staged = s.git("diff", "--cached", "--name-only").splitlines()
        rel = s.batch.relative_to(s.wt).as_posix()
        want = sorted(f"{rel}/blocks/seed{n:02d}/attempt-{2 if n == 2 else 1}/r1/R1a/B-{w}-s{n}-N1000-r1/attempt-1/run-20261222T000000Z.log"
                      for n in P.SEEDS for w in "ABC")
        self.assertEqual(sorted(staged), want)
        self.assertEqual(s.git("rev-parse", "HEAD"), s.commit, "finalize commits nothing")
        self.ok(s.run(cmd="finalize"))
        self.assertEqual(sorted(s.git("diff", "--cached", "--name-only").splitlines()), want, "a second finalize stages the same files")

    def test_finalize_refuses_a_staged_run_log_it_would_not_stage(self):
        s = self.s
        order = P.block_order(P.build(), 2)
        after_r1 = order[[i.id for i in order].index("s02/r1") + 1]
        self.assertEqual(s.run(control={f"seed02/attempt-1/{after_r1.outdir}": "fail"}).returncode, 1)
        self.ok(s.run())
        stray = sorted((s.batch / "blocks/seed02/attempt-1/r1").rglob("run-*.log"))[0]        # of the failed attempt
        s.git("add", "-f", "--", str(stray))
        r = s.run(cmd="finalize")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"the worktree is not the one the blocks ran on: tracked files changed: A  {stray.relative_to(s.wt)}", r.stderr)
        self.assertFalse((s.batch / "view").exists(), "nothing was linked")
        s.git("rm", "-q", "--cached", "--", str(stray))
        self.ok(s.run(cmd="finalize"))
        done = sorted((s.batch / "blocks/seed02/attempt-2/r1").rglob("run-*.log"))[0]
        done.write_text("changed after finalize staged it\n")
        self.assertIn(f"seed02 attempt-2 is not as its block left it: changed {done.relative_to(s.batch / 'blocks/seed02/attempt-2')}", s.run(cmd="finalize").stderr)

    def test_finalize_refuses_a_manifest_it_did_not_write(self):
        s, manifest = self.s, self.s.wt / "results/manifest.json"
        self.ok(s.run())
        refusal = "the worktree is not the one the blocks ran on: tracked files changed: M results/manifest.json"
        manifest.write_text('{"batch": {"dir": "results/somewhere-else"}}\n')
        for args in ((), ("--write-manifest",)):
            r = s.run(*args, cmd="finalize")
            self.assertNotEqual(r.returncode, 0, "a manifest edited before any finalize")
            self.assertIn(refusal, r.stderr)
        self.assertFalse((s.batch / "view").exists(), "nothing was linked")
        s.git("checkout", "--", "results/manifest.json")
        self.ok(s.run("--write-manifest", cmd="finalize"))
        self.ok(s.run(cmd="finalize"))
        manifest.write_text(manifest.read_text().replace(s.commit, "0" * 40))
        self.assertIn(refusal, s.run(cmd="finalize").stderr, "a manifest edited after finalize wrote it")

    def test_max_blocks_pauses_at_a_block_boundary(self):
        s = self.s
        self.ok(s.run("--max-blocks", "2"))
        self.assertEqual([bool(s.attempts(n)) for n in (1, 2, 3)], [True, True, False])
        self.assertFalse((s.batch / "readahead/end.jsonl").exists())
        self.assertIn("block seed03 has no done attempt", s.run(cmd="finalize").stderr)
        self.ok(s.run())
        self.assertEqual(s.state(10)["state"], "done")
        self.assertEqual(s.attempts(1), ["attempt-1"])
        self.assertEqual(sorted(p.name for p in (s.batch / "readahead/attempts").iterdir()), ["end-1", "start-1"], "a resume does not repeat an accepted check")


class Refusals(EntryCase):
    def refused(self, r, text):
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(text, r.stderr)
        self.assertFalse((self.s.batch / "blocks").exists(), "nothing ran")

    def test_the_main_checkout(self):
        self.s.git("checkout", "-q", "--detach", cwd=self.s.origin)
        self.refused(self.s.run(root=self.s.origin), "dedicated worktree")

    def test_another_commit(self):
        self.refused(self.s.run(commit="0" * 40), "not --commit")

    def test_a_short_sha(self):
        self.refused(self.s.run(commit=self.s.commit[:12]), "full 40-hex")

    def test_a_changed_tracked_file(self):
        with open(self.s.wt / "run_experiment.py", "a") as f:
            f.write("# edit\n")
        self.refused(self.s.run(), "uncommitted changes")

    def test_a_missing_binary(self):
        (self.s.wt / P.HARNESS_BINARIES[0]).unlink()
        self.refused(self.s.run(), "is missing")

    def test_a_failing_dry_run_stops_before_any_block(self):
        self.refused(self.s.run(control={"--seed 4 --outdir": "gatefail"}), "input gate")

    def test_a_missing_r3_input(self):
        cfg = P.r3_config()
        commit = self.s.recommit({next(f for f in P.r3_inputs(7, cfg) if f.startswith("workloads/")): None})
        r = self.s.run(commit=commit)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("input gate: s07/r3 lacks", r.stderr)

    def test_a_held_lock_is_waited_for_then_refused(self):
        holder = subprocess.Popen([str(self.s.wt / "scripts/bench_lock.sh"), "sleep", "30"], env=dict(self.s.env, BENCH_LOCK_WAIT="0"),
                                  stderr=subprocess.PIPE, text=True)
        try:
            holder.stderr.readline()
            r = self.s.run()
            self.assertEqual(r.returncode, 75)
            self.assertFalse(self.s.batch.exists())
        finally:
            holder.kill()
            holder.wait()
            holder.stderr.close()


class FrozenHotsets(EntryCase):
    """PI decision 3 of 2026-12-22: the batch runs on the hotsets the predictions used, or not at all."""
    refused = Refusals.refused

    def hotset(self):
        return next(f for f in P.r3_inputs(4, P.r3_config()) if "/work/hotset_" in f)

    def test_a_page_list_that_is_not_the_one_the_predictions_read(self):
        self.s.recommit({self.hotset(): b"another page list\n"})
        self.refused(self.s.run(), f"frozen hotsets: 1 frozen hotset file(s) differ from {H.LIST}: {self.hotset()} has sha256")

    def test_a_missing_page_list(self):
        self.s.recommit({self.hotset(): None})
        self.refused(self.s.run(), f"{self.hotset()} is missing")

    def a_frozen(self, id_="s07/C"):
        inv = next(i for i in P.build() if i.id == id_)
        return inv, sorted(H.expected(inv))[0]

    def test_a_store_file_with_other_bytes(self):
        self.s.recommit({store_file(*self.a_frozen()): b"page_number,file_offset\n7,28672\n"})
        self.refused(self.s.run(), f"frozen hotsets: 1 frozen hotset file(s) differ from {H.LIST}: {store_file(*self.a_frozen())} has sha256")

    def test_a_missing_store_file(self):
        self.s.recommit({store_file(*self.a_frozen("s02/aging")): None})
        self.refused(self.s.run(), f"frozen hotsets: 1 frozen hotset file(s) differ from {H.LIST}: {store_file(*self.a_frozen('s02/aging'))} is missing")

    def test_a_hotset_a_runner_would_read_that_the_list_does_not_freeze(self):
        for id_ in ("s05/ycsb_YCh01", "s09/aging", "s01/grace5", "s03/r3"):
            with self.subTest(id_):
                lst, (inv, f) = self.s.frozen(), self.a_frozen(id_)
                del lst["delivered"][id_][f]
                self.s.recommit({H.LIST: json.dumps(lst).encode()})
                r = self.s.run()
                self.refused(r, f"the plan's runners would read hotsets {H.LIST} does not freeze, or it freezes others: ")
                self.assertIn(f"{id_}/{f}", r.stderr)

    def test_family_a_would_not_deliver_the_prediction_path(self):
        lst, (inv, _) = self.s.frozen(), self.a_frozen("s04/A")
        name = Path(self.hotset()).name
        lst["delivered"]["s04/A"][f"work/{name}"] = hashlib.sha256(stub_hotset(inv, "work/hotset_A_ta_2d.csv")).hexdigest()
        self.s.recommit({H.LIST: json.dumps(lst).encode(), store_file(inv, "work/hotset_A_ta_2d.csv"): stub_hotset(inv, "work/hotset_A_ta_2d.csv")})
        self.refused(self.s.run(), f"as {name}, not the prediction path's")

    def test_a_list_and_a_page_list_that_agree_with_each_other_but_not_with_the_prediction_commit(self):
        lst = self.s.frozen()
        lst["prediction_path"][self.hotset()] = hashlib.sha256(b"another page list\n").hexdigest()
        self.s.recommit({self.hotset(): b"another page list\n", H.LIST: json.dumps(lst).encode()})
        self.refused(self.s.run(), f"{self.hotset()} is not the file of the prediction commit {H.PREDICTION_COMMIT[:7]}")

    def test_a_prediction_commit_this_repository_does_not_have(self):
        self.s.alternates.unlink()
        self.refused(self.s.run(), f"the prediction commit {H.PREDICTION_COMMIT} is not in this repository")

    def test_a_list_that_names_another_commit_with_the_same_page_lists(self):
        same = self.s.commit
        self.s.recommit({H.LIST: json.dumps(dict(self.s.frozen(), prediction_commit=same)).encode()})
        self.refused(self.s.run(), f"{H.LIST} names the prediction commit {same}, not {H.PREDICTION_COMMIT}")

    def test_a_list_without_a_page_list_run_r3_does_not_read(self):
        lst = self.s.frozen()
        p = f"{H.V7}/seed04/main/work/hotset_A_orig_2f_top28.csv"
        self.assertNotIn(p, P.r3_inputs(4, CFG))
        del lst["prediction_path"][p]
        self.s.recommit({H.LIST: json.dumps(lst).encode()})
        self.refused(self.s.run(), f"{H.LIST} does not list the 120 page lists of the predictions: {p}")

    def test_a_page_list_run_r3_reads_that_the_predictions_did_not(self):
        cfg = dict(CFG, plans=dict(CFG["plans"], Dump="2f_top28"))       # the predictions read top14 on C
        self.s.recommit({"config/r3_dispatch.json": json.dumps(cfg).encode()})
        self.refused(self.s.run(), f"run_r3 would read page lists the predictions did not: {H.V7}/seed01/main/work/hotset_C_orig_2f_top28.csv")

    def test_run_r3_would_not_deliver_the_prediction_path(self):
        lst, (inv, _) = self.s.frozen(), self.a_frozen("s04/r3")
        lst["delivered"]["s04/r3"]["plans/B-s04/Dump.csv"] = lst["delivered"]["s04/r3"]["plans/B-s04/union.csv"]
        self.s.recommit({H.LIST: json.dumps(lst).encode()})
        self.refused(self.s.run(), "as s04/r3/plans/B-s04/Dump.csv, not the prediction path's")

    def test_a_store_file_the_list_does_not_name(self):
        extra = H.F.store_path(hashlib.sha256(b"page_number,file_offset\n7,28672\n").hexdigest(), "").as_posix()
        self.s.recommit({extra: b"page_number,file_offset\n7,28672\n"})
        self.refused(self.s.run(), f"frozen hotsets: 1 frozen hotset file(s) differ from {H.LIST}: {extra} is not a file {H.LIST} names")

    def test_a_list_made_for_another_plan(self):
        lst = self.s.frozen()
        del lst["delivered"]["s03/K"]
        self.s.recommit({H.LIST: json.dumps(lst).encode()})
        self.refused(self.s.run(), "does not freeze, or it freezes others: s03/K")

    def test_no_list(self):
        self.s.recommit({H.LIST: None})
        self.refused(self.s.run(), f"{H.LIST} does not exist")

    def test_the_refusal_does_not_wait_for_the_lock(self):
        self.s.recommit({store_file(*self.a_frozen()): b"changed\n"})
        holder = subprocess.Popen([str(self.s.wt / "scripts/bench_lock.sh"), "sleep", "30"], env=dict(self.s.env, BENCH_LOCK_WAIT="0"),
                                  stderr=subprocess.PIPE, text=True)
        try:
            holder.stderr.readline()
            r = self.s.run()
            self.assertNotEqual(r.returncode, 75, "it waited for the lock first")
            self.refused(r, "frozen hotsets")
        finally:
            holder.kill()
            holder.wait()
            holder.stderr.close()


class DeliveredHotsets(EntryCase):
    def failed(self, control, inv, why):
        s = self.s
        r = s.run(control=control)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        rec = s.state(1)
        self.assertEqual(rec["state"], "failed")
        self.assertEqual(rec["invocations"][inv]["rc"], 0)
        self.assertIn(why, rec["invocations"][inv]["hotsets_not_frozen"][0])
        self.assertEqual(list(rec["invocations"])[-1], inv, "the block stopped there")
        self.assertFalse(s.attempts(2), "no later block started")
        self.ok(s.run())
        self.assertEqual(s.state(1, 2)["state"], "done")

    def test_another_hotset_fails_the_block(self):
        self.failed({"seed01/attempt-1/unified/main": "wronghotset"}, "s01/A", "work/hotset_A_orig_2d.csv has sha256")

    def test_a_missing_hotset_fails_the_block(self):
        self.failed({"seed01/attempt-1/ram/cap_8M": "nohotset"}, "s01/ram_8M", "work/hotset_A_orig_2d.csv was not delivered")

    def test_an_aging_run_with_another_t0_hotset_fails_the_block(self):
        self.failed({"seed01/attempt-1/aging": "wronghotset"}, "s01/aging", "work/aging_2e_YD_orig.csv has sha256")

    def test_a_run_r3_with_another_page_list_fails_the_block(self):
        self.failed({"seed01/attempt-1/r3": "wronghotset"}, "s01/r3", "plans/A-s01/Dump-Skel.csv has sha256")

    def test_a_hotset_outside_the_list_fails_the_block(self):
        self.failed({"seed01/attempt-1/ycsb/YCu": "extrahotset"}, "s01/ycsb_YCu", "seed1/learned/work/hotset_extra.csv is not a frozen hotset")

    def test_every_delivered_hotset_is_recorded_and_the_list_is_part_of_the_batch(self):
        s = self.s
        self.ok(s.run("--max-blocks", "1"))
        inv = s.state(1)["invocations"]
        want = s.frozen()["delivered"]
        for i in P.block(P.build(), 1):
            self.assertEqual(inv[i.id]["hotsets"], want.get(i.id, {}), i.id)
            self.assertEqual(bool(inv[i.id]["hotsets"]), i.runner in ("run_experiment", "ycsb", "aging", "run_r3"), i.id)
            self.assertNotIn("hotsets_not_frozen", inv[i.id])
        self.assertEqual(json.loads((s.batch / "batch.json").read_text())["hotsets_sha256"],
                         hashlib.sha256((s.wt / H.LIST).read_bytes()).hexdigest())

    def test_a_source_that_changes_between_blocks_voids_the_next_block_at_its_start(self):
        s = self.s
        self.ok(s.run("--max-blocks", "1"))
        changed = store_file(next(i for i in P.build() if i.id == "s08/B"), "work/hotset_C_orig_lp_shuf.csv")
        (s.wt / changed).write_text("changed\n")
        r = s.run()
        self.assertEqual(r.returncode, 1, "the changed file is refused before the lock")
        self.assertEqual(run_block(s, 2), "void")
        self.assertIn(f"frozen hotsets: 1 frozen hotset file(s) differ from {H.LIST}: {changed}", s.state(2)["void_reason"])
        self.assertFalse(list((s.batch / "blocks/seed02/attempt-1").rglob("stub.json")), "no invocation ran")


class CallerEnvironment(EntryCase):
    """A runner inherits the environment of the shell that starts the batch."""

    def test_a_variable_that_changes_what_a_runner_runs_stops_the_batch_before_it_starts(self):
        s = self.s
        refused = sorted(v for v, (cls, _why) in E.VARS.items() if cls == E.REFUSE)
        self.assertLessEqual({"EXPERIMENT_HARNESS", "PREAD_REPS", "ASYNC_REPS", "R1_DRY_RUN"}, set(refused))
        for var in refused:
            with self.subTest(var):
                env = dict(s.env)
                s.env[var] = "" if var == "R1_DRY_RUN" else "1"
                try:
                    r = s.run()
                finally:
                    s.env = env
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(f"final_batch.py: unset {var}: a runner would inherit it. {var}: {E.VARS[var][1]}", r.stderr)
                self.assertFalse(s.batch.exists(), "nothing ran")
        s.env.update(PREAD_REPS="1", EXPERIMENT_HARNESS="/tmp/other-build/benchmark_harness")
        self.assertIn("unset EXPERIMENT_HARNESS, PREAD_REPS: a runner would inherit them", s.run().stderr)

    def test_a_resumed_batch_is_refused_too(self):
        s = self.s
        self.ok(s.run("--max-blocks", "1"))
        s.env["R1_DRY_RUN"] = "1"
        r = s.run()
        self.assertIn("unset R1_DRY_RUN", r.stderr)
        self.assertFalse(s.attempts(2), "block 2 did not start")

    def test_a_variable_the_plan_sets_reaches_no_runner_with_the_callers_value(self):
        s = self.s
        s.env.update(SEEDS="9", R1_SEEDS="9", R1_ONLY="^nothing$")
        self.ok(s.run("--max-blocks", "1"))
        a = s.batch / "blocks/seed01/attempt-1"
        self.assertEqual(json.loads((a / "ycsb/YC/stub.json").read_text())["env"]["SEEDS"], "1")
        r1 = json.loads((a / "r1/stub.json").read_text())["env"]
        self.assertEqual((r1["R1_SEEDS"], r1["R1_ONLY"]), ("1", dict(next(i for i in P.build() if i.id == "s01/r1").env)["R1_ONLY"]))


class FinalizeOutputs(EntryCase):
    def test_finalize_refuses_a_done_block_without_an_invocations_output(self):
        s = self.s
        self.ok(s.run())
        r1a, kept = s.batch / "blocks/seed04/attempt-1/r1/R1a", s.batch / "blocks/seed04/attempt-1/r1/R1a.kept"
        r1a.rename(kept)
        r1a.mkdir()                                 # R1 ran and left no run, as its dry run does
        r = s.run(cmd="finalize")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("s04/r1 left no run directory in blocks/seed04/attempt-1/r1/R1a", r.stderr)
        r1a.rmdir()
        kept.rename(r1a)
        for outdir, inv in (("r1", "s07/r1"), ("ycsb/YCu", "s07/ycsb_YCu"), ("unified/k4092", "s07/K")):
            with self.subTest(inv):
                out = s.batch / "blocks/seed07/attempt-1" / outdir
                out.rename(out.with_name("kept"))
                r = s.run(cmd="finalize")
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(f"{inv} left no {outdir} in its done attempt blocks/seed07/attempt-1", r.stderr)
                out.with_name("kept").rename(out)
        self.assertFalse((s.batch / "view").exists(), "nothing was linked")
        fin = self.ok(s.run(cmd="finalize"))
        tops = {"unified": "final_batch", "grace": "final_grace_check", "ram": "final_ram_pressure"}
        want = {tops.get(i.outdir.split("/")[0], "final_" + i.outdir.replace("/", "_").split(".")[0]) for i in P.build() if i.runner != "check_readahead"}
        self.assertEqual(set(json.loads(fin.stdout)), want | {"final_readahead"}, "an entry for every runner of the plan")
        self.assertIn("final_r1", want)


TA, GB = P.DATABASES["ta"], P.DATABASES["1gb"]


class Databases(EntryCase):
    """Family C's two databases are gitignored: no check of the tracked files sees them change."""

    def test_the_batch_records_the_sha256_of_every_database_the_plan_reads(self):
        s = self.s
        self.ok(s.run("--max-blocks", "1"))
        self.assertEqual(s.git("status", "--porcelain", "--ignored", "--", TA), f"!! {TA}", "git ignores it")
        meta = json.loads((s.batch / "batch.json").read_text())
        self.assertEqual(meta["databases"], {db: hashlib.sha256((s.wt / db).read_bytes()).hexdigest() for db in (P.DATABASES["orig"], GB, TA)})
        st = os.stat(s.wt / TA)
        for when in ("start", "end"):
            self.assertEqual(s.state(1)[when]["databases"][TA], [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, 1])

    def test_a_database_that_changes_inside_a_block_voids_it(self):
        s, before = self.s, (self.s.wt / TA).read_bytes()
        r = s.run(control={"seed01/attempt-1/unified/layout": f"edit:{TA}"})         # family C appends to its database
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        rec = s.state(1)
        self.assertEqual(rec["state"], "void")
        self.assertIn(f"end: {TA} changed: (dev, ino, size, mtime_ns, names)", rec["void_reason"])
        self.assertEqual(rec["end"]["changed_tracked"], [], "git saw nothing")
        self.assertFalse(s.attempts(2), "no block starts after a void one")
        r = s.run()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"a database differs from batch.json: {TA} sha256 {hashlib.sha256((s.wt / TA).read_bytes()).hexdigest()} != "
                      f"{hashlib.sha256(before).hexdigest()}", r.stderr)
        self.assertEqual(s.attempts(1), ["attempt-1"], "nothing runs on the changed database")
        (s.wt / TA).write_bytes(before)             # the bytes of batch.json again, in a file with another mtime
        self.ok(s.run())
        self.assertEqual((s.state(1, 1)["state"], s.state(1, 2)["state"]), ("void", "done"))
        self.ok(s.run(cmd="finalize"))

    def test_a_database_that_changes_between_blocks_voids_the_next_block_at_its_start(self):
        s = self.s
        self.ok(s.run("--max-blocks", "1"))
        sys.path.insert(0, str(REPO / "scripts"))
        import final_batch
        as_hashed = final_batch.database_stat(s.wt)
        st = os.stat(s.wt / GB)
        os.utime(s.wt / GB, ns=(st.st_atime_ns, st.st_mtime_ns + 1))        # same size, same bytes
        self.assertEqual(run_block(s, 2, as_hashed), "void")
        self.assertIn(f"start: {GB} changed: (dev, ino, size, mtime_ns, names)", s.state(2)["void_reason"])
        self.assertFalse(list((s.batch / "blocks/seed02/attempt-1").rglob("stub.json")), "no invocation ran")
        self.ok(s.run("--max-blocks", "1"))         # a new `run` hashes the databases again: the bytes are batch.json's
        self.assertEqual(s.state(2, 2)["state"], "done")

    def test_a_blocks_check_does_not_read_a_database(self):
        """Reading one would leave it in the page cache when the block's first timed run starts."""
        sys.path.insert(0, str(REPO / "scripts"))
        import final_batch
        opened = []
        final_batch.open = lambda path, *a, **k: opened.append(Path(path).name) or open(path, *a, **k)
        try:
            state = final_batch.build_state(self.s.wt)          # what run_block compares at a block's start and end
            stats = final_batch.code_stat(self.s.wt)
        finally:
            del final_batch.open
        self.assertEqual(sorted(state["databases"]), P.databases(P.build()))
        self.assertIn("scripts/run_r3.py", stats, "the stat of the tracked files is taken, and opens none")
        self.assertEqual(sorted(opened), ["benchmark_harness", "final_batch_hotsets.json", "native_headtohead.sh", "native_headtohead_multi.sh",
                                          "run_r1.sh", "warmer"], "the binaries, the list, and the first line of the plan's scripts")

    def test_finalize_refuses_a_database_that_is_not_the_one_the_blocks_read(self):
        s = self.s
        self.ok(s.run())
        with open(s.wt / GB, "a") as f:
            f.write("a row\n")
        r = s.run(cmd="finalize")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"a database differs from batch.json: {GB} sha256", r.stderr)
        self.assertFalse((s.batch / "view").exists(), "nothing was linked")

    def test_finalize_refuses_a_done_block_whose_database_changed_between_its_two_records(self):
        s = self.s
        self.ok(s.run())
        path = s.batch / "blocks/seed05/attempt-1/block.json"
        rec = json.loads(path.read_text())
        rec["end"]["databases"][TA][3] += 1
        path.write_text(json.dumps(rec))
        r = s.run(cmd="finalize")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"seed05 attempt-1 is marked done but its end build differs: {TA} changed", r.stderr)

    def test_a_missing_database(self):
        (self.s.wt / GB).unlink()
        r = self.s.run()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"{GB} is missing; the plan's runs read it", r.stderr)
        self.assertFalse(self.s.batch.exists(), "no batch directory was made")


class OneBatchOneCommit(EntryCase):
    def test_a_batch_directory_is_not_continued_at_another_commit(self):
        s = self.s
        self.ok(s.run("--max-blocks", "1"))
        old = s.batch
        s.git("commit", "-q", "--allow-empty", "-m", "later", cwd=s.origin)
        later = s.git("rev-parse", "HEAD", cwd=s.origin)
        s.git("checkout", "-q", "--detach", later)
        r = s.run("--batch-dir", str(old), commit=later)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("another commit", r.stderr)
        self.assertEqual(sorted(p.name for p in (old / "blocks").iterdir()), ["seed01"])


class OnABranch(EntryCase):
    branch = True

    def test_a_worktree_on_a_branch(self):
        r = self.s.run()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("detached HEAD", r.stderr)


class Resume(EntryCase):
    def test_a_killed_block_is_redone_in_a_new_attempt(self):
        s = self.s
        r = s.run(control={"seed02/attempt-1/aging": "kill"})
        self.assertEqual(r.returncode, -9)
        self.assertEqual(s.state(2)["state"], "running")
        before = {p: p.read_bytes() for p in (s.batch / "blocks/seed01").rglob("*") if p.is_file()}
        partial = sorted(p for p in (s.batch / "blocks/seed02/attempt-1").rglob("stub.json"))
        self.assertTrue(partial, "some invocations of the killed block had finished")

        self.ok(s.run())
        self.assertEqual(s.state(2, 1)["state"], "interrupted")
        self.assertEqual(s.state(2, 2)["state"], "done")
        self.assertEqual(s.state(2, 2)["order"], s.state(2, 1)["order"])
        self.assertEqual(s.attempts(1), ["attempt-1"])
        self.assertEqual({p: p.read_bytes() for p in (s.batch / "blocks/seed01").rglob("*") if p.is_file()}, before,
                         "the finished block is untouched")
        self.assertEqual(sorted(p for p in (s.batch / "blocks/seed02/attempt-1").rglob("stub.json")), partial,
                         "the interrupted attempt got no new output")
        self.ok(s.run(cmd="finalize"))
        self.assertIn("attempt-2", os.readlink(s.batch / "view/unified/seed02"))
        self.assertIn("attempt-1", os.readlink(s.batch / "view/unified/seed01"))

    def test_a_failed_invocation_stops_the_batch_and_the_block_is_redone(self):
        s = self.s
        r = s.run(control={"seed01/attempt-1/r3": "fail"})
        self.assertEqual(r.returncode, 1)
        self.assertEqual(s.state(1)["state"], "failed")
        self.assertEqual(s.state(1)["invocations"]["s01/r3"]["rc"], 1)
        self.assertFalse(s.attempts(2))
        self.ok(s.run())
        self.assertEqual(s.state(1, 2)["state"], "done")


class VoidBlocks(EntryCase):
    def test_a_binary_that_changes_inside_a_block_voids_it(self):
        s = self.s
        r = s.run(control={"seed03/attempt-1/r1": "mutate"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        rec = s.state(3)
        self.assertEqual(rec["state"], "void")
        self.assertIn("end: pipeline/engine/benchmark_harness/benchmark_harness sha256", rec["void_reason"])
        self.assertEqual(len(rec["invocations"]), len(rec["order"]), "the block ran to its end check")
        self.assertFalse(s.attempts(4), "no block starts after a void one")
        self.assertNotEqual(s.run(cmd="finalize").returncode, 0)

        r = s.run()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("the build differs from batch.json", r.stderr)
        self.assertEqual(s.attempts(3), ["attempt-1"])

        s.build()
        self.ok(s.run())
        self.assertEqual(s.state(3, 2)["state"], "done")
        self.assertEqual(s.state(3, 1)["state"], "void")
        self.ok(s.run(cmd="finalize"))
        links = [os.readlink(p) for p in (s.batch / "view").rglob("*") if p.is_symlink()]
        self.assertFalse([l for l in links if "seed03/attempt-1" in l], "a void attempt is never linked")
        self.assertTrue([l for l in links if "seed03/attempt-2" in l])

    def test_a_head_that_moves_inside_a_block_voids_it(self):
        s = self.s
        r = s.run(control={"seed01/attempt-1/aging": "commit"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(s.state(1)["state"], "void")
        self.assertIn("end: HEAD", s.state(1)["void_reason"])
        r = s.run()
        self.assertIn("not --commit", r.stderr)
        self.assertEqual(s.attempts(1), ["attempt-1"])

    PAGE_LIST = f"{H.V7}/seed01/main/work/hotset_A_orig_2f_slru.csv"

    def test_a_tracked_file_that_changes_inside_a_block_voids_it(self):
        s = self.s
        r = s.run(control={"seed01/attempt-1/r3": f"edit:{self.PAGE_LIST}"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        rec = s.state(1)
        self.assertEqual(rec["state"], "void")
        self.assertIn(f"end: tracked files changed: M {self.PAGE_LIST}", rec["void_reason"])
        self.assertEqual(rec["start"]["changed_tracked"], [])
        self.assertFalse(s.attempts(2), "no block starts after a void one")
        self.assertNotEqual(s.run().returncode, 0)
        self.assertEqual(s.attempts(1), ["attempt-1"], "nothing runs while the file is changed")
        s.git("checkout", "--", self.PAGE_LIST)
        self.ok(s.run())
        self.assertEqual((s.state(1, 1)["state"], s.state(1, 2)["state"]), ("void", "done"))
        self.ok(s.run(cmd="finalize"))
        self.assertIn("attempt-2", os.readlink(s.batch / "view/r3/seed01"))

    def test_a_hotset_list_that_changes_inside_a_block_voids_it(self):
        s = self.s
        r = s.run(control={"seed01/attempt-1/r1": "relist"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        rec, meta = s.state(1), json.loads((s.batch / "batch.json").read_text())
        self.assertEqual(rec["state"], "void")
        self.assertIn(f"end: {H.LIST} sha256 {hashlib.sha256((s.wt / H.LIST).read_bytes()).hexdigest()} != {meta['hotsets_sha256']}", rec["void_reason"])
        self.assertEqual(rec["start"]["hotsets_sha256"], meta["hotsets_sha256"])
        self.assertFalse(s.attempts(2), "block 2 did not run on the rewritten list")
        self.assertNotEqual(s.run(cmd="finalize").returncode, 0)

    def run_block(self, seed):
        return run_block(self.s, seed)

    def test_a_hotset_list_that_changes_between_blocks_voids_the_next_block_at_its_start(self):
        s = self.s
        self.ok(s.run("--max-blocks", "1"))
        lst = s.frozen()
        b, shuf, srt = lst["delivered"]["s02/B"], "work/hotset_A_orig_lp_shuf.csv", "work/hotset_A_orig_lp_sorted.csv"
        b[shuf], b[srt] = b[srt], b[shuf]          # the list and the store still agree: the hotset check passes
        (s.wt / H.LIST).write_text(json.dumps(lst))
        self.assertEqual(self.run_block(2), "void")
        self.assertIn(f"start: {H.LIST} sha256", s.state(2)["void_reason"])
        self.assertNotIn("frozen hotsets", s.state(2)["void_reason"])
        self.assertFalse(list((s.batch / "blocks/seed02/attempt-1").rglob("stub.json")), "no invocation ran")

    def test_a_tracked_file_that_changes_between_blocks_voids_the_next_block_at_its_start(self):
        s = self.s
        self.ok(s.run("--max-blocks", "1"))
        with open(s.wt / "run_experiment.py", "a") as f:
            f.write("# edit\n")
        self.assertEqual(self.run_block(2), "void")
        self.assertIn("start: tracked files changed: M run_experiment.py", s.state(2)["void_reason"])
        self.assertFalse(list((s.batch / "blocks/seed02/attempt-1").rglob("stub.json")), "no invocation ran")

    def test_finalize_refuses_a_worktree_that_is_not_the_one_the_blocks_ran_on(self):
        s = self.s
        self.ok(s.run())
        with open(s.wt / self.PAGE_LIST, "a") as f:
            f.write("999999,4095995904\n")
        r = s.run(cmd="finalize")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"the worktree is not the one the blocks ran on: tracked files changed: M {self.PAGE_LIST}", r.stderr)
        self.assertFalse((s.batch / "view").exists(), "nothing was linked")
        s.git("checkout", "--", self.PAGE_LIST)
        (s.wt / "run_extra.py").write_text("# a file finalize did not stage\n")
        s.git("add", "run_extra.py")
        self.assertIn("the worktree is not the one the blocks ran on: tracked files changed: A  run_extra.py", s.run(cmd="finalize").stderr)
        s.git("rm", "-q", "--cached", "run_extra.py")
        (s.wt / H.LIST).write_text(json.dumps(s.frozen()) + "\n")
        r = s.run(cmd="finalize")
        self.assertIn(f"the worktree is not the one the blocks ran on: {H.LIST} sha256", r.stderr)
        self.assertFalse((s.batch / "view").exists(), "nothing was linked")

    FLAGS = {"--assume-unchanged": "--no-assume-unchanged", "--skip-worktree": "--no-skip-worktree"}

    def test_a_tracked_file_hidden_from_git_status_is_refused_and_voids_a_block(self):
        """With either flag on its index entry, `git status` says nothing about a file whatever its bytes."""
        s, hidden = self.s, "git does not compare these tracked files with the commit (assume-unchanged or skip-worktree): scripts/run_r3.py"
        for n, (flag, undo) in enumerate(self.FLAGS.items(), 1):
            with self.subTest(flag):
                s.git("update-index", flag, "scripts/run_r3.py")
                with open(s.wt / "scripts/run_r3.py", "a") as f:
                    f.write("# edit\n")
                self.assertEqual(s.git("status", "--porcelain", "--untracked-files=no"), "", "git does not see the change")
                r = s.run("--max-blocks", "1")
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(hidden, r.stderr)
                self.assertEqual(len(s.attempts(n)), 0, "nothing ran")
                self.assertEqual(s.batch.exists(), n > 1, "the first refusal comes before the batch directory is made")
                self.assertEqual(self.run_block(n), "void") if n > 1 else None
                s.git("update-index", undo, "scripts/run_r3.py")
                s.git("checkout", "--", "scripts/run_r3.py")
                self.ok(s.run("--max-blocks", "1"))
        self.assertIn(f"start: {hidden}", s.state(2, 1)["void_reason"])
        self.assertEqual(s.state(2, 2)["state"], "done")

    def test_a_tracked_file_hidden_from_git_status_inside_a_block_voids_it(self):
        s = self.s
        r = s.run(control={"seed01/attempt-1/r3": "hide:scripts/run_r3.py"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(s.git("status", "--porcelain", "--untracked-files=no"), "", "git does not see the change")
        self.assertIn("end: git does not compare these tracked files with the commit (assume-unchanged or skip-worktree): scripts/run_r3.py",
                      s.state(1)["void_reason"])
        self.assertEqual(s.state(1)["start"]["hidden_tracked"], [])
        self.assertNotEqual(s.run(cmd="finalize").returncode, 0)

    def test_a_binary_that_changes_between_blocks_voids_the_next_block_at_its_start(self):
        s = self.s
        self.ok(s.run("--max-blocks", "1"))
        with open(s.wt / P.HARNESS_BINARIES[1], "a") as f:
            f.write("changed\n")
        self.assertEqual(run_block(s, 2), "void")
        self.assertIn("start: pipeline/engine/prefetch_warmer/src/warmer sha256", s.state(2)["void_reason"])
        self.assertFalse(list((s.batch / "blocks/seed02/attempt-1").rglob("stub.json")), "no invocation ran")


if __name__ == "__main__":
    unittest.main()
