#!/usr/bin/env python3
"""Every HealthKit call that can raise goes through the exception barrier.

Swift has no `@catch`. An NSException raised inside HealthKit unwinds past
Swift's error handling and aborts the process — and the crash report keeps the
stack while discarding the exception's `reason`, which is the only sentence
that says what was wrong.

That is not hypothetical here. `requestAuthorization` raises for a type
HealthKit will not share, and it took the app down over and over. Each round
the only way to learn which type was at fault was to guess, ship a build, and
read the next crash log. Two of those guesses were wrong, and the second one
shipped with a commit message saying it was fixed.

`ObjCExceptionBarrier` turns that into an error carrying HealthKit's own
explanation. This test exists so the next HealthKit call somebody adds cannot
quietly go around it — which is exactly the kind of drift that put the
correlation type in the read set in the first place.

Reads the Swift source, the way backend/test_owner_bindings.py reads Python to
prove every query is scoped to a user.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile

IOS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ios", "App")
PLUGIN = os.path.join(IOS, "App", "HealthKitPlugin.swift")
BARRIER_H = os.path.join(IOS, "App", "ObjCExceptionBarrier.h")
BARRIER_M = os.path.join(IOS, "App", "ObjCExceptionBarrier.m")
BRIDGE = os.path.join(IOS, "App", "App-Bridging-Header.h")
SYNC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "scripts", "sync-ios-sources.rb")

# HealthKit calls that are documented or observed to raise NSException.
RAISERS = [
    "store.requestAuthorization(",
    "store.save(",
    "store.delete(",
]

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def src(path):
    with open(path) as f:
        return f.read()


def test_the_barrier_exists():
    for path, what in ((BARRIER_H, "header"), (BARRIER_M, "implementation"),
                       (BRIDGE, "bridging header")):
        check(f"{what} present", os.path.exists(path), path)
    check("implementation actually catches",
          "@catch" in src(BARRIER_M) and "NSException" in src(BARRIER_M))
    check("the reason is preserved", "reason" in src(BARRIER_M),
          "an exception without its reason is the crash report we already had")
    check("bridging header imports it", "ObjCExceptionBarrier.h" in src(BRIDGE))


def test_the_build_is_wired_by_script():
    """`npx cap sync ios` rewrites the project file. If the bridging header
    setting is only checked in, a sync drops it and the build fails in a way
    that reads as unrelated to anything anybody just did."""
    s = src(SYNC)
    check("sync script sets the bridging header", "SWIFT_OBJC_BRIDGING_HEADER" in s)
    check("sync script compiles .m files", "'m'" in s or '"m"' in s or "m]" in s)


def test_every_raising_call_is_guarded():
    """The point of the whole exercise."""
    s = src(PLUGIN)
    for call in RAISERS:
        found = 0
        for m in re.finditer(re.escape(call), s):
            found += 1
            # Walk back to the nearest `guarded(` and make sure it opens a
            # block that has not closed before this call.
            before = s[:m.start()]
            g = before.rfind("guarded(")
            check(f"{call} at offset {m.start()} is inside guarded()",
                  g != -1 and before.count("{", g) > before.count("}", g),
                  "raises an ObjC exception and Swift cannot catch it")
        check(f"found {call} calls", found > 0, "pattern no longer matches — update RAISERS")


def test_quantities_are_finite():
    """HKQuantity raises for a non-finite value, and these numbers come off the
    network — Postgres REAL can hold NaN and JSON will carry it."""
    s = src(PLUGIN)
    check("nutrient values are checked for finiteness", "isFinite" in s)
    check("both the nutrient loop and alcohol check it", s.count("isFinite") >= 2,
          f"only {s.count('isFinite')} check(s)")


def test_no_breadcrumb_left_behind():
    """The one-attempt-per-build guard was a workaround for not being able to
    catch. With the barrier it is unreachable, and unreachable safety code
    reads as a live protection to whoever finds it next."""
    check("the breadcrumb is gone", "authAttemptKey" not in src(PLUGIN))


def test_the_barrier_actually_catches():
    """Compile and run it, rather than trusting that @catch does what it says.

    A safety net nobody has seen work is not a safety net. This builds the real
    ObjCExceptionBarrier.m against a Swift caller, raises an NSException inside
    the block, and checks three things: the process survives, the error comes
    back, and the exception's `reason` is still attached — that last one being
    the half a crash report discards and the entire reason for doing this
    instead of reading another crash log.

    Needs a Swift toolchain, so it does not run on the Linux CI box. That is a
    real hole and this says so out loud rather than passing quietly; the source
    checks above are what guard the invariant everywhere, and this proves the
    mechanism they are guarding.
    """
    if not shutil.which("xcrun"):
        print("  \033[33mNOT RUN\033[0m  needs a Swift toolchain (macOS only) — "
              "the source checks above still ran")
        return

    with tempfile.TemporaryDirectory() as tmp:
        for f in ("ObjCExceptionBarrier.h", "ObjCExceptionBarrier.m"):
            shutil.copy(os.path.join(IOS, "App", f), tmp)
        shutil.copy(os.path.join(IOS, "AppTests", "BarrierProof.swift"),
                    os.path.join(tmp, "main.swift"))
        with open(os.path.join(tmp, "bridge.h"), "w") as f:
            f.write('#import "ObjCExceptionBarrier.h"\n')

        build = subprocess.run(
            ["xcrun", "swiftc", "-import-objc-header", "bridge.h",
             "ObjCExceptionBarrier.m", "main.swift", "-o", "proof"],
            cwd=tmp, capture_output=True, text=True)
        check("the proof compiles", build.returncode == 0, build.stderr[-300:])
        if build.returncode != 0:
            return

        run = subprocess.run([os.path.join(tmp, "proof")], capture_output=True, text=True)
        for line in run.stdout.splitlines():
            print(f"    {line}")
        check("the barrier catches, keeps the reason, and survives",
              run.returncode == 0, run.stdout[-300:])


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
