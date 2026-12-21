# Cost model specification (review item #4)

Status: draft for PI review. This file defines the model that `model/costmodel.py`
will implement and the procedure for committing its predictions. It is the
reference that `cold_reads()` in R3 and the block model in R2a align to.

## 1. What the model predicts

For a dispatch plan P and a request that runs M queries after a cold start
(handle opened during init, no query has read the database yet), the model
predicts

    dT(P, M) = T_baseline(M) - T_P(M)

where T_x(M) is the cumulative end-to-end time of the first M queries, delivery
included. dT > 0 means the plan helps.

A plan is the five-field dispatch plan defined in `prereg/drafts/R3.md`:
foreground page set, foreground hint form, background page set, background hint
form, background lead time L.

The model predicts differences, not absolute times: predicting T_baseline itself
would need a per-query CPU cost that is not calibrated. Comparisons that a
prereg states in other terms are derived from dT by a formula registered in that
prereg before any held-out data is read:

- against another reference plan Q: dT(P, M) - dT(Q, M);
- as a ratio R = T_P / T_Q - 1: R_pred = (dT(Q, M) - dT(P, M)) / T_Q_measured,
  where T_Q_measured is the measured median of Q in the same cell. The committed
  prediction is still dT; only the registered formula is applied at judgement.

From dT the model also derives:

- the best region at a given M: no-prefetch, small set (Skel family), or bulk
  (Dump family);
- the crossover M*: the smallest M at which a plan's dT becomes positive.

## 2. Model

    dT(P, M) = K(P, M) * (L_miss - c_warm)  -  s * D(P)

    D(P)     = c_fixed  +  N(P) * c_dispatch  +  U_sync(P) * L_miss

(D = 0 for the no-prefetch baseline.)

| Symbol | Meaning | Source |
|---|---|---|
| K(P, M) | cold read events the baseline incurs within M queries minus the cold read events P still incurs within M queries | `cold_reads()`, deterministic replay of the query paths (Section 3) |
| N(P) | number of hint calls the plan issues (a chunked hint covering k pages counts as one call) | the frozen page set and hint form |
| U_sync(P) | cold read events the plan's hints complete synchronously inside the hint call | storage type (Section 3) |
| L_miss | time of one cold read event, as defined per storage type in Section 3 (one event, not one page) | microbenchmark (Section 4) |
| c_dispatch | time one hint call holds the caller when the fill it starts is asynchronous, measured on a cold file, per hint form (pages per call) | microbenchmark (Section 4) |
| c_warm | time of the query's first touch of a page that is already in the page cache (it was hinted), per storage type; an avoided cold read still costs this, so the saving per event is L_miss - c_warm | microbenchmark (Section 4) |
| c_fixed | per-request cost of delivery that does not scale with N: loading the plan's page list and any setup the harness does before the first hint, on the same code path the harness uses | microbenchmark (Section 4) |
| s | share of D(P) that lands on the request path | 1 for serial plans; see below |

c_dispatch depends on k, the pages one hint call covers. It is calibrated at a set
of k values that spans every k the plans use, bulk calls included. Between two
calibrated values it is interpolated linearly; it is never extrapolated beyond
the largest calibrated k, and a plan that needs a larger k is not predicted until
that k is calibrated.

A plan that delivers with synchronous reads (pread) instead of hints is modeled
with the same formula: N counts its read calls, and every cold read event its
reads incur is in U_sync, so it is charged L_miss inside D(P).

The second term of D(P) is what separates the storage types. On the workstation
hints are asynchronous, so U_sync = 0. On squashfs the hint call decompresses the
whole block before it returns (hypothesis H-sync in R2a), so U_sync is the number
of cold blocks the plan touches.

**Overlap, hybrid and init-lead plans.** For these, s lies between 0 and 1 and
depends on contention between the helper thread and the query. The model does not
predict s. For these plans it registers only the interval implied by s = 0 and
s = 1, and the measurement decides. This limit is stated, not fitted.

## 3. Units and K by storage type

| Storage | Cold read event | What one event brings in | Evidence |
|---|---|---|---|
| mmap (harness setting) | one major fault | a 32-page read-around window | `prereg/design/r3_cumulative_model.*` |
| pread (SQLite default) | one pread of a non-resident page | only that page, except the file head (pages 1 to 12) on the first read | `prereg/design/r3_pread_probe.*` |
| squashfs (Lambda package) | one block decompression | the whole 128 KiB block, synchronously; a hint fills its own block, not the next one | `results/20261207-ccf5b168b104-56693e0f7336/` (fsdiag), `prereg/design/r2_block_model.*` |

