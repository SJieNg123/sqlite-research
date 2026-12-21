set -e
cd /home/sjie/restored-u03/sqlite-r4-costmodel
cc -O2 -I pipeline/engine/benchmark_harness -o model/microbench/build/probe/probe model/probes/readaround_probe.c pipeline/engine/benchmark_harness/sqlite3.c -lpthread -ldl -lm
cp pipeline/preparation/layout_rewriter/runs/test.db model/microbench/build/probe/copy.db
for id in 155 590000; do
  for arm in none:  roots:2,3,4  layers5:2,3,4,674,675  page1:1  interior92:2,3,4,674,675,1267,1588,1589,1640,1641,1866,2390,2909,3071,3183,3433,3964,4479,4552,4699,4998,5532,5598,5864,6053,6570,6729,7092,7155,7622,7959,8150,8471,8673,9178,9711,9756,10227,10626,10758,11052,11284,11808,12175,12243,12357,12385,12873,13392,13674,13925,14374,14499,15060,15068,15596,15685,16117,16363,16555,16605,17083,17552,17565,18071,18599,18853,18963,19142,19638,20128,20156,20346,20679,21202,21422,21724,22262,22737,22786,22894,23042,23203,23334,23882,24092,24408,24552,24960,25412,25481,26007; do
    model/microbench/build/probe/probe model/microbench/build/probe/copy.db $id ${arm%%:*} ${arm#*:}
    echo
  done
done
