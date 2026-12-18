"""Mood questionnaires API router (PHQ-9 and GAD-7)."""

import json
import logging
from datetime import timedelta
from typing import Optional, List
from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel, Field, field_validator

from ..database import get_db_context
from ..auth.dependencies import require_auth, User
from ..utils.day import today_for

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/mood", tags=["mood"])


# PHQ-9 Questions (Patient Health Questionnaire-9)
PHQ9_QUESTIONS = [
    "Little interest or pleasure in doing things",
    "Feeling down, depressed, or hopeless",
    "Trouble falling or staying asleep, or sleeping too much",
    "Feeling tired or having little energy",
    "Poor appetite or overeating",
    "Feeling bad about yourself - or that you are a failure or have let yourself or your family down",
    "Trouble concentrating on things, such as reading the newspaper or watching television",
    "Moving or speaking so slowly that other people could have noticed. Or the opposite - being so fidgety or restless that you have been moving around a lot more than usual",
    "Thoughts that you would be better off dead, or of hurting yourself in some way",
]

# GAD-7 Questions (Generalized Anxiety Disorder-7)
GAD7_QUESTIONS = [
    "Feeling nervous, anxious, or on edge",
    "Not being able to stop or control worrying",
    "Worrying too much about different things",
    "Trouble relaxing",
    "Being so restless that it is hard to sit still",
    "Becoming easily annoyed or irritable",
    "Feeling afraid as if something awful might happen",
]

# ASRM — Altman Self-Rating Mania Scale (Altman 1997). 5 items, each with
# its own ordered 0-4 statement set. Used on a weekly recall, total 0-20,
# screening cutoff >=6.
ASRM_ITEMS = [
    {
        "prompt": "Mood (positive)",
        "options": [
            "I do not feel happier or more cheerful than usual.",
            "I occasionally feel happier or more cheerful than usual.",
            "I often feel happier or more cheerful than usual.",
            "I feel happier or more cheerful than usual most of the time.",
            "I feel happier or more cheerful than usual all of the time.",
        ],
    },
    {
        "prompt": "Self-confidence",
        "options": [
            "I do not feel more self-confident than usual.",
            "I occasionally feel more self-confident than usual.",
            "I often feel more self-confident than usual.",
            "I feel more self-confident than usual most of the time.",
            "I feel extremely self-confident all of the time.",
        ],
    },
    {
        "prompt": "Sleep",
        "options": [
            "I do not need less sleep than usual.",
            "I occasionally need less sleep than usual.",
            "I often need less sleep than usual.",
            "I frequently need less sleep than usual.",
            "I can go all day and night without any sleep and still not feel tired.",
        ],
    },
    {
        "prompt": "Speech",
        "options": [
            "I do not talk more than usual.",
            "I occasionally talk more than usual.",
            "I often talk more than usual.",
            "I frequently talk more than usual.",
            "I talk constantly and cannot be interrupted.",
        ],
    },
    {
        "prompt": "Activity / energy",
        "options": [
            "I have not been more active (socially, sexually, at work, home, or school) than usual.",
            "I have occasionally been more active than usual.",
            "I have often been more active than usual.",
            "I have frequently been more active than usual.",
            "I am constantly active or on the go all the time.",
        ],
    },
]
assert len(ASRM_ITEMS) == 5

# SHAPS — Snaith-Hamilton Pleasure Scale (Snaith 1995). 14 items asking
# about expected pleasure from familiar activities; user agrees/disagrees
# on a 4-point Likert (0=Strongly Agree, 3=Strongly Disagree). Higher
# continuous total (0-42) = more anhedonia. The canonical Snaith binary
# score is the count of items rated 2 or 3 (Disagree / Strongly Disagree);
# >=3 indicates anhedonia.
SHAPS_QUESTIONS = [
    "I would enjoy my favorite television or radio program.",
    "I would enjoy being with my family or close friends.",
    "I would find pleasure in my hobbies and pastimes.",
    "I would be able to enjoy my favorite meal.",
    "I would enjoy a warm bath or refreshing shower.",
    "I would find pleasure in the scent of flowers or the smell of a fresh sea breeze or freshly baked bread.",
    "I would enjoy seeing other people's smiling faces.",
    "I would enjoy looking smart when I have made an effort with my appearance.",
    "I would enjoy reading a book, magazine or newspaper.",
    "I would enjoy a cup of tea or coffee or my favorite drink.",
    "I would find pleasure in small things, e.g. a bright sunny day, a phone call from a friend.",
    "I would be able to enjoy a beautiful landscape or view.",
    "I would get pleasure from helping others.",
    "I would feel pleasure when I receive praise from other people.",
]
assert len(SHAPS_QUESTIONS) == 14

SHAPS_ANSWER_LABELS = [
    "Strongly Agree",
    "Agree",
    "Disagree",
    "Strongly Disagree",
]

# Score interpretations
PHQ9_SEVERITY = [
    (0, 4, "Minimal", "green"),
    (5, 9, "Mild", "yellow"),
    (10, 14, "Moderate", "orange"),
    (15, 19, "Moderately Severe", "red"),
    (20, 27, "Severe", "red"),
]

