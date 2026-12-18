"""Books, movies and TV recommendations (HUD-392): the rules and the queries,
shared by the REST routes (routers/recommendations.py) and the MCP tools
(add_recommendation and the rest in mcp_server/dna_server.py).

Claude adds an item when it recommends a specific title and the person says
they want it; the person then moves it through queued, in_progress, done or
dropped and rates it. Every statement names the owner. Nothing here logs
titles or notes, and nothing sends an analytics event.

Validation is pure (no database) so it can be tested without one.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Optional

TABLE = "media_recommendations"
MEDIA_TYPES = ("book", "movie", "tv")
STATUSES = ("queued", "in_progress", "done", "dropped")
RATINGS = ("loved", "liked", "meh", "disliked")
# A rating is held only once the person has finished or given up on the item.
RATED_STATUSES = ("done", "dropped")
DEFAULT_RECOMMENDED_BY = "Claude"

MAX_CHARS = {
    "title": 300, "creator": 300, "why": 1000, "where_to_watch": 300,
    "recommended_by": 100, "notes": 4000,
}
MIN_YEAR, MAX_YEAR = 1000, 2200
DEFAULT_LIMIT = 100
MAX_LIMIT = 500

COLUMNS = ("id", "user_id", "media_type", "title", "creator", "year", "status", "rating", "why",
           "where_to_watch", "recommended_by", "notes", "created_at", "updated_at", "completed_at")
UPDATABLE = ("media_type", "title", "creator", "year", "status", "rating", "why",
             "where_to_watch", "recommended_by", "notes")

# NUL and lone surrogates can't be stored (Postgres refuses them, which was a 500).
_BAD_CHARS = re.compile("[\x00\ud800-\udfff]")
_SPACE = re.compile(r"\s+")


class Invalid(ValueError):
    def __init__(self, field: str, message: str):
        super().__init__(f"{field} {message}")
        self.field = field
        self.message = message

    @property
    def detail(self) -> str:
        return f"{self.field} {self.message}"


class NotFound(LookupError):
    pass


class Conflict(ValueError):
    pass


# ── Validation (pure) ──────────────────────────────────────────────────────

def clean_choice(field: str, value: Any, allowed: tuple) -> str:
    if not isinstance(value, str) or value.strip().lower() not in allowed:
        raise Invalid(field, "must be one of " + ", ".join(allowed))
    return value.strip().lower()


def clean_text(field: str, value: Any, *, required: bool = False) -> Optional[str]:
    """A trimmed string within the field's cap; blank is None (or an error when
    required). A title also has its inner whitespace collapsed, so
    "Dune  " and "dune" are one row."""
    if value is None:
        if required:
            raise Invalid(field, "is required")
        return None
    if not isinstance(value, str):
        raise Invalid(field, "must be text")
    cap = MAX_CHARS[field]
    # Bounded before any work on it: padding can't be longer than this.
    if len(value) > cap * 4:
        raise Invalid(field, f"must be at most {cap} characters")
    if _BAD_CHARS.search(value):
        raise Invalid(field, "can't contain control or invalid characters")
    value = _SPACE.sub(" ", value).strip() if field == "title" else value.strip()
    if not value:
        if required:
            raise Invalid(field, "is required")
        return None
    if len(value) > cap:
        raise Invalid(field, f"must be at most {cap} characters")
    return value


def clean_year(value: Any) -> Optional[int]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise Invalid("year", "must be a whole number")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,5}", value.strip()):
        value = int(value.strip())
    if not isinstance(value, int):
        raise Invalid("year", "must be a whole number")
    if not MIN_YEAR <= value <= MAX_YEAR:
        raise Invalid("year", f"must be between {MIN_YEAR} and {MAX_YEAR}")
    return value


def clean_id(value: Any) -> int:
    if isinstance(value, bool):
        raise Invalid("id", "must be a whole number")
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value.strip()):
        value = int(value.strip())
    if not isinstance(value, int) or value < 1 or value > 2**31 - 1:
        raise Invalid("id", "must be a whole number")
    return value


def clean_new(media_type: Any, title: Any, creator: Any = None, year: Any = None, why: Any = None,
              where_to_watch: Any = None, recommended_by: Any = None) -> dict:
    """The fields of an add. `recommended_by` None means "not given"."""
    return {
        "media_type": clean_choice("media_type", media_type, MEDIA_TYPES),
        "title": clean_text("title", title, required=True),
        "creator": clean_text("creator", creator),
        "year": clean_year(year),
        "why": clean_text("why", why),
        "where_to_watch": clean_text("where_to_watch", where_to_watch),
        "recommended_by": clean_text("recommended_by", recommended_by),
    }


def clean_changes(fields: dict) -> dict:
    """The validated subset of an update: only the keys given. Unknown keys are
    refused rather than ignored, so a typo can't look like success."""
    unknown = sorted(set(fields) - set(UPDATABLE))
    if unknown:
        raise Invalid(unknown[0], "is not a field that can be changed")
    out: dict = {}
    for key, value in fields.items():
        if key == "media_type":
            out[key] = clean_choice(key, value, MEDIA_TYPES)
        elif key == "status":
            out[key] = clean_choice(key, value, STATUSES)
        elif key == "rating":
            out[key] = None if value is None else clean_choice(key, value, RATINGS)
        elif key == "year":
            out[key] = clean_year(value)
        elif key == "title":
            out[key] = clean_text(key, value, required=True)
        elif key == "recommended_by":
            # NOT NULL: blank puts the default back.
            out[key] = clean_text(key, value) or DEFAULT_RECOMMENDED_BY
        else:
            out[key] = clean_text(key, value)
    if not out:
        raise Invalid("update", "needs at least one field to change")
    return out


