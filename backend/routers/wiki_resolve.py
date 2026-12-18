"""Typed wikilink resolution and autocomplete suggestions (/resolve, /suggest).

Mounted on backend.routers.wiki.router (prefix /api/wiki).
"""

import asyncio
import functools
import logging
import re
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..auth.dependencies import require_auth, User
from ..utils.workout_time import local_date_expr, workout_local_date

logger = logging.getLogger(__name__)
router = APIRouter()


def get_db_context():
    from . import wiki as _parent
    return _parent.get_db_context()


# ─── Typed wikilink resolver (book / song / album) ────────────────


def _split_artist(query: str) -> tuple[str, Optional[str]]:
    """Allow [[song:Yellow - Coldplay]] to disambiguate by artist.
    Returns (title, artist?). Splits only on the first ' - '."""
    if " - " in query:
        title, artist = query.split(" - ", 1)
        return title.strip(), artist.strip() or None
    return query.strip(), None


def _resolve_book_conn(conn, user_id: str, q: str) -> Optional[dict]:
    """Single-query prioritized book lookup (exact > prefix > substring/author)."""
    row = conn.execute(
        """
        SELECT id, title, author, cover_url, status, rating
        FROM books
        WHERE user_id = %s
          AND (lower(title) = lower(%s) OR title ILIKE %s OR coalesce(author, '') ILIKE %s)
        ORDER BY
          CASE
            WHEN lower(title) = lower(%s) THEN 0
            WHEN title ILIKE %s THEN 1
            ELSE 2
          END,
          id DESC
        LIMIT 1
        """,
        (user_id, q, f"%{q}%", f"%{q}%", q, q + "%"),
    ).fetchone()
    if not row:
        return None
    return {
        "type": "book",
        "id": row["id"],
        "title": row["title"],
        "author": row["author"],
        "cover_url": row.get("cover_url"),
        "status": row["status"],
        "rating": row["rating"],
        "href": f"/books?highlight={row['id']}",
    }


def _resolve_song_conn(conn, user_id: str, q: str) -> Optional[dict]:
    """Single-query prioritized song lookup (exact > prefix > substring)."""
    title, artist = _split_artist(q)
    params: list = [user_id, title, f"%{title}%"]
    sql = (
        "SELECT spotify_id, name, artist_names, album_name, album_image, spotify_url "
        "FROM spotify_tracks "
        "WHERE user_id = %s AND (lower(name) = lower(%s) OR name ILIKE %s)"
    )
    if artist:
        sql += " AND %s = ANY(artist_names)"
        params.append(artist)
    sql += (
        " ORDER BY CASE WHEN lower(name) = lower(%s) THEN 0 "
        "WHEN name ILIKE %s THEN 1 ELSE 2 END, rank LIMIT 1"
    )
    params.extend([title, title + "%"])
    row = conn.execute(sql, params).fetchone()
    if not row:
        return None
    return {
        "type": "song",
        "id": row["spotify_id"],
        "title": row["name"],
        "artist": ", ".join(row["artist_names"] or []),
        "album": row["album_name"],
        "cover_url": row["album_image"],
        # The in-app /music pages were removed (2026-08); Spotify's
        # own page is the only destination left.
        "href": row["spotify_url"],
        "spotify_url": row["spotify_url"],
    }


def _resolve_album_conn(conn, user_id: str, q: str) -> Optional[dict]:
    """Single-query prioritized album lookup (exact > prefix > substring)."""
    title, artist = _split_artist(q)
    params: list = [user_id, title, f"%{title}%"]
    sql = (
        "SELECT album_name, album_image, artist_names "
        "FROM spotify_tracks "
        "WHERE user_id = %s AND (lower(album_name) = lower(%s) OR album_name ILIKE %s)"
    )
    if artist:
        sql += " AND %s = ANY(artist_names)"
        params.append(artist)
    sql += (
        " ORDER BY CASE WHEN lower(album_name) = lower(%s) THEN 0 "
        "WHEN album_name ILIKE %s THEN 1 ELSE 2 END, rank LIMIT 1"
    )
    params.extend([title, title + "%"])
    row = conn.execute(sql, params).fetchone()
    if not row:
        return None
    return {
        "type": "album",
        "id": row["album_name"],
        "title": row["album_name"],
        "artist": ", ".join(row["artist_names"] or []),
        "cover_url": row["album_image"],
        "href": None,  # /music pages removed; albums have no external URL cached
    }


def _resolve_artist_conn(
    conn, user_id: str, q: str, track_artist_cache: Optional[list] = None
) -> Optional[dict]:
    """Single-query prioritized artist lookup with track artist_names fallback."""
    row = conn.execute(
        """
        SELECT spotify_id, name, image_url, spotify_url, genres
        FROM spotify_artists
        WHERE user_id = %s AND (lower(name) = lower(%s) OR name ILIKE %s)
        ORDER BY
          CASE
            WHEN lower(name) = lower(%s) THEN 0
            WHEN name ILIKE %s THEN 1
            ELSE 2
          END,
          spotify_id, rank
        LIMIT 1
        """,
        (user_id, q, f"%{q}%", q, q + "%"),
    ).fetchone()
    if row:
        return {
            "type": "artist",
            "id": row["spotify_id"],
            "title": row["name"],
            "cover_url": row["image_url"],
            "href": row["spotify_url"],
            "spotify_url": row["spotify_url"],
            "genres": list(row["genres"] or [])[:3],
        }
    # Fallback: derive from tracks where this artist appears.
    if track_artist_cache is None:
        cursor = conn.execute(
            "SELECT DISTINCT unnest(artist_names) AS name FROM spotify_tracks "
            "WHERE user_id = %s",
            (user_id,),
        )
        names = [r["name"] for r in cursor.fetchall() if r["name"]]
    else:
        if not track_artist_cache:
            cursor = conn.execute(
                "SELECT DISTINCT unnest(artist_names) AS name FROM spotify_tracks "
                "WHERE user_id = %s",
                (user_id,),
            )
            track_artist_cache.append([r["name"] for r in cursor.fetchall() if r["name"]])
        names = track_artist_cache[0]
    ql = q.lower()
    match = next((n for n in names if n.lower() == ql), None) \
        or next((n for n in names if n.lower().startswith(ql)), None) \
        or next((n for n in names if ql in n.lower()), None)
    if not match:
        return None
    return {
        "type": "artist",
        "id": match,  # No Spotify id; use name as the URL slug.
        "title": match,
        "cover_url": None,
        "href": None,  # /music pages removed; no external URL known
    }


