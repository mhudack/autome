"""First run: what you already track, the steps that follow from it, and the
first AI answer (HUD-20, HUD-21, HUD-22).

  GET  /api/onboarding                 answers (prefilled from the waitlist),
                                       progress, available sources, activation
  PUT  /api/onboarding                 save answers (and current_step)
  POST /api/onboarding/step            mark one step done
  POST /api/onboarding/complete|skip   finish, or leave for the dashboard
  GET  /api/onboarding/questions       five suggested first questions
  POST /api/onboarding/first-question  run one in the app, with the person's
                                       own Claude; returns the answer and the
                                       sources it read
  GET  /api/onboarding/ai-status       which AI clients have read their data,
                                       and whether an MCP OAuth grant exists

Answers use the waitlist's keys exactly (routers/waitlist.TRACK_KEYS).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth.dependencies import User, require_auth
from ..database import get_db_context
from ..services import activation, funnel
from .waitlist import TRACK_KEYS

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/onboarding", tags=["onboarding"])

AI_CHOICES = ("claude", "chatgpt", "both", "neither")

# ─── Answers ──────────────────────────────────────────────────────────


class Answers(BaseModel):
    tracks: list[str] = Field(..., min_length=1, max_length=len(TRACK_KEYS))
    ai: Optional[Literal["claude", "chatgpt", "both", "neither"]] = None
    has_blood_test: bool = False
    has_dna_file: bool = False
    has_wgs: bool = False
    current_step: Optional[str] = Field(None, max_length=40)


def _clean_tracks(tracks: list[str]) -> list[str]:
    out = []
    for t in tracks:
        if t not in TRACK_KEYS:
            raise HTTPException(422, "invalid_tracks")
        if t not in out:
            out.append(t)
    if "nothing" in out and len(out) > 1:
        raise HTTPException(422, "invalid_tracks")
    return out


def _emails_of(conn, user_id: int) -> list[str]:
    emails = set()
    row = conn.execute("SELECT email FROM users WHERE id = %s", (user_id,)).fetchone()
    if row and row["email"]:
        emails.add(row["email"].lower())
    try:
        for r in conn.execute("SELECT email FROM user_identities WHERE user_id = %s", (user_id,)).fetchall():
            if r["email"]:
                emails.add(r["email"].lower())
    except Exception:
        conn.rollback()
    return sorted(emails)


def _waitlist_answers(conn, user_id: int) -> Optional[dict]:
    """The person's waitlist answers, by their account address or a linked one."""
    emails = _emails_of(conn, user_id)
    if not emails:
        return None
    try:
        row = conn.execute(
            "SELECT tracks, ai, has_blood_test, has_dna_file, has_wgs FROM waitlist "
            "WHERE lower(email) = ANY(%s) ORDER BY updated_at DESC LIMIT 1", (emails,)).fetchone()
    except Exception:
        conn.rollback()
        return None
    if not row:
        return None
    tracks = row["tracks"]
    if isinstance(tracks, str):
        tracks = json.loads(tracks)
    return {"tracks": [t for t in (tracks or []) if t in TRACK_KEYS], "ai": row["ai"],
            "has_blood_test": bool(row["has_blood_test"]), "has_dna_file": bool(row["has_dna_file"]),
            "has_wgs": bool(row["has_wgs"])}


def _iso(v):
    if v is None:
        return None
    if hasattr(v, "isoformat"):
        return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()
    return str(v)


def _jsonlist(v) -> list:
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return []
    return list(v or [])


# ─── Which sources a person has ───────────────────────────────────────

