"""Ingest for passive location capture, and the rollups built from it.

The phone uploads in batches and re-sends anything it isn't sure landed, so
every write here is idempotent on (user, timestamp, position). Nothing is
rejected for being redundant — a duplicate is the client behaving correctly
after a dropped connection.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import (APIRouter, BackgroundTasks, Depends, File, HTTPException,
                     Query, UploadFile)
from pydantic import BaseModel, Field

from ..auth.dependencies import require_auth, User
from ..database import get_db_context
from ..services import places as place_service
from ..services import location as loc
from ..services import saved_places as sp
from ..services.analytics import MIKE_ONLY
from .features import require_feature

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/location", tags=["location"])

# Location tracking is behind the Operator-Personal-Modules flag (HUD-90): most people would
# find a record of everywhere they've been creepy, so it's off for everyone
# else, upload included. Every route below carries this except /today, which
# only resolves the person's local date (Dashboard, Oura) and falls back to
# their timezone when there are no fixes.
_TRACKING = [Depends(require_feature(MIKE_ONLY))]

# A batch bigger than this is a client bug or a very long offline stretch;
# either way it's better to take it in pieces than to hold one huge
# transaction open.
MAX_BATCH = 1000


class Fix(BaseModel):
    ts_utc: datetime
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    accuracy_m: Optional[float] = None
    # slc | visit | oneshot — which acquisition path produced it, so a
    # battery or coverage question can be answered per source later.
    source: str = "oneshot"
    battery_pct: Optional[float] = None


class VisitIn(BaseModel):
    arrival_utc: datetime
    departure_utc: Optional[datetime] = None
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    accuracy_m: Optional[float] = None


class FixBatch(BaseModel):
    fixes: list[Fix] = Field(default_factory=list)
    visits: list[VisitIn] = Field(default_factory=list)


def _naive_utc(dt: datetime) -> datetime:
    """Store UTC, always, and store it naive so it compares with the rest of
    the schema. A client that sends a local time with an offset is honoured;
    one that sends a bare timestamp is taken at its word as UTC."""
    return (dt.astimezone(timezone.utc).replace(tzinfo=None)
            if dt.tzinfo else dt)


@router.post("/fixes", dependencies=_TRACKING)
def ingest(batch: FixBatch, background: BackgroundTasks, user: User = Depends(require_auth)):
    """Take a batch of fixes and visits from the phone.

    Returns what was stored versus what was already there, so the client can
    tell a successful retry from a no-op and clear its local queue either way.
    """
    if len(batch.fixes) > MAX_BATCH or len(batch.visits) > MAX_BATCH:
        raise HTTPException(status_code=413,
                            detail=f"send at most {MAX_BATCH} per batch")

    stored_fixes = stored_visits = 0
    touched_days: set[str] = set()

    # Prepare batched rows (deduplicating visits by conflict key `(user_id, arrival_utc)`
    # while keeping first coords and latest non-null departure, HUD-524).
    fix_rows: list[tuple] = []
    for f in batch.fixes:
        ts = _naive_utc(f.ts_utc)
        fix_rows.append((user.user_id, ts, f.lat, f.lon, f.accuracy_m, f.source, f.battery_pct))
        # A fix near a boundary can belong to either side depending on the
        # zone this rollup is about to decide, so refresh both.
        touched_days.add(ts.date().isoformat())
        touched_days.add((ts.date() - timedelta(days=1)).isoformat())

    visits_by_arrival: dict[datetime, tuple] = {}
    for v in batch.visits:
        arrival = _naive_utc(v.arrival_utc)
        departure = _naive_utc(v.departure_utc) if v.departure_utc else None
        prev = visits_by_arrival.get(arrival)
        if prev is None:
            visits_by_arrival[arrival] = (user.user_id, arrival, departure, v.lat, v.lon, v.accuracy_m, "visit")
        else:
            visits_by_arrival[arrival] = (
                prev[0], prev[1], departure if departure is not None else prev[2],
                prev[3], prev[4], prev[5], prev[6],
            )
        touched_days.add(arrival.date().isoformat())

    with get_db_context() as conn:
        if fix_rows:
            inserted = conn.execute_values("""
                INSERT INTO location_fixes
                    (user_id, ts_utc, lat, lon, accuracy_m, source, battery_pct)
                VALUES %s
                ON CONFLICT (user_id, ts_utc, lat, lon) DO NOTHING
                RETURNING id
            """, fix_rows, fetch=True)
            stored_fixes = len(inserted)

        if visits_by_arrival:
            inserted_visits = conn.execute_values("""
                INSERT INTO visits
                    (user_id, arrival_utc, departure_utc, lat, lon, accuracy_m, source)
                VALUES %s
                -- Keyed on the arrival alone. CLVisit reports a departure
                -- after the arrival it already sent, and the second report
                -- carries a coordinate iOS has refined since — so with lat
                -- and lon in this target the departure missed the row it
                -- belonged to and inserted a duplicate instead (m097). Two
                -- real dwells cannot begin at the same instant, so the
                -- arrival is the whole key.
                ON CONFLICT (user_id, arrival_utc) DO UPDATE SET
                    -- Only the departure. The coordinate stays as first
                    -- reported, because resolved_place was geocoded from it;
                    -- the refined fix is not lost, it is in location_fixes,
                    -- which the phone writes for both callbacks.
                    departure_utc = COALESCE(EXCLUDED.departure_utc, visits.departure_utc)
                RETURNING id
            """, list(visits_by_arrival.values()), fetch=True)
            stored_visits = len(inserted_visits)

        conn.commit()

        rolled = []
        for day in sorted(touched_days):
            try:
                # No geocoding or weather here. Both are third-party network
                # calls, and this runs inside the phone's upload request while
                # holding a pooled DB connection — one slow Nominatim response
                # would block a connection per uploading device. The nightly
                # enrichment pass names places and fetches weather.
                rolled.append(loc.rollup_day(conn, user.user_id, day,
                                             geocode=False, weather=False))
            except Exception:
                logger.exception("location: rollup failed for %s", day)

    # Name the places and fetch the weather after the response has gone back.
    # Geocoding must not sit inside the phone's upload — that was the point of
    # taking it out — but waiting for the 4am pass meant a day could have a
    # timezone and no name for most of a day, which reads to the user as
    # "location stopped working".
    for day in sorted(touched_days):
        background.add_task(_enrich_day, user.user_id, day)

    return {
        "received": {"fixes": len(batch.fixes), "visits": len(batch.visits)},
        "stored": {"fixes": stored_fixes, "visits": stored_visits},
        "duplicates": {"fixes": len(batch.fixes) - stored_fixes,
                       "visits": len(batch.visits) - stored_visits},
        "days_rolled_up": [r.get("day") for r in rolled],
    }


def _enrich_day(user_id: int, day: str) -> None:
    """Geocode and fetch weather for one day, on its own connection.

    Runs after the response, so a slow Nominatim reply costs the phone
    nothing. Failures are logged and dropped: the nightly pass will try again,
    and a missing place name is a cosmetic gap rather than a broken day.
    """
    try:
        with get_db_context() as conn:
            loc.rollup_day(conn, user_id, day, geocode=True, weather=True)
    except Exception:
        logger.exception("location: background enrichment failed for %s", day)


@router.get("/today")
def today(user: User = Depends(require_auth)):
    """What day it is where he is.

    The whole point of this subsystem, in one endpoint. The frontend used to
    answer this with `new Date().toISOString().split('T')[0]` — the UTC date —
    and then send it explicitly on every request, which meant a backend that
    resolved day boundaries perfectly was never asked. At 7pm in New York that
    UTC date is already tomorrow.
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with get_db_context() as conn:
        tz_name = loc.tz_at(conn, user.user_id, now)
        from zoneinfo import ZoneInfo
        local = now.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz_name))
        return {
            "date": local.date().isoformat(),
            "tz": tz_name,
            "local_time": local.strftime("%H:%M"),
            "utc_date": now.date().isoformat(),
        }


