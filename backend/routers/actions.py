"""Health actions: the follow-up layer between insights and behavior.

GET returns actions with an *effective* state — a done action with a
recurrence whose interval has lapsed comes back as due again, computed at
read time so no cron is involved. POST /extract starts one tool-less extract
call (HUD-136) over the current insights in the background (GET /extract/status
reports it) and upserts the results idempotently:
dedupe keys mean a re-extraction after an insights regen never duplicates
an action, and the prompt is told what was dismissed so a reworded version
does not come back.
"""

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import threading
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional

from ..database import get_db, get_db_context
from ..services import db_context
from ..auth.dependencies import require_auth, require_operator, User
from ..utils.day import today_for

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/actions", tags=["actions"])

# A recurrence is months between repeats of a screening: a month at the
# least, ten years at the most. The model once proposed 0 and once 999.
RECURRENCE_MIN_MONTHS = 1
RECURRENCE_MAX_MONTHS = 120

_SLUG_MAX = 80
_SLUG_STEM = 71  # + "-" + 8 hex characters = 80


def _slug(title: str) -> str:
    """The dedupe key for a title.

    Empty after normalization ("---", "???") is returned empty and the
    caller refuses it: an empty key would make every such title one action.
    A title long enough to be cut carries a hash of its full normalized form
    after the cut, so two titles that agree for 80 characters and differ
    after do not collide. Short titles keep the plain slug, which is what
    every existing row was keyed on."""
    norm = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    if not norm:
        return ""
    if len(norm) <= _SLUG_MAX:
        return norm
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:8]
    return f"{norm[:_SLUG_STEM].rstrip('-')}-{digest}"


