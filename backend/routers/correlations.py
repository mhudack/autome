"""Cross-record statistical correlations API.

Endpoints (all strictly owner-scoped via require_auth + user_id):
  GET  /api/insights/correlations         compute or return cached findings
  POST /api/insights/correlations/refresh recompute immediately
  POST /api/insights/correlations/state   dismiss / undismiss / pin / unpin one finding
"""

from __future__ import annotations

import json
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from ..auth.dependencies import User, require_auth
from ..database import get_db
from ..services import disclosure as DISC
from ..services.correlations import (
    ALLOWED_WINDOWS,
    DEFAULT_WINDOW_DAYS,
    compute_correlations,
    invalidate_cache,
)
from ..utils.http_cache import private_etag_response

router = APIRouter(prefix="/api/insights/correlations", tags=["correlations"])

_HEX_KEY_RE = re.compile(r"^[a-f0-9]{12,16}$")
_MAX_DISMISSED = 150
_MAX_PINNED = 50


class CorrelationStateUpdate(BaseModel):
    key: str
    action: Literal["dismiss", "undismiss", "pin", "unpin"]


@router.get("")
def get_correlations(
    window_days: int = Query(DEFAULT_WINDOW_DAYS),
    refresh: bool = Query(False),
    include_dismissed: bool = Query(False),
    user: User = Depends(require_auth),
    conn=Depends(get_db),
    request: Request = None,
):
    if window_days not in ALLOWED_WINDOWS:
        raise HTTPException(400, f"window_days must be one of {', '.join(map(str, ALLOWED_WINDOWS))}")
    hidden = DISC.apoe_hidden(conn, user.user_id)
    payload = compute_correlations(
        conn,
        user.user_id,
        window_days=window_days,
        refresh=refresh,
        include_dismissed=include_dismissed,
        apoe_hidden_override=hidden,
    )
    return private_etag_response(
        request,
        payload,
        scope=("correlations", user.user_id, window_days, include_dismissed, hidden),
        ignore_keys=("cached",),
    )


@router.post("/refresh")
def refresh_correlations(
    window_days: int = Query(DEFAULT_WINDOW_DAYS),
    include_dismissed: bool = Query(False),
    user: User = Depends(require_auth),
    conn=Depends(get_db),
):
    if window_days not in ALLOWED_WINDOWS:
        raise HTTPException(400, f"window_days must be one of {', '.join(map(str, ALLOWED_WINDOWS))}")
    invalidate_cache(user.user_id)
    return compute_correlations(
        conn,
        user.user_id,
        window_days=window_days,
        refresh=True,
        include_dismissed=include_dismissed,
    )


def _read_pref_list(conn, user_id, key: str) -> list[str]:
    row = conn.execute(
        "SELECT value FROM user_preferences WHERE user_id = ? AND key = ?",
        [user_id, key],
    ).fetchone()
    if not row or row["value"] is None:
        return []
    val = row["value"]
    if isinstance(val, str):
        try:
            val = json.loads(val)
        except Exception:
            return []
    return [str(x) for x in val if isinstance(x, str) and _HEX_KEY_RE.fullmatch(x)] if isinstance(val, list) else []


def _write_pref_list(conn, user_id, key: str, items: list[str]) -> None:
    payload = json.dumps(items)
    sp = "corr_pref_write"
    try:
        conn.execute(f"SAVEPOINT {sp}")
        conn.execute(
            """
            INSERT INTO user_preferences (user_id, key, value, updated_at)
            VALUES (?, ?, ?::jsonb, CURRENT_TIMESTAMP)
            ON CONFLICT (user_id, key) DO UPDATE
              SET value = EXCLUDED.value, updated_at = CURRENT_TIMESTAMP
            """,
            [user_id, key, payload],
        )
        conn.execute(f"RELEASE SAVEPOINT {sp}")
    except Exception:
        try:
            conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
            conn.execute(f"RELEASE SAVEPOINT {sp}")
        except Exception:
            pass
        # SQLite fallback for unit tests (no ::jsonb cast)
        conn.execute(
            """
            INSERT INTO user_preferences (user_id, key, value, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT (user_id, key) DO UPDATE
              SET value = EXCLUDED.value, updated_at = CURRENT_TIMESTAMP
            """,
            [user_id, key, payload],
        )


@router.post("/state")
def update_correlation_state(
    body: CorrelationStateUpdate,
    user: User = Depends(require_auth),
    conn=Depends(get_db),
):
    if not _HEX_KEY_RE.fullmatch(body.key):
        raise HTTPException(400, "invalid correlation key")

    if body.action in ("dismiss", "undismiss"):
        pref_key = "correlations.dismissed"
        cap = _MAX_DISMISSED
        add = body.action == "dismiss"
    else:
        pref_key = "correlations.pinned"
        cap = _MAX_PINNED
        add = body.action == "pin"

    items = _read_pref_list(conn, user.user_id, pref_key)
    if add:
        if body.key not in items:
            items = (items + [body.key])[-cap:]
        # Pinning automatically un-dismisses; dismissing un-pins, atomically in one transaction.
        other_key = "correlations.pinned" if pref_key == "correlations.dismissed" else "correlations.dismissed"
        other_items = _read_pref_list(conn, user.user_id, other_key)
        if body.key in other_items:
            _write_pref_list(conn, user.user_id, other_key, [x for x in other_items if x != body.key])
    else:
        items = [x for x in items if x != body.key]

    _write_pref_list(conn, user.user_id, pref_key, items)
    conn.commit()
    invalidate_cache(user.user_id)
    return {"ok": True, "key": body.key, "action": body.action}
