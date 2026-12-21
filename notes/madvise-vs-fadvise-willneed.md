# madvise(MADV_WILLNEED) on a file mapping vs posix_fadvise(POSIX_FADV_WILLNEED)

For the paper's explanation only; `model/costmodel.py` does not depend on it (user 2026-12-13). Read
2026-12-13 from upstream source at tags `v5.10.255` (the upstream stable release with the number of
Lambda's Amazon 5.10.255 kernel) and `v6.17` (the workstation's 6.17.0-41-generic), fetched from
`github.com/gregkh/linux` (`mm/madvise.c`, `mm/fadvise.c`, `mm/readahead.c`, `mm/internal.h`,
`fs/squashfs/inode.c`). Amazon's own patches to 5.10 and Ubuntu's to 6.17 were not read.

## Answer

In both versions, for a mapping of a regular file that is neither shmem (tmpfs) nor DAX,
`madvise(MADV_WILLNEED)` ends in the same call `posix_fadvise(POSIX_FADV_WILLNEED)` makes:
`vfs_fadvise(file, offset, len, POSIX_FADV_WILLNEED)`. From there the readahead path is identical.
The two differ only before that call: madvise takes the mm lock, finds the VMAs and converts the
address to a file offset; fadvise looks up the file descriptor. That difference is in what a call
costs the caller, which is why amendment 6 measures c_dispatch for madvise separately; it is not in
which pages the kernel reads.

## Path, v5.10.255

madvise:
- `mm/madvise.c:1164` `SYSCALL_DEFINE3(madvise, ...)` → `do_madvise` (`:1066`), which takes
  `mmap_read_lock` (`:1107`) and walks the VMAs from `find_vma_prev` (`:1115`) → `madvise_vma`
  (`:930`), `case MADV_WILLNEED` (`:936-937`) → `madvise_willneed` (`:258`).
- `madvise_willneed`: anonymous mapping → swap-in walk (`:268`); shmem mapping →
  `force_shm_swapin_readahead` (`:274`); DAX → ignored (`:284`); otherwise `get_file` (`:296`),
  `mmap_read_unlock` (`:299`), offset = `start - vma->vm_start + (vm_pgoff << PAGE_SHIFT)`, and
  `vfs_fadvise(file, offset, end - start, POSIX_FADV_WILLNEED)` (`:300`).

posix_fadvise:
- `mm/fadvise.c:206` `SYSCALL_DEFINE4(fadvise64_64, ...)` → `ksys_fadvise64_64` (`:192`), `fdget`
  (`:194`) → `vfs_fadvise(f.file, ...)` (`:200`).

Common from `vfs_fadvise` (`mm/fadvise.c:181`):
- `file->f_op->fadvise` if the filesystem defines one (`:183-184`), else `generic_fadvise` (`:186`).
- `generic_fadvise`, `case POSIX_FADV_WILLNEED` (`:97`) → `force_page_cache_readahead` (`:107`),
  defined in `mm/internal.h:75` as `force_page_cache_ra(&ractl, &file->f_ra, nr_to_read)`.
- `force_page_cache_ra` (`mm/readahead.c:274`): `max_pages = max(bdi->io_pages, ra->ra_pages)`
  (`:290`) and `nr_to_read = min(nr_to_read, max_pages)` (`:291`), then `do_page_cache_ra` in
  2 MB chunks (`:298`) → `page_cache_ra_unbounded` (`:267`).

## Path, v6.17

madvise:
- `mm/madvise.c:1985` `SYSCALL_DEFINE3(madvise, ...)` → `do_madvise` (`:1962`) →
  `madvise_do_behavior` (`:1865`) → `madvise_walk_vmas`; MADV_WILLNEED takes
  `MADVISE_MMAP_READ_LOCK` (`get_lock_mode`, `:1699`, `:1714`) → `madvise_vma_behavior` (`:1333`),
  `case MADV_WILLNEED` (`:1347-1348`) → `madvise_willneed` (`:283`).
- `madvise_willneed`: anonymous → swap-in walk (`:293`); shmem → `shmem_swapin_range` (`:299`); DAX →
  ignored (`:309`); otherwise `get_file` (`:321`), `mmap_read_unlock` (`:324`), and
  `vfs_fadvise(file, offset, end - start, POSIX_FADV_WILLNEED)` (`:325`).

posix_fadvise:
- `mm/fadvise.c:201` `SYSCALL_DEFINE4(fadvise64_64, ...)` → `ksys_fadvise64_64` (`:191`),
  `CLASS(fd, f)(fd)` (`:193`) → `vfs_fadvise(fd_file(f), ...)` (`:198`).

Common from `vfs_fadvise` (`mm/fadvise.c:180`):
- `f_op->fadvise` if defined (`:182-183`), else `generic_fadvise` (`:185`), `case POSIX_FADV_WILLNEED`
  → `force_page_cache_readahead` (`:106`), defined in `mm/internal.h:463` as
  `force_page_cache_ra(&ractl, nr_to_read)`.
- `force_page_cache_ra` (`mm/readahead.c:334`): the same clamp `max(bdi->io_pages, ra->ra_pages)`
  (`:349-350`), `do_page_cache_ra` in 2 MB chunks (`:356`) → `page_cache_ra_unbounded` (`:327`).

## squashfs

`fs/squashfs/inode.c` gives regular files `generic_ro_fops` (v5.10.255 `:167`, `:225`; v6.17 `:159`,
`:204`), which has no `.fadvise`, so both calls reach `generic_fadvise` and the same readahead on
squashfs.

## Lambda /tmp

Lambda's `/tmp` is ext4, as fsdiag recorded (`results/20261207-ccf5b168b104-56693e0f7336/`, on the
r2-lambda line; spec section 5), and there `MADV_WILLNEED` filled only the hinted page. ext4 is a
regular block filesystem, not shmem or DAX, so `madvise_willneed` takes the `vfs_fadvise` branch above.
This session did not open that results directory (no Lambda measurement is read before the
predictions are committed); the filesystem type is cited as the user reported it from fsdiag
(2026-12-13).

## Limits

- Upstream only; Amazon's 5.10.255 and Ubuntu's 6.17.0-41 patches were not checked.
- Both calls clamp one hint to `max(bdi->io_pages, ra->ra_pages)` pages. That the workstation's
  32-page cap (amendment 5) and HC1's no-cap-up-to-128 on Lambda come from this clamp is a
  hypothesis; neither device's `io_pages` was read.
