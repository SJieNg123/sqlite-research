"""Dropping the unread arms (PI decision 5 of 2026-12-22) leaves every remaining harness command as it was.

run_experiment.py's own cmd_run is executed for each invocation whose flags changed, once with the
flags before the drop and once with the flags after, with the harness call replaced by a recorder:
nothing is measured, no cache is dropped and no lock is taken. Each recorded run is its harness
argv and the delivery script the argv names. Every run of the new plan must be a run of the old
plan with the same argv and script, and the runs that disappeared must be the dropped ones.

Needs the gitignored per-seed inputs (this checkout or the main one); skipped without them.
Run: python3 -m unittest tests.test_final_batch_argv
"""
import contextlib
import io
import sys
import tempfile
import types
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import final_batch_hotsets as H  # noqa: E402
import final_batch_plan as P  # noqa: E402

FAKE = types.SimpleNamespace(returncode=0, stdout="", stderr="first_query_latency_us=1\navg_latency_us=1\ntotal_majflt=0\ntotal_minflt=0\n")


def recorded_runs(inv, tree, out):
    """{run tag: (harness argv, delivery script)} of one invocation, paths under `out` written as {out}."""
    rx = H._runner("run_experiment.py", tree)
    runs, clean = {}, lambda s: s.replace(str(out), "{out}")
    Path(out).parent.mkdir(parents=True)
    env = Path(out).parent / "env.sh"
    env.write_text("echo 'ENV ra_kb=128 (test stub)'\n")
    rx.ENV_SH = env
    rx.require_bench_lock = lambda: None
    rx.cpu_guard.pin_runner = lambda cpus: None
    rx._sys_load = lambda: ("", "")

    def harness(cmd):
        script = cmd[cmd.index("--post-cold-script") + 1] if "--post-cold-script" in cmd else None
        # the script's own file name is random (mkstemp); its content is compared instead
        harness.last = (["{delivery script}" if a == script else clean(a) for a in cmd], clean(Path(script).read_text()) if script else None)
        return FAKE

    def guarded(fn, recdir, kind, tag, load_retry, ok=None):
        r = fn()
        assert tag not in runs, tag
        runs[tag] = harness.last
        return r, dict.fromkeys(rx.cpu_guard.GUARD_FIELDS, "")
    rx._harness, rx.cpu_guard.guarded = harness, guarded
    old_argv = sys.argv
    sys.argv = ["run_experiment.py", *(a.replace("{out}", str(out)) for a in inv.argv[2:])]
    try:
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            rx.main()
    finally:
        sys.argv = old_argv
    return runs


class HarnessCommands(unittest.TestCase):
    def test_the_remaining_runs_have_the_harness_command_they_had(self):
        lst, data = H.load(), H.data_root()
        missing = [p for p in lst["sources"] if not (REPO / p).is_file() and not (data / p).is_file()]
        if missing or not (REPO / "pipeline/engine/prefetch_warmer/src/warmer").exists():
            self.skipTest(f"needs the gitignored per-seed inputs ({len(missing)} missing) and a built warmer")
        before = {i.id: i for i in P.build(P.PI._replace(unread_arms=True))}
        changed = [i for i in P.build() if i.runner == "run_experiment" and i.argv != before[i.id].argv and i.block in (1, 6)]
        self.assertEqual(sorted(i.id for i in changed), ["s01/B", "s01/D", "s01/K", "s01/ram_12M", "s01/ram_16M", "s01/ram_6M", "s01/ram_8M",
                                                         "s01/ram_unlimited", "s06/B", "s06/D", "s06/K"])
        with tempfile.TemporaryDirectory() as t:
            tree = H.merged_inputs(data, Path(t) / "tree")
            for n, inv in enumerate(changed):
                old = recorded_runs(before[inv.id], tree, Path(t) / f"old{n}" / "out")
                new = recorded_runs(inv, tree, Path(t) / f"new{n}" / "out")
                self.assertTrue(new, inv.id)
                for tag, run in new.items():
                    self.assertEqual(run, old.get(tag), f"{inv.id} {tag}: the harness command or its delivery script changed")
                gone = set(old) - set(new)
                self.assertTrue(gone, inv.id)
                for tag in gone:
                    w, _db, _strategy, arm, rep = tag.split("/")
                    if inv.id.endswith("/B"):
                        self.assertEqual(w, "C_hit", tag)
                    else:
                        self.assertEqual(arm, "pread", tag)
                        self.assertNotEqual(rep, "rep1", f"{tag}: the pread warmup still runs at --pread-reps 0")
                kept = {c.arm: c.reps for c in inv.cells}
                for tag in new:
                    arm, rep = tag.split("/")[3], int(tag.split("/")[4][3:])
                    self.assertLessEqual(rep, kept[arm] + 1, tag)
                self.assertEqual(len(new), sum(c.runs for c in inv.cells), f"{inv.id}: the plan counts the runs the runner launches")


if __name__ == "__main__":
    unittest.main()
