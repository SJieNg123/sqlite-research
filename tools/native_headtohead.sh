#!/bin/bash
# native_headtohead — same-batch head-to-head of OUR strategies vs PRIOR-WORK on the
# canonical native YCSB-C 10-seed family. Fills the one audited matrix hole: lp_sorted/
# lp_shuf (libprefetch) and learned_markov_14/28 (Chen-inspired first-order Markov) were
# only ever measured on synthetic A/B/C -- never on a real YCSB trace. This batch runs
# baseline + ours + prior-work per fold in one machine state so the native ours-vs-prior-art
# comparison is internally comparable (relative % is machine-state-portable).
#
# Protocol (mirrors tools/baselines_v2.sh's 3-family split, retargeted to the native
# executor run_experiment_ycsb.py + the frozen native traces workloads_refined/traces/):
#   MASTER hotsets + PER-SEED traces -- exactly how the frozen native seed sweep was run
#   (no _seed{N} native hotsets exist; fig17_abl_YC_orig_s{N}.csv rows say workload=YC).
#   => NO --regen-hotsets, NO DROP_CACHES, NO root needed.
#
# Per fold N (one machine state):
#   Run-A  ours + budget-matched refs, baseline auto  (SEED=None, trace shimmed to seed N)
#          2d,2e_K10,2e_K500,2f_slru,2f_top14,2f_top28,layers_5,layers_92   async+pread
#   Run-B  lp arms, pread-only (libprefetch is synchronous), no baseline  (SEED=None, shim)
#          lp_sorted,lp_shuf                                                pread only
#   Run-C  learned LOSO, no baseline  (--seed N: apply_seed repoints YC + keys test{N} model)
#          learned_markov_14,learned_markov_28                             async+pread
# baseline (no-prefetch) is hotset-independent and replays the same seed-N trace in Run-A,
# so it is the valid same-fold reference for every arm incl. learned.
#
# Writes ONLY to $NATIVE_H2H_OUT. Touches no frozen results/ycsb_full CSV.
#
# Run it as scripts/bench_lock.sh <this script> (one pass under one lock, CPUs 8-15); it stops
# otherwise. Harness CPU 10. NATIVE_H2H_OUT names the output directory: required, and it must not
# exist yet, and its parent must exist. The script creates it and writes the workload into its
# WORKLOAD file, so nothing in it predates the run. A failed or interrupted run is rerun into a new
# directory. EXPERIMENT_ROOT, if set, must be this checkout: the runner reads the database, traces
# and master hotsets there, and hotsets.sha256 hashes this checkout's.
# SEEDS lists positive decimals without leading zeros, at least one, none twice; anything else stops
# the run before anything is written. A fold fails unless Run-A left a baseline row and every
# strategy each run was asked for left at least one summary row.
# The learned hotsets are trained for every run into $NATIVE_H2H_OUT/hotsets and Run-C reads them
# from there (--learned-dir); nothing in strategies/ is written or reused. hotsets.sha256 records
# every hotset the runs read, the shared master hotsets included.
# With FROZEN_HOTSETS set (scripts/final_batch.py sets it, scripts/frozen_hotsets.py) nothing is
# trained and no master hotset is read: every run copies its frozen hotsets into its work/, the
# prep and the gate below are skipped, and train_markov.py and the runner's hotset builders stop.
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$REPO" || exit 1
python3 scripts/bench_lock_held.py || { echo "$0: run it as scripts/bench_lock.sh $0" >&2; exit 1; }
CPU=10          # harness CPU, inside the bench lock's mask 8-15
export PYTHONDONTWRITEBYTECODE=1   # no __pycache__ in the repo: nothing outside $NATIVE_H2H_OUT is written

[[ -n "${NATIVE_H2H_OUT:-}" ]] || { echo "$0: set NATIVE_H2H_OUT to a directory that does not exist yet" >&2; exit 1; }
OUT="$NATIVE_H2H_OUT"
[[ -d "$(dirname -- "$OUT")" ]] || {
  echo "$0: the parent of NATIVE_H2H_OUT=$OUT does not exist; create it first, so a mistyped path is not created" >&2; exit 1; }
if [[ -n "${EXPERIMENT_ROOT:-}" && "$(realpath -e -- "$EXPERIMENT_ROOT" 2>/dev/null)" != "$REPO" ]]; then
  echo "$0: EXPERIMENT_ROOT=$EXPERIMENT_ROOT is not this checkout ($REPO): the runner would read the database," \
       "traces and master hotsets there while hotsets.sha256 records this checkout's files" >&2; exit 1
