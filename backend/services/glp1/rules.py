"""GLP-1 tracking: the rules, with no database (HUD-140).

Validation and bounds (security G6), units to milligrams, the next dose due
from the person's own schedule, the static safety prompts, and the daily
series behind the charts. Everything here takes plain values and returns
plain values, so each rule is tested on its own (test_glp1_rules.py) and the
REST router and the MCP tools share one copy.

Error messages name the field and the rule, never the value: a value can be
a medicine, a dose or a note, and messages can end up in logs (G9).
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import catalog as C

# ── Enums (also CHECKed in the database: m197, m198) ───────────────────────

STATUSES = ("taken", "late", "missed")
SITES = ("abdomen_left", "abdomen_right", "thigh_left", "thigh_right",
         "upper_arm_left", "upper_arm_right")
# The physician's seven (confirmed at the HUD-140 review), plus the two that
# drive prompts A and B. Change them here
# and in m198's CHECK together (test_glp1_rules pins the two agree).
COMMON_SYMPTOMS = ("nausea", "vomiting", "diarrhea", "constipation", "heartburn",
                   "fatigue", "headache")
SYMPTOMS = COMMON_SYMPTOMS + ("abdominal_pain", "cannot_keep_fluids_down")
SEVERITIES = (0, 1, 2, 3)
CONTEXT_KINDS = ("insulin_or_sulfonylurea", "procedure")

# ── Bounds (G6) ────────────────────────────────────────────────────────────

MAX_DOSE_MG = 100
MAX_CONCENTRATION = 100
MAX_UNITS = 100
ML_PER_UNIT = 0.01          # U-100 syringe: 100 units per mL
MIN_INTERVAL, MAX_INTERVAL = 1, 30
MAX_NAME = 80
MAX_NOTE = 500
MIN_DATE = date(2000, 1, 1)
MAX_SERIES_DAYS = 3 * 366
MAX_PROCEDURE_AHEAD_DAYS = 366
PROMPT_DAYS = 14
FLOOR_G_PER_KG = 1.2
ADJUST_AT_BMI = 25.0       # adjusted above this BMI (and the reference is BMI 25: no step)
REFERENCE_BMI = 25.0
ADJUST_FRACTION = 0.4


class Invalid(ValueError):
    """A request the rules refuse: `code` for clients, `detail` for people.
    Neither carries the value that was refused."""

    def __init__(self, code: str, detail: str, status: int = 400):
        super().__init__(detail)
        self.code, self.detail, self.status = code, detail, status


# ── Primitives ─────────────────────────────────────────────────────────────

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean_text(value: Any, limit: int, code: str, field: str) -> Optional[str]:
    """Control characters stripped (newline and tab kept), trimmed, at most
    `limit` characters; empty is None. Rendered as text by the clients."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise Invalid(code, f"{field} must be text")
    text = _CONTROL.sub("", unicodedata.normalize("NFC", value)).strip()
    if len(text) > limit:
        raise Invalid(code, f"{field} must be at most {limit} characters")
    return text or None


def number(value: Any, code: str, field: str, low_excl: float, high: float) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool):
        raise Invalid(code, f"{field} must be a number")
    try:
        x = float(value)
    except (TypeError, ValueError):
        raise Invalid(code, f"{field} must be a number") from None
    if not (x == x) or not (low_excl < x <= high):   # NaN fails the first test
        raise Invalid(code, f"{field} must be more than {low_excl:g} and at most {high:g}")
    return x


def utc_today() -> date:
    return datetime.now(timezone.utc).date()


def max_date(today: Optional[date] = None) -> date:
    return (today or utc_today()) + timedelta(days=1)


def parse_date(value: Any, field: str = "date", today: Optional[date] = None,
               future_days: Optional[int] = None) -> date:
    """A YYYY-MM-DD from 2000-01-01 to today + 1 day (G6)."""
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        d = value
    else:
        try:
            d = date.fromisoformat(str(value))
        except (TypeError, ValueError):
            raise Invalid("invalid_date", f"{field} must be YYYY-MM-DD") from None
    hi = (today or utc_today()) + timedelta(days=future_days) if future_days else max_date(today)
    if not (MIN_DATE <= d <= hi):
        raise Invalid("invalid_date", f"{field} must be between {MIN_DATE.isoformat()} and {hi.isoformat()}")
    return d


