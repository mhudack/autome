"""Personal health history API router."""

from typing import Optional, List
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel

from ..database import get_db_context
from ..auth.dependencies import require_auth, User

router = APIRouter(prefix="/api/health-history", tags=["health-history"])


# =============================================================================
# PROFILE MODELS
# =============================================================================

class ProfileUpdate(BaseModel):
    date_of_birth: Optional[str] = None  # ISO format YYYY-MM-DD
    height_cm: Optional[float] = None
    education: Optional[str] = None  # measured attainment, e.g. "left school at 16"
    website: Optional[str] = None


class ProfileResponse(BaseModel):
    date_of_birth: Optional[str]
    height_cm: Optional[float] = None
    education: Optional[str] = None
    website: Optional[str] = None


# =============================================================================
# PROFILE ENDPOINTS
# =============================================================================

@router.get("/profile")
def get_profile(user: User = Depends(require_auth)) -> ProfileResponse:
    """Get user profile (date of birth, height, education, website)."""
    with get_db_context() as conn:
        cursor = conn.execute("""
            SELECT date_of_birth, height_cm, education, website FROM user_profile WHERE user_id = %s
        """, (user.user_id,))
        row = cursor.fetchone()

        return ProfileResponse(
            date_of_birth=row['date_of_birth'].isoformat() if row and row['date_of_birth'] else None,
            height_cm=float(row['height_cm']) if row and row['height_cm'] is not None else None,
            education=row['education'] if row else None,
            website=row['website'] if row else None,
        )


@router.put("/profile")
def update_profile(
    profile: ProfileUpdate,
    user: User = Depends(require_auth)
) -> ProfileResponse:
    """Update user profile."""
    with get_db_context() as conn:
        from datetime import date as date_type
        dob = date_type.fromisoformat(profile.date_of_birth) if profile.date_of_birth else None

        # Partial update: a form that only knows about one field must not
        # null the other, so absent fields keep their stored value.
        conn.execute("""
            INSERT INTO user_profile (user_id, date_of_birth, height_cm, education, website)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (user_id)
            DO UPDATE SET
                date_of_birth = COALESCE(EXCLUDED.date_of_birth, user_profile.date_of_birth),
                height_cm = COALESCE(EXCLUDED.height_cm, user_profile.height_cm),
                education = COALESCE(EXCLUDED.education, user_profile.education),
                website = COALESCE(EXCLUDED.website, user_profile.website),
                updated_at = CURRENT_TIMESTAMP
        """, (user.user_id, dob, profile.height_cm, profile.education, profile.website))
        conn.commit()

        cursor = conn.execute("""
            SELECT date_of_birth, height_cm, education, website FROM user_profile WHERE user_id = %s
        """, (user.user_id,))
        row = cursor.fetchone()
        return ProfileResponse(
            date_of_birth=row['date_of_birth'].isoformat() if row['date_of_birth'] else None,
            height_cm=float(row['height_cm']) if row['height_cm'] is not None else None,
            education=row['education'],
            website=row['website'],
        )


# =============================================================================
# MODELS
# =============================================================================

# Family Medical History
class FamilyConditionCreate(BaseModel):
    relation: str  # mother, father, maternal_grandmother, paternal_grandfather, sibling, etc.
    condition: str
    age_of_onset: Optional[int] = None
    notes: Optional[str] = None


class FamilyConditionUpdate(BaseModel):
    relation: Optional[str] = None
    condition: Optional[str] = None
    age_of_onset: Optional[int] = None
    notes: Optional[str] = None


class FamilyConditionResponse(BaseModel):
    id: int
    relation: str
    condition: str
    age_of_onset: Optional[int]
    notes: Optional[str]
    created_at: str


# Personal Medical History
class PersonalConditionCreate(BaseModel):
    condition: str
    diagnosed_year: Optional[int] = None
    status: str = "active"  # active, resolved, managed
    treatment: Optional[str] = None
    notes: Optional[str] = None


class PersonalConditionUpdate(BaseModel):
    condition: Optional[str] = None
    diagnosed_year: Optional[int] = None
    status: Optional[str] = None
    treatment: Optional[str] = None
    notes: Optional[str] = None


class PersonalConditionResponse(BaseModel):
    id: int
    condition: str
    diagnosed_year: Optional[int]
    status: str
    treatment: Optional[str]
    notes: Optional[str]
    created_at: str


# Health Questionnaire
class QuestionnaireAnswer(BaseModel):
    question_key: str
    answer: str  # yes, no, or specific value
    details: Optional[str] = None


class QuestionnaireResponse(BaseModel):
    question_key: str
    answer: str
    details: Optional[str]


