#!/usr/bin/env python3
"""/health caches its git answer and flags a detached HEAD (HUD-130).

`python backend/test_health_source_cache.py`. No network, no database; one
throwaway git repository under /tmp.

Each uncached `_running_source()` is three git processes, and Fly checks
/health every 10s while server-reload.sh polls it every second. These pin:
  * repeated calls inside the TTL run git once, and again after it expires;
  * twenty concurrent calls share one read (three git processes, not sixty)
    and all get the same answer;
  * a caller changing the returned dict doesn't change the next answer;
  * a detached HEAD (server-reload.sh's fallback when refs/heads/main.lock is
    held) shows as `detached: true` with a warning; on a branch, neither;
  * `git rev-parse --abbrev-ref HEAD` really does print "HEAD" when detached,
    which is what the flag reads;
  * a git that exits non-zero (e.g. "dubious ownership") is reported as
    unknown (commit/dirty/branch/detached null), never as a clean tree, and
    a real failing `git status` does print nothing on stdout, which is why.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

# Optional instrumentation, stubbed as backend/test_health_no_index_lock.py does.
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

# Run from a git hook, git exports GIT_DIR and friends; none of it is passed on.
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class _Done:
    def __init__(self, out, returncode=0):
        self.stdout = out
        self.returncode = returncode


class _FakeGit:
    """Stands in for subprocess.run's git calls; counts them."""

    def __init__(self, branch="main", delay=0.0, fail=()):
        self.branch = branch
        self.fail = fail  # git subcommands that exit 128 with empty stdout
        self.delay = delay
        self.calls = 0
        self.lock = threading.Lock()
        self.real_run = subprocess.run

    def __call__(self, argv, *a, **kw):
        if not argv or argv[0] != "git":
            return self.real_run(argv, *a, **kw)
        with self.lock:
            self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if any(cmd in argv for cmd in self.fail):
            return _Done("", returncode=128)
        if "--abbrev-ref" in argv:
            return _Done(self.branch + "\n")
        if "rev-parse" in argv:
            return _Done("abc1234\n")
        return _Done("")


class _Patched:
    """Fake git, a checkout as far as the function can tell, an empty cache."""

    def __init__(self, main, fake):
        self.main, self.fake = main, fake

    def __enter__(self):
        m = self.main
        self.orig_exists = m.Path.exists
        orig = self.orig_exists
        m.Path.exists = lambda p: True if p.name == ".git" else orig(p)
        subprocess.run = self.fake
        m._source_cache = None
        return self

    def __exit__(self, *exc):
        subprocess.run = self.fake.real_run
        self.main.Path.exists = self.orig_exists
        self.main._source_cache = None


def test_cached_within_ttl_and_refreshed_after():
    import backend.main as main
    fake = _FakeGit()
    clock = [1000.0]
    real_monotonic = main.time.monotonic
    main.time.monotonic = lambda: clock[0]
    try:
        with _Patched(main, fake):
            first = main._running_source()
            for _ in range(4):
                clock[0] += 1.0
                main._running_source()
            check("cache: five calls in 4s run git once (three processes)",
                  fake.calls == 3, fake.calls)
            clock[0] += main._SOURCE_TTL
            again = main._running_source()
            check("cache: a call after the TTL reads git again",
                  fake.calls == 6, fake.calls)
            check("cache: the answer is the same shape both times", first == again,
                  (first, again))
            check("cache: TTL is about five seconds", 1 <= main._SOURCE_TTL <= 10,
                  main._SOURCE_TTL)
    finally:
        main.time.monotonic = real_monotonic


