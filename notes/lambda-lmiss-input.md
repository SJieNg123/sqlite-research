# Lambda L_miss: the published platform input

PI decision 6 (2026-12-18): the cost model's Lambda L_miss is the probe value the
paper has already published. It is a platform input, not a held-out quantity.
What the Lambda batch holds out is dT, the best region and the crossover M*.

This file is the only Lambda number the session that writes `predictions/` may
read. It copies the paper's text and nothing else. The probe's raw results
(below) were not read for this note, and the prediction session must not read them.

## Values

Each later miss is any miss after the first one in a burst at an environment's
first invocation. All values are medians.

| Function memory | First miss of the burst | Each later miss |
|---|---|---|
| 128 MB | 0.9 ms | 19 ms |
| 256 MB | 0.9 ms | 未發表 (unpublished) |

- The paper gives the first-miss median "at every memory size", which covers 256 MB.
- For 256 MB the paper gives no number for later misses. Figure 20(c) plots them,
  but neither the text nor the caption states a value, so none is copied here.
- The published probe read the package's squashfs. There is no published L_miss
  for Lambda's /tmp (ext4); `notes/costmodel-spec.md` §5 (v17) treats it, like the
  256 MB L_later, as an interval.

## Where the paper says it

The paper is the `paper` submodule on main, branch `vldb-revision`. main records commit
e1f7fb2992274128d28f4fd081dc2e976cf58ebc.

- `paper/main.tex:139` (Section 2, "Occurrence on AWS Lambda") gives the values:
  "The first miss of a burst cost a median of 0.9~ms at every memory size; at
  128~MB each later miss cost a median of 19~ms".
- `paper/main.tex:144` (caption of Figure 20, panel (c)) gives the same values:
  "Latency of the first and of each later miss in a burst of 100 consecutive
  misses at an environment's first invocation, median with interquartile
  whiskers: the first miss costs 0.9~ms at every size, whereas at 128~MB a later
  miss costs 19~ms."
- `paper/main.tex:280-282` (Section "AWS Lambda Probe") gives the conditions.
- Paper commit 21d591c (2026-10-05) introduced the split into a first miss and later misses.
- Line 139 also reports misses inside live 128 MB environments, which are later
  invocations, not first ones. Those numbers are not the input this file defines,
  so they are not copied here.

## Measurement conditions (from main.tex:280-282)

- AWS Lambda, ap-southeast-2, x86-64, Python 3.12 runtime, Linux 5.10.
- The reference database was in the deployment package, served from read-only squashfs.
- Readahead was disabled on the file.
- Each read was a single 4 KB `pread`.
- The re-read probe that opens an environment's first invocation made 100
  consecutive reads, all before any other read of the file, and none of them hit.
- A read under 100 µs counted as a hit.

## Source of the probe results

- Batch coldprobe-b2, 2026-09-29/30, 36 functions, `results/lambda/b2/residency_20260930T021827Z.csv` on main.
- The figure comes from `figures/20_lambda_residency.py`, which reads that CSV.
  `tools/regenerate_paper.sh` copies it to `paper/figures/`.
- The provenance row is `results/RESULT_PROVENANCE.md`, line 32.
