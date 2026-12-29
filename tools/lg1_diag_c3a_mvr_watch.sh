#!/bin/bash
# Every 30 s until OUT/DONE: UTC time and the number of processes named mvr-cli (no user names).
OUT=$1; LOG=$2
printf 'utc\tmvr_cli_processes\n' > "$LOG"
while [ ! -f "$OUT/DONE" ]; do printf '%s\t%s\n' "$(date -u +%FT%TZ)" "$(pgrep -c -x mvr-cli)" >> "$LOG"; sleep 30; done
