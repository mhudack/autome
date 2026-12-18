"""The weekly digest (HUD-43): one email and one push a week, from the
person's own numbers.

Nothing here calls a model. Every sentence is a fixed template filled with a
number computed by a query, so the digest is facts only (CLAUDE.md, "Don't
editorialize") and costs nothing to produce. The weekly cron job
(`scripts/weekly-digest.sh`, calling `POST /api/internal/digest/run`) asks the
app to run `run`; an operator's "send now" runs `send_one` for their own account.

What it may carry, by construction: the metrics in METRICS below (sleep,
heart rate and HRV, steps, workouts, food, alcohol, caffeine, weight). A
metric id is the only thing the email kind accepts (`check_facts`), so a
genotype, a finding, a condition or a medication has no way in; the genetic
words are also refused by name, belt and braces. Lab values drawn in the window, and one
reminder line when a flagged result is past its retest interval
(services/lab_retest.py, HUD-402), ride in the same list as the "lab" and
"retest" facts; a lab's name comes from the registry by canonical id, never
from text. The retest line never names the test.

The window is the 7 days ending yesterday (UTC) against the 7 before. A
person gets a digest only if at least two kinds of source (sleep, activity,
food, body) have data in the window.
One per person per week: the ledger row (notification_sends, kind
`weekly_digest`, local_date = the window's last day) is claimed before the
send, the way the gratitude prompt does, and the email's dedupe key carries
the same date. A claimed row whose send never happened is not retried: a
missed digest is better than two.

Opt-out: preference `digest.enabled` (default true), shared by the email and
the push, and the email's own unsubscribe link, which turns the same
preference off (routers/email_admin.py).
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional

logger = logging.getLogger(__name__)

KIND = "weekly_digest"
PREF_KEY = "digest.enabled"
MIN_SOURCES = 2
MIN_NIGHTS = 2  # of each kind, for the alcohol-and-sleep comparison
# Which kind of source each metric comes from. A digest needs data from at
# least MIN_SOURCES of these, so it always connects more than one thing.
SOURCE = {"sleep_hours": "sleep", "hrv": "sleep", "resting_hr": "sleep", "steps": "activity",
          "workouts": "activity", "calories": "food", "alcohol_drinks": "food", "caffeine_mg": "food",
          "weight_kg": "body", "weight_lb": "body", "weight_st": "body", "lab": "labs"}
# HUD-425: the weigh-in is said in the person's units.body_weight. One metric
# id per unit, so check_facts stays a fixed list: the value is kg for
# weight_kg and pounds for weight_lb and weight_st (stone is shown as
# "15 st 3 lb", and a change between weigh-ins in pounds). At most one.
WEIGHT_METRIC = {"kg": "weight_kg", "lb": "weight_lb", "st": "weight_st"}
WEIGHTS = frozenset(WEIGHT_METRIC.values())

# metric id -> (unit label, decimals, "higher is..." none: we don't judge).
# `sentence` takes the formatted value. The change clause, when there is a
# prior week, is added by `_sentence`.
METRICS: dict[str, dict] = {
    "sleep_hours": {"decimals": 1, "line": "Sleep averaged {v} hours a night"},
    "hrv": {"decimals": 0, "line": "Overnight HRV averaged {v} ms"},
    "resting_hr": {"decimals": 0, "line": "Lowest overnight heart rate averaged {v} bpm"},
    "steps": {"decimals": 0, "line": "You averaged {v} steps a day", "thousands": True},
    "workouts": {"decimals": 0, "line": "You logged {v} workouts", "singular": "You logged 1 workout"},
    "calories": {"decimals": 0, "line": "Your logged food averaged {v} calories on the {n} {days} you logged it",
                 "thousands": True, "days": True},
    "alcohol_drinks": {"decimals": 0, "line": "You logged {v} alcoholic drinks",
                       "singular": "You logged 1 alcoholic drink"},
    "caffeine_mg": {"decimals": 0, "line": "Caffeine averaged {v} mg on the {n} {days} you logged it", "days": True},
    "weight_kg": {"decimals": 1, "line": "Your last weigh-in was {v} kg", "diff": "kg"},
    "weight_lb": {"decimals": 1, "line": "Your last weigh-in was {v} lb", "diff": "lb"},
    "weight_st": {"decimals": 0, "line": "Your last weigh-in was {v}", "diff": "lb", "stone": True},
}
# Cross-source facts. `with`/`without`: average hours of sleep on the nights
# after a day with alcohol logged, and after the others.
CROSS = "alcohol_sleep"
LAB = "lab"
RETEST = "retest"
NAMES = frozenset(METRICS) | {CROSS, LAB, RETEST}
MAX_LABS = 8
# Not blood work: other things the registry also lists.
_NOT_LAB_CATEGORIES = frozenset({"Heart & circulation", "ECG", "Eyes", "Body"})
_UNIT_RE = __import__("re").compile(r"[A-Za-z0-9µμ/%^*.\- ]{1,16}")
# Never in a digest, however a caller spells it.
GENETIC_WORDS = ("genotype", "rsid", "apoe", "prs", "pgx", "finding", "score", "variant", "snp",
                 "genome", "polygenic", "pharmacogen", "allele")
_FACT_KEYS = {"metric", "value", "prior", "days"}
_CROSS_KEYS = {"metric", "with", "without", "nights_with", "nights_without"}
MAX_FACTS = 20


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) < 1e9


def check_facts(v) -> None:
    """A Kind.values rule: a list of {metric, value[, prior]} with a known
    metric and plain numbers, or the one cross-source shape."""
    if not isinstance(v, (list, tuple)) or not v or len(v) > MAX_FACTS:
        raise ValueError("facts must be a list of 1 to 20")
    seen = set()
    for f in v:
        if not isinstance(f, dict):
            raise ValueError("a fact is a mapping")
        m = f.get("metric")
        if not isinstance(m, str) or m not in NAMES or any(w in m.lower() for w in GENETIC_WORDS):
            raise ValueError("unknown metric")
        if m in seen:
            raise ValueError("one fact per metric")
        if m == LAB:
            _check_lab(f, seen)
            continue
        seen.add(m)
        if len(seen & WEIGHTS) > 1:
            raise ValueError("one weight per digest")
        if m == RETEST:
            if set(f) != {"metric", "value"} or f["value"] != 1:
                raise ValueError("bad retest fact")
            continue
        if m == CROSS:
            if set(f) != _CROSS_KEYS or not all(_num(f[k]) for k in _CROSS_KEYS - {"metric"}):
                raise ValueError("bad cross-source fact")
            if f["nights_with"] < 1 or f["nights_without"] < 1:
                raise ValueError("bad cross-source fact")
            continue
        if not set(f) <= _FACT_KEYS or not _num(f.get("value")):
            raise ValueError("bad fact")
        if METRICS[m].get("days") and not (_num(f.get("days")) and 1 <= f["days"] <= 7):
            raise ValueError("this metric needs the number of days logged")
        if "prior" in f and f["prior"] is not None and not _num(f["prior"]):
            raise ValueError("bad fact")


def lab_name(marker) -> Optional[str]:
    """The registry's display name for a lab marker id, or None when the id
    isn't a blood-work marker."""
    from .biomarker_registry import REGISTRY
    row = REGISTRY.get(marker) if isinstance(marker, str) else None
    return row[0] if row and row[3] not in _NOT_LAB_CATEGORIES else None