def _format_supp_payload(
    canonical: str,
    def_id: Optional[int],
    info_url: Optional[str],
    image_url: Optional[str],
    rows: list[dict],
) -> dict:
    is_active = any(r["end_date"] is None for r in rows) if rows else False
    latest = rows[0] if rows else None
    dose_parts = []
    if latest:
        if latest["morning_dose"]:
            dose_parts.append(f"AM {latest['morning_dose']}")
        if latest["evening_dose"]:
            dose_parts.append(f"PM {latest['evening_dose']}")
    dose_summary = " · ".join(dose_parts) if dose_parts else None

    if is_active:
        status = "Currently taking"
    else:
        last_end = max((r["end_date"] for r in rows if r["end_date"]), default=None) if rows else None
        status = f"Last taken {last_end.isoformat()}" if last_end else "Past"

    brand = next((r["brand"] for r in rows if r["brand"]), None) if rows else None
    href = f"/supplements/{def_id}" if def_id else f"/supplements?highlight={canonical}"

    return {
        "type": "supp",
        "id": canonical,
        "permalink_id": def_id,
        "title": canonical,
        "brand": brand,
        "info_url": info_url,
        "cover_url": image_url,
        "active": is_active,
        "status": status,
        "dose": dose_summary,
        "period_count": len(rows),
        "href": href,
    }


def _lookup_supp_def_conn(conn, user_id: str, name: str):
    return conn.execute(
        """
        SELECT id, name, info_url, image_url
        FROM supplement_definitions
        WHERE user_id = %s AND archived_at IS NULL
          AND (lower(name) = lower(%s) OR name ILIKE %s)
        ORDER BY
          CASE
            WHEN lower(name) = lower(%s) THEN 0
            WHEN name ILIKE %s THEN 1
            ELSE 2
          END,
          id DESC
        LIMIT 1
        """,
        (user_id, name, f"%{name}%", name, name + "%"),
    ).fetchone()


def _resolve_supp_legacy_conn(conn, user_id: str, name: str) -> Optional[dict]:
    rep = conn.execute(
        """
        SELECT id, name
        FROM supplements
        WHERE user_id = %s AND archived_at IS NULL
          AND (lower(name) = lower(%s) OR name ILIKE %s)
        ORDER BY
          CASE
            WHEN lower(name) = lower(%s) THEN 0
            WHEN name ILIKE %s THEN 1
            ELSE 2
          END,
          (CASE WHEN end_date IS NULL THEN 0 ELSE 1 END),
          id DESC
        LIMIT 1
        """,
        (user_id, name, f"%{name}%", name, name + "%"),
    ).fetchone()
    if not rep:
        return None
    canonical = rep["name"]
    rows = conn.execute(
        """
        SELECT brand, morning_dose, evening_dose, info_url, image_url,
               start_date, end_date
        FROM supplements
        WHERE user_id = %s AND lower(name) = lower(%s) AND archived_at IS NULL
        ORDER BY COALESCE(end_date, '9999-12-31') DESC, start_date DESC NULLS LAST, id DESC
        """,
        (user_id, canonical),
    ).fetchall()
    info_url = next((r["info_url"] for r in rows if r["info_url"]), None)
    image_url = next((r["image_url"] for r in rows if r["image_url"]), None)
    return _format_supp_payload(canonical, None, info_url, image_url, rows)


def _resolve_supp_conn(conn, user_id: str, q: str) -> Optional[dict]:
    name = q.strip()
    def_row = _lookup_supp_def_conn(conn, user_id, name)
    if def_row:
        rows = conn.execute(
            """
            SELECT brand, morning_dose, evening_dose, start_date, end_date
            FROM supplement_periods
            WHERE definition_id = %s
            ORDER BY (CASE WHEN end_date IS NULL THEN 0 ELSE 1 END),
                     COALESCE(start_date, '1900-01-01') DESC,
                     id DESC
            """,
            (def_row["id"],),
        ).fetchall()
        return _format_supp_payload(
            def_row["name"], def_row["id"], def_row["info_url"], def_row["image_url"], rows
        )
    return _resolve_supp_legacy_conn(conn, user_id, name)


@router.get("/resolve")
def resolve_link(
    type: str = Query(..., pattern=r"^(book|song|album|artist|supp|gene|exercise|workout)$"),
    q: str = Query(..., min_length=1, max_length=500),
    user: User = Depends(require_auth),
):
    """Look up a typed wikilink target. Returns a small payload the
    frontend uses to render a chip + click destination."""
    q = q.strip()
    if type == "gene":
        return _resolve_gene(q, user.user_id)
    if type == "exercise":
        return _resolve_exercise(q, user.user_id)
    if type == "workout":
        return _resolve_workout(q, user.user_id)
    if type == "book":
        with get_db_context() as conn:
            res = _resolve_book_conn(conn, user.user_id, q)
        if not res:
            raise HTTPException(404, "book not found")
        return res

    if type == "song":
        with get_db_context() as conn:
            res = _resolve_song_conn(conn, user.user_id, q)
        if not res:
            raise HTTPException(404, "song not found")
        return res

    if type == "album":
        with get_db_context() as conn:
            res = _resolve_album_conn(conn, user.user_id, q)
        if not res:
            raise HTTPException(404, "album not found")
        return res

    if type == "artist":
        with get_db_context() as conn:
            res = _resolve_artist_conn(conn, user.user_id, q)
        if not res:
            raise HTTPException(404, "artist not found")
        return res

    # supp — resolve via the canonical supplement_definitions row, falling
    # back to the legacy `supplements` table for users whose data hasn't
    # finished migrating. Returns the definition id so the frontend can
    # link to /supplements/<id> for the permalink page.
    with get_db_context() as conn:
        res = _resolve_supp_conn(conn, user.user_id, q)
    if not res:
        raise HTTPException(404, "supplement not found")
    return res


class ResolveBatchItem(BaseModel):
    type: str = Field(..., pattern=r"^(book|song|album|artist|supp|gene|exercise|workout)$")
    q: str = Field(..., min_length=1, max_length=500)


class ResolveBatchBody(BaseModel):
    items: list[ResolveBatchItem] = Field(..., min_length=1, max_length=50)