def _clamp_recurrence(value) -> Optional[int]:
    """Months between repeats, or None for a one-time action. Anything that
    is not a whole number is None; a number is clamped into range."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        value = int(value)
    if not isinstance(value, int):
        return None
    return max(RECURRENCE_MIN_MONTHS, min(RECURRENCE_MAX_MONTHS, value))


def _effective(row: dict, today: date) -> dict:
    """Done + recurrence + interval lapsed → due again, at read time.

    `today` is the caller's, not the server's: the machine runs on London
    time, so an action snoozed until tomorrow reappeared as soon as London
    hit midnight — mid-evening, if he is in the States."""
    out = dict(row)
    out["due_again"] = False
    out["orphaned"] = bool(row.get("orphaned_at"))
    if (row["status"] == "done" and row["recurrence_months"]
            and row["completed_at"]):
        try:
            done_at = row["completed_at"]
            if isinstance(done_at, str):
                done_at = datetime.fromisoformat(done_at)
            due = done_at.date() + timedelta(days=30 * row["recurrence_months"])
            if due <= today:
                out["status"] = "open"
                out["due_again"] = True
        except (TypeError, ValueError):
            pass
    if row["status"] == "snoozed" and row["snoozed_until"]:
        try:
            until = row["snoozed_until"]
            if isinstance(until, str):
                until = date.fromisoformat(until)
            if until <= today:
                out["status"] = "open"
        except (TypeError, ValueError):
            pass
    return out


@router.get("")
def list_actions(
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    rows = conn.execute("""
        SELECT id, title, detail, source, insight_title, domain, priority,
               status, snoozed_until, recurrence_months, completed_at, created_at,
               orphaned_at, apoe_disclosure_at_generation
        FROM health_actions
        WHERE user_id = ?
        ORDER BY CASE priority WHEN 'high' THEN 0 ELSE 1 END, created_at ASC
    """, [user.user_id]).fetchall()
    today = today_for(conn, user.user_id)
    # Actions about APOE are hidden, not dismissed, while it is not shown
    # (HUD-66): turning it back on brings them back as they were.
    from ..services.disclosure import apoe_hidden, drop_apoe_actions
    if apoe_hidden(conn, user.user_id):
        rows = drop_apoe_actions(conn, user.user_id, rows)
    actions = [_effective(dict(r), today) for r in rows]
    return {
        "open": [a for a in actions if a["status"] == "open"],
        "snoozed": [a for a in actions if a["status"] == "snoozed"],
        "done": [a for a in actions if a["status"] == "done"][:20],
        "dismissed_count": sum(1 for a in actions if a["status"] == "dismissed"),
        "orphaned_count": sum(1 for a in actions if a["status"] == "open" and a["orphaned"]),
    }


class ActionCreate(BaseModel):
    title: str
    detail: Optional[str] = None
    priority: str = "normal"
    recurrence_months: Optional[int] = None
    insight_title: Optional[str] = None
    domain: Optional[str] = None


@router.post("")
def create_action(
    body: ActionCreate,
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    key = _slug(body.title)
    if not key:
        raise HTTPException(400, "The title needs at least one letter or digit")
    clean_title = body.title.strip()[:200]
    clean_detail = (body.detail or "").strip()[:1000] or None
    from ..services.dna_insights import DOMAINS
    valid_domains = {slug for slug, _ in DOMAINS}
    clean_domain = body.domain if body.domain in valid_domains else None
    clean_insight_title = (body.insight_title or "").strip()[:200] or None
    # The person's own words: recorded under their current preference, so
    # what they wrote while APOE was hidden is not held to Tier P (HUD-109).
    from ..services.disclosure import apoe_disclosure
    row = conn.execute("""
        INSERT INTO health_actions
            (user_id, title, detail, source, insight_title, domain, priority,
             recurrence_months, dedupe_key, apoe_disclosure_at_generation)
        VALUES (?, ?, ?, 'manual', ?, ?, ?, ?, ?, ?)
        ON CONFLICT (user_id, dedupe_key) DO NOTHING
        RETURNING id
    """, [user.user_id, clean_title, clean_detail,
          clean_insight_title, clean_domain,
          body.priority if body.priority in ("high", "normal") else "normal",
          _clamp_recurrence(body.recurrence_months), key,
          apoe_disclosure(conn, user.user_id)]).fetchone()
    conn.commit()
    if not row:
        raise HTTPException(409, "An action with this title already exists")
    return {"id": row["id"]}


class ActionUpdate(BaseModel):
    status: Optional[str] = None
    snooze_days: Optional[int] = None


@router.patch("/{action_id}")
def update_action(
    action_id: int,
    body: ActionUpdate,
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    if body.snooze_days:
        until = (today_for(conn, user.user_id)
                 + timedelta(days=body.snooze_days)).isoformat()
        conn.execute("""
            UPDATE health_actions
            SET status = 'snoozed', snoozed_until = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND user_id = ?
        """, [until, action_id, user.user_id])
    elif body.status in ("open", "done", "dismissed"):
        conn.execute("""
            UPDATE health_actions
            SET status = ?, snoozed_until = NULL,
                completed_at = CASE WHEN ? = 'done' THEN CURRENT_TIMESTAMP ELSE completed_at END,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND user_id = ?
        """, [body.status, body.status, action_id, user.user_id])
    else:
        raise HTTPException(400, "Nothing to update")
    conn.commit()
    return {"ok": True}


_EXTRACT_PROMPT = """You are turning one person's genetic-health insights into a short, \
trackable action list. You will receive their current insights as JSON (title, verdict, \
confidence, domain, action line).

Return a JSON array of at most 12 actions worth actually tracking:
{"title": short imperative, e.g. "Get a baseline ECG",
 "detail": one sentence of why, naming the insight it comes from,
 "insight_title": the source insight's title, copied exactly,
 "domain": the source insight's domain,
 "priority": "high" | "normal",
 "recurrence_months": integer months (1-120) for recurring screenings, else null}

Rules:
0. An ALREADY TRACKED list may follow the insights. Do NOT re-propose anything on it, \
even reworded — only propose actions that are genuinely new relative to that list. \
A PREVIOUSLY DISMISSED list may follow too: the person has already said no to each of \
those. Do not propose any of them again in any wording, and do not propose a narrower \
or broader version of one.
1. Only concrete, personally-doable actions: appointments, measurements, records to \
update, screenings. Skip "nothing to do", awareness-only notes, and anything already \
purely informational.
2. Merge duplicates — several insights asking for the same lipid conversation is ONE \
action.
3. "high" priority only where the insight itself argues urgency (family history, \
pathogenic classifications needing confirmation, safety-relevant gaps).
4. Recurring screenings get recurrence_months (e.g. colonoscopy intervals, annual bloods); \
one-time confirmations do not.