def _check_lab(f: dict, seen: set) -> None:
    """{metric: 'lab', marker, value, month, day[, unit]}: one result drawn in
    the window. The marker is a registry id, so the name is ours."""
    if not set(f) <= {"metric", "marker", "value", "month", "day", "unit"} or lab_name(f.get("marker")) is None:
        raise ValueError("bad lab fact")
    if ("lab", f["marker"]) in seen:
        raise ValueError("one fact per metric")
    seen.add(("lab", f["marker"]))
    if sum(1 for k in seen if isinstance(k, tuple)) > MAX_LABS:
        raise ValueError("too many labs")
    if not (_num(f.get("value")) and _num(f.get("month")) and _num(f.get("day"))
            and 1 <= f["month"] <= 12 and 1 <= f["day"] <= 31):
        raise ValueError("bad lab fact")
    u = f.get("unit")
    if u is not None and not (isinstance(u, str) and _UNIT_RE.fullmatch(u)):
        raise ValueError("bad lab unit")


def _fmt(metric: str, x: float) -> str:
    from .units import format_number, format_stone
    spec = METRICS[metric]
    if spec.get("stone"):
        return format_stone(x)
    # One rounding rule with the app (services/units.py, HUD-425).
    return format_number(x, spec["decimals"], thousands=bool(spec.get("thousands")))


