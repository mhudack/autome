"""Named places: matching them to visits, and keeping their wiki pages.

Read migrations/m114_location_places.py first — it explains why a place's name
IS a wiki page title, and why there is no separate note field anywhere here.

Matching is by proximity rather than by a stored foreign key. Visits arrive
from the phone continuously and naming happens afterwards, so a link column
would need backfilling on every insert and rewriting whenever a radius moved.
A person has tens of named places, not thousands, so the comparison is cheap
enough to do on read and always current.
"""

from __future__ import annotations

import logging
import math
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

DEFAULT_RADIUS_M = 120
MIN_RADIUS_M = 10
MAX_RADIUS_M = 5000

_EARTH_RADIUS_M = 6_371_000.0


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Metres between two coordinates, by the haversine formula.

    Haversine rather than the equirectangular shortcut: the shortcut's error
    grows with latitude, and these coordinates run from Norfolk to New England
    — the same 120 m radius would mean different things in different places,
    which is exactly the kind of quiet inconsistency that is impossible to
    notice from a map.
    """
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def match(lat: float, lon: float, places: Iterable[dict]) -> Optional[dict]:
    """The named place a coordinate falls in, or None.

    The NEAREST match wins, not the first. Radii overlap — a pub inside a
    village you have also named — and picking the first match would make the
    answer depend on the order the rows came back in, which is to say on
    nothing.
    """
    best, best_d = None, None
    for p in places:
        try:
            d = distance_m(lat, lon, float(p["lat"]), float(p["lon"]))
        except (TypeError, ValueError, KeyError):
            continue
        radius = p.get("radius_m") or DEFAULT_RADIUS_M
        if d <= radius and (best_d is None or d < best_d):
            best, best_d = p, d
    return best


def clean_name(raw: Optional[str]) -> Optional[str]:
    """A place name that can also be a wiki title.

    Wikilinks are delimited by brackets, so a name containing them would
    produce a title that cannot be linked to — `[[The [Old] Bell]]` closes at
    the wrong bracket. Rejected rather than silently stripped: a name that
    comes back different from what was typed is worse than one that is
    refused.
    """
    if not isinstance(raw, str):
        return None
    name = " ".join(raw.split())
    if not name or len(name) > 200:
        return None
    if any(ch in name for ch in "[]|"):
        return None
    return name


def ensure_wiki_page(conn, user_id: str, title: str) -> int:
    """The wiki page for a place, created empty if it does not exist yet.

    Empty on purpose. The page is somewhere to write, not something written —
    seeding it with a heading and a coordinate would mean every named place
    starts with boilerplate nobody asked for, and the visits are rendered from
    the database anyway.

    Not `is_daily`: the daily-note machinery treats those titles as dates.
    """
    row = conn.execute(
        "SELECT id FROM wiki_pages WHERE user_id = %s AND lower(title) = lower(%s)",
        (user_id, title),
    ).fetchone()
    if row:
        return row["id"]
    page_id = conn.execute(
        "INSERT INTO wiki_pages (user_id, title, content, mode, is_daily) "
        "VALUES (%s, %s, '', 'outline', FALSE) RETURNING id",
        (user_id, title),
    ).fetchone()["id"]
    from . import wiki_cache
    wiki_cache.invalidate_user_wiki_cache(user_id)
    return page_id


def list_places(conn, user_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, name, lat, lon, radius_m, created_at "
        "FROM location_places WHERE user_id = %s ORDER BY lower(name)",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def visits_at(conn, user_id: str, place: dict, limit: int = 200) -> list[dict]:
    """Every visit inside a place's radius, newest first.

    Bounded by a crude latitude/longitude box first so the database does the
    discarding, then filtered exactly in Python. One degree of latitude is
    about 111 km everywhere; longitude shrinks with the cosine of latitude,
    and the box is deliberately generous rather than clever — it only has to
    be a superset.
    """
    radius = place.get("radius_m") or DEFAULT_RADIUS_M
    lat, lon = float(place["lat"]), float(place["lon"])
    dlat = radius / 111_000.0
    coslat = max(math.cos(math.radians(lat)), 0.01)
    dlon = radius / (111_000.0 * coslat)

    rows = conn.execute("""
        SELECT id, arrival_utc::text, departure_utc::text, lat, lon,
               resolved_place, source
        FROM visits
        WHERE user_id = %s
          AND lat BETWEEN %s AND %s
          AND lon BETWEEN %s AND %s
        ORDER BY arrival_utc DESC
        LIMIT %s
    """, (user_id, lat - dlat, lat + dlat, lon - dlon, lon + dlon, limit * 4)
    ).fetchall()

    out = []
    for r in rows:
        if distance_m(lat, lon, float(r["lat"]), float(r["lon"])) <= radius:
            out.append(dict(r))
        if len(out) >= limit:
            break
    return out
