"""config/final_batch_hotsets.json and hotsets/final_batch, the frozen hotsets of the final batch
(PI decisions of 2026-12-22).

The committed list: its prediction-path files are the 120 the held-out predictions read, each
with the sha256 of `git show 17927e6:<path>`, and are tracked here with those bytes; run_r3 reads only such
files; every hotset file a runner of the plan writes has its entry, run_r3's page lists included, and each
entry's bytes are a tracked store file named by its sha256; a delivered hotset that unified_v7 committed has
unified_v7's bytes; the K40 and K92 inputs are the committed ones. Where the gitignored per-seed
inputs are on this machine, one block is rebuilt with the runners' code and compared with the
list and the store. scripts/final_batch.py's use of the list is in tests.test_final_batch_entry,
the runners' in tests.test_frozen_hotsets.

Run: python3 -m unittest tests.test_final_batch_hotsets
"""
import collections
import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import final_batch_hotsets as H  # noqa: E402
import final_batch_plan as P  # noqa: E402

PLAN = P.build()
LST = H.load()


def tracked(paths):
    out = subprocess.run(["git", "-C", str(REPO), "ls-files", "--", *paths], capture_output=True, text=True, check=True).stdout
    return set(out.splitlines())


class PredictionPath(unittest.TestCase):
    def test_it_is_120_files_with_the_sha256_of_the_prediction_commit(self):
        audit = LST["prediction_path"]
        self.assertEqual(LST["prediction_commit"], "17927e6c31360c811a58095c2383549dcce064b8")
        self.assertEqual(H.PREDICTION_COMMIT, LST["prediction_commit"], "generate writes the list for this commit")
        self.assertEqual(len(audit), 120)
        for p, digest in audit.items():
            blob = subprocess.run(["git", "-C", str(REPO), "show", f"{LST['prediction_commit']}:{p}"], capture_output=True, check=True).stdout
            self.assertEqual(hashlib.sha256(blob).hexdigest(), digest, p)
        per_seed = collections.Counter(p.split("/")[2] for p in audit)
        self.assertEqual(per_seed, {f"seed{s:02d}": 12 for s in P.SEEDS})
        self.assertTrue(all(p.startswith(f"{H.V7}/seed") and "/main/work/hotset_" in p for p in audit))

    def test_every_file_is_tracked_here_with_those_bytes(self):
        audit = LST["prediction_path"]
        self.assertEqual(tracked(audit), set(audit))
        self.assertEqual({p: H.sha256(REPO / p) for p in audit}, audit)

    def test_run_r3_reads_only_prediction_path_page_lists(self):
        r3 = H.r3_hotsets(PLAN)
        self.assertEqual(len(r3), 90)
        self.assertLessEqual(set(r3), set(LST["prediction_path"]))


class PinnedPredictions(unittest.TestCase):
    """The list cannot narrow or move the prediction path: check_inputs compares it with the commit
    and the 120 paths fixed in the tool, not with the list's own fields."""
    def check_with(self, edit):
        import copy
        lst = copy.deepcopy(LST)
        edit(lst)
        load = H.load
        H.load = lambda root=None: lst
        try:
            with self.assertRaises(H.HotsetError) as e:
                H.check_inputs(PLAN)
        finally:
            H.load = load
        return str(e.exception)

    def test_the_list_on_disk_passes(self):
        self.assertEqual(H.check_inputs(PLAN)["prediction_commit"], H.PREDICTION_COMMIT)

    def test_a_list_that_drops_a_page_list_family_a_does_not_read_from_r3_is_refused(self):
        p = "results/unified_v7/seed01/main/work/hotset_A_orig_2f_top28.csv"
        self.assertNotIn(p, H.r3_hotsets(PLAN))
        self.assertIn("120 page lists", self.check_with(lambda l: l["prediction_path"].pop(p)))

    def test_a_list_that_names_another_prediction_commit_is_refused(self):
        self.assertIn("prediction commit", self.check_with(lambda l: l.update(prediction_commit="6eb7022")))