def _change(value: float, prior: Optional[float], diff: Optional[str] = None) -> str:
    if prior is None or prior <= 0:
        return ""
    from .units import format_number, round_half_up
    if diff:
        d = round_half_up(value - prior, 1)
        if d == 0:
            return ", the same as the week before"
        return f", {'up' if d > 0 else 'down'} {format_number(abs(d), 1)} {diff} from the week before"
    pct = int(round_half_up((value - prior) / prior * 100))
    if pct == 0:
        return ", the same as the week before"
    return f", {'up' if pct > 0 else 'down'} {abs(pct)}% from the week before"


def sentence(f: dict) -> str:
    m = f["metric"]
    if m == RETEST:
        return "A lab result is due for a retest."
    if m == LAB:
        from .units import format_number
        v = f["value"]
        a = abs(v)
        text = format_number(v, 0 if a >= 100 else 1 if a >= 10 else 2 if a >= 0.1 else 3)
        unit = f" {f['unit']}" if f.get("unit") else ""
        return (f"{lab_name(f['marker'])} was {text}{unit}, drawn {_MONTHS[int(f['month']) - 1]} "
                f"{int(f['day'])}.")
    if m == CROSS:
        n, k = int(f["nights_with"]), int(f["nights_without"])
        from .units import format_number
        return (f"Sleep averaged {format_number(f['with'], 1)} hours after {n} {'night' if n == 1 else 'nights'} "
                f"with alcohol logged and {format_number(f['without'], 1)} hours after {k} "
                f"{'night' if k == 1 else 'nights'} without.")
    spec = METRICS[m]
    v = f["value"]
    if m in ("workouts", "alcohol_drinks") and _fmt(m, v) == "1" and "singular" in spec:
        line = spec["singular"]
    else:
        n = int(f.get("days", 0))
        line = spec["line"].format(v=_fmt(m, v), n=n, days="day" if n == 1 else "days")
    return line + _change(v, f.get("prior"), spec.get("diff")) + "."


def blocks(context: dict) -> dict:
    """Kind.blocks: {template variable: (text, html)}. Every character is
    escaped here; render inserts the HTML as it is."""
    import html as _html
    lines = [sentence(f) for f in context["facts"]]
    text = "\n".join(f"- {s}" for s in lines)
    markup = "\n".join(
        f'<p style="margin:0 0 8px 0;">{_html.escape(s, quote=True)}</p>' for s in lines)
    return {"facts": (text, markup)}


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_PERIOD_RE = __import__("re").compile(r"^[A-Z][a-z]{2} \d{1,2} to [A-Z][a-z]{2} \d{1,2}$")


def check_period(v) -> None:
    """A Kind.values rule: 'Oct 19 to Oct 25', nothing else."""
    if not isinstance(v, str) or not _PERIOD_RE.match(v):
        raise ValueError("period must look like 'Oct 19 to Oct 25'")


def period_label(today: date) -> str:
    """The window as US-format dates, built by hand so the server's locale
    can't change it."""
    lo, hi = window(today)[:2]
    return f"{_MONTHS[lo.month - 1]} {lo.day} to {_MONTHS[hi.month - 1]} {hi.day}"


# ─── Gathering ───────────────────────────────────────────────────────

def window(today: date) -> tuple[date, date, date, date]:
    """(start, end, prior_start, prior_end), all inclusive: the 7 days ending
    yesterday, and the 7 before."""
    end = today - timedelta(days=1)
    start = end - timedelta(days=6)
    return start, end, start - timedelta(days=7), start - timedelta(days=1)


def _avg(conn, sql: str, params) -> Optional[float]:
    row = conn.execute(sql, params).fetchone()
    v = list(row.values())[0] if row else None
    return float(v) if v is not None else None


