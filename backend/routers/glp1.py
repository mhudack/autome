"""GLP-1 tracking (HUD-140): /api/glp1.

Per person and off by default. While the caller's `glp1.enabled` isn't
true, every route here answers 404 with FastAPI's own "Not Found" body, the
same as a route that doesn't exist (criterion 1). Off keeps the data.

The contract is docs/plans/hud-140-api.md. Validation is in
services/glp1/rules.py and answers 400 {"detail", "code"}; another person's
regimen or dose id is the same 404 as one that doesn't exist (G2).

Logs carry ids only. A database error's text can include the row it refused
(a dose, a note), so an unexpected error is logged by type and answered with
a bare 500 (G9). Nothing here sends an analytics event (privacy counsel).
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response

from ..auth.dependencies import User, require_auth
from ..database import get_db_context
from ..errors import CodedHTTPException
from ..services.glp1 import catalog as C
from ..services.glp1 import export as X
from ..services.glp1 import rules as R
from ..services.glp1 import store as S
from ..utils.request_tz import request_tz

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/glp1", tags=["glp1"])

NOT_FOUND = "Not Found"


SAVE_FAILED = "Couldn't save. Try again."


def _off() -> HTTPException:
    """The toggle-off answer: exactly a route that doesn't exist, no code."""
    return HTTPException(404, NOT_FOUND)


def _not_found() -> HTTPException:
    """A regimen or dose that isn't the caller's, or doesn't exist."""
    return CodedHTTPException(404, "not_found", NOT_FOUND)


def _obj(body: Any, optional: bool = False) -> dict:
    """Every error here carries a code (review P3), so a body that isn't a
    JSON object is refused by the route, not by FastAPI's 422."""
    if body is None and optional:
        return {}
    if not isinstance(body, dict):
        raise R.Invalid("invalid_body", "the body must be a JSON object")
    return body


def require_glp1(user: User = Depends(require_auth)) -> User:
    """The caller, when GLP-1 tracking is on for them; 404 otherwise."""
    try:
        with get_db_context() as conn:
            on = S.enabled(conn, user.user_id)
    except Exception as e:  # noqa: BLE001 — closed
        logger.error("glp1: toggle read failed for user %s: %s", user.user_id, type(e).__name__)
        on = False
    if not on:
        raise _off()
    return user


def _today(conn, user_id) -> date:
    """The person's day: the browser's zone when it sent one, else where
    they are (backend/utils/day.py)."""
    tz = request_tz()
    if tz:
        return datetime.now(ZoneInfo(tz)).date()
    from ..utils.day import today_for
    return today_for(conn, user_id)


def _default_tz(conn, user_id) -> str:
    tz = request_tz()
    if tz:
        return tz
    try:
        from ..utils.day import zone_now
        return str(zone_now(conn, user_id).key)
    except Exception:  # noqa: BLE001
        return "UTC"


def _run(user: User, fn, *, commit: bool = False):
    """Run `fn(conn)` and turn the rules' refusals into HTTP answers."""
    try:
        with get_db_context() as conn:
            out = fn(conn)
            if commit:
                conn.commit()
            return out
    except R.Invalid as e:
        raise CodedHTTPException(e.status, e.code, e.detail) from None
    except S.NotFound:
        raise _not_found() from None
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        logger.error("glp1: request failed for user %s: %s", user.user_id, type(e).__name__)
        raise CodedHTTPException(500, "save_failed", SAVE_FAILED) from None


# ── Reads ──────────────────────────────────────────────────────────────────

@router.get("")
def get_overview(user: User = Depends(require_glp1)):
    return _run(user, lambda conn: S.overview(conn, user.user_id, _today(conn, user.user_id)))


@router.get("/catalog")
def get_catalog(q: Optional[str] = Query(None), user: User = Depends(require_glp1)):
    def go(conn):
        if q is not None and len(q) > 80:
            raise R.Invalid("invalid_body", "q is at most 80 characters")
        region, source = S.region(conn, user.user_id)
        return {"drugs": [C.as_json(d, region) for d in C.search(q)],
                "region": region, "region_source": source}
    return _run(user, go)


@router.get("/series")
def get_series(frm: Optional[str] = Query(None, alias="from"), to: Optional[str] = Query(None),
               user: User = Depends(require_glp1)):
    def go(conn):
        today = _today(conn, user.user_id)
        start, end = R.parse_range(frm, to, today)
        return S.series(conn, user.user_id, start, end)
    return _run(user, go)


@router.get("/dose-grid")
def get_dose_grid(frm: Optional[str] = Query(None, alias="from"), to: Optional[str] = Query(None),
                  user: User = Depends(require_glp1)):
    """HUD-452 (2.1): symptoms and intake by day since the last dose."""
    def go(conn):
        today = _today(conn, user.user_id)
        start, end = R.parse_range(frm, to, today)
        return S.dose_grid(conn, user.user_id, start, end, today)
    return _run(user, go)


@router.get("/levels")
def get_levels(frm: Optional[str] = Query(None, alias="from"), to: Optional[str] = Query(None),
               user: User = Depends(require_glp1)):
    def go(conn):
        today = _today(conn, user.user_id)
        start, end = R.parse_range(frm, to, today)
        return S.levels(conn, user.user_id, start, end, datetime.now(ZoneInfo("UTC")),
                        _default_tz(conn, user.user_id))
    return _run(user, go)


