"""Check and file the Lambda hint-cap records (hintcap.py), and apply prereg/HC1.md's rule.

  python3 -I deployment/lambda/r2/hintcap_ingest.py summarize FILE.json...
      print what each record shows; writes nothing (used on local runs too)
  python3 -I deployment/lambda/r2/hintcap_ingest.py ingest INBOX ZIP CODE_SHA256 YYYYMMDD [--write]
      INBOX holds what came back from CloudShell (RUNBOOK-hintcap.md, step e). Refuses unless every
      check passes; with --write, creates results/<date>-<sha>-<hash>/ (results_dir.py) and copies
      the records into it with summary.json and summary.txt. Never overwrites a directory.

Residency only: a probe of 0 read_bytes is a resident page (or block), > 0 a miss.
"""
import hashlib
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import results_dir  # noqa: E402

STORAGES = ("package", "tmp")
MEMS = (128, 256)
KS = (0, 1, 8, 32, 64, 128)
STARTS = ("aligned", "cross")
ACCOUNT = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")
TIME_KEY = re.compile(r"(^|_)(ns|us|ms|sec|secs|seconds|time|times|duration|elapsed|latency|clock|t0|wall)($|_)", re.I)


def time_keys(obj, path=""):
    """Every key anywhere in obj that names a time quantity."""
    found = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if TIME_KEY.search(k):
                found.append(path + "/" + k)
            found += time_keys(v, path + "/" + k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            found += time_keys(v, f"{path}[{i}]")
    return found


def trial_summary(storage, t):
    """What one trial delivered. tmp counts pages, package counts 128 KB blocks."""
    k, probes = t["k"], t["probes"]
    if storage == "tmp":
        res = {rel for rel, rb in probes if rb == 0}
        in_range = [rel for rel, _ in probes if 0 <= rel < k]
        prefix = 0
        while prefix < k and prefix in res:
            prefix += 1
        return {"unit": "page", "covered": len(in_range), "resident": sum(r in res for r in in_range),
                "resident_prefix": prefix, "full": bool(k) and prefix == k,
                "resident_before": sum(r < 0 for r in res), "resident_after": sum(r >= k for r in res)}
    blocks = sorted(probes)   # one [rel page, read_bytes] per block; rel in [0, k) for blocks the range overlaps
    over = [rb == 0 for rel, rb in blocks if 0 <= rel < k]
    prefix = 0
    while prefix < len(over) and over[prefix]:
        prefix += 1
    return {"unit": "block", "covered": len(over), "resident": sum(over), "resident_prefix": prefix,
            "full": bool(k) and prefix == len(over),
            "resident_before": sum(rb == 0 for rel, rb in blocks if rel < 0),
            "resident_after": sum(rb == 0 for rel, rb in blocks if rel >= k)}


def summarize(rec):
    """Per-record verdict under prereg/HC1.md: valid?, and the largest k fully delivered every time."""
    storage = rec.get("storage")
    problems = []
    if rec.get("error"):
        problems.append(f"error: {rec['error']}")
    if not rec.get("controls", {}).get("usable"):
        problems.append("read_bytes controls not usable (first read > 0, re-read == 0 failed)")
    trials = rec.get("trials", [])
    rows = []
    for t in trials:
        s = trial_summary(storage, t)
        if t["k"] == 0 and any(rb == 0 for _, rb in t["probes"]):
            problems.append(f"k=0 control rep {t['rep']} {t['start']}: a probe found a page resident with no hint")
        if t["k"] and t["accepted"] != 1:
            problems.append(f"k={t['k']} rep {t['rep']} {t['start']}: madvise refused the range")
        rows.append({"k": t["k"], "start": t["start"], "rep": t["rep"], **s})
    counts = {(k, w): sum(r["k"] == k and r["start"] == w for r in rows) for k in KS for w in STARTS}
    if any(n == 0 for n in counts.values()):
        problems.append("missing trials: " + ", ".join(f"k={k} {w}" for (k, w), n in counts.items() if n == 0))
    max_full_k = 0
    for k in KS[1:]:
        if all(r["full"] for r in rows if r["k"] == k):
            max_full_k = k
        else:
            break
    by_k = {}
    for k in KS[1:]:
        rk = [r for r in rows if r["k"] == k]
        by_k[k] = {w: {"full": sum(r["full"] for r in rk if r["start"] == w),
                       "trials": sum(r["start"] == w for r in rk),
                       "resident_prefix": sorted({r["resident_prefix"] for r in rk if r["start"] == w}),
                       "covered": sorted({r["covered"] for r in rk if r["start"] == w}),
                       "resident_after": sorted({r["resident_after"] for r in rk if r["start"] == w})}
                   for w in STARTS}
    return {"storage": storage, "mem_mb": rec.get("mem_mb"), "valid": not problems, "problems": problems,
            "unit": "block" if storage == "package" else "page", "max_full_k": max_full_k, "by_k": by_k,
            "read_ahead_kb": rec.get("environment", {}).get("read_ahead_kb"),
            "mount": rec.get("environment", {}).get("mount"), "libc": rec.get("environment", {}).get("libc"),
            "trials": rows}


def recommend(summaries):
    """prereg/HC1.md: chunk_pages = the smallest max_full_k over all valid records, if all 4 are valid."""
    if len(summaries) != len(STORAGES) * len(MEMS) or not all(s["valid"] for s in summaries):
        return None
    return min(s["max_full_k"] for s in summaries)


def text(summaries, rec_k):
    out = []
    for s in summaries:
        out.append(f"{s['storage']} m{s['mem_mb']}: valid={s['valid']} unit={s['unit']} max_full_k={s['max_full_k']}"
                   f" mount={s['mount']} read_ahead_kb={s['read_ahead_kb']} libc={s['libc']}")
        out += [f"  problem: {p}" for p in s["problems"]]
        for k, v in s["by_k"].items():
            out.append(f"  k={k:<3} " + "  ".join(
                f"{w}: full {x['full']}/{x['trials']} prefix {x['resident_prefix']} of {x['covered']} {s['unit']}s,"
                f" after {x['resident_after']}" for w, x in v.items()))
    out.append(f"chunk_pages for Lambda (prereg/HC1.md): {rec_k if rec_k is not None else 'no recommendation'}")
    return "\n".join(out) + "\n"


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def ingest(inbox, zip_path, code_sha, date, write):
    name, config = results_dir.describe(zip_path, code_sha, date)   # refuses a zip that is not CODE_SHA256
    git_head = config.split()[1]
    import zipfile
    with zipfile.ZipFile(zip_path) as z:
        manifest_sha = hashlib.sha256(z.read("MANIFEST.txt")).hexdigest()
        if "kind        hintcap" not in z.read("MANIFEST.txt").decode():
            raise SystemExit(f"{zip_path} is not a hintcap package")
    problems, summaries, files = [], [], []
    for s in STORAGES:
        for m in MEMS:
            p = os.path.join(inbox, f"hintcap_{s}_m{m}.json")
            if not os.path.exists(p):
                problems.append(f"missing {p}")
                continue
            files.append(p)
            rec = json.load(open(p))
            if "errorMessage" in rec:
                problems.append(f"{p}: Lambda error {rec.get('errorType')}: {rec['errorMessage']}")
                continue
            for key, want in (("storage", s), ("mem_mb", m), ("invocation", 1), ("schema", 1),
                              ("function", f"hintcap-{s}-m{m}")):
                if rec.get(key) != want:
                    problems.append(f"{p}: {key} is {rec.get(key)!r}, not {want!r}")
            if rec.get("manifest") != {"sha256": manifest_sha, "git_head": git_head}:
                problems.append(f"{p}: manifest {rec.get('manifest')} is not the package's ({manifest_sha}, {git_head})")
            if time_keys(rec):
                problems.append(f"{p}: time fields {time_keys(rec)[:5]}")
            summaries.append(summarize(rec))
    codesha = os.path.join(inbox, "codesha_hintcap.txt")
    if not os.path.exists(codesha):
        problems.append(f"missing {codesha}")
    else:
        files.append(codesha)
        lines = open(codesha).read().splitlines()
        if any(l.startswith("!!!") for l in lines):
            problems.append(f"{codesha} reports a mismatch")
        for s in STORAGES:
            for m in MEMS:
                want = f"hintcap-{s}-m{m} CodeSha256 expected={code_sha} zip={code_sha} deployed={code_sha}"
                if want not in lines:
                    problems.append(f"{codesha}: no line '{want}'")
    manual = os.path.join(inbox, "codesha_manual.txt")   # RUNBOOK step c, by hand before teardown
    if not os.path.exists(manual):
        problems.append(f"missing {manual}")
    else:
        files.append(manual)
        got = sorted(tuple(l.split()) for l in open(manual).read().splitlines() if l.strip())
        want = sorted((f"hintcap-{s}-m{m}", code_sha) for s in STORAGES for m in MEMS)
        if got != want:
            problems.append(f"{manual}: {got} is not {want}")
    teardowns = sorted(f for f in os.listdir(inbox) if re.fullmatch(r"teardown_\d{8}T\d{6}Z\.txt", f))
    if not teardowns:
        problems.append("missing teardown_<utc>.txt")
    else:
        files += [os.path.join(inbox, f) for f in teardowns]
        last = open(os.path.join(inbox, teardowns[-1])).read()
        if "left: 0 log groups, 0 functions" not in last:
            problems.append(f"{teardowns[-1]} does not say 'left: 0 log groups, 0 functions'")
    rec_k = recommend(summaries)
    report = text(summaries, rec_k)
    sys.stdout.write(report)
    if problems:
        print("\n".join(["REFUSED:"] + problems))
        return 1
    print(name)
    if write:
        out = os.path.join(results_dir.ROOT, name)
        os.makedirs(out, exist_ok=False)
        with open(os.path.join(out, "config.txt"), "w") as f:
            f.write(config)
        redacted = {}
        for p in files:
            if os.path.basename(p).startswith("teardown_"):   # the repo is public: no AWS account id
                with open(p) as f:
                    body = ACCOUNT.sub("<account>", f.read())
                with open(os.path.join(out, os.path.basename(p)), "w") as f:
                    f.write(body)
                redacted[os.path.basename(p)] = hashlib.sha256(body.encode()).hexdigest()
            else:
                shutil.copy2(p, out)
        with open(os.path.join(out, "summary.json"), "w") as f:
            json.dump({"chunk_pages_lambda": rec_k, "rule": "prereg/HC1.md",
                       "files": {os.path.basename(p): sha256(p) for p in files},
                       "redacted_copies": redacted,
                       "records": summaries}, f, indent=1)
        with open(os.path.join(out, "summary.txt"), "w") as f:
            f.write(report)
    return 0


def main(argv):
    if argv[:1] == ["summarize"] and len(argv) > 1:
        sums = [summarize(json.load(open(p))) for p in argv[1:]]
        sys.stdout.write(text(sums, recommend(sums)))
        return 0
    if argv[:1] == ["ingest"] and len(argv) in (5, 6):
        return ingest(*argv[1:5], write=argv[5:] == ["--write"])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