`cold_reads(storage, plan, paths)` returns the cold read events on the request
path for each query. K is computed from it by replaying the frozen query paths.
No benchmark is rerun to compute K. Pages brought in by an earlier event count as
resident for later queries.

Hints can also remove pages that would otherwise arrive for free. The header
probe on the workstation (r4-costmodel, rules committed in 90de230 before the run,
results in 5a550b4) found, over 1,980 cells:

- H1: when pages 1 to 4 are cold, SQLite's header read (16 bytes at offset 24) is
  one cold read event that brings in pages 1 to 4 (1,800/1,800).
- H2: the next access to page 2 brings in pages 5 to 12 (120/120).
- H3: if page 2 was hinted, the second readahead does not happen; if page 1 was
  hinted, the header read hits. This held for every page a query read
  (1,860/1,860). The predicted residency of pages 3 and 4 after the query did
  not hold (420 cells); this does not change any cold read count, because those
  pages are index roots the workloads never read, and the mechanism is not
  known.

So the header read is one of three event kinds: cold over pages 1 to 4, cold over
page 1 only (page 2 already resident), or a hit (page 1 hinted). Calibration
measures the first two separately (Section 4).

Calibration A then found that the header event with page 2 already resident is
not fixed: with no idle before timing it brought in page 1 only, but after 100 to
200 ms of idle it brought in pages 1 to 4 (results/2026-12-11-46e7a4a-235199cd).
Probe D (r4-costmodel, 62bb2d6) separated the two. With the core kept busy, time
since the hint never changed the event: up to 100 ms after page 2 was filled, all
300 busy samples (both storages) read page 1 only. The change appeared only after
100 ms of sleep: pread read pages 1 to 4 in 47 of 50 samples, mmap in 10 of 50,
with the rest split between page 1 only and an outcome the probe did not resolve.
So:

- For configurations whose CPU stays busy up to the first query (no idle before
  timing; the lead time L spent busy-waiting), `cold_reads()` uses "page 1 only"
  for any L, and L_hdr,1 is the value calibrated with no idle.
- For configurations that sleep before the first query, the header event is not
  one fixed kind. The model gives an interval whose two ends assume "page 1
  only" and "pages 1 to 4", and does not give a point prediction for it.
- On squashfs the header question does not arise: pages 1 to 32 share one
  128 KiB block, so the header read is one block decompression in every case.

At d = 100 ms, 4 to 8 of 50 samples in every cell, busy ones included, took 0.5
to 1.7 ms. The cause is not recorded (NVMe power saving is one candidate;
`default_ps_max_latency_us` is 100000). It matters only for leads of about
100 ms or more on the workstation, beyond the registered L grid.

A rule that reproduces all 1,980 cells was written from this same probe. It is
in-sample. It is used in `cold_reads()` only after it is checked, before being
run, on data it was not written from: queries 2 to M of the same seeds, and plans
the probe did not include. That check is registered before it runs.

The pread head rule (pages 1 to 12) was written after seeing M = 1, so only M > 1
counts as an independent check of it.

## 4. Calibration

- L_miss and c_dispatch come only from workstation microbenchmarks. No batch
  result (unified_v7, R1, or the final batch) is used to fit them.
- Each is measured per storage type that exists on the workstation (mmap, pread)
  and per CPU configuration registered in R3: unrestricted, and CPUQuota 7% at
  the 100 ms and 14.3 ms periods.
- The microbenchmark scripts, their raw output and the fitted values are
  committed before any prediction is written.
- Each sample records the CPU frequency the core reported and the cgroup
  throttling counters, so that slowdown from the quota can be told apart from
  slowdown from waiting or frequency scaling.
- Calibration A showed that on this machine 100 to 200 ms of idle drops the core
  to about 624 MHz and raises L_miss by 34 to 61%, with or without a quota. A
  prediction for a configuration uses the calibration values of the
  configuration with the same CPU state at timing (same idle before timing, same
  quota), never values from another one.
- L_miss is measured for every kind of cold read event the first query actually
  pays, not only a random 4 KiB read. On the workstation this includes the two
  header kinds of Section 3: cold over pages 1 to 4, and cold over page 1 only
  with page 2 already resident. Each kind has a validity rule that checks exactly
  which pages the event brought in, and a sample that fails it is excluded.
