"""Nutrition other apps logged to Apple Health (HUD-26, m226).

Pure SQL helpers over `nutrition_imported_daily`, shared by the food routes.
These rows are never in `food_log` and no export reads them: Apple Health is
only ever handed what was logged here.
"""

from __future__ import annotations

import os

# The iOS app's bundle id (frontend/capacitor.config.ts `appId`, kept in step
# by test_food_healthkit_nutrition). Anything of ours in Health is what we
# exported, so reading it back would count the same food twice.
OWN_APP_BUNDLE = os.getenv("APNS_BUNDLE_ID", "com.example.autome")
OWN_APP_NAMES = ("autome",)

# Column → what the day total sums. `name` is the key the API uses.
NUTRIENTS = (
    "calories", "protein_g", "carbs_g", "fat_g", "fiber_g", "sugar_g",
    "sodium_mg", "caffeine_mg", "alcohol_drinks",
)

_COLS = "date, source_bundle, source_name, " + ", ".join(NUTRIENTS) + ", synced_at"


def looks_like_own_app(bundle: str | None, name: str | None = None) -> bool:
    b = (bundle or "").strip().lower()
    if b == OWN_APP_BUNDLE or b.startswith(OWN_APP_BUNDLE + "."):
        return True
    n = (name or "").strip().lower()
    return any(t in n for t in OWN_APP_NAMES) or any(t in b for t in OWN_APP_NAMES)


def _iso(v) -> str:
    return v.isoformat() if hasattr(v, "isoformat") else str(v)[:10]


def row_to_item(r) -> dict:
    out = {"source_bundle": r["source_bundle"], "source_name": r["source_name"]}
    for k in NUTRIENTS:
        out[k] = r[k]
    s = r["synced_at"]
    out["synced_at"] = s.isoformat() if hasattr(s, "isoformat") else (str(s) if s else None)
    return out


def imported_by_day(conn, user_id, lo: str, hi: str) -> dict[str, list[dict]]:
    """{YYYY-MM-DD: [one item per source app]} for one person, lo..hi
    inclusive. Always filtered on the person."""
    rows = conn.execute(
        f"SELECT {_COLS} FROM nutrition_imported_daily "
        "WHERE user_id = %s AND date >= %s AND date <= %s "
        "ORDER BY date, source_name, source_bundle",
        (user_id, lo, hi)).fetchall()
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(_iso(r["date"]), []).append(row_to_item(r))
    return out


def totals(items: list[dict]) -> dict:
    """Sum of a day's imported items, per nutrient. A nutrient no source
    recorded stays None (not recorded), never 0."""
    out: dict = {}
    for k in NUTRIENTS:
        vals = [i[k] for i in items if i.get(k) is not None]
        out[k] = sum(vals) if vals else None
    return out
