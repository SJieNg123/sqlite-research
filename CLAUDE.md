# T210 VLDB revision

Goal: answer the 5 points in the T210 review (cos/briefings/2026-11-05-sqlite-paper-vldb-review/).

## Measurement protocol (do not change)

- Paired baseline, 10 workload instances, bootstrap CI, pre-registered margin.
- Every benchmark runs through scripts/bench_lock.sh (flock). Never run two at once.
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
