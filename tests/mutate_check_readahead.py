"""Apply each mutation of scripts/check_readahead.py, run tests.test_check_readahead, restore.
Every mutation must make the tests fail. Run from the repo root: python3 -I tests/mutate_check_readahead.py"""
import os
import subprocess
import sys

S = "scripts/check_readahead.py"
MUT = {
    "the readahead call is skipped":
        (S, "ret = readahead(fd, offset, length)", "ret = 0"),
    "the cache is not dropped":
        (S, "os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)", "pass"),
    "the readahead range is shifted":
        (S, "ret = readahead(fd, offset, length)", "ret = readahead(fd, offset, length // 2)"),
    "the count includes non-resident pages":
        (S, "return sum(b & 1 for b in vec.raw)", "return len(vec.raw)"),
    "the record is not appended":
        (S, '        f.write(line + "\\n")', "        pass"),
    "the bench lock is not required":
        (S, '    require_bench_lock("check_readahead.py")\n', ""),
    "a failed system call is ignored":
        (S, "_check(ret, \"readahead\")", "pass"),
    "the 1 s count is not taken":
        (S, "for d in delays_ms:\n                time.sleep", "for d in delays_ms[:1]:\n                time.sleep"),
    "a file that does not drop is measured":
        (S, "            if cold:\n                raise NotCold", "            if False:\n                raise NotCold"),
    "pages_requested ignores where the range starts":
        (S, "requested = (end - 1) // page - offset // page + 1", "requested = (end - offset + page - 1) // page"),
    "pages_requested is not cut at the end of the file":
        (S, "end = min(offset + length, st.st_size)", "end = offset + length"),
    "a negative offset is accepted":
        (S, "if not 0 <= offset < st.st_size or length <= 0:", "if not offset < st.st_size or length <= 0:"),
    "an empty range is accepted":
        (S, "if not 0 <= offset < st.st_size or length <= 0:", "if not 0 <= offset < st.st_size or length < 0:"),
}


def tests():
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, "-m", "unittest", "tests.test_check_readahead"], capture_output=True, text=True, env=env)


def main():
    if tests().returncode != 0:
        sys.exit("the tests fail without any mutation")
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
