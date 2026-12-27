"""Load guard for the measurement CPUs, stdlib only.

scripts/bench_lock.sh pins every benchmark to the CPUs of its CPUS= line (8-15 here), but it
cannot keep other work off those cores. A run must not count if anything else loaded them before
or during it. This module measures that load, waits for it to clear before a run, and voids a run
that had it.

Measurement CPUs. Every logical CPU of the physical cores in the mask: each CPU of the CPUS= line
plus its SMT siblings from <sysfs>/cpuN/topology/thread_siblings_list. On this host that is 8-15
and 24-31, 16 CPUs. A task on a sibling shares the core's execution resources with a pinned run,
so it counts although the mask excludes it.

What is measured. The CPU time that something other than this process tree spent on those CPUs
over an interval, as two residuals in ms:

  residual_rq   = sum over the CPUs of field 7 of /proc/schedstat's cpuN line (run time, ns)
                  minus our own time
  residual_stat = sum over the CPUs of /proc/stat busy ticks (total - idle - iowait)
                  minus our own time

Our own time is utime + stime of getrusage(RUSAGE_SELF) and of RUSAGE_CHILDREN. bench_lock.sh
uses taskset, so python, drop-caches and the harness all run inside the mask and all of their time
is in the sums. Every other process counts, our own uid included. A child's time reaches
RUSAGE_CHILDREN only when it has been waited for, so a process that is still running when the
interval ends (a background warmer) reads as load.

Why both (scripts/probe_schedstat.out, measured on this host). The schedstat field is exact over
context switches, so it sees a burst of short-lived processes and a thread that moves between
CPUs, which a per-thread scan misses. But it is accumulated when a task leaves the CPU, so a task
that never leaves shows up only in jumps, up to about 190 ms late. /proc/stat sees such a task,
but only in 10 ms ticks, and many runs are shorter than a tick. Because of the lag a residual can
be negative. It is recorded as it is and never clamped.

Limits (config/load_guard.json), LG1's shape (i): each measure has its own a for the gate window
and for the span, and a b for the span. A gate window is over when a residual > a_gate_ms (the
window's length is fixed, window_s). A span of T seconds is over when a residual >
a_span_ms + b_ms_per_s * T. A measure over its limit means load. The file's "thresholds" is null or
{"rq": {"a_gate_ms", "a_span_ms", "b_ms_per_s"}, "stat": {...}} with exactly these keys, each a
finite JSON number >= 0; any other shape or value (the earlier {"a_ms", "b_ms_per_s"}, NaN,
Infinity, a string, a bool) is refused, and so is a file without "thresholds" or with a key twice. The thresholds are registered from
a calibration on a quiet machine (prereg/LG1.md). While "thresholds" is null the guard is in record
mode: it measures and records everything, never waits and never voids, and every record says
guard_mode=record. With numbers it says guard_mode=enforce.

Before the run, gate() takes one window of window_s. It is clear when both residuals are within
their gate limits for that window. Otherwise it polls every poll_s until waiting longer would pass
max_wait_s, and then the run is void with reason load_before and the harness is not run. max_wait_s
null means no limit (LG1-amend2 c): the gate polls until it clears, so the runner, and the batch
with it, waits there, nothing is voided load_before, and waited_s records how long it waited. While
it waits it writes a line ("gate waiting": since when, how long, the last window's residuals and
busy threads) when the wait starts and every STATUS_EVERY_S (300 s), and one when it ends, to stderr
and to the file $LOAD_GUARD_STATUS names (scripts/final_batch.py: the batch's log.tsv).

During the run, span() takes a sample when the harness and everything the run launched have
exited, and computes both residuals from the gate's last sample to that one. If either is over
its span limit for the span's length the run is void with reason load_during. The run happened. It
does not count.

Affinity. Our own time is subtracted from a sum over the measurement CPUs only, so a process of
ours that ran elsewhere would cancel foreign load there. In enforce mode Guard() therefore exits,
saying to run under scripts/bench_lock.sh, when os.sched_getaffinity(0) is not a subset of the
measurement CPUs. In record mode it does not exit and every record has affinity_ok = 1 or 0.

The per-thread scan of /proc/<pid>/task/<tid>/stat is kept only as an explanation. A void record
lists the threads of any uid that used CPU time between two scans and whose last CPU at either
scan is a measurement CPU. A thread in our own process tree (an unwaited descendant, which still
counts as load) is listed with user "own". The list never decides anything. The files are read as
bytes and decoded with errors="replace": the kernel cuts a thread name at 15 bytes, which can be
mid-character.

Where the runner runs. The runner stays on the 16 measurement CPUs, because its own time is
subtracted only from a sum over them, but off the harness's cores: pin_runner() moves it, right
after the bench-lock check, to the mask minus the harness's CPUs and their SMT siblings (here
{8, 9, 12-15} for a harness on CPU 10 and a helper on CPU 11). Otherwise the gate's /proc scans
(tens of ms) could land on the harness's CPU just before the harness starts. The harness pins
itself with sched_setaffinity and can leave the runner's set, so children (drop-caches,
systemd-run) inherit the narrower set and the harness still reaches its own CPU. Every record
has runner_cpus, read from the actual affinity.

A runner that starts a background process (cadence.py, cadence_ycsb.py) must kill it and wait for
it outside any span. Python reaps an unwaited Popen at the next Popen, and the dead process's CPU
time would then jump RUSAGE_CHILDREN inside that span and cancel real load.

Pressure record. Every Sample also holds the PSI of cpu, io and memory (some and full lines,
avg10 and total in us, from <proc>/pressure/<resource>) and MemAvailable in kB. "Before" is the
gate's last sample, "after" is the span's end sample, taken after the run's processes have exited
(so before record()'s own after window). They are columns psi_<resource>_<some|full>_<avg10|total>_
<before|after> and memavail_kb_<before|after>. They are a record only and never void a run. A load_before void
has no span, so its after fields are empty, and so are the fields of a resource whose
/proc/pressure file is missing. After a final batch, a report lists the runs whose memory or io
total grew between before and after.

Retries. A run voided load_before or load_during is retried, at most MAX_LOAD_RETRIES (3) times, so at
most 4 attempts; a void for another reason is not. What a load void is: is_load_void(rc, reasons),
a harness that exited 0 and a non-empty list of void reasons that are all load reasons. A void for
load plus another reason, or with a failed harness, is not retried. run_one and run_baseline return
LOAD_VOID for such a void (falsy, unlike None for any other failure). run_passes retries in later passes of
one invocation; retry_inline retries on the spot (aging, which has no pass structure). log_void
puts the retry number in the last column of load_void.tsv.

guard_records.tsv. guarded() appends one row to <recdir>/guard_records.tsv for every run that
launched the harness, whatever its outcome (valid, load_during, or failed: the launch raised or the
caller's ok() said the output is unusable): ts, what, tag, load_retry, outcome, then every
GUARD_FIELDS value, header written once. So the pressure record of a voided or failed run is not
lost with the metrics a runner drops. A load_before void launches nothing and stays in
load_void.tsv only. raw.csv and index.tsv keep their columns.

Record-only command (`python3 scripts/cpu_guard.py record --recdir D --tag T [--harness-cpu N ...] -- cmd ...`),
for a runner that is not a Python runner (scripts/run_r1.sh). It pins itself with pin_runner (the
--harness-cpu CPUs and their SMT siblings are left to the command), runs gate, the command and span,
appends one row to <D>/guard_records.tsv and exits with the command's exit code (128 + n for
signal n, 127 when it cannot be started). Whatever config/load_guard.json says, its Guard is in
record mode: it never waits and never voids, and the row says guard_mode=record. It must run under
scripts/bench_lock.sh, like the commands it wraps.

Cost per run: the gate window and record()'s "after" window, 2 * window_s (0.2 s by default),
plus two /proc scans per gate window (tens of ms each on this host) and one more scan for a
load_during void.
None of it is inside a timed section of the harness, but the scans after the gate's last sample
are inside the span, where they are subtracted as our own time.
"""
import argparse
import dataclasses
import json
import math
import os
import pwd
import resource
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_lock_held import cpu_list as _cpu_list, lock_cpus  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BENCH_LOCK = ROOT / "scripts" / "bench_lock.sh"
CONFIG = ROOT / "config" / "load_guard.json"
PROC = Path("/proc")
SYSFS = Path("/sys/devices/system/cpu")
CLK_TCK = os.sysconf("SC_CLK_TCK")
SCHEDSTAT_VERSIONS = (15, 16, 17)
MEASURES = ("rq", "stat")
PSI_RESOURCES = ("cpu", "io", "memory")
PSI_KINDS = ("some", "full")
PSI_FIELDS = tuple(f"psi_{r}_{k}_{m}_{when}" for m in ("avg10", "total") for r in PSI_RESOURCES
                   for k in PSI_KINDS for when in ("before", "after"))
