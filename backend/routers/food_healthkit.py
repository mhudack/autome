"""Nutrition other apps wrote to Apple Health (HUD-26).

    POST /api/food/import/healthkit-nutrition   replace a window, per source app
    GET  /api/food/import/healthkit-nutrition   what is stored, and who from

The iPhone reads day totals that MyFitnessPal, Cronometer and the like wrote
to Health and posts them here. Each POST is a replacement: in one transaction,
for this person, every row in [from, to] whose source app is named in `rows`
(or in `cleared_sources`, for an app whose data was deleted in Health) is
deleted and the posted rows inserted. Other apps' rows are untouched and a
repeat of the same body changes nothing. Rows go to `nutrition_imported_daily`,
never to `food_log` (see m226), so the Apple Health export can't hand them back.

Registered before food_import's router: its `GET /import/{job_id}` would
otherwise capture this path.
"""

from __future__ import annotations

import json
import re
import unicodedata
import datetime as _dt
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ..auth.dependencies import User, require_auth
from ..database import get_db_context
from ..services import nutrition_imported as NI
from ..utils.day import today_for

router = APIRouter(prefix="/api/food", tags=["food-healthkit"])

MAX_WINDOW_DAYS = 400
MAX_ROWS = 5000
MAX_CLEARED = 100
MAX_NAME = 80
MAX_BODY_BYTES = 2 * 1024 * 1024
INVALID_COPY = "This nutrition data couldn't be read."
OWN_APP_COPY = "Nutrition from this app isn't read back."

_BUNDLE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _bundle(v: str) -> str:
    v = v.strip()
    if not _BUNDLE.match(v):
        raise ValueError("source_bundle must be a bundle id")
    return v


def _bounded(hi: float):
    return Field(default=None, ge=0, le=hi, allow_inf_nan=False)


class HealthKitRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: _dt.date
    source_bundle: str = Field(min_length=1, max_length=200)
    source_name: str = Field(min_length=1, max_length=MAX_NAME)
    calories: Optional[float] = _bounded(50_000)
    protein_g: Optional[float] = _bounded(5_000)
    carbs_g: Optional[float] = _bounded(5_000)
    fat_g: Optional[float] = _bounded(5_000)
    fiber_g: Optional[float] = _bounded(5_000)
    sugar_g: Optional[float] = _bounded(5_000)
    sodium_mg: Optional[float] = _bounded(500_000)
    caffeine_mg: Optional[float] = _bounded(20_000)
    alcohol_drinks: Optional[float] = _bounded(200)

    @field_validator("source_bundle")
    @classmethod
    def _b(cls, v):
        return _bundle(v)

    @field_validator("source_name")
    @classmethod
    def _n(cls, v):
        v = v.strip()
        if not v or _CONTROL.search(v) or any(unicodedata.category(c) == 'Cf' for c in v):
            raise ValueError("source_name must be plain text")
        return v


class HealthKitImport(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    from_: _dt.date = Field(alias="from")
    to: _dt.date
    rows: list[HealthKitRow] = Field(max_length=MAX_ROWS)
    cleared_sources: list[str] = Field(default_factory=list, max_length=MAX_CLEARED)

    @field_validator("cleared_sources")
    @classmethod
    def _c(cls, v):
        return [_bundle(b) for b in v]

    @model_validator(mode="after")
    def _window(self):
        if self.to < self.from_:
            raise ValueError("'to' is before 'from'")
        if (self.to - self.from_).days + 1 > MAX_WINDOW_DAYS:
            raise ValueError(f"window is longer than {MAX_WINDOW_DAYS} days")
        seen = set()
        for r in self.rows:
            if not (self.from_ <= r.date <= self.to):
                raise ValueError("a row is outside the window")
            k = (r.date, r.source_bundle)
            if k in seen:
                raise ValueError("two rows for the same day and source")
            seen.add(k)
        return self


def _reject_own_app(body: HealthKitImport) -> None:
    for r in body.rows:
        if NI.looks_like_own_app(r.source_bundle, r.source_name):
            raise HTTPException(status_code=422, detail=OWN_APP_COPY)
    for b in body.cleared_sources:
        if NI.looks_like_own_app(b):
            raise HTTPException(status_code=422, detail=OWN_APP_COPY)


def _no_constants(name):
    raise ValueError(name)


async def _parse(request: Request) -> HealthKitImport:
    """The body, parsed by hand so a refusal is a fixed 422 that never echoes
    the input back (a `NaN` in it would otherwise make the error itself
    unserializable, a 500)."""
    try:
        declared = request.headers.get("content-length")
        if declared is not None and int(declared) > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail=INVALID_COPY)
        data = await request.body()
        if len(data) > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail=INVALID_COPY)
        raw = json.loads(data, parse_constant=_no_constants)
        return HealthKitImport.model_validate(raw)
    except (ValueError, TypeError, ValidationError):
        raise HTTPException(status_code=422, detail=INVALID_COPY) from None