GAD7_SEVERITY = [
    (0, 4, "Minimal", "green"),
    (5, 9, "Mild", "yellow"),
    (10, 14, "Moderate", "orange"),
    (15, 21, "Severe", "red"),
]

# ASRM bands; the canonical screening cutoff is >=6.
ASRM_SEVERITY = [
    (0, 5, "Minimal", "green"),
    (6, 11, "Elevated", "orange"),
    (12, 20, "Marked", "red"),
]

# SHAPS continuous-score bands. The Snaith binary cutoff (>=3 items
# rated Disagree / Strongly Disagree) is exposed separately on each
# response.
SHAPS_SEVERITY = [
    (0, 7, "Minimal", "green"),
    (8, 15, "Mild", "yellow"),
    (16, 25, "Moderate", "orange"),
    (26, 42, "Marked", "red"),
]


class PHQ9Response(BaseModel):
    response_date: str
    q1: int = Field(..., ge=0, le=3)
    q2: int = Field(..., ge=0, le=3)
    q3: int = Field(..., ge=0, le=3)
    q4: int = Field(..., ge=0, le=3)
    q5: int = Field(..., ge=0, le=3)
    q6: int = Field(..., ge=0, le=3)
    q7: int = Field(..., ge=0, le=3)
    q8: int = Field(..., ge=0, le=3)
    q9: int = Field(..., ge=0, le=3)
    total_score: Optional[int] = None
    created_at: Optional[str] = None

    @field_validator('total_score', mode='before')
    @classmethod
    def calculate_total(cls, v, info):
        if v is not None:
            return v
        values = info.data
        return sum([
            values.get('q1', 0), values.get('q2', 0), values.get('q3', 0),
            values.get('q4', 0), values.get('q5', 0), values.get('q6', 0),
            values.get('q7', 0), values.get('q8', 0), values.get('q9', 0),
        ])


class GAD7Response(BaseModel):
    response_date: str
    q1: int = Field(..., ge=0, le=3)
    q2: int = Field(..., ge=0, le=3)
    q3: int = Field(..., ge=0, le=3)
    q4: int = Field(..., ge=0, le=3)
    q5: int = Field(..., ge=0, le=3)
    q6: int = Field(..., ge=0, le=3)
    q7: int = Field(..., ge=0, le=3)
    total_score: Optional[int] = None
    created_at: Optional[str] = None

    @field_validator('total_score', mode='before')
    @classmethod
    def calculate_total(cls, v, info):
        if v is not None:
            return v
        values = info.data
        return sum([
            values.get('q1', 0), values.get('q2', 0), values.get('q3', 0),
            values.get('q4', 0), values.get('q5', 0), values.get('q6', 0),
            values.get('q7', 0),
        ])


class PHQ9Create(BaseModel):
    q1: int = Field(..., ge=0, le=3)
    q2: int = Field(..., ge=0, le=3)
    q3: int = Field(..., ge=0, le=3)
    q4: int = Field(..., ge=0, le=3)
    q5: int = Field(..., ge=0, le=3)
    q6: int = Field(..., ge=0, le=3)
    q7: int = Field(..., ge=0, le=3)
    q8: int = Field(..., ge=0, le=3)
    q9: int = Field(..., ge=0, le=3)


class GAD7Create(BaseModel):
    q1: int = Field(..., ge=0, le=3)
    q2: int = Field(..., ge=0, le=3)
    q3: int = Field(..., ge=0, le=3)
    q4: int = Field(..., ge=0, le=3)
    q5: int = Field(..., ge=0, le=3)
    q6: int = Field(..., ge=0, le=3)
    q7: int = Field(..., ge=0, le=3)


_ASRM_LIKERT = Field(..., ge=0, le=4)


class ASRMResponse(BaseModel):
    response_date: str
    q1: int = _ASRM_LIKERT
    q2: int = _ASRM_LIKERT
    q3: int = _ASRM_LIKERT
    q4: int = _ASRM_LIKERT
    q5: int = _ASRM_LIKERT
    total_score: Optional[int] = None
    created_at: Optional[str] = None

    @field_validator("total_score", mode="before")
    @classmethod
    def calculate_total(cls, v, info):
        if v is not None:
            return v
        return sum(info.data.get(f"q{i}", 0) for i in range(1, 6))


class ASRMCreate(BaseModel):
    q1: int = _ASRM_LIKERT
    q2: int = _ASRM_LIKERT
    q3: int = _ASRM_LIKERT
    q4: int = _ASRM_LIKERT
    q5: int = _ASRM_LIKERT


_ASRM_FIELDS: tuple = tuple(f"q{i}" for i in range(1, 6))


def _asrm_row_to_response(row) -> "ASRMResponse":
    payload = {f: row[f] for f in _ASRM_FIELDS}
    return ASRMResponse(
        response_date=row["response_date"].isoformat(),
        total_score=row["total_score"],
        created_at=row["created_at"].isoformat() if row["created_at"] else None,
        **payload,
    )