@router.get("/day/{day}", dependencies=_TRACKING)
def get_day(day: str, user: User = Depends(require_auth)):
    """The rollup for one day: timezone, place, visits, distance, weather."""
    with get_db_context() as conn:
        row = conn.execute("""
            SELECT day::text, primary_tz, primary_place, primary_lat, primary_lon,
                   places_visited, distance_km, weather_summary, tz_source, fix_count
            FROM location_days WHERE user_id = %s AND day = %s::date
        """, (user.user_id, day)).fetchone()

        if not row:
            # Never 404 on a day that simply had no movement — the answer to
            # "what timezone was I in" still exists, and callers computing a
            # day boundary need it.
            return {
                "day": day, "primary_tz": loc.tz_for(conn, user.user_id, day),
                "tz_source": "carried", "primary_place": None,
                "places_visited": [], "distance_km": None,
                "weather_summary": None, "fix_count": 0, "visits": [],
            }

        # The day's own window, not a three-day date span, and open visits
        # closed by the arrival that followed them (see visits_window_sql).
        start_utc, end_utc = loc.day_bounds_utc(conn, user.user_id, day)
        visits = conn.execute(loc.visits_window_sql("%s"),
                              loc.visits_window_params(user.user_id, start_utc, end_utc)).fetchall()
        out = []
        for v in visits:
            v = dict(v)
            out.append({
                "arrival_utc": str(v["arrival_utc"]),
                "departure_utc": (str(v["effective_departure_utc"]) if v["effective_departure_utc"] else None),
                "departure_inferred": bool(v["departure_inferred"]),
                "lat": v["lat"], "lon": v["lon"],
                "resolved_place": v["resolved_place"], "source": v["source"],
            })
        return {**dict(row), "visits": out}