_SOURCE_EXISTS: dict[str, str] = {
    "oura": "SELECT 1 FROM oura_daily_sleep WHERE user_id = %s LIMIT 1",
    "withings": "SELECT 1 FROM withings_measurements WHERE user_id = %s LIMIT 1",
    "blood_pressure": "SELECT 1 FROM withings_blood_pressure WHERE user_id = %s LIMIT 1",
    "labs": "SELECT 1 FROM blood_test_reports WHERE user_id = %s LIMIT 1",
    "food": "SELECT 1 FROM food_log WHERE user_id = %s LIMIT 1",
    "workouts": ("SELECT 1 WHERE EXISTS (SELECT 1 FROM manual_workouts WHERE user_id = %s "
                 "AND COALESCE(status, '') <> 'planned') "
                 "OR EXISTS (SELECT 1 FROM oura_workouts WHERE user_id = %s)"),
    "genome": "SELECT 1 FROM variants WHERE user_id = %s LIMIT 1",
    "mood": ("SELECT 1 WHERE EXISTS (SELECT 1 FROM mood_phq9_responses WHERE user_id = %s) "
             "OR EXISTS (SELECT 1 FROM mood_gad7_responses WHERE user_id = %s)"),
    "journal": ("SELECT 1 FROM wiki_pages p WHERE p.user_id = %s AND (btrim(coalesce(p.content, '')) <> '' "
                "OR EXISTS (SELECT 1 FROM wiki_blocks b WHERE b.page_id = p.id AND btrim(b.content) <> '')) LIMIT 1"),
    "supplements": "SELECT 1 FROM supplements WHERE user_id = %s LIMIT 1",
    "habits": "SELECT 1 FROM habits WHERE user_id = %s LIMIT 1",
}


def available_sources(conn, user_id: int) -> list[str]:
    have = []
    for cat, sql in _SOURCE_EXISTS.items():
        try:
            n = sql.count("%s")
            if conn.execute(sql, tuple([user_id] * n)).fetchone():
                have.append(cat)
        except Exception:
            conn.rollback()
    return have


# ─── Suggested questions (HUD-22) ─────────────────────────────────────

# `needs`: every element must be available; a tuple means any one of them.
QUESTIONS: list[dict] = [
    {"id": "q1", "text": "How does my protein intake relate to my training volume week to week?", "needs": ["food", "workouts"]},
    {"id": "q2", "text": "Did my HRV change when my ferritin or vitamin D moved?", "needs": ["oura", "labs"]},
    {"id": "q3", "text": "Is my weight trend consistent with my calorie balance over the last 8 weeks?", "needs": ["withings", "food"]},
    {"id": "q4", "text": "Do I sleep worse on days I drink alcohol?", "needs": ["oura", "food"]},
    {"id": "q5", "text": "How does my resting heart rate respond to hard training days?", "needs": ["oura", "workouts"]},
    {"id": "q6", "text": "Which of my flagged lab markers could be affected by my supplements?", "needs": ["labs", "supplements"]},
    {"id": "q7", "text": "Do any of my medications or supplements have known interactions with my genes?", "needs": ["genome", "supplements"]},
    {"id": "q8", "text": "How do my lipid results compare with my genetic risk for heart disease?", "needs": ["labs", "genome"]},
    {"id": "q9", "text": "Does my mood track my sleep?", "needs": ["mood", "oura"]},
    {"id": "q10", "text": "What did I write in my journal around my best and worst sleep weeks?", "needs": ["journal", "oura"]},
    {"id": "q11", "text": "Does my body-fat trend line up with my training changes?", "needs": ["withings", "workouts"]},
    {"id": "q12", "text": "Is my blood pressure related to my sleep or alcohol?", "needs": ["blood_pressure", ("oura", "food")]},
    {"id": "q13", "text": "What changed in my labs between my last two tests?", "needs": ["labs"]},
    {"id": "q14", "text": "What does my week of sleep and readiness look like?", "needs": ["oura"]},
    {"id": "q15", "text": "Summarize my last month of workouts.", "needs": ["workouts"]},
]
QUESTIONS_BY_ID = {q["id"]: q for q in QUESTIONS}
MAX_PER_CATEGORY = 3


def _resolve_needs(needs: list, have: set) -> Optional[list[str]]:
    """The concrete sources a template would use, or None if it can't run."""
    used = []
    for n in needs:
        if isinstance(n, tuple):
            pick = next((x for x in n if x in have), None)
            if pick is None:
                return None
            used.append(pick)
        elif n in have:
            used.append(n)
        else:
            return None
    return used