def valid_tz(value: Any) -> str:
    """An IANA zone name (the same shape check as X-Time-Zone, then ZoneInfo)."""
    from backend.utils.request_tz import normalize
    name = normalize(value) if isinstance(value, str) else None
    if not name:
        raise Invalid("invalid_tz", "tz must be an IANA time zone")
    return name


def client_uuid(value: Any) -> str:
    if value is None:
        return str(uuid.uuid4())
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        raise Invalid("invalid_client_id", "client_id must be a UUID") from None


# ── Regimens ───────────────────────────────────────────────────────────────

def units_to_mg(units: float, concentration_mg_per_ml: float) -> float:
    """U-100: 1 unit = 0.01 mL. 20 units at 2.5 mg/mL = 0.5 mg."""
    return round(float(units) * ML_PER_UNIT * float(concentration_mg_per_ml), 4)


@dataclass
class RegimenInput:
    drug_id: str
    custom_name: Optional[str]
    compounded: bool
    route: str
    dose_mg: float
    entered_units: Optional[float]
    concentration_mg_per_ml: Optional[float]
    schedule: str
    interval_days: Optional[int]
    weekday: Optional[int]
    started_on: date

    def warnings(self, region: str = C.US) -> list[dict]:
        return C.warnings(self.drug_id, self.route, self.dose_mg, region)


def regimen_input(body: dict, today: Optional[date] = None) -> RegimenInput:
    drug = C.get(body.get("drug_id"))
    if drug is None:
        raise Invalid("invalid_drug", "drug_id must be a catalog id")
    name = clean_text(body.get("custom_name"), MAX_NAME, "invalid_name", "custom_name")
    if drug.custom_name and not name:
        raise Invalid("invalid_name", "custom_name is required for other / investigational")
    if not drug.custom_name:
        name = None
    route = body.get("route") or drug.route
    if route not in drug.routes:
        raise Invalid("invalid_route", "route must be one this medicine comes in")

    units = body.get("entered_units")
    conc = body.get("concentration_mg_per_ml")
    if units is not None or conc is not None:
        if route != C.INJECTION and units is not None:
            raise Invalid("invalid_units", "units are for injections only")
        if units is None or conc is None:
            raise Invalid("units_need_concentration",
                          "units need a concentration in mg/mL, and a concentration needs units")
        units = number(units, "invalid_units", "entered_units", 0, MAX_UNITS)
        conc = number(conc, "invalid_concentration", "concentration_mg_per_ml", 0, MAX_CONCENTRATION)
        dose = units_to_mg(units, conc)
        if not (0 < dose <= MAX_DOSE_MG):
            raise Invalid("invalid_dose", f"dose must be more than 0 and at most {MAX_DOSE_MG} mg")
    else:
        dose = number(body.get("dose_mg"), "invalid_dose", "dose_mg", 0, MAX_DOSE_MG)
        if dose is None:
            raise Invalid("invalid_dose", "dose_mg is required")
        dose = round(dose, 4)

    started = parse_date(body.get("started_on") or (today or utc_today()), "started_on", today)
    schedule = body.get("schedule") or drug.schedule
    if schedule not in C.SCHEDULES:
        raise Invalid("invalid_schedule", "schedule must be weekly, daily or every_n_days")
    interval, weekday = None, None
    if schedule == C.EVERY_N_DAYS:
        interval = body.get("interval_days")
        if isinstance(interval, bool) or not isinstance(interval, int) \
                or not (MIN_INTERVAL <= interval <= MAX_INTERVAL):
            raise Invalid("invalid_schedule", f"interval_days must be {MIN_INTERVAL} to {MAX_INTERVAL}")
    if schedule == C.WEEKLY:
        weekday = body.get("weekday")
        if weekday is None:
            weekday = started.weekday()
        if isinstance(weekday, bool) or not isinstance(weekday, int) or not (0 <= weekday <= 6):
            raise Invalid("invalid_schedule", "weekday must be 0 (Monday) to 6 (Sunday)")
    return RegimenInput(drug.id, name, drug.compounded, route, dose, units, conc, schedule,
                        interval, weekday, started)