fi
SEEDS="${SEEDS:-1 2 3 4 5 6 7 8 9 10}"
read -rd '' -a seed_list <<< "$SEEDS"
[[ ${#seed_list[@]} -gt 0 ]] || { echo "$0: SEEDS has no seed" >&2; exit 1; }
for s in "${seed_list[@]}"; do
  [[ $s =~ ^[1-9][0-9]*$ ]] || { echo "$0: SEEDS entry '$s' is not a positive decimal without leading zeros" >&2; exit 1; }
done
dup=$(printf '%s\n' $SEEDS | sort | uniq -d | tr '\n' ' ')
[[ -z "$dup" ]] || { echo "$0: SEEDS repeats ${dup% }; each seed is one fold and runs once" >&2; exit 1; }
PREAD_REPS="${PREAD_REPS:-10}"
ASYNC_REPS="${ASYNC_REPS:-10}"
OURS="2d,2e_K10,2e_K500,2f_slru,2f_top14,2f_top28,layers_5,layers_92"
LP="lp_sorted,lp_shuf"
LEARNED="learned_markov_14,learned_markov_28"
LOG="$OUT/batch.log"
mkdir -- "$OUT" 2>/dev/null || {
  echo "$0: NATIVE_H2H_OUT=$OUT exists or cannot be created; results are append-only, so name a new directory" >&2; exit 1; }
echo YC > "$OUT/WORKLOAD"
[[ -n "${FROZEN_HOTSETS:-}" ]] || mkdir "$OUT/models"
echo "=== native_headtohead batch $(date -u +%FT%TZ)  seeds={$SEEDS} reps=$PREAD_REPS/$ASYNC_REPS ===" | tee -a "$LOG"

DBPATH=$(python3 -c "import run_experiment_ycsb as R; print(R.resolve_pointer(R.DBS['orig']))")
CLPATH=$(python3 -c "import run_experiment_ycsb as R; print(R.resolve_pointer(R.CLASSIFY['orig']))")
AR=strategies/access/runs
SR=strategies/slru/runs
HS="$OUT/hotsets"
LEARNED_DIR=(--learned-dir "$HS")

if [[ -n "${FROZEN_HOTSETS:-}" ]]; then
  echo "--- frozen hotsets of $FROZEN_HOTSETS: no training, no master hotset read ---" | tee -a "$LOG"
  LEARNED_DIR=()
else

# ---- (0) prep: native learned_markov LOSO hotsets, one per fold (train = all seeds != N) ----
echo "--- prep: learned_markov LOSO hotsets (native YC) ---" | tee -a "$LOG"
for N in $SEEDS; do
  TRAIN=$(python3 -c "print(' '.join(str(s) for s in range(1,11) if s!=$N))")
  echo "  fold $N: train on {$TRAIN}" | tee -a "$LOG"
  python3 strategies/learned/train_markov.py --db "$DBPATH" --classify "$CLPATH" \
    --w YC --layout orig --test-seed "$N" --train-seeds $TRAIN \
    --budget 14,28 --workload-pattern 'workloads_refined/traces/seeds/workload_YC_{s}.txt' \
    --artifact-dir "$OUT/models" --runs-dir "$HS" >>"$LOG" 2>&1 \
    || { echo "  !! train_markov FAILED fold $N -- STOP" | tee -a "$LOG"; exit 1; }
done

# ---- fail-loud gate: every hotset/model an arm will read must exist BEFORE any measure ----
require() { [[ -f "$1" ]] || { echo "  !! MISSING required hotset: $1 -- STOP" | tee -a "$LOG"; exit 1; }; }
echo "--- gate: master hotsets + per-fold learned models ---" | tee -a "$LOG"
USED=("$AR/hot2e_YC_orig_K10.csv" "$AR/hot2e_YC_orig_K500.csv"   # 2e_K10, 2e_K500
      "$AR/hotpages_yc.csv" "$SR/hotpages_yc.csv"              # 2d; 2f_slru and lp
      "$AR/freqdump_YC_orig_N14.csv" "$AR/freqdump_YC_orig_N28.csv")  # 2f_top14, 2f_top28
for N in $SEEDS; do
  USED+=("$HS/learned_markov_YC_orig_N14_test${N}.csv" "$HS/learned_markov_YC_orig_N28_test${N}.csv")
done
for f in "${USED[@]}"; do require "$f"; done
sha256sum -- "${USED[@]}" > "$OUT/hotsets.sha256" || { echo "  !! cannot hash the hotsets -- STOP" | tee -a "$LOG"; exit 1; }
echo "  gate OK" | tee -a "$LOG"
fi

# need <run> <strategies>: fold N's <run>/summary.csv has a row for each comma-separated strategy
need() {
  local s
  for s in ${2//,/ }; do
    awk -F, -v s="$s" 'NR == 1 { for (i = 1; i <= NF; i++) if ($i == "strategy") c = i; next }
                       c && $c == s { found = 1 } END { exit !found }' "$OUT/seed${N}/$1/summary.csv" 2>/dev/null \
      || { echo "  !! fold $N: $1 has no summary row for $s -- STOP" | tee -a "$LOG"; exit 1; }
  done
}

# ---- (1) measure: per fold, 3 families, merged into seed{N}/summary.csv ----
for N in $SEEDS; do
  echo "--- fold $N: Run-A ours+refs (baseline auto) ---" | tee -a "$LOG"
  python3 -c "
import sys, run_experiment_ycsb as R
R.WORKLOADS['YC'] = R.ROOT / 'workloads_refined/traces/seeds/workload_YC_${N}.txt'
sys.argv = ['run_experiment_ycsb.py','run','--workload','YC','--db','orig',
            '--strategy','$OURS','--pread-reps','$PREAD_REPS','--async-reps','$ASYNC_REPS',
            '--cpu','$CPU','--outdir','$OUT/seed${N}/main']
R.main()
" >>"$LOG" 2>&1 || { echo "  !! Run-A FAILED fold $N -- STOP" | tee -a "$LOG"; exit 1; }

  echo "--- fold $N: Run-B lp (pread-only, no baseline) ---" | tee -a "$LOG"
  python3 -c "
import sys, run_experiment_ycsb as R
R.WORKLOADS['YC'] = R.ROOT / 'workloads_refined/traces/seeds/workload_YC_${N}.txt'
sys.argv = ['run_experiment_ycsb.py','run','--workload','YC','--db','orig','--no-baseline',
            '--strategy','$LP','--pread-reps','$PREAD_REPS','--async-reps','0',
            '--cpu','$CPU','--outdir','$OUT/seed${N}/lp']
R.main()
" >>"$LOG" 2>&1 || { echo "  !! Run-B FAILED fold $N -- STOP" | tee -a "$LOG"; exit 1; }

  echo "--- fold $N: Run-C learned (--seed $N, no baseline) ---" | tee -a "$LOG"
  python3 run_experiment_ycsb.py run --seed "$N" --workload YC --db orig --no-baseline \
    --strategy "$LEARNED" --pread-reps "$PREAD_REPS" --async-reps "$ASYNC_REPS" \
    "${LEARNED_DIR[@]}" --cpu "$CPU" --outdir "$OUT/seed${N}/learned" >>"$LOG" 2>&1 \
    || { echo "  !! Run-C FAILED fold $N -- STOP" | tee -a "$LOG"; exit 1; }

  need main "baseline,$OURS"
  need lp "$LP"
  need learned "$LEARNED"
  # merge the 3 families for this fold (header once, then all data rows)
  for kind in raw summary; do
    { head -1 "$OUT/seed${N}/main/$kind.csv"
      for d in main lp learned; do tail -n +2 "$OUT/seed${N}/$d/$kind.csv"; done
    } > "$OUT/seed${N}/$kind.csv"
  done
  echo "  fold $N done: $(tail -n +2 "$OUT/seed${N}/summary.csv" | wc -l) summary rows" | tee -a "$LOG"
done

# ---- (2) merge all folds (prepend seed column so folds are distinguishable) ----
echo "--- merge all folds ---" | tee -a "$LOG"
for kind in raw summary; do
  first=1; : > "$OUT/$kind.csv"
  for N in $SEEDS; do
    f="$OUT/seed${N}/$kind.csv"
    [[ -f "$f" ]] || { echo "  !! missing $f" | tee -a "$LOG"; continue; }
    if [[ $first -eq 1 ]]; then { printf 'seed,'; head -1 "$f"; } >> "$OUT/$kind.csv"; first=0; fi
    tail -n +2 "$f" | sed "s/^/${N},/" >> "$OUT/$kind.csv"
  done
done
echo "=== done $(date -u +%FT%TZ)  summary=$OUT/summary.csv "\
"($(tail -n +2 "$OUT/summary.csv" | wc -l) rows) ===" | tee -a "$LOG"
