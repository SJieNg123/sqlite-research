#!/usr/bin/env python3
"""The workstation final batch as data: every invocation and every cell it produces.

scripts/final_batch.py runs this plan; tests/test_final_batch_coverage.py checks it against the
paper's generators in both directions. Nothing here measures anything.

  Cell        one (runner, family, workload, db, strategy, arm, setting, seed) with its kept
              reps and its runs (reps plus warmups: the harness launches the cell costs)
  Invocation  one runner command of one block: argv, CPU, output directory, its cells
  Scope       what the batch includes; PI is the scope the PI fixed on 2026-12-21 and 2026-12-22,
              V7 is the unified_v7 launcher's scope (tests rebuild unified_v7's row counts from it)

Scope.unread_arms (PI decision 5 of 2026-12-22) keeps the arms no generator reads, where one flag
of an existing invocation removes them: the pread arm of family D, of family K and of the RAM
pressure runs (--pread-reps 0, which still launches the arm's warmup), and the lp arms on C_hit in
family B. config/final_batch_unread.tsv lists the unread cells that stay, each with its reason.

A block is a seed: block s holds the seed-s part of every seeded runner (notes/final-batch-design.md).
Block 1 also holds the seed-1-only invocations (grace check, RAM pressure). The readahead check runs
once before block 1 and once after block 10, outside any block.

In argv, "{out}" stands for the invocation's output directory, which the entry script places
under the block's attempt directory. Paths are relative to the repository root.

  python3 tools/final_batch_plan.py summary     runs and estimated hours per runner
  python3 tools/final_batch_plan.py invocations one line per invocation
  python3 tools/final_batch_plan.py cells       one TSV row per cell
  python3 tools/final_batch_plan.py lg1         LG1 calibration run C4 at this scope
"""
import hashlib
import json
import random
import sys
from collections import namedtuple
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

Cell = namedtuple("Cell", "runner family workload db strategy arm setting seed reps runs")
Invocation = namedtuple("Invocation", "id runner block argv env cpu outdir cells dry_argv")
Scope = namedtuple("Scope", "vacuum async_bulk k40_k92 r1_full unread_arms")

PI = Scope(vacuum=False, async_bulk=False, k40_k92=True, r1_full=False, unread_arms=False)
V7 = Scope(vacuum=True, async_bulk=True, k40_k92=False, r1_full=True, unread_arms=True)

SEEDS = tuple(range(1, 11))
CPU = 10
# Registered before the batch: block s runs its invocations in the order
# random.Random(f"{ORDER_SEED}:{s}").shuffle gives (block_order).
ORDER_SEED = 20261221
# The build the batch is pinned to. The entry script records their sha256 at the start and checks
# them at the start and end of every block.
HARNESS_BINARIES = (
    "pipeline/engine/benchmark_harness/benchmark_harness",
    "pipeline/engine/prefetch_warmer/src/warmer",
)

# The runners' databases by their --db key (run_experiment.DBS). test.db is tracked (Git LFS); the
# others are gitignored, so only a comparison of the files themselves sees one change.
_RUNS = "pipeline/preparation/layout_rewriter/runs"
DATABASES = {"orig": f"{_RUNS}/test.db", "vacuum": f"{_RUNS}/test_vacuum.db", "ta": f"{_RUNS}/test_typeaware.db",
             "1gb": f"{_RUNS}/test_db_1gb.db"}

# tools/unified_v7_matrix.sh, as data.
WL_A = ("A", "B", "C", "C_hit")
STRATS_A = ("layers_5", "layers_92", "2d", "2e_K10", "2e_K500", "2f_top14", "2f_top28", "2f_top100",
            "2f_top500", "2f_slru", "leaf_freq_K10", "leaf_rand_K10", "learned_markov_14", "learned_markov_28")
STRATS_LP = ("lp_sorted", "lp_shuf")
WL_C = ("A", "B", "C")
STRATS_C = STRATS_A[:12]
REPS = {"pread": 5, "async": 10, "async_win": 10, "async_bulk": 5, "populate": 10, "baseline": 10}
# R_ws cells no other invocation produces (PI decision 2 of 2026-12-21).
WL_K = ("C", "C_hit")
STRATS_K = ("2e_K40", "2e_K92")

YCSB_WORKLOADS = ("YC", "YCu", "YCh01")
YCSB_OURS = ("2d", "2e_K10", "2e_K500", "2f_slru", "2f_top14", "2f_top28", "layers_5", "layers_92")
YCSB_LEARNED = ("learned_markov_14", "learned_markov_28")
YCSB_REPS = 10

