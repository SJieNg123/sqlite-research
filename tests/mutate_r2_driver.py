"""Apply each mutation of deployment/lambda/r2/driver.py or build_gate.py, run tests.test_r2_driver,
restore. Every mutation must make the tests fail. Run from the repo root: python3 -I tests/mutate_r2_driver.py"""
import os
import subprocess
import sys

D = "deployment/lambda/r2/driver.py"
G = "deployment/lambda/r2/build_gate.py"
MUT = {
    "m is not 100": (D, "M_MAX = 100 ", "M_MAX = 10 "),
    "chunks are not 32 pages": (D, "CHUNK_PAGES = 32 ", "CHUNK_PAGES = 16 "),
    "the baseline carries a hint": (D, 'NO_PLAN = {"fg": None, "fg_hint": None,', 'NO_PLAN = {"fg": "Skel", "fg_hint": "perpage",'),
    "Dump-N's serial arm is missing": (D, 'for s in ("Skel", "Skel+10", "Dump-N", "Dump")]', 'for s in ("Skel", "Skel+10", "Dump")]'),
    "the chunked arm is perpage": (D, '("Dump serial-chunked", {"fg": "Dump", "fg_hint": "chunked"})', '("Dump serial-chunked", {"fg": "Dump", "fg_hint": "perpage"})'),
    "hybrid starts during init": (D, '"bg_start": "request"}),', '"bg_start": "init"}),'),
    "hybrid's background set is Dump": (D, '"bg": "Dump-Skel"', '"bg": "Dump"'),
    "the Skel lead arm is missing": (D, 'LEAD_PLANS = ("Dump", "Skel")', 'LEAD_PLANS = ("Dump",)'),
    "the lead is in ms, not us": (D, "us = round(L * 1000)", "us = round(L)"),
    "L = 0 is sent from init": (D, '"init" if us else "request"', '"init"'),
    "the grid ignores the memory size": (D, "/m{f['mem']}/", "/m128/"),
    "package is looked up as tmp": (D, 'GRID_STORAGE = {"package": "squashfs"', 'GRID_STORAGE = {"package": "tmp"'),
    "lead arms send perpage": (D, '{"bg": plan, "bg_hint": "chunked",', '{"bg": plan, "bg_hint": "perpage",'),
    "the baseline always runs first": (D, "                if s not in ab:\n                    arms.reverse()\n", ""),
    "one AB draw for every stratum": (D, "            ab = set(rng.sample(list(SEEDS), len(SEEDS) // 2))\n", ""),
    "pairs are not shuffled": (D, "    rng.shuffle(pairs)\n", ""),
    "the pair id leaves out the arm": (D, 'pair_id = f"{function_name(prefix, f)}|{w}|{s}|{arm}|{prag}|{rep}"', 'pair_id = f"{function_name(prefix, f)}|{w}|{s}|x|{prag}|{rep}"'),
    "only one pragma set": (D, "ARMS + lead_arms(grid, f, w), PRAGMAS, range(reps)", "ARMS + lead_arms(grid, f, w), PRAGMAS[:1], range(reps)"),
    "gate: predictions not checked for Lambda": (G, 'if not any(isinstance(x, dict) and x.get("platform") == "lambda" for x in records):', "if False:"),
    "gate: a missing prediction file passes": (G, "    if r.returncode:\n        raise SystemExit(\"HEAD has no predictions", "    if False:\n        raise SystemExit(\"HEAD has no predictions"),
    "gate: an unregistered prereg passes": (G, '        if "未登記" in text:', "        if False:"),
    "gate: two pins pass": (G, "if len(pins) != 1:", "if not pins:"),
    "gate: no pin passes": (G, "if len(pins) != 1:", "if len(pins) > 1:"),
    "gate: working-tree bytes are not compared": (G, "        if here != _blob(root, pin, path):", "        if False:"),
    "gate: make_bundle.py is not compared": (G, 'f"{R2}/make_bundle.py", ', ""),
    "gate: predictions are not tied to the grid's source": (G, "    if r.stdout != _blob(root, grid_rev, \"predictions/heldout.json\"):", "    if False:"),
    "gate: prereg names are split on whitespace": (G, '"-z", "--name-only", "HEAD", "--", "prereg").stdout.decode().split("\\0")', '"--name-only", "HEAD", "--", "prereg").stdout.decode().split()'),
    "gate: staged code is not checked": (G, '            raise SystemExit(f"staged {name} is not', '            pass  # raise SystemExit(f"staged {name} is not'),
    "gate: bundle sources are not checked": (G, "        if sha != _content_sha256(_blob(root, pin, path)):", "        if False:"),
    "gate: the staged database is not checked": (G, "    if bundle[\"db\"][\"sha256\"] != want or", "    if False and"),
    "gate: an LFS pointer is hashed as a blob": (G, "    m = LFS_OID.search(blob) if blob.startswith", "    m = None and LFS_OID.search(blob) if blob.startswith"),
    "run: the schedule is not checked": (D, "    if sched != registered_schedule():", "    if False:"),
    "the registered seed is another": (D, '"seed": 20261221,', '"seed": 20261222,'),
    "the grid's hash is not recorded": (D, '    sched["lead_grid_sha256"] = hashlib.sha256(raw).hexdigest()\n', ""),
    "rows carry no start time": (D, "row = dict(entry, utc_start=utc_start, client_rtt_us=rtt_us,", "row = dict(entry, client_rtt_us=rtt_us,"),
    "gate: deploy.sh is not compared": (G, ',\n                f"{R2}/deploy.sh")', ")"),
    "gate: a handler file missing from the working tree passes": (G, "        except OSError:\n            raise SystemExit(f\"{path} is missing", "        except OSError:\n            continue\n            raise SystemExit(f\"{path} is missing"),
}


def tests():
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, "-m", "unittest", "tests.test_r2_driver"], capture_output=True, text=True, env=env)


def main():
    if tests().returncode != 0:
        sys.exit("the tests fail without any mutation, so a failure under a mutation would prove nothing")
    missed = 0
    for name, (path, old, new) in MUT.items():
        orig = open(path).read()
        assert orig.count(old) == 1, (name, orig.count(old))
        try:
            open(path, "w").write(orig.replace(old, new))
            r = tests()
        finally:
            open(path, "w").write(orig)
        tail = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else ""
        missed += r.returncode == 0
        print(f"{'MISSED' if r.returncode == 0 else 'caught'}  {name}: {tail}")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