class Delivered(unittest.TestCase):
    def test_every_invocation_that_delivers_hotsets_has_its_cells(self):
        want = {i.id: i for i in PLAN if H.frozen(i)}
        self.assertEqual(set(LST["delivered"]), set(want))
        self.assertEqual({i.runner for i in PLAN if not H.frozen(i)}, {"run_r1", "check_readahead"})
        for id_, inv in want.items():
            self.assertEqual(set(LST["delivered"][id_]), H.expected(inv), id_)
            if inv.runner == "run_r3":
                self.assertEqual(set(LST["delivered"][id_]), {f"plans/{w}-s{inv.block:02d}/{n}.csv" for w in "ABC"
                                                              for n in ("Skel", "Skel+10", "Dump", "Dump-Skel", "union")})
                continue
            cells = {(c.workload, c.db, c.strategy) for c in inv.cells if c.strategy != "baseline"}
            if inv.runner == "aging":
                self.assertEqual(set(LST["delivered"][id_]), {f"work/aging_{k}_{w}_orig.csv" for k in ("2e", "l92") for w in ("YD", "YE")})
                continue
            names = collections.Counter(Path(f).name for f in LST["delivered"][id_] if not Path(f).name.startswith("refhotset_"))
            self.assertEqual(names, {f"hotset_{w}_{db}_{s}.csv": 1 for w, db, s in cells}, id_)
            refs = collections.Counter(f for f in LST["delivered"][id_] if Path(f).name.startswith("refhotset_"))
            lead = f"seed{inv.block}/main/" if inv.runner == "ycsb" else ""
            self.assertEqual(refs, {f"{lead}work/refhotset_{c.db}.csv": 1 for c in inv.cells if c.strategy == "baseline"}, id_)
        self.assertEqual(sum(map(len, LST["delivered"].values())), 1961 + 150)

    def test_the_store_holds_every_listed_hotset_and_nothing_else(self):
        digests = {d for files in LST["delivered"].values() for d in files.values()}
        store = {p.name: p for p in (REPO / H.STORE).iterdir()}
        self.assertEqual(set(store), {f"{d}.csv" for d in digests})
        self.assertEqual(tracked([H.STORE]), {f"{H.STORE}/{n}" for n in store})
        for name, path in store.items():
            self.assertEqual(H.sha256(path) + ".csv", name)

    def test_the_aging_t0_hotsets_are_one_set_per_seed_and_workload(self):
        l92 = {LST["delivered"][f"s{s:02d}/aging"][f"work/aging_l92_{w}_orig.csv"] for s in P.SEEDS for w in P.AGING_WORKLOADS}
        self.assertEqual(l92, {LST["delivered"]["s01/A"]["work/hotset_A_orig_layers_92.csv"]}, "layers_92 is structural")
        k10 = [LST["delivered"][f"s{s:02d}/aging"][f"work/aging_2e_{w}_orig.csv"] for s in P.SEEDS for w in P.AGING_WORKLOADS]
        self.assertEqual(len(set(k10)), 20)
        for s in P.SEEDS:
            self.assertIn("by churn._build_t0_hotsets from this seed's probe_0", LST["reference"][f"s{s:02d}/aging"])

    def test_the_unified_families_deliver_what_unified_v7_delivered(self):
        """Against the unified_v7 work/ files committed here; the list's maker compared all of them."""
        n = 0
        for inv in PLAN:
            if inv.runner != "run_experiment":
                continue
            fam = inv.outdir.split("/")[1] if inv.outdir.startswith("unified/") else "main"
            if fam == "k4092":
                self.assertIn("unified_v7 has no K40 or K92 cells", LST["reference"][inv.id])
                continue
            self.assertEqual(LST["reference"][inv.id], f"byte-identical to {H.V7}/seed{inv.block:02d}/{fam}/work")
            for rel, digest in LST["delivered"][inv.id].items():
                v7 = REPO / H.V7 / f"seed{inv.block:02d}" / fam / "work" / Path(rel).name
                if v7.is_file():
                    self.assertEqual(H.sha256(v7), digest, f"{inv.id} {rel}")
                    n += 1
        self.assertGreaterEqual(n, 270)

    def test_the_prediction_path_files_are_what_family_a_delivers(self):
        for path, digest in LST["prediction_path"].items():
            seed = int(path.split("/")[2][4:])
            self.assertEqual(LST["delivered"][f"s{seed:02d}/A"]["work/" + Path(path).name], digest, path)


    def test_run_r3_delivers_the_prediction_path_files_and_the_two_lists_it_derives_from_them(self):
        cfg = P.r3_config()
        for inv in PLAN:
            if inv.runner != "run_r3":
                continue
            for f, src in H.r3_plans(inv, cfg).items():
                if src:
                    self.assertEqual(LST["delivered"][inv.id][f], LST["prediction_path"][src], f"{inv.id} {f}")
        if not (REPO / cfg["db"]).is_file() and not (H.data_root() / cfg["db"]).is_file():
            self.skipTest(f"run_r3.plan_files needs {cfg['db']}")
        block = [i for i in PLAN if i.runner == "run_r3" and i.block in (1, 6)]
        delivered, _, blobs = H.build_r3(block, H.data_root(), LST["prediction_path"])
        self.assertEqual(delivered, {i.id: LST["delivered"][i.id] for i in block})
        self.assertEqual({d: H.F.store_path(d).read_bytes() for d in blobs}, blobs)
        skel = H.F.store_path(LST["delivered"]["s01/r3"]["plans/A-s01/Skel.csv"]).read_text().splitlines()[1:]
        dump = H.F.store_path(LST["delivered"]["s01/r3"]["plans/A-s01/Dump.csv"]).read_text().splitlines()[1:]
        rest = H.F.store_path(LST["delivered"]["s01/r3"]["plans/A-s01/Dump-Skel.csv"]).read_text().splitlines()[1:]
        self.assertEqual(rest, [l for l in dump if l not in set(skel)])
        self.assertTrue(0 < len(rest) < len(dump))