Insights:
"""


def _parse_array(reply: str) -> list:
    text = (reply or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text)
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end <= start:
        raise ValueError("no JSON array")
    items = json.loads(text[start:end + 1])
    if not isinstance(items, list):
        raise ValueError("not a JSON array")
    return [it for it in items if isinstance(it, dict)]


# One extraction per user at a time. The channel call takes the session a
# couple of minutes over a hundred-odd insights, and a buffered HTTP reply
# cannot outlive Cloudflare's ~100s window (see cap_buffered_timeout), so the
# route starts a thread and the client polls /extract/status.
_EXTRACT_TIMEOUT_MS = 300_000
_extract_state: dict = {}
_extract_lock = threading.Lock()


def _upsert_actions(user_id, items: list, apoe_at_generation: Optional[str] = None) -> dict:
    """Store extracted actions. `apoe_at_generation` is the preference the
    extraction's input was read under (HUD-109 provenance); None records
    unknown, which is held to Tier P like text generated under show."""
    inserted = 0
    processed = 0
    skipped = 0
    with get_db_context() as conn:
        for it in items[:12]:
            title = str(it.get("title") or "").strip()
            key = _slug(title)
            if not title or not key:
                skipped += 1
                continue
            processed += 1
            row = conn.execute("""
                INSERT INTO health_actions
                    (user_id, title, detail, source, insight_title, domain,
                     priority, recurrence_months, apoe_disclosure_at_generation, dedupe_key, evidence_tier)
                VALUES (?, ?, ?, 'insight', ?, ?, ?, ?, ?, ?, 'T1')
                ON CONFLICT (user_id, dedupe_key) DO NOTHING
                RETURNING id
            """, [user_id, title[:200], str(it.get("detail") or "")[:500],
                  str(it.get("insight_title") or "")[:200],
                  str(it.get("domain") or "")[:40],
                  it.get("priority") if it.get("priority") in ("high", "normal") else "normal",
                  _clamp_recurrence(it.get("recurrence_months")),
                  apoe_at_generation, key]).fetchone()
            if row:
                inserted += 1
        conn.commit()
    return {"extracted": len(items), "processed": processed, "new": inserted,
            "skipped": skipped, "already_tracked": processed - inserted}


_EXTRACT_FAILED = "The action list couldn't be built this time. Try again."
_EXTRACT_UNREADABLE = "The reply couldn't be read as an action list. Try again."
_STR_FIELDS = (("title", 200), ("detail", 500), ("insight_title", 200), ("domain", 40))


def _validate_items(items: list, insights: Optional[dict]) -> list:
    """The model's array held to the shape the prompt asks for (HUD-136).
    An item with a field of the wrong type is dropped, not coerced. With
    `insights` ({title: domain}), an item must name one of them exactly and
    takes that insight's domain: audit_actions would dismiss any other."""
    out = []
    for it in items[:12]:
        clean = {}
        ok = True
        for key, limit in _STR_FIELDS:
            v = it.get(key)
            if v is None:
                v = ""
            if not isinstance(v, str) or len(v) > limit:
                ok = False
                break
            clean[key] = v.strip()
        if not ok or not clean["title"]:
            continue
        if insights is not None:
            if clean["insight_title"] not in insights:
                continue
            clean["domain"] = str(insights[clean["insight_title"]] or "")[:40]
        clean["priority"] = it.get("priority") if it.get("priority") in ("high", "normal") else "normal"
        clean["recurrence_months"] = it.get("recurrence_months")
        out.append(clean)
    return out


