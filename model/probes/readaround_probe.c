/* readaround_probe.c: which page accesses of SQLite's first query are cold, and what made the
 * others resident. Descriptive, not pre-registered (decision trail .audit/r4-costmodel.tsv,
 * row readaround-probe).
 *
 *   readaround_probe <db-copy> <id> <label> [<list.csv> perpage|coalesce]
 *   readaround_probe <db-copy> @<ids.txt> <label> [<list.csv> perpage|coalesce]
 *
 * Mirrors benchmark_harness's default state: the handle is opened and the statement prepared
 * before the reset (mmap_size = file size, cache_size = 0). The reset is per file (madvise
 * COLD, PAGEOUT, DONTNEED on a private mapping, then POSIX_FADV_DONTNEED), not the machine-wide
 * drop_caches, so run it only on a private copy of the DB. Optional hints follow, sent by the
 * harness's own warmer (env PROBE_WARMER) from a page list in its hotset format, with the
 * environment run_experiment.py gives it for the per-page or window-chunked arm, and waited on
 * until resident. Then one `SELECT payload FROM items WHERE id = ?`.
 *
 * A VFS shim in front of the unix VFS logs every xRead and xFetch during the query with the
 * page's residency just before the access (mincore). Output: the resident page ranges among
 * pages 1-64 before the query, one line per access, the query's major-fault delta, and the
 * resident page ranges after the query.
 *
 * With @<ids.txt> (one id per line) it runs the queries in that order on the one handle, each as
 * benchmark_harness's read op does it (reset, clear_bindings, bind, step to SQLITE_DONE reading
 * the blob of every row), and prints "op <i> id=<id>" before each query's accesses and
 * "op_done rc= rows= majflt= minflt=" after it. The single-id form is unchanged.
 */
#define _GNU_SOURCE
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include "sqlite3.h"

#define PAGE 4096L

static sqlite3_vfs *g_base;
static unsigned char *g_map;
static long g_npages;
static int g_log;

static int resident(long pgno) {
    unsigned char v = 0;
    if (pgno < 1 || pgno > g_npages) return -1;
    if (mincore(g_map + (pgno - 1) * PAGE, PAGE, &v) != 0) return -1;
    return v & 1;
}

typedef struct { sqlite3_file base; sqlite3_file *real; } shim_file;

static void log_access(const char *op, sqlite3_int64 off, int amt) {
    if (!g_log) return;
    long first = (long)(off / PAGE) + 1, last = (long)((off + amt - 1) / PAGE) + 1;
    for (long p = first; p <= last; p++)
        printf("access %s page=%ld off=%lld len=%d resident_before=%d\n", op, p, (long long)off, amt, resident(p));
}

#define REAL(f) (((shim_file *)(f))->real)
static int s_close(sqlite3_file *f) { int rc = REAL(f)->pMethods->xClose(REAL(f)); sqlite3_free(REAL(f)); return rc; }
static int s_read(sqlite3_file *f, void *b, int n, sqlite3_int64 o) { log_access("read", o, n); return REAL(f)->pMethods->xRead(REAL(f), b, n, o); }
static int s_write(sqlite3_file *f, const void *b, int n, sqlite3_int64 o) { return REAL(f)->pMethods->xWrite(REAL(f), b, n, o); }
static int s_trunc(sqlite3_file *f, sqlite3_int64 s) { return REAL(f)->pMethods->xTruncate(REAL(f), s); }
static int s_sync(sqlite3_file *f, int fl) { return REAL(f)->pMethods->xSync(REAL(f), fl); }
static int s_size(sqlite3_file *f, sqlite3_int64 *s) { return REAL(f)->pMethods->xFileSize(REAL(f), s); }
static int s_lock(sqlite3_file *f, int l) { return REAL(f)->pMethods->xLock(REAL(f), l); }
static int s_unlock(sqlite3_file *f, int l) { return REAL(f)->pMethods->xUnlock(REAL(f), l); }
static int s_check(sqlite3_file *f, int *r) { return REAL(f)->pMethods->xCheckReservedLock(REAL(f), r); }
static int s_fctl(sqlite3_file *f, int op, void *a) { return REAL(f)->pMethods->xFileControl(REAL(f), op, a); }
static int s_sector(sqlite3_file *f) { return REAL(f)->pMethods->xSectorSize(REAL(f)); }
static int s_dev(sqlite3_file *f) { return REAL(f)->pMethods->xDeviceCharacteristics(REAL(f)); }
static int s_shmmap(sqlite3_file *f, int i, int sz, int e, void volatile **p) { return REAL(f)->pMethods->xShmMap(REAL(f), i, sz, e, p); }
static int s_shmlock(sqlite3_file *f, int o, int n, int fl) { return REAL(f)->pMethods->xShmLock(REAL(f), o, n, fl); }
static void s_shmbar(sqlite3_file *f) { REAL(f)->pMethods->xShmBarrier(REAL(f)); }
static int s_shmunmap(sqlite3_file *f, int d) { return REAL(f)->pMethods->xShmUnmap(REAL(f), d); }
static int s_fetch(sqlite3_file *f, sqlite3_int64 o, int n, void **pp) { log_access("fetch", o, n); return REAL(f)->pMethods->xFetch(REAL(f), o, n, pp); }
static int s_unfetch(sqlite3_file *f, sqlite3_int64 o, void *p) { return REAL(f)->pMethods->xUnfetch(REAL(f), o, p); }