def select_questions(have: list[str], count: int = 5) -> dict:
    """Two-source questions first (template order), then single-source; no
    source in more than three; with fewer than two sources, single-source only."""
    hs = set(have)
    multi, single = [], []
    for q in QUESTIONS:
        used = _resolve_needs(q["needs"], hs)
        if used is None:
            continue
        (multi if len(set(used)) >= 2 else single).append((q, used))
    chosen, per_cat = [], {}
    for q, used in multi + single:
        if len(chosen) >= count:
            break
        if any(per_cat.get(c, 0) >= MAX_PER_CATEGORY for c in used):
            continue
        for c in used:
            per_cat[c] = per_cat.get(c, 0) + 1
        chosen.append({"id": q["id"], "text": q["text"], "sources": used,
                       "source_labels": [activation.SOURCE_LABELS.get(c, c) for c in used]})
    return {"questions": chosen, "connect_more": len(hs) < 2}


# ─── Routes ───────────────────────────────────────────────────────────


@router.get("")
def get_onboarding(user: User = Depends(require_auth)):
    with get_db_context() as conn:
        row = conn.execute("SELECT * FROM onboarding WHERE user_id = %s", (user.user_id,)).fetchone()
        have = available_sources(conn, user.user_id)
        act = activation.activation_state(conn, user.user_id)
        if row:
            answers = {"tracks": _jsonlist(row["tracks"]), "ai": row["ai"],
                       "has_blood_test": row["has_blood_test"], "has_dna_file": row["has_dna_file"],
                       "has_wgs": row["has_wgs"]}
            prefilled = bool(row["prefilled"]) and not row["answered_at"]
        else:
            answers = _waitlist_answers(conn, user.user_id)
            prefilled = answers is not None
            answers = answers or {"tracks": [], "ai": None, "has_blood_test": False,
                                  "has_dna_file": False, "has_wgs": False}
    return {
        **answers,
        "prefilled": prefilled,
        "answered": bool(row and row["answered_at"]),
        "current_step": row["current_step"] if row else None,
        "steps_done": _jsonlist(row["steps_done"]) if row else [],
        "completed_at": _iso(row["completed_at"]) if row else None,
        "skipped_at": _iso(row["skipped_at"]) if row else None,
        "sources": have,
        "activation": act,
    }


@router.put("")
def put_onboarding(body: Answers, user: User = Depends(require_auth)):
    tracks = _clean_tracks(body.tracks)
    with get_db_context() as conn:
        existing = conn.execute("SELECT answered_at FROM onboarding WHERE user_id = %s",
                                (user.user_id,)).fetchone()
        wl = _waitlist_answers(conn, user.user_id)
        prefilled = wl is not None
        changed = bool(wl) and (
            sorted(wl["tracks"]) != sorted(tracks) or (body.ai and wl["ai"] != body.ai)
            or wl["has_blood_test"] != body.has_blood_test or wl["has_dna_file"] != body.has_dna_file
            or wl["has_wgs"] != body.has_wgs)
        conn.execute(
            """
            INSERT INTO onboarding (user_id, tracks, ai, has_blood_test, has_dna_file, has_wgs,
                                    prefilled, changed_from_waitlist, current_step, answered_at)
            VALUES (%s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (user_id) DO UPDATE SET
                tracks = EXCLUDED.tracks, ai = EXCLUDED.ai,
                has_blood_test = EXCLUDED.has_blood_test, has_dna_file = EXCLUDED.has_dna_file,
                has_wgs = EXCLUDED.has_wgs,
                changed_from_waitlist = EXCLUDED.changed_from_waitlist,
                current_step = COALESCE(EXCLUDED.current_step, onboarding.current_step),
                answered_at = COALESCE(onboarding.answered_at, now()),
                updated_at = now()
            """,
            (user.user_id, json.dumps(tracks), body.ai, body.has_blood_test, body.has_dna_file,
             body.has_wgs, prefilled, changed, body.current_step))
        conn.commit()
    first = not (existing and existing["answered_at"])
    if first:
        funnel.track(user.user_id, "onboarding_answered",
                     tracks_count=len([t for t in tracks if t != "nothing"]), ai=body.ai,
                     has_blood_test=body.has_blood_test, has_dna_file=body.has_dna_file,
                     has_wgs=body.has_wgs, prefilled=prefilled, changed_from_waitlist=changed)
    return get_onboarding(user)


