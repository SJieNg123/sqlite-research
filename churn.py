#!/usr/bin/env python3
"""churn.py — churn-checkpoint experiment (figs 07 + 12); the `run_experiment.py churn` subcommand.

Measurement is strictly via the shared pipeline (run_experiment.run_baseline / run_one:
full-machine drop-caches + in-harness --verify-hotset + warmer delivery). Churn is applied by
running the harness in WRITE mode (page_churn_write slices) on a writable copy of the DB — that
is DB mutation (setup), not measurement.

Outputs (results/churn/):
  churn_evolution.csv  workload,layout,checkpoint,strategy,first_query_us   (fig 07)
  churn_nsweep.csv     workload,layout,N,first_query_us                     (fig 12, final churned DB)
"""
import csv, shutil, statistics, subprocess, sys
from pathlib import Path
import run_experiment as R

# the base churn stream was renamed to seeded copies (_1.._10) when the 10-seed
# sweep was added; _1 is the original (seed 1), the one results/churn was built
# from. Prefer the unseeded name if it ever exists again, else fall back to _1.
_CHURN_UNSEEDED = R.ROOT / "workloads/workload_churn_write.txt"
CHURN_SRC = _CHURN_UNSEEDED if _CHURN_UNSEEDED.exists() else R.ROOT / "workloads/workload_churn_write_1.txt"
OPS_PER   = 5000
NSWEEP_N  = [1, 2, 3, 5, 8, 13, 21, 34, 46, 64, 92]   # for fig 12 (+ baseline=0)


class _Args:                      # mimic run_experiment argparse for the measurement helpers
    cpu = 2; warm_cpu_ms = 10; mem_limit = "none"
_HARNESS_ARGS = _Args()

# aging feeds main.tex (Hotspot Drift, results/aging_v2), so it reruns in the final batch under
# scripts/bench_lock.sh, whose mask is CPUs 8-15: core 2 would stop at run_experiment.cpu_flag.
# 10 is the core of the final batch's other runs (R1, R3). churn is not in the paper and keeps 2.
AGING_CPU = 10


class _AgingArgs(_Args):
    cpu = AGING_CPU
_AGING_ARGS = _AgingArgs()


def add_parser(sub):
    ap = sub.add_parser("churn", help="churn-checkpoint experiment (DB mutated between measurements)",
                        description="Static t=0 hotset re-measured across churn checkpoints.")
    ap.add_argument("--workload", default="A,B,C", help="workload key(s): comma-list of A,B,C,Z,YD,YE")
    ap.add_argument("--db", default="orig,vacuum,ta", help="db key(s): comma-list of orig,vacuum,ta")
    ap.add_argument("--checkpoints", type=int, default=10, help="churn checkpoints (x OPS_PER mutations each)")
    ap.add_argument("--reps", type=int, default=3, help="measurement reps per checkpoint (median)")
    ap.add_argument("--outdir", default=str(R.ROOT / "results/churn"))
    ap.add_argument("--dry-run", action="store_true", help="print the plan, run nothing")
    ap.set_defaults(func=cmd_churn)


def make_chunks(chunks_dir, n_ckpt, src=CHURN_SRC):
    """Slice a write stream into n_ckpt contiguous OPS_PER-op chunk files. Defaults
    to the shared CHURN_SRC (the `churn` experiment); the `aging` experiment passes
    a YCSB D/E workload's own file so its insert stream ages the DB in place."""
    chunks_dir.mkdir(parents=True, exist_ok=True)
    lines = [l for l in open(src).read().splitlines() if l.strip()]
    out = []
    for i in range(n_ckpt):
        seg = lines[i * OPS_PER:(i + 1) * OPS_PER]
        p = chunks_dir / f"churn_chunk_{i}.txt"
        p.write_text("\n".join(seg) + "\n")
        out.append(p)
    return out