# Health Notes
class HealthNoteCreate(BaseModel):
    note_type: str = "general"  # general, allergy, surgery, medication, lifestyle
    title: Optional[str] = None
    content: str
    date: Optional[str] = None  # ISO format


class HealthNoteUpdate(BaseModel):
    note_type: Optional[str] = None
    title: Optional[str] = None
    content: Optional[str] = None
    date: Optional[str] = None


class HealthNoteResponse(BaseModel):
    id: int
    note_type: str
    title: Optional[str]
    content: str
    date: Optional[str]
    created_at: str


# =============================================================================
# FAMILY MEDICAL HISTORY ENDPOINTS
# =============================================================================

@router.get("/family")
def list_family_conditions(user: User = Depends(require_auth)) -> List[FamilyConditionResponse]:
    """List all family medical conditions."""
    with get_db_context() as conn:
        cursor = conn.execute("""
            SELECT id, relation, condition, age_of_onset, notes, created_at
            FROM family_medical_history
            WHERE user_id = %s
            ORDER BY relation, condition
        """, (user.user_id,))

        return [
            FamilyConditionResponse(
                id=row['id'],
                relation=row['relation'],
                condition=row['condition'],
                age_of_onset=row['age_of_onset'],
                notes=row['notes'],
                created_at=row['created_at'].isoformat() if row['created_at'] else None,
            )
            for row in cursor.fetchall()
        ]


@router.post("/family")
def create_family_condition(
    condition: FamilyConditionCreate,
    user: User = Depends(require_auth)
) -> FamilyConditionResponse:
    """Add a family medical condition."""
    with get_db_context() as conn:
        cursor = conn.execute("""
            INSERT INTO family_medical_history (user_id, relation, condition, age_of_onset, notes)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id, created_at
        """, (user.user_id, condition.relation, condition.condition, condition.age_of_onset, condition.notes))

        row = cursor.fetchone()
        conn.commit()

        return FamilyConditionResponse(
            id=row['id'],
            relation=condition.relation,
            condition=condition.condition,
            age_of_onset=condition.age_of_onset,
            notes=condition.notes,
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
        )


@router.put("/family/{condition_id}")
def update_family_condition(
    condition_id: int,
    condition: FamilyConditionUpdate,
    user: User = Depends(require_auth)
) -> FamilyConditionResponse:
    """Update a family medical condition."""
    with get_db_context() as conn:
        # Verify ownership
        cursor = conn.execute(
            "SELECT id FROM family_medical_history WHERE id = %s AND user_id = %s",
            (condition_id, user.user_id)
        )
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Condition not found")

        # Build update
        updates = []
        params = []
        update_data = condition.model_dump(exclude_unset=True)

        for field, value in update_data.items():
            updates.append(f"{field} = %s")
            params.append(value)

        if updates:
            updates.append("updated_at = CURRENT_TIMESTAMP")
            params.append(condition_id)
            conn.execute(
                f"UPDATE family_medical_history SET {', '.join(updates)} WHERE id = %s",
                params
            )
            conn.commit()

        # Fetch updated
        cursor = conn.execute("""
            SELECT id, relation, condition, age_of_onset, notes, created_at
            FROM family_medical_history WHERE id = %s
        """, (condition_id,))
        row = cursor.fetchone()

        return FamilyConditionResponse(
            id=row['id'],
            relation=row['relation'],
            condition=row['condition'],
            age_of_onset=row['age_of_onset'],
            notes=row['notes'],
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
        )


@router.delete("/family/{condition_id}")
def delete_family_condition(condition_id: int, user: User = Depends(require_auth)):
    """Delete a family medical condition."""
    with get_db_context() as conn:
        cursor = conn.execute(
            "DELETE FROM family_medical_history WHERE id = %s AND user_id = %s RETURNING id",
            (condition_id, user.user_id)
        )
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Condition not found")
        conn.commit()
        return {"status": "deleted"}


# =============================================================================
# PERSONAL MEDICAL HISTORY ENDPOINTS
# =============================================================================

@router.get("/personal")
def list_personal_conditions(user: User = Depends(require_auth)) -> List[PersonalConditionResponse]:
    """List all personal medical conditions."""
    with get_db_context() as conn:
        cursor = conn.execute("""
            SELECT id, condition, diagnosed_year, status, treatment, notes, created_at
            FROM personal_medical_history
            WHERE user_id = %s
            ORDER BY status, condition
        """, (user.user_id,))

        return [
            PersonalConditionResponse(
                id=row['id'],
                condition=row['condition'],
                diagnosed_year=row['diagnosed_year'],
                status=row['status'],
                treatment=row['treatment'],
                notes=row['notes'],
                created_at=row['created_at'].isoformat() if row['created_at'] else None,
            )
            for row in cursor.fetchall()
        ]


