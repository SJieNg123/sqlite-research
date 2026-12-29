#!/bin/bash
L=/home/sjie/restored-u03/sqlite-lg1
FB=/home/sjie/restored-u03/sqlite-final-batch
OLD=/home/sjie/restored-u03/sqlite-c3-old
DG=/home/sjie/restored-u03/sqlite-diag-c3a
RES=$L/results/20261229-625bead16f6f-c8c813b3aa88
OUT=$RES/diag
cd "$L" && setsid nohup taskset -c 0-7 python3 tools/lg1_monitor.py "$FB" "$OUT" > "$OUT.monitor.log" 2>&1 < /dev/null &
cd "$FB" && BENCH_LOCK_WAIT=600 setsid nohup taskset -c 0-7 systemd-run --user --scope --quiet --unit=lg1-diag-c3a-$(date +%s) -- \
  scripts/bench_lock.sh python3 "$L/tools/lg1_diag_c3a.py" run "$FB" "$OLD" "$DG" "$OUT" > "$OUT.launcher.log" 2>&1 < /dev/null &
