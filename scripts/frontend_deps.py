#!/usr/bin/env python3
"""Is a worktree's frontend/node_modules what its package-lock.json says?
If not, `npm ci` there (HUD-368).

  python3 scripts/frontend_deps.py <worktree>/frontend

new-worktree.sh and ship.py give each tree a hard-link copy (`cp -al`) of the
main checkout's node_modules, and nothing reinstalled that copy after a pull.
On Oct 20 `@fontsource/geist-sans` (#269) was in package-lock.json and in no
copy on the dev box, so every new worktree, and ship's tested tree, lacked it.
After the copy, this compares package-lock.json with node_modules/
.package-lock.json (npm's record of what it installed), package paths and
versions, root entry left out. An optional package that isn't installed
counts only if its os/cpu/libc allow this machine: the others are other
platforms' builds (@esbuild/win32-x64 and so on) and npm never installs them.

The hidden lockfile alone can't be trusted in a hard-link copy: on Oct 20 the
dev box's, shared by every worktree as one inode, listed geist-sans while no
copy had it, because an npm in one tree had rewritten the file in place. So
each package it lists must also be on disk at that version.

When anything differs, `npm ci --ignore-scripts --no-audit --no-fund` in that
frontend only. npm ci deletes node_modules first, which unlinks this tree's
own hard links and leaves every other copy alone (HUD-234). Through a
symlink it would empty the target instead, so a symlinked frontend or
node_modules, or one that resolves outside the tree, is refused (Refused),
and so is a lockfile entry that isn't from registry.npmjs.org with an
integrity hash, or a link entry that points outside frontend: a merge
result's lockfile is untrusted until it is tested. npm ci is pinned to that
registry, and a project .npmrc (frontend's or the repo root's), which could
point it elsewhere, is refused. Install scripts never run (tsc, vite and
esbuild work without them).
Standard library only.
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
from pathlib import Path

REGISTRY = "https://registry.npmjs.org/"
NPM_CI = ["ci", "--ignore-scripts", f"--registry={REGISTRY}", "--no-audit", "--no-fund"]


class Refused(Exception):
    """Not safe to npm ci here; nothing was run."""


def _packages(lock: Path) -> dict[str, dict]:
    pkgs = dict(json.loads(lock.read_text()).get("packages") or {})
    pkgs.pop("", None)  # the root entry: the project itself
    return pkgs


def _names(paths: list[str]) -> str:
    short = [p.rsplit("node_modules/", 1)[-1] for p in sorted(paths)]
    return ", ".join(short[:3]) + (f" and {len(short) - 3} more" if len(short) > 3 else "")


def _installed_version(frontend: Path, path: str) -> str | None:
    try:
        return json.loads((frontend / path / "package.json").read_text()).get("version")
    except (OSError, ValueError):
        return None


# ─── this machine, as npm names it (process.platform, process.arch, libc) ──

_CPU = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64", "i386": "ia32", "i686": "ia32",
        "x86": "ia32", "armv7l": "arm", "armv6l": "arm", "ppc64le": "ppc64", "loongarch64": "loong64"}


def this_machine() -> dict[str, str | None]:
    plat = sys.platform
    for prefix in ("freebsd", "openbsd", "netbsd", "sunos", "aix"):
        if plat.startswith(prefix):
            plat = prefix
    if plat == "cygwin":
        plat = "win32"
    machine = platform.machine().lower()
    libc = None
    if plat == "linux":
        libc = "glibc" if platform.libc_ver()[0] == "glibc" else "musl"
    return {"os": plat, "cpu": _CPU.get(machine, machine), "libc": libc}


def _allows(wanted, value: str | None) -> bool:
    """npm's os/cpu/libc rule: a list of names, `!name` excludes one."""
    if not wanted:
        return True
    wanted = [wanted] if isinstance(wanted, str) else list(wanted)
    if wanted == ["any"]:
        return True
    if value is not None and f"!{value}" in wanted:
        return False
    allowed = [w for w in wanted if not w.startswith("!")]
    return not allowed or value in allowed


def other_platform(meta: dict, machine: dict | None = None) -> bool:
    """An optional package npm would never install on this machine."""
    m = machine or this_machine()
    return bool(meta.get("optional") or meta.get("devOptional")) and not all(
        _allows(meta.get(k), m[k]) for k in ("os", "cpu", "libc"))


# ─── the checks ───────────────────────────────────────────────────────────