@router.post("/personal")
def create_personal_condition(
    condition: PersonalConditionCreate,
    user: User = Depends(require_auth)
) -> PersonalConditionResponse:
    """Add a personal medical condition."""
    with get_db_context() as conn:
        cursor = conn.execute("""
            INSERT INTO personal_medical_history (user_id, condition, diagnosed_year, status, treatment, notes)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id, created_at
        """, (user.user_id, condition.condition, condition.diagnosed_year, condition.status, condition.treatment, condition.notes))

        row = cursor.fetchone()
        conn.commit()

        return PersonalConditionResponse(
            id=row['id'],
            condition=condition.condition,
            diagnosed_year=condition.diagnosed_year,
            status=condition.status,
            treatment=condition.treatment,
            notes=condition.notes,
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
        )


@router.put("/personal/{condition_id}")
def update_personal_condition(
    condition_id: int,
    condition: PersonalConditionUpdate,
    user: User = Depends(require_auth)
) -> PersonalConditionResponse:
    """Update a personal medical condition."""
    with get_db_context() as conn:
        cursor = conn.execute(
            "SELECT id FROM personal_medical_history WHERE id = %s AND user_id = %s",
            (condition_id, user.user_id)
        )
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Condition not found")

        updates = []
        params = []
        update_data = condition.model_dump(exclude_unset=True)

        for field, value in update_data.items():
            updates.append(f"{field} = %s")
            params.append(value)

        if updates:
            updates.append("updated_at = CURRENT_TIMESTAMP")
            params.append(condition_id)
            conn.execute(
                f"UPDATE personal_medical_history SET {', '.join(updates)} WHERE id = %s",
                params
            )
            conn.commit()

        cursor = conn.execute("""
            SELECT id, condition, diagnosed_year, status, treatment, notes, created_at
            FROM personal_medical_history WHERE id = %s
        """, (condition_id,))
        row = cursor.fetchone()

        return PersonalConditionResponse(
            id=row['id'],
            condition=row['condition'],
            diagnosed_year=row['diagnosed_year'],
            status=row['status'],
            treatment=row['treatment'],
            notes=row['notes'],
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
        )


@router.delete("/personal/{condition_id}")
def delete_personal_condition(condition_id: int, user: User = Depends(require_auth)):
    """Delete a personal medical condition."""
    with get_db_context() as conn:
        cursor = conn.execute(
            "DELETE FROM personal_medical_history WHERE id = %s AND user_id = %s RETURNING id",
            (condition_id, user.user_id)
        )
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Condition not found")
        conn.commit()
        return {"status": "deleted"}


# =============================================================================
# HEALTH QUESTIONNAIRE ENDPOINTS
# =============================================================================

@router.get("/questionnaire")
def get_questionnaire(user: User = Depends(require_auth)) -> List[QuestionnaireResponse]:
    """Get all questionnaire responses."""
    with get_db_context() as conn:
        cursor = conn.execute("""
            SELECT question_key, answer, details
            FROM health_questionnaire
            WHERE user_id = %s
            ORDER BY question_key
        """, (user.user_id,))

        return [
            QuestionnaireResponse(
                question_key=row['question_key'],
                answer=row['answer'],
                details=row['details'],
            )
            for row in cursor.fetchall()
        ]


@router.post("/questionnaire")
def save_questionnaire_answers(
    answers: List[QuestionnaireAnswer],
    user: User = Depends(require_auth)
) -> List[QuestionnaireResponse]:
    """Save or update questionnaire answers (upsert)."""
    with get_db_context() as conn:
        for answer in answers:
            conn.execute("""
                INSERT INTO health_questionnaire (user_id, question_key, answer, details)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (user_id, question_key)
                DO UPDATE SET answer = EXCLUDED.answer, details = EXCLUDED.details, updated_at = CURRENT_TIMESTAMP
            """, (user.user_id, answer.question_key, answer.answer, answer.details))
        conn.commit()

        # Return all answers
        cursor = conn.execute("""
            SELECT question_key, answer, details
            FROM health_questionnaire
            WHERE user_id = %s
            ORDER BY question_key
        """, (user.user_id,))

        return [
            QuestionnaireResponse(
                question_key=row['question_key'],
                answer=row['answer'],
                details=row['details'],
            )
            for row in cursor.fetchall()
        ]


# =============================================================================
# HEALTH NOTES ENDPOINTS
# =============================================================================