@router.get("/fixes", dependencies=_TRACKING)
def list_fixes(
    start: str = Query(..., description="ISO date or datetime, inclusive"),
    end: str = Query(..., description="ISO date or datetime, exclusive"),
    limit: int = Query(5000, ge=1, le=50000),
    user: User = Depends(require_auth),
):
    """Raw fixes for a window. The record, unaggregated."""
    with get_db_context() as conn:
        rows = conn.execute("""
            SELECT ts_utc::text, lat, lon, accuracy_m, source, battery_pct
            FROM location_fixes
            WHERE user_id = %s AND ts_utc >= %s::timestamp AND ts_utc < %s::timestamp
            ORDER BY ts_utc LIMIT %s
        """, (user.user_id, start, end, limit)).fetchall()
        return {"start": start, "end": end, "count": len(rows),
                "fixes": [dict(r) for r in rows]}


@router.get("/map", dependencies=_TRACKING)
def map_points(
    start: str = Query(None, description="ISO date, inclusive. Omit for everything."),
    end: str = Query(None, description="ISO date, exclusive. Omit for everything."),
    fix_limit: int = Query(20000, ge=1, le=100000),
    user: User = Depends(require_auth),
):
    """Everything recorded, in one call, for plotting.

    Two layers rather than one, because they are two different records. A
    visit is a dwell — somewhere stood still long enough for the phone to
    call it a place, with an arrival, a departure and usually a name. A fix
    is a single ping, which is where the phone was at one instant and says
    nothing about whether it mattered. Drawing only visits loses the
    travelling; drawing only fixes loses the names.

    Keep individual map points even when several visits share a town label.
    """
    with get_db_context() as conn:
        where = ["user_id = %s"]
        params: list = [user.user_id]
        if start:
            where.append("arrival_utc >= %s::timestamp")
            params.append(start)
        if end:
            where.append("arrival_utc < %s::timestamp")
            params.append(end)
        rows = conn.execute(f"""
            SELECT arrival_utc::text, departure_utc::text, lat, lon,
                   resolved_place, source
            FROM visits WHERE {' AND '.join(where)}
            ORDER BY arrival_utc
        """, tuple(params)).fetchall()
        # Names the reader gave these coordinates, matched by proximity. A
        # person has tens of these, so it is one query and a comparison per
        # visit rather than a join — see services/places.py for why there is
        # no stored link.
        named = place_service.list_places(conn, user.user_id)
        visits = []
        for v in rows:
            place = place_service.match(v["lat"], v["lon"], named)
            visits.append({
                "place": v["resolved_place"],
                # The reader's name for it, which beats whatever geocoding
                # made of the village. Null when they have not named it.
                "named_place": place["name"] if place else None,
                "lat": v["lat"], "lon": v["lon"],
                "arrival_utc": v["arrival_utc"],
                "departure_utc": v["departure_utc"],
                "source": v["source"],
            })

        fwhere = ["user_id = %s", "lat IS NOT NULL", "lon IS NOT NULL"]
        fparams: list = [user.user_id]
        if start:
            fwhere.append("ts_utc >= %s::timestamp")
            fparams.append(start)
        if end:
            fwhere.append("ts_utc < %s::timestamp")
            fparams.append(end)
        fparams.append(fix_limit)
        fixes = [dict(f) for f in conn.execute(f"""
            SELECT ts_utc::text, lat, lon, accuracy_m, source
            FROM location_fixes WHERE {' AND '.join(fwhere)}
            ORDER BY ts_utc LIMIT %s
        """, tuple(fparams)).fetchall()]

    # The extent of what came back, so the map can frame itself without the
    # client walking the list a second time.
    lats = [v["lat"] for v in visits if v.get("lat") is not None]
    lats += [f["lat"] for f in fixes if f.get("lat") is not None]
    lons = [v["lon"] for v in visits if v.get("lon") is not None]
    lons += [f["lon"] for f in fixes if f.get("lon") is not None]
    bounds = (
        {"min_lat": min(lats), "max_lat": max(lats),
         "min_lon": min(lons), "max_lon": max(lons)}
        if lats and lons else None
    )

    with get_db_context() as conn:
        saved = [dict(r) for r in conn.execute("""
            SELECT id, list_name, title, address, note, url, lat, lon
            FROM saved_places
            WHERE user_id = %s AND lat IS NOT NULL AND lon IS NOT NULL
            ORDER BY list_name, title
        """, (user.user_id,)).fetchall()]

    return {
        "visits": visits,
        "fixes": fixes,
        "saved": saved,
        "bounds": bounds,
        "counts": {"visits": len(visits), "fixes": len(fixes),
                   "saved": len(saved)},
        "truncated": len(fixes) >= fix_limit,
    }


