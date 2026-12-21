"""Every session and worktree takes one bench lock, at a fixed absolute path.

scripts/bench_lock.sh resolves LOCK_DEFAULT whatever the worktree, the working directory and
XDG_RUNTIME_DIR (a login has /run/user/<uid>, cron has none), and bench_lock_held.py checks the same
path. Copies of the script from before the fixed path (480ce64) lock ${XDG_RUNTIME_DIR:-/tmp}; the
new script also holds that lock, so an old and a new copy exclude each other in both directions.

Only --status, which takes no lock, runs against the real default. Every test that takes a lock
runs copies of the scripts whose LOCK_DEFAULT and /tmp fallback point into a temporary directory,
so the real bench lock is never taken.
Run: python3 -m unittest tests.test_bench_lock_path
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "sqlite-research-bench.lock"
OLD = "480ce64"   # the last bench_lock.sh whose default followed XDG_RUNTIME_DIR
HOLD = ["bash", "-c", "echo ready; exec sleep 60"]


def env_with(xdg):
    env = {k: v for k, v in os.environ.items() if k not in ("BENCH_LOCK_FILE", "BENCH_LOCK_WAIT", "XDG_RUNTIME_DIR")}
    return env if xdg is None else dict(env, XDG_RUNTIME_DIR=str(xdg))


def rewrite(path, pattern, repl):
    text, n = re.subn(pattern, repl, path.read_text(), flags=re.M)
    assert n == 1, (path, pattern, n)
    path.write_text(text)


def copy_scripts(dst, lock_default=None, tmp=None):
    """bench_lock.sh and bench_lock_held.py at another path, as another worktree has them.
    lock_default replaces the LOCK_DEFAULT literal and tmp the /tmp fallback of the legacy path."""
    dst.mkdir(parents=True)
    for name in ("bench_lock.sh", "bench_lock_held.py"):
        shutil.copy2(ROOT / "scripts" / name, dst / name)
    sh = dst / "bench_lock.sh"
    if lock_default:
        rewrite(sh, r"^LOCK_DEFAULT=.*$", f"LOCK_DEFAULT={lock_default}")
    if tmp:
        rewrite(sh, re.escape("${XDG_RUNTIME_DIR:-/tmp}"), f"${{XDG_RUNTIME_DIR:-{tmp}}}")
    return sh


def old_script(dst, tmp):
    """bench_lock.sh as of OLD, with its /tmp fallback moved to tmp."""
    dst.mkdir(parents=True)
    sh = dst / "bench_lock.sh"
    sh.write_text(subprocess.run(["git", "-C", str(ROOT), "show", f"{OLD}:scripts/bench_lock.sh"],
                                 check=True, capture_output=True, text=True).stdout)
    sh.chmod(0o755)
    rewrite(sh, re.escape("${XDG_RUNTIME_DIR:-/tmp}"), f"${{XDG_RUNTIME_DIR:-{tmp}}}")
    return sh


def stop(p):
    p.kill()
    p.communicate()


def status(sh, env, cwd=None):
    r = subprocess.run(["bash", str(sh), "--status"], env=env, cwd=cwd, capture_output=True, text=True)
    first, *rest = r.stdout.splitlines()
    return first, [line.split(" ", 1) for line in rest], r.returncode


class Scratch(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = Path(d.name)
        for sub in ("run-lock", "xdg", "tmp"):
            (self.d / sub).mkdir()
        self.shared = self.d / "run-lock" / NAME

    def hold(self, sh, env):
        holder = subprocess.Popen([str(sh)] + HOLD, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(stop, holder)
        self.assertEqual(holder.stdout.readline().strip(), "ready", holder.stderr.read() if holder.poll() else "")
        return holder

    def run_true(self, sh, env, **kw):
        return subprocess.run([str(sh), "true"], env=env, capture_output=True, text=True, timeout=60, **kw)

    def waits_until_released(self, holder, sh, env):
        waiter = subprocess.Popen([str(sh), "true"], env=dict(env, BENCH_LOCK_WAIT="30"),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(stop, waiter)
        time.sleep(1)
        self.assertIsNone(waiter.poll(), "the run did not wait for the holder")
        stop(holder)
        _, err = waiter.communicate(timeout=30)
        self.assertEqual(waiter.returncode, 0, err)


class OneFixedPath(Scratch):
    def test_every_worktree_cwd_and_environment_resolves_the_same_absolute_path(self):
        """The real scripts, copied unchanged to two paths; --status names the lock without taking it."""
        copies = [copy_scripts(self.d / wt / "scripts") for wt in ("wt-a", "wt-b")]
        envs = {"login": env_with(f"/run/user/{os.getuid()}"), "cron": env_with(None), "other": env_with(self.d / "xdg")}
        for sh in copies:
            for name, env in envs.items():
                with self.subTest(copy=str(sh), env=name):
                    _, lines, _ = status(sh, env, cwd=self.d)
                    self.assertEqual(lines[0][1], "/run/lock/sqlite-research-bench.lock")
                    held = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                                           "import bench_lock_held; print(bench_lock_held.lock_path())", str(sh.parent)],
                                          env=env, cwd=self.d, capture_output=True, text=True, check=True)
                    self.assertEqual(held.stdout.strip(), lines[0][1])

    def test_benchlockfile_overrides_both_and_takes_no_legacy_lock(self):
        env = dict(env_with(self.d / "xdg"), BENCH_LOCK_FILE=str(self.d / "private.lock"))
        self.assertEqual(status(ROOT / "scripts/bench_lock.sh", env), ("free", [["free", str(self.d / "private.lock")]], 0))


class TwoWorktrees(Scratch):
    """Two copies of the scripts at different paths, sharing the committed LOCK_DEFAULT. Worktree A
    has XDG_RUNTIME_DIR set, as a login does; worktree B has none, as cron does."""

    def setUp(self):
        super().setUp()
        self.a = copy_scripts(self.d / "wt-a" / "scripts", self.shared, tmp=self.d / "tmp")
        self.b = copy_scripts(self.d / "wt-b" / "scripts", self.shared, tmp=self.d / "tmp")
        self.env_a, self.env_b = env_with(self.d / "xdg"), env_with(None)

    def test_a_holder_in_one_worktree_refuses_a_run_in_the_other(self):
        for name, (holder, env_h, runner, env_r) in {"A holds": (self.a, self.env_a, self.b, self.env_b),
                                                     "B holds": (self.b, self.env_b, self.a, self.env_a)}.items():
            with self.subTest(name):
                h = self.hold(holder, env_h)
                r = self.run_true(runner, env_r, cwd=self.d)
                self.assertEqual(r.returncode, 75, r.stderr)
                self.assertIn(f"bench_lock: {self.shared} is held", r.stderr)
                stop(h)
                self.assertEqual(self.run_true(runner, env_r).returncode, 0)

    def test_the_other_worktree_waits_with_bench_lock_wait(self):
        self.waits_until_released(self.hold(self.a, self.env_a), self.b, self.env_b)


class OldAndNewCopies(Scratch):
    """The old script from git and a new copy, in a login-like and a cron-like environment."""

    def setUp(self):
        super().setUp()
        self.old = old_script(self.d / "old", tmp=self.d / "tmp")
        self.new = copy_scripts(self.d / "new" / "scripts", self.shared, tmp=self.d / "tmp")
        self.envs = {"login": (env_with(self.d / "xdg"), self.d / "xdg" / NAME),
                     "cron": (env_with(None), self.d / "tmp" / NAME)}

    def test_an_old_holder_refuses_a_new_run(self):
        for name, (env, legacy) in self.envs.items():
            with self.subTest(name):
                h = self.hold(self.old, env)
                r = self.run_true(self.new, env)
                self.assertEqual(r.returncode, 75, r.stderr)
                self.assertIn(f"bench_lock: {legacy} is held", r.stderr)
                stop(h)

    def test_a_new_holder_refuses_an_old_run(self):
        for name, (env, legacy) in self.envs.items():
            with self.subTest(name):
                h = self.hold(self.new, env)
                r = self.run_true(self.old, env)
                self.assertEqual(r.returncode, 75, r.stderr)
                self.assertIn(f"bench_lock: {legacy} is held", r.stderr)
                stop(h)

    def test_a_new_run_waits_for_an_old_holder_with_bench_lock_wait(self):
        env, _ = self.envs["login"]
        self.waits_until_released(self.hold(self.old, env), self.new, env)

    def test_status_reports_both_locks(self):
        env, legacy = self.envs["login"]
        self.assertEqual(status(self.new, env), ("free", [["free", str(self.shared)], ["free", str(legacy)]], 0))
        self.hold(self.old, env)
        self.assertEqual(status(self.new, env), ("held", [["free", str(self.shared)], ["held", str(legacy)]], 1))

    def test_a_runtime_dir_that_is_gone_leaves_only_the_new_lock(self):
        """A login's /run/user/<uid> is removed when it ends; a tmux shell keeps the variable."""
        env = env_with(self.d / "gone")
        self.assertEqual(status(self.new, env), ("free", [["free", str(self.shared)]], 0))
        self.assertEqual(self.run_true(self.new, env).returncode, 0)
        self.hold(self.new, env_with(self.d / "xdg"))
        self.assertEqual(self.run_true(self.new, env).returncode, 75)

    def test_the_held_check_counts_the_new_lock_only(self):
        env, _ = self.envs["login"]
        check = [sys.executable, str(self.new.parent / "bench_lock_held.py")]
        for name, (sh, rc) in {"new script": (self.new, 0), "old script, legacy lock on fd 9": (self.old, 1)}.items():
            with self.subTest(name):
                r = subprocess.run([str(sh)] + check, env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, rc, r.stderr)


if __name__ == "__main__":
    unittest.main()