_SHAPS_LIKERT = Field(..., ge=0, le=3)


class SHAPSResponse(BaseModel):
    response_date: str
    q1: int = _SHAPS_LIKERT; q2: int = _SHAPS_LIKERT; q3: int = _SHAPS_LIKERT
    q4: int = _SHAPS_LIKERT; q5: int = _SHAPS_LIKERT; q6: int = _SHAPS_LIKERT
    q7: int = _SHAPS_LIKERT; q8: int = _SHAPS_LIKERT; q9: int = _SHAPS_LIKERT
    q10: int = _SHAPS_LIKERT; q11: int = _SHAPS_LIKERT; q12: int = _SHAPS_LIKERT
    q13: int = _SHAPS_LIKERT; q14: int = _SHAPS_LIKERT
    total_score: Optional[int] = None   # continuous 0-42
    snaith_score: Optional[int] = None  # binary count 0-14
    created_at: Optional[str] = None

    @field_validator("total_score", mode="before")
    @classmethod
    def calculate_total(cls, v, info):
        if v is not None:
            return v
        return sum(info.data.get(f"q{i}", 0) for i in range(1, 15))

    @field_validator("snaith_score", mode="before")
    @classmethod
    def calculate_snaith(cls, v, info):
        if v is not None:
            return v
        return sum(
            1 for i in range(1, 15)
            if (info.data.get(f"q{i}", 0) or 0) >= 2
        )


class SHAPSCreate(BaseModel):
    q1: int = _SHAPS_LIKERT; q2: int = _SHAPS_LIKERT; q3: int = _SHAPS_LIKERT
    q4: int = _SHAPS_LIKERT; q5: int = _SHAPS_LIKERT; q6: int = _SHAPS_LIKERT
    q7: int = _SHAPS_LIKERT; q8: int = _SHAPS_LIKERT; q9: int = _SHAPS_LIKERT
    q10: int = _SHAPS_LIKERT; q11: int = _SHAPS_LIKERT; q12: int = _SHAPS_LIKERT
    q13: int = _SHAPS_LIKERT; q14: int = _SHAPS_LIKERT


_SHAPS_FIELDS: tuple = tuple(f"q{i}" for i in range(1, 15))


def _shaps_row_to_response(row) -> "SHAPSResponse":
    payload = {f: row[f] for f in _SHAPS_FIELDS}
    return SHAPSResponse(
        response_date=row["response_date"].isoformat(),
        total_score=row["total_score"],
        snaith_score=row["snaith_score"],
        created_at=row["created_at"].isoformat() if row["created_at"] else None,
        **payload,
    )


class MoodSummary(BaseModel):
    latest_phq9: Optional[PHQ9Response] = None
    latest_gad7: Optional[GAD7Response] = None
    latest_asrm: Optional[ASRMResponse] = None
    latest_shaps: Optional[SHAPSResponse] = None
    phq9_due: bool
    gad7_due: bool
    asrm_due: bool
    shaps_due: bool
    days_since_phq9: Optional[int] = None
    days_since_gad7: Optional[int] = None
    days_since_asrm: Optional[int] = None
    days_since_shaps: Optional[int] = None


class QuestionnaireMeta(BaseModel):
    name: str
    questions: List[str]
    severity_levels: List[dict]


# ============= PHQ-9 Endpoints =============

# ============= Drafts (HUD-303) =============

# (question count, highest answer value) per questionnaire. A draft older than
# 14 days is ignored and replaced: the instruments ask about the last two weeks.
_DRAFT_SHAPES = {"phq9": (9, 3), "gad7": (7, 3), "asrm": (5, 4), "shaps": (14, 3)}


def _clear_draft(conn, user_id: int, kind: str) -> None:
    conn.execute("DELETE FROM questionnaire_drafts WHERE user_id = %s AND kind = %s", (user_id, kind))


class DraftAnswer(BaseModel):
    index: int = Field(..., ge=0)
    value: int = Field(..., ge=0)


class DraftResponse(BaseModel):
    answers: List[int]  # -1 where unanswered


def _draft_shape(kind: str):
    shape = _DRAFT_SHAPES.get(kind)
    if shape is None:
        raise HTTPException(status_code=404, detail="Unknown questionnaire")
    return shape


def _draft_list(raw, count: int) -> List[int]:
    stored = raw if isinstance(raw, dict) else json.loads(raw or "{}")
    out = [-1] * count
    for key, value in stored.items():
        if key.isdigit() and int(key) < count and isinstance(value, int):
            out[int(key)] = value
    return out


@router.get("/draft/{kind}")
def get_draft(kind: str, user: User = Depends(require_auth)) -> DraftResponse:
    """The answers saved so far for an unsubmitted questionnaire."""
    count, _ = _draft_shape(kind)
    with get_db_context() as conn:
        row = conn.execute(
            "SELECT answers FROM questionnaire_drafts WHERE user_id = %s AND kind = %s "
            "AND updated_at >= now() - interval '14 days'",
            (user.user_id, kind)).fetchone()
        return DraftResponse(answers=_draft_list(row["answers"] if row else {}, count))


