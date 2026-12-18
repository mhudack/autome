#!/usr/bin/env python3
"""/health reads git state without ever taking .git/index.lock (HUD-126).

`python backend/test_health_no_index_lock.py`. No network, no database; makes
a throwaway git repository under /tmp.

`_running_source()` used to run plain `git status --porcelain` on every
/health call. Plain status refreshes the index's stat cache and takes
index.lock to write it back; Fly checks /health every 10s and
server-reload.sh polls it, so on Oct 11 2026 a check held the lock during a
reload's checkout and the reload died with the index at the new commit and
HEAD at the old one. These pin:
  * every git call `_running_source()` makes carries --no-optional-locks and
    GIT_OPTIONAL_LOCKS=0, keeps the rest of the environment and the 5s
    timeout, and the return shape is unchanged;
  * in a real repository, `git --no-optional-locks status` leaves the index
    file untouched where plain `git status` rewrites it (so the flag is doing
    the work, not luck).
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

# Optional instrumentation, declared in requirements but not always installed
# in a bare checkout. Stubbed as backend/test_route_auth.py does.
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    fake = types.ModuleType("sentry_sdk")
    fake.init = lambda *a, **k: None
    sys.modules["sentry_sdk"] = fake
    for name in ("sentry_sdk.integrations", "sentry_sdk.integrations.fastapi",
                 "sentry_sdk.integrations.starlette", "sentry_sdk.integrations.logging"):
        mod = types.ModuleType(name)
        for attr in ("FastApiIntegration", "StarletteIntegration", "LoggingIntegration"):
            setattr(mod, attr, lambda *a, **k: None)
        sys.modules[name] = mod

failures: list[str] = []

# Run from a git hook, git exports GIT_DIR and friends; a git command here
# would then act on the real repository instead of the throwaway one.
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def test_running_source_git_calls_take_no_locks():
    import backend.main as main

    calls = []
    real_run = subprocess.run

    class _Done:
        def __init__(self, out):
            self.stdout = out
            self.returncode = 0

    def fake_run(argv, *a, **kw):
        if argv and argv[0] == "git":
            calls.append((list(argv), kw))
            return _Done("abc1234\n" if "rev-parse" in argv else "")
        return real_run(argv, *a, **kw)

    os.environ["HUD126_MARKER"] = "kept"
    subprocess.run = fake_run
    try:
        # Make sure the function believes it is in a checkout, whatever this
        # one looks like (a worktree's .git is a file; CI's is a directory).
        orig_exists = main.Path.exists
        main.Path.exists = lambda self: True if self.name == ".git" else orig_exists(self)
        try:
            main._source_cache = None  # HUD-130's cache; this wants a real read
            info = main._running_source()
        finally:
            main.Path.exists = orig_exists
    finally:
        subprocess.run = real_run
        os.environ.pop("HUD126_MARKER", None)

    check("health: _running_source runs git", len(calls) >= 3, calls)
    for argv, kw in calls:
        what = " ".join(argv[argv.index("-C") + 2:])
        check(f"health: {what} passes --no-optional-locks",
              "--no-optional-locks" in argv
              and argv.index("--no-optional-locks") < argv.index("-C"), argv)
        env = kw.get("env") or {}
        check(f"health: {what} sets GIT_OPTIONAL_LOCKS=0",
              env.get("GIT_OPTIONAL_LOCKS") == "0", env.get("GIT_OPTIONAL_LOCKS"))
        check(f"health: {what} keeps the rest of the environment",
              env.get("HUD126_MARKER") == "kept" and "PATH" in env)
        check(f"health: {what} keeps the 5s timeout", kw.get("timeout") == 5, kw)
    check("health: still asks for status --porcelain",
          any(argv[-2:] == ["status", "--porcelain"] for argv, _ in calls))
    check("health: return shape unchanged (plus HUD-130's detached/warning)",
          set(info) == {"path", "commit", "dirty", "branch", "detached", "warning"}
          and info["commit"] == "abc1234" and info["dirty"] is False, info)


def _git(cwd, *args, check_=True):
    return subprocess.run(
        ["git", "-C", cwd, *args], check=check_, capture_output=True, text=True,
        env={**CLEAN_ENV, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
             "GIT_CONFIG_NOSYSTEM": "1"})


def test_no_optional_locks_leaves_index_alone():
    tmp = tempfile.mkdtemp(prefix="hud126", dir="/tmp")
    try:
        repo = os.path.join(tmp, "repo")
        _git(tmp, "init", "-q", "-b", "main", repo)
        top = os.path.realpath(_git(repo, "rev-parse", "--show-toplevel").stdout.strip())
        if not top.startswith(os.path.realpath(tmp) + os.sep):
            raise RuntimeError(f"git at {repo} resolves to {top}; stopping")
        f = os.path.join(repo, "a.txt")
        with open(f, "w") as fh:
            fh.write("hello\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", "one")
        index = os.path.join(repo, ".git", "index")

        def stale_stat():
            # Same content, new mtime: the index's cached stat is now out of
            # date, which is exactly what makes plain status want to write.
            t = time.time() + 5
            os.utime(f, (t, t))
            old = time.time() - 60
            os.utime(index, (old, old))
            return os.stat(index).st_mtime_ns

        before = stale_stat()
        out = _git(repo, "--no-optional-locks", "status", "--porcelain")
        check("git: --no-optional-locks status reports clean", out.stdout.strip() == "", out.stdout)
        check("git: --no-optional-locks status leaves the index untouched",
              os.stat(index).st_mtime_ns == before)
        check("git: and leaves no index.lock",
              not os.path.exists(index + ".lock"))

        env_only = subprocess.run(
            ["git", "-C", repo, "status", "--porcelain"], capture_output=True, text=True,
            env={**CLEAN_ENV, "GIT_OPTIONAL_LOCKS": "0", "GIT_CONFIG_NOSYSTEM": "1"})
        check("git: GIT_OPTIONAL_LOCKS=0 alone also leaves the index untouched",
              env_only.returncode == 0 and os.stat(index).st_mtime_ns == before)

        _git(repo, "status", "--porcelain")
        check("git: plain status does rewrite the index (the control)",
              os.stat(index).st_mtime_ns != before)

        # While someone else holds the lock, the read-only status still works.
        stale_stat()
        open(index + ".lock", "w").close()
        out = _git(repo, "--no-optional-locks", "status", "--porcelain", check_=False)
        check("git: --no-optional-locks status works while index.lock is held",
              out.returncode == 0 and out.stdout.strip() == "", (out.returncode, out.stderr))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _run():
    started = time.monotonic()
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        try:
            t()
        except Exception as e:
            check(t.__name__, False, f"{type(e).__name__}: {e}")
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}"
          f" ({time.monotonic() - started:.1f}s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
