"""GLP-1 tracking: reads and writes, shared by the REST router and the MCP
tools (HUD-140).

Every statement filters on the caller's user_id (security G2). A regimen or
dose id that isn't the caller's reads as missing, exactly like one that
doesn't exist. Placeholders are `?`: the backend's and the MCP server's
connection wrappers both turn them into `%s`.

Nothing here logs a medicine, dose, site, symptom, note or context: ids only
(G9).
"""

from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional
from zoneinfo import ZoneInfo

from . import catalog as C
from . import rules as R
from .rules import Invalid

logger = logging.getLogger(__name__)

PREF_KEY = "glp1.enabled"
REGION_KEY = "glp1.region"
TABLES = ("glp1_regimens", "glp1_doses", "glp1_symptoms", "glp1_context")
DOSE_LIMIT = 1000
SYMPTOM_DAYS = 90


class NotFound(LookupError):
    """A regimen or dose that isn't the caller's (or doesn't exist)."""


# ── The toggle ─────────────────────────────────────────────────────────────

def enabled(conn, user_id) -> bool:
    """True only when the person's own `glp1.enabled` is JSON true. Any
    error, a missing row or any other value is off: closed (G3, G5)."""
    if not user_id:
        return False
    try:
        row = conn.execute("SELECT value FROM user_preferences WHERE user_id = ? AND key = ?",
                           [user_id, PREF_KEY]).fetchone()
    except Exception:  # noqa: BLE001
        logger.warning("glp1: preference read failed for user %s; treating as off", user_id)
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return False
    if not row:
        return False
    return _json_value(row) is True


# ── Region (HUD-146) ───────────────────────────────────────────────────────

def _json_value(row):
    value = row["value"] if hasattr(row, "keys") else row[0]
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def region(conn, user_id) -> tuple[str, str]:
    """(region, where it came from): the person's own `glp1.region`
    ("preference"), else their primary address ("address"), else US
    ("default"). Both reads are the caller's own rows. Never raises."""
    if not user_id:
        return C.US, "default"
    from .region import region_from_address
    try:
        row = conn.execute("SELECT value FROM user_preferences WHERE user_id = ? AND key = ?",
                           [user_id, REGION_KEY]).fetchone()
        if row:
            value = _json_value(row)
            if C.valid_region(value):
                return value, "preference"
        row = conn.execute(
            "SELECT address, postcode, timezone FROM user_addresses WHERE user_id = ? "
            "ORDER BY is_primary DESC, id LIMIT 1", [user_id]).fetchone()
        if row:
            return region_from_address(row["address"], row["postcode"], row["timezone"]), "address"
    except Exception:  # noqa: BLE001
        logger.warning("glp1: region read failed for user %s; using US", user_id)
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
    return C.US, "default"


# ── Plumbing ───────────────────────────────────────────────────────────────

@contextmanager
def transaction(conn):
    """One transaction on either wrapper: the MCP server's (autocommit, with
    its own transaction()) or the backend's (commit when done)."""
    tx = getattr(conn, "transaction", None)
    if tx is not None:
        with tx():
            yield conn
        return
    try:
        yield conn
        conn.commit()
    except BaseException:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise


def _d(v) -> Optional[date]:
    if v is None or isinstance(v, date) and not isinstance(v, datetime):
        return v
    if isinstance(v, datetime):
        return v.date()
    return date.fromisoformat(str(v)[:10])


def _dt(v) -> Optional[datetime]:
    if v is None or isinstance(v, datetime):
        return v
    dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _f(v) -> Optional[float]:
    if v is None:
        return None
    return float(v) if not isinstance(v, Decimal) else float(v)


def _num(v):
    return R._num(v)


def _row(r) -> dict:
    return dict(r) if r is not None else None


def _unique_violation(e: Exception) -> bool:
    name = type(e).__name__
    return "UniqueViolation" in name or ("IntegrityError" in name and "UNIQUE" in str(e).upper())


# ── Regimens ───────────────────────────────────────────────────────────────

_REG_COLS = ("id, user_id, drug_id, custom_name, compounded, route, dose_mg, entered_units, "
             "concentration_mg_per_ml, schedule, interval_days, weekday, started_on, ended_on")


def _regimen(r) -> dict:
    r = _row(r)
    for k in ("started_on", "ended_on"):
        r[k] = _d(r[k])
    for k in ("dose_mg", "entered_units", "concentration_mg_per_ml"):
        r[k] = _f(r[k])
    r["compounded"] = bool(r["compounded"])
    return r


def _id(value) -> int:
    """A row id from a path or a body, or NotFound: never a database error."""
    if isinstance(value, bool):
        raise NotFound()
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise NotFound() from None
    if not (0 < n <= 2_147_483_647):
        raise NotFound()
    return n


