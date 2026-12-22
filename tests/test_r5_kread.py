"""R5 (review point 5): the kread op, its traces, its hot leaves and its batch plan.

The harness tests run the built binary on a small database with the reference schema, with no
cache reset; they read rows and record lines, never a latency. They skip without the binary.

Run: python3 -m unittest tests.test_r5_kread
"""
import contextlib
import csv
import hashlib
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "tools"), str(REPO / "scripts")]
import final_batch  # noqa: E402
import final_batch_plan as FP  # noqa: E402
import frozen_hotsets as F  # noqa: E402
import gen_kread_workloads as G  # noqa: E402
import r5_batch_hotsets as RH  # noqa: E402
import r5_batch_plan as RP  # noqa: E402

HARNESS = REPO / "pipeline/engine/benchmark_harness/benchmark_harness"
GEN_HOTLEAVES = REPO / "strategies/access/runs/gen_hotleaves.py"
ROWS = 5000


def make_db(path, k2_index=True):
    """The reference schema (deployment/openwhisk/tests/_fixture.py) with the reference database's
    indexes and its k2 = printf('tag_%06d', id)."""
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, k1 TEXT NOT NULL, k2 TEXT NOT NULL, payload BLOB NOT NULL)")
    con.executemany("INSERT INTO items VALUES (?, ?, ?, ?)",
                    [(i, "group_%04d" % (i % 1000), "tag_%06d" % i, b"P%06d" % i + bytes(93)) for i in range(1, ROWS + 1)])
    con.execute("CREATE INDEX idx_items_k1 ON items(k1)")
    if k2_index:
        con.execute("CREATE INDEX idx_items_k2 ON items(k2)")
    con.commit()
    con.close()


