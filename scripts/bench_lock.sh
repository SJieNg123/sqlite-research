#!/usr/bin/env bash
# bench_lock.sh — run one benchmark at a time, pinned to CCD1 (CPUs 8-15).
#
#   scripts/bench_lock.sh <command> [args...]   take the lock, then exec taskset -c 8-15 <command>
#   scripts/bench_lock.sh --status              print "free" or "held" and exit 0 / 1. It reads
#                                               /proc/locks and takes no lock, so a runner started at
#                                               the same moment with flock -n cannot fail because of it
#
# Every benchmark in this repo goes through this wrapper (CLAUDE.md, Measurement protocol).
# CPUs 8-15 are the first threads of CCD1 (one L3); their SMT siblings 24-31 are outside the
# mask, so no two pinned processes share a physical core. A harness --cpu must be in 8-15: the
# harness's own sched_setaffinity can leave the mask, so run_experiment.cpu_flag refuses another core.
#
# BENCH_LOCK_FILE  lock path (default: $XDG_RUNTIME_DIR or /tmp, per user)
# BENCH_LOCK_WAIT  seconds to wait for the lock; 0 = fail at once (default 0). Long unattended
#                  batches (the final batch, LG1) set it, so a run queues behind a holder
#                  instead of failing (flock -w)
set -u
LOCK="${BENCH_LOCK_FILE:-${XDG_RUNTIME_DIR:-/tmp}/sqlite-research-bench.lock}"
WAIT="${BENCH_LOCK_WAIT:-0}"
CPUS=8-15

if [ "${1:-}" = "--status" ]; then
  # Held = some process has a FLOCK on the lock file's device and inode in /proc/locks. Lines of
  # processes still waiting for a lock start with "->" and are not holders.
  [ -e "$LOCK" ] || { echo free; exit 0; }
  read -r dev ino < <(stat -L -c '%D %i' "$LOCK")     # st_dev of the file's filesystem, in hex
  dev=$((16#$dev))
  maj=$(( ((dev >> 8) & 0xfff) | ((dev >> 32) & ~0xfff) ))   # the kernel's new_encode_dev split
  min=$(( (dev & 0xff) | ((dev >> 12) & ~0xff) ))
  while read -r _ kind _ _ _ dev _; do
    [ "$kind" = FLOCK ] || continue
    IFS=: read -r a b c <<<"$dev"
    if [ $((16#$a)) -eq "$maj" ] && [ $((16#$b)) -eq "$min" ] && [ "$c" = "$ino" ]; then
      echo held; exit 1
    fi
  done < /proc/locks
  echo free; exit 0
fi

exec 9>"$LOCK"
[ $# -gt 0 ] || { sed -n '2,19p' "$0"; exit 2; }

if [ "$WAIT" -gt 0 ]; then flock -w "$WAIT" 9; else flock -n 9; fi || {
  echo "bench_lock: $LOCK is held by another benchmark; refusing to run two at once" >&2; exit 75; }
echo "bench_lock: holding $LOCK, cpus=$CPUS, pid=$$" >&2
exec taskset -c "$CPUS" "$@"
