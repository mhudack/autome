#!/usr/bin/env python3
"""No <img> points at our own API with a bare src.

An `<img src>` cannot authenticate. The native build's webview runs on
`capacitor://localhost`, so a root-relative src never reaches the API at all;
and the bearer token is attached by a shim that wraps `window.fetch`, which an
image tag does not use. On the web a cookie covers both, so the mistake is
invisible exactly where it is made.

This has now shipped three times — first the wiki's two renderers, then food
photos, then all five progress photos, each found by someone opening the phone
and seeing blank rectangles. `AuthedImage` fetches the bytes and hands the tag
a blob, which works in both places; the rule is that anything of ours goes
through it.

External images are not the target. A Google avatar or a book cover has no
session to attach and is correctly a plain tag.
"""

import os
import re
import sys

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")

# `<img ... src={`/api/...`} ...>` or "/api/..." or /wiki-images/ — ours.
OURS = re.compile(
    r"""<img\b[^>]*?\bsrc=\{?["'`]/(api|wiki-images)/""",
    re.S,
)
# The same paths wrapped in assetUrl() — right origin, still no credentials.
ASSET_WRAPPED = re.compile(
    r"""<img\b[^>]*?\bsrc=\{assetUrl\(""",
    re.S,
)

ALLOWED = {
    # The one component whose job is to render a plain tag for images that are
    # NOT ours; it routes anything under /wiki-images/ to AuthedImage first.
    os.path.join("components", "wiki", "WikiImage.tsx"),
}

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def sources():
    for root, _, files in os.walk(SRC):
        for f in files:
            if f.endswith((".tsx", ".ts")):
                full = os.path.join(root, f)
                yield os.path.relpath(full, SRC), full


def test_no_bare_img_at_our_own_api():
    offenders = []
    for rel, full in sources():
        if rel in ALLOWED:
            continue
        with open(full) as fh:
            text = fh.read()
        for pattern, why in ((OURS, "root-relative"), (ASSET_WRAPPED, "assetUrl")):
            for m in pattern.finditer(text):
                line = text[:m.start()].count("\n") + 1
                offenders.append(f"{rel}:{line} ({why})")
    check("every image of ours goes through AuthedImage", not offenders,
          "use <AuthedImage> — " + ", ".join(offenders[:6]))


def test_authed_image_exists_and_fetches():
    path = os.path.join(SRC, "components", "common", "AuthedImage.tsx")
    check("AuthedImage exists", os.path.exists(path))
    with open(path) as fh:
        s = fh.read()
    check("it fetches rather than linking", "fetch(src" in s)
    check("it hands the tag an object URL", "createObjectURL" in s)
    check("it revokes the object URL", "revokeObjectURL" in s,
          "a blob per image per render leaks the decoded bytes otherwise")


def test_there_is_only_one_of_them():
    """There were two — AuthedImage and an unused AuthImage that had drifted
    into a near-copy. Two components for one job is how half the call sites
    end up on the one nobody maintains."""
    common = os.path.join(SRC, "components", "common")
    imagey = [f for f in os.listdir(common)
              if re.fullmatch(r"Auth\w*Image\.tsx", f)]
    check("exactly one authed-image component", len(imagey) == 1, f"{imagey}")


def test_the_allowlist_stays_small():
    check("only the dispatcher is exempt", len(ALLOWED) <= 1, f"{sorted(ALLOWED)}")
    for rel in ALLOWED:
        check(f"exempt file {rel} exists", os.path.exists(os.path.join(SRC, rel)))
        with open(os.path.join(SRC, rel)) as fh:
            s = fh.read()
        check("the exempt file routes ours to AuthedImage", "AuthedImage" in s)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            fn()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
