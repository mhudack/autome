"""Artwork for the unlinked new-tab page, /newtab (HUD-416).

The page can't call the museums itself (the site CSP is connect-src
'self'), so it asks here. Signed-in only: no user input reaches the museums,
but there's no reason to serve anyone else.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..auth.dependencies import require_auth, User
from ..services import art

router = APIRouter(prefix="/api/art", tags=["art"])


@router.get("/random")
def random_art(user: User = Depends(require_auth)):
    piece = art.random_artwork()
    if piece is None:
        raise HTTPException(status_code=503, detail="No artwork available right now")
    return piece
