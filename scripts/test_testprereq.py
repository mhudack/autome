#!/usr/bin/env python3
"""scripts/testprereq.py skips only off Linux, only under the suite (HUD-423)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testprereq as T  # noqa: E402

failures: list[str] = []


def check(name, cond):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}")
    if not cond:
        failures.append(name)


def _skips(platform, suite):
    old_p, old_e, old_probe = sys.platform, os.environ.get("FULLDNA_TEST_SUITE"), dict(T._PROBES)
    T._PROBES["/proc"] = lambda: False
    sys.platform = platform
    if suite:
        os.environ["FULLDNA_TEST_SUITE"] = "1"
    else:
        os.environ.pop("FULLDNA_TEST_SUITE", None)
    try:
        T.skip_unless("/proc")
        return False
    except SystemExit as e:
        return e.code == 0
    finally:
        sys.platform = old_p
        T._PROBES.update(old_probe)
        if old_e is None:
            os.environ.pop("FULLDNA_TEST_SUITE", None)
        else:
            os.environ["FULLDNA_TEST_SUITE"] = old_e


def _run():
    check("a Mac under the suite skips with exit 0", _skips("darwin", True))
    check("a Mac run directly does not skip", not _skips("darwin", False))
    check("Linux never skips, even under the suite", not _skips("linux", True))
    check("every probe name used by a test exists",
          all(n in T._PROBES for n in ("/proc", "GNU timeout", "GNU date -d", "GNU stat -c", "setsid")))
    check("a present prerequisite reports nothing missing", T.missing() is None)
    print("\n" + ("FAILED: " + ", ".join(failures) if failures else "all passed"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
