/* hdr1_delay_probe.c: one process of probe D (prereg/R4-calib-D.md).
 *
 * Separates the time since page 2 was hinted from the CPU's state after idling, for SQLite's
 * header read with page 2 resident (calib's lmiss_hdr1). Runs the samples in --plan in order and
 * appends one CSV row per sample to --out.
 *
 * Per sample (storage mmap keeps a mapping of the DB open throughout, storage pread does not, as
 * calib): open the DB; reset as calib (MADV_COLD, MADV_PAGEOUT, MADV_DONTNEED on a mapping, then
 * the drop-caches helper); count the file's resident pages (must be 0); spin --spin-ms so the core
 * is busy at the hint; POSIX_FADV_WILLNEED page 2 from a separate open file; busy-poll mincore
 * (no sleep) until page 2 is resident; record the resident ranges of pages 1-33 (must be "2-2");
 * then wait d ms, busy (spin) or sleep (clock_nanosleep); read scaling_cur_freq; time one 16-byte
 * pread at offset 24; read scaling_cur_freq; record the resident ranges of pages 1-33 and the
 * file's resident page count.
 *
 * Plan rows: idx,storage,mode,d_ms   mode is busy or sleep, or none with d_ms 0 (no wait: one cell).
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
#define HDR_OFF 24L
#define HDR_LEN 16
#define HDR_SPAN 33L            /* pages 1-33, as calib's header kinds */
#define POLL_TIMEOUT_NS 2000000000LL

static const char *g_db, *g_helper;
static char g_freq[128];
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

static long read_freq_khz(void) {
    FILE *f = fopen(g_freq, "r");
    long v = -1;
    if (f) {
        if (fscanf(f, "%ld", &v) != 1) v = -1;
        fclose(f);
    }
    return v;
}

static void spin_ns(long long ns) {
    long long end = now_ns() + ns;
    volatile uint64_t acc = 0;
    while (now_ns() < end)
        for (int k = 0; k < 1000; ++k) acc += (uint64_t)k * 2654435761u;
}

static void sleep_ns(long long ns) {
    struct timespec t = {ns / 1000000000LL, ns % 1000000000LL};
    while (clock_nanosleep(CLOCK_MONOTONIC, 0, &t, &t) == EINTR) {}
}

static void run_helper(void) {
    pid_t p = fork();
    if (p < 0) die("fork");
    if (p == 0) { execl(g_helper, g_helper, (char *)NULL); _exit(127); }
    int st;
    if (waitpid(p, &st, 0) < 0 || !WIFEXITED(st) || WEXITSTATUS(st) != 0) {
        fprintf(stderr, "hdr1_delay_probe: %s failed (status %d)\n", g_helper, st);
        exit(1);
    }
}

static char *map_file(int fd) {
    char *m = mmap(NULL, (size_t)g_npages * PAGE, PROT_READ, MAP_SHARED, fd, 0);
    if (m == MAP_FAILED) die("mmap");
    return m;
}

static void unmap(char *m) { munmap(m, (size_t)g_npages * PAGE); }

static long resident(const char *map, long first, long count) {
    unsigned char *v = malloc((size_t)count);
    if (!v) die("malloc");
    if (mincore((void *)(map + (first - 1) * PAGE), (size_t)count * PAGE, v) != 0) die("mincore");
    long n = 0;
    for (long i = 0; i < count; i++) n += v[i] & 1;
    free(v);
    return n;
}

static void resident_ranges(const char *map, long last, char *out, size_t cap) {
    unsigned char v[HDR_SPAN];
    if (mincore((void *)map, (size_t)last * PAGE, v) != 0) die("mincore");
    size_t used = 0;
    out[0] = 0;
    for (long i = 0; i < last; i++) {
        if (!(v[i] & 1)) continue;
        long j = i;
        while (j + 1 < last && (v[j + 1] & 1)) j++;
        int w = snprintf(out + used, cap - used, "%s%ld-%ld", used ? " " : "", i + 1, j + 1);
        if (w < 0 || (size_t)w >= cap - used) die("ranges overflow");
        used += (size_t)w;
        i = j;
    }
}

static void reset(int fd) {
    char *m = map_file(fd);
    madvise(m, (size_t)g_npages * PAGE, MADV_COLD);
    madvise(m, (size_t)g_npages * PAGE, MADV_PAGEOUT);
    madvise(m, (size_t)g_npages * PAGE, MADV_DONTNEED);
    unmap(m);
    run_helper();
}

