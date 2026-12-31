"""What is left of the load guard (LG1-amend4): each run's start and end time, stdlib only.

The final batch's runners no longer gate, span or record a run, read /proc around it, or pin
themselves (prereg/LG1-amend4.md a). guarded() runs the harness call and appends one row to
<recdir>/guard_records.tsv with the launch's start and end time (UTC, 1 s resolution), what, tag,
load_retry and outcome (valid, or failed when the launch raised or the caller's ok() said its
output is unusable). The GUARD_FIELDS columns stay in that file and in the runners' index.tsv and
raw.csv, and are empty. Nothing is ever void for load, so the retry code (run_passes,
retry_inline, LOAD_VOID) never retries.

The read-only helpers below stay for the code that still uses them outside a run:
tools/lg1_monitor.py (the background monitor: _scan, measurement_cpus, CLK_TCK, PROC),
scripts/final_batch.py's quiet check (_pressure, _memavail_kb, measurement_cpus, _scan,
busy_threads, _user) and run_experiment.system_fingerprint (_loadavg).
"""
import os
import pwd
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_lock_held import cpu_list as _cpu_list, lock_cpus  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BENCH_LOCK = ROOT / "scripts" / "bench_lock.sh"
PROC = Path("/proc")
SYSFS = Path("/sys/devices/system/cpu")
CLK_TCK = os.sysconf("SC_CLK_TCK")
PSI_RESOURCES = ("cpu", "io", "memory")
PSI_KINDS = ("some", "full")
PSI_FIELDS = tuple(f"psi_{r}_{k}_{m}_{when}" for m in ("avg10", "total") for r in PSI_RESOURCES
                   for k in PSI_KINDS for when in ("before", "after"))
GUARD_FIELDS = ("guard_mode", "affinity_ok", "runner_cpus", "load_before", "load_after",
                "cpu_util_before", "cpu_util_before_max", "cpu_util_after", "cpu_util_after_max",
                "window_ms", "res_before_rq_ms", "res_before_stat_ms",
                "span_ms", "res_during_rq_ms", "res_during_stat_ms", "waited_s", "void_reason", *PSI_FIELDS, "memavail_kb_before", "memavail_kb_after")
EMPTY_RECORD = dict.fromkeys(GUARD_FIELDS, "")
MAX_LOAD_RETRIES = 3
RECORDS_FILE = "guard_records.tsv"
RECORDS_HEAD = ("start_utc", "end_utc", "what", "tag", "load_retry", "outcome", *GUARD_FIELDS)
LOAD_REASONS = ("load_before", "load_during")


def measurement_cpus(lock_sh=BENCH_LOCK, sysfs=SYSFS):
    """The CPUs of bench_lock.sh's CPUS= line and their SMT siblings, sorted."""
    cpus = set()
    for n in sorted(lock_cpus(lock_sh)):
        siblings = (Path(sysfs) / f"cpu{n}" / "topology" / "thread_siblings_list").read_text()
        cpus.update(_cpu_list(siblings))
    return tuple(sorted(cpus))


def _pressure(proc):
    """The PSI of cpu, io and memory as strings: <resource>_<some|full>_avg10 and _total (us). A
    resource whose file is missing or unreadable contributes nothing, so its record fields stay
    empty. /proc/pressure/cpu has a full line on this kernel with total=0, recorded as it is."""
    out = {}
    for r in PSI_RESOURCES:
        try:
            text = (proc / "pressure" / r).read_text()
        except OSError:
            continue
        for line in text.splitlines():
            f = line.split()
            if f and f[0] in PSI_KINDS:
                kv = dict(x.split("=", 1) for x in f[1:] if "=" in x)
                for m in ("avg10", "total"):
                    if m in kv:
                        out[f"{r}_{f[0]}_{m}"] = kv[m]
    return out