def test_concurrent_calls_share_one_read():
    import backend.main as main
    fake = _FakeGit(delay=0.2)
    results = []
    with _Patched(main, fake):
        gate = threading.Barrier(20)

        def worker():
            gate.wait()
            results.append(main._running_source())

        threads = [threading.Thread(target=worker) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
    check("concurrency: twenty simultaneous calls run git three times, not sixty",
          fake.calls == 3, fake.calls)
    check("concurrency: every caller got an answer", len(results) == 20, len(results))
    check("concurrency: and the same one",
          all(r == results[0] for r in results) and results[0]["commit"] == "abc1234",
          results[:2])


def test_returned_dict_is_a_copy():
    import backend.main as main
    fake = _FakeGit()
    with _Patched(main, fake):
        got = main._running_source()
        got["commit"] = "tampered"
        got["dirty"] = True
        again = main._running_source()
    check("copy: changing one answer doesn't change the cached one",
          again["commit"] == "abc1234" and again["dirty"] is False, again)


def test_detached_is_flagged():
    import backend.main as main
    with _Patched(main, _FakeGit(branch="HEAD")):
        info = main._running_source()
    check("detached: `detached` is true", info["detached"] is True, info)
    check("detached: with a warning that says how to fix it",
          isinstance(info["warning"], str) and "git checkout main" in info["warning"],
          info["warning"])

    with _Patched(main, _FakeGit(branch="main")):
        info = main._running_source()
    check("on main: `detached` is false and there is no warning",
          info["detached"] is False and info["warning"] is None, info)


def test_health_endpoint_carries_the_flag():
    import backend.main as main
    with _Patched(main, _FakeGit(branch="HEAD")):
        body = main.health()
    src = body.get("source", {})
    check("endpoint: /health's source shows detached and the warning",
          src.get("detached") is True and src.get("warning"), src)
    check("endpoint: and still says healthy (Fly's check must not restart the machine)",
          body.get("status") == "healthy", body.get("status"))


def test_git_error_is_unknown_not_clean():
    import backend.main as main
    with _Patched(main, _FakeGit(fail=("status",))):
        info = main._running_source()
    check("git error: a failing status is dirty: null, not false",
          info["dirty"] is None, info)
    check("git error: the commit that did read is still reported",
          info["commit"] == "abc1234", info)

    with _Patched(main, _FakeGit(fail=("status", "rev-parse"))):
        info = main._running_source()
    check("git error: every call failing reports nothing as known",
          info["commit"] is None and info["dirty"] is None
          and info["branch"] is None and info["detached"] is None
          and info["warning"] is None, info)


def test_real_git_error_prints_nothing():
    """The trap the check above closes: a failing git status exits non-zero
    with an empty stdout, which reads exactly like a clean tree."""
    tmp = tempfile.mkdtemp(prefix="hud130", dir="/tmp")
    try:
        out = subprocess.run(
            ["git", "--no-optional-locks", "-C", tmp, "status", "--porcelain"],
            capture_output=True, text=True,
            env={**CLEAN_ENV, "GIT_CEILING_DIRECTORIES": os.path.dirname(tmp),
                 "GIT_CONFIG_NOSYSTEM": "1"})
        check("git: status outside a repository fails with empty stdout",
              out.returncode != 0 and out.stdout == "", (out.returncode, out.stdout))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _git(cwd, *args):
    return subprocess.run(
        ["git", "-C", cwd, *args], check=True, capture_output=True, text=True,
        env={**CLEAN_ENV, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
             "GIT_CONFIG_NOSYSTEM": "1"}).stdout.strip()


def test_abbrev_ref_says_head_when_detached():
    tmp = tempfile.mkdtemp(prefix="hud130", dir="/tmp")
    try:
        repo = os.path.join(tmp, "repo")
        _git(tmp, "init", "-q", "-b", "main", repo)
        top = os.path.realpath(_git(repo, "rev-parse", "--show-toplevel"))
        if not top.startswith(os.path.realpath(tmp) + os.sep):
            raise RuntimeError(f"git at {repo} resolves to {top}; stopping")
        with open(os.path.join(repo, "a.txt"), "w") as fh:
            fh.write("a\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", "one")
        check("git: on a branch, --abbrev-ref HEAD names it",
              _git(repo, "--no-optional-locks", "rev-parse", "--abbrev-ref", "HEAD") == "main")
        _git(repo, "checkout", "-q", "--detach")
        check("git: detached, --abbrev-ref HEAD says HEAD",
              _git(repo, "--no-optional-locks", "rev-parse", "--abbrev-ref", "HEAD") == "HEAD")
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
