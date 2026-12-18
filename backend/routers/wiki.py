"""Wiki API — per-user pages with [[wikilink]] backlinks."""

import asyncio
import functools
import hashlib
import logging
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi import Path as PathParam
from pydantic import BaseModel, Field

from ..auth.dependencies import require_auth, User
from ..database import get_db_context
from ..services import location as loc
from ..services import wiki_cache
from ..services.wiki_concepts import key as wc_key
from ..utils.day import today_for
from ..utils.workout_time import local_date_expr, workout_local_date

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/wiki", tags=["wiki"])

# Match [[...]] but not [[[...]]] etc. Targets up to 500 chars (matches DB).
WIKILINK_RE = re.compile(r"\[\[([^\[\]\n]{1,500})\]\]")

# Mirrors frontend src/components/wiki/MetricEmbed.tsx — the canonical
# title (key) is the wiki page name; aliases below are accepted in
# [[metric:…]] links and folded into the canonical title for backlink
# matching.
METRIC_ALIASES: dict[str, list[str]] = {
    "HRV":            ["hrv", "heart rate variability"],
    "Resting HR":     ["rhr", "resting hr", "resting heart rate"],
    "Blood Pressure": ["bp", "blood pressure"],
    "Readiness":      ["readiness", "readiness score"],
    "Sleep":          ["sleep", "sleep score"],
    "Activity":       ["activity", "activity score"],
}


def _metric_aliases_for_title(title: str) -> list[str]:
    """If `title` is the canonical name of a metric, return all the
    [[metric:…]] alias strings (lower-case) that should also count as a
    backlink to it. Returns [] when title is not a metric."""
    for canon, aliases in METRIC_ALIASES.items():
        if canon.lower() == title.strip().lower():
            return aliases
    return []


def _canonical_link_target(target: str) -> str:
    """Fold `metric:<alias>` to its canonical metric title so wiki_links
    point at the metric's wiki page rather than the raw typed string."""
    m = re.match(r"^\s*metric:\s*(.+?)\s*$", target, re.IGNORECASE)
    if not m:
        return target
    alias = m.group(1).strip().lower()
    for canon, aliases in METRIC_ALIASES.items():
        if alias in aliases:
            return canon
    return target  # unknown metric — leave as-is so authors see the typo


class PageBody(BaseModel):
    content: str = ""


class PageResponse(BaseModel):
    id: int
    title: str
    content: str
    is_daily: bool
    created_at: str
    updated_at: str


def _row_to_page(row, blocks: Optional[list] = None, aliases: Optional[List[str]] = None) -> dict:
    return {
        "id": row["id"],
        "title": row["title"],
        "content": row["content"] or "",
        "mode": row["mode"] if "mode" in row.keys() else "markdown",
        "is_daily": bool(row["is_daily"]),
        "mood": row.get("mood") if hasattr(row, "get") else (row["mood"] if "mood" in row.keys() else None),
        "blocks": blocks or [],
        "aliases": aliases or [],
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    }


def _load_aliases(conn, page_id: int) -> list[str]:
    cursor = conn.execute(
        "SELECT alias FROM wiki_aliases WHERE page_id = %s ORDER BY lower(alias)",
        (page_id,),
    )
    return [r["alias"] for r in cursor.fetchall()]


def _resolve_alias_to_page(conn, user_id: str, name: str):
    """If `name` matches an alias (case-insensitive), return the underlying
    page row; else None. Title matches are handled by the caller first."""
    cursor = conn.execute(
        """
        SELECT p.id, p.title, p.content, p.mode, p.mood, p.is_daily,
               p.created_at, p.updated_at
        FROM wiki_aliases a
        JOIN wiki_pages p ON p.id = a.page_id
        WHERE a.user_id = %s AND lower(a.alias) = lower(%s)
        LIMIT 1
        """,
        (user_id, name),
    )
    return cursor.fetchone()


def _row_to_block(row) -> dict:
    created = row.get("created_at") if hasattr(row, "get") else None
    return {
        "id": row["id"],
        "page_id": row["page_id"],
        "parent_block_id": row["parent_block_id"],
        "position": row["position"],
        "content": row["content"] or "",
        # When the bullet was written, ISO 8601 with its offset (m204 made
        # the column timestamptz), for the desktop's per-bullet time.
        "created_at": created.isoformat() if hasattr(created, "isoformat") else None,
    }


def _normalise_title(t: str) -> str:
    return t.strip()


def _is_daily_title(t: str) -> bool:
    """Daily-note pages are titled exactly YYYY-MM-DD."""
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", t))


def _extract_links(content: str) -> List[str]:
    out, seen = [], set()
    for m in WIKILINK_RE.finditer(content):
        target = _canonical_link_target(m.group(1).strip())
        if not target or target.lower() in seen:
            continue
        seen.add(target.lower())
        out.append(target)
    return out


def _insert_links_batch(conn, user_id, page_id: int, targets: List[str], *, author: str = "human") -> None:
    if not targets:
        return
    if author == "human":
        sql = "INSERT INTO wiki_links (user_id, source_page_id, target_title) VALUES %s"
        rows = [(user_id, page_id, t) for t in targets]
    else:
        sql = "INSERT INTO wiki_links (user_id, source_page_id, target_title, author) VALUES %s"
        rows = [(user_id, page_id, t, author) for t in targets]
    if hasattr(conn, "execute_values"):
        conn.execute_values(sql, rows)
    else:
        for r in rows:
            if author == "human":
                conn.execute(
                    "INSERT INTO wiki_links (user_id, source_page_id, target_title) VALUES (%s, %s, %s)",
                    r,
                )
            else:
                conn.execute(
                    "INSERT INTO wiki_links (user_id, source_page_id, target_title, author) VALUES (%s, %s, %s, %s)",
                    r,
                )


def _rewrite_links(conn, page_id: int, user_id: str, content_or_blocks) -> None:
    """Refresh wiki_links rows for this page in one batched write."""
    # Only the human section's links: a page's AI notes keep theirs (m144).
    conn.execute(
        "DELETE FROM wiki_links WHERE user_id = %s AND source_page_id = %s AND author = 'human'",
        (user_id, page_id),
    )
    if isinstance(content_or_blocks, str):
        text = content_or_blocks
    else:
        text = "\n".join(content_or_blocks)
    if "[[" not in text:
        return
    _insert_links_batch(conn, user_id, page_id, _extract_links(text), author="human")


def _rewrite_ai_links(conn, page_id: int, user_id, content: str) -> None:
    """wiki_links for a page's AI notes, kept apart from its human links."""
    conn.execute(
        "DELETE FROM wiki_links WHERE user_id = %s AND source_page_id = %s AND author = 'ai'",
        (user_id, page_id),
    )
    text = content or ""
    if "[[" not in text:
        return
    _insert_links_batch(conn, user_id, page_id, _extract_links(text), author="ai")


def _format_ai_notes_pair(rows: list[dict]) -> tuple[Optional[dict], list[dict]]:
    from ..services import wiki_ai_notes as store
    text, updated = store.assemble(rows)
    ai_notes = {"content": text, "updated_at": updated.isoformat() if updated else None} if text.strip() else None
    items = [
        {"id": r["id"], "author": "claude", "content": (r["content"] or "").strip(),
         "created_at": r["created_at"].isoformat() if r["created_at"] else None,
         "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None}
        for r in rows
    ]
    return ai_notes, items


def _load_ai_notes_pair(conn, page_id: int, user_id) -> tuple[Optional[dict], list[dict]]:
    """Load both the joined `ai_notes` blob and per-note `ai_note_items` in a
    single SQL query."""
    from ..services import wiki_ai_notes as store
    return _format_ai_notes_pair(store.load_rows(conn, user_id, page_id))


def _load_ai_notes(conn, page_id: int, user_id):
    """The page's AI notes as one text, as before they were rows (m211);
    `ai_note_items` (below) is the same notes one by one."""
    return _load_ai_notes_pair(conn, page_id, user_id)[0]


def _load_ai_note_items(conn, page_id: int, user_id) -> list:
    """Each AI note with its own id and times, in the order written."""
    return _load_ai_notes_pair(conn, page_id, user_id)[1]


def _refresh_links_from_blocks(conn, page_id: int, user_id: str) -> None:
    """Re-scan all blocks of a page and rebuild wiki_links."""
    cursor = conn.execute(
        "SELECT content FROM wiki_blocks WHERE page_id = %s",
        (page_id,),
    )
    contents = [r["content"] or "" for r in cursor.fetchall()]
    _rewrite_links(conn, page_id, user_id, contents)


def _load_blocks(conn, page_id: int) -> list:
    cursor = conn.execute(
        "SELECT id, page_id, parent_block_id, position, content, created_at "
        "FROM wiki_blocks WHERE page_id = %s "
        "ORDER BY parent_block_id NULLS FIRST, position, id",
        (page_id,),
    )
    return [_row_to_block(r) for r in cursor.fetchall()]


# ─── List / search pages ──────────────────────────────────────────


@router.get("/pages")
def list_pages(
    user: User = Depends(require_auth),
    q: Optional[str] = None,
    limit: int = Query(500, ge=1, le=1000),
    request: Request = None,
    response: Response = None,
):
    # __supp_notes__:<id> pages back supplement-detail notes — internal-only,
    # filtered out of the wiki sidebar/search so they don't pollute it.
    sql = (
        "SELECT id, title, is_daily, mood, updated_at "
        "FROM wiki_pages WHERE user_id = %s "
        "AND title NOT LIKE '\\_\\_supp\\_notes\\_\\_:%%' ESCAPE '\\'"
    )
    params: list = [user.user_id]
    if q:
        sql += " AND (title ILIKE %s OR content ILIKE %s)"
        ql = f"%{q}%"
        params.extend([ql, ql])
    sql += " ORDER BY updated_at DESC LIMIT %s"
    params.append(limit)
    with get_db_context() as conn:
        cursor = conn.execute(sql, params)
        rows = cursor.fetchall()
    out = [
        {
            "id": r["id"],
            "title": r["title"],
            "is_daily": bool(r["is_daily"]),
            "mood": r["mood"],
            "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
        }
        for r in rows
    ]
    if request is not None or response is not None:
        etag = wiki_cache.make_weak_etag(out)
        if request is not None and wiki_cache.etag_matches(request.headers.get("if-none-match"), etag):
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "private, no-cache"})
        if response is not None:
            response.headers["ETag"] = etag
            response.headers["Cache-Control"] = "private, no-cache"
    return out