GRACE_SLEEPS_MS = (0, 5, 20)
RAM_CAPS = ("none", "16M", "12M", "8M", "6M")
RAM_STRATS = ("layers_5", "2d", "2e_K10", "layers_92", "2e_K500", "2f_slru")
AGING_WORKLOADS = ("YD", "YE")
AGING_STRATS = ("baseline", "2e_K10_static", "layers_92_static")
AGING_CHECKPOINTS = 10
AGING_REPS = 10

# Past seconds per run (notes/final-batch-design.md, Duration) and the guard's cost per run.
GUARD_S = 0.3
PER_RUN_S = {"A": 0.42, "K": 0.42, "B": 0.44, "C": 0.43, "D": 0.37, "E": 0.44, "grace": 0.28, "ram": 0.42,
             "aging": 0.25, "ycsb": 0.73, "R1a": 1.0, "readahead": 1.0,
             "R5": 0.42}    # tools/r5_batch_plan.py: family A's figure; no kread run has been timed
R3_PER_RUN_S = {"a": 0.7, "u_w200": 0.9, "b14": 1.9, "b100": 2.1}


def _run_cells(family, seed, workloads, dbs, strategies, arms, baseline, setting="", runner="run_experiment"):
    """Cells of one `run_experiment.py run` call. arms: {arm: kept reps}. pread and async always
    launch their warmup, even at 0 kept reps (run_experiment.cmd_run)."""
    arms = {a: k for a, k in {"pread": 0, "async": 0, **arms}.items() if k > 0 or a in ("pread", "async")}
    cells = []
    for w in workloads:
        for db in dbs:
            if baseline:
                cells.append(Cell(runner, family, w, db, "baseline", "baseline", setting, seed, baseline, baseline + 1))
            for s in strategies:
                cells += [Cell(runner, family, w, db, s, a, setting, seed, k, k + 1) for a, k in arms.items()]
    return tuple(cells)


def _run_argv(script, seed, workloads, dbs, strategies, arms, baseline, extra=()):
    argv = ["python3", script, "run", "--seed", str(seed), "--outdir", "{out}", "--cpu", str(CPU),
            "--db", ",".join(dbs), "--workload", ",".join(workloads), "--strategy", ",".join(strategies),
            "--pread-reps", str(arms.get("pread", 0)), "--async-reps", str(arms.get("async", 0))]
    if script == "run_experiment.py":
        for a in ("async_win", "async_bulk", "populate"):
            if arms.get(a):
                argv += [f"--{a.replace('_', '-')}-reps", str(arms[a])]
    argv += ["--baseline-reps", str(baseline)] if baseline else ["--no-baseline"]
    return argv + list(extra)


def _run(id_, family, seed, outdir, workloads, dbs, strategies, arms, baseline, setting="", extra=()):
    argv = _run_argv("run_experiment.py", seed, workloads, dbs, strategies, arms, baseline, extra)
    return Invocation(id_, "run_experiment", seed, tuple(argv), (), CPU, outdir,
                      _run_cells(family, seed, workloads, dbs, strategies, arms, baseline, setting),
                      tuple(argv + ["--dry-run"]))


def _unified(seed, scope):
    arms = {a: REPS[a] for a in ("pread", "async", "async_win")}
    bulk = dict(arms, async_bulk=REPS["async_bulk"]) if scope.async_bulk else arms
    no_pread = (lambda a: a) if scope.unread_arms else (lambda a: dict(a, pread=0))
    d = "--discard-records"
    out = [
        _run(f"s{seed:02d}/A", "A", seed, "unified/main", WL_A, ("orig",), STRATS_A, bulk, REPS["baseline"], extra=(d,)),
        _run(f"s{seed:02d}/B", "B", seed, "unified/lp", WL_A if scope.unread_arms else WL_C, ("orig",), STRATS_LP,
             {"pread": REPS["pread"]}, 0, extra=(d,)),
        _run(f"s{seed:02d}/C", "C", seed, "unified/layout", WL_C, (("vacuum",) if scope.vacuum else ()) + ("ta", "1gb"),
             STRATS_C, arms, REPS["baseline"], extra=(d,)),
        _run(f"s{seed:02d}/D", "D", seed, "unified/top15", ("C_hit",), ("orig",), ("2f_top15",), no_pread(bulk), 0, extra=(d,)),
        _run(f"s{seed:02d}/E", "E", seed, "unified/whole", WL_A, ("orig",), ("whole_file",),
             {"async_win": REPS["async_win"], "populate": REPS["populate"]}, 0, extra=(d,)),
    ]
    if scope.k40_k92:
        out.append(_run(f"s{seed:02d}/K", "K", seed, "unified/k4092", WL_K, ("orig",), STRATS_K, no_pread(arms), 0, extra=(d,)))
    return out


