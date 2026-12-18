"""Shareable biological-age card (HUD-41).

A person creates a card deliberately. It snapshots PhenoAge against actual
age (never a lab value) and may carry one of their own unused invite codes.
The link is /s/<token>; the token is the only credential, random and
unguessable, and the person can revoke it.

Authenticated (the person's own cards):
  POST   /api/share/bio-age          body {include_invite: bool}
         -> 200 {token, url, image_url, has_invite, created_at}
         409 {detail} when 5 live cards exist; 409 when no PhenoAge result yet.
  GET    /api/share/bio-age          -> {cards: [{token, url, image_url,
         has_invite, created_at, latest: {phenoage, chronological_age}|null}]}
  DELETE /api/share/bio-age/{token}  owner only -> {revoked: token}; 404 else.

Public (no session):
  GET /api/share/bio-age/{token}  JSON for the SPA page at /s/<token>:
      {
        "points": [{"date": "YYYY-MM-DD", "phenoage": 41.2,
                    "chronological_age": 45.0}, ...],      # oldest first, <= 24
        "latest": {"phenoage": 41.2, "chronological_age": 45.0} | null,
        "headline": "Biological age 41.2 · Age 45" | null,
        "invite_code": "ABCD2345" | null,    # only if still unused and unexpired now
        "invite_url": "https://example.com/?invite=ABCD2345" | null,
        "inviter_first_name": "Alex" | null,
        "created_at": "<iso>"
      }
      404 for an unknown, malformed or revoked token. The page's call to
      action links to /?invite=<invite_code> when invite_code is non-null.
  GET /s/{token}            the SPA index.html with OpenGraph/Twitter tags.
                            Unknown/revoked: plain index.html, status 404.
  GET /s/{token}/image.png  1200x630 PNG. Cache-Control: public, max-age=60.
  The page and the JSON send X-Robots-Tag: noindex, nofollow and
  Referrer-Policy: no-referrer; the image sends X-Robots-Tag: noindex.
"""

from __future__ import annotations

import json
import os
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel

from ..auth.dependencies import User, require_auth
from ..database import get_db_context
from ..services import db_context
from ..services import bio_age_card as card
from ..services import invites as inv

router = APIRouter(tags=["share"])

NO_STORE = {"Cache-Control": "no-cache, no-store, must-revalidate", "Pragma": "no-cache", "Expires": "0"}
PRIVATE_PAGE = {**NO_STORE, "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer"}
_FALLBACK_INDEX = "<!doctype html><html><head><meta charset=\"utf-8\"></head><body></body></html>"


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def _urls(token: str) -> dict:
    return {"url": f"{card.SITE}/s/{token}", "image_url": f"{card.SITE}/s/{token}/image.png"}


def _latest(points: list[dict]):
    return ({"phenoage": points[-1]["phenoage"], "chronological_age": points[-1]["chronological_age"]}
            if points else None)


def _points_of(row) -> list[dict]:
    p = row["points"]
    if isinstance(p, (str, bytes)):
        try:
            p = json.loads(p)
        except ValueError:
            p = []
    return card.clean_points(p)


# ─── The person's own cards ───────────────────────────────────────────


class CreateBody(BaseModel):
    include_invite: bool = False


