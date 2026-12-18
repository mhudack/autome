"""MyFitnessPal, Cronometer and MacroFactor nutrition exports (HUD-27).

Implements backend/services/imports/contract.py:

    FORMATS                  ("myfitnesspal", "cronometer", "macrofactor")
    detect(path, head)       → a vendor | None   (by content, never filename)
    parse(path, ctx)         → ParseResult        PURE; `food_log` records
    load(conn, result, ctx)  → ImportSummary      window replacement, one
                                                  owner per day, one transaction

`detect` names the vendor whenever a layout it writes is recognized, even
when `parse` will then refuse the file (Cronometer servings without
nutrients). It returns None for anything else, including an exercise-only
MyFitnessPal zip and any workbook that isn't MacroFactor's.

`summary.detected` carries enums, counts and dates only: vendor, layouts,
container, encoding, date_order, decimal_mark, energy_unit(_source),
granularity, date_from, date_to, days, unknown_columns, verified,
day_completed.

Spec: docs/plans/hud-27-nutrition-import.md.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .errors import CODES, COPY, LABELS
from .formats import LAYOUTS, VENDOR_LABEL, VENDORS
from .load import load, delete_import
from .parse import SKIP_REASONS, parse
from .read import read

FORMATS = VENDORS

__all__ = ["FORMATS", "SKIP_REASONS", "CODES", "COPY", "LABELS", "LAYOUTS", "VENDOR_LABEL", "VERIFIED_VENDORS", "DISABLED_VENDORS",
           "detect", "parse", "load", "delete_import"]

# Vendors whose layouts have been checked against a real export (HUD-74).
# Informational: every vendor is open to everyone. A
# misread file is refused by the plausibility gates rather than stored.
VERIFIED_VENDORS: frozenset = frozenset()

# A kill switch: a vendor listed here is refused for everyone, before its
# file is read. Empty unless a vendor's export changes under us.
DISABLED_VENDORS: frozenset = frozenset()


def detect(path: Path, head: bytes) -> Optional[str]:
    """The vendor whose export this is, from its content, or None. Never
    raises."""
    try:
        r = read(Path(path))
    except Exception:  # noqa: BLE001 — detection must not raise
        return None
    vendors = {LAYOUTS[t.layout].vendor for t in r.tables if t.layout}
    return vendors.pop() if len(vendors) == 1 else None
