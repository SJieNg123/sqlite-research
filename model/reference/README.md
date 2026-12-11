# Reference outputs for the costmodel merge test (spec §8)

Copied unchanged from branch `r3-overlap` (commit 91cfb4c):

| file | source | git blob |
|---|---|---|
| `r3_cumulative_model.out` | `prereg/design/r3_cumulative_model.out` (last changed 9c06b46) | d0cf74c0708eaa98ff8eaebb69894e7981a70a70 |
| `r2_block_model.out` | `prereg/design/r2_block_model.out` (last changed ca293a4) | acd9c04b0a1c9631ba1294e05c31533b2ef54139 |

Both regenerate byte for byte on this checkout's inputs from their scripts at r3-overlap
(`r3_cumulative_model.py` blob 73d1233e2d2d,
`r2_block_model.py` blob 9c5892c34aa7; the r2 bundle built from the
same unified_v7 hotsets and workload first ops as `deployment/lambda/r2/make_bundle.py`), checked 2026-12-11.
