Held-out judgement of the Lambda layer (R2 timed batch) by prereg/R4.md 判定規則, prereg/R4-amend1.md
and prereg/R4-judge.md (8bfc25b). The workstation layer (T2-a, T2-sleep) has no data yet: its records
are 無實測 and its labels 不完整 until the final batch runs.

inputs
  predictions  predictions/heldout.json at 17927e6 (identical in r4-costmodel and r2-lambda)
  R2 data      r2-lambda 88f3d0e results/20261223-9c2e2f82bad2-1e5283ed9e34/r2.jsonl, read from the
               commit (git archive), SHA256SUMS checked OK; r2.jsonl sha256
               3656d4c6a11a3abed61a7c5498e064da4359cc39ccfcc75acffa00c52d4712e2
  lead grid    r2-lambda 5bf0ec0 deployment/lambda/r2/lead_grid.json (the judge's default)
  code         r4-costmodel 6d6f21b: model/judge_adapters.py, model/judge_heldout.py

commands (repo root of r4-costmodel; R2W = the r2-lambda worktree at 88f3d0e)
  python3 -I model/judge_adapters.py --predictions predictions/heldout.json \
      --r2 <88f3d0e>/results/20261223-9c2e2f82bad2-1e5283ed9e34/r2.jsonl --out runs.csv
  python3 -I model/judge_heldout.py --predictions $R2W/predictions/heldout.json --repo $R2W \
      --runs runs.csv --results-dir results/20261223-9c2e2f82bad2-1e5283ed9e34 --out OUT
  The order check runs in r2-lambda's history, where the result directory is committed.

files
  summary.txt, records.tsv, cells.tsv, mstar.tsv   judge_heldout.py's output, unedited
  runs.csv.drops.tsv                               judge_adapters.py's drops, unedited
  runs.csv (80970 rows) is not committed: it is rebuilt by the first command;
  sha256 d780b6de779df6184003e79501e6f9a0d86db4b89ce4eb57829582f6e0d44dee
