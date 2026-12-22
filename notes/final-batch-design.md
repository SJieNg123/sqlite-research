# Final batch: entry-script design

Status: the design of 2026-12-21, implemented in `scripts/final_batch.py`, `tools/final_batch_plan.py`, `tools/final_batch_hotsets.py` and `tools/final_batch_coverage.py`. The sections "Frozen hotsets" and "After the batch" record the PI decisions of 2026-12-22, and "Inputs git does not see" and "What the checks defend against" the guardrail rounds of the same day.

## Frozen hotsets (PI decisions of 2026-12-22)

- **No hotset is generated in the batch.** A set that follows page residency may not come out byte for byte the same twice, and a regenerated set that differed would void the block. Every runner copies its hotsets from committed files, as `run_r3.py` always read its page lists.
- **One list, one store.** `config/final_batch_hotsets.json` holds the 120 prediction-path files with the sha256 of `git show 17927e6:<path>`, and for each invocation the sha256 of every hotset file its runner puts in `work/`, or `run_r3.py` in `plans/` (`delivered`): 2,111 files. The bytes of an entry are `hotsets/final_batch/<sha256>.csv`: 794 files, 12.0 MB. `tools/final_batch_hotsets.py generate` made both with the runners' own code and stopped if a built hotset differed from unified_v7's.
- **What is in the store.**
  - Families A to E, the grace check and the RAM runs: unified_v7's delivered files, byte for byte. Family A's are the 120 prediction-path files.
  - Family K (2e_K40, 2e_K92 on C and C_hit): built from the inputs committed in fac0a9f.
  - The head-to-head runs: the master hotsets, and the learned hotsets as `train_markov.py` trains them, which equal the files in `strategies/access/runs`.
  - The baseline's reference lists (`refhotset_*`, all pages of a database, read only by `--verify-hotset`).
  - `run_r3.py`'s page lists, five per workload and seed: its copies of the three prediction-path lists (`Skel`, `Skel+10`, `Dump`), and the two it derives from them, `Dump-Skel` (the hybrid arm's `--bg-plan`) and `union` (`--verify-hotset`), as `run_r3.plan_files` writes them. `oracle.csv` is not a hotset and is still computed from the database.
  - Aging's two t = 0 hotsets per seed and workload, generated on 2026-12-22 by `churn.py`'s own steps from each seed's first window. 39 of the 40 equal the files `results/aging_v2` used; seed 6's Short-Scan set differs from aging_v2's by one page and came out the same in four generations.
- **How a runner gets them.** The entry script starts `run_experiment.py run`, `run_experiment.py aging`, the head-to-head scripts and `run_r3.py` with `FROZEN_HOTSETS` (the invocation) and `FROZEN_HOTSETS_OUT` (its output directory). The runner then writes each hotset file at the path it always used by copying the store file (`scripts/frozen_hotsets.py`), so the harness and warmer commands are the ones of a run that builds its hotsets. `tests/test_frozen_hotsets.py` records both for every invocation and compares commands, order, the environment the harness starts in, delivery scripts and bytes.
- **The two variables stop at the runner.** `scripts/frozen_hotsets.py` takes them out of the runner's environment when it loads, so the harness, the warmer and drop-caches start in the environment they had at 6eb7022. One child gets them back: the runners' three calls of `gen_hotleaves.py` pass `frozen_hotsets.child_env()`, so that generator's refusal can fire. Off the frozen hotsets `child_env()` is `None` and the call is the one it was.
- **A step that would generate a hotset stops the run** when `FROZEN_HOTSETS` is set: `select_pages`, `build_hotset`, `--regen-hotsets`, aging's t = 0 builder, `train_markov.py` and `gen_hotleaves.py`. So does a hotset file the list or the store lacks.
- **The entry script refuses to start**, before it waits for the lock, unless the list names the prediction commit and the 120 paths that are fixed in `tools/final_batch_hotsets.py`, covers every hotset file the plan's runners write, each listed sha256 has its store file with those bytes, the store holds no other file, and the prediction-path files are the prediction commit's. The same check runs at every block start, and a block that fails it is void.
- **Nothing tracked changes during the batch.** At the start and at the end of every block, no tracked file of the batch worktree may differ from the commit, and the list's sha256 must be the one in batch.json. A block that fails either is void. A tracked file marked assume-unchanged or skip-worktree counts as changed, because `git status` does not compare it (`git ls-files -v`); `run` also refuses to start with one.
- **`finalize` makes the same checks and leaves out only what it did itself.** These are the R1 run logs of the done attempts, staged and unchanged since, and the files `--write-manifest` wrote, while each still has the sha256 `finalize` recorded in the batch directory's `finalize.json`. A log of a failed attempt staged by hand, or a manifest edited before any `finalize`, stops it.
- **Each invocation's hotset files are hashed into block.json.** An invocation that left anything but its frozen set fails the block.
- **The residency and selection files under `strategies/` are no longer inputs of the batch.** The list keeps their sha256 (`sources`) as the record of what the store was built from; `generate` and `verify` read them from the main checkout.

