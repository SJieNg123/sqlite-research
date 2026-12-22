#!/usr/bin/env python3
"""LG1's quiet-machine snapshots for one calibration period (prereg/LG1.md, "Quiet-machine conditions").

  taskset -c 0-7,16-23 python3 tools/lg1_snapshots.py FB OUT

Before the start, every 10 minutes and after the end (when OUT/DONE appears), it writes
OUT/snapshots/<n>-<utc>.txt with `ps -eo user,pid,psr,pcpu,etime,comm --sort=-pcpu`,
/proc/loadavg and `who` (recorded only), and appends one line to OUT/snapshots.jsonl with
final_batch.quiet_conditions("b"): MemAvailable, PSI and the other users' share of one CPU on the
16 measurement CPUs over 10 s. LG1 makes MemAvailable and PSI conditions at the start only (the
runner checks them then); at every snapshot the condition of version b is the share < 0.05. When it
fails, this writes OUT/STOP with the reason, and the runner stops the period at the next invocation
boundary. It runs off the measurement CPUs (taskset above), so its own scans are not load there.
"""
import json
import subprocess
import sys
import time
from pathlib import Path

PERIOD_S = 600


def snapshot(F, out, n, tag):
    utc = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    d = out / "snapshots"
    d.mkdir(exist_ok=True)
    text = [f"tag {tag}", f"utc {utc}", "== loadavg", Path("/proc/loadavg").read_text().strip(), "== who",
            subprocess.run(["who"], capture_output=True, text=True).stdout.rstrip(),
            "== ps -eo user,pid,psr,pcpu,etime,comm --sort=-pcpu",
            subprocess.run(["ps", "-eo", "user,pid,psr,pcpu,etime,comm", "--sort=-pcpu"], capture_output=True, text=True).stdout.rstrip()]
    (d / f"{n:03d}-{utc}.txt").write_text("\n".join(text) + "\n")
    failed, rec = F.quiet_conditions("b")
    share_failed = [f for f in failed if f.startswith("other users")]
    with open(out / "snapshots.jsonl", "a") as f:
        f.write(json.dumps(dict(rec, n=n, tag=tag, failed_all=failed, condition_failed=share_failed)) + "\n")
    if share_failed and tag != "after":
        (out / "STOP").write_text(f"snapshot {n} ({rec['utc']}): {'; '.join(share_failed)}\n")
    return rec


def main():
    fb, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    sys.path[:0] = [str(fb / "scripts"), str(fb / "tools")]
    import final_batch as F
    while not out.is_dir():
        time.sleep(1)
    n, tag = 0, "before"
    while True:
        snapshot(F, out, n, tag)
        if tag == "after":
            return 0
        n, tag = n + 1, "every 10 min"
        deadline = time.time() + PERIOD_S
        while time.time() < deadline and not (out / "DONE").exists():
            time.sleep(5)
        if (out / "DONE").exists():
            tag = "after"


if __name__ == "__main__":
    sys.exit(main())
