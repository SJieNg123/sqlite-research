/* Per-page MADV_WILLNEED delivery in C, the loop static_experiment/tools/src/prefetch_runner.c
 * runs on the workstation, so deliver_us carries no interpreter cost per page.
 * Returns the number of hints the kernel accepted. */
#include <stddef.h>
#include <stdint.h>
#include <sys/mman.h>

int r2_deliver_willneed(void *mapping, const uint64_t *offsets, int n) {
    int ok = 0;
    for (int i = 0; i < n; ++i)
        if (madvise((char *)mapping + offsets[i], 4096, MADV_WILLNEED) == 0) ++ok;
    return ok;
}

/* R3 dispatch plans. Both loops record CLOCK_MONOTONIC (the clock of Python's time.monotonic_ns)
 * just before their first hint and just after their last one returns, so a helper's start and
 * end are when its hints went out, not when the Python thread around them ran. first_ns is
 * volatile: initialization polls it from another thread while the loop runs. */
#include <time.h>

static uint64_t r2_now_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000ull + (uint64_t)t.tv_nsec;
}

/* Per-page: one MADV_WILLNEED per page. Returns the number of hints the kernel accepted. */
int r2_deliver_willneed_timed(void *mapping, const uint64_t *offsets, int n,
                              volatile uint64_t *first_ns, volatile uint64_t *last_ns) {
    int ok = 0;
    *first_ns = r2_now_ns();
    for (int i = 0; i < n; ++i)
        if (madvise((char *)mapping + offsets[i], 4096, MADV_WILLNEED) == 0) ++ok;
    *last_ns = r2_now_ns();
    return ok;
}

/* Chunked: one MADV_WILLNEED per range, each a run of adjacent pages cut to at most the chunk
 * size the handler was given. How many pages one hint delivers on Lambda is not measured yet
 * (R3, Lambda section), so the chunk size is a parameter. Returns the range hints accepted. */
int r2_deliver_willneed_ranges(void *mapping, const uint64_t *starts, const uint64_t *lengths, int n,
                               volatile uint64_t *first_ns, volatile uint64_t *last_ns) {
    int ok = 0;
    *first_ns = r2_now_ns();
    for (int i = 0; i < n; ++i)
        if (madvise((char *)mapping + starts[i], lengths[i], MADV_WILLNEED) == 0) ++ok;
    *last_ns = r2_now_ns();
    return ok;
}
