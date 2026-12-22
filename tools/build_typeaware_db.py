#!/usr/bin/env python3
"""Build test_typeaware.db from the repository's test.db, the steps of
pipeline/preparation/layout_rewriter/LAYOUT_REWRITER.md: compile layout_rewriter.c, rewrite a copy
of test.db, apply the fix.sql it prints with Python's sqlite3, and require integrity_check "ok".

The input must be the test.db that git LFS holds (its sha256 is the LFS oid, in
config/final_batch_databases.json). The output is the database the final batch reads; the entry
script compares its sha256 with the same file before it starts.

  python3 tools/build_typeaware_db.py [--out PATH]    build; refuses to replace a file whose bytes differ
  python3 tools/build_typeaware_db.py --check [PATH]  compare PATH with the recorded sha256

Prints the sha256 and the versions that write the bytes (SQLite applies fix.sql; gcc builds the
rewriter, whose output does not depend on the compiler).
"""
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "pipeline/preparation/layout_rewriter/runs"
SRC = ROOT / "pipeline/preparation/layout_rewriter/layout_rewriter.c"
RECORD = ROOT / "config/final_batch_databases.json"
NAME = "pipeline/preparation/layout_rewriter/runs/test_typeaware.db"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def recorded():
    return json.loads(RECORD.read_text())["databases"]


def build(out):
    want_in = recorded()["pipeline/preparation/layout_rewriter/runs/test.db"]["sha256"]
    test_db = RUNS / "test.db"
    got_in = sha256(test_db)
    if got_in != want_in:
        sys.exit(f"{test_db}: sha256 {got_in} is not the LFS object {want_in} (run git lfs pull?)")
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        subprocess.run(["gcc", "-O2", "-Wall", "-o", str(t / "layout_rewriter"), str(SRC)], check=True)
        shutil.copyfile(test_db, t / "test.db")
        with open(t / "fix.sql", "wb") as fix:
            subprocess.run([str(t / "layout_rewriter"), str(t / "test.db"), str(t / "test_typeaware.db")],
                           stdout=fix, stderr=subprocess.DEVNULL, check=True)
        c = sqlite3.connect(t / "test_typeaware.db")
        c.executescript((t / "fix.sql").read_text())
        ok = c.execute("PRAGMA integrity_check;").fetchall()
        c.close()
        if ok != [("ok",)]:
            sys.exit(f"integrity_check: {ok}")
        digest = sha256(t / "test_typeaware.db")
        if out.exists() and sha256(out) != digest:
            sys.exit(f"{out} exists with other bytes; move it away first (built: {digest})")
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(t / "test_typeaware.db", out)
    gcc = subprocess.run(["gcc", "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    print(f"{out}\nsha256 {digest}\ninput test.db sha256 {got_in}\nsqlite {sqlite3.sqlite_version}\n{gcc}")
    return digest


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=ROOT / NAME)
    ap.add_argument("--check", nargs="?", const=ROOT / NAME, type=Path)
    a = ap.parse_args()
    if a.check:
        want, got = recorded()[NAME]["sha256"], sha256(a.check)
        print(f"{a.check}: sha256 {got} {'==' if got == want else '!='} recorded {want}")
        sys.exit(got != want)
    build(a.out)


if __name__ == "__main__":
    main()
