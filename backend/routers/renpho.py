"""Authenticated RENPHO Health CSV and account sync."""
from typing import Literal
from starlette.concurrency import run_in_threadpool

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from ..auth.dependencies import User, require_auth
from ..database import get_db_context
from ..services import renpho, renpho_cloud

router = APIRouter(prefix="/api/renpho", tags=["renpho"])


@router.post("/import")
def import_measurements(file: UploadFile = File(...), confirm: bool = Form(False),
                        date_order: Literal["auto", "mdy", "dmy"] = Form("auto"),
                        user: User = Depends(require_auth)):
    try:
        rows = renpho.parse_export(file.file.read(renpho.MAX_BYTES + 1), date_order)
    except renpho.InvalidExport as exc:
        raise HTTPException(422, detail=str(exc)) from None
    added = 0
    if confirm:
        with get_db_context() as conn:
            try:
                added = renpho.save_readings(conn, user.user_id, rows)
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    return {"count": len(rows), "added": added, "first": rows[0][0].date(),
            "last": rows[-1][0].date(), "latest_kg": rows[-1][1],
            "fat_count": sum(row[2] is not None for row in rows)}


@router.get("/status")
def status(user: User = Depends(require_auth)):
    with get_db_context() as conn:
        row = renpho_cloud.account(conn, user.user_id)
    return {"connected": bool(row), "synced_at": row["synced_at"] if row else None}


def _sync(uid, credentials=None):
    try:
        return renpho_cloud.sync(uid, credentials)
    except renpho_cloud.CloudError as exc:
        raise HTTPException(400, detail=str(exc)) from None


@router.post("/connect")
async def connect(request: Request, user: User = Depends(require_auth)):
    # FastAPI validation errors may echo rejected inputs. Never reflect a password.
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise HTTPException(415, detail="Expected JSON.")
    try:
        payload = await request.json()
        email = payload["email"].strip()
        password = payload["password"]
        if not (3 <= len(email) <= 320 and "@" in email and isinstance(password, str)
                and 0 < len(password) <= 1024):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise HTTPException(400, detail="Enter your RENPHO Health email and password.") from None
    return await run_in_threadpool(_sync, user.user_id, (email, password))


@router.post("/sync")
def sync(user: User = Depends(require_auth)):
    return _sync(user.user_id)


@router.delete("/connection")
def disconnect(user: User = Depends(require_auth)):
    with get_db_context() as conn:
        conn.execute("DELETE FROM renpho_accounts WHERE user_id = ?", (user.user_id,))
        conn.commit()
    return {"connected": False}