@router.put("/draft/{kind}")
def save_draft_answer(kind: str, body: DraftAnswer, user: User = Depends(require_auth)) -> DraftResponse:
    """Save one answer. Merges into the stored draft, so answers this call
    doesn't name are never touched."""
    count, top = _draft_shape(kind)
    if body.index >= count or body.value > top:
        raise HTTPException(status_code=422, detail="Answer out of range")
    with get_db_context() as conn:
        row = conn.execute("""
            INSERT INTO questionnaire_drafts (user_id, kind, answers)
            VALUES (%s, %s, jsonb_build_object(%s::text, %s::int))
            ON CONFLICT (user_id, kind) DO UPDATE SET
                answers = CASE WHEN questionnaire_drafts.updated_at < now() - interval '14 days'
                               THEN EXCLUDED.answers
                               ELSE questionnaire_drafts.answers || EXCLUDED.answers END,
                updated_at = now()
            RETURNING answers
        """, (user.user_id, kind, str(body.index), body.value)).fetchone()
        conn.commit()
        return DraftResponse(answers=_draft_list(row["answers"], count))


@router.get("/phq9/questions")
def get_phq9_questions() -> QuestionnaireMeta:
    """Get PHQ-9 questionnaire metadata."""
    return QuestionnaireMeta(
        name="PHQ-9 (Patient Health Questionnaire)",
        questions=PHQ9_QUESTIONS,
        severity_levels=[
            {"min": s[0], "max": s[1], "label": s[2], "color": s[3]}
            for s in PHQ9_SEVERITY
        ],
    )


@router.get("/phq9/latest")
def get_latest_phq9(user: User = Depends(require_auth)) -> Optional[PHQ9Response]:
    """Get the most recent PHQ-9 response."""
    with get_db_context() as conn:
        row = conn.execute("""
            SELECT response_date, q1, q2, q3, q4, q5, q6, q7, q8, q9, total_score, created_at
            FROM mood_phq9_responses
            WHERE user_id = %s
            ORDER BY response_date DESC
            LIMIT 1
        """, (user.user_id,)).fetchone()

        if not row:
            return None

        return PHQ9Response(
            response_date=row['response_date'].isoformat(),
            q1=row['q1'], q2=row['q2'], q3=row['q3'],
            q4=row['q4'], q5=row['q5'], q6=row['q6'],
            q7=row['q7'], q8=row['q8'], q9=row['q9'],
            total_score=row['total_score'],
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
        )


@router.get("/phq9/history")
def get_phq9_history(
    months: int = 12,
    user: User = Depends(require_auth)
) -> List[PHQ9Response]:
    """Get PHQ-9 response history."""
    with get_db_context() as conn:
        start_date = today_for(conn, user.user_id) - timedelta(days=months * 30)
        rows = conn.execute("""
            SELECT response_date, q1, q2, q3, q4, q5, q6, q7, q8, q9, total_score, created_at
            FROM mood_phq9_responses
            WHERE user_id = %s AND response_date >= %s
            ORDER BY response_date ASC
        """, (user.user_id, start_date)).fetchall()

        return [
            PHQ9Response(
                response_date=row['response_date'].isoformat(),
                q1=row['q1'], q2=row['q2'], q3=row['q3'],
                q4=row['q4'], q5=row['q5'], q6=row['q6'],
                q7=row['q7'], q8=row['q8'], q9=row['q9'],
                total_score=row['total_score'],
                created_at=row['created_at'].isoformat() if row['created_at'] else None,
            )
            for row in rows
        ]


@router.post("/phq9")
def submit_phq9(
    response: PHQ9Create,
    user: User = Depends(require_auth)
) -> PHQ9Response:
    """Submit a PHQ-9 response for today."""
    total_score = (
        response.q1 + response.q2 + response.q3 +
        response.q4 + response.q5 + response.q6 +
        response.q7 + response.q8 + response.q9
    )

    with get_db_context() as conn:
        today = today_for(conn, user.user_id)

        row = conn.execute("""
            INSERT INTO mood_phq9_responses
            (user_id, response_date, q1, q2, q3, q4, q5, q6, q7, q8, q9, total_score)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (user_id, response_date)
            DO UPDATE SET
                q1 = EXCLUDED.q1, q2 = EXCLUDED.q2, q3 = EXCLUDED.q3,
                q4 = EXCLUDED.q4, q5 = EXCLUDED.q5, q6 = EXCLUDED.q6,
                q7 = EXCLUDED.q7, q8 = EXCLUDED.q8, q9 = EXCLUDED.q9,
                total_score = EXCLUDED.total_score,
                updated_at = CURRENT_TIMESTAMP
            RETURNING response_date, q1, q2, q3, q4, q5, q6, q7, q8, q9, total_score, created_at
        """, (
            user.user_id, today,
            response.q1, response.q2, response.q3,
            response.q4, response.q5, response.q6,
            response.q7, response.q8, response.q9,
            total_score,
        )).fetchone()
        _clear_draft(conn, user.user_id, "phq9")
        conn.commit()

        return PHQ9Response(
            response_date=row['response_date'].isoformat(),
            q1=row['q1'], q2=row['q2'], q3=row['q3'],
            q4=row['q4'], q5=row['q5'], q6=row['q6'],
            q7=row['q7'], q8=row['q8'], q9=row['q9'],
            total_score=row['total_score'],
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
        )