def _batch_resolve_genes(conn, user_id: str, queries: dict[str, str]) -> dict[str, Optional[dict]]:
    """Resolve many unique [[gene:...]] targets in 1–2 queries with full APOE gating."""
    from ..services.disclosure import APOE_GENES, apoe_hidden, is_aggregate_gene, visible_gene_counts

    out: dict[str, Optional[dict]] = {}
    hidden = apoe_hidden(conn, user_id)
    to_lookup: dict[str, str] = {}
    for key, raw_q in queries.items():
        sym_up = raw_q.upper()
        if not sym_up:
            out[key] = None
            continue
        if sym_up in APOE_GENES and hidden:
            # Resolves the same whether or not there are APOE rows (HUD-66).
            out[key] = {
                "type": "gene",
                "id": sym_up,
                "title": sym_up,
                "cover_url": None,
                "variant_count": None,
                "max_magnitude": None,
                "href": f"/dna/gene/{sym_up}",
                "hidden_by_preference": True,
            }
        else:
            to_lookup[key] = raw_q

    if not to_lookup:
        return out

    lowers = list({q.lower() for q in to_lookup.values()})
    rows = conn.execute(
        """
        SELECT symbol, variant_count, max_magnitude
        FROM user_gene_variant_counts
        WHERE user_id = %s AND lower(symbol) = ANY(%s)
        """,
        (user_id, lowers),
    ).fetchall()
    by_lower: dict[str, dict] = {}
    for r in rows:
        sl = (r["symbol"] or "").lower()
        if sl and sl not in by_lower:
            by_lower[sl] = dict(r)

    if hidden:
        agg_symbols = [
            r["symbol"] for r in by_lower.values()
            if is_aggregate_gene(r["symbol"])
        ]
        if agg_symbols:
            seen_map = visible_gene_counts(conn, user_id, agg_symbols)
            for sl, r in list(by_lower.items()):
                if is_aggregate_gene(r["symbol"]):
                    seen = seen_map.get(r["symbol"].upper())
                    by_lower[sl] = {
                        "symbol": r["symbol"],
                        "variant_count": seen["n"] if seen else 0,
                        "max_magnitude": seen["max_magnitude"] if seen else None,
                    }

    for key, raw_q in to_lookup.items():
        row = by_lower.get(raw_q.lower())
        if not row or (row["variant_count"] or 0) == 0:
            out[key] = None
        else:
            out[key] = {
                "type": "gene",
                "id": row["symbol"],
                "title": row["symbol"],
                "cover_url": None,
                "variant_count": row["variant_count"],
                "max_magnitude": row["max_magnitude"],
                "href": f"/dna/gene/{row['symbol']}",
            }
    return out


def _batch_resolve_exercises(conn, user_id: str, queries: dict[str, str]) -> dict[str, Optional[dict]]:
    """Resolve many unique [[exercise:...]] targets in 1 SQL query."""
    from .workouts import _EXERCISE_CANONICAL, _get_aliases

    out: dict[str, Optional[dict]] = {}
    specs: dict[str, tuple[str, list[str]]] = {}
    all_aliases: set[str] = set()
    for key, raw_q in queries.items():
        name = raw_q.strip()
        if not name:
            out[key] = None
            continue
        canonical = _EXERCISE_CANONICAL.get(name) or _EXERCISE_CANONICAL.get(name.lower()) or name
        aliases = _get_aliases(canonical)
        specs[key] = (canonical, aliases)
        all_aliases.update(aliases)

    if not specs:
        return out

    rows = conn.execute(
        """
        SELECT exercise_name, workout_count, total_sets, max_weight,
               total_volume, first_performed, last_performed
        FROM user_exercise_summary
        WHERE user_id = %s AND exercise_name = ANY(%s)
        """,
        (user_id, list(all_aliases)),
    ).fetchall()
    by_name = {r["exercise_name"]: r for r in rows}

    for key, (canonical, aliases) in specs.items():
        matched = [by_name[a] for a in aliases if a in by_name]
        if not matched:
            out[key] = None
            continue
        workout_count = sum(int(r["workout_count"] or 0) for r in matched)
        if not workout_count:
            out[key] = None
            continue
        total_sets = sum(int(r["total_sets"] or 0) for r in matched)
        weights = [r["max_weight"] for r in matched if r["max_weight"] is not None]
        max_weight = max(weights) if weights else None
        total_volume = sum(float(r["total_volume"] or 0.0) for r in matched)
        firsts = [r["first_performed"] for r in matched if r["first_performed"] is not None]
        lasts = [r["last_performed"] for r in matched if r["last_performed"] is not None]
        out[key] = {
            "type": "exercise",
            "id": canonical,
            "title": canonical,
            "cover_url": None,
            "workout_count": workout_count,
            "total_sets": total_sets,
            "max_weight": max_weight,
            "total_volume": total_volume,
            "first_performed": min(firsts) if firsts else None,
            "last_performed": max(lasts) if lasts else None,
            "href": f"/workouts/exercise/{canonical}",
        }
    return out


def _batch_resolve_workouts(conn, user_id: str, queries: dict[str, str]) -> dict[str, Optional[dict]]:
    """Resolve many unique [[workout:<source>:<id>]] targets in ≤1 query per source."""
    out: dict[str, Optional[dict]] = {k: None for k in queries}
    strong_keys: dict[int, list[str]] = {}
    manual_keys: dict[int, list[str]] = {}
    oura_keys: dict[str, list[str]] = {}

    for key, raw_q in queries.items():
        try:
            source, wid = _parse_workout_target(raw_q)
        except HTTPException:
            continue
        if source == "strong":
            try:
                strong_keys.setdefault(int(wid), []).append(key)
            except ValueError:
                continue
        elif source == "manual":
            try:
                manual_keys.setdefault(int(wid), []).append(key)
            except ValueError:
                continue
        elif source == "oura":
            oura_keys.setdefault(wid, []).append(key)

    if strong_keys:
        rows = conn.execute(
            """
            SELECT id, name, date, start_time, duration_seconds,
                   exercise_count, set_count, total_volume
            FROM strong_workouts
            WHERE user_id = %s AND id = ANY(%s)
            """,
            (user_id, list(strong_keys.keys())),
        ).fetchall()
        for row in rows:
            payload = {
                "type": "workout",
                "id": f"strong:{row['id']}",
                "source": "strong",
                "workout_id": str(row["id"]),
                "title": row["name"] or "Strong workout",
                "workout_date": str(row["date"]) if row["date"] else None,
                "duration_minutes": round(row["duration_seconds"] / 60, 1) if row["duration_seconds"] else None,
                "exercise_count": row["exercise_count"],
                "set_count": row["set_count"],
                "total_volume_kg": row["total_volume"],
                "cover_url": None,
                "href": f"/workouts/strong/{row['id']}",
            }
            for k in strong_keys.get(row["id"], ()):
                out[k] = payload

    if manual_keys:
        rows = conn.execute(
            """
            SELECT mw.id, mw.name, mw.start_time, mw.end_time, mw.timezone,
                   mw.duration_seconds, mw.calories, mw.status,
                   COUNT(DISTINCT ms.exercise_name) AS exercise_count,
                   COUNT(CASE WHEN ms.set_type = 'working' THEN 1 END) AS set_count,
                   SUM(CASE WHEN ms.set_type = 'working'
                            THEN COALESCE(ms.weight_kg,0)*COALESCE(ms.reps,0)
                            ELSE 0 END) AS total_volume
            FROM manual_workouts mw
            LEFT JOIN manual_sets ms ON ms.workout_id = mw.id
            WHERE mw.user_id = %s AND mw.id = ANY(%s) AND mw.status <> 'planned'
            GROUP BY mw.id
            """,
            (user_id, list(manual_keys.keys())),
        ).fetchall()
        for row in rows:
            payload = {
                "type": "workout",
                "id": f"manual:{row['id']}",
                "source": "manual",
                "workout_id": str(row["id"]),
                "title": row["name"] or "Manual workout",
                "workout_date": workout_local_date(row["start_time"], row["timezone"]),
                "duration_minutes": round(row["duration_seconds"] / 60, 1) if row["duration_seconds"] else None,
                "exercise_count": row["exercise_count"],
                "set_count": row["set_count"],
                "total_volume_kg": row["total_volume"],
                "calories": row["calories"],
                "cover_url": None,
                "href": f"/workouts/manual/{row['id']}",
            }
            for k in manual_keys.get(row["id"], ()):
                out[k] = payload

    if oura_keys:
        rows = conn.execute(
            """
            SELECT id, day, activity, label, duration, calories, distance,
                   average_heart_rate, max_heart_rate, intensity
            FROM oura_workouts
            WHERE user_id = %s AND id = ANY(%s)
            """,
            (user_id, list(oura_keys.keys())),
        ).fetchall()
        for row in rows:
            payload = {
                "type": "workout",
                "id": f"oura:{row['id']}",
                "source": "oura",
                "workout_id": row["id"],
                "title": row["label"] or row["activity"] or "Oura activity",
                "workout_date": str(row["day"]) if row["day"] else None,
                "duration_minutes": round(row["duration"] / 60, 1) if row["duration"] else None,
                "calories": row["calories"],
                "distance_m": row["distance"],
                "average_heart_rate": row["average_heart_rate"],
                "max_heart_rate": row["max_heart_rate"],
                "intensity": row["intensity"],
                "cover_url": None,
                "href": f"/workouts/oura/{row['id']}",
            }
            for k in oura_keys.get(row["id"], ()):
                out[k] = payload

    return out


