"""tools/final_batch_env.py: every environment variable the final batch's code reads has a class,
and the files the census greps are the files the batch starts.

Nothing is run. Run: python3 -m unittest tests.test_final_batch_env
"""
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
        self.assertEqual({cls for cls, _why in E.VARS.values()}, {E.REFUSE, E.ENTRY, E.PLAN, E.NEUTRAL})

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


if __name__ == "__main__":
    unittest.main()