@router.get("/notes")
def list_health_notes(
    note_type: Optional[str] = None,
    user: User = Depends(require_auth)
) -> List[HealthNoteResponse]:
    """List health notes, optionally filtered by type."""
    with get_db_context() as conn:
        query = """
            SELECT id, note_type, title, content, date, created_at
            FROM health_notes
            WHERE user_id = %s
        """
        params = [user.user_id]

        if note_type:
            query += " AND note_type = %s"
            params.append(note_type)

        query += " ORDER BY COALESCE(date, created_at::date) DESC, created_at DESC"

        cursor = conn.execute(query, params)

        return [
            HealthNoteResponse(
                id=row['id'],
                note_type=row['note_type'],
                title=row['title'],
                content=row['content'],
                date=row['date'].isoformat() if row['date'] else None,
                created_at=row['created_at'].isoformat() if row['created_at'] else None,
            )
            for row in cursor.fetchall()
        ]


@router.post("/notes")
def create_health_note(
    note: HealthNoteCreate,
    user: User = Depends(require_auth)
) -> HealthNoteResponse:
    """Create a health note."""
    with get_db_context() as conn:
        from datetime import date as date_type
        note_date = date_type.fromisoformat(note.date) if note.date else None

        cursor = conn.execute("""
            INSERT INTO health_notes (user_id, note_type, title, content, date)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id, created_at
        """, (user.user_id, note.note_type, note.title, note.content, note_date))

        row = cursor.fetchone()
        conn.commit()

        return HealthNoteResponse(
            id=row['id'],
            note_type=note.note_type,
            title=note.title,
            content=note.content,
            date=note.date,
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
        )


@router.put("/notes/{note_id}")
def update_health_note(
    note_id: int,
    note: HealthNoteUpdate,
    user: User = Depends(require_auth)
) -> HealthNoteResponse:
    """Update a health note."""
    with get_db_context() as conn:
        cursor = conn.execute(
            "SELECT id FROM health_notes WHERE id = %s AND user_id = %s",
            (note_id, user.user_id)
        )
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Note not found")

        updates = []
        params = []
        update_data = note.model_dump(exclude_unset=True)

        for field, value in update_data.items():
            if field == 'date' and value is not None:
                from datetime import date as date_type
                value = date_type.fromisoformat(value) if value else None
            updates.append(f"{field} = %s")
            params.append(value)

        if updates:
            updates.append("updated_at = CURRENT_TIMESTAMP")
            params.append(note_id)
            conn.execute(
                f"UPDATE health_notes SET {', '.join(updates)} WHERE id = %s",
                params
            )
            conn.commit()

        cursor = conn.execute("""
            SELECT id, note_type, title, content, date, created_at
            FROM health_notes WHERE id = %s
        """, (note_id,))
        row = cursor.fetchone()

        return HealthNoteResponse(
            id=row['id'],
            note_type=row['note_type'],
            title=row['title'],
            content=row['content'],
            date=row['date'].isoformat() if row['date'] else None,
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
        )


@router.delete("/notes/{note_id}")
def delete_health_note(note_id: int, user: User = Depends(require_auth)):
    """Delete a health note."""
    with get_db_context() as conn:
        cursor = conn.execute(
            "DELETE FROM health_notes WHERE id = %s AND user_id = %s RETURNING id",
            (note_id, user.user_id)
        )
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Note not found")
        conn.commit()
        return {"status": "deleted"}


# =============================================================================
# COMBINED HEALTH HISTORY ENDPOINT
# =============================================================================

@router.get("/summary")
def get_health_summary(user: User = Depends(require_auth)):
    """Get complete health history summary for use with AI/recommendations."""
    with get_db_context() as conn:
        # Family history
        cursor = conn.execute("""
            SELECT relation, condition, age_of_onset, notes
            FROM family_medical_history
            WHERE user_id = %s
            ORDER BY relation, condition
        """, (user.user_id,))
        family_history = [dict(row) for row in cursor.fetchall()]

        # Personal conditions
        cursor = conn.execute("""
            SELECT condition, diagnosed_year, status, treatment, notes
            FROM personal_medical_history
            WHERE user_id = %s
            ORDER BY status, condition
        """, (user.user_id,))
        personal_conditions = [dict(row) for row in cursor.fetchall()]

        # Questionnaire
        cursor = conn.execute("""
            SELECT question_key, answer, details
            FROM health_questionnaire
            WHERE user_id = %s
        """, (user.user_id,))
        questionnaire = {row['question_key']: {"answer": row['answer'], "details": row['details']} for row in cursor.fetchall()}

        # Notes
        cursor = conn.execute("""
            SELECT note_type, title, content, date
            FROM health_notes
            WHERE user_id = %s
            ORDER BY COALESCE(date, created_at::date) DESC
        """, (user.user_id,))
        notes = [dict(row) for row in cursor.fetchall()]

        return {
            "family_history": family_history,
            "personal_conditions": personal_conditions,
            "questionnaire": questionnaire,
            "notes": notes,
        }