def separator_id(path):
    """An id whose k2 is a separator of idx_items_k2's root, so it lives only in that interior cell."""
    con = sqlite3.connect(path)
    root = con.execute("SELECT rootpage FROM sqlite_schema WHERE name = 'idx_items_k2'").fetchone()[0]
    page = con.execute("SELECT data FROM sqlite_dbpage WHERE pgno = ?", (root,)).fetchone()[0]
    con.close()
    assert page[0] == 2, "the fixture's idx_items_k2 root is an interior page"
    cell = (page[12] << 8) | page[13]
    hdr, serial = page[cell + 5], page[cell + 6]                 # one-byte varints: short text keys
    return int(page[cell + 5 + hdr: cell + 5 + hdr + (serial - 13) // 2].decode()[4:])


@unittest.skipUnless(HARNESS.is_file(), "the harness is not built")
class Harness(unittest.TestCase):
    def run_harness(self, lines, k2_index=True, extra=()):
        d = Path(self.enterContext(tempfile.TemporaryDirectory(dir=REPO / "tests")))
        make_db(d / "t.db", k2_index)
        (d / "w.txt").write_text("".join(f"{line}\n" for line in lines))
        r = subprocess.run([str(HARNESS), "--db", str(d / "t.db"), "--workload", str(d / "w.txt"), "--output", str(d / "ops.csv"),
                            "--record-dir", str(d / "rec"), "--cold-advice", "none", "--readonly", "--require-read-first", *extra],
                           capture_output=True, text=True)
        ops = list(csv.DictReader((d / "ops.csv").read_text().splitlines())) if (d / "ops.csv").is_file() and r.returncode == 0 else []
        record = "".join(p.read_text() for p in sorted((d / "rec").rglob("*")) if p.is_file()) if (d / "rec").is_dir() else ""
        return r, ops, record

    def test_a_hit_returns_its_row_and_a_miss_returns_none(self):
        r, ops, _ = self.run_harness(["kread 1", f"kread {ROWS}", f"kread {ROWS + 1}", "kread 0", "kread 4000", "read 4000"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([(o["op_type"], o["target_id"], o["rows_returned"], o["bytes_returned"]) for o in ops],
                         [("kread", "1", "1", "100"), ("kread", str(ROWS), "1", "100"), ("kread", str(ROWS + 1), "0", "0"),
                          ("kread", "0", "0", "0"), ("kread", "4000", "1", "100"), ("read", "4000", "1", "100")])

    def test_the_path_counts_the_index_and_only_a_hit_counts_the_table(self):
        def path(lines):
            r, _, record = self.run_harness(lines)
            self.assertEqual(r.returncode, 0, r.stderr)
            if "layer_map unavailable" in record:
                self.skipTest("no O_DIRECT on this file system")
            lm = dict(f.split("=") for f in next(ln for ln in record.splitlines() if ln.startswith("layer_map ")).split() if "=" in f)
            kp = [ln for ln in record.splitlines() if ln.startswith("kread_path ")]
            return int(lm["path_interior"]), int(lm["path_leaf"]), dict(f.split("=") for f in kp[0].split() if "=" in f) if kp else None
        self.assertEqual(path(["read 4000"]), (1, 1, None))                 # items root and one leaf; no kread line
        interior, leaf, kp = path(["kread 4000"])
        self.assertEqual((interior, leaf), (2, 2))                          # both roots, one leaf of each tree
        self.assertEqual((kp["k2_interior"], kp["k2_leaf"], kp["items_interior"], kp["items_leaf"], kp["max_rowid"]), ("1", "1", "1", "1", str(ROWS)))
        interior, leaf, kp = path([f"kread {ROWS + 7}"])
        self.assertEqual((interior, leaf, kp["items_interior"], kp["items_leaf"]), (1, 1, "0", "0"))    # a miss stops in the index

    def test_a_separator_key_also_counts_the_leaf_the_next_step_reads(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory(dir=REPO / "tests")))
        make_db(d / "t.db")
        sep = separator_id(d / "t.db")
        r, _, record = self.run_harness([f"kread {sep}"])
        self.assertEqual(r.returncode, 0, r.stderr)
        kp = dict(f.split("=") for f in next(ln for ln in record.splitlines() if ln.startswith("kread_path ")).split() if "=" in f)
        self.assertEqual((kp["k2_interior"], kp["k2_leaf"]), ("1", "2"), f"kread {sep}: root, the leaf left of it and the next leaf")

    def test_the_layer_map_leaves_no_page_off_the_path_resident(self):
        import ctypes, mmap, os, struct
        d = Path(self.enterContext(tempfile.TemporaryDirectory(dir=REPO / "tests")))
        db = d / "t.db"
        make_db(db)
        (d / "w.txt").write_text("kread 1\n")
        data = db.read_bytes()
        last = struct.unpack(">I", data[4096 + 8: 4096 + 12])[0]       # items root is page 2; its right child
        self.assertEqual(data[(last - 1) * 4096], 13, "the fixture's items tree has two levels")

        def resident(page):
            fd = os.open(db, os.O_RDONLY)
            try:
                m = mmap.mmap(fd, len(data), flags=mmap.MAP_PRIVATE, prot=mmap.PROT_READ | mmap.PROT_WRITE)
                buf = (ctypes.c_char * 1).from_buffer(m)
                vec = (ctypes.c_ubyte * (len(data) // 4096))()
                rc = ctypes.CDLL("libc.so.6").mincore(ctypes.c_void_p(ctypes.addressof(buf)), ctypes.c_size_t(len(data)), vec)
                del buf
                m.close()
                self.assertEqual(rc, 0)
                return vec[page - 1] & 1
            finally:
                os.close(fd)

        fd = os.open(db, os.O_RDONLY)
        os.fsync(fd)
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        os.close(fd)
        if resident(last):
            self.skipTest("the page cache kept the fixture after POSIX_FADV_DONTNEED")
        r = subprocess.run([str(HARNESS), "--db", str(db), "--workload", str(d / "w.txt"), "--output", str(d / "ops.csv"),
                            "--record-dir", str(d / "rec"), "--cold-advice", "none", "--readonly"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(resident(last), 0, "a kread of id 1 left items' rightmost leaf resident")

    def test_kread_stops_without_the_index(self):
        r, _, _ = self.run_harness(["kread 1"], k2_index=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("idx_items_k2", r.stderr)

    def test_a_rowid_workload_runs_without_the_index(self):
        r, ops, record = self.run_harness(["read 1"], k2_index=False)
        self.assertEqual((r.returncode, ops[0]["rows_returned"]), (0, "1"), r.stderr)
        self.assertNotIn("kread_path", record)

    def test_the_pager_probe_refuses_a_kread(self):
        r, _, _ = self.run_harness(["kread 1"], extra=("--mmap-size", "0"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("rowid-only", r.stderr)


class Traces(unittest.TestCase):
    def test_every_read_becomes_a_kread_of_the_same_id(self):
        self.assertEqual(G.convert(b"read 5\nread 609999\n"), b"kread 5\nkread 609999\n")

    def test_any_other_line_is_refused(self):
        for bad in (b"read 5\nscan 5 10\n", b"update 5\n", b"read 5\n\n", b"read 5", b"kread 5\n", b"read  5\n", b""):
            with self.assertRaises(ValueError, msg=bad):
                G.convert(bad)

    def test_a_rerun_writes_the_same_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "workloads").mkdir()
            for w in G.WORKLOADS:
                for s in G.SEEDS:
                    (Path(d) / f"workloads/workload_{w}_{s}.txt").write_text(f"read {s}\nread {ord(w)}\n")
            snaps = []
            for _ in range(2):
                with contextlib.redirect_stdout(io.StringIO()):
                    G.main([], root=d)
                snaps.append({p.name: p.read_bytes() for p in sorted((Path(d) / "workloads").iterdir())})
            self.assertEqual(snaps[0], snaps[1])
            self.assertEqual(len(snaps[0]), 61)
            G.main(["--check"], root=d)
            (Path(d) / "workloads/workload_b_idx_3.txt").write_text("kread 1\n")
            with self.assertRaises(SystemExit):
                G.main(["--check"], root=d)

    def test_the_committed_traces_are_the_generator_s(self):
        for path, data in G.outputs(REPO).items():
            self.assertEqual(hashlib.sha256((REPO / path).read_bytes()).hexdigest(), hashlib.sha256(data).hexdigest(), path)


class HotLeaves(unittest.TestCase):
    def test_a_kread_counts_its_index_leaf_and_a_hit_its_table_leaf(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            make_db(d / "t.db")
            con = sqlite3.connect(d / "t.db")
            try:
                pages = con.execute("SELECT pageno, name, pagetype FROM dbstat").fetchall()
            except sqlite3.OperationalError:
                self.skipTest("this Python's SQLite has no dbstat")
            data = {pn: con.execute("SELECT data FROM sqlite_dbpage WHERE pgno = ?", (pn,)).fetchone()[0] for pn, _, _ in pages}
            last_k2 = con.execute("SELECT pageno FROM dbstat WHERE name = 'idx_items_k2' AND pagetype = 'leaf' ORDER BY path DESC").fetchone()[0]
            con.close()
            holds = lambda name, needle: [pn for pn, n, t in pages if n == name and t == "leaf" and needle in data[pn]]  # noqa: E731
            k2_leaf, items_leaf = holds("idx_items_k2", b"tag_002000"), holds("items", b"P002000")
            self.assertEqual((len(k2_leaf), len(items_leaf)), (1, 1))
            (d / "classify.csv").write_text("page_number,page_type,file_offset\n" + "".join(
                f"{pn},{'interior' if t == 'internal' else 'leaf'}_{'table' if n == 'items' else 'index'},{(pn - 1) * 4096}\n" for pn, n, t in pages))
            (d / "hot.csv").write_text("page_number,is_resident\n" + "".join(f"{pn},0\n" for pn, _, _ in pages))
            # 9 misses beyond the last key, 5 hits of one row, 1 hit of another
            (d / "w.txt").write_text(f"kread {ROWS + 9}\n" * 9 + "kread 2000\n" * 5 + "kread 1\n")

            def top(k):
                subprocess.run([sys.executable, str(GEN_HOTLEAVES), str(d / "t.db"), str(d / "classify.csv"), str(d / "hot.csv"),
                                str(d / "w.txt"), str(k), str(d / "out.csv")], check=True, capture_output=True)
                return {int(r["page_number"]) for r in csv.DictReader((d / "out.csv").read_text().splitlines()) if r["is_resident"] == "1"}
            self.assertEqual(top(1), {last_k2})
            self.assertEqual(top(3), {last_k2, k2_leaf[0], items_leaf[0]})

    def test_a_separator_key_counts_both_index_leaves_it_reads(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            make_db(d / "t.db")
            sep = separator_id(d / "t.db")
            con = sqlite3.connect(d / "t.db")
            pages = con.execute("SELECT pageno, name, pagetype FROM dbstat").fetchall()
            data = {pn: con.execute("SELECT data FROM sqlite_dbpage WHERE pgno = ?", (pn,)).fetchone()[0] for pn, _, _ in pages}
            con.close()
            holds = lambda name, needle: [pn for pn, n, t in pages if n == name and t == "leaf" and needle in data[pn]]  # noqa: E731
            left, right = holds("idx_items_k2", b"tag_%06d" % (sep - 1)), holds("idx_items_k2", b"tag_%06d" % (sep + 1))
            items_leaf = holds("items", b"P%06d" % sep)
            self.assertEqual((len(left), len(right), len(items_leaf), holds("idx_items_k2", b"tag_%06d" % sep)), (1, 1, 1, []))
            (d / "classify.csv").write_text("page_number,page_type,file_offset\n" + "".join(
                f"{pn},{'interior' if t == 'internal' else 'leaf'}_{'table' if n == 'items' else 'index'},{(pn - 1) * 4096}\n" for pn, n, t in pages))
            (d / "hot.csv").write_text("page_number,is_resident\n" + "".join(f"{pn},0\n" for pn, _, _ in pages))
            (d / "w.txt").write_text(f"kread {sep}\n" * 3 + "kread 1\n")
            subprocess.run([sys.executable, str(GEN_HOTLEAVES), str(d / "t.db"), str(d / "classify.csv"), str(d / "hot.csv"),
                            str(d / "w.txt"), "3", str(d / "out.csv")], check=True, capture_output=True)
            top = {int(r["page_number"]) for r in csv.DictReader((d / "out.csv").read_text().splitlines()) if r["is_resident"] == "1"}
            self.assertEqual(top, {left[0], right[0], items_leaf[0]})


class Plan(unittest.TestCase):
    def setUp(self):
        self.plan = RP.build()
        self.blocks = [i for i in self.plan if i.runner == "run_experiment"]

    def test_ten_blocks_of_one_runner_call_between_two_readahead_checks(self):
        self.assertEqual([i.block for i in self.plan], ["start", *range(1, 11), "end"])
        self.assertEqual(self.blocks[2].argv, (
            "python3", "run_experiment.py", "run", "--seed", "3", "--outdir", "{out}", "--cpu", "10", "--db", "orig",
            "--workload", "A,B,C,A_idx,B_idx,C_idx", "--strategy", "2d,2e_K10,2f_slru", "--pread-reps", "0", "--async-reps", "10",
            "--async-win-reps", "10", "--baseline-reps", "10", "--discard-records"))

    def test_cells_per_block(self):
        for inv in self.blocks:
            kept = {(c.workload, c.strategy, c.arm): c.reps for c in inv.cells if c.reps}
            self.assertEqual(set(kept), {(w, s, a) for w in ("A", "B", "C", "A_idx", "B_idx", "C_idx")
                                         for s, arms in (("baseline", ("baseline",)), ("2d", ("async", "async_win")),
                                                         ("2e_K10", ("async", "async_win")), ("2f_slru", ("async", "async_win"))) for a in arms})
            self.assertEqual(set(kept.values()), {10})
            self.assertEqual(sum(c.runs for c in inv.cells), 480)           # 420 kept, 42 warmups, 18 pread warmups
            self.assertEqual({(c.db, c.setting, c.seed) for c in inv.cells}, {("orig", "", inv.block)})

    def test_the_summary_counts_the_runs(self):
        rows = {label: runs for label, runs, _ in RP.durations(self.plan)}
        self.assertEqual(rows, {"check_readahead": 2, "R5": 4800, "total": 4802})

    def test_it_is_another_batch_than_the_final_one(self):
        final = FP.build()
        self.assertNotEqual(RP.ORDER_SEED, FP.ORDER_SEED)
        self.assertNotEqual(RP.plan_hash(self.plan), FP.plan_hash(final))
        self.assertEqual(RP.databases(self.plan), ["pipeline/preparation/layout_rewriter/runs/test.db"])
        # a runner finds its hotset list by the invocation id
        self.assertEqual({F.batch_files(i.id) for i in self.blocks}, {(F.R5_LIST, F.R5_STORE)})
        self.assertEqual({F.batch_files(i.id) for i in final}, {(F.LIST, F.STORE)})

    def test_the_traces_of_every_block_exist(self):
        for s in RP.SEEDS:
            for w in RP.ROWID + RP.INDEX:
                self.assertTrue((REPO / f"workloads/workload_{w.lower()}_{s}.txt").is_file(), (w, s))


class Hotsets(unittest.TestCase):
    def test_the_batch_cannot_start_on_the_empty_list(self):
        with self.assertRaisesRegex(RH.HotsetError, "does not freeze"):
            RH.check_inputs(RP.build(), REPO)

    def test_a_list_and_store_that_cover_the_plan_pass_and_a_stray_or_changed_file_does_not(self):
        plan = RP.build()
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "config").mkdir()
            (d / RH.STORE).mkdir(parents=True)
            blob = b"page_number,file_offset\n2,4096\n"
            digest = hashlib.sha256(blob).hexdigest()
            (d / RH.STORE / f"{digest}.csv").write_bytes(blob)
            lst = {"delivered": {i.id: {f: digest for f in RH.expected(i)} for i in plan if RH.frozen(i)}}
            (d / RH.LIST).write_text(json.dumps(lst))
            self.assertEqual(len(lst["delivered"]), 10)
            self.assertEqual(len(lst["delivered"]["r5/s01/main"]), 6 * 3 + 1)        # 18 hotsets and the baseline's reference list
            self.assertEqual(RH.check_inputs(plan, d), lst)
            (d / RH.STORE / "other.csv").write_bytes(blob)
            with self.assertRaisesRegex(RH.HotsetError, "not a file"):
                RH.check_inputs(plan, d)
            (d / RH.STORE / "other.csv").unlink()
            (d / RH.STORE / f"{digest}.csv").write_bytes(blob + b"3,8192\n")
            with self.assertRaisesRegex(RH.HotsetError, "has sha256"):
                RH.check_inputs(plan, d)


class Entry(unittest.TestCase):
    def setUp(self):
        self.saved = final_batch.P, final_batch.H, final_batch.DIR_PREFIX

    def tearDown(self):
        final_batch.P, final_batch.H, final_batch.DIR_PREFIX = self.saved

    def test_plan_r5_selects_the_r5_plan_and_hotsets_and_has_no_finalize(self):
        final_batch.select_plan("final")
        self.assertIs(final_batch.P, FP)
        final_batch.select_plan("r5")
        self.assertEqual((final_batch.P, final_batch.H, final_batch.DIR_PREFIX), (RP, RH, "r5"))
        self.assertEqual(final_batch.hotset_files(REPO), [REPO / RH.LIST])
        with self.assertRaisesRegex(final_batch.Refused, "no finalize"):
            final_batch.cmd_finalize(None)


if __name__ == "__main__":
    unittest.main()