# ── Regimens ───────────────────────────────────────────────────────────────

@router.get("/export")
def export_glp1(format: str = Query("json"), part: str = Query("doses"),
                user: User = Depends(require_glp1)):
    """HUD-149 (2.6): JSON of everything, or one table as CSV (`part`)."""
    if format not in ("json", "csv") or (format == "csv" and part not in X.CSV_PARTS):
        raise CodedHTTPException(400, "invalid_export", "format is json or csv; part is regimens, doses or symptoms")
    data = _run(user, lambda conn: X.build(conn, user.user_id))
    if format == "json":
        return Response(json.dumps(data), media_type="application/json", headers={
            "Content-Disposition": 'attachment; filename="glp1.json"', "Cache-Control": "no-store"})
    return Response(X.to_csv(data, part), media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="glp1-{part}.csv"', "Cache-Control": "no-store"})


@router.post("/regimens", status_code=201)
def create_regimen(body: Any = Body(None), user: User = Depends(require_glp1)):
    def go(conn):
        inp = R.regimen_input(_obj(body), _today(conn, user.user_id))
        new, ended = S.create_regimen(conn, user.user_id, inp)
        region = S.region(conn, user.user_id)[0]
        return {"regimen": S.regimen_json(new, False, region),
                "ended": (S.regimen_json(ended, S._has_doses(conn, user.user_id, ended["id"]), region)
                          if ended else None)}
    return _run(user, go)


@router.post("/regimens/{regimen_id}/end")
def end_regimen(regimen_id: str, body: Any = Body(None), user: User = Depends(require_glp1)):
    def go(conn):
        today = _today(conn, user.user_id)
        when = _obj(body, optional=True).get("ended_on")
        ended_on = R.parse_date(when, "ended_on", today) if when else today
        r = S.end_regimen(conn, user.user_id, regimen_id, ended_on)
        return {"regimen": S.regimen_json(r, S._has_doses(conn, user.user_id, r["id"]),
                                          S.region(conn, user.user_id)[0])}
    return _run(user, go)


@router.delete("/regimens/{regimen_id}", status_code=204)
def delete_regimen(regimen_id: str, user: User = Depends(require_glp1)):
    _run(user, lambda conn: S.delete_regimen(conn, user.user_id, regimen_id))
    return Response(status_code=204)


# ── Doses ──────────────────────────────────────────────────────────────────

@router.post("/doses")
def create_dose(response: Response, body: Any = Body(None), user: User = Depends(require_glp1)):
    def go(conn):
        today = _today(conn, user.user_id)
        body_ = _obj(body)
        client_id = R.client_uuid(body_.get("client_id"))
        reg = S.regimen(conn, user.user_id, body_.get("regimen_id"))
        inp = R.dose_input(body_, reg["route"], _default_tz(conn, user.user_id), today)
        dose, created = S.create_dose(conn, user.user_id, client_id, reg, inp)
        response.status_code = 201 if created else 200
        return {"dose": S.dose_json(dose), "next_dose": S.next_for(conn, user.user_id, reg["id"], today)}
    return _run(user, go)


@router.patch("/doses/{dose_id}")
def update_dose(dose_id: str, body: Any = Body(None), user: User = Depends(require_glp1)):
    def go(conn):
        today = _today(conn, user.user_id)
        d = S.update_dose(conn, user.user_id, dose_id, _obj(body), _default_tz(conn, user.user_id), today)
        return {"dose": S.dose_json(d), "next_dose": S.next_for(conn, user.user_id, d["regimen_id"], today)}
    return _run(user, go)


@router.delete("/doses/{dose_id}", status_code=204)
def delete_dose(dose_id: str, user: User = Depends(require_glp1)):
    _run(user, lambda conn: S.delete_dose(conn, user.user_id, dose_id))
    return Response(status_code=204)


# ── Side effects and context ───────────────────────────────────────────────

@router.put("/symptoms/{day}")
def put_symptoms(day: str, body: Any = Body(None), user: User = Depends(require_glp1)):
    def go(conn):
        today = _today(conn, user.user_id)
        d = R.parse_date(day, "date", today)
        values = S.symptom_input(_obj(body).get("symptoms"))
        S.put_symptoms(conn, user.user_id, d, values)
        rows = [s for s in S.symptoms(conn, user.user_id, d, d)]
        return {"local_date": d.isoformat(),
                "symptoms": [{"symptom": s["symptom"], "severity": s["severity"]} for s in rows],
                "prompts": S.current_prompts(conn, user.user_id, today)}
    return _run(user, go)


@router.put("/context")
def put_context(body: Any = Body(None), user: User = Depends(require_glp1)):
    def go(conn):
        today = _today(conn, user.user_id)
        S.put_context(conn, user.user_id, _obj(body), today)
        return {"context": S.context_json(S.context(conn, user.user_id)),
                "prompts": S.current_prompts(conn, user.user_id, today)}
    return _run(user, go)


# ── Everything ─────────────────────────────────────────────────────────────

@router.delete("", status_code=204)
def delete_everything(user: User = Depends(require_glp1)):
    _run(user, lambda conn: S.delete_all(conn, user.user_id))
    return Response(status_code=204)