def regimens(conn, user_id) -> list[dict]:
    rows = conn.execute(f"SELECT {_REG_COLS} FROM glp1_regimens WHERE user_id = ? "
                        "ORDER BY started_on DESC, id DESC", [user_id]).fetchall()
    return [_regimen(r) for r in rows]


def regimen(conn, user_id, regimen_id) -> dict:
    rid = _id(regimen_id)
    r = conn.execute(f"SELECT {_REG_COLS} FROM glp1_regimens WHERE user_id = ? AND id = ?",
                     [user_id, rid]).fetchone()
    if not r:
        raise NotFound()
    return _regimen(r)


def _has_doses(conn, user_id, regimen_id) -> bool:
    return conn.execute("SELECT 1 FROM glp1_doses WHERE user_id = ? AND regimen_id = ? LIMIT 1",
                        [user_id, regimen_id]).fetchone() is not None


def regimen_json(r: dict, has_doses: bool, region: str = C.US) -> dict:
    """`region`: the person's (region()), for the warnings and the
    missed-dose rule."""
    d = C.get(r["drug_id"])
    return {
        "id": r["id"], "drug_id": r["drug_id"], "label": R.regimen_label(r["drug_id"], r["custom_name"]),
        "custom_name": r["custom_name"], "compounded": r["compounded"], "route": r["route"],
        "dose_mg": _num(r["dose_mg"]), "entered_units": _num(r["entered_units"]),
        "concentration_mg_per_ml": _num(r["concentration_mg_per_ml"]),
        "schedule": r["schedule"], "interval_days": r["interval_days"], "weekday": r["weekday"],
        "started_on": r["started_on"].isoformat(),
        "ended_on": r["ended_on"].isoformat() if r["ended_on"] else None,
        "has_doses": bool(has_doses),
        "warnings": C.warnings(r["drug_id"], r["route"], r["dose_mg"], region),
        "prescribing_info_url": d.prescribing_info_url if d else None,
        # HUD-146
        "missed_dose": C.missed_dose(r["drug_id"], region),
        "label_region": (lab.region if (lab := C.effective_label(r["drug_id"], region)) else None),
        "region_tag": C.region_tag(r["drug_id"], region),
    }


def create_regimen(conn, user_id, inp: R.RegimenInput) -> tuple[dict, Optional[dict]]:
    """A new regimen. An open one of the same drug (and name) is ended the
    day before this one starts (or on its own start day): a dose change
    (decision 2). Returns (new, ended or None)."""
    try:
        with transaction(conn):
            open_ = conn.execute(
                f"SELECT {_REG_COLS} FROM glp1_regimens WHERE user_id = ? AND drug_id = ? "
                "AND COALESCE(lower(custom_name), '') = ? AND ended_on IS NULL",
                [user_id, inp.drug_id, (inp.custom_name or "").lower()]).fetchone()
            ended = None
            if open_:
                old = _regimen(open_)
                if inp.started_on < old["started_on"]:
                    raise Invalid("regimen_overlaps",
                                  "a new regimen can't start before the open one for this medicine", 409)
                end = max(old["started_on"], inp.started_on - timedelta(days=1))
                conn.execute("UPDATE glp1_regimens SET ended_on = ? WHERE user_id = ? AND id = ?",
                             [end, user_id, old["id"]])
                ended = dict(old, ended_on=end)
            row = conn.execute(
                "INSERT INTO glp1_regimens (user_id, drug_id, custom_name, compounded, route, dose_mg, "
                "entered_units, concentration_mg_per_ml, schedule, interval_days, weekday, started_on) "
                f"VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING {_REG_COLS}",
                [user_id, inp.drug_id, inp.custom_name, inp.compounded, inp.route, inp.dose_mg,
                 inp.entered_units, inp.concentration_mg_per_ml, inp.schedule, inp.interval_days,
                 inp.weekday, inp.started_on]).fetchone()
    except Invalid:
        raise
    except Exception as e:
        if _unique_violation(e):
            raise Invalid("regimen_overlaps", "this medicine already has an open regimen", 409) from None
        raise
    return _regimen(row), ended


def end_regimen(conn, user_id, regimen_id, ended_on: date) -> dict:
    r = regimen(conn, user_id, regimen_id)
    if r["ended_on"] is not None:
        raise Invalid("regimen_ended", "this regimen has already ended", 409)
    if ended_on < r["started_on"]:
        raise Invalid("invalid_date", "ended_on must be on or after started_on")
    with transaction(conn):
        conn.execute("UPDATE glp1_regimens SET ended_on = ? WHERE user_id = ? AND id = ? AND ended_on IS NULL",
                     [ended_on, user_id, r["id"]])
    return dict(r, ended_on=ended_on)


