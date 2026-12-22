"""tools/final_batch_env.py: every environment variable the final batch's code reads has a class,
and the files the census greps are the files the batch starts.

Nothing is run. Run: python3 -m unittest tests.test_final_batch_env
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import final_batch_env as E  # noqa: E402
import final_batch_plan as P  # noqa: E402

CODE = (".py", ".sh", ".c")


def script(inv):
    return inv.argv[1] if inv.argv[0] == "python3" else inv.argv[0]


def named_code(root=REPO):
    """{tracked code file: {started file that names it}}: by an import, or by its path from the
    repository root or from the naming file's directory."""
    tracked = {f for f in subprocess.run(["git", "-C", str(root), "ls-files"], capture_output=True, text=True, check=True).stdout.split("\n")
               if f.endswith(CODE)}
    out = {}
    for f in E.STARTED:
        if f.endswith(".c"):
            continue
        text = (Path(root) / f).read_text()
        names = set(re.findall(r"[\w./-]+\.(?:py|sh)\b", text))
        if f.endswith(".py"):
            for line in re.findall(r"^\s*(?:import|from)\s+([\w., ]+)", text, re.M):
                names |= {n.strip().split(".")[0].split(" ")[0] + ".py" for n in line.split(",")}
            names |= {n + ".py" for n in re.findall(r'_load_script\("(\w+)"\)', text)}
        here = Path(f).parent
        for n in names:
            for cand in {n, (here / n).as_posix(), f"scripts/{n}", f"tools/{n}"} & tracked:
                out.setdefault(cand, set()).add(f)
    return out


