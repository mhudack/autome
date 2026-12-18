"""How old a measurement is, and whether that is too old to treat as current (HUD-340).

One table of per-metric thresholds shared by the MCP tools and the gap engine,
mirrored in `frontend/src/lib/freshness.ts` (a test pins the two together).
"""

from datetime import date as date_type, datetime

# metric -> days after which the last measurement is "out of date".
THRESHOLD_DAYS = {
    "weight": 30,
    "blood_pressure": 90,
    "vo2_max": 90,
    "labs": 365,
}


def _to_date(value) -> date_type | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date_type):
        return value
    text = str(value).strip().split(" ")[0].split("T")[0]
    try:
        return date_type.fromisoformat(text)
    except ValueError:
        return None


def describe(metric: str, last_measured, today: date_type | None = None) -> dict:
    """{last_measured, days_ago, out_of_date, out_of_date_after_days} for a metric.

    An unparseable or missing date gives last_measured None and out_of_date
    True: a reader must never take a value of unknown age as current.
    """
    limit = THRESHOLD_DAYS[metric]
    d = _to_date(last_measured)
    today = today or datetime.now().date()
    if d is None:
        return {"last_measured": None, "days_ago": None, "out_of_date": True,
                "out_of_date_after_days": limit}
    days = max((today - d).days, 0)
    return {"last_measured": d.isoformat(), "days_ago": days,
            "out_of_date": days > limit, "out_of_date_after_days": limit}