def apply_churn(workdb, chunkfile, recdir, cpu=2):
    """Mutate workdb by running a churn slice through the harness in write mode."""
    cmd = [str(R.BH), "--db", str(workdb), "--workload", str(chunkfile),
           "--output", str(recdir / "churn_ops.csv"), "--record-dir", str(recdir),
           "--cold-advice", "none"] + R.cpu_flag(cpu)   # write mode (no --readonly/--require-read-first)
    subprocess.run(cmd, capture_output=True, text=True, timeout=900)


def _med_fq(fn, reps, label="rep"):
    """Run a measurement <reps> times; fn(rep, retry) -> metrics, None or cpu_guard.LOAD_VOID.
    A rep the load guard voided is retried on the spot, at most cpu_guard.MAX_LOAD_RETRIES times
    (churn and aging have no pass structure, unlike `run`, which retries in a later pass). A rep
    still void after that has no value, and one line says so. Returns (median first_query_us, None
    if no rep has a value; retries used over all reps; n_valid, the reps that entered the median)."""
    vals, retries = [], 0
    for rep in range(1, reps + 1):
        m, used = R.cpu_guard.retry_inline(lambda retry: fn(rep, retry))
        retries += used
        if m is R.cpu_guard.LOAD_VOID:
            print(f"churn.py: {label} rep{rep} is void for load after {R.cpu_guard.MAX_LOAD_RETRIES + 1} attempts", flush=True)
        elif m and m["first_query_us"] is not None:
            vals.append(m["first_query_us"])
    return (statistics.median(vals) if vals else None), retries, len(vals)