def regimen_label(drug_id: str, custom_name: Optional[str]) -> str:
    d = C.get(drug_id)
    if d is None:
        return drug_id
    return custom_name if d.custom_name and custom_name else d.label


def series_key(drug_id: str, custom_name: Optional[str]) -> str:
    return f"other:{(custom_name or '').lower()}" if drug_id == C.OTHER else drug_id


# ── Doses ──────────────────────────────────────────────────────────────────

def parse_taken_at(value: Any, tz: str) -> datetime:
    """An aware datetime. A time with no offset is read in `tz`."""
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            raise Invalid("invalid_date", "taken_at must be an ISO 8601 time") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz))
    return dt


def local_date_of(taken_at: datetime, tz: str) -> date:
    """The day it was in the dose's own zone. Stored, so a viewer in another
    zone sees the same day (criterion 7)."""
    return taken_at.astimezone(ZoneInfo(tz)).date()


@dataclass
class DoseInput:
    status: str
    taken_at: Optional[datetime]
    tz: str
    local_date: date
    site: Optional[str]
    note: Optional[str]


def dose_input(body: dict, route: str, default_tz: Optional[str],
               today: Optional[date] = None) -> DoseInput:
    status = body.get("status") or "taken"
    if status not in STATUSES:
        raise Invalid("invalid_status", "status must be taken, late or missed")
    tz = valid_tz(body.get("tz") or default_tz)
    site = body.get("site")
    if site is not None:
        if site not in SITES:
            raise Invalid("invalid_site", "site must be one of the six injection sites")
        if route != C.INJECTION:
            raise Invalid("invalid_site", "a site is for injections only")
    note = clean_text(body.get("note"), MAX_NOTE, "invalid_note", "note")
    if status == "missed":
        if body.get("taken_at") is not None:
            raise Invalid("invalid_status", "a missed dose has no time")
        if body.get("local_date") is None:
            raise Invalid("invalid_date", "local_date is required for a missed dose")
        return DoseInput(status, None, tz, parse_date(body["local_date"], "local_date", today), None, note)
    if body.get("taken_at") is None:
        raise Invalid("invalid_date", "taken_at is required")
    taken = parse_taken_at(body["taken_at"], tz)
    local = local_date_of(taken, tz)
    parse_date(local, "taken_at", today)
    return DoseInput(status, taken, tz, local, site, note)


# ── Next dose ──────────────────────────────────────────────────────────────

def next_due(schedule: str, started_on: date, interval_days: Optional[int], weekday: Optional[int],
             last_record: Optional[date]) -> date:
    """The latest dose record's day plus the interval. Before the regimen's
    first dose (a new medicine, or just after a dose change, which starts a
    new regimen): weekly, the first chosen weekday on or after the start
    (start Wednesday, inject Sundays: that Sunday); otherwise the start.

    Local calendar days only, so a clock change can't move it: a weekly
    Monday dose stays on Monday across DST (criterion 7)."""
    if last_record is None:
        if schedule == C.WEEKLY and weekday is not None:
            return started_on + timedelta(days=(int(weekday) - started_on.weekday()) % 7)
        return started_on
    if schedule == C.DAILY:
        return last_record + timedelta(days=1)
    if schedule == C.EVERY_N_DAYS:
        return last_record + timedelta(days=int(interval_days or 1))
    w = started_on.weekday() if weekday is None else int(weekday)
    ahead = (w - last_record.weekday()) % 7 or 7
    return last_record + timedelta(days=ahead)


