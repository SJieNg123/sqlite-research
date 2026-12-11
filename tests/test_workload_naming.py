#!/usr/bin/env python3
"""Tests for the canonical workload naming migration.

Two guarantees:
  1. The registry (config/workload_registry.py) resolves legacy IDs, canonical
     IDs, and display names correctly, with no alias collisions, and classifies
     CHURN as a mutation schedule and YD/YE as YCSB reconstructions.
  2. paper/main.tex (paper-visible text) contains no forbidden legacy tokens.
     Legacy IDs are permitted ONLY in the registry aliases, the loader, the
     immutable CSV filters, historical provenance / audit notes, and unmodified
     legacy scripts -- never in the paper.

Run: python3 -m unittest tests.test_workload_naming   (from repo root)
  or python3 tests/test_workload_naming.py
"""
import re
import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "config"))

from workload_registry import (  # noqa: E402
    normalize_workload_id,
    workload_display_name,
    workload_metadata,
    is_measured,
    is_mutation_schedule,
    all_records,
)


class RegistryMapping(unittest.TestCase):
    def test_tail_mixed_aliases_collapse(self):
        # C and C_mixed are two legacy spellings of the one Tail-Mixed workload.
        self.assertEqual(
            normalize_workload_id("C"), normalize_workload_id("C_mixed"))
        self.assertEqual(
            normalize_workload_id("C"), "read_tail_mixed_20k")
        self.assertEqual(workload_display_name("C_mixed"), "Tail-Mixed")

    def test_documented_display_names(self):
        expected = {
            "A": "Scattered-Zipf-100K",
            "B": "Uniform-100K",
            "C": "Tail-Mixed",
            "C_hit": "Tail-Hit",
            "Z": "Concentrated-Zipf",
            "YD": "Latest-Aging",
            "YE": "Short-Scan Aging",
            "CHURN": "Mixed-Mutation Churn",
            # Native-YCSB read configs. Named by the same key-space-size
            # convention as Uniform-100K so a reader can see they are the
            # larger, natively generated counterparts -- see
            # test_native_read_names_do_not_collide_with_controlled.
            "YC": "Scattered-Zipf-600K",
            "YCu": "Uniform-600K",
            "YCh01": "Hotspot-1%-scattered",
        }
        for legacy, disp in expected.items():
            self.assertEqual(workload_display_name(legacy), disp)

    def test_native_read_names_do_not_collide_with_controlled(self):
        # Regression guard. Figure 19 once displayed YC as "Scattered-Zipf" and
        # YCu as "Uniform-100K" -- the display names of the CONTROLLED workloads
        # A and B that Figures 13/14 plot -- so one name meant two different
        # workloads in the same paper, and the external-validity argument of the
        # portability section (controlled findings carry over to real YCSB
        # traces) became unreadable. The registry records these pairs as
        # counterparts explicitly "NOT equated", so their display names must
        # stay distinct.
        for native, controlled in [("YC", "A"), ("YCu", "B"), ("YCh01", "C")]:
            self.assertNotEqual(
                workload_display_name(native), workload_display_name(controlled),
                f"{native} must not display as {controlled}'s name")

    def test_counterpart_pairs_are_symmetrically_named(self):
        # A controlled workload and its native-YCSB counterpart differ only by
        # key-space size in the name, so a reader can see they are a pair at a
        # glance. The suffix earns its place by disambiguating a pair; workloads
        # with no counterpart (Tail-Mixed, Tail-Hit, Hotspot-1%-scattered) carry
        # no size suffix.
        for controlled, native, stem in [("A", "YC", "Scattered-Zipf"),
                                         ("B", "YCu", "Uniform")]:
            self.assertEqual(workload_display_name(controlled), f"{stem}-100K")
            self.assertEqual(workload_display_name(native), f"{stem}-600K")

    def test_old_native_display_names_still_resolve(self):
        # Renaming the display must not break lookups that still pass the old
        # names (docs, manifests, older result filters).
        self.assertEqual(normalize_workload_id("YCSB-C"), normalize_workload_id("YC"))
        self.assertEqual(normalize_workload_id("YCSB-Cu"), normalize_workload_id("YCu"))
        self.assertEqual(
            normalize_workload_id("YCSB-Ch-hashed-01"), normalize_workload_id("YCh01"))
        self.assertEqual(normalize_workload_id("Scattered-Zipf"), normalize_workload_id("A"))

    def test_no_alias_collision(self):
        # Every alias/canonical/display token resolves to exactly one canonical
        # id; a collision would have raised at import, but assert explicitly.
        seen = {}
        for rec in all_records():
            canon = rec["canonical_id"]
            tokens = [canon, rec["display_name"], *rec.get("legacy_aliases", [])]
            for tok in tokens:
                got = normalize_workload_id(tok)
                self.assertEqual(got, canon, f"{tok!r} -> {got!r}")
                prev = seen.get(tok)
                self.assertIn(prev, (None, canon),
                              f"alias collision on {tok!r}")
                seen[tok] = canon

    def test_churn_is_mutation_schedule(self):
        self.assertTrue(is_mutation_schedule("CHURN"))
        self.assertFalse(is_measured("CHURN"))
        for measured in ("A", "B", "C", "C_hit", "YD", "YE", "Z"):
            self.assertFalse(is_mutation_schedule(measured))
            self.assertTrue(is_measured(measured))

    def test_yd_ye_are_python_reconstructions(self):
        for recon in ("YD", "YE"):
            self.assertEqual(
                workload_metadata(recon)["category"], "ycsb_reconstruction")

    def test_unknown_id_fails_loud(self):
        with self.assertRaises(KeyError):
            normalize_workload_id("not-a-workload")

    def test_case_insensitive_alias_collision_fails_loud(self):
        # Two DIFFERENT canonical workloads must not share a case-insensitive
        # alias. The loader must raise -- never silently keep the first mapping
        # (the old setdefault bug let a mixed-case variant, e.g. "Foo", resolve
        # to the wrong workload). Uses a synthetic registry so the real one is
        # untouched.
        import json
        import os
        import tempfile
        import workload_registry as reg
        synthetic = {"workloads": [
            {"canonical_id": "canon_one", "display_name": "Canon One",
             "legacy_aliases": ["foo"], "is_measured": True,
             "category": "read", "kind": "x"},
            {"canonical_id": "canon_two", "display_name": "Canon Two",
             "legacy_aliases": ["FOO"], "is_measured": True,
             "category": "read", "kind": "x"},
        ]}
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(synthetic, f)
            tmp = Path(f.name)
        saved = reg._REGISTRY_PATH
        try:
            reg._REGISTRY_PATH = tmp
            with self.assertRaisesRegex(ValueError, "(?i)collision"):
                reg._load()
        finally:
            reg._REGISTRY_PATH = saved
            os.unlink(tmp)