static const sqlite3_io_methods shim_io = {3, s_close, s_read, s_write, s_trunc, s_sync, s_size, s_lock, s_unlock,
    s_check, s_fctl, s_sector, s_dev, s_shmmap, s_shmlock, s_shmbar, s_shmunmap, s_fetch, s_unfetch};

static int shim_open(sqlite3_vfs *v, const char *name, sqlite3_file *f, int flags, int *out) {
    (void)v;
    shim_file *sf = (shim_file *)f;
    sf->real = sqlite3_malloc(g_base->szOsFile);
    if (!sf->real) return SQLITE_NOMEM;
    memset(sf->real, 0, g_base->szOsFile);
    int rc = g_base->xOpen(g_base, name, sf->real, flags, out);
    if (rc != SQLITE_OK) { sqlite3_free(sf->real); sf->base.pMethods = NULL; return rc; }
    sf->base.pMethods = &shim_io;
    return rc;
}

static void die(const char *m) { perror(m); exit(1); }

static void print_ranges(const char *tag, long last) {
    printf("%s", tag);
    for (long p = 1; p <= last; p++) {
        if (resident(p) != 1) continue;
        long q = p;
        while (q + 1 <= last && resident(q + 1) == 1) q++;
        printf(" %ld-%ld", p, q);
        p = q;
    }
    printf("\n");
}

/* Hint pages through the warmer, as run_experiment's deliver script does. */
static void run_warmer(const char *db, const char *list, int coalesce) {
    const char *warmer = getenv("PROBE_WARMER");
    if (!warmer) { fprintf(stderr, "PROBE_WARMER is not set\n"); exit(2); }
    pid_t p = fork();
    if (p < 0) die("fork");
    if (p == 0) {
        extern char **environ;
        for (int again = 1; again;) {           /* drop every inherited WARM_* so only the arm's own apply */
            again = 0;
            for (char **e = environ; *e; e++) {
                if (strncmp(*e, "WARM_", 5)) continue;
                char name[128];
                size_t n = strcspn(*e, "=");
                if (n >= sizeof name) _exit(126);
                memcpy(name, *e, n);
                name[n] = 0;
                unsetenv(name);
                again = 1;
                break;
            }
        }
        setenv("WARM_METHOD", "fadvise", 1);
        if (coalesce) {
            setenv("WARM_DELIVERY", "coalesce", 1);
            setenv("WARM_CHUNK_PAGES", "32", 1);
        }
        execl(warmer, warmer, db, list, "4096", (char *)NULL);
        _exit(127);
    }
    int st;
    if (waitpid(p, &st, 0) < 0 || !WIFEXITED(st) || WEXITSTATUS(st) != 0) { fprintf(stderr, "warmer failed\n"); exit(1); }
}