def next_dose(regimen: dict, doses: Iterable[dict], today: date) -> dict:
    """The NextDose object for one open regimen (docs/plans/hud-140-api.md)."""
    mine = [d for d in doses if d["regimen_id"] == regimen["id"]]
    last_record = max((d["local_date"] for d in mine), default=None)
    taken = [d for d in mine if d["status"] in ("taken", "late")]
    last = max(taken, key=lambda d: (d["local_date"], d.get("taken_at") or datetime.min.replace(tzinfo=timezone.utc)),
               default=None)
    due = next_due(regimen["schedule"], regimen["started_on"], regimen.get("interval_days"),
                   regimen.get("weekday"), last_record)
    return {"regimen_id": regimen["id"], "date": due.isoformat(), "due_today": due == today,
            "days_until": (due - today).days,
            "last_dose": ({"local_date": last["local_date"].isoformat(), "dose_mg": _num(last["dose_mg"]),
                           "status": last["status"]} if last else None)}


# ── Prompts (static, from what was logged; never about dose timing) ───────

PROMPT_A = "Severe abdominal pain can be serious. Contact a clinician promptly."
PROMPT_B = ("Vomiting or being unable to keep fluids down can be serious. "
            "Contact a clinician promptly.")
PROMPT_D = ("Insulin or a sulfonylurea taken with a GLP-1 medicine can raise the chance of "
            "low blood sugar. Talk to your prescriber.")
PROMPT_E = ("Tell the team doing your procedure that you take a GLP-1 medicine. It slows "
            "stomach emptying, which matters for sedation.")
# Not a prompt and not stored (privacy counsel): fixed text beside the
# "Prescribing information" link.
PREGNANCY_NOTE = "If you're pregnant or trying to conceive, talk to your prescriber about this medicine."


def prompts(symptoms: Iterable[dict], context: dict, today: date) -> list[dict]:
    """A, B, D, E, in that order, for what is logged and still in its window.

    `symptoms`: rows of {local_date, symptom, severity}. `context`:
    {"insulin_or_sulfonylurea": bool, "procedure_date": date | None}."""
    window_start = today - timedelta(days=PROMPT_DAYS - 1)
    rows = [s for s in symptoms if window_start - timedelta(days=1) <= s["local_date"] <= today]
    out = []

    a = [s["local_date"] for s in rows
         if s["symptom"] == "abdominal_pain" and s["severity"] >= 3 and s["local_date"] >= window_start]
    if a:
        out.append({"id": "A", "text": PROMPT_A,
                    "until": (max(a) + timedelta(days=PROMPT_DAYS - 1)).isoformat()})

    b: list[date] = []
    vomit = {s["local_date"] for s in rows if s["symptom"] == "vomiting" and s["severity"] >= 1}
    for s in rows:
        if s["local_date"] < window_start:
            continue
        if s["symptom"] == "vomiting" and s["severity"] >= 3:
            b.append(s["local_date"])
        if s["symptom"] == "cannot_keep_fluids_down" and s["severity"] >= 1:
            b.append(s["local_date"])
    for d in vomit:
        if d >= window_start and d - timedelta(days=1) in vomit:
            b.append(d)
    if b:
        out.append({"id": "B", "text": PROMPT_B,
                    "until": (max(b) + timedelta(days=PROMPT_DAYS - 1)).isoformat()})

    if context.get("insulin_or_sulfonylurea"):
        out.append({"id": "D", "text": PROMPT_D, "until": None})
    proc = context.get("procedure_date")
    if proc and proc >= today:
        out.append({"id": "E", "text": PROMPT_E, "until": proc.isoformat()})
    return out


# ── Series ─────────────────────────────────────────────────────────────────