def cmd_churn(args):
    workloads = [x for x in args.workload.split(",") if x]
    layouts   = [x for x in args.db.split(",") if x]
    R._check_keys("workload", workloads, R.WORKLOADS)
    R._check_keys("db", layouts, R.DBS)
    n_ckpt, reps = args.checkpoints, args.reps
    out = Path(args.outdir)
    workdir = out / "work"

    if args.dry_run:
        print(f"churn: {workloads} x {layouts}, {n_ckpt} checkpoints x {OPS_PER} ops, "
              f"{reps} reps/ckpt; nsweep N={NSWEEP_N} on the final churned DB.")
        print(f"  -> {out/'churn_evolution.csv'} + {out/'churn_nsweep.csv'}")
        return 0

    R.require_bench_lock()
    R.cpu_guard.pin_runner({_HARNESS_ARGS.cpu})
    workdir.mkdir(parents=True, exist_ok=True)
    R.write_fingerprint(out, "start")
    chunks = make_chunks(workdir / "chunks", n_ckpt)
    evo_rows, nsweep_rows = [], []   # evo: (w,layout,ckpt,strategy,fq); nsweep: (w,layout,N,fq)
    for layout in layouts:
        db0 = R.resolve_pointer(R.DBS[layout])
        classify = R.load_classify(layout)
        for w in workloads:
            wl = R.WORKLOADS[w]
            workdb = workdir / f"churn_{w}_{layout}.db"
            shutil.copy2(db0, workdb)
            recdir = workdir / f"rec_{w}_{layout}"; recdir.mkdir(exist_ok=True)
            # static t=0 hotsets: 2e is workload-dependent; layers_92 is structural
            hot_2e = workdir / f"static_2e_{w}_{layout}.csv"
            R.build_hotset(R.select_pages(R.resolve_strategy("2e_K10"), w, layout, classify), classify, hot_2e)
            hot_l92 = workdir / f"static_l92_{w}_{layout}.csv"
            R.build_hotset(R.select_pages(R.resolve_strategy("layers_92"), w, layout, classify), classify, hot_l92)

            for ck in range(n_ckpt + 1):
                base, _, _ = _med_fq(lambda rep, retry: R.run_baseline(workdb, wl, recdir, _HARNESS_ARGS, verify_hotset=hot_2e, load_retry=retry, tag=f"churn/{w}/{layout}/ck{ck}/baseline/rep{rep}"), reps)
                s2e, _, _ = _med_fq(lambda rep, retry: R.run_one(workdb, wl, hot_2e,  "fadvise", recdir, _HARNESS_ARGS, load_retry=retry, tag=f"churn/{w}/{layout}/ck{ck}/2e_K10_static/rep{rep}"), reps)
                sl92, _, _ = _med_fq(lambda rep, retry: R.run_one(workdb, wl, hot_l92, "fadvise", recdir, _HARNESS_ARGS, load_retry=retry, tag=f"churn/{w}/{layout}/ck{ck}/layers_92_static/rep{rep}"), reps)
                for strat, v in [("baseline", base), ("2e_K10_static", s2e), ("layers_92_static", sl92)]:
                    if v is not None:
                        evo_rows.append((w, layout, ck, strat, f"{v:.2f}"))
                sys.stderr.write(f"[ckpt {ck}/{n_ckpt}] {w}/{layout}: base={base} 2e={s2e} l92={sl92}\n")
                if ck < n_ckpt:
                    apply_churn(workdb, chunks[ck], recdir)

            # fig 12: layers_N sweep on the FINAL churned DB (static t=0 layers hotsets)
            nbase, _, _ = _med_fq(lambda rep, retry: R.run_baseline(workdb, wl, recdir, _HARNESS_ARGS, verify_hotset=hot_l92, load_retry=retry, tag=f"churn-nsweep/{w}/{layout}/N0/rep{rep}"), reps)
            if nbase is not None:
                nsweep_rows.append((w, layout, 0, f"{nbase:.2f}"))
            for N in NSWEEP_N:
                hs = workdir / f"churn_layers_{w}_{layout}_{N}.csv"
                R.build_hotset(R.select_pages(R.resolve_strategy(f"layers_{N}"), w, layout, classify), classify, hs)
                v, _, _ = _med_fq(lambda rep, retry, hs=hs: R.run_one(workdb, wl, hs, "fadvise", recdir, _HARNESS_ARGS, load_retry=retry, tag=f"churn-nsweep/{w}/{layout}/N{N}/rep{rep}"), reps)
                if v is not None:
                    nsweep_rows.append((w, layout, N, f"{v:.2f}"))
                sys.stderr.write(f"[churn-nsweep] {w}/{layout} N={N}: {v}\n")

    out.mkdir(parents=True, exist_ok=True)
    with open(out / "churn_evolution.csv", "w", newline="") as f:
        wr = csv.writer(f); wr.writerow(["workload", "layout", "checkpoint", "strategy", "first_query_us"])
        wr.writerows(evo_rows)
    R.write_fingerprint(out, "end")
    with open(out / "churn_nsweep.csv", "w", newline="") as f:
        wr = csv.writer(f); wr.writerow(["workload", "layout", "N", "first_query_us"])
        wr.writerows(nsweep_rows)
    print(f"wrote {out/'churn_evolution.csv'} ({len(evo_rows)}) + {out/'churn_nsweep.csv'} ({len(nsweep_rows)})")
    return 0


# =============================================================================
# aging: YCSB D/E self-aging experiment.
#
# Unlike `churn` (a separate write stream ages the DB while a read workload is
# measured), a YCSB D/E workload IS both the aging stream and the query source:
# its insert stream grows the DB, and its read/scan ops define the hot set. The
# measured TTFQ trace is a read-only probe (read/scan lines only -- inserts
# stripped) so it passes the harness's --readonly/--require-read-first gates; the
# full trace (incl. inserts) is replayed in write mode to age a DB *copy* between
# checkpoints. Static t=0 hotsets (built once on the fresh copy) then degrade as
# the hot set rides the insert tail (D) or the DB grows (E).
# =============================================================================