class MoodBody(BaseModel):
    mood: Optional[str] = Field(None, pattern=r"^(excellent|good|meh|bad|awful)$")


@router.post("/page/{title}/mood")
def set_page_mood(title: str, body: MoodBody, user: User = Depends(require_auth)):
    """Set or clear the mood emoji on a daily-note page (any page,
    actually; we just expose it most prominently on dailies)."""
    title = _normalise_title(title)
    with get_db_context() as conn:
        cursor = conn.execute(
            "UPDATE wiki_pages SET mood = %s, updated_at = NOW() "
            "WHERE user_id = %s AND title = %s "
            "RETURNING mood",
            (body.mood, user.user_id, title),
        )
        row = cursor.fetchone()
        conn.commit()
    if not row:
        raise HTTPException(404, "page not found")
    return {"mood": row["mood"]}


# ─── Today's daily note ───────────────────────────────────────────


def _ensure_daily_page(conn, user_id: str, target_date: date) -> dict:
    """Get or create the daily-note page for a specific date. Returns the row."""
    title = target_date.isoformat()
    cursor = conn.execute(
        "SELECT id, title, content, mode, mood, is_daily, created_at, updated_at "
        "FROM wiki_pages WHERE user_id = %s AND title = %s",
        (user_id, title),
    )
    row = cursor.fetchone()
    if row:
        return row
    cursor = conn.execute(
        """
        INSERT INTO wiki_pages (user_id, title, content, mode, is_daily)
        VALUES (%s, %s, '', 'outline', TRUE)
        RETURNING id, title, content, mode, mood, is_daily, created_at, updated_at
        """,
        (user_id, title),
    )
    created = cursor.fetchone()
    wiki_cache.invalidate_user_wiki_cache(user_id)
    return created


@router.get("/today")
def get_today(
    user: User = Depends(require_auth),
    include: Optional[str] = Query(None, pattern=r"^(full|blocks)$"),
):
    with get_db_context() as conn:
        # Not `date.today()`. The server's TZ is Europe/London, so an evening
        # on the East Coast opened tomorrow's note while it was still today
        # where he was reading it.
        row = _ensure_daily_page(conn, user.user_id, today_for(conn, user.user_id))
        conn.commit()
        if include in ("full", "blocks"):
            blocks = _load_blocks(conn, row["id"]) if row["mode"] == "outline" else []
            aliases = _load_aliases(conn, row["id"])
            ai_notes, ai_note_items = _load_ai_notes_pair(conn, row["id"], user.user_id)
            gratitude = _gratitude_for_daily(conn, user.user_id, row)
            return {
                **_row_to_page(row, blocks, aliases),
                "ai_notes": ai_notes,
                "ai_note_items": ai_note_items,
                "gratitude": gratitude,
            }
    return _row_to_page(row)


