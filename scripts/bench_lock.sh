#!/usr/bin/env bash
# bench_lock.sh — run one benchmark at a time, pinned to CCD1 (CPUs 8-15).
#
#   scripts/bench_lock.sh <command> [args...]   take the lock, then exec taskset -c 8-15 <command>
#   scripts/bench_lock.sh --status              print "free" or "held", then one "<state> <path>" line
#                                               per lock file, and exit 0 / 1. It reads /proc/locks and
#                                               takes no lock, so a runner started at the same moment
#                                               with flock -n cannot fail because of it
#
# Every benchmark in this repo goes through this wrapper (CLAUDE.md, Measurement protocol).
# CPUs 8-15 are the first threads of CCD1 (one L3); their SMT siblings 24-31 are outside the
# mask, so no two pinned processes share a physical core. A harness --cpu must be in 8-15: the
# harness's own sched_setaffinity can leave the mask, so run_experiment.cpu_flag refuses another core.
#
# The lock is LOCK_DEFAULT, one fixed path for every session, cron job, service and worktree on the
# host. /run/lock is the boot-time tmpfs that tmpfiles.d creates 1777 and never ages; it is outside
# XDG_RUNTIME_DIR, and systemd's PrivateTmp does not replace it as it does /tmp and /var/tmp.
# bench_lock_held.py reads LOCK_DEFAULT from this line.
# BENCH_LOCK_FILE  lock path for tests only: it splits the lock from every other benchmark
# BENCH_LOCK_WAIT  seconds to wait for each lock; 0 = fail at once (default 0). Long unattended
#                  batches (the final batch, LG1) set it, so a run queues behind a holder
#                  instead of failing (flock -w)
set -u
LOCK_DEFAULT=/run/lock/sqlite-research-bench.lock
LOCK="${BENCH_LOCK_FILE:-$LOCK_DEFAULT}"
# Copies of this script before the fixed path lock the path below; worktrees that have not merged
# main still run them. Until none is left, also hold that lock on fd 8, so old and new copies
# exclude each other. Empty when it is the same file as LOCK (BENCH_LOCK_FILE set), or when its
# directory is gone (the XDG_RUNTIME_DIR of a login that has ended, as a tmux shell can keep), where
# no old copy can open it either.
LEGACY="${BENCH_LOCK_FILE:-${XDG_RUNTIME_DIR:-/tmp}/sqlite-research-bench.lock}"
[ "$LEGACY" != "$LOCK" ] && [ -d "${LEGACY%/*}" ] || LEGACY=
CPUS=8-15

state() {
  # Held = some process has a FLOCK on the lock file's device and inode in /proc/locks. Lines of
  # processes still waiting for a lock start with "->" and are not holders.
  [ -e "$1" ] || { echo free; return; }
  read -r dev ino < <(stat -L -c '%D %i' "$1")     # st_dev of the file's filesystem, in hex
  dev=$((16#$dev))
  maj=$(( ((dev >> 8) & 0xfff) | ((dev >> 32) & ~0xfff) ))   # the kernel's new_encode_dev split
  min=$(( (dev & 0xff) | ((dev >> 12) & ~0xff) ))
  while read -r _ kind _ _ _ dev _; do
    [ "$kind" = FLOCK ] || continue
    IFS=: read -r a b c <<<"$dev"
    if [ $((16#$a)) -eq "$maj" ] && [ $((16#$b)) -eq "$min" ] && [ "$c" = "$ino" ]; then
      echo held; return
    fi
  done <<<"$(cat /proc/locks)"   # one read: /proc/locks read line by line skips entries while other locks change
  echo free
}

if [ "${1:-}" = "--status" ]; then
  all=free lines=
  for f in "$LOCK" ${LEGACY:+"$LEGACY"}; do
    s=$(state "$f"); [ "$s" = free ] || all=held
    lines+="$s $f"$'\n'
  done
  printf '%s\n%s' "$all" "$lines"
  [ "$all" = free ]; exit
fi

exec 9>"$LOCK"
[ -z "$LEGACY" ] || exec 8>"$LEGACY"
[ $# -gt 0 ] || { sed -n '2,22p' "$0"; exit 2; }

take() {
  if [ "$WAIT" -gt 0 ]; then flock -w "$WAIT" "$1"; else flock -n "$1"; fi || {
    echo "bench_lock: $2 is held by another benchmark; refusing to run two at once" >&2; exit 75; }
}
WAIT="${BENCH_LOCK_WAIT:-0}"
take 9 "$LOCK"
[ -z "$LEGACY" ] || take 8 "$LEGACY"
echo "bench_lock: holding $LOCK${LEGACY:+ and $LEGACY}, cpus=$CPUS, pid=$$" >&2
exec taskset -c "$CPUS" "$@"