GUARD_FIELDS = ("guard_mode", "affinity_ok", "runner_cpus", "load_before", "load_after",
                "cpu_util_before", "cpu_util_before_max", "cpu_util_after", "cpu_util_after_max",
                "window_ms", "res_before_rq_ms", "res_before_stat_ms",
                "span_ms", "res_during_rq_ms", "res_during_stat_ms", "waited_s", "void_reason", *PSI_FIELDS, "memavail_kb_before", "memavail_kb_after")
MAX_LOAD_RETRIES = 3
STATUS_ENV = "LOAD_GUARD_STATUS"   # a file the gate appends to while it waits (final_batch.launch: the batch's log.tsv)
STATUS_EVERY_S = 300
VOID_FILE = "load_void.tsv"
RECORDS_FILE = "guard_records.tsv"
LOAD_REASONS = ("load_before", "load_during")
SETTLE_S = 0.001


def measurement_cpus(lock_sh=BENCH_LOCK, sysfs=SYSFS):
    """The CPUs of bench_lock.sh's CPUS= line and their SMT siblings, sorted."""
    cpus = set()
    for n in sorted(lock_cpus(lock_sh)):
        siblings = (Path(sysfs) / f"cpu{n}" / "topology" / "thread_siblings_list").read_text()
        cpus.update(_cpu_list(siblings))
    return tuple(sorted(cpus))