def _period(conn, user_id: int, lo: date, hi: date) -> dict:
    """The raw numbers for one 7-day period: metric id -> value (or absent)."""
    p = (user_id, lo.isoformat(), hi.isoformat())
    out: dict = {}
    sleep = _avg(conn, "SELECT AVG(total_sleep_duration) FROM oura_sleep_sessions WHERE user_id = %s "
                 "AND day BETWEEN %s AND %s AND type = 'long_sleep' AND total_sleep_duration > 0", p)
    if sleep is not None:
        out["sleep_hours"] = sleep / 3600
    if "sleep_hours" not in out:
        apple = _avg(conn, "SELECT AVG(asleep_seconds) FROM apple_health_sleep_sessions WHERE user_id = %s "
                     "AND day BETWEEN %s AND %s AND is_primary AND asleep_seconds > 0", p)
        if apple is not None:
            out["sleep_hours"] = apple / 3600
    for metric, col in (("hrv", "average_hrv"), ("resting_hr", "lowest_heart_rate")):
        v = _avg(conn, f"SELECT AVG({col}) FROM oura_sleep_sessions WHERE user_id = %s "
                 f"AND day BETWEEN %s AND %s AND type = 'long_sleep' AND {col} > 0", p)
        if v is not None:
            out[metric] = v
    steps = _avg(conn, "SELECT AVG(steps) FROM oura_daily_activity WHERE user_id = %s "
                 "AND day BETWEEN %s AND %s AND steps > 0", p)
    if steps is None:
        steps = _avg(conn, "SELECT AVG(value) FROM apple_health_daily_totals WHERE user_id = %s "
                     "AND metric = 'steps' AND day BETWEEN %s AND %s AND value > 0", p)
    if steps is not None:
        out["steps"] = steps
    n = conn.execute("SELECT COUNT(*) AS n FROM oura_workouts WHERE user_id = %s AND day BETWEEN %s AND %s",
                     p).fetchone()["n"]
    if n:
        out["workouts"] = float(n)
    food = conn.execute(
        "SELECT AVG(day_cal) AS cal, COUNT(*) AS days, AVG(day_caf) FILTER (WHERE day_caf > 0) AS caf, "
        "COUNT(*) FILTER (WHERE day_caf > 0) AS caf_days, SUM(day_alc) AS alc FROM ("
        "  SELECT log_date, SUM(COALESCE(calories, 0)) AS day_cal, SUM(COALESCE(caffeine, 0)) AS day_caf, "
        "         SUM(COALESCE(alcohol_drinks, 0)) AS day_alc "
        "  FROM food_log WHERE user_id = %s AND log_date BETWEEN %s AND %s GROUP BY log_date "
        "  HAVING SUM(COALESCE(calories, 0)) > 0) d", p).fetchone()
    if food and food["cal"] is not None:
        out["calories"] = float(food["cal"])
        out["_days_calories"] = int(food["days"])
        if food["caf"] is not None:
            out["caffeine_mg"] = float(food["caf"])
            out["_days_caffeine_mg"] = int(food["caf_days"])
        if food["alc"]:
            out["alcohol_drinks"] = float(food["alc"])
    w = conn.execute("SELECT weight FROM withings_measurements WHERE user_id = %s AND weight IS NOT NULL "
                     "AND COALESCE(is_outlier, FALSE) = FALSE "
                     "AND date BETWEEN %s AND %s ORDER BY timestamp DESC LIMIT 1", p).fetchone()
    if w and w["weight"]:
        out["weight_kg"] = float(w["weight"])
    return out


def _weigh_in_units(period: dict, unit: str) -> None:
    """The period's weight (kg, from _period) as the metric for `unit`."""
    from .units import weight_value
    if "weight_kg" in period:
        kg = period.pop("weight_kg")
        period[WEIGHT_METRIC.get(unit, "weight_kg")] = weight_value(kg, unit if unit in WEIGHT_METRIC else "kg")