def _memavail_kb(proc):
    try:
        for line in (proc / "meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return line.split()[1]
    except OSError:
        pass
    return ""


def _loadavg(proc):
    return " ".join((proc / "loadavg").read_text().split()[:3])


def _scan(proc):
    """{(pid, tid): {uid, ppid, comm, ticks, cpu}} for every thread under proc. comm is set by the
    process and the kernel cuts it at 15 bytes, which can be mid-character, so the file is decoded
    with errors="replace"."""
    out = {}
    for d in proc.iterdir():
        if not d.name.isdigit():
            continue
        try:
            uid = d.stat().st_uid
            tasks = list((d / "task").iterdir())
        except OSError:
            continue
        for t in tasks:
            try:
                line = (t / "stat").read_bytes().decode("utf-8", "replace")
            except OSError:
                continue
            comm = line[line.index("(") + 1:line.rindex(")")]
            f = line[line.rindex(")") + 2:].split()
            out[(int(d.name), int(t.name))] = {"uid": uid, "ppid": int(f[1]), "comm": comm,
                                               "ticks": int(f[11]) + int(f[12]), "cpu": int(f[36])}
    return out


def _user(uid):
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def busy_threads(a, b, cpus, T_s, root_pid):
    """Explanation only: threads present in both scans that used CPU time in between and whose last
    CPU at either scan is in cpus. A thread in root_pid's process tree is listed with user "own":
    an unwaited descendant of ours still counts as load, and the void record should name it.
    [{pid, tid, user, comm, share, cpu}], share = fraction of one CPU over T_s."""
    ppid = {pid: t["ppid"] for (pid, _tid), t in {**a, **b}.items()}

    def ours(pid):
        seen = set()
        while pid in ppid and pid not in seen:
            if pid == root_pid:
                return True
            seen.add(pid)
            pid = ppid[pid]
        return pid == root_pid

    out = []
    for (pid, tid), p in b.items():
        q = a.get((pid, tid))
        if q is None or p["ticks"] <= q["ticks"]:
            continue
        if p["cpu"] in cpus or q["cpu"] in cpus:
            out.append({"pid": pid, "tid": tid, "user": "own" if ours(pid) else _user(p["uid"]), "comm": p["comm"],
                        "share": round((p["ticks"] - q["ticks"]) / (T_s * CLK_TCK), 3), "cpu": p["cpu"]})
    return out


def is_load_void(rc, reasons):
    """The kind of void that is retried: the harness exited 0 and every one of the void reasons
    (at least one) is a load reason."""
    return rc == 0 and bool(reasons) and all(x in LOAD_REASONS for x in reasons)


def void_outcome(r, guard):
    """LOAD_VOID or None for a run whose guard record has a void_reason. r is the harness result
    (None when load_before kept it from running). A harness that exited non-zero is a failure,
    not a load void."""
    return LOAD_VOID if is_load_void(getattr(r, "returncode", 0), [guard["void_reason"]]) else None


class _LoadVoid:
    """What run_one and run_baseline return for a run the load guard voided, as against None for
    any other failure. Falsy, so `if m` still means "no metrics"; a caller that retries tests
    `m is LOAD_VOID`."""
    def __bool__(self):
        return False

    def __repr__(self):
        return "LOAD_VOID"


LOAD_VOID = _LoadVoid()


def run_passes(jobs, run, emit):
    """Run jobs in order, then retry the ones voided for load in later passes, at most
    MAX_LOAD_RETRIES retries (MAX_LOAD_RETRIES + 1 attempts in all). run(job, retry) returns
    metrics, LOAD_VOID or None; emit(job, m, retry) is called when metrics come back, so a
    retried job's row comes after the rows of the pass it was voided in. A None is a failure of
    another kind and is not retried. Returns the jobs still void after the last attempt."""
    pending = list(jobs)
    for retry in range(MAX_LOAD_RETRIES + 1):
        voided = []
        for job in pending:
            m = run(job, retry)
            if m is LOAD_VOID:
                voided.append(job)
            elif m is not None:
                emit(job, m, retry)
        pending = voided
        if not pending:
            break
    return pending


def retry_inline(attempt):
    """attempt(retry) -> metrics, LOAD_VOID or None. Repeat while it returns LOAD_VOID, at most
    MAX_LOAD_RETRIES retries. Returns (last result, retries used); a result that is still
    LOAD_VOID is void for good."""
    for retry in range(MAX_LOAD_RETRIES + 1):
        m = attempt(retry)
        if m is not LOAD_VOID:
            return m, retry
    return m, MAX_LOAD_RETRIES


def _utc():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _append_record(recdir, what, tag, load_retry, outcome, start, end):
    path = Path(recdir) / RECORDS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    row = (start, end, what, tag, load_retry, outcome, *EMPTY_RECORD.values())
    with open(path, "a") as f:
        if f.tell() == 0:
            f.write("\t".join(RECORDS_HEAD) + "\n")
        f.write("\t".join(str(x) for x in row) + "\n")


def guarded(launch, recdir, what, tag="", load_retry=0, ok=None):
    """launch(), and one row in <recdir>/guard_records.tsv with its start and end time. Returns
    (launch's result, an empty record). The outcome is failed when launch raised (the exception is
    re-raised) or ok(result) is false, valid otherwise. launch must return only when everything it
    started has exited."""
    start = _utc()
    try:
        out = launch()
    except BaseException:
        _append_record(recdir, what, tag, load_retry, "failed", start, _utc())
        raise
    end = _utc()
    _append_record(recdir, what, tag, load_retry, "failed" if ok is not None and not ok(out) else "valid", start, end)
    return out, dict(EMPTY_RECORD)