def delete_regimen(conn, user_id, regimen_id) -> None:
    r = regimen(conn, user_id, regimen_id)
    with transaction(conn):
        if _has_doses(conn, user_id, r["id"]):
            raise Invalid("regimen_has_doses", "a regimen with doses can't be deleted; end it instead", 409)
        conn.execute("DELETE FROM glp1_regimens WHERE user_id = ? AND id = ?", [user_id, r["id"]])


# ── Doses ──────────────────────────────────────────────────────────────────

_DOSE_COLS = ("id, user_id, client_id, regimen_id, status, taken_at, tz, local_date, dose_mg, "
              "site, note, created_at")


def _dose(r) -> dict:
    r = _row(r)
    r["local_date"] = _d(r["local_date"])
    r["taken_at"] = _dt(r["taken_at"])
    r["created_at"] = _dt(r["created_at"])
    r["dose_mg"] = _f(r["dose_mg"])
    r["client_id"] = str(r["client_id"])
    return r


def dose_json(d: dict) -> dict:
    taken = d["taken_at"]
    if taken is not None:
        try:
            taken = taken.astimezone(ZoneInfo(d["tz"]))
        except Exception:  # noqa: BLE001
            pass
    return {
        "id": d["id"], "client_id": d["client_id"], "regimen_id": d["regimen_id"],
        "status": d["status"], "taken_at": taken.isoformat() if taken else None, "tz": d["tz"],
        "local_date": d["local_date"].isoformat(), "dose_mg": _num(d["dose_mg"]),
        "site": d["site"], "note": d["note"],
        "created_at": d["created_at"].isoformat() if d["created_at"] else None,
    }


def doses(conn, user_id, start: Optional[date] = None, end: Optional[date] = None,
          limit: int = DOSE_LIMIT) -> list[dict]:
    q = f"SELECT {_DOSE_COLS} FROM glp1_doses WHERE user_id = ?"
    p: list = [user_id]
    if start:
        q += " AND local_date >= ?"
        p.append(start)
    if end:
        q += " AND local_date <= ?"
        p.append(end)
    q += f" ORDER BY local_date DESC, taken_at DESC NULLS LAST, id DESC LIMIT {int(limit)}"
    return [_dose(r) for r in conn.execute(q, p).fetchall()]


def dose(conn, user_id, dose_id) -> dict:
    did = _id(dose_id)
    r = conn.execute(f"SELECT {_DOSE_COLS} FROM glp1_doses WHERE user_id = ? AND id = ?",
                     [user_id, did]).fetchone()
    if not r:
        raise NotFound()
    return _dose(r)


def _check_in_regimen(reg: dict, day: date) -> None:
    if day < reg["started_on"]:
        raise Invalid("dose_before_start", "a dose can't be before its medicine's start date")


def create_dose(conn, user_id, client_id: str, reg: dict, inp: R.DoseInput) -> tuple[dict, bool]:
    """(dose, created). The same client_id again returns the first dose,
    created False: a double tap saves once (G7)."""
    existing = conn.execute(f"SELECT {_DOSE_COLS} FROM glp1_doses WHERE user_id = ? AND client_id = ?",
                            [user_id, client_id]).fetchone()
    if existing:
        return _dose(existing), False
    _check_in_regimen(reg, inp.local_date)
    if reg["ended_on"] is not None and inp.local_date > reg["ended_on"]:
        raise Invalid("regimen_ended", "this regimen ended before that day", 409)
    try:
        with transaction(conn):
            row = conn.execute(
                "INSERT INTO glp1_doses (user_id, client_id, regimen_id, status, taken_at, tz, local_date, "
                "dose_mg, site, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                f"ON CONFLICT (user_id, client_id) DO NOTHING RETURNING {_DOSE_COLS}",
                [user_id, client_id, reg["id"], inp.status, inp.taken_at, inp.tz, inp.local_date,
                 reg["dose_mg"], inp.site, inp.note]).fetchone()
    except Exception as e:
        if not _unique_violation(e):
            raise
        row = None
    if row is None:   # lost the race to the same tap
        row = conn.execute(f"SELECT {_DOSE_COLS} FROM glp1_doses WHERE user_id = ? AND client_id = ?",
                           [user_id, client_id]).fetchone()
        return _dose(row), False
    return _dose(row), True