def _cpu_ranges(cpus):
    """[8, 9, 12, 13, 14, 15] -> "8,9,12-15"."""
    out, cpus = [], sorted(cpus)
    while cpus:
        j = 1
        while j < len(cpus) and cpus[j] == cpus[j - 1] + 1:
            j += 1
        out.append(str(cpus[0]) if j == 1 else f"{cpus[0]}-{cpus[j - 1]}")
        cpus = cpus[j:]
    return ",".join(out)


def pin_runner(harness_cpus, affinity=os.sched_getaffinity, setaffinity=os.sched_setaffinity,
               lock_sh=BENCH_LOCK, sysfs=SYSFS):
    """Pin this process to (its affinity & measurement CPUs) - harness_cpus - their SMT siblings,
    and return that set. Negative entries of harness_cpus (YCSB's --cpu -1, no pin) are ignored.
    Exits when nothing is left; it never falls back to the wider set."""
    measured = set(measurement_cpus(lock_sh, sysfs))
    harness = {c for c in harness_cpus if c >= 0}
    drop = set(harness)
    for c in harness & measured:
        drop.update(_cpu_list((Path(sysfs) / f"cpu{c}" / "topology" / "thread_siblings_list").read_text()))
    target = (set(affinity(0)) & measured) - drop
    if not target:
        sys.exit(f"cpu_guard: no CPU is left for the runner: its affinity {sorted(affinity(0))} within the "
                 f"measurement CPUs {sorted(measured)} minus the harness CPUs {sorted(harness)} and "
                 f"their SMT siblings.")
    setaffinity(0, target)
    return target


