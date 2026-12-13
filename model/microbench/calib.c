/* calib.c: one process of the #4 calibration microbenchmark (prereg/drafts/R4-calib.md).
 *
 * Runs the samples listed in --plan, in order, and appends one CSV row per sample to --out.
 * run_calib.py writes the plan and starts one calib process per (round, CPU configuration),
 * inside a systemd scope for the CPUQuota configurations.
 *
 *   lmiss      one cold read of one page: a load from the mapping (storage mmap) or a 4 KB
 *              pread (storage pread). Timed alone.
 *   lmiss_hdr4 SQLite's first read of a query on a cold file: a 16-byte pread at offset 24 of
 *              page 1 (the file change counter), with or without a mapping of the file (storage
 *              mmap, pread). Spec section 3: cold over pages 1 to 4.
 *   lmiss_hdr1 the same pread with page 2 already resident, as when a plan hinted it: after the
 *              reset and before the spin, page 2 is hinted with POSIX_FADV_WILLNEED from a
 *              separate open file, as the warmer does, and waited on. Spec section 3: cold over
 *              page 1 only.
 *   dispatch   n POSIX_FADV_WILLNEED hints of k pages each on a cold file, ascending offsets,
 *              as the warmer issues them. dispatch_madv (amendment 6, storage mmap only): the same
 *              with MADV_WILLNEED on the sample's PROT_READ, MAP_SHARED mapping, as the Lambda
 *              handler (deployment/lambda/r2/deliver.c) issues them. Timed as one loop, with the cumulative time at
 *              j = 1, 2, 4, ... and n.
 *   cfixed     the harness's own send path: the warmer binary run on a cold n-page list, in
 *              its perpage or coalesce mode (storage column), with the environment
 *              run_experiment.py gives it. The warmer times itself; its parse and deliver
 *              times are recorded. The list is written before the reset, so it is read cold.
 *
 * Per sample, mirroring benchmark_harness: open and map the DB before the reset; reset with
 * MADV_COLD, MADV_PAGEOUT, MADV_DONTNEED on the mapping and then the drop-caches helper;
 * check that no page of the file is resident; spin the core --spin-ms (wall clock, as
 * spin_warm_cpu); sleep --wait-ms; then the timed section. A fresh open per sample also
 * gives a fresh readahead state, so mmap read-around is not switched off by earlier misses.
 * Storage pread keeps no mapping during the spin, wait and timed section; its residency
 * checks map the file only around them.
 *
 *   warm_page  c_warm for a page (amendment 2): the first touch of a page that is already in the
 *              page cache, as a hinted page is when the query reaches it. Fresh open (and mapping
 *              for storage mmap) per sample; after the reset the page is hinted with
 *              POSIX_FADV_WILLNEED from a separate open file and waited on; then the spin and wait;
 *              then one load from the mapping (one minor fault) or one 4 KB pread, timed alone.
 *   warm_hdr   the same for SQLite's header read: page 1 hinted, then the 16-byte pread at offset 24.
 *
 * Immediate repeat (described only, amendment 2): right after the timed cold read, the same
 * process reads the same page again in the same way (the same byte from the mapping, the same
 * 4 KB pread, the same 16-byte pread) and times that read alone (t_warm_ns). Described only: the
 * model's saving per avoided cold read is L_miss - c_warm with c_warm from warm_page / warm_hdr.
 *
 * Each sample also records the resident page ranges right after the timed section in a range
 * around the event (pages 1-33 for the header kinds, p-17..p+16 for lmiss), and for lmiss_hdr1
 * those in pages 1-33 just before the spin, so that a validity rule can check exactly which
 * pages the event brought in (spec section 4).
 *
 * Each sample records scaling_cur_freq of --cpu after the spin, just before and just after the
 * timed section, and the spin, wait and idle time (wall time from the start of the spin to
 * the timed section, less the thread's CPU time over it).
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define PAGE 4096L
#define HEAD_PAGES 12L          /* pages 1..12 are the SQLite header area (r3_pread_probe) */
#define RA_HALF 16L             /* half of the 32-page mmap read-around window */
#define HDR_OFF 24L             /* SQLite reads the 16-byte change counter at offset 24 */
#define HDR_LEN 16
#define CHUNK_PAGES 32          /* run_experiment's WARM_CHUNK_PAGES for the window-chunked arm */
#define DELIVER_TIMEOUT_MS 2000
#define MAX_CP 32