class NativeYcsbRegistry(unittest.TestCase):
    """Native-YCSB-generated suite: identity + collision guards (freeze rev.2)."""

    # The six official core specs, keyed by canonical_id. Keyed by identity, NOT
    # by display_name: the display name is presentation and may be reworded for
    # the paper (native workload C now displays as "Scattered-Zipf-600K"), while
    # standard_workload is a fact about the spec and must not move with it.
    CORE = {"native_ycsb_a_read_update", "native_ycsb_b_read_update",
            "native_ycsb_c_read_zipf", "native_ycsb_d_read_latest",
            "native_ycsb_e_short_scan", "native_ycsb_f_rmw"}

    def test_native_de_never_normalize_to_python(self):
        # The native aging D/E and the Python reconstructions are DISTINCT
        # workloads. Bare YD/YE stay bound to the Python line; native D/E are
        # reached only via YCSB-D/YCSB-E (or their canonical ids).
        self.assertNotEqual(
            normalize_workload_id("YCSB-D"), normalize_workload_id("YD"))
        self.assertNotEqual(
            normalize_workload_id("YCSB-E"), normalize_workload_id("YE"))
        self.assertEqual(normalize_workload_id("YD"), "py_ycsb_d_latest_aging")
        self.assertEqual(normalize_workload_id("YE"), "py_ycsb_e_short_scan_aging")
        self.assertEqual(normalize_workload_id("YCSB-D"), "native_ycsb_d_read_latest")
        self.assertEqual(normalize_workload_id("YCSB-E"), "native_ycsb_e_short_scan")
        self.assertEqual(workload_metadata("YCSB-D")["category"], "native_ycsb")

    def test_standard_workload_flag(self):
        # standard_workload=true iff the record IS one of the six official core
        # specs (by canonical_id); the uniform and hotspot variants are
        # generated custom configs (false).
        native = [r for r in all_records() if r.get("category") == "native_ycsb"]
        self.assertEqual(len(native), 17, "expected 17 native-suite records")
        for r in native:
            want = r["canonical_id"] in self.CORE
            self.assertEqual(
                bool(r.get("standard_workload")), want,
                f"{r['canonical_id']} standard_workload should be {want}")

    def test_manifest_canonical_ids_resolve(self):
        # Every canonical_id declared in NATIVE_YCSB_MANIFEST.json must resolve
        # through the registry to itself and be a native-suite workload.
        import json
        manifest = _ROOT / "NATIVE_YCSB_MANIFEST.json"
        self.assertTrue(manifest.exists(), f"missing {manifest}")
        data = json.loads(manifest.read_text(encoding="utf-8"))
        cids = [w["canonical_id"] for w in data["workloads"]]
        self.assertTrue(cids, "manifest declares no workloads")
        for cid in cids:
            self.assertEqual(normalize_workload_id(cid), cid,
                             f"manifest canonical_id {cid!r} does not resolve to itself")
            self.assertEqual(workload_metadata(cid)["category"], "native_ycsb",
                             f"{cid!r} is not a native-suite workload")


