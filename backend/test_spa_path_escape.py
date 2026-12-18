#!/usr/bin/env python3
"""The SPA catch-all serves files from the frontend build and nowhere else.

The build directory must remain the boundary after URL decoding.

`python backend/test_spa_path_escape.py`.
"""

import os
import pathlib
import re
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.utils.paths import file_within  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def test_file_within():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        dist = tmp / "dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "favicon.svg").write_text("<svg/>")
        (tmp / "secret.txt").write_text("outside the build")
        os.symlink(tmp / "secret.txt", dist / "link.txt")

        check("a file in the build", file_within(dist, "favicon.svg") == (dist / "favicon.svg").resolve())
        check("a directory is not a file", file_within(dist, "assets") is None)
        check("a missing file", file_within(dist, "wiki/Atlas") is None)
        for escape in ("../secret.txt", "assets/../../secret.txt", "../../../../../../etc/hostname",
                       str(tmp / "secret.txt"), "link.txt"):
            check(f"{escape!r} stays inside", file_within(dist, escape) is None)


def test_the_catch_all_uses_it():
    """main.py can't be imported here (sentry_sdk isn't installed outside the
    image), so read the route: it must go through file_within, and no other
    FileResponse in it may take a path built from the request."""
    src = (ROOT / "backend" / "main.py").read_text()
    m = re.search(r"async def serve_spa\(.*?\n(?=\S)", src, re.S)
    body = m.group(0) if m else ""
    check("serve_spa found", bool(body))
    check("it resolves through file_within", "file_within(FRONTEND_DIR, full_path)" in body)
    check("and never joins the raw path", "FRONTEND_DIR / full_path" not in body)


def _run():
    for t in (test_file_within, test_the_catch_all_uses_it):
        print(t.__name__)
        t()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