def _batch_resolve_supps(conn, user_id: str, queries: dict[str, str]) -> dict[str, Optional[dict]]:
    """Resolve many unique [[supp:...]] targets, batching supplement_periods into 1 query."""
    out: dict[str, Optional[dict]] = {}
    defs_by_key: dict[str, dict] = {}
    legacy_keys: dict[str, str] = {}
    for key, raw_q in queries.items():
        name = raw_q.strip()
        if not name:
            out[key] = None
            continue
        def_row = _lookup_supp_def_conn(conn, user_id, name)
        if def_row:
            defs_by_key[key] = def_row
        else:
            legacy_keys[key] = name

    if defs_by_key:
        def_ids = list({r["id"] for r in defs_by_key.values()})
        period_rows = conn.execute(
            """
            SELECT definition_id, brand, morning_dose, evening_dose, start_date, end_date
            FROM supplement_periods
            WHERE definition_id = ANY(%s)
            ORDER BY definition_id,
                     (CASE WHEN end_date IS NULL THEN 0 ELSE 1 END),
                     COALESCE(start_date, '1900-01-01') DESC,
                     id DESC
            """,
            (def_ids,),
        ).fetchall()
        periods_by_def: dict[int, list] = {}
        for pr in period_rows:
            periods_by_def.setdefault(pr["definition_id"], []).append(pr)
        for key, def_row in defs_by_key.items():
            out[key] = _format_supp_payload(
                def_row["name"],
                def_row["id"],
                def_row["info_url"],
                def_row["image_url"],
                periods_by_def.get(def_row["id"], []),
            )

    for key, name in legacy_keys.items():
        out[key] = _resolve_supp_legacy_conn(conn, user_id, name)

    return out


@router.post("/resolve-batch")
def resolve_batch(
    body: ResolveBatchBody,
    user: User = Depends(require_auth),
):
    """Resolve up to 50 typed wikilink targets in one request and one DB
    connection. Returns `{"results": [...]}` aligned with `body.items`
    (`null` when an item is not found). Enforces identical per-user RLS
    and APOE disclosure gating as `GET /api/wiki/resolve`."""
    # Group unique queries by type, preserving exact output order via keys.
    item_keys: list[tuple[str, str]] = []
    by_type: dict[str, dict[str, str]] = {}
    for item in body.items:
        q = item.q.strip()
        # Preserve case for workout IDs (oura IDs may be case-sensitive) and
        # exercise canonical fallback; lowercase for case-insensitive lookups.
        dedup_q = q if item.type in ("workout", "exercise") else q.lower()
        key = (item.type, dedup_q)
        item_keys.append(key)
        bucket = by_type.setdefault(item.type, {})
        if dedup_q not in bucket:
            bucket[dedup_q] = q

    resolved: dict[tuple[str, str], Optional[dict]] = {}
    with get_db_context() as conn:
        if "gene" in by_type:
            for k, val in _batch_resolve_genes(conn, user.user_id, by_type["gene"]).items():
                resolved[("gene", k)] = val
        if "exercise" in by_type:
            for k, val in _batch_resolve_exercises(conn, user.user_id, by_type["exercise"]).items():
                resolved[("exercise", k)] = val
        if "workout" in by_type:
            for k, val in _batch_resolve_workouts(conn, user.user_id, by_type["workout"]).items():
                resolved[("workout", k)] = val
        if "supp" in by_type:
            for k, val in _batch_resolve_supps(conn, user.user_id, by_type["supp"]).items():
                resolved[("supp", k)] = val
        if "book" in by_type:
            for k, raw_q in by_type["book"].items():
                resolved[("book", k)] = _resolve_book_conn(conn, user.user_id, raw_q) if raw_q else None
        if "song" in by_type:
            for k, raw_q in by_type["song"].items():
                resolved[("song", k)] = _resolve_song_conn(conn, user.user_id, raw_q) if raw_q else None
        if "album" in by_type:
            for k, raw_q in by_type["album"].items():
                resolved[("album", k)] = _resolve_album_conn(conn, user.user_id, raw_q) if raw_q else None
        if "artist" in by_type:
            track_cache: list = []
            for k, raw_q in by_type["artist"].items():
                resolved[("artist", k)] = (
                    _resolve_artist_conn(conn, user.user_id, raw_q, track_cache) if raw_q else None
                )

    return {"results": [resolved.get(k) for k in item_keys]}


