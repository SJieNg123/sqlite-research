"""Apply each mutation of the final batch's runner gates (the harness CPU check, the bench-lock
check and its CPU set, --regen-hotsets's harness CPU, run's CPU check before anything is written, the
native head-to-head output directory and its parent, EXPERIMENT_ROOT, learned hotsets, hotset record,
seeds and fold completeness), run the tests that cover them, restore. Every
mutation must make a test fail, and the tests must pass without one.
Run from the repo root: python3 -I tests/mutate_runner_gates.py [name-prefix ...]"""
import os
import subprocess
import sys

RUN = "run_experiment.py"
YCSB = "run_experiment_ycsb.py"
HELD = "scripts/bench_lock_held.py"
NH = "tools/native_headtohead.sh"
NM = "tools/native_headtohead_multi.sh"
FLOCK = '''    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True
'''
FDINFO = '''    try:
        with open(f"/proc/self/fdinfo/{fd}") as f:
            locks = [line.split() for line in f if line.startswith("lock:")]
    except OSError:
        return False
    return any(len(l) > 4 and l[2] == "FLOCK" and l[4] == "WRITE" for l in locks)
'''
REQUIRED = ('[[ -n "${NATIVE_H2H_OUT:-}" ]] || { echo "$0: set NATIVE_H2H_OUT to a directory that does not exist yet" >&2; exit 1; }\n'
            'OUT="$NATIVE_H2H_OUT"\n')


def native(tag, path, default, workload):
    return {
        f"{tag}: the default directory is back": (path, REQUIRED, f'OUT="${{NATIVE_H2H_OUT:-{default}}}"\n'),
        f"{tag}: an existing directory is reused": (path, 'mkdir -- "$OUT" 2>/dev/null ||', 'mkdir -p -- "$OUT" 2>/dev/null ||'),
        f"{tag}: the workload is not recorded": (path, f'echo {workload} > "$OUT/WORKLOAD"\n', ""),
        f"{tag}: a fold without summary rows passes": (path, "END { exit !found }", "END { exit 0 }"),
        f"{tag}: any row counts for every strategy": (path, "c && $c == s { found = 1 }", "NR > 1 { found = 1 }"),
        f"{tag}: only a run's first strategy is checked": (path, "for s in ${2//,/ }; do", "for s in ${2%%,*}; do"),
        f"{tag}: the baseline is not required": (path, 'need main "baseline,$OURS"', 'need main "$OURS"'),
        f"{tag}: the main run is not checked": (path, '  need main "baseline,$OURS"\n', ""),
        f"{tag}: the lp run is not checked": (path, '  need lp "$LP"\n', ""),
        f"{tag}: the learned run is not checked": (path, '  need learned "$LEARNED"\n', ""),
        f"{tag}: a repeated seed runs": (path, '[[ -z "$dup" ]] ||', "true ||"),
        f"{tag}: a seed with a leading zero runs": (path, "^[1-9][0-9]*$", "^[0-9]+$"),
        f"{tag}: a seed that is not a decimal runs": (path, "[[ $s =~ ^[1-9][0-9]*$ ]] ||", "true ||"),
        f"{tag}: SEEDS without a seed runs": (path, "[[ ${#seed_list[@]} -gt 0 ]] ||", "true ||"),
        f"{tag}: SEEDS loses its default": (path, 'SEEDS="${SEEDS:-1 2 3 4 5 6 7 8 9 10}"', 'SEEDS="${SEEDS:-}"'),
        f"{tag}: a missing parent is created": (path, '[[ -d "$(dirname -- "$OUT")" ]] ||', 'mkdir -p -- "$(dirname -- "$OUT")" ||'),
        f"{tag}: a foreign EXPERIMENT_ROOT runs": (path, 'if [[ -n "${EXPERIMENT_ROOT:-}" &&', 'if false && [[ -n "${EXPERIMENT_ROOT:-}" &&'),
        f"{tag}: EXPERIMENT_ROOT is compared unresolved":
            (path, '"$(realpath -e -- "$EXPERIMENT_ROOT" 2>/dev/null)"', '"$EXPERIMENT_ROOT"'),
        f"{tag}: training writes to strategies/access/runs": (path, '--runs-dir "$HS"', '--runs-dir "$AR"'),
        f"{tag}: an existing learned hotset is reused":
            (path, "  TRAIN=$(python3", '  [[ -f "$AR/learned_markov_${W:-YC}_orig_N14_test${N}.csv" ]] && continue\n  TRAIN=$(python3'),
        f"{tag}: Run-C reads the learned hotsets from strategies/access/runs": (path, '--learned-dir "$HS" ', ""),
        f"{tag}: no hotset sha256 is recorded": (path, 'sha256sum -- "${USED[@]}" > "$OUT/hotsets.sha256" ||', "true ||"),
        f"{tag}: the learned hotsets are not recorded":
            (path, 'for N in $SEEDS; do\n  USED+=(', 'for N in $SEEDS; do\n  : || USED+=('),
        f"{tag}: __pycache__ is written into the repo": (path, "export PYTHONDONTWRITEBYTECODE=1", "true"),
    }