def add_aging_parser(sub):
    ap = sub.add_parser("aging",
                        help="YCSB D/E self-aging experiment (write workload ages its own DB copy)",
                        description="Write-workload aging: the workload's insert stream grows a DB copy "
                                    "across checkpoints; a read-only probe re-measures static t=0 hotset TTFQ.")
    ap.add_argument("--workload", default="YD,YE", help="write workload key(s): comma-list of YD,YE")
    ap.add_argument("--db", default="orig", help="db key(s): comma-list of orig,vacuum,ta")
    ap.add_argument("--checkpoints", type=int, default=10, help="aging checkpoints (x OPS_PER ops each)")
    ap.add_argument("--reps", type=int, default=3, help="measurement reps per checkpoint (median)")
    ap.add_argument("--seed", type=int, default=1, help="workload seed: age with workload_<w>_<seed>.txt "
                    "(default 1 = master); loop 1..10 for the paper's cross-seed CI")
    ap.add_argument("--outdir", default=str(R.ROOT / "results/aging"))
    ap.add_argument("--dry-run", action="store_true", help="print the plan, run nothing")
    ap.set_defaults(func=cmd_aging)


def _probe_from_lines(lines, dest):
    """Build a --readonly-safe TTFQ probe from a slice of a write-containing workload:
    keep only read/scan ops (SELECTs), drop inserts; ensure op[0] is a read (prepend a
    read of the first scan's start key if the first kept op is a scan) so the probe
    passes --require-read-first. Returns op count.

    Used PER-CHECKPOINT: probe_k is derived from chunk k, so its first query reflects the
    hotspot AT checkpoint k. For read-latest (YD) that window follows the insert frontier
    (non-stationary -> a frozen t=0 hotset decays); for zipfian (YE) it is stationary
    (-> no decay). This is what makes the aging experiment able to observe decay at all;
    a single whole-trace probe cannot (its first query never moves)."""
    kept = [l for l in lines if l.strip() and l.split(None, 1)[0] in ("read", "scan")]
    out = []
    if kept and kept[0].split()[0] == "scan":
        out.append(f"read {kept[0].split()[1]}\n")   # force op[0] = read
    out += [l if l.endswith("\n") else l + "\n" for l in kept]
    Path(dest).write_text("".join(out))
    return len(out)


def _t0_paths(workdir, w, layout):
    """(2e_K10, layers_92): where the aging run keeps its two static t=0 hotsets, in warmer format."""
    return workdir / f"aging_2e_{w}_{layout}.csv", workdir / f"aging_l92_{w}_{layout}.csv"


def _build_t0_hotsets(workdb, w, layout, classify, probe, workdir):
    """Build the two static t=0 hotsets on a fresh (pre-aging) DB copy, in the
    aging workdir (never touching the canonical strategy dirs):
      - layers_92 : structural (classify only, no trace)
      - 2e_K10    : resident-interior (after warming with the probe) U top-K hot
                    leaves, via residency_checker + gen_hotleaves (patched to also
                    count scan starts, so YCSB E gets a non-empty history hotset).
    Returns (hot_2e_path, hot_l92_path) in warmer format."""
    R.frozen_hotsets.no_generation("aging t=0 hotsets")
    hot_2e, hot_l92 = _t0_paths(workdir, w, layout)
    R.build_hotset(R.select_pages(R.resolve_strategy("layers_92"), w, layout, classify),
                   classify, hot_l92)

    warm_rec = workdir / f"aging_warm_{w}_{layout}"; warm_rec.mkdir(exist_ok=True)
    _drop_caches("residency may be warm")
    subprocess.run(
        [str(R.BH), "--db", str(workdb), "--workload", str(probe),
         "--output", str(warm_rec / "warm_ops.csv"), "--record-dir", str(warm_rec),
         "--cold-advice", "none", "--mmap-size", str(Path(workdb).stat().st_size),
         "--readonly", "--require-read-first"] + R.cpu_flag(AGING_CPU),
        capture_output=True, text=True, timeout=600)
    base = workdir / f"aging_base_{w}_{layout}.csv"
    subprocess.run([str(R.RESIDENCY_CHECKER), str(workdb), str(base)],
                   capture_output=True, text=True, timeout=300)
    hot2e_raw = workdir / f"aging_hot2e_{w}_{layout}.csv"
    classify_path = R.resolve_pointer(R.CLASSIFY[layout])
    subprocess.run(
        [sys.executable, str(R.GEN_HOTLEAVES), str(workdb), str(classify_path),
         str(base), str(probe), "10", str(hot2e_raw)],
        capture_output=True, text=True, timeout=600, env=R.frozen_hotsets.child_env())
    R.build_hotset(R._resident_pages(hot2e_raw), classify, hot_2e)
    return hot_2e, hot_l92