@router.get("/suggest")
async def suggest(
    user: User = Depends(require_auth),
    q: str = Query("", max_length=200),
    type: Optional[str] = Query(None, pattern=r"^(page|book|song|album|artist|supp|metric|gene|exercise|workout)$"),
    limit: int = Query(8, ge=1, le=30),
):
    """Top matches across pages + books + tracks (songs/albums) for the
    `[[` autocomplete in the wiki editor. Empty query returns the most
    recently-touched of each kind so the popover isn't blank.

    When `type` is None we run all branches concurrently on a thread
    pool (each gets its own pooled DB connection) so total wall time
    is max(branch) rather than sum(branch). Branches are independent
    apart from page→aliases dedup, which lives inside a single helper."""
    q = q.strip()
    pattern = f"%{q}%" if q else "%"

    p = functools.partial
    branches = []
    if type in (None, "page"):
        branches.append(p(_suggest_pages, user.user_id, q, pattern, limit))
    if type in (None, "book"):
        branches.append(p(_suggest_books, user.user_id, q, pattern, limit))
    if type in (None, "song"):
        branches.append(p(_suggest_songs, user.user_id, pattern, limit))
    if type in (None, "album"):
        branches.append(p(_suggest_albums, user.user_id, pattern, limit))
    if type in (None, "artist"):
        branches.append(p(_suggest_artists, user.user_id, pattern, limit))
    if type in (None, "supp"):
        branches.append(p(_suggest_supps, user.user_id, pattern, limit))
    if type in (None, "workout"):
        branches.append(p(_suggest_workouts, user.user_id, q, pattern, limit))
    if type in (None, "exercise"):
        branches.append(p(_suggest_exercises, user.user_id, q, pattern, limit))
    if type in (None, "gene"):
        branches.append(p(_suggest_genes, user.user_id, q, pattern, limit))

    results = await asyncio.gather(*[asyncio.to_thread(fn) for fn in branches])
    out: list[dict] = [item for sub in results for item in sub]

    # Round-robin interleave by type so high-volume branches (e.g. 1.3k
    # books) can't crowd out lower-volume ones like supps before the
    # final cap. Each type keeps its internal order; the merged list
    # rotates through the type buckets.
    buckets: dict[str, list[dict]] = {}
    for s in out:
        buckets.setdefault(s["type"], []).append(s)
    merged: list[dict] = []
    while any(buckets.values()):
        for k in list(buckets):
            if buckets[k]:
                merged.append(buckets[k].pop(0))
    return merged[:limit * 4]  # cap so the popover stays small


# ─── Per-type suggest helpers ─────────────────────────────────────
#
# Each helper takes plain values (not request state) and returns its
# slice of the result list. They run on a thread pool via
# asyncio.to_thread in `suggest`, so each opens its own pooled
# connection rather than threading one across branches.


def _suggest_pages(user_id: str, q: str, pattern: str, limit: int) -> list[dict]:
    out: list[dict] = []
    seen_page_titles: set[str] = set()
    with get_db_context() as conn:
        cursor = conn.execute(
            """
            SELECT title, is_daily, updated_at
            FROM wiki_pages
            WHERE user_id = %s AND title ILIKE %s
              AND title NOT LIKE '\\_\\_supp\\_notes\\_\\_:%%' ESCAPE '\\'
            ORDER BY (CASE WHEN lower(title) = lower(%s) THEN 0 ELSE 1 END),
                     updated_at DESC
            LIMIT %s
            """,
            (user_id, pattern, q, limit),
        )
        for r in cursor.fetchall():
            seen_page_titles.add(r["title"].lower())
            out.append({
                "type": "page",
                "label": r["title"],
                "subtitle": "Daily note" if r["is_daily"] else "Page",
                "insert": r["title"],
                "cover_url": None,
            })

        # Aliases: surface as suggestions whose insert is the canonical
        # title, with the alias shown in the subtitle so the user knows
        # why the row matched. Skip pages we already returned via title
        # match to avoid duplicates.
        cursor = conn.execute(
            """
            SELECT a.alias, p.title, p.is_daily, p.updated_at
            FROM wiki_aliases a
            JOIN wiki_pages p ON p.id = a.page_id
            WHERE a.user_id = %s AND a.alias ILIKE %s
            ORDER BY (CASE WHEN lower(a.alias) = lower(%s) THEN 0 ELSE 1 END),
                     p.updated_at DESC
            LIMIT %s
            """,
            (user_id, pattern, q, limit),
        )
        for r in cursor.fetchall():
            if r["title"].lower() in seen_page_titles:
                continue
            seen_page_titles.add(r["title"].lower())
            out.append({
                "type": "page",
                "label": r["alias"],
                "subtitle": f"Alias of {r['title']}",
                "insert": r["title"],
                "cover_url": None,
            })
    return out


def _suggest_books(user_id: str, q: str, pattern: str, limit: int) -> list[dict]:
    out: list[dict] = []
    with get_db_context() as conn:
        cursor = conn.execute(
            """
            SELECT id, title, author, cover_url
            FROM books
            WHERE user_id = %s AND (title ILIKE %s OR coalesce(author, '') ILIKE %s)
            ORDER BY (CASE WHEN lower(title) = lower(%s) THEN 0 ELSE 1 END), updated_at DESC
            LIMIT %s
            """,
            (user_id, pattern, pattern, q, limit),
        )
        for r in cursor.fetchall():
            out.append({
                "type": "book",
                "label": r["title"],
                "subtitle": r["author"] or "Book",
                "insert": f"book:{r['title']}",
                "cover_url": r.get("cover_url"),
            })
    return out


def _suggest_songs(user_id: str, pattern: str, limit: int) -> list[dict]:
    out: list[dict] = []
    with get_db_context() as conn:
        cursor = conn.execute(
            """
            SELECT name, artist_names, album_image
            FROM spotify_tracks
            WHERE user_id = %s AND name ILIKE %s
            ORDER BY rank LIMIT %s
            """,
            (user_id, pattern, limit),
        )
        for r in cursor.fetchall():
            artists = ", ".join(r["artist_names"] or [])
            primary = (r["artist_names"] or [None])[0]
            insert = f"song:{r['name']} - {primary}" if primary else f"song:{r['name']}"
            out.append({
                "type": "song",
                "label": r["name"],
                "subtitle": artists or "Song",
                "insert": insert,
                "cover_url": r["album_image"],
            })
    return out


def _suggest_albums(user_id: str, pattern: str, limit: int) -> list[dict]:
    out: list[dict] = []
    with get_db_context() as conn:
        cursor = conn.execute(
            """
            SELECT album_name, artist_names, album_image, MIN(rank) AS r
            FROM spotify_tracks
            WHERE user_id = %s AND album_name ILIKE %s
            GROUP BY album_name, artist_names, album_image
            ORDER BY r LIMIT %s
            """,
            (user_id, pattern, limit),
        )
        for r in cursor.fetchall():
            artists = ", ".join(r["artist_names"] or [])
            primary = (r["artist_names"] or [None])[0]
            insert = f"album:{r['album_name']} - {primary}" if primary else f"album:{r['album_name']}"
            out.append({
                "type": "album",
                "label": r["album_name"],
                "subtitle": artists or "Album",
                "insert": insert,
                "cover_url": r["album_image"],
            })
    return out


