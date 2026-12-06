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