def _drop_caches(consequence):
    try:
        subprocess.run([R.DROP_CACHES], check=True, timeout=120)
    except (subprocess.SubprocessError, OSError) as e:
        sys.stderr.write(f"  WARN aging t=0: drop-caches failed ({e}); {consequence}\n")


def _aging_setup(workdir, db0, w, layout, seed, n_ckpt):
    """The fresh DB copy, the seed's chunks and the per-checkpoint probes of one aging cell:
    (workdb, chunks, probes). tools/final_batch_hotsets.py runs the same step to build the
    final batch's frozen t=0 hotsets from probes[0]."""
    wl = R.ROOT / f"workloads/workload_{w.lower()}_{seed}.txt"
    if not wl.exists():
        sys.exit(f"aging: missing {wl} (--seed {seed})")
    workdb = workdir / f"aging_{w}_{layout}.db"
    shutil.copy2(db0, workdb)
    chunks = make_chunks(workdir / f"chunks_{w}_{layout}", n_ckpt, src=wl)
    # PER-CHECKPOINT probes: probe_ck reflects the hotspot AT checkpoint ck (chunk ck's
    # reads). The t=0 hotset is built from the INITIAL window (probe_0) and FROZEN. A
    # moving hotspot (YD read-latest) then decays the frozen hotset; a stationary one
    # (YE zipfian) does not -> decay iff the hotspot is non-stationary.
    probes = []
    for ck in range(n_ckpt + 1):
        src = chunks[min(ck, n_ckpt - 1)]
        p = workdir / f"probe_{w}_{layout}_ck{ck}.txt"
        _probe_from_lines(open(src).read().splitlines(), p)
        probes.append(p)
    return workdb, chunks, probes