def _suggest_artists(user_id: str, pattern: str, limit: int) -> list[dict]:
    out: list[dict] = []
    with get_db_context() as conn:
        cursor = conn.execute(
            """
            SELECT DISTINCT ON (lower(name))
                   name, image_url, genres, MIN(rank) OVER (PARTITION BY name) AS r
            FROM spotify_artists
            WHERE user_id = %s AND name ILIKE %s
            ORDER BY lower(name), r
            LIMIT %s
            """,
            (user_id, pattern, limit),
        )
        for r in cursor.fetchall():
            g = list(r["genres"] or [])
            out.append({
                "type": "artist",
                "label": r["name"],
                "subtitle": (", ".join(g[:2]) if g else "Artist"),
                "insert": f"artist:{r['name']}",
                "cover_url": r["image_url"],
            })
    return out


def _suggest_supps(user_id: str, pattern: str, limit: int) -> list[dict]:
    out: list[dict] = []
    with get_db_context() as conn:
        # Supplements live in supplement_definitions (one row per
        # user × canonical name) since m026; legacy `supplements`
        # hasn't been written to since the May 4 refactor. Union
        # both so old data (pre-refactor) and current data both
        # surface, deduped by lower(name).
        cursor = conn.execute(
            """
            WITH all_supps AS (
                SELECT d.name, d.image_url,
                       EXISTS (
                           SELECT 1 FROM supplement_periods p
                           WHERE p.definition_id = d.id AND p.end_date IS NULL
                       ) AS is_active,
                       NULL::text AS brand
                FROM supplement_definitions d
                WHERE d.user_id = %s AND d.archived_at IS NULL
                  AND d.name ILIKE %s
                UNION ALL
                SELECT s.name, s.image_url,
                       (SELECT bool_or(end_date IS NULL) FROM supplements s2
                          WHERE s2.user_id = s.user_id
                            AND lower(s2.name) = lower(s.name)
                            AND s2.archived_at IS NULL) AS is_active,
                       s.brand
                FROM supplements s
                WHERE s.user_id = %s AND s.archived_at IS NULL
                  AND s.name ILIKE %s
            )
            SELECT DISTINCT ON (lower(name))
                   name, brand, image_url, is_active
            FROM all_supps
            ORDER BY lower(name)
            LIMIT %s
            """,
            (user_id, pattern, user_id, pattern, limit),
        )
        for r in cursor.fetchall():
            subtitle = (
                "Currently taking" if r["is_active"]
                else (r["brand"] or "Past supplement")
            )
            out.append({
                "type": "supp",
                "label": r["name"],
                "subtitle": subtitle,
                "insert": f"supp:{r['name']}",
                "cover_url": r["image_url"],
            })
    return out


def _suggest_workouts(user_id: str, q: str, pattern: str, limit: int) -> list[dict]:
    # Union across the four workout sources with a per-source LIMIT
    # so each branch is bounded — without this, an empty query (or
    # a single-char query that matches a lot) seq-scans every row
    # in every table. The trigram GIN indexes on name/label/etc
    # (m040) make the ILIKE branches index-supported; the
    # (user_id, date DESC) btree indexes serve the empty-query
    # recency sort.
    out: list[dict] = []
    is_empty_q = not q
    with get_db_context() as conn:
            per_source = max(limit, 8)
            if is_empty_q:
                # Empty popover: just the most recent N from each source.
                workout_rows = conn.execute(
                    f"""
                    SELECT * FROM (
                        (SELECT 'strong' AS source,
                                CAST(id AS TEXT) AS wid, name,
                                NULLIF(date, '')::date AS date,
                                duration_seconds, exercise_count, set_count,
                                NULL::int AS average_heart_rate, NULL::float AS distance
                         FROM strong_workouts
                         WHERE user_id = %s
                         ORDER BY date DESC NULLS LAST LIMIT %s)
                        UNION ALL
                        (SELECT 'manual' AS source,
                                CAST(mw.id AS TEXT) AS wid, mw.name,
                                {local_date_expr('mw.start_time')} AS date, mw.duration_seconds,
                                NULL::int AS exercise_count, NULL::int AS set_count,
                                NULL::int AS average_heart_rate, NULL::float AS distance
                         FROM manual_workouts mw
                         WHERE mw.user_id = %s AND mw.status = 'completed'
                         ORDER BY mw.start_time DESC NULLS LAST LIMIT %s)
                        UNION ALL
                        (SELECT 'oura' AS source, id AS wid,
                                COALESCE(label, activity) AS name,
                                day::date AS date, duration AS duration_seconds,
                                NULL::int AS exercise_count, NULL::int AS set_count,
                                average_heart_rate::int AS average_heart_rate, distance
                         FROM oura_workouts
                         WHERE user_id = %s
                         ORDER BY day DESC NULLS LAST LIMIT %s)
                    ) t
                    ORDER BY date DESC NULLS LAST
                    LIMIT %s
                    """,
                    (user_id, per_source,
                     user_id, per_source,
                     user_id, per_source,
                     limit),
                ).fetchall()
            else:
                # Typed query: ILIKE against name fields. Drop the
                # COALESCE wrappers so the trigram index on `name` (etc)
                # gets used; NULL ILIKE anything is NULL (false), which
                # is what we want anyway.
                workout_rows = conn.execute(
                    f"""
                    SELECT * FROM (
                        (SELECT 'strong' AS source,
                                CAST(id AS TEXT) AS wid, name,
                                NULLIF(date, '')::date AS date,
                                duration_seconds, exercise_count, set_count,
                                NULL::int AS average_heart_rate, NULL::float AS distance
                         FROM strong_workouts
                         WHERE user_id = %s AND name ILIKE %s
                         ORDER BY date DESC NULLS LAST LIMIT %s)
                        UNION ALL
                        (SELECT 'manual' AS source,
                                CAST(mw.id AS TEXT) AS wid, mw.name,
                                {local_date_expr('mw.start_time')} AS date, mw.duration_seconds,
                                NULL::int AS exercise_count, NULL::int AS set_count,
                                NULL::int AS average_heart_rate, NULL::float AS distance
                         FROM manual_workouts mw
                         WHERE mw.user_id = %s AND mw.name ILIKE %s
                           AND mw.status = 'completed'
                         ORDER BY mw.start_time DESC NULLS LAST LIMIT %s)
                        UNION ALL
                        (SELECT 'oura' AS source, id AS wid,
                                COALESCE(label, activity) AS name,
                                day::date AS date, duration AS duration_seconds,
                                NULL::int AS exercise_count, NULL::int AS set_count,
                                average_heart_rate::int AS average_heart_rate, distance
                         FROM oura_workouts
                         WHERE user_id = %s AND (label ILIKE %s OR activity ILIKE %s)
                         ORDER BY day DESC NULLS LAST LIMIT %s)
                    ) t
                    ORDER BY date DESC NULLS LAST
                    LIMIT %s
                    """,
                    (user_id, pattern, per_source,
                     user_id, pattern, per_source,
                     user_id, pattern, pattern, per_source,
                     limit),
                ).fetchall()
            for r in workout_rows[:limit]:
                source = r["source"]
                name = r["name"] or {"strong": "Strong workout", "manual": "Manual workout",
                                      "oura": "Oura activity"}[source]
                date_str = str(r["date"]) if r["date"] else "—"
                # Source-specific subtitle so the user can disambiguate
                # similar-named sessions at a glance.
                if source in ("strong", "manual") and r["set_count"]:
                    summary = f"{source.title()} · {date_str} · {r['set_count']} sets"
                    if r["exercise_count"]:
                        summary = f"{source.title()} · {date_str} · {r['exercise_count']} exercises · {r['set_count']} sets"
                elif source == "oura":
                    mins = r["duration_seconds"] / 60 if r["duration_seconds"] else None
                    parts = [source.title(), date_str]
                    if mins:
                        parts.append(f"{round(mins)} min")
                    if r["average_heart_rate"]:
                        parts.append(f"avg HR {r['average_heart_rate']}")
                    summary = " · ".join(parts)
                else:
                    summary = f"{source.title()} · {date_str}"
                out.append({
                    "type": "workout",
                    "label": f"{name} · {date_str}",
                    "subtitle": summary,
                    "insert": f"workout:{source}:{r['wid']}",
                    "cover_url": None,
                })
    return out


