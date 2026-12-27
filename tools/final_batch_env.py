"""The environment variables the final batch's code reads, and what the entry script does about each.

scripts/final_batch.py hands every runner the caller's environment, as it did at 6eb7022, so the
harness starts in the environment it always had. A variable of the caller that changes what a
runner runs would therefore change the batch without a trace: `run` refuses to start while one is
set (refused), before it waits for the lock.

  STARTED      the files `run` starts or loads, directly or through a runner
  NOT_STARTED  code files a started file names that the batch does not run, each with the reason
  VARS         every variable a started file reads: its class and why
    REFUSE     changes what runs; `run` refuses to start while the caller has it set
    ENTRY      the entry script takes the caller's value out and sets its own where a runner needs one
    PLAN       the plan sets it (Invocation.env) for every runner that reads it
    PINNED     the batch records what the value selects and voids a block in which that changes
    NEUTRAL    does not change which code, inputs or runs the batch has

census() greps the started files for the variables they read: os.environ and os.getenv in Python,
getenv in C, and in a shell script every variable that is read on a line no earlier line assigned
it on. tests/test_final_batch_env.py fails when the census finds a variable VARS lacks, when a
started file names a code file neither tuple lists, and when a PLAN variable is not set for a
runner that reads it. The grep cannot see /usr/local/sbin/drop-caches, which is outside the
repository, nor what Python, bash, the loader and git read themselves: RUNTIME lists those by
hand, and RUNTIME_PREFIX refuses the rest of each family, so a variable of a later Python or git
is refused until someone classes it.

git. The runners call git too (run_r3.py and run_r1.sh ask for HEAD and for changed tracked files),
so a caller's GIT_DIR or GIT_CONFIG_* is refused. The entry script's own git calls do not rely on
that: each runs with GIT (no cache answers for the files, and a moved ctime makes git read none)
and git_env().
"""
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

STARTED = (
    "scripts/final_batch.py", "tools/final_batch_plan.py", "tools/final_batch_hotsets.py", "tools/final_batch_env.py",
    "scripts/frozen_hotsets.py", "scripts/bench_lock.sh", "scripts/bench_lock_held.py", "scripts/cpu_guard.py",
    "run_experiment.py", "churn.py", "env.sh", "run_experiment_ycsb.py",
    "tools/native_headtohead.sh", "tools/native_headtohead_multi.sh",
    "scripts/run_r3.py", "scripts/run_r1.sh", "scripts/check_readahead.py",
    "strategies/access/runs/gen_hotleaves.py", "strategies/learned/train_markov.py", "strategies/learned/gen_pageseq.py",
    "pipeline/engine/benchmark_harness/benchmark_harness.c", "pipeline/engine/benchmark_harness/sqlite3.c",
    "pipeline/engine/prefetch_warmer/src/warmer.c",
)
NOT_STARTED = {
    "audit/heldout-hotset-list.py": "tools/final_batch_hotsets.py generate, not the entry script's check",
    "model/heldout.py": "as audit/heldout-hotset-list.py",
    "cadence.py": "run_experiment.py's cadence subcommand, which the plan does not run",
    "cadence_ycsb.py": "as cadence.py, for the head-to-head runner",
    "churn_ycsb.py": "run_experiment_ycsb.py's aging subcommand, which the plan does not run",
    "scripts/r1_paper_macros.py": "a generator, named in the entry script's text",
    "tools/gen_provenance.py": "finalize --write-manifest, after the batch",
    "tools/build_typeaware_db.py": "builds test_typeaware.db before the batch; named in the refusal of a database that is not the recorded one",
    "tools/repoint_manifest.py": "after finalize, named in the entry script's text",
    "tools/unified_v7_matrix.sh": "the launcher the plan replaces, named in a comment",
    "tools/baselines_v2.sh": "named in a comment",
    "tools/archive/run_unified_v5.sh": "named in a comment",
    "workloads/gen_workload.py": "named in a comment",
    "strategies/access/runs/test_gen_hotleaves_tiebreak.py": "a test, named in a comment",
    "tests/test_final_batch_coverage.py": "a test, named in a docstring",
    "tests/test_final_batch_env.py": "the test of this table",
}

