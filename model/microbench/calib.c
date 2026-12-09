/* calib.c: one process of the #4 calibration microbenchmark (prereg/drafts/R4-calib.md).
 *
 * Runs the samples listed in --plan, in order, and appends one CSV row per sample to --out.
 * run_calib.py writes the plan and starts one calib process per (round, CPU configuration),
 * inside a systemd scope for the CPUQuota configurations.
 *
 *   lmiss     one cold read of one page: a load from the mapping (storage mmap) or a 4 KB
 *             pread (storage pread). Timed alone.
 *   dispatch  n POSIX_FADV_WILLNEED hints of k pages each on a cold file, ascending offsets,
 *             as the warmer issues them. Timed as one loop, with the cumulative time at
 *             j = 1, 2, 4, ... and n.
 *
 * Per sample, mirroring benchmark_harness: open and map the DB before the reset; reset with
 * MADV_COLD, MADV_PAGEOUT, MADV_DONTNEED on the mapping and then the drop-caches helper;
 * check that no page of the file is resident; spin the core --spin-ms (wall clock, as
 * spin_warm_cpu); sleep --wait-ms; then the timed section. A fresh open per sample also
 * gives a fresh readahead state, so mmap read-around is not switched off by earlier misses.
 * Storage pread keeps no mapping during the spin, wait and timed section; its residency
 * checks map the file only around them.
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
#define DELIVER_TIMEOUT_MS 2000
#define MAX_CP 32

typedef struct { long long nr_periods, nr_throttled, throttled_usec; } cpustat_t;

static const char *g_db, *g_helper, *g_config;
static char g_cpustat[1024], g_cpumax[64] = "none";
static long g_npages;

static long long now_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000000000LL + t.tv_nsec;
}

static void die(const char *what) { perror(what); exit(1); }

static uint64_t splitmix(uint64_t *s) {
    uint64_t z = (*s += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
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

int main(int argc, char **argv) {
    const char *plan = NULL, *out = NULL;
    int cpu = -1, spin_ms = 10, wait_ms = 0, round_no = -1;
    for (int i = 1; i + 1 < argc; i += 2) {
        if (!strcmp(argv[i], "--db")) g_db = argv[i + 1];
        else if (!strcmp(argv[i], "--plan")) plan = argv[i + 1];
        else if (!strcmp(argv[i], "--out")) out = argv[i + 1];
        else if (!strcmp(argv[i], "--helper")) g_helper = argv[i + 1];
        else if (!strcmp(argv[i], "--config")) g_config = argv[i + 1];
        else if (!strcmp(argv[i], "--round")) round_no = atoi(argv[i + 1]);
        else if (!strcmp(argv[i], "--cpu")) cpu = atoi(argv[i + 1]);
        else if (!strcmp(argv[i], "--spin-ms")) spin_ms = atoi(argv[i + 1]);
        else if (!strcmp(argv[i], "--wait-ms")) wait_ms = atoi(argv[i + 1]);
        else { fprintf(stderr, "calib: unknown argument %s\n", argv[i]); return 2; }
    }
    if (!g_db || !plan || !out || !g_helper || !g_config || cpu < 0 || round_no < 0) {
        fprintf(stderr, "usage: calib --db F --plan F --out F --helper F --config C --round R --cpu N"
                        " [--spin-ms 10] [--wait-ms 0]\n");
        return 2;
    }
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpu, &set);
    if (sched_setaffinity(0, sizeof set, &set) != 0) die("sched_setaffinity (cpu outside the mask?)");
    cgroup_paths();

    struct stat st;
    if (stat(g_db, &st) != 0) die("stat db");
    g_npages = st.st_size / PAGE;

    FILE *pf = fopen(plan, "r"), *of = fopen(out, "a");
    if (!pf || !of) die("plan/out");
    char *buf = aligned_alloc(PAGE, PAGE);
    char line[256];
    while (fgets(line, sizeof line, pf)) {
        long idx, k, n;
        char quantity[16], storage[16];
        unsigned long long seed;
        if (sscanf(line, "%ld,%15[^,],%15[^,],%ld,%ld,%llu", &idx, quantity, storage, &k, &n, &seed) != 6)
            continue;                                   /* header */
        int is_mmap = !strcmp(storage, "mmap"), is_lmiss = !strcmp(quantity, "lmiss");

        int fd = open(g_db, O_RDONLY);
        if (fd < 0) die("open db");
        char *map = is_mmap ? map_file(fd) : NULL;
        reset(fd);
        char *chk = is_mmap ? map : map_file(fd);
        long pre = resident(chk, 1, g_npages);
        if (!is_mmap) unmap(chk);

        uint64_t s = seed;
        long *slots = is_lmiss ? NULL : pick_slots(seed, k, n);
        long page = is_lmiss ? HEAD_PAGES + 1 + RA_HALF
                               + (long)(splitmix(&s) % (uint64_t)(g_npages - HEAD_PAGES - 2 * RA_HALF))
                             : slots[0];

        cpustat_t c0 = read_cpustat();
        spin(spin_ms);
        sleep_ms(wait_ms);
        cpustat_t c1 = read_cpustat();
        struct rusage r0, r1;
        getrusage(RUSAGE_SELF, &r0);
        long long cp[MAX_CP];
        long cpj[MAX_CP];
        int ncp = 0, rc = 0;
        long long t0 = now_ns(), t1;
        if (is_lmiss) {
            if (is_mmap) {
                volatile char v = map[(page - 1) * PAGE];
                (void)v;
            } else {
                ssize_t got = pread(fd, buf, PAGE, (page - 1) * PAGE);
                if (got != PAGE) rc = got < 0 ? errno : -1;
            }
            t1 = now_ns();
        } else {
            long next = 1;
            for (long j = 0; j < n; j++) {
                int e = posix_fadvise(fd, (slots[j] - 1) * PAGE, k * PAGE, POSIX_FADV_WILLNEED);
                if (e && !rc) rc = e;
                if (j + 1 == next || j + 1 == n) {
                    if (ncp < MAX_CP) { cp[ncp] = now_ns() - t0; cpj[ncp] = j + 1; ncp++; }
                    if (j + 1 == next) next *= 2;
                }
            }
            t1 = now_ns();
        }
        getrusage(RUSAGE_SELF, &r1);
        cpustat_t c2 = read_cpustat();

        chk = is_mmap ? map : map_file(fd);
        long post_window = 0, delivered = 0;
        long long deliver_ms = -1;
        if (is_lmiss) {
            post_window = resident(chk, page - RA_HALF, 2 * RA_HALF);
        } else {
            long long w0 = now_ns();
            for (;;) {
                delivered = 0;
                for (long j = 0; j < n; j++) delivered += resident(chk, slots[j], k);
                long long el = (now_ns() - w0) / 1000000LL;
                if (delivered == n * k || el >= DELIVER_TIMEOUT_MS) { deliver_ms = el; break; }
                sleep_ms(1);
            }
        }
        long post_file = resident(chk, 1, g_npages);
        unmap(chk);
        close(fd);
        free(slots);

        fprintf(of, "%s,%d,%d,%ld,%s,%s,%ld,%ld,%llu,%ld,%ld,%lld,", g_config, round_no, (int)getpid(), idx,
                quantity, storage, k, n, seed, page, pre, t1 - t0);
        for (int c = 0; c < ncp; c++) fprintf(of, "%s%ld:%lld", c ? ";" : "", cpj[c], cp[c]);
        fprintf(of, ",%ld,%ld,%d,%lld,%lld,%lld,%lld,%lld,%lld,%ld,%ld,%ld,%lld,%s\n",
                r1.ru_majflt - r0.ru_majflt, r1.ru_minflt - r0.ru_minflt, rc,
                c1.nr_periods - c0.nr_periods, c1.nr_throttled - c0.nr_throttled,
                c1.throttled_usec - c0.throttled_usec,
                c2.nr_periods - c1.nr_periods, c2.nr_throttled - c1.nr_throttled,
                c2.throttled_usec - c1.throttled_usec,
                post_window, delivered, post_file, deliver_ms, g_cpumax);
        fflush(of);
    }
    fclose(pf);
    fclose(of);
    free(buf);
    return 0;
}