def regen(tag, path):
    return {
        f"{tag}: run checks the CPU only at the harness call": (path, "        cpu_flag(args.cpu)\n", ""),
        f"{tag}: regen's harness has no --cpu":
            (path, "str(Path(db).stat().st_size)] + harness_cpu,", "str(Path(db).stat().st_size)],"),
        f"{tag}: regen checks the CPU only at the harness call":
            (path, [("    harness_cpu = cpu_flag(args.cpu)\n", ""),
                    ("str(Path(db).stat().st_size)] + harness_cpu,", "str(Path(db).stat().st_size)] + cpu_flag(args.cpu),")], None),
    }


MUT = {
    "cpu_flag checks the process's start mask":
        (RUN, "    allowed = bench_lock.lock_cpus()\n", "    allowed = START_CPUS\n"),
    "cpu_flag reads the runner's current affinity":
        (RUN, "    allowed = bench_lock.lock_cpus()\n", "    allowed = frozenset(os.sched_getaffinity(0))\n"),
    "cpu_flag checks no mask":
        (RUN, "if cpu >= 0 and cpu not in allowed:", "if False:"),
    "the start mask is the whole machine":
        (RUN, "START_CPUS  = frozenset(os.sched_getaffinity(0))", "START_CPUS  = frozenset(range(os.cpu_count()))"),
    "the lock check skips the start mask": (HELD, "    if not start <= allowed:\n", "    if False:\n"),
    "the runner's lock check reads the current mask": (RUN, "bench_lock.refusal(START_CPUS)", "bench_lock.refusal()"),
    "the lock's CPU set is the whole machine":
        (HELD, 'return frozenset(cpu_list(re.search(r"^CPUS=(\\S+)$", Path(lock_sh).read_text(), re.M)[1]))',
         "return frozenset(range(os.cpu_count()))"),
    "--learned-dir is ignored": (YCSB, "        LEARNED_RUNS = Path(args.learned_dir)\n", "        pass\n"),
    **regen("run", RUN),
    **regen("ycsb", YCSB),
    "the lock check takes the lock":
        (HELD, [("import os\n", "import fcntl\nimport os\n"), (FDINFO, FLOCK)], None),
    "a shared flock counts": (HELD, 'and l[4] == "WRITE" ', ""),
    "a POSIX lock counts": (HELD, 'and l[2] == "FLOCK" ', ""),
    "fd 9 need not be the lock file":
        (HELD, "    if (mine.st_dev, mine.st_ino) != (lock.st_dev, lock.st_ino):\n        return False\n", ""),
    **native("yc", NH, "results/native_headtohead", "YC"),
    **native("multi", NM, "results/native_headtohead_${W}", '"$W"'),
}
SUITES = [["-m", "unittest", "tests.test_runner_harness_cpu", "tests.test_aging_cpu_mask", "tests.test_bench_lock_held",
           "tests.test_runner_lock_gate", "tests.test_native_headtohead", "tests.test_ycsb_learned_dir"]]


def tests():
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    for args in SUITES:
        r = subprocess.run([sys.executable] + args, capture_output=True, text=True, env=env)
        if r.returncode:
            return r
    return r


def main():
    only = sys.argv[1:]
    if tests().returncode != 0:
        sys.exit("the tests fail without any mutation, so a failure under a mutation would prove nothing")
    missed = ran = 0
    for name, (path, old, new) in MUT.items():
        if only and not name.startswith(tuple(only)):
            continue
        orig = open(path).read()
        mutated = orig
        for o, n in (old if isinstance(old, list) else [(old, new)]):
            assert mutated.count(o) == 1, (name, o, mutated.count(o))
            mutated = mutated.replace(o, n)
        try:
            open(path, "w").write(mutated)
            r = tests()
        finally:
            open(path, "w").write(orig)
        tail = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else ""
        ran += 1
        missed += r.returncode == 0
        print(f"{'MISSED' if r.returncode == 0 else 'caught'}  {name}: {tail}")
    print(f"{ran - missed} caught, {missed} missed")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