def _run_extraction(user_id, payload: str, request_id: str, apoe_at_generation: Optional[str] = None,
                    insights: Optional[dict] = None) -> None:
    """On the tool-less extract path (HUD-136): the insights and the tracked
    and dismissed lists are model-written text, so they go as fenced data to
    a run with no tools and one turn, never to the person's tool-carrying
    Claude or the operator session. Errors and logs are fixed wording."""
    from ..services import claude_extract
    from ..services import claude_tenants as ct
    state = _extract_state[user_id]
    try:
        try:
            reply = asyncio.run(claude_extract.extract_text(
                _EXTRACT_PROMPT, payload,
                user_id=user_id,
                timeout_ms=_EXTRACT_TIMEOUT_MS,
                format_hint="one JSON array",
                feature="actions",
                system=ct.EXTRACT_ANALYSIS_SYSTEM,
                model=claude_extract.MODEL_HAIKU,
            ))
        except Exception as e:
            logger.warning("actions: extraction run failed for user %s (%s)", user_id, type(e).__name__)
            raise RuntimeError(_EXTRACT_FAILED) from None
        try:
            items = _validate_items(_parse_array(reply), insights)
        except Exception:
            logger.warning("actions: unreadable reply for user %s (%d chars)", user_id, len(reply or ""))
            raise RuntimeError(_EXTRACT_UNREADABLE) from None
        result = _upsert_actions(user_id, items, apoe_at_generation)
        state.update(status="done", result=result, error=None)
    except Exception as e:
        msg = str(e)
        if msg not in (_EXTRACT_FAILED, _EXTRACT_UNREADABLE):
            # Anything else (the upsert): its type only, and the fixed message.
            logger.warning("actions: extraction failed for user %s (%s)", user_id, type(e).__name__)
            msg = _EXTRACT_FAILED
        state.update(status="failed", error=msg)
    finally:
        state["finished_at"] = datetime.utcnow().isoformat()


def _action_eligible_fields(tier, data_refs, sources) -> bool:
    """Only a T1 insight may carry an action, and only when a measured
    phenotype trigger exists (the insight cites the person's own data,
    data_refs non-empty) or a cited source is in an ACMG SF gene."""
    from ..services.evidence_tiers import ACMG_SF_V32
    if (tier or "T3") != "T1":
        return False
    try:
        refs = json.loads(data_refs or "[]") if isinstance(data_refs, str) else (data_refs or [])
    except Exception:
        refs = []
    if refs:
        return True
    try:
        srcs = json.loads(sources or "[]") if isinstance(sources, str) else (sources or [])
    except Exception:
        srcs = []
    for src in srcs:
        genes = str(src.get("gene") or src.get("detail") or "").upper()
        if any(g in ACMG_SF_V32 for g in re.split(r"[;,|/ ]+", genes) if g):
            return True
    return False


def _action_eligible(row) -> bool:
    return _action_eligible_fields(row["evidence_tier"], row["data_refs"], row["sources"])


def eligible_insights(conn, user_id) -> list:
    rows = conn.execute("""
        SELECT title, verdict, confidence, domain, action, evidence_tier, data_refs, sources,
               apoe_disclosure_at_generation
        FROM dna_insights
        WHERE user_id = ? AND action IS NOT NULL AND action <> ''
        ORDER BY rank ASC, title ASC
    """, [user_id]).fetchall()
    return [r for r in rows if _action_eligible(r)]