class Census(unittest.TestCase):
    def test_every_variable_a_started_file_reads_has_a_class(self):
        census = E.census()
        self.assertEqual({k: sorted(v) for k, v in census.items() if k not in E.VARS}, {},
                         "classify these in tools/final_batch_env.py VARS: does the caller's value change what the batch runs?")
        self.assertEqual(sorted(set(E.VARS) - set(census)), [], "no started file reads these any more")
        self.assertEqual({cls for cls, _why in E.VARS.values()}, {E.REFUSE, E.ENTRY, E.PLAN, E.PINNED, E.NEUTRAL})

    def test_a_new_read_in_any_language_is_found(self):
        added = {"scripts/run_r3.py": 'X = os.environ.get("R3_KNOB")\nY = os.getenv(NAME)\nZ = "R3_FLAG" in os.environ\nW = os.environ[KEY]\n',
                 "scripts/run_r1.sh": 'N="${R1_KNOB:-5}"\necho "$R1_BARE"\nR1_OWN=1; echo "$R1_OWN"\n',
                 "pipeline/engine/prefetch_warmer/src/warmer.c": 'const char *k = getenv("WARM_KNOB");\n'}
        with tempfile.TemporaryDirectory() as t:
            for f in E.STARTED:
                (Path(t) / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(REPO / f, Path(t) / f)
                with open(Path(t) / f, "a") as o:
                    o.write(added.get(f, ""))
            new = {k: sorted(v) for k, v in E.census(t).items() if k not in E.VARS}
        self.assertEqual(new, {"R3_KNOB": ["scripts/run_r3.py"], "R3_FLAG": ["scripts/run_r3.py"], "scripts/run_r3.py: NAME": ["scripts/run_r3.py"],
                               "scripts/run_r3.py: KEY": ["scripts/run_r3.py"], "R1_KNOB": ["scripts/run_r1.sh"], "R1_BARE": ["scripts/run_r1.sh"],
                               "WARM_KNOB": ["pipeline/engine/prefetch_warmer/src/warmer.c"]})

    def test_the_census_reads_the_files_the_batch_starts(self):
        self.assertEqual(sorted({script(i) for i in P.build()} - set(E.STARTED)), [], "a runner of the plan is not in STARTED")
        self.assertEqual(sorted(set(P.HARNESS_BINARIES) - {f[:-2] for f in E.STARTED if f.endswith(".c")}), [], "a binary's source is not in STARTED")
        named = named_code()
        self.assertEqual({f: sorted(by) for f, by in named.items() if f not in E.STARTED and f not in E.NOT_STARTED}, {},
                         "a started file names these: add each to STARTED, or to NOT_STARTED with the reason the batch does not run it")
        self.assertEqual(sorted(set(E.STARTED) & set(E.NOT_STARTED)), [])
        self.assertEqual(sorted(f for f in E.NOT_STARTED if f not in named), [], "no started file names these any more")

    def test_the_plan_sets_its_variables_for_every_runner_that_reads_them(self):
        census, plan = E.census(), P.build()
        runners = {script(i) for i in plan}
        for var in (v for v, (cls, _why) in E.VARS.items() if cls == E.PLAN):
            self.assertLessEqual(census[var], runners, f"{var} is read by a file the plan does not start with it")
            for inv in plan:
                if script(inv) in census[var]:
                    self.assertIn(var, dict(inv.env), f"{inv.id}: the caller's {var} would reach {script(inv)}")

    def test_only_the_refused_class_is_refused(self):
        environ = dict.fromkeys(E.VARS, "1")
        self.assertEqual(E.refused(environ), sorted(v for v, (cls, _why) in E.VARS.items() if cls == E.REFUSE))
        self.assertEqual(E.refused({"HOME": "/home/x", "SEEDS": "3", "TMPDIR": "/tmp", "PATH": "/bin"}), [])
        self.assertEqual(E.refused({"R1_DRY_RUN": ""}), ["R1_DRY_RUN"], "set and empty is set")
        for var in ("EXPERIMENT_HARNESS", "PREAD_REPS", "ASYNC_REPS", "R1_DRY_RUN", "WARM_METHOD"):
            self.assertEqual(E.VARS[var][0], E.REFUSE, var)


class Runtime(unittest.TestCase):
    """What Python, bash, the loader and git read themselves: no grep of the started files finds it."""

    def test_the_variables_that_change_what_every_process_loads_are_refused(self):
        for var in ("PYTHONPATH", "PYTHONHOME", "PYTHONSAFEPATH", "PYTHONNOUSERSITE", "PYTHONUSERBASE", "PYTHONINSPECT", "PYTHONHASHSEED",
                    "PYTHONOPTIMIZE", "PYTHONWARNINGS", "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "GLIBC_TUNABLES", "BASH_ENV", "SHELLOPTS",
                    "BASHOPTS", "BASH_COMPAT", "POSIXLY_CORRECT", "CDPATH"):
            self.assertEqual(E.refused({var: ""}), [var])
            self.assertEqual(E.RUNTIME[var][0], E.REFUSE)
            self.assertGreater(len(E.RUNTIME[var][1]), 20, f"{var} has its reason")

    def test_a_variable_of_these_families_that_the_table_does_not_name_is_refused(self):
        for var in ("PYTHONMALLOC", "PYTHON_GIL", "LD_BIND_NOW", "BASH_FUNC_which%%", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG_KEY_0",
                    "MALLOC_ARENA_MAX", "MALLOC_CHECK_", "MALLOC_PERTURB_", "MALLOC_TOP_PAD_", "MALLOC_TRIM_THRESHOLD_", "MALLOC_MMAP_THRESHOLD_", "MALLOC_MMAP_MAX_"):
            self.assertNotIn(var, E.RUNTIME)
            self.assertEqual(E.refused({var: "1"}), [var])
            self.assertEqual(E.why(var)[0], E.REFUSE)
        self.assertEqual(E.refused({"LDFLAGS": "x", "GITHUB_TOKEN": "x", "BASH": "/bin/bash", "PY": "1", "LANG": "C", "MALLOC": "1", "GLIBC": "1"}), [])

    @unittest.skipUnless(os.path.exists("/lib64/ld-linux-x86-64.so.2"), "needs glibc's loader")
    def test_the_loader_takes_mallocs_and_memcpys_settings_from_glibc_tunables(self):
        """Why GLIBC_TUNABLES is refused: the loader applies it in every process, the harness included."""
        def tunables(env):
            out = subprocess.run(["/lib64/ld-linux-x86-64.so.2", "--list-tunables"], env=env, capture_output=True, text=True, check=True).stdout
            return dict(l.split(":", 1) for l in out.splitlines() if l.startswith(("glibc.malloc.arena_max", "glibc.cpu.x86_rep_movsb_threshold")))
        plain = tunables({})
        mine = tunables({"GLIBC_TUNABLES": "glibc.malloc.arena_max=1:glibc.cpu.x86_rep_movsb_threshold=4096"})
        self.assertEqual(len(plain), 2)
        self.assertTrue(all(mine[k] != plain[k] for k in plain), (plain, mine))

    def test_the_ones_that_change_no_run_are_not(self):
        neutral = sorted(v for v, (cls, _why) in E.RUNTIME.items() if cls == E.NEUTRAL)
        self.assertEqual(neutral, ["ENV", "GIT_ASKPASS", "GIT_EDITOR", "GIT_PAGER", "GIT_SEQUENCE_EDITOR", "GIT_SSH", "GIT_SSH_COMMAND",
                                   "GIT_TERMINAL_PROMPT", "PYTHONDONTWRITEBYTECODE", "PYTHONSTARTUP", "PYTHON_BASIC_REPL", "PYTHON_HISTORY"])
        self.assertEqual(E.refused(dict.fromkeys(neutral, "1")), [])
        self.assertEqual(sorted(set(E.RUNTIME) & set(E.VARS)), [], "one table per variable")

    def test_env_and_pythonstartup_are_not_read_by_a_script(self):
        """The two the table calls neutral although a shell or Python reads them: only when interactive."""
        with tempfile.TemporaryDirectory() as t:
            rc, mark = Path(t) / "rc", Path(t) / "ran"
            rc.write_text(f"echo x >> {mark}\n")
            for argv in (["sh", "-c", ":"], ["bash", "-c", ":"], ["sh", str(rc.with_name("script"))]):
                rc.with_name("script").write_text(":\n")
                subprocess.run(argv, env={"ENV": str(rc), "PATH": "/usr/bin:/bin"}, check=True)
            rc.write_text(f"open({str(mark)!r}, 'a').write('x')\n")
            subprocess.run([sys.executable, "-c", "pass"], env={"PYTHONSTARTUP": str(rc)}, check=True)
            self.assertFalse(mark.exists())

    def test_the_entry_scripts_git_calls_drop_every_git_variable(self):
        self.assertEqual(E.git_env({"GIT_DIR": "/x", "GIT_EDITOR": "true", "HOME": "/h", "GITHUB_TOKEN": "t"}), {"HOME": "/h", "GITHUB_TOKEN": "t"})
        self.assertEqual(E.GIT, ("git", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", "-c", "core.trustctime=false"))


class Harmless(unittest.TestCase):
    """Variables a started file reads that no run of the plan can be changed by."""

    def test_ra_kb_is_overwritten_by_every_caller_of_env_sh(self):
        census = E.census()
        self.assertEqual(census["RA_KB"], {"env.sh"})
        callers = {f for f in E.STARTED if f.endswith(".py") and "ENV_SH" in (REPO / f).read_text()}
        self.assertEqual(callers, {"run_experiment.py", "run_experiment_ycsb.py"})
        for f in callers:
            text = (REPO / f).read_text()
            self.assertEqual(text.count("ENV_SH)"), text.count("str(ENV_SH)"), "every use of env.sh is a command")
            runs = [m.start() for m in re.finditer(r'\["sh", str\(ENV_SH\)', text)]
            pinned = [i for i in runs if "target" not in text[i:i + 40]]         # the call without a record-only target pins read_ahead_kb
            self.assertTrue(pinned)
            for i in pinned:
                self.assertIn('ev["RA_KB"] = str(args.ra_kb)', text[i - 200:i], f"{f} sets RA_KB before env.sh pins it")
        self.assertEqual((E.VARS["RA_KB"][0], E.refused({"RA_KB": "64"})), (E.NEUTRAL, []))

    def test_r1_scratch_is_named_only_by_runs_the_plan_does_not_select(self):
        self.assertEqual(E.census()["R1_SCRATCH"], {"scripts/run_r1.sh"})
        text = (REPO / "scripts/run_r1.sh").read_text()
        code = [l for l in text.splitlines() if not l.lstrip().startswith("#")]
        named = [i for i, l in enumerate(code) if "$SCRATCH" in l]
        r1b = next(i for i, l in enumerate(code) if l.startswith('R1B="'))
        files = next(i for i, l in enumerate(code) if l.startswith('if [ "$n_r1b" -gt 0 ]'))
        self.assertEqual([i for i in named if not (r1b <= i <= r1b + 2 or files <= i <= files + 3)], [],
                         "only R1b's arguments and the creation of R1b's competitor files name it")
        self.assertEqual([l for l in code if "$R1B" in l and 'PLAN+=("R1b/' not in l], [], "only R1b's runs get those arguments")
        r1 = [i for i in P.build() if i.runner == "run_r1"]
        self.assertEqual(len(r1), 10)
        for inv in r1:
            self.assertTrue(dict(inv.env)["R1_ONLY"].startswith("^R1a/"), "the plan selects no R1b run")
        self.assertEqual((E.VARS["R1_SCRATCH"][0], E.refused({"R1_SCRATCH": "/x"})), (E.NEUTRAL, []))

    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler to preprocess sqlite3.c")
    def test_the_proxy_locking_code_is_not_compiled_here(self):
        src = REPO / "pipeline/engine/benchmark_harness/sqlite3.c"
        self.assertIn('getenv("SQLITE_FORCE_PROXY_LOCKING")', src.read_text(errors="replace"))
        compiled = subprocess.run(["cc", "-E", "-P", str(src)], capture_output=True, text=True, check=True).stdout
        self.assertNotIn("SQLITE_FORCE_PROXY_LOCKING", compiled)
        self.assertIn('getenv("SQLITE_TMPDIR")', compiled, "a variable the built code does read is there")
        self.assertEqual((E.VARS["SQLITE_FORCE_PROXY_LOCKING"][0], E.refused({"SQLITE_FORCE_PROXY_LOCKING": "1"})), (E.NEUTRAL, []))


if __name__ == "__main__":
    unittest.main()
