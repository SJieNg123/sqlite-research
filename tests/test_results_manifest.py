"""Generators read results directories from results/manifest.json, and only from there.

Run: python3 -m unittest tests.test_results_manifest
"""
import ast
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import gen_provenance  # noqa: E402
import results_manifest as rm  # noqa: E402

FAKE = {
    "batch": {"dir": "results/unified_x", "build_sha": "abc1234", "note": "n1"},
    "other": {"dir": "results/other", "build_sha": "unknown"},
}


def fake_root(entries=FAKE):
    d = tempfile.TemporaryDirectory()
    (Path(d.name) / "results").mkdir()
    (Path(d.name) / "results/manifest.json").write_text(json.dumps(entries))
    return d


class Loader(unittest.TestCase):
    def test_dir_relpath_and_build_sha(self):
        with fake_root() as root:
            self.assertEqual(rm.dir("batch", root), Path(root) / "results/unified_x")
            self.assertEqual(rm.relpath("batch", root), "results/unified_x")
            self.assertEqual(rm.build_sha("batch", root), "abc1234")
            self.assertEqual(rm.build_sha("other", root), "unknown")

    def test_missing_entry_is_an_error_that_names_the_known_entries(self):
        with fake_root() as root:
            with self.assertRaises(rm.ManifestError) as cm:
                rm.dir("nope", root)
            self.assertIn("'nope'", str(cm.exception))
            self.assertIn("batch, other", str(cm.exception))
            with self.assertRaises(rm.ManifestError):
                rm.build_sha("nope", root)

    def test_missing_manifest_and_malformed_entries_are_errors(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(rm.ManifestError):
                rm.dir("batch", root)
        for bad in ({"batch": {"dir": "results/x"}}, {"batch": {"build_sha": "a"}},
                    {"batch": {"dir": "", "build_sha": "a"}}):
            with fake_root(bad) as root, self.assertRaises(rm.ManifestError):
                rm.dir("batch", root)

    def test_cli_prints_values_and_fails_on_a_missing_entry(self):
        cli = [sys.executable, str(REPO / "tools/results_manifest.py")]
        ok = subprocess.run(cli + ["dir", "batch"], capture_output=True, text=True, cwd="/")
        self.assertEqual(ok.returncode, 0)
        self.assertEqual(ok.stdout.strip(), str(rm.dir("batch")))
        sha = subprocess.run(cli + ["build_sha", "batch"], capture_output=True, text=True, cwd="/")
        self.assertEqual(sha.stdout.strip(), rm.build_sha("batch"))
        bad = subprocess.run(cli + ["dir", "no_such_entry"], capture_output=True, text=True, cwd="/")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("no_such_entry", bad.stderr)

    def test_committed_manifest_dirs_exist(self):
        for name, e in rm.load().items():
            self.assertTrue((REPO / e["dir"]).is_dir(), f"{name}: {e['dir']} is not a directory")


class GenProvenance(unittest.TestCase):
    def test_table_for_a_small_fake_manifest(self):
        with fake_root() as root:
            gens = ("gen_a.py", "gen_b.py", "gen_c.sh")
            (Path(root) / "gen_a.py").write_text("import m\nm.dir('batch')\n")
            (Path(root) / "gen_b.py").write_text('x = "other"\nm.dir("batch")\n')
            (Path(root) / "gen_c.sh").write_text('D=$(mf other)\nB=${1:-batch}\n')
            text = gen_provenance.render(
                rm.load(root), lambda n: gen_provenance.readers(n, root, gens + ("missing.py",)))
        rows = [l for l in text.splitlines() if l.startswith("| `")]
        self.assertEqual(rows, [
            "| `batch` | `results/unified_x` | `abc1234` | `gen_a.py`, `gen_b.py`, `gen_c.sh` | n1 |",
            "| `other` | `results/other` | `unknown` | `gen_b.py`, `gen_c.sh` |  |",
        ])
        self.assertIn("Entries with no recorded build sha: `other`.", text)
        self.assertIn("Do not edit.", text)

    def test_unread_entry_says_none(self):
        with fake_root() as root:
            text = gen_provenance.render(rm.load(root), lambda n: [])
        self.assertIn("| `batch` | `results/unified_x` | `abc1234` | none | n1 |", text)

    def test_committed_provenance_matches_the_manifest(self):
        out = subprocess.run([sys.executable, str(REPO / "tools/gen_provenance.py"), "--check"],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)


PATH_RX = re.compile(r"results/|unified_v\d|aging_v2|2026\d{4}-[0-9a-f]{12}-")
NOT_A_PATH = ("results/manifest.json", "results/RESULT_PROVENANCE.md",
              # launcher scripts whose names hold a batch's name; tools/final_batch_env.py lists them as not started
              "tools/unified_v7_matrix.sh", "tools/archive/run_unified_v5.sh")

# Explanatory strings inside paper_refresh_claims.py (why a number is unchanged, which
# directory a TODO is about). No path is opened through them.
CLAIMS_TEXT = ("not found in unified_v6", "results/ram_pressure (separate", "results/aging_v2 (separate",
               "results/unified_v5/grace_check", "results/pilot_whole_file_delivery", "unified_v5/grace_check")

# Files outside the paper pipeline that name results directories of their own: batch launchers
# (they create a directory), figures and tables of earlier batches, the v6 claim manifest.
# Nothing the paper's figures, tables, macros or claim checks depend on may be listed here.
LEGACY = {
    "tools/ablation_levers.sh", "tools/baselines_v2.sh", "tools/check_unified_v6_inputs.sh",
    "tools/check_unified_v7_inputs.sh", "tools/chit_headtohead.sh", "tools/competitive_baseline.sh",
    "tools/gen_claim_manifest.py", "tools/learned_10fold.sh", "tools/native_headtohead.sh",
    "tools/native_headtohead_multi.sh", "tools/ow_host_preflight.sh", "tools/ram_pressure.sh",
    "tools/run_chit.sh", "tools/run_ow_native_e2e.sh", "tools/run_seed_sweep.sh",
    "tools/run_seed_sweep_1gb.sh", "tools/run_unified_v6.sh", "tools/run_unified_v7.sh",
    "tools/stats_uncertainty.py", "tools/verify_paper_atomicity.py", "scripts/run_r1.sh",
    "figures/03_latency_cdf.py", "figures/04_nsweep_plateau.py", "figures/06_ram_pressure_heatmap.py",
    "figures/07_churn_evolution.py", "figures/08_cadence_comparison.py", "figures/09_zlowkey_nsweep.py",
    "figures/10_ratio_sweep.py", "figures/11_nsweep_full.py", "figures/12_nsweep_full_churn.py",
    "figures/15_size_scaling_ci.py", "figures/17_lever_ablation.py", "figures/18_competitive_baseline.py",
    "figures/plot_utils.py",
    # R3's guardrail-4 check and its follow-up diagnostic: both compare a rerun with unified_v7
    # itself (its CIs, its commit's harness), so they keep reading it when `batch` is repointed
    "scripts/r3_oldconfig_check.py", "scripts/r3_io_drift_diag.py",
    # the frozen hotsets are unified_v7's own delivered files (the page lists the predictions read),
    # whatever `batch` points at
    "tools/final_batch_hotsets.py",
}
SCANNED_DIRS = ("tools", "scripts", "figures", "paper/figures", "paper/tables")


def hard_coded_paths(path):
    """Path-like strings in code: string constants outside docstrings (Python), or non-comment
    lines (shell)."""
    text = path.read_text()
    for ok in NOT_A_PATH:
        text = text.replace(ok, "")
    if path.suffix == ".sh":
        return [l.strip() for l in text.splitlines()
                if not l.lstrip().startswith("#") and PATH_RX.search(l.split(" #")[0])]
    tree = ast.parse(text)
    docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                  if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))
                  and ast.get_docstring(n, clean=False) is not None}
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and id(n) not in docstrings and PATH_RX.search(n.value)]