@dataclass(frozen=True)
class Limits:
    a_gate_ms: float
    a_span_ms: float
    b_ms_per_s: float


LIMIT_KEYS = tuple(f.name for f in dataclasses.fields(Limits))


@dataclass(frozen=True)
class Config:
    window_s: float
    poll_s: float
    max_wait_s: float
    thresholds: dict | None   # {"rq": Limits, "stat": Limits}, None = record mode

    @property
    def mode(self):
        return "record" if self.thresholds is None else "enforce"

    def gate_over(self, res):
        """True when a gate window's residual is over its measure's a_gate. Never in record mode."""
        if self.thresholds is None:
            return False
        return any(getattr(res, f"{m}_ms") > self.thresholds[m].a_gate_ms for m in MEASURES)

    def span_over(self, res):
        """True when a span's residual is over a_span + b * T. Never in record mode."""
        if self.thresholds is None:
            return False
        return any(getattr(res, f"{m}_ms") > self.thresholds[m].a_span_ms + self.thresholds[m].b_ms_per_s * res.T_s
                   for m in MEASURES)


def _limit_value(v):
    """A limit is a JSON number (not a bool, not a string), finite and not negative."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0


def _no_duplicate_keys(pairs):
    keys = [k for k, _v in pairs]
    if len(keys) != len(set(keys)):
        raise SystemExit(f"cpu_guard: a key appears twice in the config: {sorted({k for k in keys if keys.count(k) > 1})}")
    return dict(pairs)


def load_config(path=CONFIG):
    d = json.loads(Path(path).read_text(), object_pairs_hook=_no_duplicate_keys)
    if "thresholds" not in d:
        raise SystemExit(f"cpu_guard: {path} has no \"thresholds\" (null for record mode)")
    th = d.pop("thresholds")
    if th is not None:
        if not isinstance(th, dict) or set(th) != set(MEASURES) or any(
                not isinstance(th[m], dict) or set(th[m]) != set(LIMIT_KEYS) or not all(map(_limit_value, th[m].values()))
                for m in MEASURES):
            raise SystemExit(f"cpu_guard: {path}: thresholds must be null or, for each of {list(MEASURES)}, exactly "
                             f"{list(LIMIT_KEYS)}, each a finite number >= 0 (LG1 shape (i)); got {json.dumps(th)}")
        th = {m: Limits(**{k: float(th[m][k]) for k in LIMIT_KEYS}) for m in MEASURES}
    if d.get("max_wait_s", 0) is None:
        d["max_wait_s"] = math.inf
    return Config(thresholds=th, **{k: float(v) for k, v in d.items()})


@dataclass(frozen=True)
class Sample:
    t_ns: int
    rq_ns: dict     # cpu -> run time, ns
    stat: dict      # cpu -> (busy ticks, total ticks)
    own_us: int     # utime + stime of this process and its waited-for children
    loadavg: str
    psi: dict = field(default_factory=dict)   # "cpu_some_avg10" -> "0.00", "cpu_some_total" -> "123", ...
    memavail_kb: str = ""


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


@dataclass(frozen=True)
class Residual:
    rq_ms: float
    stat_ms: float
    T_s: float


def residual(s0, s1):
    own_ms = (s1.own_us - s0.own_us) / 1e3
    rq = sum(s1.rq_ns[n] - s0.rq_ns[n] for n in s1.rq_ns) / 1e6
    busy = sum(s1.stat[n][0] - s0.stat[n][0] for n in s1.stat) * 1000 / CLK_TCK
    return Residual(rq - own_ms, busy - own_ms, (s1.t_ns - s0.t_ns) / 1e9)


def util(s0, s1):
    """(mean, max) busy fraction over the measurement CPUs between two samples."""
    fr = []
    for n in s1.stat:
        (b0, t0), (b1, t1) = s0.stat[n], s1.stat[n]
        fr.append((b1 - b0) / (t1 - t0) if t1 > t0 else 0.0)
    return round(sum(fr) / len(fr), 3), round(max(fr), 3)


def _loadavg(proc):
    return " ".join((proc / "loadavg").read_text().split()[:3])


def _per_cpu(text, cpus, parse):
    out = {}
    for line in text.splitlines():
        f = line.split()
        if f and f[0].startswith("cpu") and f[0][3:].isdigit() and int(f[0][3:]) in cpus:
            out[int(f[0][3:])] = parse(f)
    if set(out) != set(cpus):
        raise RuntimeError(f"cpu_guard: no line for CPUs {sorted(set(cpus) - set(out))}")
    return out


def _stat_ticks(f):
    v = [int(x) for x in f[1:9]]
    total = sum(v)
    return total - v[3] - v[4], total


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


def _category(t, scan):
    """own (our run's tree), root, system (uid < 1000) or other user: a status line names no user."""
    if t["user"] == "own":
        return "own"
    uid = scan.get((t["pid"], t["tid"]), {}).get("uid", -1)
    return "root" if uid == 0 else "system" if 0 < uid < 1000 else "other user"


def _clean(comm):
    """A comm with no control character, tab, ";" or ":", so a status line stays one line of fields."""
    return "".join(" " if ord(ch) < 32 or ch in ";:\x7f" else ch for ch in comm)


def fmt_threads(threads):
    return ";".join(f"{o['pid']}/{o['tid']}:{o['user']}:{o['comm']}:{o['share']}:{o['cpu']}" for o in threads)


@dataclass(frozen=True)
class Gate:
    clear: bool
    waited_s: float
    s0: Sample        # the last window
    s1: Sample
    res: Residual
    threads: list
    scan: dict        # the thread scan at s1, the base of a load_during explanation


@dataclass(frozen=True)
class Span:
    res: Residual
    over: bool
    threads: list
    end: Sample | None = None   # the sample the span ended at, after the run's processes exited


def _pressure_fields(s, when):
    """psi_*_<when> and memavail_kb_<when> of one sample. Only a record, never a reason to void."""
    f = {f"memavail_kb_{when}": s.memavail_kb}
    for r in PSI_RESOURCES:
        for k in PSI_KINDS:
            for m in ("avg10", "total"):
                f[f"psi_{r}_{k}_{m}_{when}"] = s.psi.get(f"{r}_{k}_{m}", "")
    return f


class Guard:
    def __init__(self, cfg=None, proc=PROC, sysfs=SYSFS, lock_sh=BENCH_LOCK, sleep=time.sleep,
                 clock_ns=time.monotonic_ns, getrusage=resource.getrusage, root_pid=None,
                 affinity=os.sched_getaffinity, status_path=None):
        self.cfg = cfg or load_config()
        self.status_path = status_path if status_path is not None else os.environ.get("LOAD_GUARD_STATUS")
        self.proc = Path(proc)
        self.cpus = measurement_cpus(lock_sh, sysfs)
        self.sleep, self.clock_ns, self.getrusage = sleep, clock_ns, getrusage
        self.root_pid = os.getpid() if root_pid is None else root_pid
        self.affinity = affinity
        self.affinity_ok = set(affinity(0)) <= set(self.cpus)
        if self.cfg.mode == "enforce" and not self.affinity_ok:
            sys.exit(f"cpu_guard: this process may run on CPUs {sorted(set(affinity(0)) - set(self.cpus))} "
                     f"outside the measurement CPUs {list(self.cpus)}; our own time there would be "
                     f"subtracted from load on the measurement CPUs. Run under scripts/bench_lock.sh.")

    def sample(self):
        text = (self.proc / "schedstat").read_text()
        version = int(text.split(None, 2)[1])
        if version not in SCHEDSTAT_VERSIONS:
            raise RuntimeError(f"cpu_guard: /proc/schedstat version {version}, field 7 is known for {SCHEDSTAT_VERSIONS}")
        own = 0.0
        for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN):
            ru = self.getrusage(who)
            own += ru.ru_utime + ru.ru_stime
        return Sample(t_ns=self.clock_ns(),
                      rq_ns=_per_cpu(text, self.cpus, lambda f: int(f[7])),
                      stat=_per_cpu((self.proc / "stat").read_text(), self.cpus, _stat_ticks),
                      own_us=round(own * 1e6), loadavg=_loadavg(self.proc),
                      psi=_pressure(self.proc), memavail_kb=_memavail_kb(self.proc))

    def _window(self):
        a = _scan(self.proc)
        # The scan's CPU time is in getrusage at once but reaches the schedstat field only when
        # this process leaves the CPU. Leaving it here keeps that time out of the window, where
        # it read as 38 ms of load in a 100 ms window on this host.
        self.sleep(SETTLE_S)
        s0 = self.sample()
        self.sleep(self.cfg.window_s)
        s1 = self.sample()
        b = _scan(self.proc)
        res = residual(s0, s1)
        return s0, s1, res, busy_threads(a, b, self.cpus, res.T_s, self.root_pid), b

    def gate(self):
        """One window; while a residual is over its limit, poll every poll_s until waiting poll_s
        more would pass max_wait_s (then clear=False). waited_s counts from the end of the first
        window, so a clear machine reports 0."""
        cfg = self.cfg
        w = self._window()
        t0 = self.clock_ns()

        def waited():
            return (self.clock_ns() - t0) / 1e9
        since, next_at = None, 0.0
        try:
            while cfg.gate_over(w[2]) and waited() + cfg.poll_s <= cfg.max_wait_s:
                if waited() >= next_at:
                    since = since or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                    self.status("gate waiting", since, waited(), w)
                    next_at = (waited() // STATUS_EVERY_S + 1) * STATUS_EVERY_S
                self.sleep(cfg.poll_s)
                w = self._window()
        except BaseException:
            if since is not None:
                self.status("gate interrupted", since, waited(), w)
            raise
        if since is not None:
            self.status("gate clear" if not cfg.gate_over(w[2]) else "gate gave up", since, waited(), w)
        s0, s1, res, threads, scan = w
        return Gate(not cfg.gate_over(res), round(waited(), 1), s0, s1, res, threads, scan)

    def status(self, what, since, waited_s, w):
        """While the gate waits: a line when it starts, every STATUS_EVERY_S, and when it ends (or
        is interrupted by an exception), to stderr and to status_path, so that an operator sees a
        batch that waits and not one that hangs. The load is the last window's residuals and its
        busy threads, each as pid/tid:category:comm:share:cpu with no user name (the file is the
        batch's log.tsv). A status file that cannot be written only warns: the line is for the
        operator and must not change the run."""
        res, scan = w[2], w[4]
        threads = ";".join(f"{t['pid']}/{t['tid']}:{_category(t, scan)}:{_clean(t['comm'])}:{t['share']}:{t['cpu']}"
                           for t in sorted(w[3], key=lambda t: -t["share"])[:5])
        fields = [time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), what, f"since={since}", f"waited_s={waited_s:.0f}",
                  f"rq_ms={res.rq_ms:.1f}", f"stat_ms={res.stat_ms:.1f}", f"window_s={res.T_s:.2f}", f"pid={os.getpid()}",
                  f"threads={threads}"]
        line = "\t".join(fields) + "\n"
        sys.stderr.write("  " + line)
        if self.status_path:
            try:
                with open(self.status_path, "a") as f:
                    f.write(line)
            except OSError as e:
                sys.stderr.write(f"  cpu_guard: the status file {self.status_path} could not be written: {e}\n")

    def span(self, g):
        """Call when the harness and everything the run launched have exited. The residuals run
        from the gate's last sample to now."""
        end = self.sample()
        res = residual(g.s1, end)
        over = self.cfg.span_over(res)
        threads = busy_threads(g.scan, _scan(self.proc), self.cpus, res.T_s, self.root_pid) if over else []
        return Span(res, over, threads, end)

    def record(self, g, sp=None):
        """GUARD_FIELDS as strings. "before" is the gate's last window. With sp (the run ran) it
        takes a fresh "after" window of window_s now. Without sp there is no span and no after
        window. void_reason is load_before when the gate did not clear, load_during when the span
        is over, and empty otherwise."""
        f = dict.fromkeys(GUARD_FIELDS, "")
        mb, xb = util(g.s0, g.s1)
        f.update(guard_mode=self.cfg.mode, affinity_ok="1" if self.affinity_ok else "0",
                 runner_cpus=_cpu_ranges(self.affinity(0)), load_before=g.s1.loadavg,
                 cpu_util_before=f"{mb:.3f}", cpu_util_before_max=f"{xb:.3f}",
                 window_ms=f"{g.res.T_s * 1e3:.1f}", res_before_rq_ms=f"{g.res.rq_ms:.3f}",
                 res_before_stat_ms=f"{g.res.stat_ms:.3f}", waited_s=f"{g.waited_s:.1f}")
        f.update(_pressure_fields(g.s1, "before"))
        if sp is None:
            f["void_reason"] = "" if g.clear else "load_before"
            return f
        a0 = self.sample()
        self.sleep(self.cfg.window_s)
        a1 = self.sample()
        ma, xa = util(a0, a1)
        f.update(load_after=a1.loadavg, cpu_util_after=f"{ma:.3f}", cpu_util_after_max=f"{xa:.3f}",
                 span_ms=f"{sp.res.T_s * 1e3:.1f}", res_during_rq_ms=f"{sp.res.rq_ms:.3f}",
                 res_during_stat_ms=f"{sp.res.stat_ms:.3f}",
                 void_reason="load_during" if sp.over else "")
        f.update(_pressure_fields(sp.end, "after"))
        return f


