#!/usr/bin/env python3
"""The DNA insight contract versions are pinned (HUD-371).

PROMPT_VERSION and PAYLOAD_VERSION feed pipeline_versions' startup
reconcile: when either differs from what is stored, every genome's insights
regenerate about 90 s after the next app start, and a server reload counts
as a start. Review the cost of regeneration before updating these pins.

    .venv/bin/python backend/services/test_pipeline_version_pins.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services.dna_insights import PROMPT_VERSION  # noqa: E402
from backend.services.insight_validator import PAYLOAD_VERSION  # noqa: E402

PINNED = {"PROMPT_VERSION": "2026-09-26.1", "PAYLOAD_VERSION": "2026-09-26.1"}

WHY = ("a bump regenerates every genome's DNA insights at the next app start (a reload counts), "
       "a model run per genome. Review the cost before updating this pin.")


def _run():
    failures = []
    for name, value in (("PROMPT_VERSION", PROMPT_VERSION), ("PAYLOAD_VERSION", PAYLOAD_VERSION)):
        if value == PINNED[name]:
            print(f"  ok   {name} is still {value!r}")
        else:
            print(f"  FAIL {name} is {value!r}, pinned at {PINNED[name]!r}: {WHY}")
            failures.append(name)
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