# ============= GAD-7 Endpoints =============

@router.get("/gad7/questions")
def get_gad7_questions() -> QuestionnaireMeta:
    """Get GAD-7 questionnaire metadata."""
    return QuestionnaireMeta(
        name="GAD-7 (Generalized Anxiety Disorder)",
        questions=GAD7_QUESTIONS,
        severity_levels=[
            {"min": s[0], "max": s[1], "label": s[2], "color": s[3]}
            for s in GAD7_SEVERITY
        ],
    )


@router.get("/gad7/latest")
def get_latest_gad7(user: User = Depends(require_auth)) -> Optional[GAD7Response]:
    """Get the most recent GAD-7 response."""
    with get_db_context() as conn:
        row = conn.execute("""
            SELECT response_date, q1, q2, q3, q4, q5, q6, q7, total_score, created_at
            FROM mood_gad7_responses
            WHERE user_id = %s
            ORDER BY response_date DESC
            LIMIT 1
        """, (user.user_id,)).fetchone()

        if not row:
            return None

        return GAD7Response(
            response_date=row['response_date'].isoformat(),
            q1=row['q1'], q2=row['q2'], q3=row['q3'],
            q4=row['q4'], q5=row['q5'], q6=row['q6'],
            q7=row['q7'],
            total_score=row['total_score'],
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
        )


@router.get("/gad7/history")
def get_gad7_history(
    months: int = 12,
    user: User = Depends(require_auth)
) -> List[GAD7Response]:
    """Get GAD-7 response history."""
    with get_db_context() as conn:
        start_date = today_for(conn, user.user_id) - timedelta(days=months * 30)
        rows = conn.execute("""
            SELECT response_date, q1, q2, q3, q4, q5, q6, q7, total_score, created_at
            FROM mood_gad7_responses
            WHERE user_id = %s AND response_date >= %s
            ORDER BY response_date ASC
        """, (user.user_id, start_date)).fetchall()

        return [
            GAD7Response(
                response_date=row['response_date'].isoformat(),
                q1=row['q1'], q2=row['q2'], q3=row['q3'],
                q4=row['q4'], q5=row['q5'], q6=row['q6'],
                q7=row['q7'],
                total_score=row['total_score'],
                created_at=row['created_at'].isoformat() if row['created_at'] else None,
            )
            for row in rows
        ]


@router.post("/gad7")
def submit_gad7(
    response: GAD7Create,
    user: User = Depends(require_auth)
) -> GAD7Response:
    """Submit a GAD-7 response for today."""
    total_score = (
        response.q1 + response.q2 + response.q3 +
        response.q4 + response.q5 + response.q6 +
        response.q7
    )

    with get_db_context() as conn:
        today = today_for(conn, user.user_id)

        row = conn.execute("""
            INSERT INTO mood_gad7_responses
            (user_id, response_date, q1, q2, q3, q4, q5, q6, q7, total_score)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (user_id, response_date)
            DO UPDATE SET
                q1 = EXCLUDED.q1, q2 = EXCLUDED.q2, q3 = EXCLUDED.q3,
                q4 = EXCLUDED.q4, q5 = EXCLUDED.q5, q6 = EXCLUDED.q6,
                q7 = EXCLUDED.q7,
                total_score = EXCLUDED.total_score,
                updated_at = CURRENT_TIMESTAMP
            RETURNING response_date, q1, q2, q3, q4, q5, q6, q7, total_score, created_at
        """, (
            user.user_id, today,
            response.q1, response.q2, response.q3,
            response.q4, response.q5, response.q6,
            response.q7,
            total_score,
        )).fetchone()
        _clear_draft(conn, user.user_id, "gad7")
        conn.commit()

        return GAD7Response(
            response_date=row['response_date'].isoformat(),
            q1=row['q1'], q2=row['q2'], q3=row['q3'],
            q4=row['q4'], q5=row['q5'], q6=row['q6'],
            q7=row['q7'],
            total_score=row['total_score'],
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
        )


# ============= ASRM Endpoints =============


class ASRMItem(BaseModel):
    prompt: str
    options: List[str]


class ASRMMeta(BaseModel):
    name: str
    items: List[ASRMItem]
    severity_levels: List[dict]


@router.get("/asrm/questions")
def get_asrm_questions() -> ASRMMeta:
    """ASRM has per-item statement labels rather than a single shared
    options list; expose that richer shape so the form can render each
    item's statements verbatim."""
    return ASRMMeta(
        name="ASRM (Altman Self-Rating Mania Scale, last 7 days)",
        items=[ASRMItem(prompt=i["prompt"], options=i["options"]) for i in ASRM_ITEMS],
        severity_levels=[
            {"min": s[0], "max": s[1], "label": s[2], "color": s[3]}
            for s in ASRM_SEVERITY
        ],
    )