_default = None


def default():
    global _default
    if _default is None:
        _default = Guard()
    return _default


def gate():
    return default().gate()


def span(g):
    return default().span(g)


def record(g, sp=None):
    return default().record(g, sp)


def log_void(recdir, what, tag, reason, g, sp=None, load_retry=0):
    """Append one line to <recdir>/load_void.tsv and to stderr:
    ts, what, tag, reason, waited_s, residual_rq_ms, residual_stat_ms, explanation threads,
    load_retry (0 for the first attempt of a run, 1..MAX_LOAD_RETRIES for a retry).
    The residuals and threads are the span's for load_during, the gate's last window otherwise."""
    res, threads = (sp.res, sp.threads) if sp is not None else (g.res, g.threads)
    Path(recdir).mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(Path(recdir) / VOID_FILE, "a") as f:
        f.write(f"{ts}\t{what}\t{tag}\t{reason}\t{g.waited_s}\t{res.rq_ms:.3f}\t{res.stat_ms:.3f}\t{fmt_threads(threads)}\t{load_retry}\n")
    sys.stderr.write(f"  VOID {what} {tag} (retry {load_retry}): {reason}, residual rq {res.rq_ms:.1f} ms stat {res.stat_ms:.1f} ms "
                     f"over {res.T_s:.3f} s, waited {g.waited_s}s ({fmt_threads(threads)})\n")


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