@router.post("/api/share/bio-age")
def create_card(body: CreateBody, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        live = conn.execute(
            "SELECT count(*) AS n FROM bio_age_cards WHERE user_id = %s AND revoked_at IS NULL",
            (user.user_id,)).fetchone()
        if int(live["n"]) >= card.MAX_LIVE_CARDS:
            raise HTTPException(409, f"You have {card.MAX_LIVE_CARDS} live cards. Revoke one to make another.")
        # A CRP spike (flagged) reads as aging; its median-CRP PhenoAge is stored
        # only for those results, and is the one a card shows.
        points = card.snapshot_points(conn.execute(
            "SELECT as_of_date, COALESCE(phenoage_median_crp, phenoage) AS phenoage, chronological_age "
            "FROM phenoage_results WHERE user_id = %s ORDER BY as_of_date",
            (user.user_id,)).fetchall())
        if not points:
            raise HTTPException(409, "No biological age result yet.")
        code = None
        if body.include_invite:
            row = conn.execute(
                "SELECT code FROM invite_codes WHERE inviter_user_id = %s AND revoked_at IS NULL "
                "AND redeemed_at IS NULL AND expires_at > now() ORDER BY created_at, code LIMIT 1",
                (user.user_id,)).fetchone()
            code = row["code"] if row else None
        token = card.new_token()
        made = conn.execute(
            "INSERT INTO bio_age_cards (token, user_id, invite_code, points) "
            "VALUES (%s, %s, %s, %s::jsonb) RETURNING created_at",
            (token, user.user_id, code, json.dumps(points))).fetchone()
        conn.commit()
    return {"token": token, **_urls(token), "has_invite": code is not None,
            "created_at": _iso(made["created_at"]) if made else None}


@router.get("/api/share/bio-age")
def my_cards(user: User = Depends(require_auth)):
    with get_db_context() as conn:
        rows = conn.execute(
            "SELECT token, invite_code, points, created_at FROM bio_age_cards "
            "WHERE user_id = %s AND revoked_at IS NULL ORDER BY created_at DESC",
            (user.user_id,)).fetchall()
    return {"cards": [{"token": r["token"], **_urls(r["token"]),
                       "has_invite": bool(r["invite_code"]), "created_at": _iso(r["created_at"]),
                       "latest": _latest(_points_of(r))} for r in rows]}


@router.delete("/api/share/bio-age/{token}")
def revoke_card(token: str, user: User = Depends(require_auth)):
    row = None
    if card.valid_token(token):
        with get_db_context() as conn:
            row = conn.execute(
                "UPDATE bio_age_cards SET revoked_at = now() WHERE token = %s AND user_id = %s "
                "AND revoked_at IS NULL RETURNING token", (token, user.user_id)).fetchone()
            conn.commit()
    if not row:
        raise HTTPException(404, "Not found")
    _png_cache.pop(token, None)
    return {"revoked": token}


# ─── Public, by token ─────────────────────────────────────────────────


def _live_card(token: str):
    """The card row for a well-formed, unrevoked token, else None. The token
    is checked against a strict pattern before it touches the database."""
    if not card.valid_token(token):
        return None
    with db_context.auth_bound(key=("bio_age_cards", token), source="presented"), get_db_context() as conn:
        return conn.execute(
            "SELECT c.token, c.invite_code, c.points, c.created_at, u.name, "
            "i.created_at AS i_created, i.expires_at AS i_expires, i.revoked_at AS i_revoked, "
            "i.redeemed_at AS i_redeemed "
            "FROM bio_age_cards c LEFT JOIN users u ON u.id = c.user_id "
            "LEFT JOIN invite_codes i ON i.code = c.invite_code "
            "WHERE c.token = %s AND c.revoked_at IS NULL", (token,)).fetchone()


def _live_invite(row) -> Optional[str]:
    if not row["invite_code"]:
        return None
    state = inv.code_state({"created_at": row["i_created"], "expires_at": row["i_expires"],
                            "revoked_at": row["i_revoked"], "redeemed_at": row["i_redeemed"]},
                           datetime.now(timezone.utc))
    return row["invite_code"] if state == "unused" else None


def public_view(row) -> dict:
    points = _points_of(row)
    code = _live_invite(row)
    first = card.safe_first_name(row["name"])
    shown = [{**p, "date": p["date"][:7]} for p in points]      # month and year only
    return {"points": shown, "latest": _latest(points), "headline": card.headline(points),
            "single_point": len(points) == 1,
            "invite_code": code, "invite_url": inv.SHARE_BASE + code if code else None,
            "inviter_first_name": first, "created_at": _iso(row["created_at"])}


@router.get("/api/share/bio-age/{token}")
def public_card(token: str):
    row = _live_card(token)
    if not row:
        raise HTTPException(404, "Not found")
    return Response(json.dumps(public_view(row)), media_type="application/json", headers=PRIVATE_PAGE)


def _index_html() -> str:
    d = Path(os.getenv("FRONTEND_DIST_DIR") or (Path(__file__).parent.parent.parent / "frontend" / "dist"))
    try:
        return (d / "index.html").read_text(encoding="utf-8")
    except OSError:
        return _FALLBACK_INDEX


@router.get("/s/{token}")
def card_page(token: str):
    row = _live_card(token)
    if not row:
        return HTMLResponse(_index_html(), status_code=404, headers=PRIVATE_PAGE)
    return HTMLResponse(card.inject_meta(_index_html(), token, _points_of(row)), headers=PRIVATE_PAGE)


_png_cache: "OrderedDict[str, bytes]" = OrderedDict()
_PNG_CACHE_MAX = 64


@router.get("/s/{token}/image.png")
def card_image(token: str):
    row = _live_card(token)
    if not row:
        raise HTTPException(404, "Not found")
    png = _png_cache.get(token)
    if png is None:
        png = card.render_png(_points_of(row))      # the snapshot never changes
        _png_cache[token] = png
        while len(_png_cache) > _PNG_CACHE_MAX:
            _png_cache.popitem(last=False)
    return Response(png, media_type="image/png", headers={"Cache-Control": "public, max-age=60", "X-Robots-Tag": "noindex"})