def update_dose(conn, user_id, dose_id, body: dict, default_tz: Optional[str],
                today: Optional[date] = None) -> dict:
    cur = dose(conn, user_id, dose_id)
    reg = regimen(conn, user_id, cur["regimen_id"])
    merged = {"status": cur["status"], "tz": cur["tz"], "site": cur["site"], "note": cur["note"],
              "taken_at": cur["taken_at"], "local_date": cur["local_date"]}
    for k in ("status", "tz", "site", "note", "taken_at", "local_date"):
        if k in body:
            merged[k] = body[k]
    if merged["status"] == "missed":
        if "status" in body and "taken_at" not in body:
            merged["taken_at"] = None
        merged["site"] = None
    elif "local_date" in body and "taken_at" not in body:
        raise Invalid("invalid_date", "change taken_at to move a taken dose")
    inp = R.dose_input(merged, reg["route"], default_tz, today)
    _check_in_regimen(reg, inp.local_date)
    if reg["ended_on"] is not None and inp.local_date > reg["ended_on"]:
        raise Invalid("regimen_ended", "this regimen ended before that day", 409)
    with transaction(conn):
        row = conn.execute(
            "UPDATE glp1_doses SET status = ?, taken_at = ?, tz = ?, local_date = ?, site = ?, note = ?, "
            f"updated_at = CURRENT_TIMESTAMP WHERE user_id = ? AND id = ? RETURNING {_DOSE_COLS}",
            [inp.status, inp.taken_at, inp.tz, inp.local_date, inp.site, inp.note, user_id, cur["id"]]).fetchone()
    return _dose(row)


def delete_dose(conn, user_id, dose_id) -> None:
    d = dose(conn, user_id, dose_id)
    with transaction(conn):
        conn.execute("DELETE FROM glp1_doses WHERE user_id = ? AND id = ?", [user_id, d["id"]])


def next_doses(regs: list[dict], all_doses: list[dict], today: date) -> list[dict]:
    return [R.next_dose(r, all_doses, today) for r in regs if r["ended_on"] is None]


def next_for(conn, user_id, regimen_id, today: date) -> Optional[dict]:
    r = regimen(conn, user_id, regimen_id)
    if r["ended_on"] is not None:
        return None
    ds = [_dose(x) for x in conn.execute(
        f"SELECT {_DOSE_COLS} FROM glp1_doses WHERE user_id = ? AND regimen_id = ?",
        [user_id, r["id"]]).fetchall()]
    return R.next_dose(r, ds, today)


# ── Symptoms ───────────────────────────────────────────────────────────────

def symptoms(conn, user_id, since: Optional[date] = None, until: Optional[date] = None) -> list[dict]:
    q = "SELECT local_date, symptom, severity FROM glp1_symptoms WHERE user_id = ?"
    p: list = [user_id]
    if since:
        q += " AND local_date >= ?"
        p.append(since)
    if until:
        q += " AND local_date <= ?"
        p.append(until)
    rows = conn.execute(q + " ORDER BY local_date DESC, symptom", p).fetchall()
    return [{"local_date": _d(r["local_date"]), "symptom": r["symptom"], "severity": int(r["severity"])}
            for r in rows]


def symptom_input(values: Any) -> dict:
    if not isinstance(values, dict) or not values:
        raise Invalid("invalid_symptom", "symptoms must name at least one symptom")
    out = {}
    for k, v in values.items():
        if k not in R.SYMPTOMS:
            raise Invalid("invalid_symptom", "unknown symptom")
        if isinstance(v, bool) or not isinstance(v, int) or v not in R.SEVERITIES:
            raise Invalid("invalid_symptom", "severity must be 0, 1, 2 or 3")
        out[k] = v
    return out


def put_symptoms(conn, user_id, day: date, values: dict) -> None:
    """One row per day and symptom; saving again overwrites (G7, criterion 9)."""
    with transaction(conn):
        for symptom, severity in sorted(values.items()):
            conn.execute(
                "INSERT INTO glp1_symptoms (user_id, local_date, symptom, severity) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (user_id, local_date, symptom) DO UPDATE SET severity = EXCLUDED.severity, "
                "updated_at = CURRENT_TIMESTAMP",
                [user_id, day, symptom, severity])


# ── Context ────────────────────────────────────────────────────────────────

def purge_past_procedures(conn, user_id=None, today: Optional[date] = None) -> int:
    """Procedure rows go once their date has passed (privacy counsel).
    Run on every read of the person's GLP-1 data, and for everyone by the
    daily job. Uses the UTC date less a day, so nobody's "today" is cut off."""
    cutoff = (today or R.utc_today()) - (timedelta(days=0) if today else timedelta(days=1))
    q = "DELETE FROM glp1_context WHERE kind = 'procedure' AND event_date < ?"
    p: list = [cutoff]
    if user_id is not None:
        q += " AND user_id = ?"
        p.append(user_id)
    with transaction(conn):
        cur = conn.execute(q, p)
    return getattr(cur, "rowcount", 0) or 0