@router.get("/diary-status")
def diary_status(user: User = Depends(require_auth)):
    """Whether any daily note has something written in it. Opening /wiki
    creates today's note empty, so a daily page existing doesn't count."""
    with get_db_context() as conn:
        row = conn.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM wiki_pages p
                WHERE p.user_id = %s AND p.is_daily
                  AND (btrim(coalesce(p.content, '')) <> ''
                       OR EXISTS (SELECT 1 FROM wiki_blocks b
                                  WHERE b.page_id = p.id AND btrim(b.content) <> ''))
            ) AS has_entry
            """,
            (user.user_id,),
        ).fetchone()
    return {"has_entry": bool(row["has_entry"])}


# ─── Where the day happened ───────────────────────────────────────


def _utc_iso(dt) -> Optional[str]:
    """A UTC timestamp with its offset spelled out.

    The location tables store naive UTC. Handed to a browser bare, JS parses
    it as *local* time, so every visit on the page silently shifts by the
    viewer's offset — which is the exact bug this whole feature exists to fix.
    """
    return dt.replace(tzinfo=timezone.utc).isoformat() if dt else None


@router.get("/day/{day}/location")
def get_day_location(day: str, user: User = Depends(require_auth)):
    """Where a daily note's day was spent, and the weather while it was.

    `has_fixes` is the cutover switch. The legacy `daily_locations` label and
    its weather row are still the display path until the phone has reported a
    clean week; until then this returns `has_fixes: false` and the caller
    falls back. Migrated legacy days keep `tz_source = 'legacy'` and are
    deliberately included in that fallback — their synthetic midnight-to-
    midnight visits are a date range, not times anyone should read.
    """
    if not _is_daily_title(day):
        raise HTTPException(400, "day must be YYYY-MM-DD")

    empty = {
        "day": day, "has_fixes": False, "tz_source": None,
        "primary_tz": None, "start_tz": None, "place": None,
        "places_visited": [], "distance_km": None, "weather": None,
        "visits": [],
    }

    with get_db_context() as conn:
        row = conn.execute("""
            SELECT primary_tz, start_tz, primary_place, places_visited,
                   distance_km, weather_summary, tz_source, fix_count
            FROM location_days WHERE user_id = %s AND day = %s::date
        """, (user.user_id, day)).fetchone()
        if not row:
            return empty

        end_tz = row["primary_tz"] or loc.BOOTSTRAP_TZ
        start_tz = row["start_tz"] or end_tz
        # A single cell-tower ping is not "the phone is reporting". fix_count
        # counts every fix including 5km-accuracy garbage, so one stray wake
        # would flip a day onto the new UI with a blank header and no weather,
        # while the legacy label that DID have something to show got hidden.
        # Require a real trusted fix, which is also what decided the zone.
        # ...and a day with no place name has nothing to show. Geocoding runs
        # in the nightly pass, not at ingest, so a day can have real fixes and
        # a resolved timezone hours before it has a name. Claiming the day in
        # that window hid the legacy label and rendered an empty header —
        # which is exactly the blank state this switch exists to prevent, just
        # reached from the other side.
        has_fixes = (row["tz_source"] == "fix"
                     and row["fix_count"] > 0
                     and bool(row["primary_place"]))

        visits = []
        if has_fixes:
            # The day's UTC window, bounded by a different zone at each end:
            # midnight where he woke to midnight where he slept. Computed from
            # the zones the rollup already resolved rather than re-deriving
            # them, which would re-scan every fix on a page view. Postgres
            # applies the zone's DST rules for that date, so this stays right
            # across a clock change.
            rows = conn.execute("""
                WITH bounds AS (
                    SELECT ((%s::date)::timestamp AT TIME ZONE %s) AT TIME ZONE 'UTC'
                               AS start_utc,
                           ((%s::date + 1)::timestamp AT TIME ZONE %s) AT TIME ZONE 'UTC'
                               AS end_utc
                ),
                -- A visit with no departure is not necessarily still running.
                -- CLVisit drops departure events, and when it does the row
                -- stays open forever while the phone plainly moved on. The
                -- next arrival is the proof: you cannot arrive somewhere else
                -- without having left. So an open visit that has a successor
                -- ends when that successor begins.
                --
                -- Otherwise earlier visits can appear on the wrong diary page.
                v AS (
                    SELECT *,
                           LEAD(arrival_utc) OVER (ORDER BY arrival_utc) AS next_arrival
                    FROM visits
                    WHERE user_id = %s
                )
                SELECT v.arrival_utc, v.departure_utc, v.next_arrival,
                       v.lat, v.lon, v.resolved_place
                FROM v, bounds b
                WHERE v.arrival_utc < b.end_utc
                  AND (
                    COALESCE(v.departure_utc, v.next_arrival) >= b.start_utc
                    -- Genuinely still here: no departure AND nothing after it.
                    -- Bounded at 36 hours so a row left open by a phone that
                    -- stopped reporting does not appear on every page for the
                    -- rest of the year.
                    OR (v.departure_utc IS NULL
                        AND v.next_arrival IS NULL
                        AND v.arrival_utc >= b.start_utc - INTERVAL '36 hours')
                  )
                  -- Legacy rows are synthetic day-long spans made from the old
                  -- manual labels; they belong to their own day only, and were
                  -- bleeding onto the days either side of it.
                  AND (v.source <> 'legacy' OR v.arrival_utc >= b.start_utc)
                -- Arrivals are unique per user since m097, but rows written
                -- before it can still tie. Order through the tie so the
                -- merge below sees a stable list either way.
                ORDER BY v.arrival_utc, v.departure_utc NULLS LAST
            """, (day, start_tz, day, end_tz, user.user_id)).fetchall()

            # A day in one town arrives as a run of dwells that all carry that
            # town's name, because geocoding resolves at settlement zoom. They
            # are true dwells and a useless page, so consecutive ones at the
            # same place collapse into one span. Merging BEFORE formatting
            # matters: what decides whether a span is still open is a
            # timestamp comparison, and on ISO strings that would be a string
            # comparison.
            dwells = loc.merge_consecutive_visits([{
                "place": v["resolved_place"],
                "lat": v["lat"], "lon": v["lon"],
                "arrival_utc": v["arrival_utc"],
                # The next arrival stands in for a departure event that never
                # came. Flagged rather than passed off as observed: "left at
                # 3:43pm" and "was somewhere else by 3:43pm" are different
                # claims, and only one of them is true here.
                "departure_utc": v["departure_utc"] or v["next_arrival"],
                "departure_inferred": v["departure_utc"] is None
                                      and v["next_arrival"] is not None,
            } for v in rows])

            for v in dwells:
                visits.append({
                    **v,
                    "arrival_utc": _utc_iso(v["arrival_utc"]),
                    "departure_utc": _utc_iso(v["departure_utc"]),
                    # A visit is a place, so its own coordinates decide the
                    # zone its times read in — that is what "destination wins
                    # after arrival" looks like on a travel day: breakfast in
                    # BST and dinner in EDT, on one page.
                    "tz": loc.timezone_at(v["lat"], v["lon"]) or end_tz,
                })

    return {
        "day": day,
        "has_fixes": has_fixes,
        "tz_source": row["tz_source"],
        "primary_tz": end_tz,
        "start_tz": start_tz,
        "place": row["primary_place"],
        "places_visited": row["places_visited"] or [],
        "distance_km": row["distance_km"],
        "weather": row["weather_summary"],
        "visits": visits,
    }


# ─── Bookmarks → daily-note blocks ────────────────────────────────


class BookmarkBody(BaseModel):
    url: str = Field(..., max_length=4096)
    title: Optional[str] = Field(None, max_length=512)
    description: Optional[str] = None
    tags: List[str] = []


def _block_for_bookmark(url: str, title: Optional[str], tags: List[str]) -> str:
    """Render a bookmark as a single line of wiki block content."""
    label = (title or url).strip().replace("[", "(").replace("]", ")")
    line = f"[{label}]({url})"
    cleaned_tags = []
    seen = set()
    for t in tags:
        t = (t or "").strip()
        if not t or t.lower() in seen:
            continue
        seen.add(t.lower())
        cleaned_tags.append(t)
    if cleaned_tags:
        line += " " + " ".join(f"[[{t}]]" for t in cleaned_tags)
    return line


@router.post("/bookmark", status_code=201)
def add_bookmark(body: BookmarkBody, user: User = Depends(require_auth)):
    """Save a bookmark as a new top-level block on today's daily note. Tags
    become [[wikilinks]] so each tag's page accumulates the bookmark via
    the regular backlinks mechanism."""
    url = body.url.strip()
    if not url:
        raise HTTPException(400, "url is required")

    with get_db_context() as conn:
        page = _ensure_daily_page(conn, user.user_id, today_for(conn, user.user_id))

        # If the page is currently in markdown mode and has actual content,
        # promote that content to top-level blocks BEFORE we add the bookmark
        # — otherwise switching the page to outline mode (which the bookmark
        # implies) would leave the markdown body orphaned in the content
        # column and the user's day disappears.
        if page["mode"] == "markdown" and (page["content"] or "").strip():
            existing_lines = [ln for ln in (page["content"] or "").splitlines() if ln.strip()]
            for i, ln in enumerate(existing_lines):
                conn.execute(
                    """
                    INSERT INTO wiki_blocks (user_id, page_id, parent_block_id, position, content)
                    VALUES (%s, %s, NULL, %s, %s)
                    """,
                    (user.user_id, page["id"], i, ln.lstrip("- ").strip()),
                )
            conn.execute("UPDATE wiki_pages SET content = '' WHERE id = %s", (page["id"],))

        # Append at the end of the root-level block list.
        cursor = conn.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 AS next_pos "
            "FROM wiki_blocks WHERE page_id = %s AND parent_block_id IS NULL",
            (page["id"],),
        )
        next_pos = cursor.fetchone()["next_pos"]

        line = _block_for_bookmark(url, body.title, body.tags)
        cursor = conn.execute(
            """
            INSERT INTO wiki_blocks (user_id, page_id, parent_block_id, position, content)
            VALUES (%s, %s, NULL, %s, %s)
            RETURNING id, page_id, parent_block_id, position, content, created_at
            """,
            (user.user_id, page["id"], next_pos, line),
        )
        block = cursor.fetchone()

        # If the user wrote a longer description, store it as a child block.
        if body.description and body.description.strip():
            conn.execute(
                """
                INSERT INTO wiki_blocks (user_id, page_id, parent_block_id, position, content)
                VALUES (%s, %s, %s, 0, %s)
                """,
                (user.user_id, page["id"], block["id"], body.description.strip()),
            )

        conn.execute(
            "UPDATE wiki_pages SET updated_at = NOW(), mode = 'outline' WHERE id = %s",
            (page["id"],),
        )
        _refresh_links_from_blocks(conn, page["id"], user.user_id)
        conn.commit()
    wiki_cache.invalidate_user_wiki_cache(user.user_id)

    return {
        "page_title": page["title"],
        "block_id": block["id"],
    }


# ─── Get / upsert / delete page by title ──────────────────────────


def _find_page_by_title_or_alias(conn, user_id, title: str):
    """Resolve a page by exact title, case-insensitive title, or alias.

    Uses the indexed lower(title) lookup on wiki_pages (exact-case ordered
    first) in 1 query for all direct page opens, falling back to a single
    JOIN against wiki_aliases only when no page title matches.
    """
    row = conn.execute(
        """
        SELECT id, title, content, mode, mood, is_daily, created_at, updated_at
        FROM wiki_pages
        WHERE user_id = %s AND lower(title) = lower(%s)
        ORDER BY (CASE WHEN title = %s THEN 0 ELSE 1 END), id
        LIMIT 1
        """,
        (user_id, title, title),
    ).fetchone()
    if row:
        return row
    return _resolve_alias_to_page(conn, user_id, title)


@router.get("/page/{title}")
def get_page(title: str, user: User = Depends(require_auth)):
    title = _normalise_title(title)
    if not title:
        raise HTTPException(400, "title required")
    with get_db_context() as conn:
        row = _find_page_by_title_or_alias(conn, user.user_id, title)
        if not row:
            raise HTTPException(404, "page not found")
        blocks = _load_blocks(conn, row["id"]) if row["mode"] == "outline" else []
        aliases = _load_aliases(conn, row["id"])
        ai_notes, ai_note_items = _load_ai_notes_pair(conn, row["id"], user.user_id)
        gratitude = _gratitude_for_daily(conn, user.user_id, row)
    # AI notes are a separate section of the same page (m144); added, not
    # folded into `content`, so nothing that reads a page's text mistakes
    # Claude's notes for the user's.
    return {**_row_to_page(row, blocks, aliases), "ai_notes": ai_notes, "ai_note_items": ai_note_items,
            "gratitude": gratitude}


def _gratitude_for_daily(conn, user_id, row) -> Optional[list]:
    """HUD-320: the day's gratitude items on a daily page, only while the
    journal is on. Never raises: the page loads without them."""
    if not row["is_daily"]:
        return None
    try:
        from ..services import gratitude as G
        if not G.enabled(conn, user_id):
            return None
        return G.items_for(conn, user_id, date.fromisoformat(row["title"]))
    except Exception:
        logger.warning("wiki: gratitude lookup failed for user %s", user_id)
        return None


class AiNotesBody(BaseModel):
    content: str = Field("", max_length=100_000)


@router.put("/page/{title}/ai-notes")
def set_ai_notes(title: str, body: AiNotesBody, user: User = Depends(require_auth)):
    """Replace a page's AI notes from the app — the user correcting Claude's
    memory. Empty deletes the section. The page must exist."""
    from ..services import wiki_notes as wn
    title = _normalise_title(title)
    try:
        content = wn.check_section(body.content)
    except ValueError as e:
        raise HTTPException(400, str(e))
    with get_db_context() as conn:
        page = conn.execute("SELECT id FROM wiki_pages WHERE user_id = %s AND title = %s",
                            (user.user_id, title)).fetchone()
        if not page:
            raise HTTPException(404, "page not found")
        from ..services import wiki_ai_notes as store
        content = store.replace(conn, user.user_id, page["id"], content)
        _rewrite_ai_links(conn, page["id"], user.user_id, content)
        conn.commit()
        notes, items = _load_ai_notes_pair(conn, page["id"], user.user_id)
    return {"ai_notes": notes, "ai_note_items": items}


class AiNoteBody(BaseModel):
    content: str = Field(..., max_length=100_000)


def _own_page_id(conn, user_id, title: str) -> int:
    page = conn.execute("SELECT id FROM wiki_pages WHERE user_id = %s AND title = %s",
                        (user_id, title)).fetchone()
    if not page:
        raise HTTPException(404, "page not found")
    return page["id"]


@router.put("/page/{title}/ai-notes/{note_id}")
def edit_ai_note(title: str, body: AiNoteBody, note_id: int = PathParam(..., ge=1, le=2**63 - 1),
                 user: User = Depends(require_auth)):
    """Edit one AI note. Only this person's note on this page; anything else
    is a 404. Empty is refused: deleting a note is DELETE."""
    from ..services import wiki_ai_notes as store
    from ..services import wiki_notes as wn
    title = _normalise_title(title)
    try:
        content = wn.check_section(body.content)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not content:
        raise HTTPException(400, "note is empty; delete it instead")
    with get_db_context() as conn:
        page_id = _own_page_id(conn, user.user_id, title)
        if not store.update_one(conn, user.user_id, page_id, note_id, content):
            raise HTTPException(404, "note not found")
        rows = store.load_rows(conn, user.user_id, page_id)
        text, _ = store.assemble(rows)
        if len(text) > wn.MAX_NOTES:
            conn.rollback()
            raise HTTPException(400, f"AI notes on one page are capped at {wn.MAX_NOTES} characters")
        _rewrite_ai_links(conn, page_id, user.user_id, text)
        conn.commit()
        notes, items = _format_ai_notes_pair(rows)
        return {"ai_notes": notes, "ai_note_items": items}


@router.delete("/page/{title}/ai-notes/{note_id}")
def delete_ai_note(title: str, note_id: int = PathParam(..., ge=1, le=2**63 - 1), user: User = Depends(require_auth)):
    """Delete one AI note (this person's, on this page)."""
    from ..services import wiki_ai_notes as store
    title = _normalise_title(title)
    with get_db_context() as conn:
        page_id = _own_page_id(conn, user.user_id, title)
        if not store.delete_one(conn, user.user_id, page_id, note_id):
            raise HTTPException(404, "note not found")
        rows = store.load_rows(conn, user.user_id, page_id)
        text, _ = store.assemble(rows)
        _rewrite_ai_links(conn, page_id, user.user_id, text)
        conn.commit()
        notes, items = _format_ai_notes_pair(rows)
        return {"ai_notes": notes, "ai_note_items": items}


@router.put("/page/{title}")
def upsert_page(title: str, body: PageBody, user: User = Depends(require_auth)):
    """Upsert markdown content. Outline-mode pages are edited via the
    /blocks endpoints — calling this on an outline page just updates the
    fallback markdown blob (rarely useful, but kept consistent)."""
    title = _normalise_title(title)
    if not title:
        raise HTTPException(400, "title required")
    is_daily = _is_daily_title(title)
    with get_db_context() as conn:
        # New pages default to outline if daily, markdown otherwise. Existing
        # pages keep whatever mode they're already on.
        default_mode = "outline" if is_daily else "markdown"
        cursor = conn.execute(
            """
            INSERT INTO wiki_pages (user_id, title, content, mode, is_daily)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (user_id, title)
            DO UPDATE SET content = EXCLUDED.content, updated_at = NOW()
            RETURNING id, title, content, mode, mood, is_daily, created_at, updated_at
            """,
            (user.user_id, title, body.content, default_mode, is_daily),
        )
        row = cursor.fetchone()
        if row["mode"] == "outline":
            _refresh_links_from_blocks(conn, row["id"], user.user_id)
        else:
            _rewrite_links(conn, row["id"], user.user_id, body.content)
        conn.commit()
        blocks = _load_blocks(conn, row["id"]) if row["mode"] == "outline" else []
        aliases = _load_aliases(conn, row["id"])
    wiki_cache.invalidate_user_wiki_cache(user.user_id)
    return _row_to_page(row, blocks, aliases)


# ─── Aliases ──────────────────────────────────────────────────────


class AliasBody(BaseModel):
    alias: str = Field(..., min_length=1, max_length=500)


def _check_alias_collision(conn, user_id: str, alias: str, exclude_page_id: Optional[int] = None) -> Optional[str]:
    """Return None if the alias is free for this user; else a human-readable
    reason. Aliases collide with existing page titles, daily-note titles
    (always reserved), and other aliases."""
    if _is_daily_title(alias):
        return "alias cannot be a YYYY-MM-DD daily-note title"
    cursor = conn.execute(
        "SELECT id FROM wiki_pages WHERE user_id = %s AND lower(title) = lower(%s)",
        (user_id, alias),
    )
    row = cursor.fetchone()
    if row and (exclude_page_id is None or row["id"] != exclude_page_id):
        return "an existing page already has that title"
    cursor = conn.execute(
        "SELECT page_id FROM wiki_aliases WHERE user_id = %s AND lower(alias) = lower(%s)",
        (user_id, alias),
    )
    row = cursor.fetchone()
    if row and (exclude_page_id is None or row["page_id"] != exclude_page_id):
        return "another page already uses that alias"
    return None


@router.post("/page/{title}/aliases")
def add_alias(title: str, body: AliasBody, user: User = Depends(require_auth)):
    """Add an alias to a non-daily page. Aliases must be unique per user
    and can't collide with existing page titles."""
    title = _normalise_title(title)
    alias = _normalise_title(body.alias)
    if not alias:
        raise HTTPException(400, "alias required")
    with get_db_context() as conn:
        cursor = conn.execute(
            "SELECT id, is_daily FROM wiki_pages WHERE user_id = %s AND title = %s",
            (user.user_id, title),
        )
        row = cursor.fetchone()
        if not row:
            raise HTTPException(404, "page not found")
        if row["is_daily"]:
            raise HTTPException(400, "daily-note pages can't have aliases")
        problem = _check_alias_collision(conn, user.user_id, alias, exclude_page_id=row["id"])
        if problem:
            raise HTTPException(409, problem)
        conn.execute(
            "INSERT INTO wiki_aliases (user_id, page_id, alias) VALUES (%s, %s, %s)",
            (user.user_id, row["id"], alias),
        )
        conn.commit()
        aliases = _load_aliases(conn, row["id"])
    wiki_cache.invalidate_user_wiki_cache(user.user_id)
    return {"aliases": aliases}


@router.delete("/page/{title}/aliases/{alias}")
def remove_alias(title: str, alias: str, user: User = Depends(require_auth)):
    title = _normalise_title(title)
    alias = _normalise_title(alias)
    with get_db_context() as conn:
        cursor = conn.execute(
            "SELECT id FROM wiki_pages WHERE user_id = %s AND title = %s",
            (user.user_id, title),
        )
        row = cursor.fetchone()
        if not row:
            raise HTTPException(404, "page not found")
        cursor = conn.execute(
            "DELETE FROM wiki_aliases WHERE page_id = %s AND lower(alias) = lower(%s)",
            (row["id"], alias),
        )
        conn.commit()
        aliases = _load_aliases(conn, row["id"])
    wiki_cache.invalidate_user_wiki_cache(user.user_id)
    return {"aliases": aliases}


# ─── Merge ────────────────────────────────────────────────────────


class MergeBody(BaseModel):
    target_title: str = Field(..., min_length=1, max_length=500)


@router.post("/page/{title}/merge")
def merge_page(title: str, body: MergeBody, user: User = Depends(require_auth)):
    """Merge this (source) page into `target_title`. Target must be a
    non-daily existing page.

    Two cases, depending on whether source exists as a wiki_pages row:

    Full merge (source exists):
    - All of source's blocks become root-level blocks at the end of target.
    - If target is markdown-mode, source's content is appended to target's
      content with a separator.
    - The source title (and any existing source aliases) become aliases of
      the target so existing inbound links still resolve.
    - Wiki-link rows pointing at the source title are repointed to target.
    - The source page is deleted.

    Stub merge (source doesn't exist but is linked):
    - The source title is added as an alias of the target so future
      [[source]] links resolve there.
    - Wiki-link rows pointing at the source title are repointed to target.
    Nothing else happens — there's no source page to absorb. This lets
    you fold ghost/uncreated link targets into an existing page without
    first creating an empty source page just to merge it.
    """
    src_title = _normalise_title(title)
    dst_title = _normalise_title(body.target_title)
    if not src_title or not dst_title:
        raise HTTPException(400, "titles required")
    if src_title.lower() == dst_title.lower():
        raise HTTPException(400, "source and target are the same page")
    if _is_daily_title(src_title):
        raise HTTPException(400, "daily-note titles can't be merged")

    with get_db_context() as conn:
        cursor = conn.execute(
            "SELECT id, title, content, mode, is_daily FROM wiki_pages "
            "WHERE user_id = %s AND title = %s",
            (user.user_id, src_title),
        )
        src = cursor.fetchone()
        cursor = conn.execute(
            "SELECT id, title, content, mode, is_daily FROM wiki_pages "
            "WHERE user_id = %s AND title = %s",
            (user.user_id, dst_title),
        )
        dst = cursor.fetchone()
        if not dst:
            raise HTTPException(404, "target page not found")
        if dst["is_daily"]:
            raise HTTPException(400, "daily-note pages can't be a merge target")

        if not src:
            # Stub-merge path: no source page to absorb, just redirect
            # the title. Refuse if the title is already an alias of a
            # DIFFERENT page (alias collision); harmless if it's already
            # an alias of the target.
            cursor = conn.execute(
                "SELECT page_id FROM wiki_aliases "
                "WHERE user_id = %s AND lower(alias) = lower(%s)",
                (user.user_id, src_title),
            )
            existing_alias = cursor.fetchone()
            if existing_alias and existing_alias["page_id"] != dst["id"]:
                raise HTTPException(
                    409,
                    f'"{src_title}" is already an alias of another page',
                )
            if not existing_alias:
                problem = _check_alias_collision(
                    conn, user.user_id, src_title, exclude_page_id=dst["id"]
                )
                if problem:
                    raise HTTPException(409, problem)
                conn.execute(
                    "INSERT INTO wiki_aliases (user_id, page_id, alias) "
                    "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                    (user.user_id, dst["id"], src_title),
                )
            conn.execute(
                "UPDATE wiki_links SET target_title = %s "
                "WHERE user_id = %s AND lower(target_title) = lower(%s)",
                (dst["title"], user.user_id, src_title),
            )
            conn.execute(
                "UPDATE wiki_pages SET updated_at = NOW() WHERE id = %s",
                (dst["id"],),
            )
            conn.commit()
            wiki_cache.invalidate_user_wiki_cache(user.user_id)
            return {"ok": True, "target_title": dst_title}

        if src["is_daily"]:
            raise HTTPException(400, "daily-note pages can't be merged")

        src_id, dst_id = src["id"], dst["id"]

        # Move blocks: append src's root-level blocks to dst at end. Children
        # follow naturally because their parent_block_id stays valid (we
        # don't change block IDs; we just rewrite their page_id and bump
        # root-level positions so they sort after dst's existing roots).
        cursor = conn.execute(
            "SELECT COALESCE(MAX(position), -1) AS last_pos "
            "FROM wiki_blocks WHERE page_id = %s AND parent_block_id IS NULL",
            (dst_id,),
        )
        next_pos = (cursor.fetchone()["last_pos"] or -1) + 1

        cursor = conn.execute(
            "SELECT id, position FROM wiki_blocks "
            "WHERE page_id = %s AND parent_block_id IS NULL "
            "ORDER BY position, id",
            (src_id,),
        )
        src_root_blocks = cursor.fetchall()
        for r in src_root_blocks:
            conn.execute(
                "UPDATE wiki_blocks SET position = %s WHERE id = %s",
                (next_pos, r["id"]),
            )
            next_pos += 1
        # Rewrite the page_id on every block (root and descendants) belonging
        # to source, in one shot. Children's parent_block_id is unaffected.
        conn.execute(
            "UPDATE wiki_blocks SET page_id = %s WHERE page_id = %s",
            (dst_id, src_id),
        )

        # If destination is markdown-mode, fold source's content/blocks into
        # target's content body.
        if dst["mode"] == "markdown":
            tail = (src["content"] or "").strip()
            if tail:
                joined = (dst["content"] or "").rstrip()
                joined = (joined + "\n\n" if joined else "") + tail
                conn.execute(
                    "UPDATE wiki_pages SET content = %s, updated_at = NOW() WHERE id = %s",
                    (joined, dst_id),
                )

        # Move source's aliases over, plus add the source's own title as an
        # alias of the destination. Skip anything that would collide.
        existing_aliases = {
            r["alias"].lower() for r in conn.execute(
                "SELECT alias FROM wiki_aliases WHERE page_id = %s", (dst_id,)
            ).fetchall()
        }
        cursor = conn.execute(
            "SELECT alias FROM wiki_aliases WHERE page_id = %s", (src_id,)
        )
        candidate_aliases = [r["alias"] for r in cursor.fetchall()]
        candidate_aliases.append(src["title"])
        for cand in candidate_aliases:
            if cand.lower() in existing_aliases:
                continue
            if cand.lower() == dst["title"].lower():
                continue
            problem = _check_alias_collision(conn, user.user_id, cand, exclude_page_id=dst_id)
            if problem:
                # Drop silently — we still want the merge to succeed.
                continue
            conn.execute(
                "INSERT INTO wiki_aliases (user_id, page_id, alias) "
                "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                (user.user_id, dst_id, cand),
            )
            existing_aliases.add(cand.lower())

        # Repoint any wiki_links targeting the source title at the target.
        conn.execute(
            "UPDATE wiki_links SET target_title = %s "
            "WHERE user_id = %s AND lower(target_title) = lower(%s)",
            (dst["title"], user.user_id, src["title"]),
        )

        # The source's AI notes go with it to the target, appended under a
        # line saying where they came from — deleting the source would
        # otherwise cascade them away.
        from ..services import wiki_ai_notes as store
        src_rows = store.load_rows(conn, user.user_id, src_id)
        if any((r["content"] or "").strip() for r in src_rows):
            # The source's notes move across as rows, each keeping its own
            # times, under a line (stamped now) saying where they came from;
            # deleting the source would otherwise cascade them away.
            store.add_row(conn, user.user_id, dst_id, f"_Merged from {src['title']}:_")
            for r in src_rows:
                if (r["content"] or "").strip():
                    store.add_row(conn, user.user_id, dst_id, r["content"], r["created_at"], r["updated_at"])
            merged, _ = store.load_text(conn, user.user_id, dst_id)
            _rewrite_ai_links(conn, dst_id, user.user_id, merged)

        # Done. Delete the now-empty source page (cascades remaining rows).
        conn.execute("DELETE FROM wiki_pages WHERE id = %s", (src_id,))
        # Mark destination as updated and refresh its outbound links.
        conn.execute(
            "UPDATE wiki_pages SET updated_at = NOW() WHERE id = %s", (dst_id,)
        )
        if dst["mode"] == "outline":
            _refresh_links_from_blocks(conn, dst_id, user.user_id)
        else:
            cursor = conn.execute("SELECT content FROM wiki_pages WHERE id = %s", (dst_id,))
            content = cursor.fetchone()["content"] or ""
            _rewrite_links(conn, dst_id, user.user_id, content)
        conn.commit()
    wiki_cache.invalidate_user_wiki_cache(user.user_id)
    return {"ok": True, "target_title": dst_title}


# ─── Rename ───────────────────────────────────────────────────────


class RenameBody(BaseModel):
    new_title: str = Field(..., min_length=1, max_length=500)


@router.post("/page/{title}/rename")
def rename_page(title: str, body: RenameBody, user: User = Depends(require_auth)):
    """Rename a non-daily page.

    - The old title becomes a new alias of the page so existing
      [[wikilinks]] keep resolving.
    - `wiki_links.target_title` rows are repointed to the new title for
      cleanliness (alias resolution would handle them anyway).
    - Special case: if the requested new title is already an alias of
      THIS page, swap — the alias is promoted to the title and the old
      title slides into its place in the alias list.
    """
    old_title = _normalise_title(title)
    new_title = _normalise_title(body.new_title)
    if not old_title or not new_title:
        raise HTTPException(400, "titles required")
    if _is_daily_title(new_title):
        raise HTTPException(400, "rename target can't be a YYYY-MM-DD daily-note title")

    with get_db_context() as conn:
        cursor = conn.execute(
            "SELECT id, title, is_daily FROM wiki_pages "
            "WHERE user_id = %s AND title = %s",
            (user.user_id, old_title),
        )
        page = cursor.fetchone()
        if not page:
            raise HTTPException(404, "page not found")
        if page["is_daily"]:
            raise HTTPException(400, "daily-note pages can't be renamed")

        page_id = page["id"]

        # No-op: literally identical title.
        if new_title == old_title:
            return {"ok": True, "title": old_title}

        same_case_insensitive = new_title.lower() == old_title.lower()

        # Check whether new_title matches an existing alias (anywhere).
        cursor = conn.execute(
            "SELECT id, page_id, alias FROM wiki_aliases "
            "WHERE user_id = %s AND lower(alias) = lower(%s)",
            (user.user_id, new_title),
        )
        alias_match = cursor.fetchone()

        if alias_match:
            if alias_match["page_id"] != page_id:
                raise HTTPException(
                    409,
                    f"\"{new_title}\" is already an alias of another page",
                )
            # Promoting one of this page's aliases to the title — clear the
            # alias row so we don't end up with title == alias.
            conn.execute(
                "DELETE FROM wiki_aliases WHERE id = %s",
                (alias_match["id"],),
            )

        # Check for title collision (case-insensitive) with a DIFFERENT page.
        if not same_case_insensitive:
            cursor = conn.execute(
                "SELECT id FROM wiki_pages "
                "WHERE user_id = %s AND lower(title) = lower(%s) AND id != %s",
                (user.user_id, new_title, page_id),
            )
            if cursor.fetchone():
                raise HTTPException(409, "another page already has that title")

        # Apply the rename.
        conn.execute(
            "UPDATE wiki_pages SET title = %s, updated_at = NOW() WHERE id = %s",
            (new_title, page_id),
        )

        # Add the old title as a new alias so inbound [[old]] links still
        # resolve. Skip when it's just a case-change of the same name —
        # nothing to alias — and skip if a same-cased alias already exists.
        if not same_case_insensitive:
            conn.execute(
                "INSERT INTO wiki_aliases (user_id, page_id, alias) "
                "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                (user.user_id, page_id, old_title),
            )

        # The concept map is keyed by name: carry this page's grouping (and
        # anything grouped under it, or merged into it) across, or a renamed
        # idea falls out of its collection.
        if not same_case_insensitive:
            ok, nk = wc_key(old_title), wc_key(new_title)
            taken = conn.execute(
                "SELECT 1 FROM wiki_concept_map WHERE user_id = %s AND concept = %s", (user.user_id, nk),
            ).fetchone()
            if taken:
                conn.execute("DELETE FROM wiki_concept_map WHERE user_id = %s AND concept = %s", (user.user_id, ok))
            else:
                conn.execute("UPDATE wiki_concept_map SET concept = %s WHERE user_id = %s AND concept = %s",
                             (nk, user.user_id, ok))
            conn.execute("UPDATE wiki_concept_map SET parent = %s WHERE user_id = %s AND parent = %s",
                         (nk, user.user_id, ok))
            conn.execute("UPDATE wiki_concept_map SET same_as = %s WHERE user_id = %s AND same_as = %s",
                         (nk, user.user_id, ok))
            # A table in manual order lists its rows by name too.
            import json
            for c in conn.execute(
                "SELECT id, properties FROM wiki_pages WHERE user_id = %s AND jsonb_exists(properties->'order', %s)",
                (user.user_id, ok),
            ).fetchall():
                props = dict(c["properties"])
                props["order"] = [nk if k == ok else k for k in props["order"]]
                conn.execute("UPDATE wiki_pages SET properties = %s::jsonb WHERE id = %s AND user_id = %s",
                             (json.dumps(props), c["id"], user.user_id))

        # Repoint wiki_links rows that targeted the old title (cleanliness;
        # alias resolution would catch them otherwise).
        conn.execute(
            "UPDATE wiki_links SET target_title = %s "
            "WHERE user_id = %s AND lower(target_title) = lower(%s)",
            (new_title, user.user_id, old_title),
        )

        conn.commit()
    wiki_cache.invalidate_user_wiki_cache(user.user_id)

    return {"ok": True, "title": new_title}


# ─── Mode toggle ──────────────────────────────────────────────────


class ModeBody(BaseModel):
    mode: str = Field(..., pattern=r"^(markdown|outline)$")


@router.post("/page/{title}/mode")
def set_mode(title: str, body: ModeBody, user: User = Depends(require_auth)):
    title = _normalise_title(title)
    with get_db_context() as conn:
        cursor = conn.execute(
            "SELECT id, content, mode FROM wiki_pages WHERE user_id = %s AND title = %s",
            (user.user_id, title),
        )
        row = cursor.fetchone()
        if not row:
            raise HTTPException(404, "page not found")
        if row["mode"] == body.mode:
            return {"ok": True, "mode": body.mode}

        # When converting markdown → outline, seed top-level blocks from the
        # markdown body's lines so we don't lose anything. Going outline →
        # markdown, fold all blocks back into a markdown bullet tree.
        if body.mode == "outline":
            existing = (row["content"] or "").strip()
            if existing:
                lines = [ln for ln in existing.splitlines() if ln.strip()]
                for i, ln in enumerate(lines):
                    conn.execute(
                        "INSERT INTO wiki_blocks (user_id, page_id, parent_block_id, position, content) "
                        "VALUES (%s, %s, NULL, %s, %s)",
                        (user.user_id, row["id"], i, ln.lstrip("- ").strip()),
                    )
        else:
            blocks = _load_blocks(conn, row["id"])
            md = _blocks_to_markdown(blocks)
            conn.execute(
                "UPDATE wiki_pages SET content = %s WHERE id = %s",
                (md, row["id"]),
            )
            conn.execute("DELETE FROM wiki_blocks WHERE page_id = %s", (row["id"],))

        conn.execute(
            "UPDATE wiki_pages SET mode = %s, updated_at = NOW() WHERE id = %s",
            (body.mode, row["id"]),
        )
        if body.mode == "outline":
            _refresh_links_from_blocks(conn, row["id"], user.user_id)
        else:
            cursor = conn.execute("SELECT content FROM wiki_pages WHERE id = %s", (row["id"],))
            content = cursor.fetchone()["content"] or ""
            _rewrite_links(conn, row["id"], user.user_id, content)
        conn.commit()
    wiki_cache.invalidate_user_wiki_cache(user.user_id)
    return {"ok": True, "mode": body.mode}


def _blocks_to_markdown(blocks: list) -> str:
    """Serialize an outline tree to nested markdown bullets."""
    children: dict = {}
    for b in blocks:
        children.setdefault(b["parent_block_id"], []).append(b)
    for k in children:
        children[k].sort(key=lambda b: (b["position"], b["id"]))

    lines: list[str] = []

    def walk(parent_id, depth):
        for b in children.get(parent_id, []):
            lines.append("  " * depth + "- " + (b["content"] or ""))
            walk(b["id"], depth + 1)

    walk(None, 0)
    return "\n".join(lines)


@router.delete("/page/{title}")
def delete_page(title: str, user: User = Depends(require_auth)):
    title = _normalise_title(title)
    with get_db_context() as conn:
        cursor = conn.execute(
            "DELETE FROM wiki_pages WHERE user_id = %s AND title = %s",
            (user.user_id, title),
        )
        if cursor.rowcount == 0:
            raise HTTPException(404, "page not found")
        # A deleted page leaves whatever collection it was in. Links to it
        # still make it a concept, so only its grouping goes, not its name.
        conn.execute(
            "UPDATE wiki_concept_map SET parent = NULL WHERE user_id = %s AND concept = %s",
            (user.user_id, wc_key(title)),
        )
        conn.commit()
    wiki_cache.invalidate_user_wiki_cache(user.user_id)
    return {"ok": True}


# ─── Backlinks ────────────────────────────────────────────────────


@router.get("/backlinks/{title}")
def get_backlinks(title: str, user: User = Depends(require_auth)):
    """Return block-level backlinks grouped by source page. Each match is
    a block whose content contains [[title]] (case-insensitive), bundled
    with its child blocks so a tagged item carries its description over.
    Markdown-mode pages return a single virtual "block" with the
    surrounding snippet."""
    title = _normalise_title(title)
    alts = [_escape_regex(title)]
    target_keys = [title.lower()]
    for alias in _metric_aliases_for_title(title):
        alts.append(r"metric:\s*" + _escape_regex(alias))
        target_keys.append(f"metric:{alias}")
    token_re = r"\[\[\s*(?:" + "|".join(alts) + r")\s*\]\]"

    with get_db_context() as conn:
        # Use indexed wiki_links (idx_wiki_links_user_target_lower) to narrow
        # candidate source pages before verifying exact text matches in blocks,
        # markdown content, and AI notes (keeps stale wiki_links rows from
        # producing false positives while avoiding full-wiki regex scans).
        link_rows = conn.execute(
            """
            SELECT DISTINCT source_page_id, author
            FROM wiki_links
            WHERE user_id = %s AND lower(target_title) = ANY(%s)
            """,
            (user.user_id, target_keys),
        ).fetchall()

        human_page_ids = sorted({int(r["source_page_id"]) for r in link_rows if r["author"] != "ai"})
        ai_page_ids = sorted({int(r["source_page_id"]) for r in link_rows if r["author"] == "ai"})
        all_page_ids = sorted(set(human_page_ids) | set(ai_page_ids))

        pages_by_id: dict[int, dict] = {}
        if all_page_ids:
            for r in conn.execute(
                """
                SELECT id, title, mode, is_daily, updated_at,
                       CASE WHEN mode = 'markdown' THEN content ELSE '' END AS content
                FROM wiki_pages
                WHERE user_id = %s AND id = ANY(%s)
                """,
                (user.user_id, all_page_ids),
            ).fetchall():
                pages_by_id[int(r["id"])] = r

        block_rows = []
        children_by_parent: dict[int, list[dict]] = {}
        markdown_rows = []
        token_compiled = re.compile(token_re, re.IGNORECASE)

        if human_page_ids:
            # Query wiki_blocks standalone (no join to wiki_pages) so Postgres
            # can never pick a Nested Loop over wiki_pages × all user blocks.
            outline_ids = [
                pid for pid in human_page_ids
                if pid in pages_by_id and pages_by_id[pid]["mode"] != "markdown"
            ]
            if outline_ids:
                raw_blocks = conn.execute(
                    """
                    SELECT id, page_id, parent_block_id, position, content
                    FROM wiki_blocks
                    WHERE user_id = %s
                      AND page_id = ANY(%s)
                      AND strpos(content, '[[') > 0
                      AND content ~* %s
                    ORDER BY page_id, position
                    """,
                    (user.user_id, outline_ids, token_re),
                ).fetchall()
                for b in raw_blocks:
                    p = pages_by_id.get(int(b["page_id"]))
                    if not p:
                        continue
                    block_rows.append({
                        "id": b["id"],
                        "page_id": b["page_id"],
                        "parent_block_id": b["parent_block_id"],
                        "position": b["position"],
                        "content": b["content"],
                        "page_title": p["title"],
                        "is_daily": p["is_daily"],
                        "updated_at": p["updated_at"],
                    })
                _min_dt = datetime.min.replace(tzinfo=timezone.utc)
                block_rows.sort(
                    key=lambda r: (
                        r["updated_at"] is not None,
                        r["updated_at"] or _min_dt,
                        -(r["position"] or 0),
                    ),
                    reverse=True,
                )

            # Pull every child of those blocks in one shot using idx_wiki_blocks_user_parent_pos.
            block_ids = [r["id"] for r in block_rows]
            if block_ids:
                ccursor = conn.execute(
                    """
                    SELECT id, parent_block_id, position, content
                    FROM wiki_blocks
                    WHERE user_id = %s AND parent_block_id = ANY(%s)
                    ORDER BY parent_block_id, position
                    """,
                    (user.user_id, block_ids),
                )
                for c in ccursor.fetchall():
                    children_by_parent.setdefault(c["parent_block_id"], []).append({
                        "id": c["id"],
                        "content": c["content"] or "",
                        "position": c["position"],
                    })

            for pid in human_page_ids:
                p = pages_by_id.get(pid)
                if p and p["mode"] == "markdown" and token_compiled.search(p["content"] or ""):
                    markdown_rows.append({
                        "id": p["id"],
                        "page_title": p["title"],
                        "is_daily": p["is_daily"],
                        "updated_at": p["updated_at"],
                        "content": p["content"],
                    })
            _min_dt = datetime.min.replace(tzinfo=timezone.utc)
            markdown_rows.sort(
                key=lambda r: (r["updated_at"] is not None, r["updated_at"] or _min_dt),
                reverse=True,
            )

        ai_rows = []
        if ai_page_ids:
            from ..services import wiki_ai_notes as store
            notes_by_page = store.load_rows_for_pages(conn, user.user_id, ai_page_ids)
            for pid in ai_page_ids:
                p = pages_by_id.get(pid)
                rows_for_p = notes_by_page.get(pid)
                if not p or not rows_for_p:
                    continue
                if not any(token_compiled.search(nr["content"] or "") for nr in rows_for_p):
                    continue
                text, updated = store.assemble(rows_for_p)
                ai_rows.append({
                    "id": p["id"],
                    "page_title": p["title"],
                    "is_daily": p["is_daily"],
                    "content": text,
                    "updated_at": updated,
                })
            _min_dt = datetime.min.replace(tzinfo=timezone.utc)
            ai_rows.sort(
                key=lambda r: (r["updated_at"] is not None, r["updated_at"] or _min_dt),
                reverse=True,
            )

    # Group block matches by source page, then layer in markdown matches.
    by_page: dict[int, dict] = {}

    for r in block_rows:
        entry = by_page.setdefault(r["page_id"], {
            "page": {
                "id": r["page_id"],
                "title": r["page_title"],
                "is_daily": bool(r["is_daily"]),
                "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
            },
            "matches": [],
        })
        entry["matches"].append({
            "kind": "block",
            "id": r["id"],
            "content": r["content"] or "",
            "children": children_by_parent.get(r["id"], []),
        })

    for r in markdown_rows:
        entry = by_page.setdefault(r["id"], {
            "page": {
                "id": r["id"],
                "title": r["page_title"],
                "is_daily": bool(r["is_daily"]),
                "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
            },
            "matches": [],
        })
        entry["matches"].append({
            "kind": "markdown",
            "snippet": _snippet_around(r["content"] or "", title),
        })

    for r in ai_rows:
        entry = by_page.setdefault(r["id"], {
            "page": {
                "id": r["id"],
                "title": r["page_title"],
                "is_daily": bool(r["is_daily"]),
                "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
            },
            "matches": [],
        })
        entry["matches"].append({
            "kind": "ai",
            "snippet": _snippet_around(r["content"] or "", title),
        })

    # Sort page entries by recency.
    return sorted(by_page.values(), key=lambda e: e["page"]["updated_at"] or "", reverse=True)


def _escape_regex(s: str) -> str:
    """Escape a string for use as a literal in PostgreSQL POSIX regex."""
    return re.sub(r"([\\.+*?()\[\]{}|^$])", r"\\\1", s)


# ─── Block CRUD ───────────────────────────────────────────────────


class BlockCreate(BaseModel):
    parent_block_id: Optional[int] = None
    position: int = 0
    content: str = ""


class BlockPatch(BaseModel):
    content: Optional[str] = None
    parent_block_id: Optional[int] = None
    # JSON null vs missing — Pydantic doesn't distinguish well, so use a
    # sentinel `set_parent` flag callers send when intending to detach.
    set_parent: bool = False
    position: Optional[int] = None


def _block_user_check(conn, block_id: int, user_id: str) -> dict:
    cursor = conn.execute(
        "SELECT id, page_id, user_id, content FROM wiki_blocks WHERE id = %s",
        (block_id,),
    )
    row = cursor.fetchone()
    if not row or row["user_id"] != user_id:
        raise HTTPException(404, "block not found")
    return row


def _parent_check(conn, parent_block_id, page_id: int, user_id) -> None:
    """A block's parent must be a block on the same page, owned by the same
    person. Unchecked, anyone could file a block under someone else's (ids
    are sequential), and it showed up as a child of THEIR block in their
    linked references (tenancy audit, Oct 2026)."""
    if parent_block_id is None:
        return
    row = conn.execute(
        "SELECT 1 FROM wiki_blocks WHERE id = %s AND page_id = %s AND user_id = %s",
        (parent_block_id, page_id, user_id),
    ).fetchone()
    if not row:
        raise HTTPException(400, "parent block is not on this page")


@router.post("/page/{title}/blocks")
def create_block(title: str, body: BlockCreate, user: User = Depends(require_auth)):
    title = _normalise_title(title)
    with get_db_context() as conn:
        cursor = conn.execute(
            "SELECT id, mode FROM wiki_pages WHERE user_id = %s AND title = %s",
            (user.user_id, title),
        )
        page = cursor.fetchone()
        if not page:
            raise HTTPException(404, "page not found")
        _parent_check(conn, body.parent_block_id, page["id"], user.user_id)
        # Push siblings at >= position down by 1 so positions stay dense.
        conn.execute(
            "UPDATE wiki_blocks SET position = position + 1 "
            "WHERE page_id = %s AND parent_block_id IS NOT DISTINCT FROM %s AND position >= %s",
            (page["id"], body.parent_block_id, body.position),
        )
        cursor = conn.execute(
            """
            INSERT INTO wiki_blocks (user_id, page_id, parent_block_id, position, content)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id, page_id, parent_block_id, position, content, created_at
            """,
            (user.user_id, page["id"], body.parent_block_id, body.position, body.content),
        )
        row = cursor.fetchone()
        conn.execute(
            "UPDATE wiki_pages SET updated_at = NOW(), mode = 'outline' WHERE id = %s",
            (page["id"],),
        )
        if page["mode"] != "outline" or "[[" in (body.content or ""):
            _refresh_links_from_blocks(conn, page["id"], user.user_id)
        conn.commit()
    wiki_cache.invalidate_user_wiki_cache(user.user_id)
    return _row_to_block(row)


@router.patch("/blocks/{block_id}")
def patch_block(block_id: int, body: BlockPatch, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        existing = _block_user_check(conn, block_id, user.user_id)
        sets: list[str] = []
        params: list = []
        if body.content is not None:
            sets.append("content = %s")
            params.append(body.content)
        if body.set_parent:
            _parent_check(conn, body.parent_block_id, existing["page_id"], user.user_id)
            sets.append("parent_block_id = %s")
            params.append(body.parent_block_id)
        if body.position is not None:
            sets.append("position = %s")
            params.append(body.position)
        if not sets:
            raise HTTPException(400, "no fields to update")
        sets.append("updated_at = NOW()")
        params.append(block_id)
        cursor = conn.execute(
            f"UPDATE wiki_blocks SET {', '.join(sets)} WHERE id = %s "
            "RETURNING id, page_id, parent_block_id, position, content, created_at",
            params,
        )
        row = cursor.fetchone()
        conn.execute(
            "UPDATE wiki_pages SET updated_at = NOW() WHERE id = %s",
            (existing["page_id"],),
        )
        # Skip full-page link rebuild on pure position/parent moves or plain
        # text edits where neither old nor new block content contains a link.
        links_may_have_changed = (
            body.content is not None
            and ("[[" in (existing["content"] or "") or "[[" in body.content)
        )
        if links_may_have_changed:
            _refresh_links_from_blocks(conn, existing["page_id"], user.user_id)
        conn.commit()
    if links_may_have_changed or body.set_parent:
        wiki_cache.invalidate_user_wiki_cache(user.user_id)
    return _row_to_block(row)


@router.delete("/blocks/{block_id}")
def delete_block(block_id: int, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        existing = _block_user_check(conn, block_id, user.user_id)
        conn.execute("DELETE FROM wiki_blocks WHERE id = %s", (block_id,))
        conn.execute(
            "UPDATE wiki_pages SET updated_at = NOW() WHERE id = %s",
            (existing["page_id"],),
        )
        _refresh_links_from_blocks(conn, existing["page_id"], user.user_id)
        conn.commit()
    wiki_cache.invalidate_user_wiki_cache(user.user_id)
    return {"ok": True}


# ─── Backlinks helpers ────────────────────────────────────────────


def _snippet_around(content: str, title: str, span: int = 80) -> str:
    pat = re.compile(r"\[\[\s*" + re.escape(title) + r"\s*\]\]", re.IGNORECASE)
    m = pat.search(content)
    if not m:
        return content[:200]
    start = max(0, m.start() - span)
    end = min(len(content), m.end() + span)
    snippet = content[start:end]
    if start > 0:
        snippet = "…" + snippet
    if end < len(content):
        snippet = snippet + "…"
    return snippet


# ─── Pasted-image uploads ─────────────────────────────────────────

_REPO_ROOT = Path(__file__).resolve().parents[2]

# Pasted images live with the other uploads, on the persistent volume — NOT
# inside the checkout. They were under <repo>/data/wiki-images, which on the
# server is the git working tree at /data/FullDNA: re-cloning it took every
# image with it, while the pages kept markdown pointing at files that no
# longer existed. Nothing on the volume references them now, and the ones
# pasted before Aug 3 2026 are gone.
#
# `is_dir()` rather than an unconditional path so a local checkout, which has
# no /data/uploads, still keeps its images beside the repo.
#
# BOTH readers resolve this the same way and must keep doing so — the backend
# writes here and mcp_server/dna_server.py reads the bytes back to inline them
# for the model. test_wiki_image_dir.py fails if the two ever disagree.
_UPLOAD_ROOT = Path(os.getenv("UPLOAD_DIR", "/data/uploads"))
_DEFAULT_WIKI_IMAGES = (
    _UPLOAD_ROOT / "wiki-images" if _UPLOAD_ROOT.is_dir()
    else _REPO_ROOT / "data" / "wiki-images"
)
WIKI_IMAGES_DIR = Path(os.getenv("WIKI_IMAGES_DIR", str(_DEFAULT_WIKI_IMAGES))).resolve()
WIKI_IMAGES_DIR.mkdir(parents=True, exist_ok=True)

_IMAGE_EXT_FOR_TYPE = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
}
_MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10MB — screenshots typically come in under 2MB


@router.post("/images")
async def upload_image(
    file: UploadFile = File(...),
    user: User = Depends(require_auth),
):
    """Accept a clipboard-pasted image and return a URL we can drop into
    a wiki block as `![](url)`. Storage is content-addressed so pasting
    the same screenshot twice doesn't double up on disk."""
    content_type = (file.content_type or "").lower()
    ext = _IMAGE_EXT_FOR_TYPE.get(content_type)
    if not ext:
        raise HTTPException(415, f"unsupported image type: {content_type or 'unknown'}")

    data = await file.read()
    if not data:
        raise HTTPException(400, "empty upload")
    if len(data) > _MAX_IMAGE_BYTES:
        raise HTTPException(413, f"image too large ({len(data)} bytes; max {_MAX_IMAGE_BYTES})")

    from starlette.concurrency import run_in_threadpool

    def _store_image() -> str:
        digest = hashlib.sha256(data).hexdigest()
        fname = f"{digest}.{ext}"
        from ..services import blob_store
        blob_store.put_wiki_image_bytes(
            fname,
            data,
            content_type=content_type,
            local_dir=WIKI_IMAGES_DIR,
        )

        # Record who may read it. Storage is content-addressed, so two people
        # pasting the same screenshot share one file and both own it — hence a
        # grant per (file, person) rather than an owner column.
        with get_db_context() as conn:
            conn.execute(
                "INSERT INTO wiki_images (filename, user_id) VALUES (%s, %s) "
                "ON CONFLICT (filename, user_id) DO NOTHING",
                (fname, user.user_id),
            )
            conn.commit()
        return fname

    filename = await run_in_threadpool(_store_image)
    return {"url": f"/wiki-images/{filename}", "bytes": len(data)}


# Mount graph/collections and typed wikilink resolution/suggest sub-routers.
from .wiki_collections import (  # noqa: E402, F401
    router as _collections_router,
    graph,
    concept_map,
    concept_context,
    set_concept,
    page_properties,
    set_page_properties,
    patch_page_properties,
    get_collection,
    set_collection_schema,
    add_collection_item,
)
from .wiki_resolve import (  # noqa: E402, F401
    router as _resolve_router,
    _resolve_exercise,
    _resolve_gene,
    _resolve_workout,
    _split_artist,
    _suggest_genes,
    _suggest_pages,
    _suggest_supps,
    _suggest_workouts,
    resolve_batch,
    resolve_link,
    suggest,
)

router.include_router(_collections_router)
router.include_router(_resolve_router)
