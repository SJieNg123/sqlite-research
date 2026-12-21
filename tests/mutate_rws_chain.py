"""Apply each mutation of the R_ws chain (comparison from the manifest, the freeze's input lock,
Table portability, the native head-to-head scripts), run the tests that cover it, restore.
Every mutation must make a test fail. Run from the repo root: python3 -I tests/mutate_rws_chain.py"""
import os
import subprocess
import sys

CE = "deployment/openwhisk/analysis/compare_effectiveness.py"
BF = "deployment/openwhisk/analysis/build_revised_freeze.py"
GT = "paper/tables/gen_portability_table.py"
TEX = "paper/main.tex"
CL = "tools/paper_refresh_claims.py"
RG = "tools/regenerate_paper.sh"
NH = "tools/native_headtohead.sh"
NM = "tools/native_headtohead_multi.sh"
MF = "results/manifest.json"
MUT = {
    "the table's sha is not checked": (BF, 'if hashlib.sha256(hist_bytes).hexdigest() != doc.get("table_sha256"):', "if False:"),
    "the sources file may be for another table": (BF, 'if doc.get("table") != HISTORICAL.name:', "if False:"),
    "a missing sources file is not refused": (BF, "if not ce.SOURCES.exists():", "if False:"),
    "the entry set is not compared": (BF, "if set(recorded) != set(ce.SOURCE_ENTRIES):", "if False:"),
    "an entry that moved is accepted": (BF, 'if (rec["dir"], rec["build_sha"]) != (now["dir"], now["build_sha"]):', "if False:"),
    "an unknown build sha is accepted with the flag": (BF, 'if require_build_sha and now["build_sha"] == "unknown":', "if False:"),
    "a changed source file is accepted": (BF, " or hashlib.sha256(path.read_bytes()).hexdigest() != digest", ""),
    "a vanished source file is accepted": (BF, "if not path.is_file()", "if False and not path.is_file()"),
    "a source that read no file is accepted": (BF, "if not rec[\"files\"]:", "if False:"),
    "the flag is not passed on by build": (BF, "verify_historical_input(hist_bytes, require_build_sha)", "verify_historical_input(hist_bytes)"),
    "the old hash pin is back": (BF, "def verify_historical_input(", "HISTORICAL_SHA256_EXPECTED = 'x'\n\n\ndef verify_historical_input("),
    "the comparison names a path of its own": (CE, 'return f"{rm.relpath(entry, REPO)}/{tail}"', 'return f"results/old/{tail}"'),
    "the comparison reads a path of its own": (CE, "path = rm.dir(entry, REPO) / rel", 'path = REPO / "results/old" / rel'),
    "the files read are not recorded": (CE, "_READ[entry][rel] = digest", "pass"),
    "the sources file records no table sha": (CE, '"table_sha256": hashlib.sha256(TABLE.read_bytes()).hexdigest(),', '"table_sha256": "0" * 64,'),
    "the sources file records the wrong build sha": (CE, 'rm.build_sha(name, REPO),', '"unknown",'),
    "the sources file is not written": (CE, "    write_sources()", "    pass"),
    "a source entry is dropped from the comparison": (CE, '"rws_matrix", "rws_seeds", "rws_learned"]', '"rws_matrix", "rws_seeds"]'),
    "an entry of the manifest is renamed": (MF, '"rws_seeds": {', '"rws_seedz": {'),
    "the table rounds down": (GT, "ROUND_HALF_UP)", "ROUND_DOWN)"),
    "the table rows change order": (GT, '("YCu", "Uniform-600K"), ("YCh01", r"Hotspot-1\\%-scattered")', '("YCh01", r"Hotspot-1\\%-scattered"), ("YCu", "Uniform-600K")'),
    "the all row takes a typed count": (GT, 'row(r"\\textbf{All}", stats["n_cells"]', 'row(r"\\textbf{All}", 55'),
    "the rows need not add up": (GT, 'assert sum(p["n"] for p in per.values()) == stats["n_cells"]', "pass"),
    "a row of the table is typed in main.tex": (TEX, "\\input{tables/portability}%\n", "\\input{tables/portability}%\nTail-Mixed            & 14 & 0.70 & 11/14 \\\\\n"),
    "the input line adds a space": (TEX, "\\input{tables/portability}%\n", "\\input{tables/portability}\n"),
    "the number check exempts the table again": (CL, "UNCHANGED = [\n", 'UNCHANGED = [\n    (r"^Tail-Mixed +&", ALL, "OpenWhisk table"),\n'),
    "the chain skips the revised freeze": (RG, "python3 deployment/openwhisk/analysis/build_revised_freeze.py ${REQUIRE_BUILD_SHA:+--require-build-sha} > /dev/null\n", ""),
    "the table is not regenerated": (RG, "python3 paper/tables/gen_portability_table.py\n", ""),
    "yc: the harness CPU is dropped from run A": (NH, "'--cpu','$CPU','--outdir','$OUT/seed${N}/main'", "'--outdir','$OUT/seed${N}/main'"),
    "yc: the harness CPU is dropped from run B": (NH, "'--cpu','$CPU','--outdir','$OUT/seed${N}/lp'", "'--outdir','$OUT/seed${N}/lp'"),
    "yc: the harness CPU is dropped from run C": (NH, '--cpu "$CPU" --outdir', "--outdir"),
    "yc: the harness CPU is 2": (NH, "CPU=10 ", "CPU=2 "),
    "yc: the bench lock is not required": (NH, 'python3 scripts/bench_lock_held.py 2>/dev/null || {', "true || {"),
    "yc: the machine path is back": (NH, 'cd "$REPO" || exit 1', "cd /home/u03/sqlite-research-project-sharing || exit 1"),
    "yc: a strategy is dropped": (NH, 'LP="lp_sorted,lp_shuf"', 'LP="lp_sorted"'),
    "multi: the harness CPU is dropped from run A": (NM, "'--cpu','$CPU','--outdir','$OUT/seed${N}/main'", "'--outdir','$OUT/seed${N}/main'"),
    "multi: the harness CPU is dropped from run C": (NM, '--cpu "$CPU" --outdir', "--outdir"),
    "multi: the bench lock is not required": (NM, 'python3 scripts/bench_lock_held.py 2>/dev/null || {', "true || {"),
    "multi: the output directory is fixed": (NM, 'OUT="${NATIVE_H2H_OUT:-results/native_headtohead_${W}}"', 'OUT="results/native_headtohead_${W}"'),
}
SUITES = [["-m", "unittest", "tests.test_portability_table", "tests.test_native_headtohead", "tests.test_results_manifest"],
          ["-m", "unittest", "discover", "-s", "deployment/openwhisk/tests", "-p", "test_revised_freeze.py"],
          ["-m", "unittest", "discover", "-s", "deployment/openwhisk/tests", "-p", "test_effectiveness_comparison.py"]]
GENERATED = "deployment/openwhisk/analysis/comparison"


def tests():
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    for args in SUITES:
        r = subprocess.run([sys.executable] + args, capture_output=True, text=True, env=env)
        if r.returncode:
            return r
    return r


def main():
    r = tests()
    if r.returncode != 0:
        sys.exit("the tests fail without any mutation\n" + r.stderr[-800:])
    missed = 0
    for name, (path, old, new) in MUT.items():
        orig = open(path).read()
        assert orig.count(old) == 1, (name, orig.count(old))
        try:
            open(path, "w").write(orig.replace(old, new))
            r = tests()
        finally:
            open(path, "w").write(orig)
            subprocess.run(["git", "checkout", "--", GENERATED], check=True)
        tail = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else ""
        missed += r.returncode == 0
        print(f"{'MISSED' if r.returncode == 0 else 'caught'}  {name}: {tail}")
    print(f"{len(MUT) - missed} caught, {missed} missed")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