## Inputs git does not see (guardrail round of 2026-12-22)

- **The databases.** The plan's cells name three: `test.db` (tracked, Git LFS), and `test_typeaware.db` and `test_db_1gb.db`, which family C reads and git ignores. `final_batch_plan.databases` derives the set from the plan.
  - batch.json records the sha256 of each when the batch is created.
  - Every `run`, a first one or a resume, hashes them again under the lock and refuses on a difference. `finalize` does the same.
  - A block compares only `os.stat` of each (device, inode, size, mtime) with the stat taken at that hash, at its start and at its end. It never reads a database, because the bytes would be in the page cache when its first timed run starts. A difference voids the block.
  - ctime is not compared. A hard link to a database made or removed elsewhere, as by another session's worktree, moves ctime and changes no byte, and it voided a block. A change of content that keeps the other four is left to the sha256 of the next `run` and of `finalize`.
  - After each hash the database is taken out of the page cache again (`POSIX_FADV_DONTNEED`, as `scripts/check_readahead.py` does). Otherwise about 1.19 GB of the two family C databases stayed resident until the first harness's drop-caches. log.tsv records the pages still resident after the call.
  - No sha256 is compared with a reference outside the batch (a generator's output or an LFS oid). That waits for a PI decision.
- **The caller's environment.** A runner inherits the environment of the shell that starts the batch, as at 6eb7022, so the harness starts in the environment it always had. `tools/final_batch_env.py` lists every variable the files the batch starts read, each with a class.
  - Refused: `run` does not start, a first time or on a resume, while one is set, and names it. These are `EXPERIMENT_HARNESS`, `PREAD_REPS`, `ASYNC_REPS`, `R1_DRY_RUN`, the warmer's five `WARM_*` variables and `SQLITE_TMPDIR`.
  - Not refused any more, because no run of the plan can be changed by them: `RA_KB` (`run_experiment.py` and `run_experiment_ycsb.py`, the only callers of `env.sh`, overwrite it with `--ra-kb`), `R1_SCRATCH` (named only by R1b's runs, and the plan's `R1_ONLY` selects R1a) and `SQLITE_FORCE_PROXY_LOCKING` (macOS code, absent from the preprocessed `sqlite3.c`). Each has a test that checks that reason against the code.
  - Taken out by the entry script: `EXPERIMENT_ROOT`, `FROZEN_HOTSETS`, `FROZEN_HOTSETS_OUT`.
  - Set by the plan for every runner that reads them: `R1_SEEDS`, `R1_OUT`, `R1_ONLY`, `SEEDS`, `NATIVE_H2H_OUT`.
  - Without effect on what runs: the lock's variables, `HOME`, `TMPDIR` and the like.
  - Pinned: `PATH`. See "The interpreters" below.
  - `tests/test_final_batch_env.py` greps the started files and fails on a variable the table lacks.
  - What Python, bash, the loader and git read themselves is listed by hand (`RUNTIME`), because no grep of the started files finds it.
    - Refused: `PYTHONPATH`, `PYTHONHOME`, `PYTHONSAFEPATH`, `PYTHONNOUSERSITE`, `PYTHONUSERBASE`, `PYTHONINSPECT`, `PYTHONOPTIMIZE`, `PYTHONWARNINGS`, `PYTHONHASHSEED`, `LD_PRELOAD`, `LD_LIBRARY_PATH`, `LD_AUDIT`, `BASH_ENV`, `SHELLOPTS`, `BASHOPTS`, `POSIXLY_CORRECT`, `CDPATH`, and every other variable that starts with `PYTHON`, `LD_`, `BASH_FUNC_` or `GIT_`.
    - `PYTHONHASHSEED` is refused because a fixed seed fixes the order of every set of strings, which each process otherwise draws at random, as in every earlier batch.
    - Not refused: `ENV` and `PYTHONSTARTUP`, which only an interactive shell or interpreter reads (a test runs both), `PYTHONDONTWRITEBYTECODE`, and the `GIT_*` variables that name an editor, a pager or a password helper.
    - A plain login shell, an interactive login shell and a new tmux session on this host set none of the refused variables (probed on 2026-12-22).
  - Not covered: `/usr/local/sbin/drop-caches`, which is outside the repository; the locale and time zone variables, which every earlier batch also inherited; and the other programs the scripts find on `PATH` (`taskset`, `flock`, `git`, `awk` and the like).
- **git.** `run_r3.py` and `run_r1.sh` ask git for HEAD and for changed tracked files, so `run` refuses a caller's `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE` or `GIT_CONFIG_*`. The entry script's own git calls do not depend on that refusal: each runs without any `GIT_*` variable and with `core.fsmonitor=false` and `core.untrackedCache=false`, so neither a monitor nor a cache answers for the files.
- **The interpreters.** The runners start as `python3 ...`, by `#!/bin/bash` and `#!/usr/bin/env bash`, and start `sh` themselves, as at 6eb7022, so the caller's `PATH` picks them. The argv is not changed.
  - batch.json records, for `python3`, `bash`, `sh` and any program a plan script's `#!` line names: the path `PATH` gives, the file it resolves to, its sha256 and its `--version`. It also records `PATH`.
  - Every `run`, a first one or a resume, compares all of that and refuses on a difference.
  - A block compares the path, the resolved file and its stat at its start and at its end, so a `python3` put earlier on `PATH` during a block voids it.
  - `finalize` hashes the recorded files again. It does not resolve `PATH`, because it starts no runner.
  - Not covered: a virtual environment's packages. The recorded file is the interpreter the venv links to.
- **Files changed and changed back.** The content checks at a block's two ends see the same bytes when a tracked file or a binary is rewritten in between, by a rebuild or a `git checkout` and back, while a runner started on the other bytes. A block therefore takes `os.lstat` (device, inode, size, mtime) of every tracked file and both binaries at its start and at its end, about 11,700 calls that open nothing, and is void when one differs. block.json keeps a digest of each map, and `finalize` compares the two. The readahead check is wrapped the same way.
- **Untracked files.** Python loads `json.py` from a runner's own directory before the standard library's, and no tracked-file check sees an untracked file. `run` refuses, and a block is void at either end, when the worktree has a file git neither tracks nor ignores, outside the batch's own directory. Another batch's directory at the same commit counts: commit it or remove it first.
- **`finalize` needs every invocation's output.** A done attempt without the output directory of one of its invocations, or without an R1 run directory, stops it, so a batch cannot finalize without `final_r1`.
- **`finalize` takes only what the blocks produced.** When a block's last invocation has ended, the entry script writes `seal.json` in the attempt directory, the sha256 of every file under it, and puts the seal's own sha256 in block.json. Nothing timed follows in that block.
  - `finalize` refuses a done attempt in which a file was added, removed or changed since, and one whose seal is not block.json's.
  - It stages exactly the R1 run logs the seals list.
  - It refuses a delivered hotset whose sealed sha256 is not the one block.json took when its invocation ended, which is what a later invocation of the same block would leave.
- **A `finalize --write-manifest` that stops half way can be rerun.** The sha256 of the manifest goes into `finalize.json` before the file is replaced, and the provenance file's as soon as `tools/gen_provenance.py` returns, whatever its exit code. Before, a failed provenance step left a manifest no later `finalize` accepted.
- **`finalize --write-manifest` needs the submodules.** `tools/gen_provenance.py` names a generator as a reader only if its file exists, and five are under `paper/`. Every gitlink of the commit must be checked out at that revision with its tracked files unchanged, or nothing is written.
- **One quiet check per batch.** batch.json's `quiet_check` is compared on a resume, so a batch started with `a` cannot go on with `off`.

## What the checks defend against (session lead's decision, 2026-12-22)

- **Accidents and a careless operator.** A variable left in the shell (`PYTHONPATH`, a conda `PATH`, `GIT_DIR` from another task), a global git setting (`core.fsmonitor`), a stray file, a rebuild or a `git checkout` in the batch worktree during a long block, a `finalize` that crashed, another session that hard-links a database.
- **Not deliberate tampering.** Someone who edits git's internals (a hook, a filter in `.git/config` or `info/attributes`, an entry in `info/exclude`), restores a file's mtime after changing it, or rewrites block.json and the seal together is not stopped.

## After the batch (PI decisions 7 and 8 of 2026-12-22)

- **R1 logs.** `finalize` stages the completed attempts' `r1/R1a/<run>/attempt-N/run-*.log` with `git add -f`, and no other ignored file. It commits nothing.
- **Repointing.** `finalize --write-manifest` adds the batch under `final_*` names. `tools/repoint_manifest.py` then points the generators' names (`batch`, `r1`, `grace_check`, `ram_pressure`, `aging`, `r3`, `readahead`, `rws_*`) at them and keeps each old entry as `pre_final_<name>`. It refuses on `main`, on `final-batch` and on a detached HEAD, and it moves no name unless every requested name can move.
- **The repoint branch merges only after R3 and R2 are judged.** Until then main's paper reads the batch it cites.
- **Open: the R_ws sources.** `repoint_manifest.py` refuses a name whose readers' files are missing under the new directory. Three kinds of `rws_*` names will be refused until `compare_effectiveness.py`'s source specification changes with the repoint: the YCSB entries need one `summary.csv` per workload (the batch has one directory per seed); `rws_learned` reads `seed{n}/summary.csv` without a leading zero; `rws_matrix` reads `summary.csv` as a single batch, and the final batch gives ten seeds.

## Scope after the coverage proof (PI decision 5 of 2026-12-22)

The two-way coverage proof (`tools/final_batch_coverage.py`, record `config/final_batch_coverage.json`) was rerun with the aging, readahead and R3 generators in the chain.

- **Dropped: the unread arms one flag of an existing invocation removes.** 510 runs, 0.10 h.
  - Family D, family K and the five RAM pressure runs: the pread arm, with `--pread-reps 0`. The runner still launches the arm's warmup.
  - Family B: the lp arms on C_hit, by taking C_hit out of `--workload`.
  - `tests/test_final_batch_argv.py` runs `run_experiment.py` with the flags before and after and a recorder in place of the harness. Every remaining run has the harness argv and delivery script it had.
- **Kept and listed in `config/final_batch_unread.tsv`, each with its reason.**
  - Warmup-only cells (85 groups, 256 runs): the runner launches the pread and async warmup at 0 reps.
  - The head-to-head's pread arm (36 groups, 3,960 runs, 1.1 h): the scripts have no flag for it.
  - Not the middle aging checkpoints any more. They were unread (55 groups, 5,500 runs) until the Hotspot Drift macros took the largest departure from the initial effect over every checkpoint (PI decision 3 of 2026-12-22, second round). The proof was rerun on 2026-12-22: all 66 aging groups are read, 370 groups are unread (425 before), and the only output that changed is `paper/tables/aging_macros.tex`.
  - Cells whose arm is read for another cell of the same invocation (249 groups, 21,090 runs, 4.3 h). Removing them needs new invocations. Two splits would keep every comparison inside one invocation and are proposed to the PI, not made: a pread-only invocation for `Skel+10` on Tail-Mixed under both layouts (then families A and C run `--pread-reps 0`), and family C as one invocation per database. The other cells (window-chunked delivery of strategies that are only read per-page) could go only by taking those strategies out of the invocation that holds their baseline.
- **Totals now:** 96,710 runs, about 31.3 h. LG1 calibration run C4 at this scope: 7,178 runs, about 1.44 h. `python3 tools/final_batch_plan.py summary` and `lg1` print them.

## What the batch must guarantee

- **One build, one batch.** Every runner runs from the same commit and the same harness binary, inside one batch, with the settings rotated (CLAUDE.md, Decisions). The batch records the commit and the harness sha256 once, and every runner records them again per run (the fingerprint already does).
- **One lock.** The entry script runs entirely under one `scripts/bench_lock.sh` call, started with `BENCH_LOCK_WAIT` set (`flock -w`), so it queues behind another holder instead of failing. Every runner it starts inherits fd 9, so `require_bench_lock` passes without taking the lock again. bash passes fd 9 on by itself; a Python launcher does not, because `subprocess` closes every fd above 2 by default (`close_fds=True`), so it must pass `pass_fds=(9,)`, as `cpu_guard.py record` does. `require_bench_lock` also refuses a runner that started outside bench_lock.sh's CPU set, so no launcher may widen the mask with its own `taskset`.
- **CPU 10.** Every runner passes `--cpu 10` (R3's helper is on 11 in configuration a). Each runner pins itself off its harness's cores (`cpu_guard.pin_runner`).
- **The load guard and retries** apply as registered in LG1. R1 and the readahead check record only.

## Runners in the batch

| # | runner | seeded? |
|---|---|---|
| 1–5 | `run_experiment.py run`, families A–E (`tools/unified_v7_matrix.sh`) | yes, seeds 1–10 |
| 6 | grace check, 3 invocations | seed 1 only |
| 7 | RAM pressure, 5 invocations | seed 1 only |
| 8 | `run_experiment.py aging` | yes, seeds 1–10 |
| 9 | `run_r3.py run` | yes (`--seeds`) |
| 10 | `run_experiment_ycsb.py`, native head-to-head YC, YCu and YCh01 | yes, seeds 1–10 |
| R1 | `scripts/run_r1.sh` | yes (`$SEEDS`), plus three seed-free sensitivity cells |
| L206 | `scripts/check_readahead.py` (mechanism check) | no |

## Rotation unit and order

**The unit is a seed block.** For each seed s in 1..10, one block runs the seed-s part of every seeded runner:
- families A–E;
- run_r3 `--seeds s`;
- aging seed s;
- YCSB seed s;
- R1 seed s.

Within a block, the runners run in an order shuffled with a registered seed. The order is written to the batch manifest before the block starts. The blocks run in seed order 1..10.

Seed-free work:
- **Block 1** also holds the grace check and the RAM pressure invocations. They use seed 1, so they belong with the other seed-1 runs. They take their place in block 1's shuffled order.
- **The readahead check** runs at the start of the batch and again at the end, so a kernel or device change during the batch shows up.
- **R1's three sensitivity cells** go in block 10, after its seed-10 part, as run_r1.sh orders them now.

Why the seed block:
- **The seed is the analysis unit.** It is the workload instance: the CIs bootstrap over seeds, and R3, R2 and the strategies pair within a seed. A block holds every runner's runs for one instance close together in time, so slow machine drift lands on all runners of that instance alike rather than on one runner.
- **Runs stay paired as the runners assume.** Each runner already rotates its own cells rep-major inside an invocation (run_experiment, run_r3, aging). The block keeps that and adds rotation between runners.
- **Families B, D and E use family A's same-seed baseline**, so they must run near family A. A block guarantees it.
- **Blocks are the safe place to pause.** The batch is long (see durations), so it will span several sessions. A block either completes or is redone.

**A finer unit was considered: (seed, rep) across runners.** It would interleave runners at the rep level. It needs every runner refactored to run one rep at a time from outside, and it breaks run_experiment's per-invocation aggregation. The seed block gets most of the drift protection without that change, so it is the proposal. If the PI wants rep-level rotation, it is a separate implementation task.

## Pausing and resuming without overwriting

- **Progress.** A progress file in the batch directory records each block's state: not started, running, done. Rerunning the entry script skips finished blocks.
- **run_r3.** It resumes inside its outdir (`.done` per run).
- **The per-seed runners** (run_experiment, aging, YCSB, R1). Results are append-only, so an interrupted per-seed invocation is not overwritten. The rerun of that block writes the invocation into a new directory, `…/seedNN/attempt-2/` or similar, and the batch manifest points the generators at the completed one. The partial directory stays, marked incomplete in the manifest.
- **Quiet-machine conditions.** They are checked at the start of each block (LG1 version a or b). A block does not start while they fail, and the wait is recorded. Inside a block the load guard handles each run.

## Changes needed before the batch can run (not done yet)

- **v7 launchers.** `tools/run_unified_v7.sh` and `tools/check_unified_v7_inputs.sh` `cd` to `/home/u03/…`, which does not exist, do not use bench_lock, and default to CPU 2. The entry script replaces them, and they stay only as a record of how v7 ran.
- **run_r1.sh takes bench_lock per run.** Under the entry script's lock that would block on itself. It needs a mode that uses the inherited lock: `require_bench_lock` instead of calling bench_lock.sh.
- **Per-seed selection.** Add a seed filter where a runner lacks one. run_r1.sh has `$SEEDS`; the YCSB head-to-head script loops seeds itself.
- **Generators read the results manifest** (in progress, branch `manifest`). The batch writes its directories into the manifest, with build sha.
- **R_ws cells.** Each one must map to a runner and arm of this batch. Cells no runner can produce are listed separately.

## R_ws (the portability table and figure): what the final batch can produce

Traced 2026-12-21, read-only. All 55 current cells reproduce from today's chain.

- **Producible: 51 of the 55 workstation cells.**
  - YC, YCu and YCh01 × 10 strategies come from the YCSB native head-to-head (`run_experiment_ycsb.py`, arms async and baseline).
  - Tail-Mixed (C) × 12 strategies and Tail-Hit (C_hit) × 9 strategies come from family A (arms async and baseline).
  - For C × 2e_K500, the aggregation changes from one old batch (n = 1) to a 10-seed median.
- **Not producible: 4 cells.** C × 2e_K40, C × 2e_K92, C_hit × 2e_K40 and C_hit × 2e_K92. No final-batch invocation includes K40 or K92.
  - For C_hit, the per-seed hotsets exist (10/10).
  - For C, only the master hotsets exist, and the old values used the pre-tie-break-fix selection.
  - Reported to the user, not changed.
- **The chain needs changes before it can read the final batch.**
  - `deployment/openwhisk/analysis/compare_effectiveness.py` `ws_source_spec` hard-codes the old directories.
  - `build_revised_freeze.py` refuses to run unless the historical CSV's SHA256 equals `d7cc7673…`, and its tests pin that SHA and the counts 41/41 and 46/55.
  - The table in main.tex (L422–428) is typed by hand and exempted from the number check. That conflicts with CLAUDE.md's rule that main.tex numbers come only from generated macros.
  - The figure, the caption, and L272 and L411 also depend on R_ws.
- **The native head-to-head scripts.** `tools/native_headtohead.sh` and `native_headtohead_multi.sh`:
  - `cd` to the missing `/home/u03/…`;
  - pass no `--cpu` (default 2);
  - do not hold the bench lock, which `run_experiment_ycsb.py` now requires;
  - rely on a trace shim with SEED=None (master hotsets).
  
  The entry script must reproduce that protocol.

  Done on branch rws-chain: both scripts find the repo from their own path, require the inherited bench lock and pass `--cpu 10`. They have no default output directory any more. `NATIVE_H2H_OUT` is required and must name a directory that does not exist yet; the script creates it, writes the workload into its `WORKLOAD` file and never truncates or overwrites a file there. A fold fails unless each of its three runs (main, lp, learned) left a summary row. The scripts do not resume inside a directory: the entry script gives each workload's invocation its own new directory, and reruns an interrupted block into another new one.

## Duration (an estimate, not a measurement; same method as LG1)

The table is the estimate of 2026-12-21, before the scope decisions. The current numbers are in "Scope after the coverage proof" above.

Each runner's time = its runs × (past per-run time + 0.3 s for the guard).

| runner | runs | past per-run time (source) | estimate |
|---|---|---|---|
| family A | 19,480 | 0.42 s (unified_v7 raw.csv `ts`) | 3.9 h |
| family B | 560 | 0.44 s | 0.1 h |
| family C (orig layouts ta, 1gb, vacuum) | 31,230 | 0.43 s | 6.3 h |
| family C without vacuum (no generator reads it) | about 20,800 | 0.43 s | 4.2 h |
| family D | 340 | 0.37 s | 0.1 h |
| family E | 960 | 0.44 s | 0.2 h |
| grace check | 138 | 0.28 s | < 0.1 h |
| RAM pressure | about 510 (counted from its flags; no raw.csv kept) | about 0.42 s | 0.1 h |
| aging | about 6,600 | 0.25 s (aging_v2 driver.log) | 1.0 h |
| run_r3 | 42,240 | per config: a 0.7 s, u_w200 0.9 s, b14 1.9 s, b100 2.1 s (functional checks, plus 0.5 s runner overhead) | 19.9 h |
| YCSB head-to-head | about 7,650 | 0.73 s (log time spans) | 2.2 h |
| R1, full plan | 760 | median 1 s, p90 301 s, total 21.75 h (R1 index; the R1b pressure and competitor cells are long) | 21.8 h |
| R1, only what the paper reads (R1a group B, N = 1000) | 150 | median 1 s | about 0.1 h |
| readahead check | 2 | — | < 0.1 h |

Totals:
- everything as listed (family C with vacuum, the full R1 plan): about 55.6 h;
- dropping vacuum (read by no generator) and running only the R1 runs the paper reads: about 31.8 h.

That second figure sits within the range of a long weekend in two or three sessions, with pauses at block boundaries. Further savings, if wanted:
- family A's async_bulk arm and family D's async_bulk arm are read by no generator;
- run_r3 is the largest single runner (42,240 runs, R3's registered grid).