def _cross(conn, user_id: int, lo: date, hi: date) -> Optional[dict]:
    """Average sleep (hours) after a day with alcohol logged vs after a day
    without, over the window's nights that have both a food log day and a
    sleep session, at least MIN_NIGHTS of each. Oura files a night under the
    day it ends, so a session on day D follows the food log of D-1; the
    sessions are the window's own (lo to hi), the same as the sleep average."""
    rows = conn.execute(
        "SELECT (f.day_alc > 0) AS drank, s.hours FROM ("
        "  SELECT log_date, SUM(COALESCE(alcohol_drinks, 0)) AS day_alc FROM food_log "
        "  WHERE user_id = %s AND log_date BETWEEN %s AND %s GROUP BY log_date "
        "  HAVING SUM(COALESCE(calories, 0)) > 0) f "
        "JOIN (SELECT day::date AS day, AVG(total_sleep_duration) / 3600.0 AS hours FROM oura_sleep_sessions "
        "      WHERE user_id = %s AND type = 'long_sleep' AND total_sleep_duration > 0 "
        "      AND day BETWEEN %s AND %s GROUP BY day) s ON s.day = f.log_date + 1",
        (user_id, (lo - timedelta(days=1)).isoformat(), (hi - timedelta(days=1)).isoformat(), user_id,
         lo.isoformat(), hi.isoformat())).fetchall()
    w = [float(r["hours"]) for r in rows if r["drank"]]
    wo = [float(r["hours"]) for r in rows if not r["drank"]]
    if len(w) < MIN_NIGHTS or len(wo) < MIN_NIGHTS:
        return None
    return {"metric": CROSS, "with": sum(w) / len(w), "without": sum(wo) / len(wo),
            "nights_with": len(w), "nights_without": len(wo)}


def _labs(conn, user_id: int, lo: date, hi: date) -> list[dict]:
    """Blood results drawn in the window: the latest draw of each marker, in
    the unit it was printed in, at most MAX_LABS, in registry order."""
    rows = conn.execute(
        "SELECT DISTINCT ON (b.canonical_id) b.canonical_id, b.value, b.unit, r.test_date "
        "FROM blood_test_results b JOIN blood_test_reports r ON b.report_id = r.id "
        "WHERE r.user_id = %s AND r.test_date BETWEEN %s AND %s AND b.value IS NOT NULL "
        "AND b.canonical_id IS NOT NULL AND b.unresolved IS NULL AND b.value_comparator IS NULL "
        "ORDER BY b.canonical_id, r.test_date DESC, b.id DESC",
        (user_id, lo.isoformat(), hi.isoformat())).fetchall()
    out = []
    for r in rows:
        # A row the lab printed as "<0.3" is stored as the bare number; saying it
        # as a measurement would be wrong, so those are filtered in the query.
        # One odd stored value (NaN, huge) must not stop the week's digest.
        if lab_name(r["canonical_id"]) is None or not _num(float(r["value"])):
            continue
        d = date.fromisoformat(str(r["test_date"])[:10])
        f = {"metric": LAB, "marker": r["canonical_id"], "value": float(r["value"]),
             "month": d.month, "day": d.day}
        unit = (r["unit"] or "").strip()
        if unit and _UNIT_RE.fullmatch(unit):
            f["unit"] = unit
        out.append(f)
    return out[:MAX_LABS]


def retest_due(conn, user_id: int, hi: date) -> bool:
    """Is any marker's latest result flagged by the lab (high, low or
    abnormal, never critical) and due for a retest in the window ending
    `hi`? A later result in range is the latest, so it clears the reminder.
    A NULL flag_critical (rows before m176) counts as not critical, as in
    blood_flag_actions. Stateless on purpose: if the one qualifying week sends
    no digest (opted out, under two sources), that interval's reminder is
    skipped until the next multiple."""
    from .lab_retest import RETEST_DAYS, reminder_due
    rows = conn.execute(
        "SELECT DISTINCT ON (b.canonical_id) b.canonical_id, b.flag, b.flag_critical, r.test_date "
        "FROM blood_test_results b JOIN blood_test_reports r ON b.report_id = r.id "
        "WHERE r.user_id = %s AND r.test_date <= %s AND b.canonical_id = ANY(%s) "
        "AND b.unresolved IS NULL "
        "ORDER BY b.canonical_id, r.test_date DESC, b.id DESC",
        (user_id, hi.isoformat(), list(RETEST_DAYS))).fetchall()
    for r in rows:
        if r["flag"] not in ("H", "L", "A") or r["flag_critical"]:
            continue
        draw = date.fromisoformat(str(r["test_date"])[:10])
        if reminder_due(draw, RETEST_DAYS[r["canonical_id"]], hi):
            return True
    return False