typedef struct { long long nr_periods, nr_throttled, throttled_usec; } cpustat_t;
typedef struct { double open_us, parse_us, deliver_us; long warmed, ranges; int rc; } warmer_t;

static const char *g_db, *g_helper, *g_config, *g_warmer, *g_listdir;
static char g_cpustat[1024], g_cpumax[64] = "none", g_freq[128];
static long g_npages;

static long long now_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000000000LL + t.tv_nsec;
}

static long long thread_cpu_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t);
    return t.tv_sec * 1000000000LL + t.tv_nsec;
}

static void die(const char *what) { perror(what); exit(1); }

static uint64_t splitmix(uint64_t *s) {
    uint64_t z = (*s += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

static long read_freq_khz(void) {
    FILE *f = fopen(g_freq, "r");
    long v = -1;
    if (f) {
        if (fscanf(f, "%ld", &v) != 1) v = -1;
        fclose(f);
    }
    return v;
}

static void cgroup_paths(void) {
    FILE *f = fopen("/proc/self/cgroup", "r");
    char line[512];
    if (!f) die("/proc/self/cgroup");
    while (fgets(line, sizeof line, f)) {
        if (strncmp(line, "0::", 3) == 0) {
            line[strcspn(line, "\n")] = 0;
            snprintf(g_cpustat, sizeof g_cpustat, "/sys/fs/cgroup%s/cpu.stat", line + 3);
            char maxp[1024];
            snprintf(maxp, sizeof maxp, "/sys/fs/cgroup%s/cpu.max", line + 3);
            FILE *m = fopen(maxp, "r");
            if (m) {
                if (fgets(g_cpumax, sizeof g_cpumax, m)) g_cpumax[strcspn(g_cpumax, "\n")] = 0;
                fclose(m);
            }
        }
    }
    fclose(f);
}

static cpustat_t read_cpustat(void) {
    cpustat_t c = {-1, -1, -1};
    FILE *f = fopen(g_cpustat, "r");
    char k[64];
    long long v;
    if (!f) return c;
    while (fscanf(f, "%63s %lld", k, &v) == 2) {
        if (!strcmp(k, "nr_periods")) c.nr_periods = v;
        else if (!strcmp(k, "nr_throttled")) c.nr_throttled = v;
        else if (!strcmp(k, "throttled_usec")) c.throttled_usec = v;
    }
    fclose(f);
    return c;
}

static void spin(int ms) {
    long long end = now_ns() + ms * 1000000LL;
    volatile uint64_t acc = 0;
    while (now_ns() < end)
        for (int k = 0; k < 100000; ++k) acc += (uint64_t)k * 2654435761u;
}

static void sleep_ms(int ms) {
    struct timespec t = {ms / 1000, (ms % 1000) * 1000000L};
    while (clock_nanosleep(CLOCK_MONOTONIC, 0, &t, &t) == EINTR) {}
}

static void run_helper(void) {
    pid_t p = fork();
    if (p < 0) die("fork");
    if (p == 0) { execl(g_helper, g_helper, (char *)NULL); _exit(127); }
    int st;
    if (waitpid(p, &st, 0) < 0 || !WIFEXITED(st) || WEXITSTATUS(st) != 0) {
        fprintf(stderr, "calib: %s failed (status %d)\n", g_helper, st);
        exit(1);
    }
}

/* Resident pages among pages [first, first+count) (1-based), counted through map. */
static long resident(const char *map, long first, long count) {
    if (first < 1) { count -= 1 - first; first = 1; }
    if (first + count - 1 > g_npages) count = g_npages - first + 1;
    if (count <= 0) return 0;
    unsigned char *v = malloc((size_t)count);
    if (!v) die("malloc");
    if (mincore((void *)(map + (first - 1) * PAGE), (size_t)count * PAGE, v) != 0) die("mincore");
    long n = 0;
    for (long i = 0; i < count; i++) n += v[i] & 1;
    free(v);
    return n;
}

/* Resident page ranges among pages [first, last] (1-based) through map, as "a-b c-d". */
static void resident_ranges(const char *map, long first, long last, char *out, size_t cap) {
    if (first < 1) first = 1;
    if (last > g_npages) last = g_npages;
    out[0] = 0;
    size_t used = 0;
    long count = last - first + 1;
    if (count <= 0) return;
    unsigned char *v = malloc((size_t)count);
    if (!v) die("malloc");
    if (mincore((void *)(map + (first - 1) * PAGE), (size_t)count * PAGE, v) != 0) die("mincore");
    for (long i = 0; i < count; i++) {
        if (!(v[i] & 1)) continue;
        long j = i;
        while (j + 1 < count && (v[j + 1] & 1)) j++;
        int w = snprintf(out + used, cap - used, "%s%ld-%ld", used ? " " : "", first + i, first + j);
        if (w < 0 || (size_t)w >= cap - used) die("ranges overflow");
        used += (size_t)w;
        i = j;
    }
    free(v);
}

static long file_resident(const char *path) {
    int fd = open(path, O_RDONLY);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) != 0) die("open list");
    long pages = (st.st_size + PAGE - 1) / PAGE, n = 0;
    void *m = mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_SHARED, fd, 0);
    if (m == MAP_FAILED) die("mmap list");
    unsigned char *v = malloc((size_t)pages);
    if (!v || mincore(m, (size_t)st.st_size, v) != 0) die("mincore list");
    for (long i = 0; i < pages; i++) n += v[i] & 1;
    free(v);
    munmap(m, (size_t)st.st_size);
    close(fd);
    return n;
}