def scanned_files():
    for d in SCANNED_DIRS:
        for p in sorted((REPO / d).rglob("*")):
            parts = p.relative_to(REPO).parts
            if p.suffix in (".py", ".sh") and not {"archive", "out", "__pycache__"} & set(parts):
                yield p


class NoHardCodedResultPaths(unittest.TestCase):
    def test_every_pipeline_generator_reads_through_the_manifest(self):
        checked = 0
        for g in gen_provenance.GENERATORS:
            p = REPO / g
            if not p.is_file():
                self.assertTrue(g.startswith("paper/"), f"{g} is missing")
                continue
            hits = hard_coded_paths(p)
            if g == "tools/paper_refresh_claims.py":
                hits = [h for h in hits if not h.startswith(CLAIMS_TEXT)]
            self.assertEqual(hits, [], f"{g} hard-codes a results path")
            checked += 1
        self.assertGreaterEqual(checked, 10)

    def test_no_other_script_hard_codes_a_path_unless_it_is_listed_as_legacy(self):
        generators = set(gen_provenance.GENERATORS)
        for p in scanned_files():
            rel = str(p.relative_to(REPO))
            if rel in generators or rel in LEGACY:
                continue
            self.assertEqual(hard_coded_paths(p), [], f"{rel} hard-codes a results path; "
                             "read it from the manifest, or list it in LEGACY with a reason")

    def test_legacy_list_has_no_stale_entries(self):
        for rel in LEGACY:
            self.assertTrue((REPO / rel).is_file(), f"{rel} is listed in LEGACY but does not exist")
            self.assertNotIn(rel, gen_provenance.GENERATORS)

    def test_the_old_default_batch_is_gone_from_the_generators(self):
        for g in gen_provenance.GENERATORS:
            p = REPO / g
            if p.is_file():
                self.assertNotIn('"unified_v7"', p.read_text(), g)
                self.assertNotIn("default=unified_v7", p.read_text(), g)

    def test_scanner_catches_a_hard_coded_path(self):
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "g.py"
            bad.write_text('"""docs mention results/unified_v7."""\nP = "results/unified_v7/x"\n'
                           'Q = f"results/{n}/y"\nOK = "results/manifest.json"\n')
            self.assertEqual(hard_coded_paths(bad), ["results/unified_v7/x", "results/"])
            sh = Path(d) / "g.sh"
            sh.write_text("# results/unified_v7\nD=results/unified_v7\n")
            self.assertEqual(hard_coded_paths(sh), ["D=results/unified_v7"])


if __name__ == "__main__":
    unittest.main()