def _append_record(recdir, what, tag, load_retry, outcome, rec):
    path = Path(recdir) / RECORDS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    head = ("ts", "what", "tag", "load_retry", "outcome", *GUARD_FIELDS)
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    row = (ts, what, tag, load_retry, outcome, *(rec[k] for k in GUARD_FIELDS))
    with open(path, "a") as f:
        if f.tell() == 0:
            f.write("\t".join(head) + "\n")
        f.write("\t".join(str(x) for x in row) + "\n")


def guarded(launch, recdir, what, tag="", load_retry=0, ok=None):
    """gate, launch(), span, record. Returns (launch's result, record). A void run is logged with
    log_void and its record has a void_reason. For load_before launch is not called and the
    result is None. launch must return only when everything it started has exited. Every launch
    leaves a row in <recdir>/guard_records.tsv: outcome load_during for a void, failed when launch
    raised (the exception is re-raised) or ok(result) is false, valid otherwise. ok is the
    caller's test that the harness output is usable."""
    g = gate()
    if not g.clear:
        log_void(recdir, what, tag, "load_before", g, load_retry=load_retry)
        return None, record(g)
    try:
        out = launch()
    except BaseException:
        _append_record(recdir, what, tag, load_retry, "failed", record(g, span(g)))
        raise
    sp = span(g)
    if sp.over:
        log_void(recdir, what, tag, "load_during", g, sp, load_retry)
    rec = record(g, sp)
    outcome = "load_during" if sp.over else "failed" if ok is not None and not ok(out) else "valid"
    _append_record(recdir, what, tag, load_retry, outcome, rec)
    return out, rec


