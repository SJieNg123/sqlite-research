#!/usr/bin/env bash
# Regenerate every batch-derived file of the paper from the raw measurements of one unified
# batch, then check every number in paper/main.tex against the result.
#
#   tools/regenerate_paper.sh [name]           # a results/manifest.json entry, default `batch`
#
# Every results directory comes from results/manifest.json (tools/results_manifest.py); the
# paths below are the manifest's current values.
# What it rebuilds, in order, with the batch's own code:
#   1. results/<batch>/seedNN/<family>/summary.csv   from raw.csv   (run_experiment.aggregate)
#   2. results/<batch>/seedNN/{raw,summary}.csv      family merge   (as tools/run_unified_v7.sh)
#      results/<batch>/summary.csv                   seed merge
#   3. results/<batch>/uncertainty.{csv,md}          tools/stats_uncertainty.py
#   4. results/matched_budget/<batch>.{csv,md}       tools/matched_budget.py; its page-count
#      check reads the matched hotsets, the only work/ files committed (git add -f)
#   4b. results/ow_native_e2e: summaries, uncertainty and host_comparison (the second host)
#   4c. results/grace_check_v7: summaries of the grace-period check (v7 code)
#   5. the data figures in paper/figures/ and the two generated tables in paper/tables/
#   5b. the portability chain: the workstation side of the OpenWhisk comparison from the
#      manifest's rws_* entries, the revised freeze (refuses unless it is built from exactly
#      those directories), its statistics, then Figure portability and Table portability
#   6. every number in the text and tables           tools/paper_refresh.py check + inventory
#
# Every output is a committed file, so after a run `git status` lists exactly what did not
# reproduce. Figure 1 is a conceptual drawing with no data (paper/figures/gen_problem.py
# writes its SVG). Figures 16 and 20 come from their own batches (results/ram_pressure,
# results/lambda/b2), and Figure and Table portability from the chain of step 5b. Step 5c also
# writes the macro files of paper/tables/ that main.tex inputs: R1, aging and the readahead check,
# and R3's analysis once the manifest has an r3 entry.
# REQUIRE_BUILD_SHA=1 makes step 5b refuse a manifest entry whose build sha is "unknown" (the final
# batch runs with it; the historical directories behind today's table record none).
# Needs Python 3 with matplotlib and the Linux Libertine O fonts. Standard library otherwise.
set -euo pipefail
cd "$(dirname "$0")/.."
export EXPERIMENT_ROOT="$(pwd)"     # run_experiment.py also defaults ROOT to its own checkout
B=${1:-batch}
mf() { python3 tools/results_manifest.py relpath "$1"; }
D=$(mf "$B")
OW=$(mf ow_native)
GRACE=$(mf grace_check)
# k4092 is the final batch's family K (C and C_hit, 2e_K40 and 2e_K92). It has no baseline of its
# own; merged here, its rows sit beside family A's same-seed baseline in seedNN/summary.csv, where
# a per-seed reader finds both. unified_v7 has no such directory.
FAMILIES="main lp layout top15 whole k4092"
export SOURCE_DATE_EPOCH=0          # PDF figures carry no build time, so reruns are byte-stable

aggregate() {   # aggregate <dir> <glob>: summary.csv beside every raw.csv, with run_experiment.aggregate
python3 - "$1" "$2" <<'PY'
import csv, importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("run_experiment", "run_experiment.py")
rx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rx)
n = 0
for raw in sorted(Path(sys.argv[1]).glob(sys.argv[2])):
    with open(raw) as f:
        rx.aggregate(list(csv.DictReader(f)), raw.with_name("summary.csv"))
    n += 1
print(f"   {n} summaries under {sys.argv[1]}")
PY
}
echo "== 1. per-family summaries from raw.csv ($D)"
aggregate "$D" "seed[0-9][0-9]/*/raw.csv"

echo "== 2. family and seed merges"
first=1
: > "$D/summary.csv"
for sd in "$D"/seed[0-9][0-9]; do
  for kind in raw summary; do
    { head -1 "$sd/main/$kind.csv"
      for fam in $FAMILIES; do
        [ -f "$sd/$fam/$kind.csv" ] && tail -n +2 "$sd/$fam/$kind.csv"
      done
    } > "$sd/$kind.csv"
  done
  s=$((10#${sd##*seed}))
  if [ $first -eq 1 ]; then { printf 'seed,'; head -1 "$sd/summary.csv"; } >> "$D/summary.csv"; first=0; fi
  tail -n +2 "$sd/summary.csv" | sed "s/^/${s},/" >> "$D/summary.csv"
done

echo "== 3. cross-instance statistics"
python3 tools/stats_uncertainty.py --seeds "$D"/seed[0-9][0-9] \
  --out "$D/uncertainty.csv" --md "$D/uncertainty.md" > /dev/null

echo "== 4. matched-budget comparison"
python3 tools/matched_budget.py "$B" > /dev/null

echo "== 4b. second-host native run ($OW) against the workstation"
aggregate "$OW" "seed[0-9][0-9]/raw.csv"
python3 tools/stats_uncertainty.py --seeds "$OW"/seed[0-9][0-9] \
  --out "$OW/uncertainty.csv" --md "$OW/uncertainty.md" > /dev/null
python3 tools/compare_hosts_e2e.py > /dev/null

echo "== 4c. grace-period check ($GRACE)"
aggregate "$GRACE" "sleep*ms/raw.csv"

echo "== 5. figures"
python3 paper/figures/gen_headline.py "$B"
python3 paper/figures/gen_reversal.py "$B"
python3 paper/figures/gen_boundary.py "$B"
python3 paper/tables/gen_tables.py "$B"     # Tables matched and ablation, tabular bodies

echo "== 5b. portability chain"
python3 deployment/openwhisk/analysis/compare_effectiveness.py > /dev/null
python3 deployment/openwhisk/analysis/build_revised_freeze.py ${REQUIRE_BUILD_SHA:+--require-build-sha} > /dev/null
python3 deployment/openwhisk/analysis/revised_effectiveness_stats.py > /dev/null
python3 paper/figures/gen_portability_scatter.py
python3 paper/tables/gen_portability_table.py

echo "== 5c. the other figures"
python3 figures/16_ram_pressure_sweep.py && cp figures/out/16_ram_pressure_sweep.png paper/figures/
python3 figures/20_lambda_residency.py && cp figures/out/20_lambda_residency.png paper/figures/
python3 -I scripts/r1_paper_macros.py   # R1 macros, registered R1a runs of the manifest's r1
python3 -I scripts/aging_paper_macros.py > /dev/null       # Hotspot Drift, the manifest's aging
python3 -I scripts/readahead_paper_macros.py > /dev/null   # one whole-file readahead(2): the manifest's readahead, else readahead_pilot
python3 -I scripts/r3_analysis.py       # R3's verdicts, swap points and macros; says so and writes nothing while the manifest has no r3

echo "== 6. every number in paper/main.tex against $D"
python3 tools/paper_refresh.py check "$B"
python3 tools/paper_refresh.py inventory "$B" | tail -1

echo "== files that did not reproduce (empty = all reproduced)"
git status --short -- results figures deployment/openwhisk/analysis/comparison
git -C paper status --short -- figures tables