def gather(conn, user_id: int, today: date) -> list[dict]:
    """The facts for the week ending yesterday, or [] when fewer than
    MIN_SOURCES kinds of source have data (nothing worth a digest)."""
    lo, hi, plo, phi = window(today)
    now, before = _period(conn, user_id, lo, hi), _period(conn, user_id, plo, phi)
    from .units import round_half_up, units_for
    unit = units_for(conn, user_id)["units.body_weight"]
    _weigh_in_units(now, unit)
    _weigh_in_units(before, unit)
    labs = _labs(conn, user_id, lo, hi)
    sources = {SOURCE[m] for m in now if m in METRICS} | ({"labs"} if labs else set())
    if len(sources) < MIN_SOURCES:
        return []
    # A count that fell to nothing is the biggest change there is: say 0.
    for m in ("workouts", "alcohol_drinks"):
        if m not in now and before.get(m) and SOURCE[m] in sources:
            now[m] = 0.0
    facts = []
    for m in METRICS:
        if m in now:
            # Four places, not two: rounding to 0.01 first and then to the
            # line's 0.1 could round twice (6.849 -> 6.85 -> 6.9).
            f = {"metric": m, "value": round_half_up(now[m], 4)}
            if m in before:
                f["prior"] = round_half_up(before[m], 4)
            if METRICS[m].get("days"):
                f["days"] = now[f"_days_{m}"]
            facts.append(f)
    cross = _cross(conn, user_id, lo, hi)
    if cross:
        cross = {k: (round_half_up(v, 4) if isinstance(v, float) else v) for k, v in cross.items()}
        facts.append(cross)
    facts.extend(labs)
    if retest_due(conn, user_id, hi):
        facts.append({"metric": RETEST, "value": 1})
    return facts


# ─── Who, and sending ────────────────────────────────────────────────

def enabled(conn, user_id: int) -> bool:
    """On unless the person turned it off (JSON false). Default on."""
    row = conn.execute("SELECT value FROM user_preferences WHERE user_id = %s AND key = %s",
                       (user_id, PREF_KEY)).fetchone()
    return not (row and row["value"] is False)


def candidates(conn) -> list[int]:
    """People (not agents) with an address who haven't turned it off."""
    rows = conn.execute(
        "SELECT u.id FROM users u LEFT JOIN user_preferences p ON p.user_id = u.id AND p.key = %s "
        "WHERE COALESCE(u.kind, 'person') = 'person' AND COALESCE(u.email, '') <> '' "
        "AND NOT COALESCE(p.value = 'false'::jsonb, false) ORDER BY u.id", (PREF_KEY,)).fetchall()
    return [r["id"] for r in rows]


def claim(conn, user_id: int, day: date) -> bool:
    row = conn.execute(
        "INSERT INTO notification_sends (user_id, kind, local_date) VALUES (%s, %s, %s) "
        "ON CONFLICT (user_id, kind, local_date) DO NOTHING RETURNING user_id", (user_id, KIND, day)).fetchone()
    return row is not None


def queue_email(conn, user_id: int, facts: list[dict], dedupe_key: str, period: str):
    """Enqueue the digest to the account's own address. The caller commits,
    then calls mail.kick_after_commit()."""
    from .mail import enqueue
    person = conn.execute("SELECT email FROM users WHERE id = %s", (user_id,)).fetchone()
    if not person or not person["email"]:
        return None
    return enqueue(conn, KIND, person["email"], context={"facts": facts, "period": period},
                   dedupe_key=dedupe_key, user_id=user_id)


