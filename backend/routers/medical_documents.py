"""Medical documents: letters, reports and notes, with optional PDFs.

The write path is MCP-first — Claude transcribes a letter or stores an
analysis via add_medical_note / add_medical_document_pdf — and this router
is the read side that makes those records visible in the app (Profile →
Documents). The first letter stored via MCP was invisible for a day
because only the write path existed; a store the UI cannot show may as
well be a drawer.
"""

import os
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from ..database import get_db
from ..auth.dependencies import require_auth, User

router = APIRouter(prefix="/api/medical-documents", tags=["medical-documents"])


@router.get("")
def list_documents(
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    rows = conn.execute("""
        SELECT id, doc_date, title, category, source, body,
               (file_path IS NOT NULL) AS has_pdf, created_at
        FROM medical_documents
        WHERE user_id = ?
        ORDER BY doc_date DESC NULLS LAST, id DESC
    """, [user.user_id]).fetchall()
    return {"documents": [dict(r) for r in rows]}


@router.get("/{doc_id}/file")
def document_file(
    doc_id: int,
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    row = conn.execute("""
        SELECT title, file_path FROM medical_documents
        WHERE id = ? AND user_id = ?
    """, [doc_id, user.user_id]).fetchone()
    if not row or not row["file_path"]:
        raise HTTPException(404, "No file attached to this document")
    from ..services import blob_store
    resp = blob_store.upload_http_response(
        row["file_path"],
        media_type="application/pdf",
        filename=f"{row['title'][:80]}.pdf",
    )
    if resp is None:
        raise HTTPException(404, "File missing from storage")
    return resp


@router.delete("/{doc_id}")
def delete_document(
    doc_id: int,
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    row = conn.execute("""
        DELETE FROM medical_documents
        WHERE id = ? AND user_id = ?
        RETURNING file_path
    """, [doc_id, user.user_id]).fetchone()
    conn.commit()
    if not row:
        raise HTTPException(404, "Document not found")
    if row["file_path"]:
        from ..services import blob_store
        blob_store.delete_upload(row["file_path"])
    return {"ok": True}