- unified_v7 was used once, before this spec, to choose between the one-page and
  the 32-page read-around model for mmap. That use is recorded in
  `.audit/r3-overlap.tsv` and is not repeated.
- After calibration, the model may be compared with unified_v7 as an in-sample
  diagnostic. The comparison is reported as such and never feeds back into the
  fitted values.
- The `majflt` column of unified_v7 counts faults over the whole run (about 185 in
  every arm), not the faults a plan saved in the first query, so it is not used
  as a miss count anywhere. K comes only from `cold_reads()`.

## 5. Platform inputs for held-out predictions

| Platform | Unit | U_sync | L_miss | c_dispatch | CPU |
|---|---|---|---|---|---|
| Workstation | from Section 3 | 0 | microbenchmark | microbenchmark | as registered |
| Lambda squashfs (R2a) | 128 KiB block | cold blocks touched (H-sync) | published probe values, see below | interval, see below | 128 MB and 256 MB functions |
| Lambda /tmp (R2b) | 4 KiB page | 0 | not published; interval, see below | interval, see below | as above |

Lambda L_miss (open item 1, decided: the published probe values are platform
inputs; source `notes/lambda-lmiss-input.md`). The probe reports, for reads in an
environment's first invocation, a cheap first miss (L_first, 0.9 ms at every
memory size) and a dearer cost for each later miss (L_later, 19 ms at 128 MB).
The model maps them per invocation: the first cold block event of an invocation
costs L_first, and every later one costs L_later, whether a hint or a query
caused it. For 256 MB, L_later is not published and no unpublished Lambda timing
may be read. The 256 MB predictions therefore treat L_later as unknown within
[L_first, L_later at 128 MB], the two published values, on the stated assumption
that twice the CPU does not make decompression slower. A 256 MB cell whose
predicted class is the same across that whole range is registered; a cell whose
class changes within it is registered as "undetermined (model)". R4 states this
assumption.

The published probe read the package's squashfs, so it gives no L_miss for
Lambda's /tmp (ext4). For R2b, L_miss is likewise treated as unknown, within
[the workstation's pread L_miss in configuration u, L_later at 128 MB], with the
same rule: a cell is registered only where its predicted class does not change
across that range, otherwise "undetermined (model)". R4 states that this range is
an assumption, not a measurement.

No workstation configuration is known to match the CPU state of a Lambda
function: calibration A showed that the quota configurations differ from the
unrestricted one mainly through idle frequency scaling, and that b14 throttles
inside the timed section. So for Lambda, c_dispatch, c_warm and c_fixed are not
taken from one configuration. Each is an interval whose ends are the smallest and
largest calibrated value across the workstation configurations u, b100 and b14,
for the matching storage and hint form, and the Lambda prediction is the interval
these imply. The hint cap on Lambda is the value measured there by the residency
probe (no timing), not the workstation's read_ahead_kb. That probe (HC1, results
in r2-lambda `results/20261212-1f9096479050-163031abaf6c/`) found no cap up to
128 pages, the largest size tested, on both squashfs and /tmp.

Window-chunked delivery uses W = 32 pages per hint on both platforms. On Lambda
this is one squashfs block per hint, it lies inside the measured no-cap range,
and it keeps every hint inside the calibrated range of c_dispatch (k ≤ 32). A
Lambda hint longer than the measured no-cap range (128 pages) is refused, not
predicted with a cap or a partial read.