def send_one(conn, user_id: int, today: date, *, dedupe_key: Optional[str] = None) -> dict:
    """Gather and queue one person's digest (email in the caller's
    transaction, the caller commits and kicks). Returns what happened, no
    values: {"queued": bool, "reason": ...}."""
    if not enabled(conn, user_id):
        return {"queued": False, "reason": "turned off"}
    facts = gather(conn, user_id, today)
    if not facts:
        return {"queued": False, "reason": "not enough data"}
    day = window(today)[1]
    q = queue_email(conn, user_id, facts, dedupe_key or f"{KIND}:{user_id}:{day.isoformat()}",
                    period_label(today))
    if q is None:
        return {"queued": False, "reason": "already queued"}
    return {"queued": True, "will_send": q.will_send}


def run(get_conn=None, today: Optional[date] = None, notify_fn: Optional[Callable] = None) -> dict:
    """One weekly pass over everyone. Returns counts, never who or what."""
    if get_conn is None:
        from ..database import get_db_context as get_conn
    if notify_fn is None:
        from .notify import notify as notify_fn
    today = today or datetime.now(timezone.utc).date()
    day = window(today)[1]
    counts = {"people": 0, "queued": 0, "skipped": 0, "errors": 0}
    pushes: list[int] = []
    from . import db_context
    with db_context.cross_user("sweep.digest"), get_conn() as conn:
        people = candidates(conn)
    counts["people"] = len(people)
    for user_id in people:
        # as_user outside the try, the connection inside: one person's failed
        # checkout stays theirs, and the pushes below still go.
        with db_context.as_user(user_id):
            try:
                with get_conn() as conn:
                    try:
                        if not claim(conn, user_id, day):
                            conn.rollback()
                            counts["skipped"] += 1
                            continue
                        out = send_one(conn, user_id, today)
                        if out["queued"]:
                            conn.execute("UPDATE notification_sends SET channels = %s WHERE user_id = %s "
                                         "AND kind = %s AND local_date = %s",
                                         ("email" if out.get("will_send") else "none", user_id, KIND, day))
                            conn.commit()
                            counts["queued"] += 1
                            if out.get("will_send"):
                                pushes.append(user_id)
                        else:
                            # Claimed and nothing to say: the week is spent for them.
                            conn.execute("UPDATE notification_sends SET channels = 'none' WHERE user_id = %s "
                                         "AND kind = %s AND local_date = %s", (user_id, KIND, day))
                            conn.commit()
                            counts["skipped"] += 1
                    except Exception:
                        try:
                            conn.rollback()
                        except Exception:  # noqa: BLE001
                            pass
                        raise
            except Exception as e:  # noqa: BLE001
                counts["errors"] += 1
                logger.error("weekly digest: user %s failed: %s", user_id, type(e).__name__)
    if counts["queued"]:
        from .mail import kick_after_commit
        kick_after_commit()
    for user_id in pushes:
        try:
            with db_context.as_user(user_id):
                with get_conn() as conn:
                    # Turned off since the email was queued: no push either.
                    if not enabled(conn, user_id):
                        continue
                notify_fn(user_id, KIND)
        except Exception as e:  # noqa: BLE001
            logger.error("weekly digest: push failed for user %s: %s", user_id, type(e).__name__)
    logger.info("weekly digest: %s", counts)
    return counts


def recheck_before_send(conn, row: dict) -> Optional[dict]:
    """Kind.before_send: the dispatcher's last look at a claimed digest. It
    goes only if the person is still opted in and the address is still the
    account's own. Otherwise the body is cleared (it holds health data) under
    the claim fence and the row is dropped."""
    drop = None
    uid = row.get("user_id")
    if not uid:
        drop = "no account"
    else:
        who = conn.execute("SELECT email FROM users WHERE id = %s", (uid,)).fetchone()
        if not who or (who["email"] or "").strip().lower() != row["to_address"]:
            drop = "address is no longer the account's own"
        elif not enabled(conn, uid):
            drop = "digest turned off"
    if drop is None:
        return None
    done = conn.execute(
        "UPDATE email_outbox SET html = '', text = '', updated_at = now() "
        "WHERE id = %s AND status = 'sending' AND attempts = %s AND send_started_at IS NULL "
        "RETURNING id", (row["id"], row["attempts"])).fetchone()
    conn.commit()
    return {"drop": drop} if done else {"drop": "claim lost"}