REFUSE, ENTRY, PLAN, PINNED, NEUTRAL = "refuse", "entry", "plan", "pinned", "neutral"
VARS = {
    "EXPERIMENT_HARNESS": (REFUSE, "run_experiment.py and run_experiment_ycsb.py would run this harness, not the one batch.json pins"),
    "PREAD_REPS": (REFUSE, "the head-to-head scripts' pread repetitions"),
    "ASYNC_REPS": (REFUSE, "the head-to-head scripts' async repetitions"),
    "R1_DRY_RUN": (REFUSE, "run_r1.sh would print its plan and run nothing"),
    "R1_SCRATCH": (NEUTRAL, "run_r1.sh's competitor files, which only R1b's runs name; the plan's R1_ONLY selects R1a"),
    "RA_KB": (NEUTRAL, "env.sh's read_ahead_kb; run_experiment.py and run_experiment_ycsb.py, its only callers, overwrite it with --ra-kb"),
    "WARM_MODE": (REFUSE, "the warmer's mode"),
    "WARM_METHOD": (REFUSE, "the warmer's method, where a delivery script does not set it"),
    "WARM_DELIVERY": (REFUSE, "the warmer's delivery, where a delivery script does not set it"),
    "WARM_CHUNK_PAGES": (REFUSE, "the warmer's chunk size, where a delivery script does not set it"),
    "WARM_FADV_SEQ": (REFUSE, "the warmer's sequential advice"),
    "SQLITE_TMPDIR": (REFUSE, "where the harness's SQLite puts temporary files"),
    "SQLITE_FORCE_PROXY_LOCKING": (NEUTRAL, "read by SQLite's proxy locking, compiled only with SQLITE_ENABLE_LOCKING_STYLE (macOS); 0 here"),
    "EXPERIMENT_ROOT": (ENTRY, "runner_env drops it: every runner reads this checkout"),
    "FROZEN_HOTSETS": (ENTRY, "scripts/frozen_hotsets.py takes the caller's out when the entry script loads; runner_env sets the invocation's"),
    "FROZEN_HOTSETS_OUT": (ENTRY, "as FROZEN_HOTSETS"),
    "LOAD_GUARD_STATUS": (ENTRY, "runner_env takes the caller's out; launch sets the batch's log.tsv, where the guard's gate writes a line while it waits"),
    "R1_SEEDS": (PLAN, "run_r1.sh's seeds"),
    "R1_OUT": (PLAN, "run_r1.sh's output directory"),
    "R1_ONLY": (PLAN, "run_r1.sh's run filter"),
    "SEEDS": (PLAN, "the head-to-head scripts' folds"),
    "NATIVE_H2H_OUT": (PLAN, "the head-to-head scripts' output directory"),
    "PATH": (PINNED, "picks the runners' python3, bash and sh; batch.json records each one's file, sha256 and version, and every block compares them"),
    "BENCH_LOCK_FILE": (NEUTRAL, "names the lock file; batch.json records it"),
    "BENCH_LOCK_WAIT": (NEUTRAL, "how long to wait for the lock"),
    "WAIT": (NEUTRAL, "bench_lock.sh's own variable: it sets WAIT from BENCH_LOCK_WAIT before it reads it"),
    "XDG_RUNTIME_DIR": (NEUTRAL, "the lock file's default directory"),
    "FINAL_BATCH_LOCKED": (NEUTRAL, "the entry script's mark that it went through bench_lock.sh; set without the lock, `run` stops"),
    "HOME": (NEUTRAL, "the default of R1_SCRATCH, which only R1b's runs name; the plan has none"),
    "TMPDIR": (NEUTRAL, "where mktemp, Python and SQLite put temporary files; set in ordinary shells"),
    "TMP": (NEUTRAL, "read by SQLite's Windows code, not built here"),
    "TEMP": (NEUTRAL, "as TMP"),
    "USERPROFILE": (NEUTRAL, "as TMP"),
}
# What the interpreters, the loader and git read themselves. No started file names these.
RUNTIME = {
    "PYTHONPATH": (REFUSE, "its directories come before the standard library on every Python runner's path; a sitecustomize.py there runs in each"),
    "PYTHONHOME": (REFUSE, "every Python runner would load another standard library"),
    "PYTHONSAFEPATH": (REFUSE, "takes the script's directory off the path the runners import their neighbours from"),
    "PYTHONNOUSERSITE": (REFUSE, "whether the packages under ~/.local load"),
    "PYTHONUSERBASE": (REFUSE, "which user packages load"),
    "PYTHONINSPECT": (REFUSE, "every Python runner would wait at a prompt after its script"),
    "PYTHONHASHSEED": (REFUSE, "fixes the order of every set of strings, which each process draws at random otherwise, as in every earlier batch"),
    "PYTHONOPTIMIZE": (REFUSE, "removes assert statements and, at 2, the docstrings the runners print"),
    "PYTHONWARNINGS": (REFUSE, "`error` turns a warning into a failed run"),
    "PYTHONSTARTUP": (NEUTRAL, "read only by an interpreter started without a script; the batch starts none"),
    "PYTHONDONTWRITEBYTECODE": (NEUTRAL, "whether __pycache__ is written, not which code runs; the tests set it"),
    "PYTHON_BASIC_REPL": (NEUTRAL, "the interactive prompt's line editor"),
    "PYTHON_HISTORY": (NEUTRAL, "the interactive prompt's history file"),
    "LD_PRELOAD": (REFUSE, "a library loaded into the harness, the warmer and every other process"),
    "LD_LIBRARY_PATH": (REFUSE, "where the harness, the warmer and the interpreters find libc and their other libraries"),
    "LD_AUDIT": (REFUSE, "a library the loader calls in every process"),
    "GLIBC_TUNABLES": (REFUSE, "the loader sets glibc's malloc and memcpy tunables from it in every process, the harness included (ld.so --list-tunables)"),
    "BASH_ENV": (REFUSE, "a file bash runs before each of the batch's bash scripts"),
    "SHELLOPTS": (REFUSE, "options bash turns on in every script: xtrace, errexit, posix"),
    "BASHOPTS": (REFUSE, "as SHELLOPTS, for shopt"),
    "BASH_COMPAT": (REFUSE, "bash runs every script of the batch as an older bash would, where the two differ"),
    "POSIXLY_CORRECT": (REFUSE, "bash and the GNU tools the scripts call follow POSIX where they differ"),
    "CDPATH": (REFUSE, "a `cd` to a relative directory in a script may land elsewhere"),
    "ENV": (NEUTRAL, "read only by an interactive sh; `ENV=f sh -c ...` and `ENV=f bash -c ...` do not run f"),
    "GIT_EDITOR": (NEUTRAL, "the editor of a commit message; neither the batch nor a runner commits"),
    "GIT_SEQUENCE_EDITOR": (NEUTRAL, "as GIT_EDITOR, for a rebase"),
    "GIT_PAGER": (NEUTRAL, "git pages only to a terminal; every git call here writes to a pipe"),
    "GIT_ASKPASS": (NEUTRAL, "asks for a password; no git call here uses a remote"),
    "GIT_SSH": (NEUTRAL, "as GIT_ASKPASS"),
    "GIT_SSH_COMMAND": (NEUTRAL, "as GIT_ASKPASS"),
    "GIT_TERMINAL_PROMPT": (NEUTRAL, "as GIT_ASKPASS"),
}
# Every other variable of these families is refused.
RUNTIME_PREFIX = {
    "PYTHON": "a Python setting this table has not classed",
    "LD_": "the loader reads it in every process the batch starts",
    "BASH_FUNC_": "an exported function, which bash runs in place of the command of that name",
    "MALLOC_": "glibc's malloc reads it in every process the batch starts: MALLOC_ARENA_MAX, MALLOC_PERTURB_, MALLOC_TOP_PAD_ and the like",
    "GIT_": "git reads it: GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE and GIT_CONFIG_* point run_r3.py's and run_r1.sh's git at another repository or configuration",
}
# The entry script's git calls: no file-system monitor and no untracked cache answers for the files.
# core.trustctime=false: a file whose ctime alone moved (a chmod, a hard link) is not read again.
# With the default, `git status` would run a tracked Git LFS database through its clean filter,
# all of it, and leave it in the page cache before a block's first timed run.
GIT = ("git", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", "-c", "core.trustctime=false")


def git_env(environ=None):
    """The environment of the entry script's git calls: the caller's without any GIT_* variable."""
    return {k: v for k, v in (os.environ if environ is None else environ).items() if not k.startswith("GIT_")}


# A Python read whose key is not a literal: (file, expression) -> the variable.
DYNAMIC = {
    ("scripts/frozen_hotsets.py", "ENV_ID"): "FROZEN_HOTSETS",
    ("scripts/frozen_hotsets.py", "ENV_OUT"): "FROZEN_HOTSETS_OUT",
}

_PY = (re.compile(r"os\.environ\.(?:get|pop|setdefault)\(\s*([^,)]+)"), re.compile(r"os\.environ\[\s*([^\]]+)\]"),
       re.compile(r"os\.getenv\(\s*([^,)]+)"), re.compile(r"""((?:"\w+"|'\w+'|\b[A-Z][A-Z0-9_]*\b))\s+(?:not\s+)?in\s+os\.environ"""))
_C = re.compile(r'\bgetenv\(\s*"(\w+)"')
_SH_REF = re.compile(r"\$\{?[#!]?([A-Za-z_][A-Za-z0-9_]*)")
_SH_SET = re.compile(r"(?:^|[\s;({&|])(?:export\s+|local\s+|declare\s+(?:-\w+\s+)*)?([A-Za-z_][A-Za-z0-9_]*)\+?=")
_SH_FOR = re.compile(r"\bfor\s+([A-Za-z_][A-Za-z0-9_]*)\s+in\b")
_SH_READ = re.compile(r"\bread\s+((?:\S+\s+)*?)((?:[A-Za-z_][A-Za-z0-9_]*\s*)+)(?:[;<|&)]|$)")
_SH_AWK = re.compile(r"\bawk\b[^'\n]*'[^']*'")
SHELL_OWN = {"BASH_SOURCE"}       # bash sets these itself


def _python(path, text):
    out = set()
    for rx in _PY:
        for m in rx.finditer(text):
            key = m.group(1).strip()
            out.add(key[1:-1] if key[:1] in "\"'" and key[-1:] == key[:1] else DYNAMIC.get((path, key), f"{path}: {key}"))
    return out


def _shell(text):
    """Variables read before the script assigned them: the environment's. An assignment counts
    from the end of its statement (the next `;` or the line's end), so X="${X:-default}" reads X."""
    assigned, out = set(), set()
    text = _SH_AWK.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)       # an awk program's $i is awk's
    for line in text.splitlines():
        code = line.split(" #")[0] if not line.lstrip().startswith("#") else ""
        end = lambda m: (code.find(";", m.end()) + 1 or len(code) + 1)  # noqa: E731
        events = [(m.start(1), 1, m.group(1)) for m in _SH_REF.finditer(code)]
        events += [(end(m), 0, m.group(1)) for m in _SH_SET.finditer(code)] + [(m.end(), 0, m.group(1)) for m in _SH_FOR.finditer(code)]
        events += [(m.end(2), 0, n) for m in _SH_READ.finditer(code) for n in m.group(2).split()]
        for _pos, is_ref, name in sorted(events):
            if not is_ref:
                assigned.add(name)
            elif name not in assigned and name not in SHELL_OWN:
                out.add(name)
    return out


def census(root=ROOT):
    """{variable: {started file that reads it}}. A Python read the table cannot name is keyed
    "<file>: <expression>"."""
    out = {}
    for f in STARTED:
        text = (Path(root) / f).read_text(errors="replace")
        names = _shell(text) if f.endswith(".sh") else {m.group(1) for m in _C.finditer(text)} if f.endswith(".c") else _python(f, text)
        for n in names:
            out.setdefault(n, set()).add(f)
    return out


def why(var):
    """(class, reason) of a variable; None when no table knows it."""
    known = VARS.get(var) or RUNTIME.get(var)
    return known or next(((REFUSE, reason) for prefix, reason in RUNTIME_PREFIX.items() if var.startswith(prefix)), None)


def refused(environ):
    """The variables of `environ` the batch must not start with."""
    return sorted(k for k in environ if (why(k) or (NEUTRAL,))[0] == REFUSE)