def _suggest_exercises(user_id: str, q: str, pattern: str, limit: int) -> list[dict]:
    # Hits the materialised cache (m041) instead of joining sets ⨝
    # workouts every keystroke. Cache stays current via
    # exercise_cache.refresh_user_exercise_cache on workout writes.
    out: list[dict] = []
    with get_db_context() as conn:
        cursor = conn.execute(
            """
            SELECT exercise_name, workout_count
            FROM user_exercise_summary
            WHERE user_id = %s AND exercise_name ILIKE %s
            ORDER BY (CASE WHEN lower(exercise_name) = lower(%s) THEN 0 ELSE 1 END),
                     workout_count DESC,
                     exercise_name
            LIMIT %s
            """,
            (user_id, pattern, q, limit),
        )
        for r in cursor.fetchall():
            n = r["workout_count"]
            out.append({
                "type": "exercise",
                "label": r["exercise_name"],
                "subtitle": f"Exercise · {n} workout{'s' if n != 1 else ''}",
                "insert": f"exercise:{r['exercise_name']}",
                "cover_url": None,
            })
    return out


def _suggest_genes(user_id: str, q: str, pattern: str, limit: int) -> list[dict]:
    # Hits the materialised cache (m037) instead of re-doing the
    # variants ⨝ annotations ⨝ unnest(string_to_array) join on every
    # keystroke. Cache stays current via dna_import refresh hooks.
    out: list[dict] = []
    with get_db_context() as conn:
        cursor = conn.execute(
            """
            SELECT symbol, variant_count AS n
            FROM user_gene_variant_counts
            WHERE user_id = %s AND symbol ILIKE %s
            ORDER BY (CASE WHEN lower(symbol) = lower(%s) THEN 0 ELSE 1 END),
                     variant_count DESC,
                     symbol
            LIMIT %s
            """,
            (user_id, pattern, q, limit),
        )
        rows = cursor.fetchall()
        from ..services.disclosure import APOE_GENES, apoe_hidden, is_aggregate_gene, visible_gene_counts
        if apoe_hidden(conn, user_id):
            # Whether APOE is listed would say whether it has variants (HUD-66).
            rows = [dict(r) for r in rows if (r["symbol"] or "").upper() not in APOE_GENES]
            # A stored count for a gene beside APOE counted its hidden rows
            # too: count the visible ones instead (HUD-109).
            near = [r["symbol"] for r in rows if is_aggregate_gene(r["symbol"])]
            if near:
                seen = visible_gene_counts(conn, user_id, near)
                rows = [{**r, "n": seen[r["symbol"].upper()]["n"]} if is_aggregate_gene(r["symbol"]) else r
                        for r in rows if not is_aggregate_gene(r["symbol"]) or r["symbol"].upper() in seen]
        for r in rows:
            n = r["n"]
            out.append({
                "type": "gene",
                "label": r["symbol"],
                "subtitle": f"Gene · {n} variant{'s' if n != 1 else ''}",
                "insert": f"gene:{r['symbol']}",
                "cover_url": None,
            })
    return out


def _parse_workout_target(q: str) -> tuple[str, str]:
    """[[workout:<source>:<id>]] — split into (source, id). Source is
    one of strong/manual/oura. Raises 404 if the encoding is
    malformed; callers should let the HTTPException bubble."""
    q = q.strip()
    if ":" not in q:
        raise HTTPException(404, "workout target must be '<source>:<id>'")
    source, _, wid = q.partition(":")
    source = source.strip().lower()
    wid = wid.strip()
    if source not in {"strong", "manual", "oura"} or not wid:
        raise HTTPException(404, f"unknown workout source {source!r}")
    return source, wid