static char *map_file(int fd) {
    char *m = mmap(NULL, (size_t)g_npages * PAGE, PROT_READ, MAP_SHARED, fd, 0);
    if (m == MAP_FAILED) die("mmap");
    return m;
}

static void unmap(char *m) { munmap(m, (size_t)g_npages * PAGE); }

static void reset(int fd) {
    char *m = map_file(fd);
    madvise(m, (size_t)g_npages * PAGE, MADV_COLD);
    madvise(m, (size_t)g_npages * PAGE, MADV_PAGEOUT);
    madvise(m, (size_t)g_npages * PAGE, MADV_DONTNEED);
    unmap(m);
    run_helper();
}

static int cmp_long(const void *a, const void *b) {
    long x = *(const long *)a, y = *(const long *)b;
    return (x > y) - (x < y);
}

/* n distinct k-page slots, ascending, each starting after the header area; first pages. */
static long *pick_slots(uint64_t seed, long k, long n) {
    long nslots = (g_npages - HEAD_PAGES) / k;
    if (n > nslots) { fprintf(stderr, "calib: n=%ld k=%ld does not fit\n", n, k); exit(1); }
    long *slot = malloc((size_t)nslots * sizeof *slot);
    if (!slot) die("malloc");
    for (long i = 0; i < nslots; i++) slot[i] = i;
    for (long i = 0; i < n; i++) {
        long j = i + (long)(splitmix(&seed) % (uint64_t)(nslots - i));
        long t = slot[i]; slot[i] = slot[j]; slot[j] = t;
    }
    for (long i = 0; i < n; i++) slot[i] = HEAD_PAGES + 1 + slot[i] * k;
    qsort(slot, (size_t)n, sizeof *slot, cmp_long);
    return slot;
}

/* The warmer's own hotset format, as run_experiment.write_hotset writes it. */
static void write_list(const char *path, const long *pages, long n) {
    FILE *f = fopen(path, "w");
    if (!f) die("write list");
    fprintf(f, "page_number,file_offset\n");
    for (long i = 0; i < n; i++) fprintf(f, "%ld,%ld\n", pages[i], (pages[i] - 1) * PAGE);
    if (fclose(f) != 0) die("close list");
}

static double field(const char *s, const char *key) {
    const char *p = strstr(s, key);
    return p ? atof(p + strlen(key)) : -1;
}