The two platforms send hints with different system calls: the workstation uses
`posix_fadvise(POSIX_FADV_WILLNEED)` on a file descriptor (warmer and harness),
and Lambda uses `madvise(MADV_WILLNEED)` on a shared read-only mapping (R2
handler and HC1). c_dispatch for Lambda therefore comes from a workstation
calibration of `madvise(MADV_WILLNEED)` on a mapping, with the same method, k
values and CPU configurations as the posix_fadvise calibration, not from the
posix_fadvise values. Whether the two calls reach the same readahead path in the
kernel is checked against the kernel source for both kernels (the workstation's
and Lambda's 5.10), with file and line cited; until then the model makes no use
of that claim.

c_fixed for Lambda follows the same rule as on the workstation: it is measured on
the code path that actually delivers, which on Lambda is the R2 handler's
(`handler.py` loading the plan's page list and calling `deliver.c`), not the
workstation warmer. It is calibrated on the workstation by running that handler
code at a pinned commit of r2-lambda, in the configurations u, b100 and b14, and
the Lambda interval is the min and max across them. Lambda's /tmp is ext4, as
fsdiag recorded (`results/20261207-ccf5b168b104-56693e0f7336/`).

The model predicts what the held-out measurement measures. The R2 handler times
the request from t0, so Lambda's c_fixed covers only the request path from t0 to
the return of the delivery call. Loading the plan during init (reading and
parsing the bundle, building the hint list) is not part of c_fixed. The plan-specific part of it is still a
cost a cold start pays and the baseline does not, so it is calibrated as a
separate descriptive value (c_init), reported beside the predictions, and the R2
handler records it per point with its own timer during init (not from Lambda's
Init Duration, which also contains the runtime's own startup).

c_init is only the plan-specific part, and only the work a plan actually needs:
computing the plan's offsets once, checking their bounds (including that each
offset is an integer), and building the hint objects. Work the harness does for other reasons is excluded: the offset array
used only by the legacy path, and any second computation of the same offsets. Reading the
bundle, checking its hash and parsing it are not part of c_init: the test bundle
holds the plans and queries of every workload and seed, and baseline points read
and parse it too, so that time is an artifact of the harness, not a cost of the
plan. Slicing the queries for the M axis belongs to the workload, not the plan.
The handler records all three parts separately (read, parse, build), and only the
build part is c_init. The workstation
warmer reads its page list inside the timed region, so the two platforms draw
the boundary of the timed region differently; the paper states this.

## 6. Held-out set and outputs

Held-out configurations are listed in `prereg/R4.md` (to be written):

- all Lambda configurations of R2a and R2b, M in {1, 10, 100};
- the workstation final-batch configurations of R3 (open item 2);
- on the second host, only conditions that have never been run there (for
  example a budget sweep), registered before they run.

Results already reported for the second host are not held-out: they have been
read, and a model can be made to match them after the fact. If the paper compares
the model with them, it labels the comparison a retrodiction.

`prereg/R4.md` states, for every held-out group, what the paper says if the
prediction fails, not only what it says if it holds.

`predictions/heldout.json` holds one record per configuration:

    {config_id, platform, storage, plan, M,
     dT_point, dT_interval, best_region, crossover_M}

For overlap, hybrid and init-lead plans, `dT_point` is null and `dT_interval`
gives the s = 0 and s = 1 bounds.

## 7. Procedure

1. Write `prereg/R4.md` with the held-out list and the scoring rule (predicted vs
   measured best region, and whether the measured dT CI overlaps the predicted
   interval).
2. Commit calibration (Section 4).
3. A session that has not read `main.tex`, `results/lambda/` or any held-out result
   writes and commits `predictions/heldout.json`, given only this spec,
   `prereg/R4.md` and the model code.
4. Before any held-out result is read, show `git log --format='%H %ci'` for
   `predictions/heldout.json` and every held-out results directory, and show that
   the prediction commit is earlier.
5. `scripts/plot_phase.py` regenerates `figures/phase_diagram.pdf` (regions:
   no-prefetch, small set, bulk; axes: L_miss / c_dispatch and M; each platform
   marked) and `tables/heldout.tex` (predicted vs measured region and dT with CI).
   Every miss is reported as a miss.

## 8. Merging the existing scripts

`model/costmodel.py` replaces `r3_cumulative_model.py` and `r2_block_model.py` as
the single model. The merge is accepted only if it reproduces both existing
outputs (`r3_cumulative_model.out`, `r2_block_model.out`) byte for byte, except
for cells that a recorded rule change explains. Each such change is listed with
its evidence (for example, the header rule above changes the first-query count of
workload A seed 1 by one event), and the merge test checks that every differing
cell is covered by a listed change and that no other cell differs.

Division of roles with R2a: R2a judges direction at M = 1 from the block model, as
registered. #4 predicts the size of dT, the best region and M*. R2a cites
`predictions/heldout.json` once it is committed, and its judgement rule does not
change.

## 9. Open items for the PI

1. **Lambda L_miss.** May the model use the miss cost already published from the
   Lambda probe, as a platform input? If yes, the held-out claim covers dT, the
   best region and M*, not L_miss. If no, the model needs another source for it,
   and no Lambda timing may be used.
2. **Workstation configurations as held-out.** The model is calibrated only on
   microbenchmarks, so predicting the R3 configurations costs little and adds a
   second validation. Include them or not.
3. **Headline.** Whether the paper's first contribution becomes this decision rule
   (see `notes/r3-headline-for-pi.md` and `notes/r2-prediction-for-pi.md`).