@router.post("/saved-places/import", dependencies=_TRACKING)
async def import_saved_places(
    files: list[UploadFile] = File(...),
    user: User = Depends(require_auth),
):
    """Take a Google Takeout export of saved places.

    Google publishes no API for a person's saved lists — the Places API
    answers about places in general, not about which ones you starred — so
    this is the only route in. Accepts both shapes Takeout produces:
    `Saved Places.json` from "Maps (your places)", which carries coordinates,
    and the per-list CSVs from "Saved", which do not.

    Send several at once; the CSVs are one file per list and the list's name
    is the file's name.
    """
    results = []
    total = {"added": 0, "updated": 0}
    with get_db_context() as conn:
        for f in files:
            raw = await f.read()
            try:
                places = sp.parse_upload(f.filename or "", raw)
            except ValueError as e:
                results.append({"file": f.filename, "error": str(e)})
                continue
            counts = sp.store(conn, user.user_id, places)
            total["added"] += counts["added"]
            total["updated"] += counts["updated"]
            results.append({"file": f.filename, "places": len(places), **counts})

        pending = conn.execute(
            "SELECT COUNT(*) AS n FROM saved_places "
            "WHERE user_id = %s AND lat IS NULL", (user.user_id,)
        ).fetchone()["n"]

    return {**total, "files": results, "awaiting_geocode": pending}


@router.post("/saved-places/geocode", dependencies=_TRACKING)
def geocode_saved_places(
    limit: int = Query(50, ge=1, le=500),
    user: User = Depends(require_auth),
):
    """Put coordinates on the places that arrived without them.

    The per-list CSVs carry an address and no coordinate, so they cannot be
    drawn until something looks them up. Nominatim asks for one call a second
    and the shared client enforces it, so this runs in bounded batches rather
    than trying to do a whole export in one request and timing out halfway
    through with no record of where it got to.
    """
    done = failed = 0
    with get_db_context() as conn:
        rows = conn.execute("""
            SELECT id, title, address FROM saved_places
            WHERE user_id = %s AND lat IS NULL
            ORDER BY id LIMIT %s
        """, (user.user_id, limit)).fetchall()

        for r in rows:
            # The address if there is one; the name is a poor query on its own
            # ("Home") but it is better than skipping the row entirely.
            query = r["address"] or r["title"]
            hit = loc.forward_geocode(query, user_id=user.user_id)
            if not hit:
                # Stamp the attempt so a place that cannot be found does not
                # come back to the front of the queue on every run.
                conn.execute(
                    "UPDATE saved_places SET geocoded_at = CURRENT_TIMESTAMP "
                    "WHERE id = %s AND user_id = %s", (r["id"], user.user_id))
                failed += 1
                continue
            conn.execute("""
                UPDATE saved_places
                   SET lat = %s, lon = %s, geocoded_at = CURRENT_TIMESTAMP
                 WHERE id = %s AND user_id = %s
            """, (hit[0], hit[1], r["id"], user.user_id))
            done += 1
        conn.commit()

        remaining = conn.execute(
            "SELECT COUNT(*) AS n FROM saved_places "
            "WHERE user_id = %s AND lat IS NULL", (user.user_id,)
        ).fetchone()["n"]

    return {"geocoded": done, "not_found": failed, "remaining": remaining}


