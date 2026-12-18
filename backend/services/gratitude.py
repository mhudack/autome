"""Gratitude journal (HUD-320): the rules and the queries, shared by the
REST routes, the diary and the MCP tools.

Per person and off by default (`gratitude.enabled`). Every statement names
the owner. Nothing here logs item text, and nothing sends an analytics event.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, timedelta
from typing import Any, Optional

logger = logging.getLogger(__name__)

PREF_KEY = "gratitude.enabled"
TIME_KEY = "gratitude.time"
DEFAULT_TIME = "21:00"
MIN_ITEM_COUNT = 1
MAX_ITEM_COUNT = 3
ITEM_COUNT = MAX_ITEM_COUNT
MAX_ITEM_CHARS = 2000
MAX_HISTORY = 365
TABLES = ("gratitude_entries",)
# The SQL tool's view (mcp_server/dna_server.py): owned AND shown only while
# gratitude.enabled is true.
SQL_PREF_GATED = {t: PREF_KEY for t in TABLES}

MAX_RAW_CHARS = 4000
# NUL and lone surrogates can't be stored (Postgres refuses them, which was a 500).
_BAD_CHARS = re.compile("[\x00\ud800-\udfff]")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class Invalid(ValueError):
    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


def valid_time(value: Any) -> bool:
    return isinstance(value, str) and bool(_TIME_RE.match(value))


def parse_date(raw: Any) -> date:
    if not isinstance(raw, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", raw):
        raise Invalid("date must be YYYY-MM-DD")
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise Invalid("date must be YYYY-MM-DD") from None


def check_date(day: date, today: date) -> None:
    """A day up to one day ahead of the person's today (a traveler's clock
    can be a day ahead of the zone the server guessed); no more."""
    if day < date(2000, 1, 1):
        raise Invalid("date is too early")
    if day > today + timedelta(days=1):
        raise Invalid("date is in the future")


def clean_items(raw: Any) -> list[str]:
    """One to three trimmed strings, each at most 2000 characters, not all blank."""
    if not isinstance(raw, list) or not (MIN_ITEM_COUNT <= len(raw) <= MAX_ITEM_COUNT):
        raise Invalid(f"items must be a list of {MIN_ITEM_COUNT} to {MAX_ITEM_COUNT} strings")
    out = []
    for it in raw:
        if not isinstance(it, str):
            raise Invalid(f"items must be a list of {MIN_ITEM_COUNT} to {MAX_ITEM_COUNT} strings")
        # Bounded before any work on it: padding can't be longer than this.
        if len(it) > MAX_RAW_CHARS or len(it.strip()) > MAX_ITEM_CHARS:
            raise Invalid(f"each item must be at most {MAX_ITEM_CHARS} characters")
        if _BAD_CHARS.search(it):
            raise Invalid("items can't contain control or invalid characters")
        it = it.strip()
        if len(it) > MAX_ITEM_CHARS:
            raise Invalid(f"each item must be at most {MAX_ITEM_CHARS} characters")
        out.append(it)
    if not any(out):
        raise Invalid("write at least one thing")
    return out


# ── The toggle ─────────────────────────────────────────────────────────────

def _json_value(row):
    value = row["value"] if hasattr(row, "keys") else row[0]
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _pref(conn, user_id, key):
    try:
        return _json_value(conn.execute(
            "SELECT value FROM user_preferences WHERE user_id = ? AND key = ?",
            [user_id, key]).fetchone() or {"value": None})
    except Exception:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return None


def pref_enabled(conn, user_id, key: str) -> bool:
    """True only when the person's own preference `key` is JSON true (the
    SQL tool's SQLite path, for every pref-gated table)."""
    return bool(user_id) and _pref(conn, user_id, key) is True


def enabled(conn, user_id) -> bool:
    """True only when the person's own `gratitude.enabled` is JSON true. Any
    error, a missing row or any other value is off: closed."""
    if not user_id:
        return False
    return _pref(conn, user_id, PREF_KEY) is True


def reminder_time(conn, user_id) -> str:
    v = _pref(conn, user_id, TIME_KEY)
    return v if valid_time(v) else DEFAULT_TIME


# ── Entries ────────────────────────────────────────────────────────────────

def _items(value) -> list[str]:
    if isinstance(value, str):
        value = json.loads(value)
    return [str(x) for x in value]


def _entry(row) -> dict:
    d = row["entry_date"]
    return {"date": d.isoformat() if hasattr(d, "isoformat") else str(d), "items": _items(row["items"])}


def entry_for(conn, user_id, day: date) -> Optional[dict]:
    row = conn.execute(
        "SELECT entry_date, items FROM gratitude_entries WHERE user_id = ? AND entry_date = ?",
        [user_id, day]).fetchone()
    return _entry(row) if row else None


def items_for(conn, user_id, day: date) -> Optional[list[str]]:
    e = entry_for(conn, user_id, day)
    return e["items"] if e else None


def upsert(conn, user_id, day: date, items: list[str]) -> dict:
    row = conn.execute(
        "INSERT INTO gratitude_entries (user_id, entry_date, items) VALUES (?, ?, ?::jsonb) "
        "ON CONFLICT (user_id, entry_date) DO UPDATE SET items = EXCLUDED.items, "
        "updated_at = CURRENT_TIMESTAMP RETURNING entry_date, items",
        [user_id, day, json.dumps(items)]).fetchone()
    return _entry(row)


def history(conn, user_id, limit: int = 60, before: Optional[date] = None) -> list[dict]:
    limit = max(1, min(int(limit), MAX_HISTORY))
    if before is not None:
        rows = conn.execute(
            "SELECT entry_date, items FROM gratitude_entries WHERE user_id = ? AND entry_date < ? "
            "ORDER BY entry_date DESC LIMIT ?", [user_id, before, limit]).fetchall()
    else:
        rows = conn.execute(
            "SELECT entry_date, items FROM gratitude_entries WHERE user_id = ? "
            "ORDER BY entry_date DESC LIMIT ?", [user_id, limit]).fetchall()
    return [_entry(r) for r in rows]


def in_range(conn, user_id, start: date, end: date) -> list[dict]:
    rows = conn.execute(
        "SELECT entry_date, items FROM gratitude_entries WHERE user_id = ? "
        "AND entry_date BETWEEN ? AND ? ORDER BY entry_date DESC",
        [user_id, start, end]).fetchall()
    return [_entry(r) for r in rows]