def _resolve_workout(q: str, user_id: str) -> dict:
    """Resolve a [[workout:<source>:<id>]] target. Each source has
    its own table layout, so this dispatches and normalises into a
    common chip payload."""
    source, wid = _parse_workout_target(q)
    with get_db_context() as conn:
        if source == "strong":
            try:
                wid_int = int(wid)
            except ValueError:
                raise HTTPException(404, "strong workout id must be an integer")
            row = conn.execute(
                """
                SELECT id, name, date, start_time, duration_seconds,
                       exercise_count, set_count, total_volume
                FROM strong_workouts
                WHERE user_id = %s AND id = %s
                """,
                (user_id, wid_int),
            ).fetchone()
            if not row:
                raise HTTPException(404, "workout not found")
            return {
                "type": "workout",
                "id": f"strong:{row['id']}",
                "source": "strong",
                "workout_id": str(row["id"]),
                "title": row["name"] or "Strong workout",
                "workout_date": str(row["date"]) if row["date"] else None,
                "duration_minutes": round(row["duration_seconds"] / 60, 1) if row["duration_seconds"] else None,
                "exercise_count": row["exercise_count"],
                "set_count": row["set_count"],
                "total_volume_kg": row["total_volume"],
                "cover_url": None,
                "href": f"/workouts/strong/{row['id']}",
            }
        if source == "manual":
            try:
                wid_int = int(wid)
            except ValueError:
                raise HTTPException(404, "manual workout id must be an integer")
            row = conn.execute(
                """
                SELECT mw.id, mw.name, mw.start_time, mw.end_time, mw.timezone,
                       mw.duration_seconds, mw.calories, mw.status,
                       COUNT(DISTINCT ms.exercise_name) AS exercise_count,
                       COUNT(CASE WHEN ms.set_type = 'working' THEN 1 END) AS set_count,
                       SUM(CASE WHEN ms.set_type = 'working'
                                THEN COALESCE(ms.weight_kg,0)*COALESCE(ms.reps,0)
                                ELSE 0 END) AS total_volume
                FROM manual_workouts mw
                LEFT JOIN manual_sets ms ON ms.workout_id = mw.id
                WHERE mw.user_id = %s AND mw.id = %s AND mw.status <> 'planned'
                GROUP BY mw.id
                """,
                (user_id, wid_int),
            ).fetchone()
            if not row:
                raise HTTPException(404, "workout not found")
            return {
                "type": "workout",
                "id": f"manual:{row['id']}",
                "source": "manual",
                "workout_id": str(row["id"]),
                "title": row["name"] or "Manual workout",
                "workout_date": workout_local_date(row["start_time"], row["timezone"]),
                "duration_minutes": round(row["duration_seconds"] / 60, 1) if row["duration_seconds"] else None,
                "exercise_count": row["exercise_count"],
                "set_count": row["set_count"],
                "total_volume_kg": row["total_volume"],
                "calories": row["calories"],
                "cover_url": None,
                "href": f"/workouts/manual/{row['id']}",
            }
        if source == "oura":
            row = conn.execute(
                """
                SELECT id, day, activity, label, duration, calories, distance,
                       average_heart_rate, max_heart_rate, intensity
                FROM oura_workouts
                WHERE user_id = %s AND id = %s
                """,
                (user_id, wid),
            ).fetchone()
            if not row:
                raise HTTPException(404, "workout not found")
            return {
                "type": "workout",
                "id": f"oura:{row['id']}",
                "source": "oura",
                "workout_id": row["id"],
                "title": row["label"] or row["activity"] or "Oura activity",
                "workout_date": str(row["day"]) if row["day"] else None,
                "duration_minutes": round(row["duration"] / 60, 1) if row["duration"] else None,
                "calories": row["calories"],
                "distance_m": row["distance"],
                "average_heart_rate": row["average_heart_rate"],
                "max_heart_rate": row["max_heart_rate"],
                "intensity": row["intensity"],
                "cover_url": None,
                "href": f"/workouts/oura/{row['id']}",
            }
        raise HTTPException(404, "workout not found")


def _resolve_exercise(q: str, user_id: str) -> dict:
    """Resolve a [[exercise:NAME]] target via the user_exercise_summary
    cache (m041), folding aliases onto the canonical name."""
    from .workouts import _EXERCISE_CANONICAL, _get_aliases
    name = q.strip()
    if not name:
        raise HTTPException(404, "exercise not found")
    canonical = _EXERCISE_CANONICAL.get(name) or _EXERCISE_CANONICAL.get(name.lower()) or name
    aliases = _get_aliases(canonical)
    placeholders = ",".join(["%s"] * len(aliases))
    with get_db_context() as conn:
        # The cache stores one row per (user_id, exercise_name).
        # Aliases collapse here: SUM the counts/volumes across rows,
        # MAX the max_weight, MIN/MAX the dates.
        cursor = conn.execute(
            f"""
            SELECT SUM(workout_count) AS workout_count,
                   SUM(total_sets) AS total_sets,
                   MAX(max_weight) AS max_weight,
                   SUM(total_volume) AS total_volume,
                   MIN(first_performed) AS first_performed,
                   MAX(last_performed) AS last_performed
            FROM user_exercise_summary
            WHERE user_id = %s AND exercise_name IN ({placeholders})
            """,
            [user_id, *aliases],
        )
        row = cursor.fetchone()
    if not row or not row["workout_count"]:
        raise HTTPException(404, "exercise not found")
    return {
        "type": "exercise",
        "id": canonical,
        "title": canonical,
        "cover_url": None,
        "workout_count": int(row["workout_count"]),
        "total_sets": int(row["total_sets"]) if row["total_sets"] else 0,
        "max_weight": row["max_weight"],
        "total_volume": float(row["total_volume"]) if row["total_volume"] else 0.0,
        "first_performed": row["first_performed"],
        "last_performed": row["last_performed"],
        "href": f"/workouts/exercise/{canonical}",
    }


def _resolve_gene(q: str, user_id: str) -> dict:
    """Resolve a [[gene:SYMBOL]] target via the materialised cache."""
    q = q.strip()
    if not q:
        raise HTTPException(404, "gene not found")
    from ..services.disclosure import APOE_GENES, apoe_hidden, is_aggregate_gene, visible_gene_counts
    with get_db_context() as conn:
        hidden = apoe_hidden(conn, user_id)
        if q.upper() in APOE_GENES and hidden:
            # Resolves the same whether or not there are APOE rows (HUD-66).
            return {"type": "gene", "id": q.upper(), "title": q.upper(), "cover_url": None,
                    "variant_count": None, "max_magnitude": None, "href": f"/dna/gene/{q.upper()}",
                    "hidden_by_preference": True}
        cursor = conn.execute(
            """
            SELECT symbol, variant_count, max_magnitude
            FROM user_gene_variant_counts
            WHERE user_id = %s AND lower(symbol) = lower(%s)
            LIMIT 1
            """,
            (user_id, q),
        )
        row = cursor.fetchone()
        if row and hidden and is_aggregate_gene(row["symbol"]):
            # The stored count includes hidden rows (HUD-109): the visible ones.
            seen = visible_gene_counts(conn, user_id, [row["symbol"]]).get(row["symbol"].upper())
            row = {"symbol": row["symbol"], "variant_count": seen["n"] if seen else 0,
                   "max_magnitude": seen["max_magnitude"] if seen else None}
    if not row or (row["variant_count"] or 0) == 0:
        raise HTTPException(404, "gene not found")
    return {
        "type": "gene",
        "id": row["symbol"],
        "title": row["symbol"],
        "cover_url": None,
        "variant_count": row["variant_count"],
        "max_magnitude": row["max_magnitude"],
        "href": f"/dna/gene/{row['symbol']}",
    }


