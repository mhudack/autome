"""Bookmarks API — per-user del.icio.us-style link saving."""

from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..auth.dependencies import require_auth, User
from ..database import get_db_context

router = APIRouter(prefix="/api/bookmarks", tags=["bookmarks"])


class BookmarkCreate(BaseModel):
    url: str = Field(..., max_length=4096)
    title: Optional[str] = Field(None, max_length=512)
    description: Optional[str] = None
    tags: List[str] = []


class BookmarkPatch(BaseModel):
    url: Optional[str] = Field(None, max_length=4096)
    title: Optional[str] = Field(None, max_length=512)
    description: Optional[str] = None
    tags: Optional[List[str]] = None


def _row_to_dict(row) -> dict:
    return {
        "id": row["id"],
        "url": row["url"],
        "title": row["title"],
        "description": row["description"],
        "tags": list(row["tags"] or []),
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    }


def _normalise_tags(tags: Optional[List[str]]) -> List[str]:
    """Lowercase, strip, dedupe, drop empties — keeps tag clouds clean."""
    if not tags:
        return []
    out: List[str] = []
    seen = set()
    for t in tags:
        if not isinstance(t, str):
            continue
        t = t.strip().lower()
        if not t or t in seen:
            continue
        seen.add(t)
        out.append(t)
    return out


@router.get("")
def list_bookmarks(
    user: User = Depends(require_auth),
    tag: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = Query(200, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    sql = (
        "SELECT id, url, title, description, tags, created_at, updated_at "
        "FROM bookmarks WHERE user_id = %s"
    )
    params: list = [user.user_id]
    if tag:
        sql += " AND %s = ANY(tags)"
        params.append(tag.strip().lower())
    if q:
        sql += " AND (url ILIKE %s OR coalesce(title, '') ILIKE %s OR coalesce(description, '') ILIKE %s)"
        ql = f"%{q}%"
        params.extend([ql, ql, ql])
    sql += " ORDER BY created_at DESC LIMIT %s OFFSET %s"
    params.extend([limit, offset])

    with get_db_context() as conn:
        cursor = conn.execute(sql, params)
        rows = cursor.fetchall()
    return [_row_to_dict(r) for r in rows]


@router.get("/tags")
def list_tags(user: User = Depends(require_auth)):
    """Return distinct tags for the user with their counts, busiest first."""
    with get_db_context() as conn:
        cursor = conn.execute(
            """
            SELECT tag, COUNT(*) AS n
            FROM bookmarks, unnest(tags) AS tag
            WHERE user_id = %s
            GROUP BY tag
            ORDER BY n DESC, tag
            """,
            (user.user_id,),
        )
        return [{"tag": r["tag"], "count": r["n"]} for r in cursor.fetchall()]


@router.post("", status_code=201)
def create_bookmark(body: BookmarkCreate, user: User = Depends(require_auth)):
    url = body.url.strip()
    if not url:
        raise HTTPException(status_code=400, detail="url is required")
    with get_db_context() as conn:
        cursor = conn.execute(
            """
            INSERT INTO bookmarks (user_id, url, title, description, tags)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id, url, title, description, tags, created_at, updated_at
            """,
            (
                user.user_id,
                url,
                (body.title or '').strip() or None,
                body.description,
                _normalise_tags(body.tags),
            ),
        )
        row = cursor.fetchone()
        conn.commit()
    return _row_to_dict(row)


@router.patch("/{bookmark_id}")
def patch_bookmark(
    bookmark_id: int,
    body: BookmarkPatch,
    user: User = Depends(require_auth),
):
    sets: list[str] = []
    params: list = []
    if body.url is not None:
        sets.append("url = %s")
        params.append(body.url.strip())
    if body.title is not None:
        sets.append("title = %s")
        params.append(body.title.strip() or None)
    if body.description is not None:
        sets.append("description = %s")
        params.append(body.description)
    if body.tags is not None:
        sets.append("tags = %s")
        params.append(_normalise_tags(body.tags))
    if not sets:
        raise HTTPException(status_code=400, detail="no fields to update")
    sets.append("updated_at = NOW()")
    params.extend([bookmark_id, user.user_id])

    with get_db_context() as conn:
        cursor = conn.execute(
            f"UPDATE bookmarks SET {', '.join(sets)} "
            "WHERE id = %s AND user_id = %s "
            "RETURNING id, url, title, description, tags, created_at, updated_at",
            params,
        )
        row = cursor.fetchone()
        conn.commit()
    if not row:
        raise HTTPException(status_code=404, detail="bookmark not found")
    return _row_to_dict(row)


@router.delete("/{bookmark_id}")
def delete_bookmark(bookmark_id: int, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        cursor = conn.execute(
            "DELETE FROM bookmarks WHERE id = %s AND user_id = %s",
            (bookmark_id, user.user_id),
        )
        conn.commit()
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="bookmark not found")
    return {"ok": True}
