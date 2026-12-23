# R5: the order of the steps when R5's turn comes

R5 is registered in `prereg/R5.md` (320f8bb) and its guardrail-4 timing comparison in `prereg/R5-ab.md` (26d1cbf), both on branch r5-workload. This runbook covers the code on branch r5-impl. Run every step from the R5 batch worktree, one step at a time, and stop at the first failure.

## Before step 1

1. The final batch has finished.
2. Merge main into r5-impl.
3. Regenerate `config/final_batch_coverage.json`. r5-impl changes `run_experiment.py`, which is one of the coverage record's generator files.
4. Check `scripts/cpu_guard.py` and the load guard's threshold file (PI, 2026-12-23):

   ```
   git diff --quiet 1f1b4ce -- scripts/cpu_guard.py && echo "cpu_guard is 1f1b4ce's"
   grep -c -E "a_gate_ms|a_span_ms" scripts/cpu_guard.py
   python3 -c 'import sys; sys.path.insert(0, "scripts"); import cpu_guard as g; c = g.load_config(); assert c.thresholds is not None, "config/load_guard.json is in record mode"; [print(m, "a_gate_ms", t.a_gate_ms, "a_span_ms", t.a_span_ms, "b_ms_per_s", t.b_ms_per_s) for m, t in c.thresholds.items()]'
   ```

   - The first command must print the line. If `cpu_guard.py` differs from 1f1b4ce's, stop and report the diff.
   - The `grep` count must not be 0. The gate and the span each have their own a: `a_gate_ms` and `a_span_ms`.
   - The `python3` line must print one row per measure, with all three limits. It must not exit with `cpu_guard: ...` or an `AssertionError`.
     - `load_config` refuses NaN, Infinity, a string, a bool, a negative value, a duplicate key, or a file without `"thresholds"` (1f1b4ce).
     - `thresholds` set to `null` means record mode: LG1's thresholds are not in the file.
     - In either case, stop and report to the PI.

## Steps

1. `python3 tools/r5_batch_hotsets.py generate --dry-run`. The only refusals it may print are ones that step 2 removes, such as the bench lock.
2. `scripts/bench_lock.sh python3 tools/r5_batch_hotsets.py generate`.
   - It starts 10 `run_experiment.py --regen-hotsets` processes, one per seed: 30 drop-caches and 30 cold profile runs in all.
   - It first compares every rowid hotset with `config/final_batch_hotsets.json`. On a mismatch it stops before regenerating anything.
   - Afterwards, commit `config/r5_batch_hotsets.json`, `hotsets/r5_batch/` and the new `results/` directory. The entry script refuses untracked files.
3. Guardrail 4 timing comparison (`prereg/R5-ab.md`):

   ```
   scripts/bench_lock.sh python3 scripts/r3_binary_ab.py run --old <final batch commit> --old-sha256 <final batch harness sha256> --new <R5 commit> --new-sha256 <R5 harness sha256>
   python3 scripts/r3_binary_ab.py judge <run directory> --rng-seed 20261223
   ```

   - The old sha256 is the one the final batch recorded in `results/final-<sha12>/batch.json`. On 2026-12-23 the final-batch worktree's binary was 77e4e937…, equal to a fresh build of d915a7f.
   - If any of the 36 cells falls outside [−5%, +5%], do not start step 4. The PI decides.
4. `scripts/final_batch.py run --plan r5 --commit <R5 commit>`.