def _seed1_only(scope):
    out = []
    for ms in GRACE_SLEEPS_MS:
        out.append(_run(f"s01/grace{ms}", "grace", 1, f"grace/sleep{ms}ms", ("A", "B"), ("orig",), ("2f_slru",),
                        {"async": 10, "async_win": 10}, 0, setting=f"sleep{ms}ms",
                        extra=("--deliver-sleep-ms", str(ms), "--discard-records")))
    for cap in RAM_CAPS:
        tag = "unlimited" if cap == "none" else cap
        out.append(_run(f"s01/ram_{tag}", "ram", 1, f"ram/cap_{tag}", ("A", "B"), ("orig",), RAM_STRATS,
                        {"pread": 2 if scope.unread_arms else 0, "async": 5}, 3, setting=f"cap_{tag}", extra=("--mem-limit", cap)))
    return out


def _aging(seed):
    cells = tuple(Cell("aging", "aging", w, "orig", s, f"ckpt{k:02d}", "", seed, AGING_REPS, AGING_REPS)
                  for w in AGING_WORKLOADS for k in range(AGING_CHECKPOINTS + 1) for s in AGING_STRATS)
    argv = ("python3", "run_experiment.py", "aging", "--workload", ",".join(AGING_WORKLOADS), "--db", "orig",
            "--checkpoints", str(AGING_CHECKPOINTS), "--reps", str(AGING_REPS), "--seed", str(seed), "--outdir", "{out}")
    return Invocation(f"s{seed:02d}/aging", "aging", seed, argv, (), CPU, "aging", cells, argv + ("--dry-run",))


def r3_config(root=ROOT):
    return json.loads((Path(root) / "config/r3_dispatch.json").read_text())


def _r3(seed, cfg):
    """R3's registered grid for one seed (config/r3_dispatch.json; scripts/run_r3.py expands the
    lead arms the same way)."""
    arms = []
    for a in cfg["arms"]:
        lead = a.get("bg_lead_us", 0)
        arms += [a["name"] + (f" L={L}us" if isinstance(lead, str) else "") for L in (cfg[lead] if isinstance(lead, str) else [lead])]
    reps, runs = cfg["reps"], cfg["reps"] + cfg["warmup_reps"]
    cells = tuple(Cell("run_r3", "R3", w, "orig", a, c, st, seed, reps, runs)
                  for w in cfg["workloads"] for st in cfg["settings"] for c in cfg["cpu_configs"] for a in arms)
    argv = ("python3", "scripts/run_r3.py", "run", "--seeds", str(seed), "--outdir", "{out}")
    return Invocation(f"s{seed:02d}/r3", "run_r3", seed, argv, (), cfg["cpu"], "r3", cells,
                      ("python3", "scripts/run_r3.py", "plan", "--seeds", str(seed)))


def r3_inputs(seed, cfg):
    """The files run_r3 reads for one seed: the frozen page lists and the workloads."""
    return [cfg["plan_source"].format(w=w, seed=seed, stem=stem) for w in cfg["workloads"] for stem in cfg["plans"].values()] \
        + [cfg["workload"].format(w=w.lower(), seed=seed) for w in cfg["workloads"]] + [cfg["db"]]


def _ycsb(seed):
    """The native head-to-head protocol (tools/native_headtohead*.sh): per workload and fold, Run-A
    ours with the baseline, Run-B the lp arms pread-only, Run-C the learned arms. Runs A and B read
    the master hotsets against the fold's trace; Run-C is --seed. Each script is run one fold at a
    time (SEEDS) into NATIVE_H2H_OUT, a new directory per invocation, one per workload. The scripts
    themselves use the inherited bench lock and pin the harness to CPU 10."""
    out = []
    for w in YCSB_WORKLOADS:
        both = {"pread": YCSB_REPS, "async": YCSB_REPS}
        cells = (_run_cells("ycsb", seed, (w,), ("orig",), YCSB_OURS, both, YCSB_REPS, runner="ycsb")
                 + _run_cells("ycsb", seed, (w,), ("orig",), STRATS_LP, {"pread": YCSB_REPS}, 0, runner="ycsb")
                 + _run_cells("ycsb", seed, (w,), ("orig",), YCSB_LEARNED, both, 0, runner="ycsb"))
        argv = ("tools/native_headtohead.sh",) if w == "YC" else ("tools/native_headtohead_multi.sh", w)
        env = (("SEEDS", str(seed)), ("NATIVE_H2H_OUT", "{out}"))
        out.append(Invocation(f"s{seed:02d}/ycsb_{w}", "ycsb", seed, argv, env, CPU, f"ycsb/{w}", cells, None))
    return out