class Sources(unittest.TestCase):
    def test_the_k40_and_k92_inputs_of_c_are_the_committed_ones(self):
        recorded = dict(reversed(l.split("  ", 1)) for l in (REPO / "strategies/access/runs/final_batch_hot2e_C.sha256").read_text().splitlines()
                        if l and not l.startswith("#"))
        new = [f"strategies/access/runs/hot2e_C_orig_K{k}_seed{s}.csv" for k in (40, 92) for s in P.SEEDS]
        self.assertEqual(tracked(new), set(new))
        for f in new:
            self.assertEqual(LST["sources"][f], H.sha256(REPO / f))
            self.assertEqual(recorded[f], LST["sources"][f], f)

    def test_sources_are_hotset_inputs(self):
        self.assertTrue(all(p.startswith(H.SOURCE_DIRS) and p.endswith((".csv", ".meta.json")) for p in LST["sources"]))


class MergedInputs(unittest.TestCase):
    """The tree generate and verify build from: this checkout's files, the gitignored ones from the data root."""
    def merged(self, name, data):
        with tempfile.TemporaryDirectory() as t:
            for d in H.INPUT_DIRS:
                (Path(t) / "data" / d).mkdir(parents=True)
            (Path(t) / "data" / H.INPUT_DIRS[0] / name).write_bytes(data)
            tree = H.merged_inputs(Path(t) / "data", Path(t) / "tree")
            return (tree / H.INPUT_DIRS[0] / name).resolve().read_bytes()

    def test_an_input_that_differs_from_the_data_roots_is_refused(self):
        name = "classify_before.csv"
        self.assertTrue((REPO / H.INPUT_DIRS[0] / name).is_file())
        with self.assertRaises(H.HotsetError) as e:
            self.merged(name, b"page_number,page_type\n")
        self.assertIn(f"{H.INPUT_DIRS[0]}/{name} differs between", str(e.exception))

    def test_a_script_is_this_checkouts_whatever_the_data_root_has(self):
        self.assertEqual(self.merged("gen_hotleaves.py", b"# an older copy\n"), (REPO / H.INPUT_DIRS[0] / "gen_hotleaves.py").read_bytes())

    def test_an_input_only_the_data_root_has_is_taken_from_it(self):
        self.assertEqual(self.merged("hot2e_only_there.csv", b"x\n"), b"x\n")


class Rebuild(unittest.TestCase):
    def test_one_block_built_with_the_runners_code_is_the_list(self):
        data = H.data_root()
        missing = [p for p in LST["sources"] if not (REPO / p).is_file() and not (data / p).is_file()]
        if missing:
            self.skipTest(f"{len(missing)} gitignored inputs are on neither {REPO} nor {data}, e.g. {missing[0]}")
        block = [i for i in PLAN if i.runner in ("run_experiment", "ycsb") and (i.block == 3 or i.id in ("s01/grace5", "s01/ram_8M")) and i.id != "s03/C"]
        delivered, sources, _, blobs = H.build(block, data)
        self.assertEqual(delivered, {i.id: LST["delivered"][i.id] for i in block})
        self.assertEqual({d: H.F.store_path(d).read_bytes() for d in blobs}, blobs)
        self.assertEqual({p: LST["sources"].get(p) for p in sources}, sources)


if __name__ == "__main__":
    unittest.main()