/* Run the warmer as run_experiment's deliver script does; parse its stderr line. */
static warmer_t run_warmer(const char *list, int coalesce) {
    warmer_t w = {-1, -1, -1, -1, -1, 0};
    int pfd[2];
    if (pipe(pfd) != 0) die("pipe");
    pid_t p = fork();
    if (p < 0) die("fork");
    if (p == 0) {
        dup2(pfd[1], 2);
        close(pfd[0]);
        close(pfd[1]);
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
        execl(g_warmer, g_warmer, g_db, list, "4096", (char *)NULL);
        _exit(127);
    }
    close(pfd[1]);
    char buf[1024] = "";
    ssize_t got, len = 0;
    while ((got = read(pfd[0], buf + len, sizeof buf - 1 - (size_t)len)) > 0) len += got;
    buf[len] = 0;
    close(pfd[0]);
    int st;
    if (waitpid(p, &st, 0) < 0 || !WIFEXITED(st) || WEXITSTATUS(st) != 0) { w.rc = -1; return w; }
    w.open_us = field(buf, "open_us=");
    w.deliver_us = field(buf, "deliver_us=");
    w.parse_us = coalesce ? field(buf, "parse_us=") : 0;
    w.warmed = (long)field(buf, "warmed_pages=");
    w.ranges = coalesce ? (long)field(buf, "ranges=") : w.warmed;
    if (w.open_us < 0 || w.deliver_us < 0 || w.parse_us < 0 || w.warmed < 0) w.rc = -2;
    return w;
}

