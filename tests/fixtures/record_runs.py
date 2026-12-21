#!/usr/bin/env python3
"""Run one runner command with a recorder in place of the harness, and print what it would run.

  record_runs.py <code dir> run|ycsb|aging <out> [--trace W=<path under ROOT>] [--t0 <dir>] -- <runner argv>

<code dir> holds the runner to load (this checkout, or an older commit's files), so one caller
can compare two versions of the runners. The runner's own main() builds every command; nothing is
measured, no cache is dropped and no lock is taken. Printed as JSON:
  runs     [[tag, harness argv, delivery script]] in the order the runner launched them. The
           script's file name is random, so its content stands in for it. For aging the list
           also holds the harness calls that age the database (tag "age") and the drop-caches
           calls (tag "drop-caches", recorded, not run).
  hotsets  {path under <out>: sha256} of the hotset files the runner left (work/*.csv)
--trace is the head-to-head scripts' shim: WORKLOADS[W] = ROOT / <path> before main().
--t0 (aging, a runner that builds its t = 0 hotsets): the warm-up harness run and
residency_checker are skipped, and gen_hotleaves' output marks the pages of <dir>/aging_2e_<w>_<layout>.csv
as resident. The runner's own code turns that into the hotset it delivers.
"""
import contextlib
import hashlib
import io
import json
import sys
import types
from pathlib import Path

code, kind, out = sys.argv[1], sys.argv[2], sys.argv[3]
opts, argv = sys.argv[4:sys.argv.index("--")], sys.argv[sys.argv.index("--") + 1:]
opt = lambda k: opts[opts.index(k) + 1] if k in opts else None  # noqa: E731
sys.path.insert(0, code)
FAKE = types.SimpleNamespace(returncode=0, stdout="", stderr="first_query_latency_us=1\navg_latency_us=1\ntotal_majflt=0\ntotal_minflt=0\n")
runs, last = [], []
clean = lambda s: s.replace(out, "{out}")  # noqa: E731


def harness(cmd):
    script = cmd[cmd.index("--post-cold-script") + 1] if "--post-cold-script" in cmd else None
    last[:] = [["{delivery script}" if a == script else clean(a) for a in cmd], clean(Path(script).read_text()) if script else None]
    return FAKE


def patch(mod):
    """The stubs of tests/test_final_batch_argv.py, on a runner module."""
    env = Path(out).parent / "env.sh"
    env.parent.mkdir(parents=True, exist_ok=True)
    env.write_text("echo 'ENV ra_kb=128 (test stub)'\n")
    mod.ENV_SH, mod._harness, mod._sys_load = env, harness, lambda: ("", "")
    mod.require_bench_lock = lambda: None
    mod.cpu_guard.pin_runner = lambda cpus: None

    def guarded(fn, recdir, kind, tag, load_retry, ok=None):
        r = fn()
        runs.append([tag, *last])
        return r, dict.fromkeys(mod.cpu_guard.GUARD_FIELDS, "")
    mod.cpu_guard.guarded = guarded


if kind == "ycsb":
    import run_experiment_ycsb as R
    patch(R)
    if opt("--trace"):
        w, path = opt("--trace").split("=")
        R.WORKLOADS[w] = R.ROOT / path
else:
    import run_experiment as R
    patch(R)
    if kind == "aging":
        import churn
        churn.R = R
        R.write_fingerprint = lambda *a, **k: None

        def run(cmd, **kw):
            cmd = [str(c) for c in cmd]
            if any(c.endswith("gen_hotleaves.py") for c in cmd):
                name = Path(cmd[-1]).name.replace("aging_hot2e_", "aging_2e_")
                pages = [l.split(",")[0] for l in (Path(opt("--t0")) / name).read_text().splitlines()[1:]]
                Path(cmd[-1]).write_text("page_number,is_resident\n" + "".join(f"{p},1\n" for p in pages))
            elif cmd[0] == str(R.BH) and "--readonly" not in cmd:
                runs.append(["age", [clean(a) for a in cmd], None])
            elif cmd == [str(R.DROP_CACHES)]:
                runs.append(["drop-caches", cmd, None])
            return FAKE
        churn.subprocess = types.SimpleNamespace(run=run, SubprocessError=Exception)
sys.argv = [f"run_experiment{'_ycsb' if kind == 'ycsb' else ''}.py", *argv]
with contextlib.redirect_stdout(io.StringIO()):
    R.main()
hotsets = {p.relative_to(out).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(Path(out).rglob("work/*.csv"))
           if p.name.startswith(("hotset_", "refhotset_", "aging_2e_", "aging_l92_"))}
print(json.dumps({"runs": runs, "hotsets": hotsets}))
