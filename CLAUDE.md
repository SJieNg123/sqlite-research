# T210 VLDB revision

Goal: answer the 5 points in the T210 review (cos/briefings/2026-11-05-sqlite-paper-vldb-review/).

## Measurement protocol (do not change)

- Paired baseline, 10 workload instances, bootstrap CI, pre-registered margin.
- Every benchmark runs through scripts/bench_lock.sh (flock on /run/lock/sqlite-research-bench.lock, one path for every session and worktree). Never run two at once. BENCH_LOCK_FILE moves the lock and so splits it from every other benchmark: tests only.
- Results are append-only: results/<date>-<git-sha>-<config-hash>/. Never overwrite or delete.
- A change to the measurement path is checked by rerunning an old configuration with the old binary and the new one interleaved on the same day, against a margin registered before the run. Never compare with a historical batch's CI: the machine drifts (cold reads here were about 36% faster in December 2026 than in unified_v7).

## Integrity

- Before a new experiment, write prereg/<id>.md (hypothesis, metric, margin, decision rule) and commit it.
- Never edit a committed prereg file; add a new one with the reason.
- Report every outcome, including null and negative ones.
- Numbers in main.tex come only from generated macro files. Never type a number by hand.
- Log non-trivial decisions with /pstack:show-me-your-work.

## Safety

- Ask before any AWS deploy, any command that costs money, and any git push.
- Do not run heavy builds or parallel agents while a benchmark is running.
- Each session works in its own worktree (`git worktree add ../<name> <branch>`). Never switch the branch of the shared checkout; another session may be reading it.
- The repository is public. After cloning, run `git config core.hooksPath tools/git-hooks`; its commit-msg hook removes Co-Authored-By and Claude-Session trailers, and the Git LFS hooks (pre-push uploads the LFS objects, such as test.db) live there too. Git looks for the hook in each worktree's own `tools/git-hooks`, so a branch without that directory runs no hook and gives no warning: merge main into it before committing.

## Decisions (do not revisit without the PI)

- Report both baseline settings: harness (mmap + cache_size=0) and SQLite default.
- Cold start is the main storyline. The platform is AWS Lambda (on-demand, no provisioned concurrency or SnapStart).
- Lambda is the held-out platform for the #4 cost model. Do not run or read any Lambda latency measurement before predictions/ for Lambda is committed.
- Numbers that the paper compares with each other come from one build and one batch, with the settings run in rotation. The paper uses only the latest batch.
- Decision A's SQLite-default baseline belongs to the final batch. It runs in rotation with the #3 dispatch modes, the init-overlap lead-time sweep and the strategies, never on its own beforehand. The \todo in main.tex §4.2 stays until the final batch has run.
- Decision B (review #2): the paper goes onto AWS Lambda.
- "One build, one batch" holds per platform. The Lambda timed batch runs after #3 and #4, in held-out order. Before it runs, the #3 dispatch modes are ported into the R2 handler and rotate in that batch with the strategies and both baseline settings. They include a mode that sends the hints from another thread during init, because R2a's reasoning suggests request-path prefetch does not pay on squashfs.

PI decisions of 2026-12-18:

1. The first contribution is rewritten as a decision rule for when to prefetch on the request path, and the rule is fixed before the final batch runs.
2. Workloads run 10 instances × 10 repetitions.
3. The workstation lead-time grid is L ∈ {0, 0.04, 0.2, 2, 5} ms for every plan, hybrid runs only at L = 0, and Lambda's grid is set separately from the send times #4 predicts.
4. Configuration b (CPUQuota 7%) stays and is compared with a new final-batch control u_w200 (200 ms idle, no quota); b waits for L with a sleep and records the actual lead, the L validity rule applies only to configuration a, and b's predictions are intervals only.
5. The CPU governor stays powersave, and the finished calibrations are not rerun.
6. Lambda's L_miss is the probe value the paper has already published (copied in notes/lambda-lmiss-input.md, the only Lambda number the prediction session may read), used as a platform input; what Lambda holds out is dT, the best region and the crossover M*.
7. The workstation final batch's R3 settings are held out too, as a second tier; the second host's earlier results count only as retrodiction, and whether it runs new conditions depends on the schedule.
8. Lambda runs both SQLite settings (harness and SQLite default), provided the cost stays within budget.
9. The cold-read drift since v7 is not investigated, and the paper reports only the final batch's environment.
