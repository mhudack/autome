"""User preferences: the settings that aren't goals.

Key/value, namespaced with a dot. Reads return everything at once because
there are few of them and the client wants them all on load; writes are a
partial merge, so a client that knows about one key can't wipe the others by
sending only what it knows.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth.dependencies import require_auth, User
from ..database import get_db_context
from ..services.units import ENUMS as _UNIT_ENUMS

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/preferences", tags=["preferences"])

# Defaults live here rather than in the client, so every reader agrees about
# what an unset preference means.
DEFAULTS: dict[str, Any] = {
    "tides.enabled": False,
    "tides.station_id": None,
    "tides.station_name": None,
    # HUD-66: whether to show the APOE result. "ask" (hidden until the person
    # chooses), "show" or "hide"; anything but "show" hides it on every path
    # (backend/services/disclosure.py). Accounts that had already been shown
    # it were moved to "show" by m170.
    "genome.apoe_disclosure": "ask",
    # HUD-140: GLP-1 tracking, per person, off by default. Only JSON true
    # turns it on, everywhere (the API's 404s, the MCP tools, and the SQL
    # tool's row-level security via hh_pref_on). Off keeps the data.
    "glp1.enabled": False,
    # HUD-146: which country's labels the GLP-1 checks use, "US", "UK" or
    # "EU". Unset (None) means "from the primary address"
    # (backend/services/glp1/store.py region()).
    "glp1.region": None,
    # HUD-320: the gratitude journal, per person, off by default; same rule
    # as glp1.enabled (404s, MCP tools, reader policy via hh_pref_on). Its
    # time is the local "HH:MM" (24 hour) the person wants to be asked at.
    "gratitude.enabled": False,
    "gratitude.time": "21:00",
    # HUD-435: Habits, per person, ON unless the person turns it off (it
    # predates the toggle). Only JSON false hides it: the habit tools leave
    # the MCP list and universal search skips habits; the web and iOS app
    # hide the card, the menu item and the page. Off keeps every habit and
    # its history. There are no habit reminders to stop.
    "habits.enabled": True,
    # HUD-294: the dashboard's "Get set up" module is hidden. Per person, so
    # hiding it on the phone hides it on the web; Settings brings it back.
    "setup.hidden": False,
    # HUD-43: the weekly digest, email and push, on unless turned off.
    "digest.enabled": True,
    # HUD-413: the dashboard's modules, in the person's order, and which are
    # hidden: {"order": [ids], "hidden": [ids]}. None is the default layout.
    # The ids belong to the client (frontend/src/lib/dashboardLayout.ts),
    # which drops any it doesn't know, so only the shape is checked here.
    "dashboard.layout": None,
    # HUD-143: the setup question "do you take a GLP-1 medicine?" has been
    # answered (either way), so it isn't asked again. Written by the web app
    # and the iOS build since HUD-143; listed here so HUD-415's allowlist
    # doesn't start refusing it on phones.
    "glp1.setup_answered": False,
    # HUD-425: display units, one per kind of quantity (services/units.py).
    # None here means "not chosen": GET returns each one resolved, the
    # stored value or else the default from the primary address (a US
    # address gives lb, lb, f, mi, ftin; anything else kg, kg, c, km, cm),
    # so it is never None to a client. Storage stays kg, C, km, cm.
    "units.body_weight": None,
    "units.lifting": None,
    "units.temperature": None,
    "units.distance": None,
    "units.height": None,
    "units.labs": None,     # HUD-123: si | us
    # Configurable lifts shown in the Workouts page's "Focus lifts" band.
    # None means the default three (Bench Press, Squat, Deadlift); otherwise a
    # short list of distinct exercise names.
    "workouts.focus_lifts": None,
    # Compact opaque 16-hex hashes of DNA insight titles marked reviewed by the
    # user so handled findings stay quiet across devices without storing raw
    # condition names or APOE text in user_preferences.
    "dna.reviewed_insights": None,
    # Compact opaque 16-hex hashes for cross-record correlations (never stores
    # raw biomarker, gene, condition, or APOE text).
    "correlations.dismissed": None,
    "correlations.pinned": None,
    "correlations.baseline": None,
}

# HUD-415: PUT stores only the keys above. An unknown key is refused, so a
# future gate read by hh_pref_on can't be pre-written as true before it
# exists, and nothing else can be parked in user_preferences. Every key here
# must also match sql_reader._PREF_KEY_RE (test_preferences_allowlist.py).
#
# And no value bigger than this, serialized as JSON (the largest real one,
# dashboard.layout at its limits, is about 2.9 KB).
MAX_VALUE_BYTES = 4096

# Keys that take only true or false (HUD-140, security G4): the SQL tool's
# reader policy reads exactly 'true'::jsonb, so "yes" or 1 must not be
# stored looking like "on" to one reader and "off" to another.
BOOLEAN_KEYS = frozenset({"glp1.enabled", "gratitude.enabled", "habits.enabled", "setup.hidden",
                          "digest.enabled", "glp1.setup_answered"})

# Keys that take only one of a fixed set of values (HUD-146).
ENUM_KEYS: dict[str, tuple] = {"glp1.region": ("US", "UK", "EU"), **_UNIT_ENUMS}


LAYOUT_ID = re.compile(r"[a-z0-9_]{1,32}")
LAYOUT_MAX_IDS = 40
FOCUS_LIFTS_MAX = 12
FOCUS_LIFT_NAME_MAX = 120
REVIEWED_INSIGHT_KEY = re.compile(r"[a-f0-9]{12,16}")
REVIEWED_INSIGHTS_MAX = 150


def valid_reviewed_insights(value: Any) -> bool:
    """dna.reviewed_insights is None, or a list of up to 150 distinct 12-16 char
    lowercase hex hashes of reviewed DNA insight titles."""
    if value is None:
        return True
    if not isinstance(value, list) or len(value) > REVIEWED_INSIGHTS_MAX:
        return False
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not REVIEWED_INSIGHT_KEY.fullmatch(item) or item in seen:
            return False
        seen.add(item)
    return True


CORRELATIONS_PINNED_MAX = 50
CORRELATIONS_BASELINE_MAX = 60
_ISO_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def valid_correlation_keys(value: Any, max_len: int = REVIEWED_INSIGHTS_MAX) -> bool:
    """List of up to max_len distinct 12-16 char lowercase hex hashes, or None."""
    if value is None:
        return True
    if not isinstance(value, list) or len(value) > max_len:
        return False
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not REVIEWED_INSIGHT_KEY.fullmatch(item) or item in seen:
            return False
        seen.add(item)
    return True


def valid_correlation_baseline(value: Any) -> bool:
    """None, or {hex16: {d: -1|0|1, e: float, f: YYYY-MM-DD, s: YYYY-MM-DD}} (<=60 entries)."""
    if value is None:
        return True
    if not isinstance(value, dict) or len(value) > CORRELATIONS_BASELINE_MAX:
        return False
    for k, v in value.items():
        if not isinstance(k, str) or not REVIEWED_INSIGHT_KEY.fullmatch(k) or not isinstance(v, dict):
            return False
        if set(v) - {"d", "e", "f", "s"}:
            return False
        d_val = v.get("d")
        if isinstance(d_val, bool) or type(d_val) is not int or d_val not in (-1, 0, 1):
            return False
        eff = v.get("e")
        if not isinstance(eff, (int, float)) or isinstance(eff, bool) or not (0.0 <= float(eff) <= 10.0):
            return False
        for dk in ("f", "s"):
            dv = v.get(dk)
            if not isinstance(dv, str) or not _ISO_DAY_RE.fullmatch(dv):
                return False
    return True


def valid_focus_lifts(value: Any) -> bool:
    """workouts.focus_lifts is None, or a list of up to 12 distinct
    non-empty trimmed exercise names."""
    if value is None:
        return True
    if not isinstance(value, list) or len(value) > FOCUS_LIFTS_MAX:
        return False
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            return False
        name = item.strip()
        if not name or len(item) > FOCUS_LIFT_NAME_MAX or item != name or name in seen:
            return False
        seen.add(name)
    return True


def valid_layout(value: Any) -> bool:
    """dashboard.layout is None, or {"order": [...], "hidden": [...]}, each
    a short list of distinct short ids. Nothing else is stored under it."""
    if value is None:
        return True
    if not isinstance(value, dict) or set(value) - {"order", "hidden"}:
        return False
    for ids in value.values():
        if not isinstance(ids, list) or len(ids) > LAYOUT_MAX_IDS or len(set(map(str, ids))) != len(ids):
            return False
        if not all(isinstance(i, str) and LAYOUT_ID.fullmatch(i) for i in ids):
            return False
    return True


class PreferenceUpdate(BaseModel):
    values: dict[str, Any]


@router.get("")
def get_preferences(user: User = Depends(require_auth)):
    """Every preference, with defaults filled in for anything unset."""
    # Read on every app load and after every save: where the browser's zone
    # is kept for reminders sent from cron (HUD-320, services/time_zones.py).
    # Written only when it changed.
    from ..services.time_zones import remember_request_zone
    remember_request_zone(user.user_id)
    from ..services import units
    out = dict(DEFAULTS)
    with get_db_context() as conn:
        for r in conn.execute(
            "SELECT key, value FROM user_preferences WHERE user_id = %s",
            (user.user_id,),
        ).fetchall():
            out[r["key"]] = r["value"]
        # HUD-425: units.* always resolved, never None (the frontend's
        # contract). The address is the person's own row.
        out.update(units.resolve(out, units.primary_address(conn, user.user_id)))
    return out


@router.put("")
def set_preferences(update: PreferenceUpdate, user: User = Depends(require_auth)):
    """Merge the given keys. Unmentioned keys are left alone. A gated
    topic's key (genome.apoe_disclosure) takes only ask / show / hide."""
    from ..services.disclosure import valid_value
    from ..services.gratitude import valid_time
    for key, value in update.values.items():
        # Fixed wording: the key is the client's text and isn't echoed back.
        if key not in DEFAULTS:
            raise HTTPException(400, "unknown preference key")
        try:
            # allow_nan=False: NaN and Infinity aren't JSON, and Postgres's
            # jsonb would refuse them with a 500.
            size = len(json.dumps(value, allow_nan=False).encode("utf-8"))
        except ValueError:
            raise HTTPException(400, "preference value must be finite JSON")
        if size > MAX_VALUE_BYTES:
            raise HTTPException(413, "preference value too large")
        if key in BOOLEAN_KEYS and not isinstance(value, bool):
            raise HTTPException(400, f"{key} must be true or false")
        if key in ENUM_KEYS and not (isinstance(value, str) and value in ENUM_KEYS[key]):
            raise HTTPException(400, f"{key} must be one of {', '.join(ENUM_KEYS[key])}")
        if key == "dashboard.layout" and not valid_layout(value):
            raise HTTPException(400, "dashboard.layout must be {order: [ids], hidden: [ids]}")
        if key == "workouts.focus_lifts" and not valid_focus_lifts(value):
            raise HTTPException(400, "workouts.focus_lifts must be a list of up to 12 distinct exercise names")
        if key == "dna.reviewed_insights" and not valid_reviewed_insights(value):
            raise HTTPException(400, "dna.reviewed_insights must be a list of up to 150 distinct 12-16 hex keys")
        if key == "correlations.dismissed" and not valid_correlation_keys(value, REVIEWED_INSIGHTS_MAX):
            raise HTTPException(400, "correlations.dismissed must be a list of up to 150 distinct 12-16 hex keys")
        if key == "correlations.pinned" and not valid_correlation_keys(value, CORRELATIONS_PINNED_MAX):
            raise HTTPException(400, "correlations.pinned must be a list of up to 50 distinct 12-16 hex keys")
        if key == "correlations.baseline" and not valid_correlation_baseline(value):
            raise HTTPException(400, "correlations.baseline must be a compact map of opaque hex keys")
        if key == "gratitude.time" and not valid_time(value):
            raise HTTPException(400, "gratitude.time must be HH:MM, 00:00 to 23:59")
        if not valid_value(key, value):
            raise HTTPException(400, f"{key} must be one of ask, show, hide")
    with get_db_context() as conn:
        for key, value in update.values.items():
            conn.execute("""
                INSERT INTO user_preferences (user_id, key, value, updated_at)
                VALUES (%s, %s, %s::jsonb, CURRENT_TIMESTAMP)
                ON CONFLICT (user_id, key) DO UPDATE SET
                    value = EXCLUDED.value, updated_at = CURRENT_TIMESTAMP
            """, (user.user_id, key, json.dumps(value)))
        if update.values.get("digest.enabled") is True:
            # Turning it back on lifts an unsubscribe from the email's own link.
            conn.execute("DELETE FROM email_preferences WHERE category = 'digest' AND address = "
                         "(SELECT lower(email) FROM users WHERE id = %s)", (user.user_id,))
        if "genome.apoe_disclosure" in update.values and update.values["genome.apoe_disclosure"] != "show":
            # Drop transient correlation diff baseline whenever APOE disclosure is hidden.
            conn.execute("DELETE FROM user_preferences WHERE user_id = %s AND key = 'correlations.baseline'",
                         (user.user_id,))
        conn.commit()
    if any(
        k in ("genome.apoe_disclosure", "habits.enabled", "glp1.enabled", "units.labs")
        or k.startswith("correlations.")
        for k in update.values
    ):
        from ..services.correlations import invalidate_cache
        invalidate_cache(user.user_id)
    if any(k in ("genome.apoe_disclosure", "units.labs") for k in update.values):
        from ..services.genome_brief import invalidate_inputs_hash_cache
        invalidate_inputs_hash_cache(user.user_id)
        from ..services.dna_insights_cache import invalidate_dna_insights_cache
        invalidate_dna_insights_cache(
            user.user_id,
            include_gwas_tail=("genome.apoe_disclosure" in update.values),
        )
    # No analytics event for any preference change, and in particular for a
    # gated topic's or glp1.enabled (HUD-140, G4): either one's timing says
    # something about the person's health.
    # No analytics event for a change of a gated topic's preference
    # (HUD-109 §4.8, privacy counsel): even without a value, its timing
    # after the APOE page loads is evidence of an unwelcome result.
    return get_preferences(user=user)


def get_preference(conn, user_id: str, key: str) -> Any:
    """One preference, for server-side callers. Never raises."""
    try:
        row = conn.execute(
            "SELECT value FROM user_preferences WHERE user_id = %s AND key = %s",
            (user_id, key),
        ).fetchone()
        return row["value"] if row and row["value"] is not None else DEFAULTS.get(key)
    except Exception:
        logger.exception("preferences: read failed for %s", key)
        return DEFAULTS.get(key)