def check_tree(frontend: Path) -> None:
    """Refused unless frontend and its node_modules are real directories in
    the worktree (frontend's parent): npm ci through a symlink empties the
    target (HUD-234)."""
    nm = frontend / "node_modules"
    for p in (frontend, nm):
        if p.is_symlink():
            raise Refused(f"{p} is a symlink")
    tree = frontend.parent.resolve()
    if not frontend.resolve().is_relative_to(tree):
        raise Refused(f"{frontend} resolves outside {tree}")
    if not nm.resolve().is_relative_to(frontend.resolve()):
        raise Refused(f"{nm} resolves outside {frontend}")


def untrusted_entries(frontend: Path) -> list[str]:
    """Lockfile entries npm ci would fetch from somewhere other than the
    registry, or without an integrity hash to check them against, and link
    entries whose target (`resolved`, relative to frontend) leaves frontend."""
    root = frontend.resolve()
    bad = []
    for p, meta in _packages(frontend / "package-lock.json").items():
        resolved = str(meta.get("resolved") or "")
        if meta.get("link"):
            if not resolved or not (root / resolved).resolve().is_relative_to(root):
                bad.append(p)
        elif not (resolved.startswith(REGISTRY) and meta.get("integrity")):
            bad.append(p)
    return sorted(bad)


def stale_reason(frontend: Path) -> str | None:
    """Why this frontend's node_modules doesn't match its lockfile, or None
    when it does (or there is no lockfile to match). Refused for a symlink."""
    check_tree(frontend)
    lock = frontend / "package-lock.json"
    if not lock.is_file():
        return None
    if not (frontend / "node_modules").is_dir():
        return "there is no node_modules"
    hidden = frontend / "node_modules" / ".package-lock.json"
    if not hidden.is_file():
        return "node_modules has no .package-lock.json"
    try:
        want, have = _packages(lock), _packages(hidden)
    except (OSError, ValueError) as e:
        return f"a lockfile didn't parse ({e.__class__.__name__})"
    machine = this_machine()
    missing = [p for p in want if p not in have and not other_platform(want[p], machine)]
    extra = [p for p in have if p not in want]
    changed = [p for p in want if p in have and want[p].get("version") != have[p].get("version")]
    if missing or extra or changed:
        parts = [f"{what} {_names(ps)}" for what, ps in
                 (("missing", missing), ("not in package-lock.json", extra), ("at another version", changed)) if ps]
        return "; ".join(parts)
    absent = [p for p, meta in have.items()
              if p.startswith("node_modules/") and not meta.get("link")
              and _installed_version(frontend, p) != meta.get("version")]
    if absent:
        return f"listed as installed but not on disk at that version: {_names(absent)}"
    return None


def _run_npm(argv: list[str], cwd: Path, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout)


def refresh(frontend: Path, npm: str = "npm", timeout: float = 900, runner=None) -> str | None:
    """npm ci in `frontend` if its node_modules is stale; returns why it ran,
    or None if it didn't need to. Refused (nothing run) for a symlink or an
    untrusted lockfile; a failed npm ci raises CalledProcessError with npm's
    output on it, a hung one TimeoutExpired, a missing npm OSError.
    `runner(argv, cwd, timeout)` runs it (ship passes its process-group kill)."""
    reason = stale_reason(frontend)
    if reason is None:
        return None
    for npmrc in (frontend / ".npmrc", frontend.parent / ".npmrc"):
        if npmrc.exists() or npmrc.is_symlink():
            raise Refused(f"{npmrc} could point npm somewhere other than {REGISTRY}")
    try:
        bad = untrusted_entries(frontend)
    except (OSError, ValueError) as e:
        raise Refused(f"package-lock.json didn't parse ({e.__class__.__name__})")
    if bad:
        raise Refused(f"package-lock.json has entries not from {REGISTRY} with an integrity hash, "
                      f"or linking outside frontend: {_names(bad)}")
    argv = [npm, *NPM_CI]
    p = (runner or _run_npm)(argv, frontend, timeout)
    if p.returncode != 0:
        raise subprocess.CalledProcessError(p.returncode, argv, p.stdout, p.stderr)
    return reason


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: scripts/frontend_deps.py <worktree>/frontend", file=sys.stderr)
        return 2
    frontend = Path(os.path.abspath(argv[0]))  # not resolve(): a symlink must stay visible
    try:
        reason = refresh(frontend, npm=os.environ.get("FULLDNA_NPM", "npm"))
    except Refused as e:
        print(f"won't npm ci in {frontend}: {e}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as e:
        print(((e.stdout or "") + (e.stderr or "")).rstrip(), file=sys.stderr)
        print(f"npm ci failed in {frontend} (exit {e.returncode})", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print(f"npm ci timed out in {frontend}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"couldn't run npm in {frontend}: {e}", file=sys.stderr)
        return 1
    if reason:
        print(f"refreshed {frontend}/node_modules with npm ci: {reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