@router.get("/asrm/latest")
def get_latest_asrm(user: User = Depends(require_auth)) -> Optional[ASRMResponse]:
    cols = ", ".join(_ASRM_FIELDS)
    with get_db_context() as conn:
        row = conn.execute(f"""
            SELECT response_date, {cols}, total_score, created_at
            FROM mood_asrm_responses
            WHERE user_id = %s
            ORDER BY response_date DESC
            LIMIT 1
        """, (user.user_id,)).fetchone()
        if not row:
            return None
        return _asrm_row_to_response(row)


@router.get("/asrm/history")
def get_asrm_history(
    months: int = 12,
    user: User = Depends(require_auth)
) -> List[ASRMResponse]:
    cols = ", ".join(_ASRM_FIELDS)
    with get_db_context() as conn:
        start_date = today_for(conn, user.user_id) - timedelta(days=months * 30)
        rows = conn.execute(f"""
            SELECT response_date, {cols}, total_score, created_at
            FROM mood_asrm_responses
            WHERE user_id = %s AND response_date >= %s
            ORDER BY response_date ASC
        """, (user.user_id, start_date)).fetchall()
        return [_asrm_row_to_response(r) for r in rows]


@router.post("/asrm")
def submit_asrm(
    response: ASRMCreate,
    user: User = Depends(require_auth)
) -> ASRMResponse:
    answers = [getattr(response, f) for f in _ASRM_FIELDS]
    total_score = sum(answers)
    cols = ", ".join(_ASRM_FIELDS)
    placeholders = ", ".join(["%s"] * len(_ASRM_FIELDS))
    conflict_updates = ", ".join(f"{f} = EXCLUDED.{f}" for f in _ASRM_FIELDS)

    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        row = conn.execute(f"""
            INSERT INTO mood_asrm_responses
            (user_id, response_date, {cols}, total_score)
            VALUES (%s, %s, {placeholders}, %s)
            ON CONFLICT (user_id, response_date)
            DO UPDATE SET
                {conflict_updates},
                total_score = EXCLUDED.total_score,
                updated_at = CURRENT_TIMESTAMP
            RETURNING response_date, {cols}, total_score, created_at
        """, (user.user_id, today, *answers, total_score)).fetchone()
        _clear_draft(conn, user.user_id, "asrm")
        conn.commit()
        return _asrm_row_to_response(row)


# ============= SHAPS Endpoints =============


class SHAPSMeta(BaseModel):
    name: str
    questions: List[str]
    answer_labels: List[str]
    severity_levels: List[dict]
    snaith_cutoff: int = 3


@router.get("/shaps/questions")
def get_shaps_questions() -> SHAPSMeta:
    return SHAPSMeta(
        name="SHAPS (Snaith-Hamilton Pleasure Scale, last 7 days)",
        questions=SHAPS_QUESTIONS,
        answer_labels=SHAPS_ANSWER_LABELS,
        severity_levels=[
            {"min": s[0], "max": s[1], "label": s[2], "color": s[3]}
            for s in SHAPS_SEVERITY
        ],
    )


@router.get("/shaps/latest")
def get_latest_shaps(user: User = Depends(require_auth)) -> Optional[SHAPSResponse]:
    cols = ", ".join(_SHAPS_FIELDS)
    with get_db_context() as conn:
        row = conn.execute(f"""
            SELECT response_date, {cols}, total_score, snaith_score, created_at
            FROM mood_shaps_responses
            WHERE user_id = %s
            ORDER BY response_date DESC
            LIMIT 1
        """, (user.user_id,)).fetchone()
        if not row:
            return None
        return _shaps_row_to_response(row)


@router.get("/shaps/history")
def get_shaps_history(
    months: int = 12,
    user: User = Depends(require_auth)
) -> List[SHAPSResponse]:
    cols = ", ".join(_SHAPS_FIELDS)
    with get_db_context() as conn:
        start_date = today_for(conn, user.user_id) - timedelta(days=months * 30)
        rows = conn.execute(f"""
            SELECT response_date, {cols}, total_score, snaith_score, created_at
            FROM mood_shaps_responses
            WHERE user_id = %s AND response_date >= %s
            ORDER BY response_date ASC
        """, (user.user_id, start_date)).fetchall()
        return [_shaps_row_to_response(r) for r in rows]