def context(conn, user_id) -> dict:
    out = {"insulin_or_sulfonylurea": False, "procedure_date": None}
    for r in conn.execute("SELECT kind, event_date FROM glp1_context WHERE user_id = ?", [user_id]).fetchall():
        if r["kind"] == "insulin_or_sulfonylurea":
            out["insulin_or_sulfonylurea"] = True
        elif r["kind"] == "procedure":
            out["procedure_date"] = _d(r["event_date"])
    return out


def context_json(ctx: dict) -> dict:
    return {"insulin_or_sulfonylurea": bool(ctx["insulin_or_sulfonylurea"]),
            "procedure_date": ctx["procedure_date"].isoformat() if ctx["procedure_date"] else None}


def put_context(conn, user_id, body: Any, today: date) -> None:
    """A switch turned off deletes its row; nothing is kept as "off"."""
    if not isinstance(body, dict) or set(body) - {"insulin_or_sulfonylurea", "procedure_date"}:
        raise Invalid("invalid_context", "context takes insulin_or_sulfonylurea and procedure_date")
    insulin = body.get("insulin_or_sulfonylurea", None)
    if "insulin_or_sulfonylurea" in body and not isinstance(insulin, bool):
        raise Invalid("invalid_context", "insulin_or_sulfonylurea must be true or false")
    proc = None
    if body.get("procedure_date") is not None:
        try:
            proc = R.parse_date(body["procedure_date"], "procedure_date", today, R.MAX_PROCEDURE_AHEAD_DAYS)
        except Invalid:
            raise Invalid("invalid_context", "procedure_date must be from today to a year ahead") from None
        if proc < today:
            raise Invalid("invalid_context", "procedure_date must be from today to a year ahead")
    with transaction(conn):
        if "insulin_or_sulfonylurea" in body:
            conn.execute("DELETE FROM glp1_context WHERE user_id = ? AND kind = 'insulin_or_sulfonylurea'",
                         [user_id])
            if insulin:
                conn.execute("INSERT INTO glp1_context (user_id, kind) VALUES (?, 'insulin_or_sulfonylurea')",
                             [user_id])
        if "procedure_date" in body:
            conn.execute("DELETE FROM glp1_context WHERE user_id = ? AND kind = 'procedure'", [user_id])
            if proc:
                conn.execute("INSERT INTO glp1_context (user_id, kind, event_date) VALUES (?, 'procedure', ?)",
                             [user_id, proc])


# ── Everything ─────────────────────────────────────────────────────────────

def delete_all(conn, user_id) -> dict:
    """Every GLP-1 row of the person's, in one transaction (G8). Children
    first. The preference is left alone."""
    counts = {}
    with transaction(conn):
        for t in ("glp1_doses", "glp1_regimens", "glp1_symptoms", "glp1_context"):
            cur = conn.execute(f"DELETE FROM {t} WHERE user_id = ?", [user_id])
            counts[t] = getattr(cur, "rowcount", None)
    return counts


def overview(conn, user_id, today: date) -> dict:
    """GET /api/glp1."""
    purge_past_procedures(conn, user_id, today)
    regs = regimens(conn, user_id)
    ds = doses(conn, user_id)
    with_doses = {d["regimen_id"] for d in ds}
    if len(ds) >= DOSE_LIMIT:
        with_doses |= {r["regimen_id"] for r in conn.execute(
            "SELECT DISTINCT regimen_id FROM glp1_doses WHERE user_id = ?", [user_id]).fetchall()}
    syms = symptoms(conn, user_id, since=today - timedelta(days=SYMPTOM_DAYS))
    ctx = context(conn, user_id)
    open_ids = {r["id"] for r in regs if r["ended_on"] is None}
    reg_region = region(conn, user_id)[0]
    open_doses = [d for d in ds if d["regimen_id"] in open_ids]
    sites = [{"site": d["site"], "local_date": d["local_date"].isoformat()}
             for d in ds if d["site"] and d["status"] != "missed"][:8]
    return {
        "regimens": [regimen_json(r, r["id"] in with_doses, reg_region) for r in regs],
        "region": reg_region,
        "next_doses": next_doses(regs, open_doses, today),
        "doses": [dose_json(d) for d in ds],
        "symptoms": [{"local_date": s["local_date"].isoformat(), "symptom": s["symptom"],
                      "severity": s["severity"]} for s in syms],
        "context": context_json(ctx),
        "prompts": R.prompts(syms, ctx, today),
        "past_sites": sites,
        "pregnancy_note": R.PREGNANCY_NOTE,
        "today": today.isoformat(),
    }


def current_prompts(conn, user_id, today: date) -> list[dict]:
    purge_past_procedures(conn, user_id, today)
    return R.prompts(symptoms(conn, user_id, since=today - timedelta(days=R.PROMPT_DAYS + 1)),
                     context(conn, user_id), today)


# ── Series ─────────────────────────────────────────────────────────────────

