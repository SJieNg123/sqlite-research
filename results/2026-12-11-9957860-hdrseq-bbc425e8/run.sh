set -euo pipefail
cd /home/sjie/restored-u03/sqlite-r4-costmodel
export BENCH_LOCK_WAIT=7200
echo "step 1 start $(date -u +%T)"
scripts/bench_lock.sh python3 -I model/probes/header_ra_probe.py run
NEW=$(ls -d results/*-9957860-hdrprobe-02c65ceb)
python3 -I - "$NEW" <<'PY'
import csv, sys
old = list(csv.DictReader(open("results/2026-12-10-ea3fc66-hdrprobe-02c65ceb/raw.csv")))
new = list(csv.DictReader(open(sys.argv[1] + "/raw.csv")))
cols = list(old[0])
diff = [i for i, (a, b) in enumerate(zip(old, new)) if any(a[c] != b[c] for c in cols)]
z = [i for i, r in enumerate(new) if int(r["resident_after_reset"]) != 0]
print(f"step 1 compare: old {len(old)} rows, new {len(new)} rows, rows differing on the original columns {len(diff)}; "
      f"rows with pages resident after the reset {len(z)}")
for i in diff[:10]:
    first = " <- the original B's first cell after its copy was made" if i == 0 else ""
    print(f"  row {i}{first}\n    old {[old[i][c] for c in ('workload','seed','plan','delivery','rep','accesses','after')]}\n"
          f"    new {[new[i][c] for c in ('workload','seed','plan','delivery','rep','accesses','after')]}")
for i in z[:10]:
    print(f"  Z row {i}: {new[i]['resident_after_reset']} pages")
print("original B first cell differs:", 0 in diff)
sys.exit(0 if len(old) == len(new) and not diff and not z else 3)
PY
echo "step 2 start $(date -u +%T)"
scripts/bench_lock.sh python3 -I model/probes/header_seq_probe.py run
C=$(ls -d results/*-9957860-hdrseq-*)
python3 -I model/probes/header_seq_judge.py "$C" "$NEW"
echo "done $(date -u +%T)"
