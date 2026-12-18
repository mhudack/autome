"""Health actions from blood results the lab flagged with no direction
(HUD-81) or marked critical (HUD-95).

A lab that prints "Critical", "Panic", "Abnormal" or "A" beside a result,
without saying high or low, is stored with flag 'A'. The supplement engine
rightly suggests nothing for it (there is no direction to act on), so without
this it produced nothing at all. A result the lab marked critical or panic
("HH", "Critical Low", "Panic High") is stored as H or L with flag_critical
(m176); before HUD-95 it raised nothing, while a plain "Abnormal" did. Each
such result gets one open health action to raise it with a doctor.

One action per result, keyed on the draw date and the analyte, so a re-upload
of the same report or a second run never adds a second action, and one the
person dismissed stays dismissed (ON CONFLICT DO NOTHING on the existing
UNIQUE (user_id, dedupe_key)). The key's "blood-flag:" prefix holds a colon,
which a manual action's slug never does, so the two can't collide.

A result followed by a later unflagged one for the same analyte, inside
its own printed range, gets no action: that 'A' or critical result is
history. A critical 'A' and a plain 'A' share the key, so a result that is
both still gets one action. Deleting a report deletes the actions its
results raised (remove_for_report), since their titles name the result.

The wording is factual: what was flagged and when, nothing about what it
means. source = 'blood_test' (m175).
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Optional

SOURCE = "blood_test"
DOMAIN = "Labs"
KEY_PREFIX = "blood-flag:"
TITLE_MAX = 200


def _day(raw) -> Optional[date]:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw)[:10])
    except (TypeError, ValueError):
        return None


def format_day(d: date) -> str:
    """Aug 14, 2026: US style, per the house rule."""
    return f"{d.strftime('%b')} {d.day}, {d.year}"


def dedupe_key(test_date, canonical_id, name) -> str:
    """blood-flag:<draw date>:<analyte>, the analyte by canonical id where
    the row has one, else by its printed name."""
    d = _day(test_date)
    analyte = canonical_id or re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return f"{KEY_PREFIX}{d.isoformat() if d else 'undated'}:{analyte[:60]}"


def title_of(name, test_date) -> str:
    d = _day(test_date)
    when = f" from {format_day(d)}" if d else ""
    return f"Talk to your doctor about your {name} result{when}"[:TITLE_MAX]


DETAIL = "The lab flagged this result without marking it high or low."
DETAIL_CRITICAL = {
    "H": "The lab marked this result critically high.",
    "L": "The lab marked this result critically low.",
}
DETAIL_CRITICAL_NO_DIRECTION = "The lab marked this result critical."


def detail_of(flag, critical) -> str:
    """What the lab printed, in words: critical and its direction, or a flag
    with no direction."""
    if critical:
        return DETAIL_CRITICAL.get(flag, DETAIL_CRITICAL_NO_DIRECTION)
    return DETAIL


def flagged_results(conn, user_id, report_id=None) -> list:
    """The person's results flagged 'A' or marked critical (any direction),
    with their draw date. Filtered on the person through the report, as
    every blood-test read is."""
    sql = ("SELECT b.id, b.biomarker_name, b.canonical_id, b.flag, b.flag_critical, r.test_date "
           "FROM blood_test_results b JOIN blood_test_reports r ON b.report_id = r.id "
           "WHERE r.user_id = ? AND (b.flag = 'A' OR b.flag_critical IS TRUE)")
    params: list = [user_id]
    if report_id is not None:
        sql += " AND r.id = ?"
        params.append(report_id)
    return conn.execute(sql + " ORDER BY r.test_date, b.id", params).fetchall()


def _superseded(conn, user_id, canonical_id, test_date) -> bool:
    """A later result for the same analyte that the lab didn't flag and that
    sits inside its own printed range: the 'A' or critical result is
    history, not something to raise now (an old PDF uploaded today, or the
    backfill over years of reports).

    No flag alone isn't enough: a result printed with no range and no flag
    has nothing to be flagged against, and it must not clear a critical
    potassium (physician review, HUD-95). The value and its range are on the
    same row, in the same unit, so the comparison needs no conversion."""
    if not canonical_id or test_date is None:
        return False
    return conn.execute(
        "SELECT 1 FROM blood_test_results b JOIN blood_test_reports r ON b.report_id = r.id "
        "WHERE r.user_id = ? AND b.canonical_id = ? AND r.test_date > ? "
        "AND NULLIF(TRIM(COALESCE(b.flag, '')), '') IS NULL "
        "AND b.value IS NOT NULL "
        "AND (b.reference_low IS NOT NULL OR b.reference_high IS NOT NULL) "
        "AND (b.reference_low IS NULL OR b.value >= b.reference_low) "
        "AND (b.reference_high IS NULL OR b.value <= b.reference_high) LIMIT 1",
        [user_id, canonical_id, test_date]).fetchone() is not None


def sync_actions(conn, user_id, report_id=None) -> dict:
    """Insert the missing actions for the person's 'A' and critical results
    (one report's, or all of them). Rows sharing a key (the same analyte
    printed twice on one draw) raise one action; its detail is the critical
    row's when any of them is critical. A result followed by a later
    unflagged, in-range one for the same analyte gets none. An open action
    raised for an 'A' before the result was known to be critical is
    reworded to say critical. Doesn't commit.
    Returns {"results": n, "new": n, "superseded": n}."""
    rows = flagged_results(conn, user_id, report_id)
    # A critical row first, so the action for a shared key says critical.
    rows = sorted(rows, key=lambda r: not r["flag_critical"])
    new = superseded = 0
    seen: set = set()
    for r in rows:
        key = dedupe_key(r["test_date"], r["canonical_id"], r["biomarker_name"])
        if key in seen:
            continue
        seen.add(key)
        if _superseded(conn, user_id, r["canonical_id"], r["test_date"]):
            superseded += 1
            continue
        inserted = conn.execute(
            "INSERT INTO health_actions (user_id, title, detail, source, domain, priority, dedupe_key) "
            "VALUES (?, ?, ?, ?, ?, 'high', ?) "
            "ON CONFLICT (user_id, dedupe_key) DO NOTHING RETURNING id",
            [user_id, title_of(r["biomarker_name"], r["test_date"]),
             detail_of(r["flag"], r["flag_critical"]), SOURCE, DOMAIN, key],
        ).fetchone()
        if inserted:
            new += 1
        elif r["flag_critical"]:
            # The action exists already, raised for the same result as a plain
            # 'A' (an upload before m176): say critical now. Only while it is
            # open; a dismissed or done action is left as the person left it.
            detail = detail_of(r["flag"], True)
            conn.execute(
                "UPDATE health_actions SET detail = ? WHERE user_id = ? AND dedupe_key = ? "
                "AND source = ? AND status = 'open' AND detail = ?",
                [detail, user_id, key, SOURCE, DETAIL])
    return {"results": len(rows), "new": new, "superseded": superseded}


def remove_for_report(conn, user_id, report_id) -> int:
    """Delete the actions a report's 'A' and critical results raised,
    whatever their status, before the report is deleted: the title names the result and its
    date, so it must not outlive the report. A key another of the person's
    reports still raises (the same draw uploaded twice) is kept. Doesn't
    commit. Returns how many were deleted."""
    def keys(rows):
        return {dedupe_key(r["test_date"], r["canonical_id"], r["biomarker_name"]) for r in rows}
    own = flagged_results(conn, user_id, report_id)
    if not own:
        return 0
    mine, own_ids = keys(own), {r["id"] for r in own}
    others = keys(r for r in flagged_results(conn, user_id) if r["id"] not in own_ids)
    gone = sorted(mine - others)
    if not gone:
        return 0
    marks = ", ".join("?" for _ in gone)
    cur = conn.execute(f"DELETE FROM health_actions WHERE user_id = ? AND source = ? "
                       f"AND dedupe_key IN ({marks})", [user_id, SOURCE, *gone])
    return getattr(cur, "rowcount", 0) or 0