def _height_cm(conn, user_id) -> Optional[float]:
    try:
        r = conn.execute("SELECT height_cm FROM user_profile WHERE user_id = ?", [user_id]).fetchone()
    except Exception:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return None
    return _f(r["height_cm"]) if r and r["height_cm"] is not None else None


def _apple_hrv(conn, user_id, start: date, end: date) -> dict:
    """Apple Health HRV (SDNN) per day, the same daily figure its own pages
    use. Empty when the table can't be read, which is no HRV, not an error."""
    from backend.services.apple_health import daily_sample_value
    try:
        rows = conn.execute(
            "SELECT day, value, start_at, source_bundle_id, source_name FROM apple_health_samples "
            "WHERE user_id = ? AND metric = 'hrv_sdnn' AND day >= ? AND day <= ?",
            [user_id, start.isoformat(), end.isoformat()]).fetchall()
    except Exception:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return {}
    by_day: dict = {}
    for r in rows:
        by_day.setdefault(_d(r["day"]), []).append(dict(r))
    out = {}
    for d, rs in by_day.items():
        v = daily_sample_value("hrv_sdnn", rs)
        if v and v.get("value") is not None:
            out[d] = v["value"]
    return out


def series(conn, user_id, start: date, end: date) -> dict:
    from backend.services.protein_goal import MAX_PLAUSIBLE_WEIGHT_KG, MIN_PLAUSIBLE_WEIGHT_KG

    food = {}
    for r in conn.execute(
            "SELECT log_date, SUM(calories * COALESCE(servings, 1)) AS calories, "
            "SUM(protein * COALESCE(servings, 1)) AS protein, "
            "SUM(alcohol_drinks * COALESCE(servings, 1)) AS alcohol, COUNT(*) AS n "
            "FROM food_log WHERE user_id = ? AND log_date >= ? AND log_date <= ? GROUP BY log_date",
            [user_id, start, end]).fetchall():
        if r["n"]:
            food[_d(r["log_date"])] = {"calories": _f(r["calories"]), "protein": _f(r["protein"]),
                                       "alcohol": _f(r["alcohol"])}

    weighins = []
    for r in conn.execute(
            "SELECT date, weight, fat_ratio FROM withings_measurements WHERE user_id = ? "
            "AND COALESCE(is_outlier, FALSE) = FALSE "
            f"AND weight BETWEEN {MIN_PLAUSIBLE_WEIGHT_KG} AND {MAX_PLAUSIBLE_WEIGHT_KG} "
            "AND substr(date, 1, 10) >= ? AND substr(date, 1, 10) <= ?",
            [user_id, (start - timedelta(days=6)).isoformat(), end.isoformat()]).fetchall():
        fr = _f(r["fat_ratio"])
        weighins.append({"date": _d(r["date"]), "weight": _f(r["weight"]),
                          "fat_ratio": fr if fr is not None and 0 < fr < 80 else None})

    # One night per day for each measure: the main sleep, then the longest
    # (the same choice for resting HR and HRV).
    rhr: dict = {}
    oura_hrv: dict = {}
    for r in conn.execute(
            "SELECT day, lowest_heart_rate, average_hrv, type, total_sleep_duration FROM oura_sleep_sessions "
            "WHERE user_id = ? AND day >= ? AND day <= ? "
            "AND (lowest_heart_rate IS NOT NULL OR average_hrv IS NOT NULL)",
            [user_id, start.isoformat(), end.isoformat()]).fetchall():
        d = _d(r["day"])
        rank = (r["type"] == "long_sleep", r["total_sleep_duration"] or 0)
        if r["lowest_heart_rate"] is not None and (d not in rhr or rank > rhr[d][0]):
            rhr[d] = (rank, r["lowest_heart_rate"])
        if r["average_hrv"] is not None and (d not in oura_hrv or rank > oura_hrv[d][0]):
            oura_hrv[d] = (rank, _f(r["average_hrv"]))
    rhr = {d: v[1] for d, v in rhr.items()}
    oura_hrv = {d: v[1] for d, v in oura_hrv.items()}
    hrv_source, hrv = R.hrv_choice(oura_hrv, {} if oura_hrv else _apple_hrv(conn, user_id, start, end))

    # In the person's lab units (Settings → Units), value and range together,
    # as the blood-test pages show them. All time, not the window: HbA1c is compared across the first dose, and
    # a lab drawn months ago still belongs on the page. Only the ids in
    # R.LAB_IDS, only this person's reports.
    labs = []
    marks = ", ".join("?" for _ in R.LAB_IDS)
    for r in conn.execute(
            "SELECT rep.test_date, res.canonical_id, res.biomarker_name, res.value, res.unit, "
            "res.reference_low, res.reference_high, res.range_comparator "
            "FROM blood_test_results res JOIN blood_test_reports rep ON rep.id = res.report_id "
            f"WHERE rep.user_id = ? AND res.canonical_id IN ({marks}) "
            "ORDER BY rep.test_date, res.canonical_id",
            [user_id, *R.LAB_IDS]).fetchall():
        labs.append(R.lab_row(r["test_date"], r["canonical_id"], r["biomarker_name"], _num(r["value"]),
                              r["unit"], _f(r["reference_low"]), _f(r["reference_high"]),
                              r["range_comparator"]))

    from backend.services import lab_units
    from backend.services.units import units_for
    labs = R.convert_labs(labs, units_for(conn, user_id)["units.labs"], lab_units)

    height = _height_cm(conn, user_id)
    days = R.build_days(start, end, food, weighins, rhr, height, hrv)
    floor = R.protein_floor(days)
    periods = R.periods(regimens(conn, user_id), days, start, end)
    days = [{k: v for k, v in d.items() if not k.startswith("_")} for d in days]
    regs = regimens(conn, user_id)
    ds = doses(conn, user_id, start, end, limit=100000)
    # The first dose ever taken, not the first in the window. A dose logged
    # later with an earlier date moves it, and so moves the HbA1c split.
    fd = conn.execute("SELECT MIN(local_date) AS d FROM glp1_doses WHERE user_id = ? AND status <> 'missed'",
                      [user_id]).fetchone()
    first_dose = _d(fd["d"]) if fd and fd["d"] else None
    return {
        "from": start.isoformat(), "to": end.isoformat(),
        "days": days,
        "protein_floor": floor,
        "markers": R.markers(regs, start, end),
        "injection_days": R.injection_days(regs, ds, start, end),
        "labs": labs,
        "hba1c": R.hba1c_before_after(labs, first_dose),
        "periods": periods,
        # HUD-145. The one HRV source the range uses ("oura", "apple_health"
        # or null), and every side-effect entry in range, oldest first: a
        # day with no entry is absent, never a 0.
        "hrv_source": hrv_source,
        "symptoms": [{"date": x["local_date"].isoformat(), "symptom": x["symptom"], "severity": x["severity"]}
                     for x in sorted(symptoms(conn, user_id, start, end),
                                     key=lambda x: (x["local_date"], x["symptom"]))],
    }