class StepBody(BaseModel):
    step: str = Field(..., max_length=40)


@router.post("/step")
def step_done(body: StepBody, user: User = Depends(require_auth)):
    if body.step not in funnel.ONBOARDING_STEPS:
        raise HTTPException(422, "invalid_step")
    with get_db_context() as conn:
        conn.execute("INSERT INTO onboarding (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING",
                     (user.user_id,))
        row = conn.execute(
            "UPDATE onboarding SET steps_done = steps_done || %s::jsonb, current_step = %s, "
            "updated_at = now() WHERE user_id = %s AND NOT jsonb_exists(steps_done, %s) RETURNING user_id",
            (json.dumps([body.step]), body.step, user.user_id, body.step)).fetchone()
        conn.commit()
    if row:
        funnel.track(user.user_id, "onboarding_step_completed", step=body.step)
    return {"ok": True, "new": bool(row)}


def _finish(user: User, column: str, event: str):
    with get_db_context() as conn:
        conn.execute("INSERT INTO onboarding (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING",
                     (user.user_id,))
        # Steps only: steps_done also holds once-only markers
        # (funnel.FIRST_MARKERS), which aren't steps the person took here.
        row = conn.execute(
            f"UPDATE onboarding SET {column} = now(), updated_at = now() "
            f"WHERE user_id = %s AND completed_at IS NULL AND skipped_at IS NULL "
            f"RETURNING (SELECT count(*) FROM jsonb_array_elements_text(steps_done) s "
            f"WHERE s <> ALL(%s)) AS n",
            (user.user_id, sorted(funnel.FIRST_MARKERS))).fetchone()
        secs = funnel.seconds_since_signup(conn, user.user_id) if row else None
        conn.commit()
    if row:
        funnel.track(user.user_id, event, steps_done=int(row["n"] or 0),
                     seconds_since_signup=secs)
    return {"ok": True}


@router.post("/complete")
def complete(user: User = Depends(require_auth)):
    return _finish(user, "completed_at", "onboarding_completed")


@router.post("/skip")
def skip(user: User = Depends(require_auth)):
    return _finish(user, "skipped_at", "onboarding_skipped")


@router.get("/questions")
def questions(user: User = Depends(require_auth)):
    with get_db_context() as conn:
        have = available_sources(conn, user.user_id)
    return {**select_questions(have), "sources": have}


class FirstQuestion(BaseModel):
    question_id: str = Field(..., max_length=8)


FIRST_QUESTION_HINT = (
    "This is the person's first question in Autome. Answer in a few short "
    "paragraphs from their own data (read it with the Autome tools), citing the "
    "numbers you used. Facts only: no reassurance, no medical advice."
)


# Each run is a full Claude run with tools, for most people on the shared
# fallback (the user's subscription) and for operators in the shared session. A loop
# on this endpoint would spend both (security review, Oct 10): five a day per
# person, one at a time. In-process is enough: there is one app process.
FIRST_QUESTIONS_PER_DAY = 5
_first_q_runs: dict[int, list[datetime]] = {}
_first_q_running: set[int] = set()


def _first_question_allowed(user_id: int, now: datetime) -> bool:
    day_ago = now.timestamp() - 86400
    runs = [t for t in _first_q_runs.get(user_id, []) if t.timestamp() > day_ago]
    _first_q_runs[user_id] = runs
    return len(runs) < FIRST_QUESTIONS_PER_DAY


