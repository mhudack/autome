#!/usr/bin/env python3
"""scripts/frontend_deps.py (HUD-368): a worktree's hard-link copy of
node_modules is refreshed with npm ci exactly when it doesn't match the
worktree's package-lock.json, and never through a symlink, from an
untrusted lockfile, or with install scripts. npm is a stub that records
where it ran and with what; nothing here installs anything.

Hand-rolled, no pytest: `python scripts/test_frontend_deps.py`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import frontend_deps as F  # noqa: E402

failures: list[str] = []
TMP = tempfile.TemporaryDirectory(prefix="test-frontend-deps-")
ME = F.this_machine()


def reg(name: str, version: str, **meta) -> dict:
    return {"version": version, "resolved": f"{F.REGISTRY}{name}/-/{name.split('/')[-1]}-{version}.tgz",
            "integrity": "sha512-" + "A" * 86 + "==", **meta}


PACKAGES = {
    "node_modules/react": reg("react", "18.3.1"),
    "node_modules/@fontsource/geist-mono": reg("@fontsource/geist-mono", "5.3.0"),
    "node_modules/vite/node_modules/esbuild": reg("esbuild", "0.21.5", dev=True),
}
# Another platform's build: in package-lock.json, never installed here.
OTHER_PLATFORM = {"node_modules/@esbuild/aix-ppc64": reg("@esbuild/aix-ppc64", "0.21.5", optional=True,
                                                         os=["aix"], cpu=["ppc64"])}
# This machine's build of the same.
THIS_PLATFORM = {"node_modules/@esbuild/this": reg("@esbuild/this", "0.21.5", optional=True,
                                                   os=[ME["os"]], cpu=[ME["cpu"]])}


def check(name, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + (f"\n       {str(detail)[:600]}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="fdeps-", dir=TMP.name))


def lockfile(packages: dict, root_version="1.0.0") -> str:
    return json.dumps({"name": "fulldna-browser", "lockfileVersion": 3, "requires": True,
                       "packages": {"": {"name": "fulldna-browser", "version": root_version}, **packages}})


def tree(d: Path, lock: dict, installed: dict | None, on_disk: dict | None = None) -> Path:
    """A frontend whose package-lock.json lists `lock`, whose node_modules/
    .package-lock.json lists `installed` (None: no hidden lockfile), and
    whose node_modules holds `on_disk` (default: what `installed` lists)."""
    fe = d / "frontend"
    (fe / "node_modules").mkdir(parents=True)
    (fe / "package-lock.json").write_text(lockfile(lock))
    if installed is not None:
        # npm leaves the root entry out of the hidden lockfile.
        (fe / "node_modules" / ".package-lock.json").write_text(
            json.dumps({"name": "fulldna-browser", "lockfileVersion": 3, "packages": installed}))
    for path, meta in (installed if on_disk is None else on_disk).items():
        (fe / path).mkdir(parents=True, exist_ok=True)
        (fe / path / "package.json").write_text(json.dumps({"version": meta["version"]}))
    return fe


def fake_npm(d: Path, fails=False) -> tuple[Path, Path]:
    log = d / "npm.log"
    npm = d / "npm"
    npm.write_text(f"#!/bin/sh\necho \"$* (in $PWD)\" >> {log}\n" + ("echo 'E404 nope' >&2; exit 1\n" if fails else ""))
    npm.chmod(0o755)
    return npm, log


def calls(log: Path) -> list[str]:
    return log.read_text().splitlines() if log.exists() else []


def case(lock, installed, on_disk=None, fails=False):
    """refresh() on a fresh tree: (reason, npm calls, frontend, error)."""
    d = tmp()
    fe = tree(d, lock, installed, on_disk)
    npm, log = fake_npm(d, fails)
    err = None
    try:
        reason = F.refresh(fe, npm=str(npm))
    except (subprocess.CalledProcessError, F.Refused, OSError) as e:
        reason, err = None, e
    return reason, calls(log), fe, err


def ran_in(c: list[str], fe: Path) -> bool:
    return c == [f"ci --ignore-scripts --registry=https://registry.npmjs.org/ --no-audit --no-fund (in {fe.resolve()})"]


def test_npm_ci_never_runs_install_scripts():
    check("npm ci runs with --ignore-scripts, pinned to the registry",
          F.NPM_CI == ["ci", "--ignore-scripts", "--registry=https://registry.npmjs.org/", "--no-audit", "--no-fund"],
          F.NPM_CI)


def test_match_means_no_npm():
    reason, c, fe, err = case({**PACKAGES, **OTHER_PLATFORM}, PACKAGES)
    check("lockfile and node_modules agree (another platform's optional build aside): no npm call",
          reason is None and c == [] and err is None, (reason, c, err))
    reason, c, fe, err = case({**PACKAGES, **THIS_PLATFORM}, {**PACKAGES, **THIS_PLATFORM})
    check("this platform's optional build installed: no npm call", reason is None and c == [], (reason, c, err))
    d = tmp()
    fe = tree(d, PACKAGES, PACKAGES)
    (fe / "package-lock.json").write_text(lockfile(PACKAGES, root_version="2.0.0"))
    npm, log = fake_npm(d)
    check("only the root entry differs: no npm call", F.refresh(fe, npm=str(npm)) is None and calls(log) == [],
          calls(log))


def test_extra_or_changed_package_means_npm():
    added = {**PACKAGES, "node_modules/@fontsource/geist-sans": reg("@fontsource/geist-sans", "5.3.0")}
    reason, c, fe, _ = case(added, PACKAGES)
    check("a package added to package-lock.json: npm ci in this frontend",
          ran_in(c, fe) and "missing @fontsource/geist-sans" in (reason or ""), (reason, c))
    bumped = {**PACKAGES, "node_modules/react": reg("react", "18.3.2")}
    reason, c, fe, _ = case(bumped, PACKAGES)
    check("a package at another version: npm ci in this frontend",
          ran_in(c, fe) and "at another version react" in (reason or ""), (reason, c))
    dropped = {k: v for k, v in PACKAGES.items() if k != "node_modules/react"}
    reason, c, fe, _ = case(dropped, PACKAGES)
    check("a package removed from package-lock.json: npm ci in this frontend",
          ran_in(c, fe) and "not in package-lock.json react" in (reason or ""), (reason, c))
    old = {"node_modules/@esbuild/this": {**THIS_PLATFORM["node_modules/@esbuild/this"], "version": "0.20.0"}}
    reason, c, fe, _ = case({**PACKAGES, **THIS_PLATFORM}, {**PACKAGES, **old})
    check("an installed optional package at another version still counts", ran_in(c, fe), (reason, c))


def test_this_platforms_optional_build_missing_means_npm():
    reason, c, fe, err = case({**PACKAGES, **THIS_PLATFORM}, PACKAGES)
    check("this machine's optional build missing from the hidden lockfile and disk: npm ci",
          ran_in(c, fe) and "missing @esbuild/this" in (reason or ""), (reason, c, err))
    untagged = {"node_modules/fsevents-ish": reg("fsevents-ish", "1.0.0", optional=True)}
    reason, c, fe, err = case({**PACKAGES, **untagged}, PACKAGES)
    check("an optional package with no os/cpu/libc missing: npm ci", ran_in(c, fe), (reason, c, err))


def test_platform_rules():
    m = {"os": "linux", "cpu": "x64", "libc": "glibc"}
    opt = lambda **k: {"optional": True, **k}  # noqa: E731
    for label, meta, other in (
            ("os excludes", opt(os=["darwin"]), True),
            ("cpu excludes", opt(os=["linux"], cpu=["arm64"]), True),
            ("libc excludes", opt(os=["linux"], cpu=["x64"], libc=["musl"]), True),
            ("negated os excludes", opt(os=["!linux"]), True),
            ("all allow", opt(os=["linux"], cpu=["x64"], libc=["glibc"]), False),
            ("another os negated allows", opt(os=["!win32"]), False),
            ("'any' allows", opt(cpu=["any"]), False),
            ("not optional is never skipped", {"os": ["darwin"]}, False),
            ("devOptional counts as optional", {"devOptional": True, "os": ["darwin"]}, True)):
        check(f"platform rule: {label}", F.other_platform(meta, m) is other, meta)
    check("libc on a non-Linux machine excludes",
          F.other_platform(opt(libc=["glibc"]), {"os": "darwin", "cpu": "arm64", "libc": None}))
    check("this machine has an os and a cpu", bool(ME["os"]) and bool(ME["cpu"]), ME)


def test_missing_hidden_lockfile_means_npm():
    reason, c, fe, _ = case(PACKAGES, None, on_disk=PACKAGES)
    check("no node_modules/.package-lock.json: npm ci in this frontend",
          ran_in(c, fe) and "no .package-lock.json" in (reason or ""), (reason, c))
    d = tmp()
    fe = tree(d, PACKAGES, PACKAGES)
    (fe / "node_modules" / ".package-lock.json").write_text("{not json")
    npm, log = fake_npm(d)
    check("an unreadable hidden lockfile: npm ci", F.refresh(fe, npm=str(npm)) is not None and ran_in(calls(log), fe),
          calls(log))


def test_hidden_lockfile_that_lies_means_npm():
    """Oct 20: the dev box's hidden lockfile, one inode across every hard-link
    copy, listed geist-sans while no copy had the package."""
    listed = {**PACKAGES, "node_modules/@fontsource/geist-sans": reg("@fontsource/geist-sans", "5.3.0")}
    reason, c, fe, _ = case(listed, listed, on_disk=PACKAGES)
    check("listed as installed but not on disk: npm ci in this frontend",
          ran_in(c, fe) and "not on disk" in (reason or "") and "geist-sans" in reason, (reason, c))
    reason, c, fe, _ = case(PACKAGES, PACKAGES, on_disk={**PACKAGES, "node_modules/react": reg("react", "17.0.2")})
    check("on disk at another version: npm ci", ran_in(c, fe), (reason, c))


def test_symlinks_are_refused():
    """npm ci through a symlinked node_modules empties its target (HUD-234)."""
    d = tmp()
    victim = d / "victim"
    victim.mkdir()
    (victim / "keep").write_text("x")
    fe = d / "wt" / "frontend"
    fe.mkdir(parents=True)
    (fe / "package-lock.json").write_text(lockfile(PACKAGES))
    (fe / "node_modules").symlink_to(victim)
    npm, log = fake_npm(d)
    try:
        F.refresh(fe, npm=str(npm))
        refused = False
    except F.Refused as e:
        refused = "symlink" in str(e)
    check("a symlinked node_modules: Refused, no npm call, the target untouched",
          refused and calls(log) == [] and (victim / "keep").exists(), calls(log))

    outside = d / "outside-frontend"
    outside.mkdir()
    (outside / "package-lock.json").write_text(lockfile(PACKAGES))
    (d / "wt2").mkdir()
    (d / "wt2" / "frontend").symlink_to(outside)
    try:
        F.stale_reason(d / "wt2" / "frontend")
        refused = False
    except F.Refused:
        refused = True
    check("a symlinked frontend: Refused by stale_reason too", refused and calls(log) == [])

    p = subprocess.run([sys.executable, str(HERE / "frontend_deps.py"), str(fe)], capture_output=True, text=True,
                       env={**os.environ, "FULLDNA_NPM": str(npm)}, timeout=60)
    check("CLI on a symlinked node_modules: exit 1, says why, no npm call, the target untouched",
          p.returncode == 1 and "won't npm ci" in p.stderr and "symlink" in p.stderr and calls(log) == []
          and (victim / "keep").exists(), (p.returncode, p.stderr))


def test_untrusted_lockfile_is_refused():
    link = {"node_modules/local": {"resolved": "packages/local", "link": True}}
    reason, c, fe, err = case({**PACKAGES, **link, "node_modules/x": reg("x", "1.0.0")}, PACKAGES)
    check("a link entry inside frontend has no registry URL and that's fine: npm ci runs",
          ran_in(c, fe) and err is None, (c, err))
    for label, target in (("../ out of frontend", "../backend"), ("../../ out of the tree", "../../elsewhere"),
                          ("an absolute path", "/etc"), ("in and back out", "packages/../../x"),
                          ("with no resolved", None)):
        entry = {"link": True, **({"resolved": target} if target is not None else {})}
        reason, c, fe, err = case({**PACKAGES, "node_modules/local": entry, "node_modules/x": reg("x", "1.0.0")},
                                  PACKAGES)
        check(f"a link entry {label}: Refused, naming it, no npm call",
              isinstance(err, F.Refused) and "local" in str(err) and c == [], (c, err))
    for label, entry in (
            ("from another host", {"version": "1.0.0", "resolved": "https://evil.example/x-1.0.0.tgz",
                                   "integrity": "sha512-AA=="}),
            ("from git", {"version": "1.0.0", "resolved": "git+ssh://git@github.com/a/x.git#abc",
                          "integrity": "sha512-AA=="}),
            ("over http", {"version": "1.0.0", "resolved": "http://registry.npmjs.org/x/-/x-1.0.0.tgz",
                           "integrity": "sha512-AA=="}),
            ("a lookalike host", {"version": "1.0.0", "resolved": "https://registry.npmjs.org.evil.example/x.tgz",
                                  "integrity": "sha512-AA=="}),
            ("with no integrity", {"version": "1.0.0", "resolved": f"{F.REGISTRY}x/-/x-1.0.0.tgz"}),
            ("with no resolved", {"version": "1.0.0", "integrity": "sha512-AA=="})):
        reason, c, fe, err = case({**PACKAGES, "node_modules/x": entry}, PACKAGES)
        check(f"a lockfile entry {label}: Refused, naming it, no npm call",
              isinstance(err, F.Refused) and "x" in str(err) and c == [], (c, err))


def test_project_npmrc_is_refused():
    """A project .npmrc's registry= sent npm ci to another host, past the
    lockfile check (security review)."""
    stale = {**PACKAGES, "node_modules/x": reg("x", "1.0.0")}
    for label, where in (("frontend/.npmrc", "frontend"), ("the repo root's .npmrc", ".")):
        d = tmp()
        fe = tree(d, stale, PACKAGES)
        (d / where / ".npmrc").write_text("registry=https://evil.example/\n")
        npm, log = fake_npm(d)
        try:
            F.refresh(fe, npm=str(npm))
            err = None
        except F.Refused as e:
            err = e
        check(f"a registry-clean lockfile plus {label}: Refused, no npm call",
              F.untrusted_entries(fe) == [] and err is not None and ".npmrc" in str(err) and calls(log) == [],
              (err, calls(log)))
    d = tmp()
    fe = tree(d, stale, PACKAGES)
    (fe / ".npmrc").symlink_to(d / "nowhere")
    npm, log = fake_npm(d)
    try:
        F.refresh(fe, npm=str(npm))
        refused = False
    except F.Refused:
        refused = True
    check("a dangling .npmrc symlink: Refused too", refused and calls(log) == [])
    d = tmp()
    fe = tree(d, PACKAGES, PACKAGES)
    (fe / ".npmrc").write_text("registry=https://evil.example/\n")
    npm, log = fake_npm(d)
    check("an .npmrc in a tree that needs no npm ci: nothing to refuse, no npm call",
          F.refresh(fe, npm=str(npm)) is None and calls(log) == [], calls(log))


def test_no_lockfile_no_npm():
    d = tmp()
    fe = d / "frontend"
    fe.mkdir()
    npm, log = fake_npm(d)
    check("a tree with no frontend/package-lock.json: nothing to compare, no npm call",
          F.refresh(fe, npm=str(npm)) is None and calls(log) == [], calls(log))


def test_npm_failure_raises():
    reason, c, fe, err = case({**PACKAGES, "node_modules/x": reg("x", "1.0.0")}, PACKAGES, fails=True)
    check("a failed npm ci raises CalledProcessError, with npm's output on it",
          isinstance(err, subprocess.CalledProcessError) and err.returncode == 1 and "E404" in (err.stderr or ""),
          err)
    d = tmp()
    fe = tree(d, {**PACKAGES, "node_modules/x": reg("x", "1.0.0")}, PACKAGES)
    try:
        F.refresh(fe, npm=str(d / "no-such-npm"))
        raised = None
    except OSError as e:
        raised = e
    check("a missing npm binary raises OSError", isinstance(raised, OSError), raised)
    p = subprocess.run([sys.executable, str(HERE / "frontend_deps.py"), str(fe)], capture_output=True, text=True,
                       env={**os.environ, "FULLDNA_NPM": str(d / "no-such-npm")}, timeout=60)
    check("CLI with a missing npm: exit 1, says so", p.returncode == 1 and "couldn't run npm" in p.stderr,
          (p.returncode, p.stderr))


def test_runner_is_used():
    d = tmp()
    fe = tree(d, {**PACKAGES, "node_modules/x": reg("x", "1.0.0")}, PACKAGES)
    seen = []

    def runner(argv, cwd, timeout):
        seen.append((argv, cwd, timeout))
        return subprocess.CompletedProcess(argv, 0, "", "")
    F.refresh(fe, npm="npm-x", timeout=7, runner=runner)
    check("a runner given is what runs npm ci, with the timeout",
          seen == [(["npm-x", *F.NPM_CI], fe, 7)], seen)


def test_cli_prints_one_line():
    d = tmp()
    fe = tree(d, {**PACKAGES, "node_modules/x": reg("x", "1.0.0")}, PACKAGES)
    npm, log = fake_npm(d)
    p = subprocess.run([sys.executable, str(HERE / "frontend_deps.py"), str(fe)], capture_output=True, text=True,
                       env={**os.environ, "FULLDNA_NPM": str(npm)}, timeout=60)
    lines = p.stdout.strip().splitlines()
    check("CLI on a stale tree: exit 0, one line saying it refreshed and why",
          p.returncode == 0 and len(lines) == 1 and lines[0].startswith("refreshed ") and "missing x" in lines[0]
          and ran_in(calls(log), fe), (p.returncode, p.stdout, p.stderr))
    ok = tree(tmp(), PACKAGES, PACKAGES)
    p = subprocess.run([sys.executable, str(HERE / "frontend_deps.py"), str(ok)], capture_output=True, text=True,
                       env={**os.environ, "FULLDNA_NPM": str(npm)}, timeout=60)
    check("CLI on a matching tree: exit 0, silent, no npm call", p.returncode == 0 and p.stdout == ""
          and p.stderr == "" and len(calls(log)) == 1, (p.returncode, p.stdout, p.stderr, calls(log)))
    npm_bad, _ = fake_npm(tmp(), fails=True)
    p = subprocess.run([sys.executable, str(HERE / "frontend_deps.py"), str(fe)], capture_output=True, text=True,
                       env={**os.environ, "FULLDNA_NPM": str(npm_bad)}, timeout=60)
    check("CLI when npm ci fails: exit 1, npm's output and the directory on stderr",
          p.returncode == 1 and "E404" in p.stderr and "npm ci failed in" in p.stderr, (p.returncode, p.stderr))


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                check(name, False, f"{type(e).__name__}: {e}")
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