def days_between(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def parse_range(frm: Any, to: Any, today: date) -> tuple[date, date]:
    end = parse_date(to, "to", today) if to else today
    start = parse_date(frm, "from", today) if frm else end - timedelta(days=89)
    if start > end:
        raise Invalid("invalid_range", "from must be on or before to")
    if (end - start).days + 1 > MAX_SERIES_DAYS:
        raise Invalid("invalid_range", "the range is at most 3 years")
    return start, end


def adjusted_weight(weight_kg: float, height_cm: Optional[float]) -> tuple[float, bool]:
    """Adjusted body weight when a height is on record and BMI is above 25:
    the weight at BMI 25 for that height plus 40% of the excess. Applied from
    BMI 25 upward, so it rises smoothly with no step (nutritionist, review
    N3). (weight, adjusted?)."""
    try:
        h = float(height_cm) / 100 if height_cm else None
    except (TypeError, ValueError):
        h = None
    if not h or not (1.0 <= h <= 2.5):
        return weight_kg, False
    if weight_kg / (h * h) <= ADJUST_AT_BMI:
        return weight_kg, False
    ref = REFERENCE_BMI * h * h
    return round(ref + ADJUST_FRACTION * (weight_kg - ref), 1), True


def floor_g(basis_kg: Optional[float]) -> Optional[int]:
    return round(FLOOR_G_PER_KG * basis_kg) if basis_kg is not None else None


def protein_floor(days: list[dict]) -> Optional[dict]:
    """The caption's floor (decision 6): the last day in the range with a
    weight. The same per-day weight as each day's floor_g and under_floor
    (one weight for both, review N2)."""
    last = next((d for d in reversed(days) if d.get("_basis") is not None), None)
    if last is None:
        return None
    return {"g_per_kg": FLOOR_G_PER_KG, "grams": last["floor_g"], "weight_kg": round(last["_basis"], 1),
            "weighed_on": last["_weighed_on"], "as_of": last["date"], "basis": "7_day_mean",
            "adjusted": last["_adjusted"], "actual_weight_kg": last["weight_kg"]}


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


# ── Labs against dose periods (HUD-150) ────────────────────────────────────

# The lab results /glp1 draws: HbA1c, glucose, lipids and ALT, by the
# registry's canonical id. Nothing else leaves the lab tables through here.
# Values are in the person's lab unit setting where the registry converts it
# (US conventional), else as stored; the range is the lab's printed one.
LAB_IDS = ("hba1c", "glucose", "ldl_cholesterol", "triglycerides", "alt")


def lab_row(date_, canonical_id, name, value, unit, low, high, comparator) -> dict:
    """One lab result for the series: the stored value, with
    the lab's own reference range (a bound it didn't print is null, never a
    guess) and the comparator a one-sided range was printed with."""
    def num(v):
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    return {"date": str(date_)[:10], "canonical_id": canonical_id, "name": name,
            "value": value, "unit": unit, "reference_low": num(low),
            "reference_high": num(high), "range_comparator": comparator}


def convert_labs(labs: list[dict], pref: str, lab_units) -> list[dict]:
    """The labs in US conventional units when the person asks for them (SI
    leaves rows as stored), the value and its range together, the way the blood-test pages show them. A row that
    can't convert whole keeps the unit it was stored in, and says so."""
    rows = [{"canonical_id": x["canonical_id"], "unit": x["unit"], "value": x["value"],
             "reference_low": x["reference_low"], "reference_high": x["reference_high"],
             "biomarker_name": x["name"], "_i": i} for i, x in enumerate(labs)]
    out = []
    for r in lab_units.apply_to_rows(rows, pref):
        base = labs[r["_i"]]
        out.append({**base, "value": r["value"], "unit": r["unit"],
                    "reference_low": r["reference_low"], "reference_high": r["reference_high"]})
    return out


def hba1c_before_after(labs: list[dict], first_dose: Optional[date]) -> Optional[dict]:
    """HbA1c reflects about three months, so it is never drawn against dose
    timing: the latest result on or before the first dose, and the latest
    after it. Either side may be absent; null when there are no results.
    The two carry their own units: a pair in different units is shown as two
    values, never a difference."""
    pts = sorted((x for x in labs if x["canonical_id"] == "hba1c" and x["value"] is not None),
                 key=lambda x: x["date"])
    if not pts or first_dose is None:
        return None
    fd = first_dose.isoformat()
    before = [x for x in pts if x["date"] <= fd]
    after = [x for x in pts if x["date"] > fd]
    return {"first_dose": fd, "before": before[-1] if before else None,
            "after": after[-1] if after else None}


def hrv_choice(oura: dict, apple: dict) -> tuple[Optional[str], dict]:
    """One HRV source for the whole range (HUD-145): Oura when it has any
    reading in range, else Apple Health, else none. Never mixed day by day:
    Oura reports a nightly RMSSD and Apple Health an SDNN, so joining them
    would draw a step that isn't in the body. ({date: ms}, by source.)"""
    oura = {d: v for d, v in (oura or {}).items() if v is not None}
    if oura:
        return "oura", oura
    apple = {d: v for d, v in (apple or {}).items() if v is not None}
    if apple:
        return "apple_health", apple
    return None, {}


def build_days(start: date, end: date, food: dict, weighins: list[dict], rhr: dict,
               height_cm: Optional[float], hrv: Optional[dict] = None) -> list[dict]:
    """One row per day. Gaps are None, never 0 (criterion 13).

    food: {date: {"calories", "protein", "alcohol"}} for days with entries.
    weighins: [{"date", "weight", "fat_ratio"}], plausible weights only,
      including the 6 days before `start` so the first 7-day means are whole.
    rhr: {date: lowest heart rate}.
    hrv: {date: ms}, from the one source hrv_choice() picked."""
    hrv = hrv or {}
    # One value per day first (review N5): three weigh-ins on Monday and one
    # on Tuesday are two days in the 7-day mean, not four readings.
    readings: dict[date, list[dict]] = {}
    for w in weighins:
        readings.setdefault(w["date"], []).append(w)
    daily: dict[date, dict] = {}
    for d, ws in readings.items():
        with_fat = [w for w in ws if w.get("fat_ratio") is not None]
        daily[d] = {
            "weight": _mean([w["weight"] for w in ws]),
            "fat": _mean([w["weight"] * w["fat_ratio"] / 100 for w in with_fat]),
            "ffm": _mean([w["weight"] - w["weight"] * w["fat_ratio"] / 100 for w in with_fat]),
        }
    out = []
    for d in days_between(start, end):
        window = [(d - timedelta(days=i), daily[d - timedelta(days=i)]) for i in range(7)
                  if d - timedelta(days=i) in daily]
        weight = _mean([v["weight"] for _, v in window])
        fat = _mean([v["fat"] for _, v in window])
        ffm = _mean([v["ffm"] for _, v in window])
        f = food.get(d)
        protein = round(f["protein"] or 0, 1) if f else None
        basis = adjusted = None
        if weight is not None:
            basis, adjusted = adjusted_weight(weight, height_cm)
        per_kg = under = None
        if protein is not None and basis is not None:
            per_kg = round(protein / basis, 2)
            under = protein < FLOOR_G_PER_KG * basis
        out.append({
            "date": d.isoformat(),
            "calories": round(f["calories"] or 0) if f else None,
            "protein_g": protein,
            "alcohol_drinks": round(f.get("alcohol") or 0, 2) if f else None,
            "weight_kg": round(weight, 1) if weight is not None else None,
            "fat_mass_kg": round(fat, 1) if fat is not None else None,
            "fat_free_mass_kg": round(ffm, 1) if ffm is not None else None,
            # That day's own readings only (not the 7-day mean): the weekly
            # fat-free mass chart counts real weigh-in days with it.
            "fat_free_mass_day_kg": round(daily[d]["ffm"], 2) if d in daily and daily[d]["ffm"] is not None else None,
            "resting_hr": int(rhr[d]) if rhr.get(d) is not None else None,
            "hrv_ms": round(float(hrv[d])) if hrv.get(d) is not None else None,
            "protein_g_per_kg": per_kg,
            # One weight for the floor line and the count (review N2): this
            # day's 7-day mean, adjusted the same way.
            "floor_g": floor_g(basis),
            "under_floor": under,
            # For protein_floor(); stripped before the response.
            "_basis": basis, "_adjusted": bool(adjusted),
            # Unrounded, for the per-period headline's arithmetic.
            "_weight": weight, "_fat": fat,
            "_weighed_on": max(x for x, _ in window).isoformat() if window else None,
        })
    return out


def markers(regimens: list[dict], start: date, end: date) -> list[dict]:
    """A marker at each regimen start in range: "1 mg" for the first of a
    drug, "0.5 → 1 mg" for a change."""
    out = []
    prev: dict[str, Any] = {}
    for r in sorted(regimens, key=lambda r: (r["started_on"], r["id"])):
        key = series_key(r["drug_id"], r.get("custom_name"))
        before = prev.get(key)
        prev[key] = r["dose_mg"]
        if not (start <= r["started_on"] <= end):
            continue
        if before is None:
            label, kind = f"{C.fmt_mg(r['dose_mg'])} mg", "start"
        else:
            label, kind = f"{C.fmt_mg(before)} → {C.fmt_mg(r['dose_mg'])} mg", "change"
        out.append({"date": r["started_on"].isoformat(), "regimen_id": r["id"], "series": key,
                    "kind": kind, "label": label})
    return out


def injection_days(regimens: list[dict], doses: list[dict], start: date, end: date) -> list[dict]:
    """Taken doses of weekly and every-N-days regimens only."""
    ticks = {r["id"]: r for r in regimens if r["schedule"] in (C.WEEKLY, C.EVERY_N_DAYS)}
    out = []
    for d in sorted(doses, key=lambda d: (d["local_date"], d["id"])):
        r = ticks.get(d["regimen_id"])
        if r and d["status"] in ("taken", "late") and start <= d["local_date"] <= end:
            out.append({"date": d["local_date"].isoformat(), "regimen_id": r["id"],
                        "series": series_key(r["drug_id"], r.get("custom_name"))})
    return out


def periods(regimens: list[dict], days: list[dict], start: date, end: date) -> list[dict]:
    """The per-regimen table (criterion 13: gaps counted, not averaged)."""
    by_date = {d["date"]: d for d in days}
    out = []
    for r in sorted(regimens, key=lambda r: (r["started_on"], r["id"])):
        lo = max(r["started_on"], start)
        hi = min(r["ended_on"] or end, end)
        if lo > hi:
            continue
        span = [by_date[d.isoformat()] for d in days_between(lo, hi) if d.isoformat() in by_date]
        averaged = [d for d in span if d["protein_g_per_kg"] is not None]
        out.append({
            "regimen_id": r["id"], "label": regimen_label(r["drug_id"], r.get("custom_name")),
            "dose_mg": _num(r["dose_mg"]), "started_on": r["started_on"].isoformat(),
            "ended_on": r["ended_on"].isoformat() if r["ended_on"] else None,
            # Days with food logged, weight or not (review N1); the average
            # and the under-floor count use days_averaged (food and weight).
            "days": len(span), "days_logged": sum(1 for d in span if d["protein_g"] is not None),
            "days_averaged": len(averaged),
            "days_no_food": sum(1 for d in span if d["protein_g"] is None),
            "days_no_weight": sum(1 for d in span if d["weight_kg"] is None),
            "avg_protein_g_per_kg": (round(sum(d["protein_g_per_kg"] for d in averaged) / len(averaged), 2)
                                     if averaged else None),
            "days_under_floor": sum(1 for d in averaged if d["under_floor"]),
            **period_change(span),
        })
    return out


FAT_SHARE_MIN_KG = 1.5


def period_change(span: list[dict]) -> dict:
    """The period's headline (HUD-145): the 7-day mean weight on its first
    and last day with one, and the share of that change that is fat mass.

    Fat share needs a fat mass on both of those days; it is left out when
    either is missing, when weight moved less than FAT_SHARE_MIN_KG, when
    fat moved more than weight, or when the two moved in opposite directions. Days are counted between the two readings, not the period's
    calendar span, so "over 35 days" is the stretch the figure covers. Both
    ends must rest on different weigh-ins."""
    none = {"weight_from": None, "weight_to": None, "weight_start_kg": None, "weight_end_kg": None,
            "weight_change_kg": None, "weight_days": None, "fat_mass_change_kg": None,
            "fat_share_pct": None, "body_source": None}
    weighed = [d for d in span if d.get("_weight") is not None]
    if len(weighed) < 2:
        return none
    a, b = weighed[0], weighed[-1]
    # One weigh-in fills seven days of means; two ends drawn from the same
    # readings are no change at all, so there is no headline.
    if a.get("_weighed_on") == b.get("_weighed_on"):
        return none
    dw = b["_weight"] - a["_weight"]
    out = dict(none)
    out.update({"weight_from": a["date"], "weight_to": b["date"],
                "weight_start_kg": round(a["_weight"], 1), "weight_end_kg": round(b["_weight"], 1),
                "weight_change_kg": round(dw, 1),
                "weight_days": (date.fromisoformat(b["date"]) - date.fromisoformat(a["date"])).days,
                "body_source": "withings"})
    if a.get("_fat") is not None and b.get("_fat") is not None:
        df = b["_fat"] - a["_fat"]
        out["fat_mass_change_kg"] = round(df, 1)
        # The physician's rule: no share when the two moved in opposite
        # directions, when fat moved more than weight (a share over 100%), or
        # when weight moved under FAT_SHARE_MIN_KG, where scale body fat is
        # mostly noise.
        if (abs(dw) >= FAT_SHARE_MIN_KG and abs(df) <= abs(dw)
                and (df == 0 or (df > 0) == (dw > 0))):
            out["fat_share_pct"] = round(100 * df / dw)
    return out


def _num(x):
    if x is None:
        return None
    x = float(x)
    return int(x) if x == int(x) else round(x, 4)


# ── Day since dose (HUD-452, plan 2.1) ─────────────────────────────────────

GRID_DAYS = 7           # columns: day 0 (the dose day) to day 6
GRID_MIN_N = 3          # a cell with fewer entries than this is empty (value None)
GRID_MIN_KCAL = 500     # a food day under this is a partly logged day, not an intake day


def dose_day_grid(dose_dates: list[date], symptom_rows: list[dict], food: dict,
                  start: date, end: date, today: Optional[date] = None) -> dict:
    """Symptoms and intake by day since the last dose.

    dose_dates: local dates of taken and late doses (any medicine), all time.
    symptom_rows: [{"date": date, "symptom", "severity"}] in range; a day with
      no entry is absent, so it never counts as 0. A logged 0 does count.
    food: {date: {"calories", "protein"}} for days with food logged. Intake
      counts only days at or above GRID_MIN_KCAL logged and never `today`,
      which is still being logged: a snack is not a day's eating.

    A day's offset is days since the newest dose on or before it, and it counts
    only when that offset is under GRID_DAYS (a day after a skipped week has no
    offset). Cells carry their n; below GRID_MIN_N the value is None. Means
    only: no coefficients, no comparison to anything."""
    doses = sorted(set(dose_dates))

    def offset(d: date) -> Optional[int]:
        prev = None
        for x in doses:
            if x > d:
                break
            prev = x
        if prev is None:
            return None
        k = (d - prev).days
        return k if k < GRID_DAYS else None

    def cell(vals: list[float], digits: int) -> dict:
        n = len(vals)
        return {"n": n, "value": round(sum(vals) / n, digits) if n >= GRID_MIN_N else None}

    sym: dict[str, list[list[float]]] = {}
    for r in symptom_rows:
        if not (start <= r["date"] <= end):
            continue
        k = offset(r["date"])
        if k is None:
            continue
        sym.setdefault(r["symptom"], [[] for _ in range(GRID_DAYS)])[k].append(float(r["severity"]))
    cal = [[] for _ in range(GRID_DAYS)]
    pro = [[] for _ in range(GRID_DAYS)]
    for d, f in food.items():
        if not (start <= d <= end) or (today is not None and d >= today):
            continue
        if (f.get("calories") or 0) < GRID_MIN_KCAL:
            continue
        k = offset(d)
        if k is None:
            continue
        if f.get("calories") is not None:
            cal[k].append(float(f["calories"]))
        if f.get("protein") is not None:
            pro[k].append(float(f["protein"]))
    return {
        "from": start.isoformat(), "to": end.isoformat(),
        "days": GRID_DAYS, "min_n": GRID_MIN_N, "min_kcal": GRID_MIN_KCAL,
        "symptoms": [{"symptom": s, "cells": [cell(sym[s][k], 2) for k in range(GRID_DAYS)]}
                     for s in SYMPTOMS if s in sym],
        "calories": [cell(cal[k], 0) for k in range(GRID_DAYS)],
        "protein": [cell(pro[k], 0) for k in range(GRID_DAYS)],
    }