def audit_actions(conn, user_id, log=None) -> dict:
    """Dismiss every open insight-derived action whose insight is not T1
    (or no longer exists), recording why. Returns counts."""
    log = log or (lambda _m: None)
    tiers = {r["title"]: r["evidence_tier"] for r in conn.execute(
        "SELECT title, evidence_tier FROM dna_insights WHERE user_id = ?", [user_id]).fetchall()}
    eligible = {r["title"] for r in eligible_insights(conn, user_id)}
    open_rows = conn.execute("""
        SELECT id, title, insight_title, evidence_tier FROM health_actions
        WHERE user_id = ? AND source = 'insight' AND status IN ('open', 'snoozed')
    """, [user_id]).fetchall()
    dismissed = 0
    for r in open_rows:
        src_tier = tiers.get(r["insight_title"])
        if r["insight_title"] in eligible:
            conn.execute("UPDATE health_actions SET evidence_tier = 'T1' WHERE id = ?", [r["id"]])
            continue
        reason = (f"source insight is {src_tier}, actions need T1" if src_tier
                  else "source insight no longer exists") if src_tier != "T1" else \
                 "source insight is T1 but has no phenotype trigger or ACMG SF gene"
        conn.execute("""
            UPDATE health_actions SET status = 'dismissed', dismiss_reason = ?, evidence_tier = ?,
                   updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, [f"tier audit: {reason}", src_tier, r["id"]])
        dismissed += 1
        log(f"dismissed {r['title']!r}: {reason}")
    conn.commit()
    return {"open": len(open_rows), "dismissed": dismissed, "kept": len(open_rows) - dismissed}


def _build_extract_payload(user_id, meta: Optional[dict] = None) -> Optional[str]:
    """The extraction's input. `meta`, when given, receives the preference
    the input was read under (`apoe_disclosure`), which the extracted
    actions record."""
    from ..services.disclosure import apoe_disclosure, drop_apoe_actions, drop_apoe_insights
    with get_db_context() as conn:
        rows = eligible_insights(conn, user_id)
        # Nothing about APOE goes to the model while it is not shown (HUD-66).
        value = apoe_disclosure(conn, user_id)
        hidden = value != "show"
    if meta is not None:
        meta["apoe_disclosure"] = value
    if hidden:
        rows = drop_apoe_insights(dict(r) for r in rows)
    if not rows:
        return None
    if meta is not None:
        meta["insights"] = {r["title"]: r["domain"] for r in rows}

    with get_db_context() as conn:
        existing = conn.execute("""
            SELECT title, status, insight_title, apoe_disclosure_at_generation FROM health_actions
            WHERE user_id = ?
            ORDER BY title
        """, [user_id]).fetchall()
        if hidden:
            existing = drop_apoe_actions(conn, user_id, existing)
    tracked = [r["title"] for r in existing if r["status"] != "dismissed"]
    dismissed = [r["title"] for r in existing if r["status"] == "dismissed"]

    payload = json.dumps([{k: r[k] for k in ("title", "verdict", "confidence", "domain", "action")} for r in rows])
    if tracked:
        # Semantic dedupe at the source: slug-matching titles cannot survive
        # the model rewording ("baseline ECG" vs "baseline ECG with QTc"),
        # so the model itself is told what is already tracked.
        payload += "\n\nALREADY TRACKED (do not re-propose, even reworded):\n" + json.dumps(tracked)
    if dismissed:
        # Withholding these let a dismissed action come back reworded: the
        # dedupe key stopped the exact title, and nothing stopped the rest.
        payload += ("\n\nPREVIOUSLY DISMISSED — do not propose again in any wording:\n"
                    + json.dumps(dismissed))
    return payload


@router.post("/extract", status_code=202)
async def extract_actions(
    user: User = Depends(require_operator),
):
    """Start one curated channel call over the current T1 insights that
    have a phenotype trigger or an ACMG SF gene, in the background.
    Idempotent: dedupe keys mean re-runs upsert rather than
    duplicate, dismissed actions stay dismissed, and the channel request id
    is derived from the payload so an identical extraction cannot run twice
    at once. Poll /extract/status for the outcome.

    Operator-only, like /regenerate. Runs on the tool-less extract path
    (HUD-136), which for an operator is the shared fallback."""
    meta: dict = {}
    payload = _build_extract_payload(user.user_id, meta)
    if payload is None:
        raise HTTPException(404, "No insights with actions to extract from")

    # The same insights and the same lists make the same request id, and the
    # channel refuses a duplicate id while the first is in flight.
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    request_id = f"actions-extract-{user.user_id}-{digest}"

    with _extract_lock:
        current = _extract_state.get(user.user_id)
        if current and current.get("status") == "running":
            raise HTTPException(409, "This extraction is already running")
        _extract_state[user.user_id] = {
            "status": "running", "request_id": request_id,
            "started_at": datetime.utcnow().isoformat(), "finished_at": None,
            "result": None, "error": None,
        }
    db_context.spawn(_run_extraction, user.user_id, payload, request_id, meta.get("apoe_disclosure"),
                     meta.get("insights"), as_user_id=user.user_id, name="actions-extract")
    return {"status": "running", "request_id": request_id}


@router.get("/extract/status")
async def extract_status(user: User = Depends(require_auth)):
    """The most recent extraction for this user: running, done or failed."""
    state = _extract_state.get(user.user_id)
    if not state:
        return {"status": "idle"}
    return state
