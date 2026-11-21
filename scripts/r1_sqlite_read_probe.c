/* Build: (cd pipeline/engine/benchmark_harness && gcc -O2 -I. -o <out>/probe ../../../scripts/r1_sqlite_read_probe.c sqlite3.c -lpthread -ldl -lm)
   Run (as on 2026-11-21): scripts/bench_lock.sh strace -f -y -e trace=openat,pread64,read,access,stat,newfstatat,fcntl,mmap <out>/probe <db> <mmap_size> <cache_size> 2>trace.txt */
/* Functional probe, no timing: same SQLite amalgamation and open flags as benchmark_harness. */
#include <stdio.h>
#include <stdlib.h>
#include "sqlite3.h"
static void q(sqlite3 *db, const char *sql) {
    sqlite3_stmt *st; if (sqlite3_prepare_v2(db, sql, -1, &st, 0)) { fprintf(stderr, "%s\n", sqlite3_errmsg(db)); exit(1); }
    while (sqlite3_step(st) == SQLITE_ROW) printf("%s -> %s\n", sql, (const char *)sqlite3_column_text(st, 0));
    sqlite3_finalize(st);
}
int main(int argc, char **argv) {
    sqlite3 *db;
    if (sqlite3_open_v2(argv[1], &db, SQLITE_OPEN_READONLY | SQLITE_OPEN_NOMUTEX, NULL)) return 1;
    char sql[128];
    snprintf(sql, sizeof sql, "PRAGMA mmap_size = %s;", argv[2]); sqlite3_exec(db, sql, 0, 0, 0);
    snprintf(sql, sizeof sql, "PRAGMA cache_size = %s;", argv[3]); sqlite3_exec(db, sql, 0, 0, 0);
    printf("sqlite %s  setting mmap_size=%s cache_size=%s\n", sqlite3_libversion(), argv[2], argv[3]);
    q(db, "PRAGMA journal_mode;"); q(db, "PRAGMA locking_mode;"); q(db, "PRAGMA mmap_size;"); q(db, "PRAGMA cache_size;");
    fprintf(stderr, "=== MARK: two point reads (two read transactions) ===\n");
    q(db, "SELECT count(*) FROM items WHERE rowid = 1718;");
    q(db, "SELECT count(*) FROM items WHERE rowid = 79268;");
    sqlite3_close(db); return 0;
}