def _r1(seed, scope):
    """prereg/R1a.md group B (SQLite default cache) at N = 1000, the only R1 runs the paper's macros
    read. The full registration (R1a group C and the N sweep, R1b) is scope.r1_full."""
    cells = tuple(Cell("run_r1", "R1a", w, "orig", "N1000", "B", "sqlite_default", seed, 5, 5) for w in ("A", "B", "C"))
    env = [("R1_SEEDS", str(seed)), ("R1_OUT", "{out}")]
    if not scope.r1_full:
        env.append(("R1_ONLY", r"^R1a/B-[ABC]-s[0-9]+-N1000-r[0-9]+$"))
    dry = (("R1_DRY_RUN", "1"),)
    return Invocation(f"s{seed:02d}/r1", "run_r1", seed, ("scripts/run_r1.sh",), tuple(env), CPU, "r1", cells, dry)


def _readahead(when):
    cell = Cell("check_readahead", "readahead", "", "orig", "", "", when, 0, 1, 1)
    argv = ("python3", "scripts/check_readahead.py", "pipeline/preparation/layout_rewriter/runs/test.db", "--out", "{out}")
    return Invocation(f"readahead/{when}", "check_readahead", when, argv, (), CPU, f"readahead/{when}.jsonl", (cell,), None)


def build(scope=PI, root=ROOT):
    """Every invocation of the batch: readahead start, blocks 1..10 (each in plan order; block_order
    gives the run order), readahead end."""
    cfg = r3_config(root)
    out = [_readahead("start")]
    for s in SEEDS:
        out += _unified(s, scope)
        if s == 1:
            out += _seed1_only(scope)
        out += [_aging(s), _r3(s, cfg)] + _ycsb(s) + [_r1(s, scope)]
    return out + [_readahead("end")]


def databases(plan):
    """The database files the plan's runs read, from their cells."""
    return sorted({DATABASES[c.db] for i in plan for c in i.cells})


def block(plan, seed):
    return [i for i in plan if i.block == seed]


def block_order(plan, seed):
    """Block s's invocations in the order they run."""
    inv = sorted(block(plan, seed), key=lambda i: i.id)
    random.Random(f"{ORDER_SEED}:{seed}").shuffle(inv)
    return inv


def plan_hash(plan):
    return hashlib.sha256(json.dumps([i._asdict() for i in plan], sort_keys=True).encode()).hexdigest()


def per_run_s(cell):
    return (R3_PER_RUN_S[cell.arm] if cell.runner == "run_r3" else PER_RUN_S[cell.family]) + GUARD_S


def durations(plan):
    """[(label, runs, hours)] per runner family, then the total. An estimate: runs x (past
    seconds per run + the guard), the method of notes/final-batch-design.md."""
    rows = {}
    for i in plan:
        for c in i.cells:
            label = {"run_experiment": f"family {c.family}" if len(c.family) == 1 else c.family}.get(c.runner, c.runner)
            runs, sec = rows.get(label, (0, 0.0))
            rows[label] = (runs + c.runs, sec + c.runs * per_run_s(c))
    out = [(k, r, s / 3600) for k, (r, s) in rows.items()]
    return out + [("total", sum(r for _, r, _ in out), sum(h for _, _, h in out))]


def lg1_c4(plan):
    """LG1 calibration run C4 at this plan's scope: family A (with K) seeds 1-2, family C seed 1,
    families B and D seeds 1-2, family E seeds 1-10, the grace check and the RAM pressure runs."""
    seeds = {"A": (1, 2), "K": (1, 2), "B": (1, 2), "C": (1,), "D": (1, 2), "E": SEEDS, "grace": (1,), "ram": (1,)}
    cells = [c for i in plan if i.runner == "run_experiment" for c in i.cells if c.seed in seeds[c.family]]
    runs = sum(c.runs for c in cells)
    return runs, sum(c.runs * per_run_s(c) for c in cells) / 3600


def main(argv):
    plan = build()
    if argv == ["summary"]:
        for label, runs, hours in durations(plan):
            print(f"{label:16} {runs:7d} runs  {hours:5.1f} h")
    elif argv == ["invocations"]:
        for i in plan:
            env = " ".join(f"{k}={v}" for k, v in i.env)
            print(f"{i.id}\t{i.block}\t{sum(c.runs for c in i.cells)}\t{i.outdir}\t{(env + ' ') if env else ''}{' '.join(i.argv)}")
    elif argv == ["cells"]:
        print("\t".join(("invocation",) + Cell._fields))
        for i in plan:
            for c in i.cells:
                print("\t".join(map(str, (i.id,) + c)))
    elif argv == ["lg1"]:
        runs, hours = lg1_c4(plan)
        print(f"C4: {runs} runs, {hours:.2f} h")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
