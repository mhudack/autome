"""The whole-record insights API.

Mirrors the DNA insights endpoints: GET returns the generated set grouped by
domain plus the run status, so the frontend polls one endpoint while a
generation is in flight; POST kicks a regeneration. See
services/life_insights.py for what that actually does.
"""

import hmac
import json
import logging
import os
import sqlite3
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..database import get_db
from ..auth.dependencies import require_auth, require_operator, User
from ..services.insight_run_errors import run_error_code
from ..services.life_insights import (
    DOMAINS, DATA_REFS, LIFE_INSIGHT_KEY_RE, heal_stale_run, life_insight_key,
    request_cancel, start_daily_generation, start_generation, strip_narrative_links,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/insights/life", tags=["life-insights"])


def _utc_iso(ts) -> str | None:
    """The columns are `timestamp without time zone` holding UTC (the
    database's zone). Said explicitly, or a browser reads it as local time —
    and Safari won't parse the space-separated form at all."""
    if ts is None:
        return None
    if hasattr(ts, "isoformat"):
        return ts.replace(tzinfo=None).isoformat() + "Z"
    return str(ts).replace(" ", "T") + ("" if str(ts).endswith("Z") else "Z")


class LifeInsightStateUpdate(BaseModel):
    key: str
    action: Literal["pin", "unpin", "dismiss", "undismiss"]


def _parse_correlation_keys(raw) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [k for k in raw if isinstance(k, str)]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except Exception:
            return []
        return [k for k in parsed if isinstance(k, str)] if isinstance(parsed, list) else []
    return []


@router.get("")
def get_life_insights(
    include_dismissed: bool = False,
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    # A run interrupted mid-flight leaves a row nothing will ever finish; heal
    # it on read so the page recovers by itself.
    heal_stale_run(conn, user.user_id)

    run = conn.execute(
        "SELECT status, progress, progress_message, error_message, "
        "started_at, completed_at "
        "FROM life_insights_runs WHERE user_id = ?",
        [user.user_id]).fetchone()

    rows = conn.execute("""
        SELECT id, domain, title, verdict, confidence, leverage, body, action,
               evidence, data_refs, correlation_keys, generated_at,
               apoe_disclosure_at_generation
        FROM life_insights
        WHERE user_id = ?
        ORDER BY rank ASC, title ASC
    """, [user.user_id]).fetchall()
    # Filtered, not regenerated, while APOE is not shown (HUD-66).
    # Run APOE filtering BEFORE computing dismissed_count and total so hidden
    # APOE rows never leak via counts or keys.
    from ..services.disclosure import PROVENANCE, apoe_hidden, generated_hidden, mentions_apoe
    hidden = apoe_hidden(conn, user.user_id)
    if hidden:
        # By provenance (HUD-109): Tier P counts only in text not known to
        # have been generated while APOE was hidden.
        rows = [r for r in rows if not mentions_apoe(*(dict(r).get(k) for k in (
            "title", "verdict", "body", "action", "evidence")),
            generated_hidden=generated_hidden(dict(r).get(PROVENANCE)))]

    state_rows = conn.execute(
        "SELECT insight_key, pinned, dismissed FROM life_insight_state WHERE user_id = ?",
        [user.user_id],
    ).fetchall()
    state_map = {
        r["insight_key"]: (bool(r["pinned"]), bool(r["dismissed"]))
        for r in state_rows
    }

    by_domain: dict[str, list] = {}
    visible_rows: list = []
    dismissed_count = 0
    for r in rows:
        key = life_insight_key(r["title"])
        pinned, dismissed = state_map.get(key, (False, False))
        if dismissed:
            dismissed_count += 1
            if not include_dismissed:
                continue
        visible_rows.append(r)
        by_domain.setdefault(r["domain"], []).append({
            "id": r["id"],
            "key": key,
            "title": r["title"],
            "verdict": r["verdict"],
            "confidence": r["confidence"],
            "leverage": r["leverage"],
            "body": r["body"],
            "action": r["action"],
            "evidence": json.loads(r["evidence"] or "[]"),
            # Resolved here, not in the model's output: it cites keys, the
            # server turns keys into destinations.
            "data_refs": [
                {"key": k, "label": DATA_REFS[k][0], "path": DATA_REFS[k][1]}
                for k in json.loads(r["data_refs"] or "[]") if k in DATA_REFS
            ],
            "correlation_keys": _parse_correlation_keys(dict(r).get("correlation_keys")),
            "pinned": pinned,
            "dismissed": dismissed,
            "generated_at": _utc_iso(r["generated_at"]),
        })

    narrative = conn.execute(
        "SELECT content, generated_at FROM life_narrative WHERE user_id = ?",
        [user.user_id]).fetchone()
    if hidden and narrative and mentions_apoe(narrative["content"]):
        narrative = None

    return {
        "narrative": ({"content": narrative["content"],
                       "generated_at": _utc_iso(narrative["generated_at"])}
                      if narrative else None),
        "domains": [
            {"slug": slug, "label": label, "insights": by_domain.get(slug, [])}
            for slug, label in DOMAINS
            if by_domain.get(slug)
        ],
        "total": len(visible_rows),
        "dismissed_count": dismissed_count,
        "generated_at": (
            _utc_iso(visible_rows[0]["generated_at"])
            if visible_rows
            else (_utc_iso(rows[0]["generated_at"]) if rows else None)
        ),
        "run": {
            "status": run["status"] if run else "none",
            "progress": run["progress"] if run else 0,
            "message": run["progress_message"] if run else None,
            # A code, never the stored text (HUD-367).
            "error_code": run_error_code(run["status"], run["error_message"]) if run else None,
            # Elapsed is the honest half of a progress display: a percentage
            # says how far, this says whether to keep waiting.
            "started_at": (str(run["started_at"])
                           if run and run["started_at"] else None),
        },
    }


@router.post("/state")
def update_life_insight_state(
    body: LifeInsightStateUpdate,
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Pin, unpin, dismiss, or undismiss a life insight for the current user.

    Pinning automatically un-dismisses; dismissing automatically un-pins,
    matching POST /api/insights/correlations/state.
    """
    if not LIFE_INSIGHT_KEY_RE.fullmatch(body.key):
        raise HTTPException(400, "invalid insight key")

    if body.action == "pin":
        sql = """
            INSERT INTO life_insight_state (user_id, insight_key, pinned, dismissed, updated_at)
            VALUES (?, ?, TRUE, FALSE, CURRENT_TIMESTAMP)
            ON CONFLICT (user_id, insight_key) DO UPDATE SET
                pinned = TRUE, dismissed = FALSE, updated_at = CURRENT_TIMESTAMP
            RETURNING pinned, dismissed
        """
    elif body.action == "unpin":
        sql = """
            INSERT INTO life_insight_state (user_id, insight_key, pinned, dismissed, updated_at)
            VALUES (?, ?, FALSE, FALSE, CURRENT_TIMESTAMP)
            ON CONFLICT (user_id, insight_key) DO UPDATE SET
                pinned = FALSE, updated_at = CURRENT_TIMESTAMP
            RETURNING pinned, dismissed
        """
    elif body.action == "dismiss":
        sql = """
            INSERT INTO life_insight_state (user_id, insight_key, pinned, dismissed, updated_at)
            VALUES (?, ?, FALSE, TRUE, CURRENT_TIMESTAMP)
            ON CONFLICT (user_id, insight_key) DO UPDATE SET
                pinned = FALSE, dismissed = TRUE, updated_at = CURRENT_TIMESTAMP
            RETURNING pinned, dismissed
        """
    else:  # undismiss
        sql = """
            INSERT INTO life_insight_state (user_id, insight_key, pinned, dismissed, updated_at)
            VALUES (?, ?, FALSE, FALSE, CURRENT_TIMESTAMP)
            ON CONFLICT (user_id, insight_key) DO UPDATE SET
                dismissed = FALSE, updated_at = CURRENT_TIMESTAMP
            RETURNING pinned, dismissed
        """

    row = conn.execute(sql, [user.user_id, body.key]).fetchone()
    conn.commit()
    return {
        "ok": True,
        "key": body.key,
        "pinned": bool(row["pinned"]) if row else False,
        "dismissed": bool(row["dismissed"]) if row else False,
    }


@router.get("/summary")
def get_life_insights_summary(
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Just enough for a dashboard line: how many findings, and the opening
    sentence of the narrative. The full endpoint returns every insight with
    its evidence and every verified query result — far too much to load on a
    page that only wants one line."""
    row = conn.execute(
        "SELECT COUNT(*) AS n, MAX(generated_at)::text AS at FROM life_insights "
        "WHERE user_id = ?", [user.user_id]).fetchone()
    narrative = conn.execute(
        "SELECT content FROM life_narrative WHERE user_id = ?",
        [user.user_id]).fetchone()
    from ..services.disclosure import apoe_hidden, mentions_apoe
    if narrative and mentions_apoe(narrative["content"]) and apoe_hidden(conn, user.user_id):
        narrative = None

    headline = None
    if narrative and narrative["content"]:
        first = strip_narrative_links(narrative["content"]).strip().split("\n")[0].strip()
        # The opening sentence, not the opening paragraph — a teaser that runs
        # four lines isn't a teaser.
        for stop in (". ", "? ", "! "):
            idx = first.find(stop)
            if 0 < idx < 200:
                first = first[: idx + 1]
                break
        headline = first[:220]

    return {
        "count": row["n"] if row else 0,
        "generated_at": _utc_iso(row["at"]) if row else None,
        "headline": headline,
    }


@router.post("/cancel")
def cancel_life_insights(user: User = Depends(require_operator)):
    """Ask the in-flight run to stop.

    It stops at the next step boundary rather than instantly: the run is a
    daemon thread and there is no safe way to interrupt it mid-call. Worst
    case is one channel call away — a couple of minutes on a slow batch.

    Anything already written stays. A cancel ends the run; it does not undo it.
    """
    stopped = request_cancel(user.user_id)
    return {"cancelling": stopped,
            "message": ("Stopping after the current step…" if stopped
                        else "Nothing is running")}


@router.post("/regenerate")
def regenerate_life_insights(user: User = Depends(require_operator)):
    """Kick a regeneration. 409-ish if one is already in flight — the channel
    takes one prompt at a time and a second run would queue behind the first."""
    started = start_generation(user.user_id)
    return {"started": started,
            "message": "Generating…" if started else "A generation is already running"}


CRON_TOKEN_FILE = Path(os.environ.get("CRON_CHANNEL_TOKEN_FILE", "/data/cron/channel-token"))


@router.post("/daily")
def daily_life_insights(request: Request, email: str):
    """The 04:00 job's way in (scripts/life-insights-daily.sh).

    That script used to run the generation itself, with Python started by
    cron — where none of the app's environment exists, so from Sep 20 it died
    on DATABASE_URL every morning without generating anything. Now it asks
    the app, which starts the run as its own process with the environment it
    needs.

    Authenticated by the cron channel token (the file only daniel can read),
    and only from this machine. It can do one thing: start the run it would
    start anyway, for a named account.
    """
    if request.client is None or request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(404, "Not found")
    try:
        expected = CRON_TOKEN_FILE.read_text().strip()
    except OSError:
        raise HTTPException(503, "cron token missing")
    given = (request.headers.get("authorization") or "").removeprefix("Bearer ").strip()
    if not expected or not hmac.compare_digest(given, expected):
        raise HTTPException(404, "Not found")
    result = start_daily_generation(email)
    if not result:
        raise HTTPException(404, "no such account")
    return result
