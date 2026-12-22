# Final batch: preparing the databases (runbook)

The final batch reads three databases. `scripts/final_batch.py run` refuses to start unless each one is in the batch worktree, has one name (no hard link), and has the sha256 that `config/final_batch_databases.json` records. This runbook prepares them. It starts nothing timed.

| database | where it comes from | sha256 (from the record) |
|---|---|---|
| `test.db` | Git LFS, already checked out | `2504a6b1…` |
| `test_typeaware.db` | built from `test.db` by `tools/build_typeaware_db.py` | `4a18c7b7…` |
| `test_db_1gb.db` | copied with `cp` from the shared checkout (it cannot be rebuilt: `randomblob()`) | `b2e626ec…` |

All three live in `pipeline/preparation/layout_rewriter/runs/`. git ignores the two that are not tracked (`.gitignore`, `*.db`), so they do not make the worktree dirty.

## Before you start

- Work in the batch worktree, at the commit the batch runs: `cd /home/sjie/restored-u03/sqlite-final-batch`.
- No benchmark of another session is running: `scripts/bench_lock.sh --status` prints `free`. Step 2 compiles a small C file and step 4 reads 1.3 GB, which CLAUDE.md does not allow during a benchmark.

## Steps

1. **`test.db`.** Nothing to do. Step 2 checks its sha256 against the record and stops with "run git lfs pull?" if it differs.

2. **Build `test_typeaware.db`.**

   ```bash
   python3 tools/build_typeaware_db.py
   python3 tools/build_typeaware_db.py --check
   ```

   The first command prints the file, its sha256, the input's sha256, and the SQLite and gcc versions. It refuses to overwrite an existing file with other bytes. The second command compares the file with the record.

   Do not copy `test_typeaware.db` from the shared checkout. That file has sha256 `76f6beeb…`, an older build, and `run` refuses it.

3. **Copy `test_db_1gb.db` with `cp`.**

   ```bash
   cp /home/sjie/restored-u03/sqlite-research-project-sharing/pipeline/preparation/layout_rewriter/runs/test_db_1gb.db \
      pipeline/preparation/layout_rewriter/runs/test_db_1gb.db
   ```

   - Do not use `ln`, `cp -l` or `mv`. A hard link shares the page cache with the other name, and `run` refuses a database with more than one name. `mv` would take the file away from the shared checkout.
   - On this host `cp` (GNU coreutils 9.5) defaults to `--reflink=auto`, and `/home` is xfs with reflink on. The copy therefore shares its disk blocks with the original until either is written. It is still a separate file: its own inode, one name, and its own page cache. Its blocks sit where the original's do, the file the earlier batches read.

4. **Check all three against the record.**

   ```bash
   python3 -I - <<'EOF'
   import hashlib, json, os
   rec = json.load(open("config/final_batch_databases.json"))["databases"]
   for path, r in rec.items():
       h = hashlib.sha256()
       with open(path, "rb") as f:
           for b in iter(lambda: f.read(1 << 20), b""):
               h.update(b)
       nlink = os.stat(path).st_nlink
       ok = h.hexdigest() == r["sha256"] and nlink == 1
       print("OK     " if ok else "DIFFERS", path, "nlink", nlink, h.hexdigest())
   EOF
   git status --short
   ```

   Every line must start with `OK`, and `git status --short` must print nothing. If a line says `DIFFERS`, stop and report it. Do not rebuild or copy again over it.

   The page cache needs no clearing by hand. Under the lock, `run` hashes the databases and drops them from the page cache before the first block, and the harness drops the caches before every timed run.

## What `run` checks again

`run` repeats these checks itself. Before it waits for the lock, it refuses a missing database, a database with a second name, and a record that lacks a database of the plan. Under the lock, before it makes a batch directory, it hashes each database and refuses one that differs from the record. A resume and `finalize` compare again.
