"""
Addresses — where the user lives, as data rather than as constants.

Resolve addresses dynamically so edits also update the weather fallback.

The primary address is the fallback location for a daily note with no explicit
override. Coordinates are resolved once on write via postcodes.io (open UK
postcode data) and stored, so weather sync never depends on a geocoder being
reachable at read time.
"""

from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..database import get_db_context
from ..auth.dependencies import require_auth, User

router = APIRouter(prefix="/api/addresses", tags=["addresses"])


class AddressInput(BaseModel):
    label: str
    address: Optional[str] = None
    postcode: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    # A property of the address itself, not a day boundary: these are all UK
    # houses. Kept as the form default rather than resolved from location,
    # which would stamp an address entered from a hotel abroad with the
    # hotel's zone.
    timezone: str = "Europe/London"
    is_primary: bool = False
    aliases: Optional[str] = None


def _geocode(postcode: str, user_id: Optional[int] = None) -> Optional[tuple[float, float]]:
    """Postcode → coordinates, best effort. Returns None rather than raising:
    an address the geocoder doesn't know is still worth storing, it just won't
    drive weather until coordinates are filled in."""
    if not postcode or not postcode.strip():
        return None
    try:
        with httpx.Client(timeout=10.0) as client:
            r = client.get(f"https://api.postcodes.io/postcodes/{postcode.strip().replace(' ', '')}")
            from ..services import usage
            usage.record_external("postcodes_io", "postcode", user_id)
            if r.status_code != 200:
                return None
            result = (r.json() or {}).get("result") or {}
            lat, lon = result.get("latitude"), result.get("longitude")
            return (lat, lon) if lat is not None and lon is not None else None
    except Exception:
        return None


def _clear_other_primaries(conn, user_id: str, keep_id: Optional[int]) -> None:
    """Exactly one primary per user. The schema has a partial unique index, so
    the old primary has to be cleared before the new one lands."""
    if keep_id is None:
        conn.execute("UPDATE user_addresses SET is_primary = FALSE WHERE user_id = %s", (user_id,))
    else:
        conn.execute(
            "UPDATE user_addresses SET is_primary = FALSE WHERE user_id = %s AND id != %s",
            (user_id, keep_id),
        )


@router.get("")
def list_addresses(user: User = Depends(require_auth)):
    with get_db_context() as conn:
        rows = conn.execute("""
            SELECT id, label, address, postcode, latitude, longitude, timezone,
                   is_primary, aliases
            FROM user_addresses WHERE user_id = %s
            ORDER BY is_primary DESC, id
        """, (user.user_id,)).fetchall()
    return {"data": [dict(r) for r in rows]}


@router.post("")
def create_address(payload: AddressInput, user: User = Depends(require_auth)):
    lat, lon = payload.latitude, payload.longitude
    if (lat is None or lon is None) and payload.postcode:
        geo = _geocode(payload.postcode, user.user_id)
        if geo:
            lat, lon = geo

    with get_db_context() as conn:
        if payload.is_primary:
            _clear_other_primaries(conn, user.user_id, None)
        row = conn.execute("""
            INSERT INTO user_addresses
                (user_id, label, address, postcode, latitude, longitude,
                 timezone, is_primary, aliases)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
        """, (user.user_id, payload.label, payload.address, payload.postcode,
              lat, lon, payload.timezone, payload.is_primary, payload.aliases)).fetchone()
        conn.commit()
    return {"id": row["id"], "latitude": lat, "longitude": lon}


@router.put("/{address_id}")
def update_address(address_id: int, payload: AddressInput, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        owned = conn.execute(
            "SELECT postcode, latitude, longitude FROM user_addresses WHERE id = %s AND user_id = %s",
            (address_id, user.user_id),
        ).fetchone()
        if not owned:
            raise HTTPException(status_code=404, detail="Address not found")

        lat, lon = payload.latitude, payload.longitude
        # Re-geocode when the postcode changed and no explicit coordinates were
        # supplied — otherwise a move would keep the old location's weather,
        # which is the exact failure this table exists to prevent.
        if (lat is None or lon is None):
            if payload.postcode and payload.postcode != owned["postcode"]:
                geo = _geocode(payload.postcode, user.user_id)
                lat, lon = geo if geo else (None, None)
            else:
                lat, lon = owned["latitude"], owned["longitude"]

        if payload.is_primary:
            _clear_other_primaries(conn, user.user_id, address_id)
        conn.execute("""
            UPDATE user_addresses
            SET label = %s, address = %s, postcode = %s, latitude = %s,
                longitude = %s, timezone = %s, is_primary = %s, aliases = %s
            WHERE id = %s AND user_id = %s
        """, (payload.label, payload.address, payload.postcode, lat, lon,
              payload.timezone, payload.is_primary, payload.aliases,
              address_id, user.user_id))
        conn.commit()
    return {"ok": True, "latitude": lat, "longitude": lon}


@router.delete("/{address_id}")
def delete_address(address_id: int, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        conn.execute(
            "DELETE FROM user_addresses WHERE id = %s AND user_id = %s",
            (address_id, user.user_id),
        )
        conn.commit()
    return {"ok": True}