int main(int argc, char **argv) {
    if (argc != 4 && argc != 6) { fprintf(stderr, "usage: %s <db-copy> <id>|@<ids.txt> <label> [<list.csv> perpage|coalesce]\n", argv[0]); return 2; }
    const char *path = argv[1], *label = argv[3];
    long long id = atoll(argv[2]);
    long long *ids = NULL;
    long nids = 0;
    if (argv[2][0] == '@') {
        FILE *idf = fopen(argv[2] + 1, "r");
        long long v;
        long cap = 0;
        if (!idf) die("open ids");
        while (fscanf(idf, "%lld", &v) == 1) {
            if (nids == cap) { cap = cap ? 2 * cap : 128; ids = realloc(ids, (size_t)cap * sizeof *ids); if (!ids) die("realloc"); }
            ids[nids++] = v;
        }
        fclose(idf);
        if (nids == 0) { fprintf(stderr, "no ids in %s\n", argv[2] + 1); return 2; }
        id = ids[0];
    }

    static sqlite3_vfs shim;
    g_base = sqlite3_vfs_find(NULL);
    shim = *g_base;
    shim.zName = "probe";
    shim.szOsFile = sizeof(shim_file);
    shim.xOpen = shim_open;
    sqlite3_vfs_register(&shim, 0);

    int fd = open(path, O_RDONLY);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) != 0) die("open db");
    g_npages = st.st_size / PAGE;
    g_map = mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_SHARED, fd, 0);
    if (g_map == MAP_FAILED) die("mmap");

    sqlite3 *db;
    sqlite3_stmt *stmt;
    char sql[128];
    if (sqlite3_open_v2(path, &db, SQLITE_OPEN_READONLY, "probe") != SQLITE_OK) { fprintf(stderr, "open: %s\n", sqlite3_errmsg(db)); return 1; }
    snprintf(sql, sizeof sql, "PRAGMA mmap_size = %lld;", (long long)st.st_size);
    sqlite3_exec(db, sql, NULL, NULL, NULL);
    sqlite3_exec(db, "PRAGMA cache_size = 0;", NULL, NULL, NULL);
    if (sqlite3_prepare_v2(db, "SELECT payload FROM items WHERE id = ?1;", -1, &stmt, NULL) != SQLITE_OK) { fprintf(stderr, "prepare: %s\n", sqlite3_errmsg(db)); return 1; }

    madvise(g_map, (size_t)st.st_size, MADV_COLD);
    madvise(g_map, (size_t)st.st_size, MADV_PAGEOUT);
    madvise(g_map, (size_t)st.st_size, MADV_DONTNEED);
    posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED);
    long pre = 0;
    for (long p = 1; p <= g_npages; p++) pre += resident(p) == 1;

    long nhint = 0, *hints = NULL;
    if (argc == 6) {
        FILE *lf = fopen(argv[4], "r");
        char line[128];
        long cap = 0, pg, off;
        if (!lf) die("open list");
        while (fgets(line, sizeof line, lf)) {
            if (sscanf(line, "%ld,%ld", &pg, &off) != 2) continue;
            if (nhint == cap) { cap = cap ? 2 * cap : 256; hints = realloc(hints, (size_t)cap * sizeof *hints); if (!hints) die("realloc"); }
            hints[nhint++] = pg;
        }
        fclose(lf);
        run_warmer(path, argv[4], !strcmp(argv[5], "coalesce"));
        for (int ms = 0; ms < 2000; ms++) {
            long d = 0;
            for (long i = 0; i < nhint; i++) d += resident(hints[i]) == 1;
            if (d == nhint) break;
            struct timespec ts = {0, 1000000L};
            nanosleep(&ts, NULL);
        }
    }
    long after_hint = 0;
    for (long p = 1; p <= g_npages; p++) after_hint += resident(p) == 1;

    printf("label=%s id=%lld hints=%ld resident_after_reset=%ld resident_before_query=%ld\n", label, id, nhint, pre, after_hint);
    print_ranges("resident_1_64_before_query", g_npages < 64 ? g_npages : 64);
    struct rusage r0, r1;
    if (ids) {
        for (long i = 0; i < nids; i++) {
            printf("op %ld id=%lld\n", i + 1, ids[i]);
            long rows = 0;
            getrusage(RUSAGE_SELF, &r0);
            g_log = 1;
            sqlite3_reset(stmt);
            sqlite3_clear_bindings(stmt);
            sqlite3_bind_int64(stmt, 1, ids[i]);
            int rc;
            while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
                (void)sqlite3_column_blob(stmt, 0);
                (void)sqlite3_column_bytes(stmt, 0);
                rows++;
            }
            g_log = 0;
            getrusage(RUSAGE_SELF, &r1);
            printf("op_done rc=%d rows=%ld majflt=%ld minflt=%ld\n", rc, rows, r1.ru_majflt - r0.ru_majflt, r1.ru_minflt - r0.ru_minflt);
            if (rc != SQLITE_DONE) { fprintf(stderr, "op %ld: %s\n", i + 1, sqlite3_errmsg(db)); return 1; }
        }
    } else {
        getrusage(RUSAGE_SELF, &r0);
        g_log = 1;
        sqlite3_bind_int64(stmt, 1, id);
        int rc = sqlite3_step(stmt);
        g_log = 0;
        getrusage(RUSAGE_SELF, &r1);
        printf("step_rc=%d majflt=%ld minflt=%ld\n", rc, r1.ru_majflt - r0.ru_majflt, r1.ru_minflt - r0.ru_minflt);
    }

    print_ranges("resident_after_query", g_npages);
    free(hints);
    free(ids);
    sqlite3_finalize(stmt);
    sqlite3_close(db);
    return 0;
}