@router.post("/import/healthkit-nutrition")
async def import_healthkit_nutrition(request: Request, user: User = Depends(require_auth)) -> dict:
    body = await _parse(request)
    _reject_own_app(body)
    return await run_in_threadpool(_replace_window, body, user.user_id)


def _replace_window(body: HealthKitImport, user_id) -> dict:
    bundles = sorted({r.source_bundle for r in body.rows} | set(body.cleared_sources))
    lo, hi = body.from_.isoformat(), body.to.isoformat()
    cols = ", ".join(NI.NUTRIENTS)
    marks = ", ".join(["%s"] * len(NI.NUTRIENTS))
    sets = ", ".join(f"{c} = EXCLUDED.{c}" for c in ("source_name", *NI.NUTRIENTS))
    with get_db_context() as conn:
        try:
            deleted = 0
            if bundles:
                cur = conn.execute(
                    "DELETE FROM nutrition_imported_daily "
                    "WHERE user_id = %s AND date >= %s AND date <= %s AND source_bundle = ANY(%s)",
                    (user_id, lo, hi, bundles))
                deleted = cur.rowcount or 0
            for r in body.rows:
                conn.execute(
                    f"INSERT INTO nutrition_imported_daily "
                    f"(user_id, date, source_bundle, source_name, {cols}, synced_at) "
                    f"VALUES (%s, %s, %s, %s, {marks}, now()) "
                    f"ON CONFLICT (user_id, date, source_bundle) DO UPDATE SET {sets}, synced_at = now()",
                    (user_id, r.date.isoformat(), r.source_bundle, r.source_name,
                     *[getattr(r, c) for c in NI.NUTRIENTS]))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return {
        "from": lo, "to": hi,
        "inserted": len(body.rows),
        "deleted": deleted,
        "sources": sorted({r.source_bundle for r in body.rows}),
        "cleared_sources": sorted(set(body.cleared_sources)),
    }


@router.get("/import/healthkit-nutrition")
def get_healthkit_nutrition(
    from_: Optional[_dt.date] = Query(None, alias="from"),
    to: Optional[_dt.date] = Query(None),
    user: User = Depends(require_auth),
) -> dict:
    """The stored rows in [from, to] (default: the 30 days ending today), and
    a summary per source app for the Settings screen."""
    with get_db_context() as conn:
        if to is None:
            to = today_for(conn, user.user_id)
        if from_ is None:
            from_ = to - timedelta(days=29)
        if to < from_ or (to - from_).days + 1 > MAX_WINDOW_DAYS:
            raise HTTPException(status_code=422, detail="Window is not valid.")
        by_day = NI.imported_by_day(conn, user.user_id, from_.isoformat(), to.isoformat())
    rows = []
    sources: dict[str, dict] = {}
    for day in sorted(by_day):
        for it in by_day[day]:
            rows.append({"date": day, **it})
            s = sources.setdefault(it["source_bundle"], {
                "source_bundle": it["source_bundle"], "source_name": it["source_name"],
                "days": 0, "last_synced_at": None})
            s["days"] += 1
            if it["synced_at"] and (s["last_synced_at"] is None or it["synced_at"] > s["last_synced_at"]):
                s["last_synced_at"] = it["synced_at"]
    return {
        "from": from_.isoformat(), "to": to.isoformat(),
        "rows": rows,
        "sources": sorted(sources.values(), key=lambda s: (s["source_name"], s["source_bundle"])),
    }


@router.delete("/import/healthkit-nutrition")
def delete_healthkit_nutrition(
    source_bundle: Optional[str] = Query(None, max_length=200),
    user: User = Depends(require_auth),
) -> dict:
    """Forget what was read from Apple Health: every source app's rows for
    this person, or only `source_bundle`'s. Returns `{deleted}`."""
    if source_bundle is not None:
        try:
            source_bundle = _bundle(source_bundle)
        except ValueError:
            raise HTTPException(status_code=422, detail=INVALID_COPY) from None
    with get_db_context() as conn:
        try:
            if source_bundle is None:
                cur = conn.execute(
                    "DELETE FROM nutrition_imported_daily WHERE user_id = %s", (user.user_id,))
            else:
                cur = conn.execute(
                    "DELETE FROM nutrition_imported_daily WHERE user_id = %s AND source_bundle = %s",
                    (user.user_id, source_bundle))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return {"deleted": cur.rowcount or 0}