def dose_grid(conn, user_id, start: date, end: date, today: Optional[date] = None) -> dict:
    """GET /api/glp1/dose-grid (HUD-452): symptoms, calories and protein by
    day since the last taken or late dose. Doses are all time, since a dose
    before the window decides the first days in it. Only weekly or slower
    medicines anchor a day: a daily one makes every day day 0."""
    dose_dates = [_d(r["local_date"]) for r in conn.execute(
        "SELECT d.local_date FROM glp1_doses d JOIN glp1_regimens g ON g.id = d.regimen_id AND g.user_id = d.user_id "
        "WHERE d.user_id = ? AND d.status <> 'missed' AND d.local_date <= ? "
        "AND (g.schedule = 'weekly' OR (g.schedule = 'every_n_days' AND g.interval_days >= 7))",
        [user_id, end]).fetchall()]
    food = {}
    for r in conn.execute(
            "SELECT log_date, SUM(calories * COALESCE(servings, 1)) AS calories, "
            "SUM(protein * COALESCE(servings, 1)) AS protein "
            "FROM food_log WHERE user_id = ? AND log_date >= ? AND log_date <= ? GROUP BY log_date",
            [user_id, start, end]).fetchall():
        food[_d(r["log_date"])] = {"calories": _f(r["calories"]), "protein": _f(r["protein"])}
    rows = [{"date": x["local_date"], "symptom": x["symptom"], "severity": x["severity"]}
            for x in symptoms(conn, user_id, start, end)]
    return R.dose_day_grid(dose_dates, rows, food, start, end, today)


# ── Modeled level curve (HUD-147) ──────────────────────────────────────────

def levels(conn, user_id, start: date, end: date, now: datetime, tz_name: str) -> dict:
    """GET /api/glp1/levels: fetch, then `build_levels`."""
    from . import levels as L
    regs = regimens(conn, user_id)
    # Doses up to now, not `end`: a strip's "days since" is about today.
    ds = doses(conn, user_id, start - timedelta(days=L.LOOKBACK_DAYS), None, limit=20000)
    return build_levels(regs, ds, region(conn, user_id)[0], start, end, now, tz_name)


