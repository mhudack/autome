#!/usr/bin/env python3
"""No page crosses the local/UTC seam when handling calendar days.

Two mistakes, mirror images of each other, both silently correct in London.

**Formatting local -> UTC.** `new Date().toISOString().split('T')[0]` is the
UTC date, so west of Greenwich it is already tomorrow for the last hours of
every evening. The habits page began calling it a new day at 8pm in New York.

**Parsing UTC -> local.** `new Date("2026-08-24")` is defined to parse as UTC
MIDNIGHT, so rendering it locally gives the day BEFORE:

    new Date('2026-08-24').toLocaleDateString()   // "Sun, Aug 23" in EDT

That filed a Monday's workouts under Sunday across 52 call sites — charts,
blood tests, supplements, imaging, the dashboard — and made a day of walking
look missing when it was only on the wrong date.

Both are enforced here because both are one-liners that read as formatting,
and neither fails anywhere the author is likely to be sitting.

`new Date().toISOString().split('T')[0]` is the **UTC** date. For every
evening spent west of Greenwich it is already tomorrow, so anything seeded
that way rolls over hours early — the habits page began calling it a new day
at 8pm in New York, on GMT's schedule, which is exactly how it was reported.

It is a seductive line. It is short, it looks like a formatting call, it is the
top answer to "javascript date to yyyy-mm-dd", and it is correct in London,
where this app was written. It had spread to seventeen places across eight
files, including a hook whose own docstring warned against it.

So the rule is enforced rather than remembered: `localDay()` from
`hooks/useToday` is the only way to make a day string, and `utcToday()` is the
single sanctioned exception, named so that using it is a decision.
"""

import os
import re
import sys

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")

# The shapes of the same mistake.
PATTERNS = [
    re.compile(r"toISOString\(\)\s*\.\s*split\(\s*['\"]T['\"]\s*\)\s*\[\s*0\s*\]"),
    re.compile(r"toISOString\(\)\s*\.\s*slice\(\s*0\s*,\s*10\s*\)"),
    re.compile(r"toISOString\(\)\s*\.\s*substring\(\s*0\s*,\s*10\s*\)"),
]

# The one place UTC is the point.
ALLOWED = {
    os.path.join("hooks", "useToday.ts"),
    os.path.join("lib", "datetime.ts"),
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
            if f.endswith((".ts", ".tsx")):
                full = os.path.join(root, f)
                yield os.path.relpath(full, SRC), full


# `new Date(x).toLocaleDateString(...)` for any non-empty x. Bare `new Date()`
# is a real "now" and fine.
DAY_PARSE = re.compile(r"new\s+Date\(\s*[^)\s][^)]*\)\s*\.\s*toLocaleDateString")

# Constructed from parts — `new Date(y, m, d)` — is the LOCAL constructor and
# is the correct way to do this by hand.
MULTI_ARG = re.compile(r"new\s+Date\([^,)]+,[^)]*\)\s*\.\s*toLocaleDateString")


def test_no_day_strings_parsed_as_utc():
    """The bug that filed Monday's workouts under Sunday."""
    offenders = []
    for rel, full in sources():
        if rel in ALLOWED:
            continue
        with open(full) as fh:
            for n, line in enumerate(fh, 1):
                if DAY_PARSE.search(line) and not MULTI_ARG.search(line):
                    offenders.append(f"{rel}:{n}")
    check("no day string is parsed as UTC midnight", not offenders,
          "use formatDay() from lib/datetime — " + ", ".join(offenders[:6]))


def test_the_day_helper_exists():
    path = os.path.join(SRC, "lib", "datetime.ts")
    with open(path) as fh:
        s = fh.read()
    check("formatDay is exported", "export function formatDay" in s)
    check("parseDay is exported", "export function parseDay" in s)
    # The local constructor is the whole point — new Date(y, m-1, d).
    check("parseDay builds a local date from parts",
          "new Date(Number(" in s and "Number(m[2]) - 1" in s)
    check("parseDay ignores a zone for a bare day",
          "!bare" in s, "a calendar day has no zone to convert between")


def test_no_utc_day_strings():
    offenders = []
    for rel, full in sources():
        if rel in ALLOWED:
            continue
        with open(full) as fh:
            for n, line in enumerate(fh, 1):
                if any(p.search(line) for p in PATTERNS):
                    offenders.append(f"{rel}:{n}")
    check("no page builds a day string from UTC", not offenders,
          "use localDay() from hooks/useToday — " + ", ".join(offenders[:6]))


def test_the_helper_exists_and_is_local():
    path = os.path.join(SRC, "hooks", "useToday.ts")
    with open(path) as fh:
        s = fh.read()
    check("localDay is exported", "export function localDay" in s)

    # Scoped to localDay's own body, not the file. `shiftDay` lives here too
    # and uses the UTC accessors correctly — a file-wide check failed on it,
    # which is the test being wrong rather than the code.
    start = s.index("export function localDay")
    body = s[start:s.index("\n}", start)]

    # getFullYear/getMonth/getDate are the LOCAL accessors. The UTC ones would
    # reintroduce the whole bug behind a correct-looking name.
    for accessor in ("getFullYear()", "getMonth()", "getDate()"):
        check(f"localDay uses {accessor}", accessor in body)
    for wrong in ("getUTCFullYear", "getUTCMonth", "getUTCDate"):
        check(f"localDay does not use {wrong}", wrong not in body)


def test_the_exception_is_named_for_what_it_is():
    """A UTC helper is fine to have; one called `today` is not."""
    path = os.path.join(SRC, "hooks", "useToday.ts")
    with open(path) as fh:
        s = fh.read()
    check("the UTC escape hatch says UTC in its name", "export function utcToday" in s)


def test_the_allowlist_is_not_a_hiding_place():
    """An allowlist that grows is the rule being repealed one file at a time."""
    check("the exempt set stays small", len(ALLOWED) <= 2, f"{sorted(ALLOWED)}")
    for rel in ALLOWED:
        check(f"exempt file {rel} exists", os.path.exists(os.path.join(SRC, rel)))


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
