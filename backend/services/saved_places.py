"""Reading Google Maps saved places out of a Takeout export.

There is no API for this. The Places API answers questions about places in
general; which ones *you* starred is not something Google exposes. Takeout is
the only route, and it hands back two different things depending on which box
was ticked:

  Maps (your places) -> "Saved Places.json"  GeoJSON. Carries coordinates.
  Saved              -> one CSV per list     Starred, Want to go, and each
                                             custom list. Name, address, URL,
                                             and no coordinates at all.

Both are accepted. The CSV route needs geocoding afterwards, which is why
`lat`/`lon` are nullable in the table — a place with no coordinate yet is
still a saved place, it just cannot be drawn.
"""

from __future__ import annotations

import csv
import io
import json
import re
from typing import Iterable, Optional

# A Google Maps URL sometimes carries the coordinate in the path, as
# `/@51.5074,-0.1278,17z` or `!3d51.5074!4d-0.1278`. When it does, that beats
# geocoding an address string: it is the pin Google actually had.
_AT_COORD = re.compile(r"/@(-?\d+\.\d+),(-?\d+\.\d+)")
_BANG_COORD = re.compile(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)")


def coords_from_url(url: Optional[str]) -> Optional[tuple[float, float]]:
    """A coordinate out of a Google Maps link, if it is in there."""
    if not url:
        return None
    for pattern in (_BANG_COORD, _AT_COORD):
        m = pattern.search(url)
        if m:
            try:
                lat, lon = float(m.group(1)), float(m.group(2))
            except ValueError:
                continue
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return lat, lon
    return None


def _clean(value) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def parse_saved_places_json(raw: bytes) -> list[dict]:
    """The GeoJSON from "Maps (your places)".

    Features look like:
        {"geometry": {"coordinates": [lon, lat]},
         "properties": {"location": {"name": …, "address": …}, "date": …}}

    GeoJSON is [longitude, latitude], which is the reverse of how every other
    thing here writes a coordinate, and getting it backwards puts London in
    the Atlantic rather than failing.
    """
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"not readable JSON: {exc}") from exc

    features = doc.get("features") if isinstance(doc, dict) else None
    if not isinstance(features, list):
        raise ValueError("no GeoJSON 'features' — is this Saved Places.json?")

    out = []
    for feat in features:
        if not isinstance(feat, dict):
            continue
        props = feat.get("properties") or {}
        loc = props.get("location") or {}
        geom = feat.get("geometry") or {}
        coords = geom.get("coordinates") or []

        lat = lon = None
        if isinstance(coords, list) and len(coords) >= 2:
            try:
                lon, lat = float(coords[0]), float(coords[1])
            except (TypeError, ValueError):
                lat = lon = None

        title = _clean(loc.get("name")) or _clean(props.get("title"))
        address = _clean(loc.get("address"))
        url = _clean(props.get("google_maps_url")) or _clean(loc.get("url"))

        if not title:
            # A pin with no name is still a place; call it by its address, and
            # by its coordinate if it has neither.
            title = address or (f"{lat:.5f}, {lon:.5f}" if lat is not None else None)
        if not title:
            continue

        if lat is None:
            from_url = coords_from_url(url)
            if from_url:
                lat, lon = from_url

        out.append({
            "list_name": "Saved",
            "title": title,
            "address": address,
            "note": _clean(props.get("comment")),
            "url": url,
            "lat": lat,
            "lon": lon,
        })
    return out


def parse_list_csv(raw: bytes, list_name: str) -> list[dict]:
    """One of the per-list CSVs from "Saved".

    Columns are Title, Note, URL, Comment — no coordinates. Some rows carry
    one inside the URL, and those are free; the rest need geocoding.
    """
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")

    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        return []

    # Match columns case-insensitively: the export's capitalisation has moved
    # around over the years and a header check that fails silently returns an
    # empty import that looks like an empty list.
    def pick(row: dict, *names: str) -> Optional[str]:
        lowered = {(k or "").strip().lower(): v for k, v in row.items()}
        for n in names:
            if n in lowered:
                cleaned = _clean(lowered[n])
                if cleaned:
                    return cleaned
        return None

    out = []
    for row in rows:
        title = pick(row, "title", "name")
        url = pick(row, "url", "link")
        if not title:
            continue
        coord = coords_from_url(url)
        out.append({
            "list_name": list_name,
            "title": title,
            "address": pick(row, "address", "formatted address"),
            "note": pick(row, "note", "comment", "description"),
            "url": url,
            "lat": coord[0] if coord else None,
            "lon": coord[1] if coord else None,
        })
    return out


def parse_upload(filename: str, raw: bytes) -> list[dict]:
    """Whichever of the two shapes this file is."""
    name = (filename or "").rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0]
    lower = name.lower()

    if lower.endswith(".json"):
        return parse_saved_places_json(raw)
    if lower.endswith(".csv"):
        # The file name IS the list name in a Takeout export: "Want to go.csv".
        return parse_list_csv(raw, stem.strip() or "Saved")
    raise ValueError(f"{name}: expected a .json or .csv from Google Takeout")


def store(conn, user_id: int, places: Iterable[dict]) -> dict:
    """Upsert on identity. Re-importing a fresh Takeout is the normal case."""
    added = updated = 0
    for p in places:
        row = conn.execute("""
            INSERT INTO saved_places
                (user_id, list_name, title, address, note, url, lat, lon)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (user_id, list_name, title, COALESCE(address, ''))
            DO UPDATE SET
                note = COALESCE(EXCLUDED.note, saved_places.note),
                url = COALESCE(EXCLUDED.url, saved_places.url),
                -- Never overwrite a known coordinate with nothing: a CSV
                -- re-import would blank a pin the JSON had placed.
                lat = COALESCE(EXCLUDED.lat, saved_places.lat),
                lon = COALESCE(EXCLUDED.lon, saved_places.lon),
                updated_at = CURRENT_TIMESTAMP
            RETURNING (xmax = 0) AS inserted
        """, (user_id, p["list_name"], p["title"], p.get("address"),
              p.get("note"), p.get("url"), p.get("lat"), p.get("lon"))).fetchone()
        if row and row["inserted"]:
            added += 1
        else:
            updated += 1
    conn.commit()
    return {"added": added, "updated": updated}