@router.post("/shaps")
def submit_shaps(
    response: SHAPSCreate,
    user: User = Depends(require_auth)
) -> SHAPSResponse:
    answers = [getattr(response, f) for f in _SHAPS_FIELDS]
    total_score = sum(answers)
    snaith_score = sum(1 for a in answers if a >= 2)
    cols = ", ".join(_SHAPS_FIELDS)
    placeholders = ", ".join(["%s"] * len(_SHAPS_FIELDS))
    conflict_updates = ", ".join(f"{f} = EXCLUDED.{f}" for f in _SHAPS_FIELDS)

    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        row = conn.execute(f"""
            INSERT INTO mood_shaps_responses
            (user_id, response_date, {cols}, total_score, snaith_score)
            VALUES (%s, %s, {placeholders}, %s, %s)
            ON CONFLICT (user_id, response_date)
            DO UPDATE SET
                {conflict_updates},
                total_score = EXCLUDED.total_score,
                snaith_score = EXCLUDED.snaith_score,
                updated_at = CURRENT_TIMESTAMP
            RETURNING response_date, {cols}, total_score, snaith_score, created_at
        """, (user.user_id, today, *answers, total_score, snaith_score)).fetchone()
        _clear_draft(conn, user.user_id, "shaps")
        conn.commit()
        return _shaps_row_to_response(row)


# ============= Summary Endpoint =============

@router.get("/summary")
def get_mood_summary(user: User = Depends(require_auth)) -> MoodSummary:
    """Get mood questionnaire summary including whether assessments are due.
    PHQ-9 and GAD-7 are bi-weekly (>14d since last → due); ASRM and SHAPS
    are weekly (>7d → due)."""
    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        biweekly_cutoff = today - timedelta(days=14)
        weekly_cutoff = today - timedelta(days=7)

        # Get latest PHQ-9
        phq9_row = conn.execute("""
            SELECT response_date, q1, q2, q3, q4, q5, q6, q7, q8, q9, total_score, created_at
            FROM mood_phq9_responses
            WHERE user_id = %s
            ORDER BY response_date DESC
            LIMIT 1
        """, (user.user_id,)).fetchone()

        # Get latest GAD-7
        gad7_row = conn.execute("""
            SELECT response_date, q1, q2, q3, q4, q5, q6, q7, total_score, created_at
            FROM mood_gad7_responses
            WHERE user_id = %s
            ORDER BY response_date DESC
            LIMIT 1
        """, (user.user_id,)).fetchone()

        # Get latest ASRM
        asrm_cols = ", ".join(_ASRM_FIELDS)
        asrm_row = conn.execute(f"""
            SELECT response_date, {asrm_cols}, total_score, created_at
            FROM mood_asrm_responses
            WHERE user_id = %s
            ORDER BY response_date DESC
            LIMIT 1
        """, (user.user_id,)).fetchone()

        # Get latest SHAPS
        shaps_cols = ", ".join(_SHAPS_FIELDS)
        shaps_row = conn.execute(f"""
            SELECT response_date, {shaps_cols}, total_score, snaith_score, created_at
            FROM mood_shaps_responses
            WHERE user_id = %s
            ORDER BY response_date DESC
            LIMIT 1
        """, (user.user_id,)).fetchone()

        latest_phq9 = None
        phq9_due = True
        days_since_phq9 = None

        if phq9_row:
            latest_phq9 = PHQ9Response(
                response_date=phq9_row['response_date'].isoformat(),
                q1=phq9_row['q1'], q2=phq9_row['q2'], q3=phq9_row['q3'],
                q4=phq9_row['q4'], q5=phq9_row['q5'], q6=phq9_row['q6'],
                q7=phq9_row['q7'], q8=phq9_row['q8'], q9=phq9_row['q9'],
                total_score=phq9_row['total_score'],
                created_at=phq9_row['created_at'].isoformat() if phq9_row['created_at'] else None,
            )
            days_since_phq9 = (today - phq9_row['response_date']).days
            phq9_due = phq9_row['response_date'] < biweekly_cutoff

        latest_gad7 = None
        gad7_due = True
        days_since_gad7 = None

        if gad7_row:
            latest_gad7 = GAD7Response(
                response_date=gad7_row['response_date'].isoformat(),
                q1=gad7_row['q1'], q2=gad7_row['q2'], q3=gad7_row['q3'],
                q4=gad7_row['q4'], q5=gad7_row['q5'], q6=gad7_row['q6'],
                q7=gad7_row['q7'],
                total_score=gad7_row['total_score'],
                created_at=gad7_row['created_at'].isoformat() if gad7_row['created_at'] else None,
            )
            days_since_gad7 = (today - gad7_row['response_date']).days
            gad7_due = gad7_row['response_date'] < biweekly_cutoff

        latest_asrm = None
        asrm_due = True
        days_since_asrm = None

        if asrm_row:
            latest_asrm = _asrm_row_to_response(asrm_row)
            days_since_asrm = (today - asrm_row['response_date']).days
            asrm_due = asrm_row['response_date'] < weekly_cutoff

        latest_shaps = None
        shaps_due = True
        days_since_shaps = None

        if shaps_row:
            latest_shaps = _shaps_row_to_response(shaps_row)
            days_since_shaps = (today - shaps_row['response_date']).days
            shaps_due = shaps_row['response_date'] < biweekly_cutoff

        return MoodSummary(
            latest_phq9=latest_phq9,
            latest_gad7=latest_gad7,
            latest_asrm=latest_asrm,
            latest_shaps=latest_shaps,
            phq9_due=phq9_due,
            gad7_due=gad7_due,
            asrm_due=asrm_due,
            shaps_due=shaps_due,
            days_since_phq9=days_since_phq9,
            days_since_gad7=days_since_gad7,
            days_since_asrm=days_since_asrm,
            days_since_shaps=days_since_shaps,
        )


