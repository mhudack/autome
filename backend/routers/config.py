"""Frontend configuration endpoints — surfaces secrets the frontend needs at runtime."""

import os

from fastapi import APIRouter, Depends, HTTPException

from ..auth.dependencies import require_auth, User

router = APIRouter(prefix="/api/config", tags=["config"])


@router.get("/maps-key")
async def get_maps_key(_user: User = Depends(require_auth)) -> dict:
    """Return the Google Maps JS API key for authenticated users.

    The key is fetched at render time rather than baked into the bundle so
    rotation is just `fly secrets set GOOGLE_MAPS_API_KEY=...` with no
    rebuild. Restrict the key to your deployment origin referrers in
    Google Cloud Console for defense-in-depth.
    """
    key = os.environ.get("GOOGLE_MAPS_API_KEY", "")
    if not key:
        raise HTTPException(503, "GOOGLE_MAPS_API_KEY is not configured")
    return {"key": key}


@router.get("/basemaps-key")
async def get_basemaps_key(_user: User = Depends(require_auth)) -> dict:
    """Return the CARTO Basemaps key for the Leaflet maps.

    CARTO started requiring a key on 2026-09-23: a keyless tile still comes
    back 200, but with "API KEY REQUIRED" stamped across it and no map under
    it. Same arrangement as the Google key above — a Fly secret read at
    request time, so rotation is `fly secrets set CARTO_BASEMAPS_KEY=...`.

    Unlike `/maps-key` this never 503s. A map without a key is a worse map,
    not a broken page, so the frontend gets `null` and draws the tiles
    unkeyed rather than nothing at all.
    """
    return {"key": os.environ.get("CARTO_BASEMAPS_KEY") or None}