BENCH_LOCK_FD = 9   # scripts/bench_lock.sh holds the lock on fd 9


def record_main(argv, guard=None, pin=None, require=None):
    """The `record` command. guard, pin and require are for tests; by default the guard is built
    after pinning, in record mode, from the window of config/load_guard.json. Once the command has
    run, its exit code is what this returns: a guard failure after that (its row cannot be written)
    is reported on stderr and does not turn the run into a failure."""
    global _default
    args, cmd = (argv[:argv.index("--")], argv[argv.index("--") + 1:]) if "--" in argv else (argv, [])
    ap = argparse.ArgumentParser(prog="cpu_guard.py record", usage="%(prog)s --recdir D --tag T [--harness-cpu N ...] -- command ...")
    ap.add_argument("--recdir", required=True)
    ap.add_argument("--tag", default="")
    ap.add_argument("--harness-cpu", type=int, action="append", default=[])
    a = ap.parse_args(args)
    if not cmd:
        ap.error("no command after --")
    if require is None:
        from bench_lock_held import require_bench_lock as require
    require("cpu_guard.py record")
    (pin or pin_runner)(set(a.harness_cpu))
    _default = guard or Guard(dataclasses.replace(load_config(), thresholds=None))
    done = []

    def launch():
        try:
            # fd 9 is the bench lock: the command holds it too, as it did when bash started it.
            rc = subprocess.run(cmd, pass_fds=_open_fds(BENCH_LOCK_FD)).returncode
        except OSError as e:
            sys.stderr.write(f"cpu_guard: cannot start {cmd[0]}: {e}\n")
            rc = 127
        done.append(rc)
        return rc
    try:
        guarded(launch, a.recdir, "record", a.tag, ok=lambda rc: rc == 0)
    except Exception as e:
        if not done:
            raise
        sys.stderr.write(f"cpu_guard: the command ran, but its guard row was not written: {e}\n")
    rc = done[0]
    return 128 - rc if rc < 0 else rc


def _open_fds(*fds):
    """The fds of fds that are open."""
    out = []
    for fd in fds:
        try:
            os.fstat(fd)
        except OSError:
            continue
        out.append(fd)
    return tuple(out)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] != "record":
        sys.exit("usage: cpu_guard.py record --recdir D --tag T [--harness-cpu N ...] -- command ...")
    sys.exit(record_main(sys.argv[2:]))