# ─── Apple Health "State of Mind" (imported) ──────────────────────

class StateOfMindSample(BaseModel):
    uuid: str
    recorded_at: str               # ISO-8601
    kind: Optional[str] = None     # "momentaryEmotion" | "dailyMood"
    valence: Optional[float] = None  # −1..+1
    valence_classification: Optional[str] = None
    labels: Optional[List[int]] = None


class StateOfMindImport(BaseModel):
    samples: List[StateOfMindSample]


@router.post("/state-of-mind/import")
def import_state_of_mind(body: StateOfMindImport, user: User = Depends(require_auth)):
    """Bulk-import Apple Health State of Mind samples. Idempotent — deduped
    on the HealthKit sample uuid, so re-imports just skip what's there.
    Returns the number inserted and the latest recorded_at seen (a cursor
    the app can use for incremental imports)."""
    inserted = 0
    latest: Optional[str] = None
    with get_db_context() as conn:
        for s in body.samples:
            if not s.uuid or not s.recorded_at:
                continue
            if latest is None or s.recorded_at > latest:
                latest = s.recorded_at
            cur = conn.execute(
                """
                INSERT INTO mood_state_of_mind
                    (user_id, hk_uuid, recorded_at, kind, valence,
                     valence_classification, labels)
                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
                ON CONFLICT (user_id, hk_uuid) DO NOTHING
                """,
                (user.user_id, s.uuid, s.recorded_at, s.kind, s.valence,
                 s.valence_classification, json.dumps(s.labels or [])),
            )
            if cur.rowcount:
                inserted += 1
        conn.commit()
    logger.info("state-of-mind import: user %s received=%d inserted=%d",
                user.user_id, len(body.samples), inserted)
    return {"inserted": inserted, "latest_recorded_at": latest}


@router.get("/export/assessments")
def assessments_for_export(
    since: Optional[str] = Query(None, description="ISO date; only rows on or after it"),
    user: User = Depends(require_auth),
):
    """PHQ-9 and GAD-7 responses, shaped for writing into Apple Health.

    The other direction of the sync. Apple gained native scored-assessment
    types in iOS 18 (HKPHQ9Assessment, HKGAD7Assessment) whose per-question
    scale is 0-3 — exactly how these are stored here, so this is a
    one-to-one transfer rather than a mapping onto something adjacent.

    ASRM and SHAPS are deliberately absent: Apple has no type for them, and
    the honest options are to skip them or to invent a State of Mind valence
    from a clinical score, which would be making data up.
    """
    out = []
    with get_db_context() as conn:
        for kind, table, qs in (
            ("phq9", "mood_phq9_responses", 9),
            ("gad7", "mood_gad7_responses", 7),
        ):
            cols = ", ".join(f"q{i}" for i in range(1, qs + 1))
            sql = (f"SELECT id, response_date::text AS response_date, {cols}, total_score "
                   f"FROM {table} WHERE user_id = %s")
            params = [user.user_id]
            if since:
                sql += " AND response_date >= %s::date"
                params.append(since)
            sql += " ORDER BY response_date"
            for r in conn.execute(sql, params).fetchall():
                answers = [r[f"q{i}"] for i in range(1, qs + 1)]
                # A partially answered questionnaire can't be written as a
                # scored assessment; Apple requires every answer.
                if any(a is None for a in answers):
                    continue
                out.append({
                    # Stable across re-exports, so the device can skip what it
                    # already wrote — the same trick the workout sync uses.
                    "export_id": f"{kind}-{r['id']}",
                    "kind": kind,
                    "date": r["response_date"],
                    "answers": [int(a) for a in answers],
                    "total_score": r["total_score"],
                })
    return {"assessments": out, "count": len(out)}


@router.get("/state-of-mind/daily")
def state_of_mind_daily(
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    user: User = Depends(require_auth),
):
    """Per-day mean valence (−1..+1) and sample count, for charting."""
    where = ["user_id = %s"]
    params: list = [user.user_id]
    if start_date:
        where.append("recorded_at >= %s")
        params.append(start_date)
    if end_date:
        where.append("recorded_at <= %s")
        params.append(end_date + " 23:59:59")
    with get_db_context() as conn:
        rows = conn.execute(
            f"""
            SELECT to_char(recorded_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') AS day,
                   AVG(valence) AS avg_valence,
                   COUNT(*) AS n
            FROM mood_state_of_mind
            WHERE {' AND '.join(where)} AND valence IS NOT NULL
            GROUP BY day
            ORDER BY day
            """,
            params,
        ).fetchall()
    return [
        {"day": r["day"], "avg_valence": float(r["avg_valence"]), "count": int(r["n"])}
        for r in rows
    ]