int main(int argc, char **argv) {
    const char *plan = NULL, *out = NULL;
    int cpu = -1, spin_ms = 10, wait_ms = 0, round_no = -1;
    long ra_pages = 0;      /* amendment 5: > 0 means a hint delivers only the first ra_pages of its range */
    for (int i = 1; i + 1 < argc; i += 2) {
        if (!strcmp(argv[i], "--db")) g_db = argv[i + 1];
        else if (!strcmp(argv[i], "--plan")) plan = argv[i + 1];
        else if (!strcmp(argv[i], "--out")) out = argv[i + 1];
        else if (!strcmp(argv[i], "--helper")) g_helper = argv[i + 1];
        else if (!strcmp(argv[i], "--warmer")) g_warmer = argv[i + 1];
        else if (!strcmp(argv[i], "--listdir")) g_listdir = argv[i + 1];
        else if (!strcmp(argv[i], "--config")) g_config = argv[i + 1];
        else if (!strcmp(argv[i], "--round")) round_no = atoi(argv[i + 1]);
        else if (!strcmp(argv[i], "--cpu")) cpu = atoi(argv[i + 1]);
        else if (!strcmp(argv[i], "--spin-ms")) spin_ms = atoi(argv[i + 1]);
        else if (!strcmp(argv[i], "--wait-ms")) wait_ms = atoi(argv[i + 1]);
        else if (!strcmp(argv[i], "--ra-pages")) ra_pages = atol(argv[i + 1]);
        else { fprintf(stderr, "calib: unknown argument %s\n", argv[i]); return 2; }
    }
    if (!g_db || !plan || !out || !g_helper || !g_warmer || !g_listdir || !g_config || cpu < 0 || round_no < 0) {
        fprintf(stderr, "usage: calib --db F --plan F --out F --helper F --warmer F --listdir D --config C"
                        " --round R --cpu N [--spin-ms 10] [--wait-ms 0] [--ra-pages P]\n");
        return 2;
    }
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpu, &set);
    if (sched_setaffinity(0, sizeof set, &set) != 0) die("sched_setaffinity (cpu outside the mask?)");
    snprintf(g_freq, sizeof g_freq, "/sys/devices/system/cpu/cpu%d/cpufreq/scaling_cur_freq", cpu);
    cgroup_paths();

    struct stat st;
    if (stat(g_db, &st) != 0) die("stat db");
    g_npages = st.st_size / PAGE;

    FILE *pf = fopen(plan, "r"), *of = fopen(out, "a");
    if (!pf || !of) die("plan/out");
    char *buf = aligned_alloc(PAGE, PAGE);
    char line[256], list[1024];
    while (fgets(line, sizeof line, pf)) {
        long idx, k, n;
        char quantity[16], storage[16];
        unsigned long long seed;
        if (sscanf(line, "%ld,%15[^,],%15[^,],%ld,%ld,%llu", &idx, quantity, storage, &k, &n, &seed) != 6)
            continue;                                   /* header */
        int is_lmiss = !strcmp(quantity, "lmiss"), is_hdr1 = !strcmp(quantity, "lmiss_hdr1");
        int is_hdr = is_hdr1 || !strcmp(quantity, "lmiss_hdr4");
        int is_wpage = !strcmp(quantity, "warm_page"), is_whdr = !strcmp(quantity, "warm_hdr");
        int page_read = is_lmiss || is_wpage, hdr_read = is_hdr || is_whdr;
        int is_madv = !strcmp(quantity, "dispatch_madv");   /* amendment 6: madvise on the mapping */
        int is_dispatch = !strcmp(quantity, "dispatch") || is_madv, is_cfixed = !strcmp(quantity, "cfixed");
        if (!(page_read || hdr_read || is_dispatch || is_cfixed)) { fprintf(stderr, "calib: quantity %s\n", quantity); return 2; }
        int is_mmap = !strcmp(storage, "mmap"), coalesce = !strcmp(storage, "coalesce");
        if (is_madv && !is_mmap) { fprintf(stderr, "calib: dispatch_madv needs storage mmap\n"); return 2; }

        uint64_t s = seed;
        long *slots = (is_dispatch || is_cfixed) ? pick_slots(seed, k, n) : NULL;
        long page = page_read ? HEAD_PAGES + 1 + RA_HALF
                               + (long)(splitmix(&s) % (uint64_t)(g_npages - HEAD_PAGES - 2 * RA_HALF))
                  : hdr_read ? 1 : slots[0];
        if (is_cfixed) {
            snprintf(list, sizeof list, "%s/list_%ld.csv", g_listdir, idx);
            write_list(list, slots, n);
        }

        int fd = open(g_db, O_RDONLY);
        if (fd < 0) die("open db");
        char *map = is_mmap ? map_file(fd) : NULL;
        reset(fd);
        char *chk = is_mmap ? map : map_file(fd);
        long pre = resident(chk, 1, g_npages);
        char primed[256] = "";
        long prime = is_hdr1 ? 2 : (is_wpage || is_whdr) ? page : 0;
        if (prime) {
            int hfd = open(g_db, O_RDONLY);
            if (hfd < 0) die("open db for the hint");
            int e = posix_fadvise(hfd, (prime - 1) * PAGE, PAGE, POSIX_FADV_WILLNEED);
            close(hfd);
            if (e) { fprintf(stderr, "calib: hint of page %ld: %s\n", prime, strerror(e)); exit(1); }
            for (int ms = 0; ms < DELIVER_TIMEOUT_MS && resident(chk, prime, 1) != 1; ms++) sleep_ms(1);
            if (page_read) resident_ranges(chk, page - RA_HALF - 1, page + RA_HALF, primed, sizeof primed);
            else resident_ranges(chk, 1, 2 * RA_HALF + 1, primed, sizeof primed);
        }
        if (!is_mmap) unmap(chk);
        long list_res = is_cfixed ? file_resident(list) : -1;
        memset(buf, 0, PAGE);   /* the helper's fork left buf copy-on-write; write it now so the timed
                                   pread takes no minor fault on it */

        cpustat_t c0 = read_cpustat();
        long long s0 = now_ns(), u0 = thread_cpu_ns();
        spin(spin_ms);
        long long s1 = now_ns();
        long f_spin = read_freq_khz();
        sleep_ms(wait_ms);
        long f_pre = read_freq_khz();
        cpustat_t c1 = read_cpustat();
        struct rusage r0, r1;
        getrusage(RUSAGE_SELF, &r0);
        long long cp[MAX_CP];
        long cpj[MAX_CP];
        int ncp = 0, rc = 0;
        warmer_t w = {-1, -1, -1, -1, -1, 0};
        long long u1 = thread_cpu_ns();
        long long t0 = now_ns(), t1;
        long long t_warm = -1;
        if (page_read || hdr_read) {
            long off = hdr_read ? HDR_OFF : (page - 1) * PAGE;
            size_t len = hdr_read ? HDR_LEN : (size_t)PAGE;
            if (page_read && is_mmap) {
                volatile char v = map[(page - 1) * PAGE];
                (void)v;
            } else {
                ssize_t got = pread(fd, buf, len, off);
                if (got != (ssize_t)len) rc = got < 0 ? errno : -1;
            }
            t1 = now_ns();
            long long w0 = now_ns();
            if (page_read && is_mmap) {
                volatile char v = map[(page - 1) * PAGE];
                (void)v;
            } else {
                ssize_t got = pread(fd, buf, len, off);
                if (got != (ssize_t)len && !rc) rc = got < 0 ? errno : -1;
            }
            t_warm = now_ns() - w0;
        } else if (is_dispatch) {
            long next = 1;
            for (long j = 0; j < n; j++) {
                int e = is_madv ? (madvise(map + (slots[j] - 1) * PAGE, (size_t)(k * PAGE), MADV_WILLNEED) ? errno : 0)
                                : posix_fadvise(fd, (slots[j] - 1) * PAGE, k * PAGE, POSIX_FADV_WILLNEED);
                if (e && !rc) rc = e;
                if (j + 1 == next || j + 1 == n) {
                    if (ncp < MAX_CP) { cp[ncp] = now_ns() - t0; cpj[ncp] = j + 1; ncp++; }
                    if (j + 1 == next) next *= 2;
                }
            }
            t1 = now_ns();
        } else {
            w = run_warmer(list, coalesce);
            t1 = now_ns();
            rc = w.rc;
        }
        long f_post = read_freq_khz();
        getrusage(RUSAGE_SELF, &r1);
        cpustat_t c2 = read_cpustat();
        long long t_ns = is_cfixed ? (long long)((w.parse_us + w.deliver_us) * 1000.0) : t1 - t0;

        chk = is_mmap ? map : map_file(fd);
        long post_window = 0, delivered = 0, delivered_head = -1;
        long head = ra_pages > 0 && ra_pages < k ? ra_pages : k;
        long long deliver_ms = -1;
        char post_pages[256] = "";
        if (page_read) {
            post_window = resident(chk, page - RA_HALF, 2 * RA_HALF);
            resident_ranges(chk, page - RA_HALF - 1, page + RA_HALF, post_pages, sizeof post_pages);
        } else if (hdr_read) {
            post_window = resident(chk, 1, 2 * RA_HALF);
            resident_ranges(chk, 1, 2 * RA_HALF + 1, post_pages, sizeof post_pages);
        } else {
            long long w0 = now_ns();
            for (;;) {
                delivered = 0;
                for (long j = 0; j < n; j++) delivered += resident(chk, slots[j], k);
                if (ra_pages > 0) {
                    delivered_head = 0;
                    for (long j = 0; j < n; j++) delivered_head += resident(chk, slots[j], head);
                }
                long long el = (now_ns() - w0) / 1000000LL;
                if (delivered == n * head || el >= DELIVER_TIMEOUT_MS) { deliver_ms = el; break; }
                sleep_ms(1);
            }
        }
        long post_file = resident(chk, 1, g_npages);
        unmap(chk);
        close(fd);
        free(slots);
        if (is_cfixed) unlink(list);

        fprintf(of, "%s,%d,%d,%ld,%s,%s,%ld,%ld,%llu,%ld,%ld,%lld,", g_config, round_no, (int)getpid(), idx,
                quantity, storage, k, n, seed, page, pre, t_ns);
        for (int c = 0; c < ncp; c++) fprintf(of, "%s%ld:%lld", c ? ";" : "", cpj[c], cp[c]);
        fprintf(of, ",%ld,%ld,%d,%lld,%lld,%lld,%lld,%lld,%lld,%ld,%ld,%ld,%lld,%s", r1.ru_majflt - r0.ru_majflt,
                r1.ru_minflt - r0.ru_minflt, rc, c1.nr_periods - c0.nr_periods, c1.nr_throttled - c0.nr_throttled,
                c1.throttled_usec - c0.throttled_usec, c2.nr_periods - c1.nr_periods,
                c2.nr_throttled - c1.nr_throttled, c2.throttled_usec - c1.throttled_usec, post_window, delivered,
                post_file, deliver_ms, g_cpumax);
        fprintf(of, ",%ld,%ld,%ld,%.1f,%.1f,%.1f,%ld,%.2f,%.2f,%.2f,%ld,%ld", f_spin, f_pre, f_post,
                (s1 - s0) / 1000.0, (t0 - s1) / 1000.0, ((t0 - s0) - (u1 - u0)) / 1000.0, list_res,
                w.open_us, w.parse_us, w.deliver_us, w.warmed, w.ranges);
        fprintf(of, ",%s,%s,%lld,%ld,%ld\n", post_pages, primed, t_warm, delivered_head, ra_pages);
        fflush(of);
    }
    fclose(pf);
    fclose(of);
    free(buf);
    return 0;
}
