#!/usr/bin/env bash
# run_r1.sh — every registered run of prereg/R1a.md, then prereg/R1b.md.
#
#   scripts/bench_lock.sh scripts/run_r1.sh   run (or resume) the whole registration
#   R1_DRY_RUN=1 scripts/run_r1.sh            print the plan, the output directory and the run count; run nothing
#
# The whole pass runs under one bench lock (one benchmark at a time, CPUs 8-15): the script
# stops unless scripts/bench_lock.sh started it, and its runs are plain children under that
# lock, so no other benchmark starts between two runs. BENCH_LOCK_WAIT=<s> on the
# bench_lock.sh call waits for the lock instead of failing at once.
# Each harness call runs inside scripts/cpu_guard.py record, which writes <run>/attempt-N/guard_records.tsv
# (load, PSI, MemAvailable before and after) and passes the harness exit code through. Record only.
# Output: results/<date>-<git-sha>-<config-hash>/ with R1a/ and R1b/ run directories,
# config.txt, env.txt, index.tsv, and DONE when every run has finished.
# Append-only: nothing in results/ is overwritten or deleted. Re-running resumes:
# a run with .done is skipped; an interrupted run keeps its attempt-N directory and
# the next attempt gets attempt-(N+1).
#
# R1_SCRATCH       R1b competitor files (default ~/r1-scratch; never inside results/)
# The final batch runs one seed's part of the registration at a time (scripts/final_batch.py):
# R1_SEEDS         seeds to run (default "1 2 3 4 5 6 7 8 9 10")
# R1_ONLY          extended regex; only the runs whose id matches it are planned
# R1_OUT           output directory (default results/<date>-<git-sha>-<config-hash>)
# A subset is part of the configuration: config.txt and the config hash record it.
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$REPO"
BH=pipeline/engine/benchmark_harness/benchmark_harness
DB=pipeline/preparation/layout_rewriter/runs/test.db
DROP=/usr/local/sbin/drop-caches
SCRATCH="${R1_SCRATCH:-$HOME/r1-scratch}"
SHM="/dev/shm/r1-$(id -u)"            # per-op CSVs land in tmpfs, then go gzipped into results/
DRY="${R1_DRY_RUN:-0}"
SEEDS=${R1_SEEDS:-$(seq 1 10)}
ONLY="${R1_ONLY:-}"

die() { echo "run_r1: $*" >&2; exit 1; }

# ---- preflight -------------------------------------------------------------
[ -z "$(git status --porcelain --untracked-files=no)" ] || die "tracked files have uncommitted changes; the git sha must describe the code"
for f in prereg/R1a.md prereg/R1b.md prereg/design/R1a_probe_predictions.csv; do
  git ls-files --error-unmatch "$f" >/dev/null 2>&1 || die "$f is not committed (prereg must precede the runs)"
done
[ -x "$BH" ] && [ -s "$DB" ] || die "missing $BH or $DB"
[ -u "$DROP" ] || die "$DROP missing or not setuid"
for w in a b c; do for s in $SEEDS; do [ -s "workloads/workload_${w}_${s}.txt" ] || die "missing workload_${w}_${s}.txt"; done; done

hash_of() { sha256sum "$1" | cut -c1-64; }
CONFIG=$(printf '%s\n' \
  "run_r1.sh $(hash_of "$0")" \
  "prereg/R1a.md $(hash_of prereg/R1a.md)" \
  "prereg/R1b.md $(hash_of prereg/R1b.md)" \
  "prereg/design/R1a_probe_predictions.csv $(hash_of prereg/design/R1a_probe_predictions.csv)" \
  "benchmark_harness $(hash_of "$BH")" \
  "test.db $(hash_of "$DB")")