@router.post("/rollup", dependencies=_TRACKING)
def rebuild(
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
    enrich: bool = Query(False, description="also geocode and fetch weather (slow)"),
    user: User = Depends(require_auth),
):
    """Rebuild rollups for a date range. Idempotent, and safe to re-run after
    a geocoder or day-tz rule change — the raw fixes are the record, so the
    derived rows can always be thrown away and rebuilt."""
    today = datetime.now(timezone.utc).date()
    d0 = date.fromisoformat(start) if start else today - timedelta(days=7)
    d1 = date.fromisoformat(end) if end else today
    if d1 < d0:
        raise HTTPException(status_code=400, detail="end is before start")

    out = []
    with get_db_context() as conn:
        d = d0
        while d <= d1:
            try:
                out.append(loc.rollup_day(conn, user.user_id, d.isoformat(),
                                          geocode=enrich, weather=enrich))
            except Exception:
                logger.exception("location: rollup failed for %s", d)
            d += timedelta(days=1)
    return {"rebuilt": len(out), "days": out}


# ─── Named places ─────────────────────────────────────────────────────────
#
# A place's name IS a wiki page title — see migrations/m114_location_places.py.
# Naming one ensures the page exists; everything the wiki already does then
# applies to it for free, which is why there is no note field in any of this.


class PlaceBody(BaseModel):
    name: str
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)
    radius_m: int = Field(place_service.DEFAULT_RADIUS_M,
                          ge=place_service.MIN_RADIUS_M,
                          le=place_service.MAX_RADIUS_M)


@router.get("/places", dependencies=_TRACKING)
def list_named_places(user: User = Depends(require_auth)) -> dict:
    with get_db_context() as conn:
        return {"places": place_service.list_places(conn, user.user_id)}


@router.post("/places", status_code=201, dependencies=_TRACKING)
def name_place(body: PlaceBody, user: User = Depends(require_auth)) -> dict:
    """Name a coordinate, and make sure it has a wiki page to write on.

    Upserts on the name rather than the coordinate. Naming a second visit with
    a name already in use moves that place to the new coordinate, which is the
    useful reading — a pub does not move, but the coordinate the phone settled
    on for it does, and the reader is saying "this one, actually".
    """
    name = place_service.clean_name(body.name)
    if not name:
        raise HTTPException(400, "A name is required, under 200 characters, "
                                 "without [ ] or | — those delimit wikilinks, "
                                 "and a page that cannot be linked to is not "
                                 "much of a page.")

    with get_db_context() as conn:
        row = conn.execute("""
            INSERT INTO location_places (user_id, name, lat, lon, radius_m)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (user_id, lower(name)) DO UPDATE SET
                lat = EXCLUDED.lat, lon = EXCLUDED.lon,
                radius_m = EXCLUDED.radius_m,
                updated_at = CURRENT_TIMESTAMP
            RETURNING id, name, lat, lon, radius_m
        """, (user.user_id, name, body.lat, body.lon, body.radius_m)).fetchone()
        page_id = place_service.ensure_wiki_page(conn, user.user_id, name)
        conn.commit()
    return {"place": dict(row), "wiki_page_id": page_id, "wiki_title": name}


@router.delete("/places/{place_id}", dependencies=_TRACKING)
def unname_place(place_id: int, user: User = Depends(require_auth)) -> dict:
    """Forget the name. The wiki page is deliberately left alone.

    Deleting it would throw away whatever was written there, and silently: the
    gesture is "this pin was wrong", not "destroy what I wrote". An orphaned
    page is visible in the wiki and easy to delete on purpose; prose deleted as
    a side effect of unpinning a map marker is not recoverable.
    """
    with get_db_context() as conn:
        row = conn.execute(
            "DELETE FROM location_places WHERE id = %s AND user_id = %s RETURNING name",
            (place_id, user.user_id)).fetchone()
        if not row:
            raise HTTPException(404, "No such place")
        conn.commit()
    return {"ok": True, "name": row["name"], "wiki_page_kept": True}


@router.get("/places/by-title", dependencies=_TRACKING)
def place_by_title(title: str = Query(..., min_length=1),
                   user: User = Depends(require_auth)) -> dict:
    """A named place and its visits, for the wiki page that IS that place.

    Returns `place: null` rather than 404 for an ordinary page, because the
    wiki asks this of every non-daily title it renders and a 404 per page view
    is noise in the log rather than information.
    """
    with get_db_context() as conn:
        row = conn.execute(
            "SELECT id, name, lat, lon, radius_m FROM location_places "
            "WHERE user_id = %s AND lower(name) = lower(%s)",
            (user.user_id, title)).fetchone()
        if not row:
            return {"place": None, "visits": []}
        place = dict(row)
        return {"place": place,
                "visits": place_service.visits_at(conn, user.user_id, place)}