def build_levels(regs: list[dict], ds: list[dict], region_: str, start: date, end: date,
                 now: datetime, tz_name: str) -> dict:
    """One entry per drug (never summed): a modeled curve where the label
    gives a half-life, a days-since-dose strip where it doesn't (liraglutide,
    orforglipron, compounded oral, other). Taken and late doses count; a
    missed one is a gap. A dose with no mg can't be modeled and is left out.
    Pure, so the rules are tested without a database."""
    from . import levels as L

    try:
        tz = ZoneInfo(tz_name)
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("UTC")
    now = L.as_utc(now).astimezone(tz)
    reg_by_id = {r["id"]: r for r in regs}
    by_drug: dict = {}
    for d in ds:
        reg = reg_by_id.get(d["regimen_id"])
        if reg is None:
            continue
        by_drug.setdefault((reg["drug_id"], reg["custom_name"] or "", reg["route"]), []).append((reg, d))
    out_curves, out_strips = [], []
    for (drug_id, custom, route), pairs in by_drug.items():
        drug = C.get(drug_id)
        if drug is None:
            continue
        name = R.regimen_label(drug_id, custom or None)
        taken_pairs = [(r, d) for r, d in pairs
                       if d["status"] != "missed" and d["taken_at"] is not None and d["dose_mg"]]
        taken = [L.TakenDose(at=L.as_utc(d["taken_at"]).astimezone(tz), mg=d["dose_mg"],
                             interval_days=L.interval_for(r["schedule"], r["interval_days"]))
                 for r, d in taken_pairs]
        missed = sorted({d["local_date"].isoformat() for _, d in pairs
                         if d["status"] == "missed" and start <= d["local_date"] <= end})
        base = {"drug_id": drug_id, "label": name, "route": route,
                "compounded": drug.compounded, "strength_unverified": drug.compounded,
                "missed_days": missed, "missed_dose": C.missed_dose(drug_id, region_)}
        if not taken:
            continue
        pk = L.pk_for(drug_id, route)
        last_reg, last_dose = max(taken_pairs, key=lambda x: L.as_utc(x[1]["taken_at"]))
        last = L.as_utc(last_dose["taken_at"]).astimezone(tz)
        if pk is not None:
            out_curves.append({
                **base, "kind": "curve",
                "half_life": pk.half_life_text, "half_life_days": pk.half_life_days,
                "tmax": pk.tmax_text,
                "dose_days": sorted({t.at.date().isoformat() for t in taken if start <= t.at.date() <= end}),
                "points": L.curve(pk, taken, start, end, now, tz),
            })
        else:
            days_since = max(0, (now.date() - last.date()).days)
            if days_since <= L.STRIP_MAX_DAYS:
                out_strips.append({**base, "kind": "strip", "last_dose": last.date().isoformat(),
                                   "days_since": days_since, "schedule": last_reg["schedule"]})
    key = lambda x: x["label"]  # noqa: E731
    return {"from": start.isoformat(), "to": end.isoformat(), "now": now.isoformat(),
            "band": L.BAND, "unit": "% of steady state",
            "curves": sorted(out_curves, key=key), "strips": sorted(out_strips, key=key)}


# ── For the MCP tool ───────────────────────────────────────────────────────

def log(conn, user_id, start: date, end: date, today: date) -> dict:
    """get_glp1_log: the person's regimens, doses, side effects and context
    in a range. No prompts: those are for the GLP-1 page only (criterion 11)."""
    purge_past_procedures(conn, user_id, today)
    regs = regimens(conn, user_id)
    ds = doses(conn, user_id, start, end, limit=DOSE_LIMIT)
    all_ids = {r["regimen_id"] for r in conn.execute(
        "SELECT DISTINCT regimen_id FROM glp1_doses WHERE user_id = ?", [user_id]).fetchall()}
    open_doses = [_dose(x) for x in conn.execute(
        f"SELECT {_DOSE_COLS} FROM glp1_doses WHERE user_id = ? AND regimen_id IN "
        "(SELECT id FROM glp1_regimens WHERE user_id = ? AND ended_on IS NULL)",
        [user_id, user_id]).fetchall()]
    reg_region = region(conn, user_id)[0]
    return {
        "start": start.isoformat(), "end": end.isoformat(),
        "regimens": [regimen_json(r, r["id"] in all_ids, reg_region) for r in regs],
        "next_doses": next_doses(regs, open_doses, today),
        "doses": [dose_json(d) for d in ds],
        "symptoms": [{"local_date": s["local_date"].isoformat(), "symptom": s["symptom"],
                      "severity": s["severity"]} for s in symptoms(conn, user_id, start, end)],
        "context": context_json(context(conn, user_id)),
        "note": "Severity: 0 none, 1 mild, 2 moderate, 3 severe. Doses are in mg.",
    }


# The SQL tool's view (mcp_server/dna_server.py, sql_reader.pref_using):
# every GLP-1 table is owned AND shown only while glp1.enabled is true.
SQL_PREF_GATED = {t: PREF_KEY for t in TABLES}
