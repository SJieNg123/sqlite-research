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

/* Chunked delivery (R3 dispatch plans): one MADV_WILLNEED per range, each a run of adjacent
 * pages cut to at most the chunk size the handler was given. How many pages one hint delivers
 * on Lambda is not measured yet (R3, Lambda section), so the chunk size is a parameter.
 * Returns the number of range hints the kernel accepted. */
int r2_deliver_willneed_ranges(void *mapping, const uint64_t *starts, const uint64_t *lengths, int n) {
    int ok = 0;
    for (int i = 0; i < n; ++i)
        if (madvise((char *)mapping + starts[i], lengths[i], MADV_WILLNEED) == 0) ++ok;
    return ok;
}