def cmd_aging(args):
    workloads = [x for x in args.workload.split(",") if x]
    layouts   = [x for x in args.db.split(",") if x]
    R._check_keys("workload", workloads, R.WORKLOADS)
    R._check_keys("db", layouts, R.DBS)
    non_write = [w for w in workloads if w not in R.WRITE_WORKLOADS]
    if non_write:
        sys.exit(f"aging: {non_write} are read-only (no insert stream to age the DB); "
                 f"use `run`/`churn`. write workloads: {sorted(R.WRITE_WORKLOADS)}")
    n_ckpt, reps = args.checkpoints, args.reps
    out = Path(args.outdir); workdir = out / "work"

    if args.dry_run:
        print(f"aging: {workloads} x {layouts}, {n_ckpt} checkpoints x {OPS_PER} ops "
              f"(from each workload's own insert stream), {reps} reps/ckpt.")
        print("  strategies: baseline, 2e_K10_static, layers_92_static; TTFQ via read-only probe.")
        print(f"  -> {out/'aging_evolution.csv'}")
        if R.frozen_hotsets.active():
            for layout in layouts:
                for w in workloads:
                    for h in _t0_paths(workdir, w, layout):
                        print(f"  frozen t=0 hotset {h.name}: {R.frozen_hotsets.count(h)} pages")
        return 0

    R.require_bench_lock()
    R.cpu_guard.pin_runner({_AGING_ARGS.cpu})
    workdir.mkdir(parents=True, exist_ok=True)
    R.write_fingerprint(out, "start")
    evo_rows = []   # (workload, layout, checkpoint, strategy, first_query_us, load_retries over the reps, n_valid)
    for layout in layouts:
        db0 = R.resolve_pointer(R.DBS[layout])
        classify = R.load_classify(layout)
        for w in workloads:
            seed = getattr(args, "seed", 1) or 1
            workdb, chunks, probes = _aging_setup(workdir, db0, w, layout, seed, n_ckpt)
            recdir = workdir / f"rec_{w}_{layout}"; recdir.mkdir(exist_ok=True)
            if R.frozen_hotsets.active():    # the final batch: built before the batch from this seed's probe_0
                hot_2e, hot_l92 = _t0_paths(workdir, w, layout)
                R.frozen_hotsets.install(hot_2e)
                R.frozen_hotsets.install(hot_l92)
                # _build_t0_hotsets' drop-caches synced the fresh DB copy before ck0's first timed run;
                # without it that run's own sync writes the dirty 102 MiB copy just before its cold read
                _drop_caches("the DB copy may still be dirty at ck0")
            else:
                hot_2e, hot_l92 = _build_t0_hotsets(workdb, w, layout, classify, probes[0], workdir)
            sys.stderr.write(f"[aging] {w}/{layout}: {len(probes)} per-checkpoint probes, "
                             f"{len(chunks)} chunks x {OPS_PER} ops, t=0 hotset frozen from probe_0\n")

            for ck in range(n_ckpt + 1):
                pk = probes[ck]
                base, base_retries, base_n = _med_fq(lambda rep, retry, pk=pk: R.run_baseline(workdb, pk, recdir, _AGING_ARGS,
                                                      verify_hotset=hot_2e, load_retry=retry, tag=f"aging/{w}/{layout}/ck{ck}/baseline/rep{rep}"), reps, label=f"aging/{w}/{layout}/ck{ck}/baseline")
                s2e, s2e_retries, s2e_n = _med_fq(lambda rep, retry, pk=pk: R.run_one(workdb, pk, hot_2e,  "fadvise", recdir, _AGING_ARGS, load_retry=retry, tag=f"aging/{w}/{layout}/ck{ck}/2e_K10_static/rep{rep}"), reps, label=f"aging/{w}/{layout}/ck{ck}/2e_K10_static")
                sl92, sl92_retries, sl92_n = _med_fq(lambda rep, retry, pk=pk: R.run_one(workdb, pk, hot_l92, "fadvise", recdir, _AGING_ARGS, load_retry=retry, tag=f"aging/{w}/{layout}/ck{ck}/layers_92_static/rep{rep}"), reps, label=f"aging/{w}/{layout}/ck{ck}/layers_92_static")
                for strat, v, n, nv in [("baseline", base, base_retries, base_n), ("2e_K10_static", s2e, s2e_retries, s2e_n),
                                        ("layers_92_static", sl92, sl92_retries, sl92_n)]:
                    if v is not None:
                        evo_rows.append((w, layout, ck, strat, f"{v:.2f}", n, nv))
                sys.stderr.write(f"[aging ckpt {ck}/{n_ckpt}] {w}/{layout}: base={base} 2e={s2e} l92={sl92}\n")
                if ck < n_ckpt:
                    apply_churn(workdb, chunks[ck], recdir, cpu=AGING_CPU)

    out.mkdir(parents=True, exist_ok=True)
    R.write_fingerprint(out, "end")
    with open(out / "aging_evolution.csv", "w", newline="") as f:
        wr = csv.writer(f); wr.writerow(["workload", "layout", "checkpoint", "strategy", "first_query_us", "load_retries", "n_valid"])
        wr.writerows(evo_rows)
    print(f"wrote {out/'aging_evolution.csv'} ({len(evo_rows)} rows)")
    return 0


if __name__ == "__main__":
    sys.exit("run via: python3 run_experiment.py churn [options]")