# ── Queries ────────────────────────────────────────────────────────────────

def _iso(v):
    return v.isoformat() if isinstance(v, (datetime, date)) else v


def row_json(row) -> dict:
    return {c: _iso(row[c]) for c in COLUMNS}


def add(conn, user_id: int, **fields) -> dict:
    """Upsert on (media_type, title, year). A repeat fills in what it supplies
    (creator, why, where_to_watch, recommended_by) and leaves status, rating,
    notes and anything it doesn't supply alone. `created` says which happened.
    The caller commits."""
    f = clean_new(**fields)
    row = conn.execute(
        "INSERT INTO media_recommendations "
        "(user_id, media_type, title, creator, year, why, where_to_watch, recommended_by) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, COALESCE(?, 'Claude')) "
        "ON CONFLICT (user_id, media_type, lower(btrim(title)), COALESCE(year, 0)) DO UPDATE SET "
        "creator = COALESCE(EXCLUDED.creator, media_recommendations.creator), "
        "why = COALESCE(EXCLUDED.why, media_recommendations.why), "
        "where_to_watch = COALESCE(EXCLUDED.where_to_watch, media_recommendations.where_to_watch), "
        "recommended_by = COALESCE(?, media_recommendations.recommended_by), "
        "updated_at = CURRENT_TIMESTAMP "
        "RETURNING *, (xmax = 0) AS created",
        [user_id, f["media_type"], f["title"], f["creator"], f["year"], f["why"],
         f["where_to_watch"], f["recommended_by"], f["recommended_by"]]).fetchone()
    out = row_json(row)
    out["created"] = bool(row["created"])
    return out


def get_one(conn, user_id: int, rec_id: Any) -> dict:
    row = conn.execute("SELECT * FROM media_recommendations WHERE id = ? AND user_id = ?",
                       [clean_id(rec_id), user_id]).fetchone()
    if not row:
        raise NotFound("recommendation not found")
    return row_json(row)


def list_for(conn, user_id: int, media_type: Any = None, status: Any = None,
             include_dropped: bool = True, limit: Any = None) -> list[dict]:
    """Newest first. An explicit status wins over include_dropped."""
    where, params = ["user_id = ?"], [user_id]
    if media_type is not None:
        where.append("media_type = ?")
        params.append(clean_choice("media_type", media_type, MEDIA_TYPES))
    if status is not None:
        where.append("status = ?")
        params.append(clean_choice("status", status, STATUSES))
    elif not include_dropped:
        where.append("status <> 'dropped'")
    try:
        n = DEFAULT_LIMIT if limit is None else int(limit)
    except (TypeError, ValueError):
        raise Invalid("limit", "must be a whole number") from None
    n = max(1, min(n, MAX_LIMIT))
    rows = conn.execute(
        f"SELECT * FROM media_recommendations WHERE {' AND '.join(where)} "
        "ORDER BY created_at DESC, id DESC LIMIT ?", params + [n]).fetchall()
    return [row_json(r) for r in rows]


def update(conn, user_id: int, rec_id: Any, fields: dict) -> dict:
    """Change the given fields. completed_at is set when status moves to done,
    cleared when it moves out of done and left alone when done is set again. A
    rating is refused with a status of queued or in_progress; moving back to
    one of those drops the old rating unless a new one is given (and that is
    refused). The caller commits."""
    rid = clean_id(rec_id)
    ch = clean_changes(fields)
    cur = conn.execute("SELECT * FROM media_recommendations WHERE id = ? AND user_id = ? FOR UPDATE",
                       [rid, user_id]).fetchone()
    if not cur:
        raise NotFound("recommendation not found")
    status = ch.get("status", cur["status"])
    if ch.get("rating") is not None and status not in RATED_STATUSES:
        raise Invalid("rating", "can only be set when status is done or dropped")
    if "rating" not in ch and status not in RATED_STATUSES and cur["rating"] is not None:
        ch["rating"] = None
    sets, params = [f"{c} = ?" for c in ch], list(ch.values())
    if "status" in ch:
        if status == "done" and cur["status"] != "done":
            sets.append("completed_at = CURRENT_TIMESTAMP")
        elif status != "done":
            sets.append("completed_at = NULL")
    if {"media_type", "title", "year"} & set(ch):
        clash = conn.execute(
            "SELECT id FROM media_recommendations WHERE user_id = ? AND id <> ? AND media_type = ? "
            "AND lower(btrim(title)) = lower(btrim(?)) AND COALESCE(year, 0) = COALESCE(?, 0)",
            [user_id, rid, ch.get("media_type", cur["media_type"]), ch.get("title", cur["title"]),
             ch["year"] if "year" in ch else cur["year"]]).fetchone()
        if clash:
            raise Conflict("another item already has that type, title and year")
    try:
        row = conn.execute(
            f"UPDATE media_recommendations SET {', '.join(sets)}, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND user_id = ? RETURNING *",
            params + [rid, user_id]).fetchone()
    except Exception as e:  # noqa: BLE001 — only the identity index's race is translated
        # Another request took the identity between the check above and here.
        if type(e).__name__ == "UniqueViolation":
            raise Conflict("another item already has that type, title and year") from None
        raise
    return row_json(row)


def delete(conn, user_id: int, rec_id: Any) -> dict:
    rid = clean_id(rec_id)
    row = conn.execute("DELETE FROM media_recommendations WHERE id = ? AND user_id = ? RETURNING id",
                       [rid, user_id]).fetchone()
    if not row:
        raise NotFound("recommendation not found")
    return {"deleted": True, "id": rid}