class PaperHasNoForbiddenTerms(unittest.TestCase):
    # Legacy tokens that must never appear in paper-visible LaTeX. "workload A"
    # style references and the letter IDs collide with the standard YCSB core
    # workloads A-F, which is exactly what the migration removes. The bare
    # "A--F" reference to the *standard* YCSB set is allowed (it is not a
    # "workload X" token and names real YCSB workloads).
    #
    # The last alternative catches a single-letter legacy ID used as a bold
    # table header/label, e.g. the competitive table's
    # "\textbf{A} & \textbf{B} & \textbf{C}" column heads -- those must read as
    # display names. Multi-word display names ("\textbf{Tail-Mixed}") and other
    # bold labels ("\textbf{Arm}", "\textbf{Cell}") are longer than one
    # character and never match.
    FORBIDDEN = re.compile(
        r"legacy|workload [ABCZ]\b|C\\_mixed|C\\_hit|\bYD\b|\bYE\b|\bCHURN\b"
        r"|\\textbf\{[ABCZ]\}")

    def test_main_tex_clean(self):
        paper = _ROOT / "paper"
        if not (paper / ".git").exists():
            self.skipTest(f"paper submodule not checked out at {paper} "
                          f"(git submodule update --init paper); main.tex not checked")
        tex = paper / "main.tex"
        self.assertTrue(tex.exists(), f"missing {tex} although the paper submodule is checked out")
        hits = []
        for i, line in enumerate(tex.read_text(encoding="utf-8").splitlines(), 1):
            if self.FORBIDDEN.search(line):
                hits.append(f"{i}: {line.strip()[:120]}")
        self.assertEqual(hits, [], "forbidden legacy tokens in paper:\n" + "\n".join(hits))


if __name__ == "__main__":
    unittest.main()