[ -z "${R1_SEEDS:-}$ONLY" ] || CONFIG+=$'\n'"subset seeds=$(echo $SEEDS) only=$ONLY"
CONFIG_HASH=$(printf '%s\n' "$CONFIG" | sha256sum | cut -c1-12)
SHA=$(git rev-parse --short=12 HEAD)
EXISTING=$(ls -d results/*-"$SHA"-"$CONFIG_HASH" 2>/dev/null | tail -1)
OUT="${R1_OUT:-${EXISTING:-results/$(date +%Y%m%d)-$SHA-$CONFIG_HASH}}"
[ -e "$OUT/DONE" ] && { echo "run_r1: $OUT is already complete"; exit 0; }

# ---- plan --------------------------------------------------------------------
PLAN=()        # "id|scope|args..."
COMMON="--db $DB --readonly --require-read-first --warm-cpu-ms 10 --cpu 10 --drop-caches-script $DROP"
# R1a: groups B (pager, SQLite default cache) and C (current harness config);
# N=1000 x 5 reps (the only judged N), sweep N in {0,1,10,100} x 1 rep; seeds 1-10; A, B, C.
for s in $SEEDS; do for w in a b c; do
  W="--workload workloads/workload_${w}_${s}.txt"
  for r in 1 2 3 4 5; do for g in B C; do
    G=""; [ "$g" = B ] && G="--mmap-size 0 --cache-size -2000"
    PLAN+=("R1a/$g-${w^^}-s$s-N1000-r$r|0|$COMMON $W $G --pre-cold-ops 1000")
  done; done
  for N in 0 1 10 100; do for g in B C; do
    G=""; [ "$g" = B ] && G="--mmap-size 0 --cache-size -2000"
    P=""; [ "$N" -gt 0 ] && P="--pre-cold-ops $N"
    PLAN+=("R1a/$g-${w^^}-s$s-N$N-r1|0|$COMMON $W $G $P")
  done; done
done; done
# R1b: stream arm (A, B, C x {1.0,0.5,0.25,0.1,inf}) and hot arm (A x {1.0,0.5,0.25,0.1}),
# seed-major so a partial run still covers whole instances; then the three sensitivity cells.
R1B="--reset cgroup-pressure --invocations 5 --ops-per-invocation 200 --idle-s 60 --quiesce-s 2 \
--anon-rate-mibps 32 --stream-turnover 1 --hot-ratio 0.5 --hot-pages-per-s 500 --scratch-dir $SCRATCH \
--measure-ops 200 --anon-cpu 12 --competitor-cpu 14"
for s in $SEEDS; do
  for w in a b c; do for lv in 1.0 0.5 0.25 0.1 inf; do
    PLAN+=("R1b/stream-${w^^}-r$lv-s$s|1|$COMMON --workload workloads/workload_${w}_${s}.txt $R1B --pressure-ratio $lv --competitor stream")
  done; done
  for lv in 1.0 0.5 0.25 0.1; do
    PLAN+=("R1b/hot-A-r$lv-s$s|1|$COMMON --workload workloads/workload_a_${s}.txt $R1B --pressure-ratio $lv --competitor hot")
  done
done
for s in $SEEDS; do
  for sens in "T300|--idle-s 300" "anon512|--anon-rate-mibps 512" "turnover4|--stream-turnover 4"; do
    PLAN+=("R1b/sens-${sens%%|*}-A-r0.1-s$s|1|$COMMON --workload workloads/workload_a_${s}.txt $R1B --pressure-ratio 0.1 --competitor stream ${sens#*|}")
  done
done

if [ -n "$ONLY" ]; then
  KEPT=(); for p in "${PLAN[@]}"; do [[ "${p%%|*}" =~ $ONLY ]] && KEPT+=("$p"); done
  [ "${#KEPT[@]}" -gt 0 ] || die "R1_ONLY=$ONLY matches no run"
  PLAN=("${KEPT[@]}")
fi
n_r1a=$(printf '%s\n' "${PLAN[@]}" | grep -c '^R1a/'); n_r1b=$(printf '%s\n' "${PLAN[@]}" | grep -c '^R1b/')
echo "run_r1: output $OUT"
echo "run_r1: ${#PLAN[@]} runs (R1a $n_r1a, R1b $n_r1b)"
if [ "$DRY" = 1 ]; then printf '%s\n' "${PLAN[@]}" | cut -d'|' -f1 | sed -n '1,3p;539,543p;$p'; exit 0; fi

# ---- one-time setup (append-only) ----------------------------------------------
python3 scripts/bench_lock_held.py 2>/dev/null || die "run it as scripts/bench_lock.sh scripts/run_r1.sh: this process does not hold the bench lock"
T=$(mktemp -d)                       # the installed binary must be HEAD's source, built here
sh -c "cd pipeline/engine/benchmark_harness && gcc -O2 -I. -o '$T/bh' benchmark_harness.c sqlite3.c -lpthread -ldl -lm" \
  && cmp -s "$T/bh" "$BH" || die "installed benchmark_harness differs from a fresh build of HEAD (rebuild it first)"
rm -f "$T/bh"; rmdir "$T"
mkdir -p "$OUT" "$SHM"
[ -e "$OUT/config.txt" ] || { echo "git $(git rev-parse HEAD)"; echo "$CONFIG"; echo "config_hash $CONFIG_HASH"; } > "$OUT/config.txt"
[ -e "$OUT/run_r1.sh" ] || cp "$0" "$OUT/run_r1.sh"
[ -e "$OUT/env.txt" ] || {
  echo "date $(date -u +%FT%TZ)"; echo "kernel $(uname -r)"
  echo "lru_gen $(cat /sys/kernel/mm/lru_gen/enabled 2>/dev/null) min_ttl_ms $(cat /sys/kernel/mm/lru_gen/min_ttl_ms 2>/dev/null)"
  echo "swappiness $(cat /proc/sys/vm/swappiness)"
  for k in scaling_driver scaling_governor energy_performance_preference; do echo "$k $(cat /sys/devices/system/cpu/cpu10/cpufreq/$k 2>/dev/null)"; done
  echo "boost $(cat /sys/devices/system/cpu/cpufreq/boost 2>/dev/null) thp $(cat /sys/kernel/mm/transparent_hugepage/enabled)"
  echo "lscpu -e:"; lscpu -e=CPU,CORE,NODE,CACHE
} > "$OUT/env.txt"
[ -e "$OUT/index.tsv" ] || printf 'id\tattempt\trc\tstart_utc\tend_utc\n' > "$OUT/index.tsv"
if [ "$n_r1b" -gt 0 ] && { [ "$(stat -c %s "$SCRATCH/stream.bin" 2>/dev/null)" != 2147483648 ] || [ "$(stat -c %s "$SCRATCH/hot.bin" 2>/dev/null)" != 134217728 ]; }; then
  mkdir -p "$SCRATCH"
  sh -c "dd if=/dev/urandom of='$SCRATCH/stream.bin' bs=1M count=2048 conv=fsync status=none && \
                 dd if=/dev/urandom of='$SCRATCH/hot.bin' bs=1M count=128 conv=fsync status=none" || die "scratch files"
fi

# ---- runs ---------------------------------------------------------------------
fails=0; done_n=0; i=0
for p in "${PLAN[@]}"; do
  i=$((i + 1)); id="${p%%|*}"; rest="${p#*|}"; scope="${rest%%|*}"; args="${rest#*|}"
  d="$OUT/$id"
  if [ -e "$d/.done" ]; then done_n=$((done_n + 1)); continue; fi
  n=1; while [ -e "$d/attempt-$n" ]; do n=$((n + 1)); done
  a="$d/attempt-$n"; mkdir -p "$a"
  csv="$SHM/$(echo "$id" | tr '/' '_')-$n.csv"
  wrap=(); [ "$scope" = 1 ] && wrap=(systemd-run --user --scope -q -p MemorySwapMax=0 --)
  # shellcheck disable=SC2206
  cmd=("${wrap[@]}" "$BH" $args --record-dir "$a" --output "$csv")
  printf '%q ' "${cmd[@]}" > "$a/cmd.txt"; echo >> "$a/cmd.txt"
  start=$(date -u +%FT%TZ)
  # record-only load guard around the harness call (never waits, never voids; R1's macros are counts).
  # The runner leaves the harness CPUs (10; R1b also 12 and 14) and their SMT siblings alone.
  python3 scripts/cpu_guard.py record --recdir "$a" --tag "$id" --harness-cpu 10 --harness-cpu 12 --harness-cpu 14 -- \
    "${cmd[@]}" > "$a/stdout.txt" 2> "$a/stderr.txt"; rc=$?
  end=$(date -u +%FT%TZ)
  for f in "$SHM/$(echo "$id" | tr '/' '_')-$n"*.csv; do
    [ -f "$f" ] && gzip -c "$f" > "$a/$(basename "$f").gz" && rm -f "$f"
  done
  printf '%s\t%s\t%s\t%s\t%s\n' "$id" "$n" "$rc" "$start" "$end" >> "$OUT/index.tsv"
  if [ "$rc" -eq 0 ]; then touch "$d/.done"; done_n=$((done_n + 1)); else fails=$((fails + 1)); echo "$id attempt-$n rc=$rc" >> "$OUT/failures.txt"; fi
  echo "[$i/${#PLAN[@]}] $id rc=$rc $end"
done

if [ "$done_n" -eq "${#PLAN[@]}" ]; then
  { echo "completed $(date -u +%FT%TZ)"; echo "runs ${#PLAN[@]} (R1a $n_r1a, R1b $n_r1b), all rc=0"; echo "git $(git rev-parse HEAD) config_hash $CONFIG_HASH"; } > "$OUT/DONE"
  echo "run_r1: DONE -> $OUT/DONE"
else
  echo "run_r1: $fails run(s) failed this pass (see $OUT/failures.txt); rerun the script to retry them. No DONE written."
  exit 1
fi