int main(int argc, char **argv) {
    const char *plan = NULL, *out = NULL;
    int cpu = -1, spin_ms = 10, round_no = -1;
    for (int i = 1; i + 1 < argc; i += 2) {
        if (!strcmp(argv[i], "--db")) g_db = argv[i + 1];
        else if (!strcmp(argv[i], "--plan")) plan = argv[i + 1];
        else if (!strcmp(argv[i], "--out")) out = argv[i + 1];
        else if (!strcmp(argv[i], "--helper")) g_helper = argv[i + 1];
        else if (!strcmp(argv[i], "--round")) round_no = atoi(argv[i + 1]);
        else if (!strcmp(argv[i], "--cpu")) cpu = atoi(argv[i + 1]);
        else if (!strcmp(argv[i], "--spin-ms")) spin_ms = atoi(argv[i + 1]);
        else { fprintf(stderr, "hdr1_delay_probe: unknown argument %s\n", argv[i]); return 2; }
    }
    if (!g_db || !plan || !out || !g_helper || cpu < 0 || round_no < 0) {
        fprintf(stderr, "usage: hdr1_delay_probe --db F --plan F --out F --helper F --round R --cpu N"
                        " [--spin-ms 10]\n");
        return 2;
    }
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpu, &set);
    if (sched_setaffinity(0, sizeof set, &set) != 0) die("sched_setaffinity (cpu outside the mask?)");
    snprintf(g_freq, sizeof g_freq, "/sys/devices/system/cpu/cpu%d/cpufreq/scaling_cur_freq", cpu);

    struct stat st;
    if (stat(g_db, &st) != 0) die("stat db");
    g_npages = st.st_size / PAGE;

    FILE *pf = fopen(plan, "r"), *of = fopen(out, "a");
    if (!pf || !of) die("plan/out");
    char *buf = aligned_alloc(PAGE, PAGE);
    char line[256];
    while (fgets(line, sizeof line, pf)) {
        long idx, d_ms;
        char storage[16], mode[16];
        if (sscanf(line, "%ld,%15[^,],%15[^,],%ld", &idx, storage, mode, &d_ms) != 4) continue;  /* header */
        int is_mmap = !strcmp(storage, "mmap"), busy = !strcmp(mode, "busy");
        int none = !strcmp(mode, "none");
        if (!(is_mmap || !strcmp(storage, "pread")) || !(busy || none || !strcmp(mode, "sleep"))
            || (none != (d_ms == 0)) || d_ms < 0) {
            fprintf(stderr, "hdr1_delay_probe: plan row %s", line);
            return 2;
        }

        int fd = open(g_db, O_RDONLY);
        if (fd < 0) die("open db");
        char *map = is_mmap ? map_file(fd) : NULL;
        reset(fd);
        char *chk = is_mmap ? map : map_file(fd);
        long pre = resident(chk, 1, g_npages);
        memset(buf, 0, PAGE);   /* the helper's fork left buf copy-on-write (calib amendment 1) */

        spin_ns(spin_ms * 1000000LL);
        long f_hint = read_freq_khz();
        long long h0 = now_ns();
        int hfd = open(g_db, O_RDONLY);
        if (hfd < 0) die("open db for the hint");
        int e = posix_fadvise(hfd, PAGE, PAGE, POSIX_FADV_WILLNEED);
        close(hfd);
        if (e) { fprintf(stderr, "hdr1_delay_probe: hint of page 2: %s\n", strerror(e)); exit(1); }
        while (resident(chk, 2, 1) != 1)
            if (now_ns() - h0 > POLL_TIMEOUT_NS) { fprintf(stderr, "hdr1_delay_probe: page 2 not resident\n"); exit(1); }
        long long h1 = now_ns();
        char primed[256];
        resident_ranges(chk, HDR_SPAN, primed, sizeof primed);
        if (!is_mmap) unmap(chk);

        long long w0 = now_ns(), u0 = thread_cpu_ns();
        if (d_ms > 0) {
            if (busy) spin_ns(d_ms * 1000000LL);
            else sleep_ns(d_ms * 1000000LL);
        }
        long f_pre = read_freq_khz();
        struct rusage r0, r1;
        getrusage(RUSAGE_SELF, &r0);
        long long u1 = thread_cpu_ns();
        long long t0 = now_ns();
        ssize_t got = pread(fd, buf, HDR_LEN, HDR_OFF);
        long long t1 = now_ns();
        int rc = got == HDR_LEN ? 0 : got < 0 ? errno : -1;
        long f_post = read_freq_khz();
        getrusage(RUSAGE_SELF, &r1);

        chk = is_mmap ? map : map_file(fd);
        char post_pages[256];
        resident_ranges(chk, HDR_SPAN, post_pages, sizeof post_pages);
        long post_file = resident(chk, 1, g_npages);
        unmap(chk);
        close(fd);

        fprintf(of, "%d,%d,%ld,%s,%s,%ld,%ld,%s,%.1f,%.1f,%.1f,%.1f,%ld,%ld,%ld,%lld,%d,%ld,%ld,%s,%ld\n",
                round_no, (int)getpid(), idx, storage, mode, d_ms, pre, primed,
                (h1 - h0) / 1000.0, (t0 - h0) / 1000.0, (t0 - w0) / 1000.0,
                ((t0 - w0) - (u1 - u0)) / 1000.0, f_hint, f_pre, f_post, t1 - t0, rc,
                r1.ru_majflt - r0.ru_majflt, r1.ru_minflt - r0.ru_minflt, post_pages, post_file);
        fflush(of);
    }
    fclose(pf);
    fclose(of);
    free(buf);
    return 0;
}