@router.post("/first-question")
async def first_question(body: FirstQuestion, user: User = Depends(require_auth)):
    q = QUESTIONS_BY_ID.get(body.question_id)
    if not q:
        raise HTTPException(404, "unknown_question")
    now = datetime.now(timezone.utc)
    if user.user_id in _first_q_running:
        raise HTTPException(429, "already_running")
    if not _first_question_allowed(user.user_id, now):
        raise HTTPException(429, "daily_limit")
    _first_q_running.add(user.user_id)
    try:
        result = await _run_first_question(q, user)
        # Only an answered run spends one of the day's five: asking before
        # Claude is connected (409) or while it's unavailable shouldn't lock
        # someone out for a day.
        _first_q_runs.setdefault(user.user_id, []).append(now)
        return result
    finally:
        _first_q_running.discard(user.user_id)


async def _run_first_question(q: dict, user: User):
    from ..services.claude_channel import (
        ClaudeBusy, ClaudeChannelError, ClaudeChannelUnavailable, ClaudeNotConnected,
        ask_claude, cap_buffered_timeout,
    )
    started = datetime.now(timezone.utc)
    try:
        answer = await ask_claude(q["text"], user_id=user.user_id, system_hint=FIRST_QUESTION_HINT,
                                  timeout_ms=cap_buffered_timeout(None), feature="onboarding")
    except ClaudeNotConnected as e:
        raise HTTPException(409, str(e))
    except ClaudeBusy as e:
        raise HTTPException(429, str(e))
    except ClaudeChannelUnavailable as e:
        raise HTTPException(503, str(e))
    except ClaudeChannelError as e:
        raise HTTPException(502, str(e))
    try:
        sources = activation.sources_since(user.user_id, started)
    except Exception:
        sources = []
    # Once per person, like the other firsts: marked in steps_done so
    # repeat asks don't inflate the funnel.
    with get_db_context() as conn:
        first = conn.execute(
            "UPDATE onboarding SET steps_done = steps_done || '[\"first_question\"]'::jsonb, "
            "updated_at = now() WHERE user_id = %s AND NOT jsonb_exists(steps_done, 'first_question') "
            "RETURNING user_id", (user.user_id,)).fetchone()
        has_row = first or conn.execute("SELECT 1 FROM onboarding WHERE user_id = %s",
                                        (user.user_id,)).fetchone()
        conn.commit()
    if first or not has_row:
        funnel.track(user.user_id, "first_question_asked",
                     question_id=q["id"], sources=sources)
    with get_db_context() as conn:
        act = activation.activation_state(conn, user.user_id)
    return {"question_id": q["id"], "question": q["text"], "answer": (answer or "").strip(),
            "sources": sources, "source_labels": [activation.SOURCE_LABELS.get(c, c) for c in sources],
            "activation": act}


@router.get("/ai-status")
def ai_status(user: User = Depends(require_auth)):
    """Which AI clients have connected (read this person's data), and whether
    the in-app Claude is available — their own, the shared fallback, or the
    operator's session."""
    with get_db_context() as conn:
        rows = conn.execute(
            "SELECT client, first_seen_at, last_seen_at FROM ai_clients WHERE user_id = %s "
            "ORDER BY first_seen_at", (user.user_id,)).fetchall()
        act = activation.activation_state(conn, user.user_id)
        # A completed MCP OAuth grant (Claude's or ChatGPT's): this person
        # approved a client that hasn't been revoked. A client that has read
        # their data counts too, for accounts connected before consents were
        # recorded per person.
        granted = conn.execute(
            "SELECT 1 FROM oauth_client_consents c JOIN oauth_clients o ON o.client_id = c.client_id "
            "WHERE c.user_id = %s AND o.revoked_at IS NULL LIMIT 1", (user.user_id,)).fetchone() is not None
    mcp_granted = granted or any(r["client"] != "in_app" for r in rows)
    in_app = False
    try:
        from ..services.claude_channel import is_operator_user
        if is_operator_user(user.user_id):
            in_app = True
        else:
            from ..services import claude_tenants
            in_app = bool(claude_tenants.status(user.user_id).get("connected"))
    except Exception:
        in_app = False
    return {"clients": [{"client": r["client"], "first_seen_at": _iso(r["first_seen_at"]),
                         "last_seen_at": _iso(r["last_seen_at"])} for r in rows],
            "in_app_available": in_app, "mcp_granted": mcp_granted, "activation": act}
