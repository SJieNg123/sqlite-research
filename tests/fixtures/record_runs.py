#!/usr/bin/env python3
"""Run one runner command with a recorder in place of the harness, and print what it would run.

  record_runs.py <code dir> run|ycsb|aging <out> [--trace W=<path under ROOT>] [--t0 <dir>] -- <runner argv>
  record_runs.py <code dir> r3 <out> --root <checkout> --bh <file> -- <run_r3.py argv>

<code dir> holds the runner to load (this checkout, or an older commit's files), so one caller
can compare two versions of the runners. The runner's own main() builds every command and its
own code starts the harness: subprocess.run is what the recorder replaces. Nothing is measured,
no cache is dropped and no lock is taken. Printed as JSON:
  runs     [[tag, harness argv, delivery script, n]] in the order the runner launched them. The
           script's file name is random, so its content stands in for it. envs[n] is the
           environment the harness would have started in, and with it the warmer its delivery
           script starts. For aging the list also holds the harness calls that age the database
           (tag "age") and the drop-caches calls (tag "drop-caches", recorded, not run).
  envs     the distinct environments, the output directory written as {out}
  hotsets  {path under <out>: sha256} of the hotset files the runner left (work/*.csv); for r3,
           of every file under plans/, oracle.csv included
--trace is the head-to-head scripts' shim: WORKLOADS[W] = ROOT / <path> before main().
r3: run_r3.py reads its config and inputs under --root, and --bh stands for the harness binary.
The load gate, the lock, the fingerprint and git are stubbed; the harness "exits 0".
--t0 (aging, a runner that builds its t = 0 hotsets): the warm-up harness run and
residency_checker are skipped, and gen_hotleaves' output marks the pages of <dir>/aging_2e_<w>_<layout>.csv
as resident. The runner's own code turns that into the hotset it delivers.
"""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import types
from pathlib import Path

code, kind, out = sys.argv[1], sys.argv[2], sys.argv[3]
opts, argv = sys.argv[4:sys.argv.index("--")], sys.argv[sys.argv.index("--") + 1:]
opt = lambda k: opts[opts.index(k) + 1] if k in opts else None  # noqa: E731
sys.path.insert(0, code)
FAKE = types.SimpleNamespace(returncode=0, stdout="", stderr="first_query_latency_us=1\navg_latency_us=1\ntotal_majflt=0\ntotal_minflt=0\n")
runs, last, envs = [], [], []
clean = lambda s: s.replace(out, "{out}")  # noqa: E731


def env_of(kw):
    """Index in envs of the environment a child started with these subprocess.run arguments gets."""
    env = {k: clean(v) for k, v in (kw.get("env") or os.environ).items()}
    if env not in envs:
        envs.append(env)
    return envs.index(env)


class Subprocess:
    """The subprocess module as a runner sees it, with run() replaced."""
    def __init__(self, run):
        self.run = run

    def __getattr__(self, name):
        return getattr(subprocess, name)


def patch(mod):
    """The stubs of tests/test_final_batch_argv.py, on a runner module. The runner's own _harness
    starts the harness; the command it passes to subprocess.run is recorded and not run."""
    env = Path(out).parent / "env.sh"
    env.parent.mkdir(parents=True, exist_ok=True)
    env.write_text("echo 'ENV ra_kb=128 (test stub)'\n")
    mod.ENV_SH, mod._sys_load = env, lambda: ("", "")

    def run(cmd, **kw):
        cmd = [str(c) for c in cmd]
        if str(mod.BH) not in cmd:
            return subprocess.run(cmd, **kw)
        script = cmd[cmd.index("--post-cold-script") + 1] if "--post-cold-script" in cmd else None
        last[:] = [["{delivery script}" if a == script else clean(a) for a in cmd], clean(Path(script).read_text()) if script else None, env_of(kw)]
        return FAKE
    mod.subprocess = Subprocess(run)
    mod.require_bench_lock = lambda: None
    mod.cpu_guard.pin_runner = lambda cpus: None

    def guarded(fn, recdir, kind, tag, load_retry, ok=None):
        r = fn()
        runs.append([tag, *last])
        return r, dict.fromkeys(mod.cpu_guard.GUARD_FIELDS, "")
    mod.cpu_guard.guarded = guarded


if kind == "r3":
    sys.path.insert(0, str(Path(code) / "scripts"))
    import bench_lock_held
    import run_r3 as R
    R.ROOT, R.BH, R.SHM = Path(opt("--root")), Path(opt("--bh")), Path(out).parent / "shm"
    R.CONFIG = R.ROOT / "config/r3_dispatch.json"
    bench_lock_held.require_bench_lock = lambda *a: None
    R.cpu_guard.pin_runner = lambda cpus: None
    R.cpu_guard.gate = lambda: types.SimpleNamespace(clear=True)
    R.cpu_guard.span = lambda g: types.SimpleNamespace(over=False)
    R.cpu_guard.record = lambda g, sp=None: dict.fromkeys(R.cpu_guard.GUARD_FIELDS, "")
    R.fingerprint = lambda cpu: dict.fromkeys(("host", "kernel", "microcode", "disk", "read_ahead_kb", "harness", "loadavg"), "stub")
    R.sh = lambda *cmd: ""

    def run(cmd, **kw):
        runs.append(["r3", [clean(str(c)).replace(str(R.SHM), "{shm}") for c in cmd], None, env_of(kw)])
        return FAKE
    R.subprocess = Subprocess(run)
elif kind == "ycsb":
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
                runs.append(["age", [clean(a) for a in cmd], None, env_of(kw)])
            elif cmd == [str(R.DROP_CACHES)]:
                runs.append(["drop-caches", cmd, None, env_of(kw)])
            return FAKE
        churn.subprocess = types.SimpleNamespace(run=run, SubprocessError=Exception)
sys.argv = ["run_r3.py" if kind == "r3" else f"run_experiment{'_ycsb' if kind == 'ycsb' else ''}.py", *argv]
with contextlib.redirect_stdout(io.StringIO()):
    rc = R.main()
if rc:
    sys.exit(f"the runner's main() returned {rc}")
files = sorted(Path(out).glob("plans/*/*.csv")) if kind == "r3" else \
    [p for p in sorted(Path(out).rglob("work/*.csv")) if p.name.startswith(("hotset_", "refhotset_", "aging_2e_", "aging_l92_"))]
hotsets = {p.relative_to(out).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
print(json.dumps({"runs": runs, "envs": envs, "hotsets": hotsets}))
