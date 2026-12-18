"""Skip a Linux-only test cleanly on another OS (HUD-423).

`skip_unless(...)` goes first in a test's `__main__`. Off Linux (a Mac running
the pre-push hook has no /proc, GNU timeout, GNU date or setsid), under
./scripts/test.sh (FULLDNA_TEST_SUITE=1) it prints "needs X; Linux only" and
exits 0. On Linux it never skips: a missing tool there is a failure, because
a skip is how a gate quietly stops gating.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

_PROBES = {
    "/proc": lambda: os.path.isdir("/proc/self"),
    "GNU timeout": lambda: shutil.which("timeout") is not None,
    "GNU date -d": lambda: subprocess.run(["date", "-d", "@0", "+%s"], capture_output=True, timeout=10).returncode == 0,
    "GNU stat -c": lambda: subprocess.run(["stat", "-c", "%a", "/"], capture_output=True, timeout=10).returncode == 0,
    "setsid": lambda: shutil.which("setsid") is not None,
}


def missing(*needs: str) -> str | None:
    return next((n for n in needs if not _PROBES[n]()), None)


def skip_unless(*needs: str) -> None:
    m = missing(*needs)
    if m and sys.platform != "linux" and os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print(f"needs {m}; Linux only")
        sys.exit(0)

