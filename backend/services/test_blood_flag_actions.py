#!/usr/bin/env python3
"""services/blood_flag_actions.py (HUD-81, HUD-95): a "talk to your doctor"
action for each blood result the lab flagged with no direction ('A') or
marked critical (flag_critical, m176), with or without a direction.

  * one action per result, high priority, source 'blood_test';
  * worded with the result's name and its draw date, US style;
  * a second run, or a re-upload of the same report, adds nothing, and a
    dismissed action stays dismissed;
  * another person's results never make an action here;
  * the CHECK m175 writes accepts the source.

Against SQLite, with health_actions as m077 + m175 define it.
`python backend/services/test_blood_flag_actions.py`.
"""

import os
import re
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import blood_flag_actions as bfa  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def _m175_sources():
    text = open(os.path.join(ROOT, "backend", "migrations", "m175_health_actions_blood_test_source.py")).read()
    m = re.search(r"CHECK \(source IN \(([^)]*)\)\)", text)
    return m.group(1)


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(f"""
        CREATE TABLE blood_test_reports (id INTEGER PRIMARY KEY, user_id INTEGER, test_date TEXT);
        CREATE TABLE blood_test_results (id INTEGER PRIMARY KEY, report_id INTEGER,
            biomarker_name TEXT, canonical_id TEXT, flag TEXT, flag_critical BOOLEAN,
            value REAL, reference_low REAL, reference_high REAL);
        CREATE TABLE health_actions (
            id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, title TEXT NOT NULL, detail TEXT,
            source TEXT NOT NULL DEFAULT 'insight' CHECK (source IN ({_m175_sources()})),
            insight_title TEXT, domain TEXT,
            priority TEXT NOT NULL DEFAULT 'normal' CHECK (priority IN ('high', 'normal')),
            status TEXT NOT NULL DEFAULT 'open', dedupe_key TEXT NOT NULL,
            UNIQUE (user_id, dedupe_key));
        INSERT INTO blood_test_reports VALUES (1, 7, '2026-08-14'), (2, 7, '2026-09-02'),
                                              (3, 99, '2026-08-14');
        INSERT INTO blood_test_results (id, report_id, biomarker_name, canonical_id, flag) VALUES
            (1, 1, 'Potassium', 'potassium', 'A'),
            (2, 1, 'Sodium', 'sodium', 'H'),
            (3, 1, 'Troponin I', NULL, 'A'),
            (4, 2, 'Potassium', 'potassium', 'A'),
            (5, 2, 'Glucose', 'glucose', NULL),
            (6, 3, 'Potassium', 'potassium', 'A');
    """)
    return conn


def test_m175_allows_every_source():
    srcs = _m175_sources()
    check("m175: insight, manual and blood_test", all(f"'{s}'" in srcs for s in ("insight", "manual", "blood_test")),
          srcs)


def test_one_action_per_a_result():
    conn = _db()
    out = bfa.sync_actions(conn, 7)
    rows = conn.execute("SELECT * FROM health_actions ORDER BY id").fetchall()
    check("actions: three A results, three actions",
          out == {"results": 3, "new": 3, "superseded": 0} and len(rows) == 3, out)
    titles = [r["title"] for r in rows]
    check("actions: titled with the name and the date", titles == [
        "Talk to your doctor about your Potassium result from Aug 14, 2026",
        "Talk to your doctor about your Troponin I result from Aug 14, 2026",
        "Talk to your doctor about your Potassium result from Sep 2, 2026",
    ], titles)
    check("actions: high priority, source blood_test, open",
          all((r["priority"], r["source"], r["status"]) == ("high", "blood_test", "open") for r in rows))
    check("actions: factual detail", all(r["detail"] == bfa.DETAIL for r in rows), rows[0]["detail"])
    check("actions: keyed by date and analyte",
          [r["dedupe_key"] for r in rows] == ["blood-flag:2026-08-14:potassium",
                                              "blood-flag:2026-08-14:troponin-i",
                                              "blood-flag:2026-09-02:potassium"])
    check("actions: never someone else's", all(r["user_id"] == 7 for r in rows))


def test_idempotent_and_dismissals_stick():
    conn = _db()
    bfa.sync_actions(conn, 7)
    conn.execute("UPDATE health_actions SET status = 'dismissed' WHERE dedupe_key LIKE '%troponin%'")
    out = bfa.sync_actions(conn, 7)
    check("idempotent: a second run adds nothing", out["new"] == 0, out)
    check("idempotent: the dismissal stays", conn.execute(
        "SELECT status FROM health_actions WHERE dedupe_key LIKE '%troponin%'").fetchone()["status"] == "dismissed")
    # The same report uploaded again: new result ids, same draw, no new action.
    conn.execute("INSERT INTO blood_test_reports VALUES (4, 7, '2026-08-14')")
    conn.execute("INSERT INTO blood_test_results (id, report_id, biomarker_name, canonical_id, flag) VALUES (7, 4, 'Potassium', 'potassium', 'A')")
    out = bfa.sync_actions(conn, 7, report_id=4)
    check("re-upload: no second action", out["results"] == 1 and out["new"] == 0, out)
    check("re-upload: still three", conn.execute("SELECT count(*) AS n FROM health_actions").fetchone()["n"] == 3)


def test_one_report_only():
    conn = _db()
    out = bfa.sync_actions(conn, 7, report_id=2)
    check("one report: only its A result", out == {"results": 1, "new": 1, "superseded": 0}, out)
    out = bfa.sync_actions(conn, 7, report_id=3)
    check("one report: another person's report gives nothing", out["results"] == 0 and out["new"] == 0, out)


_LATER = ("INSERT INTO blood_test_results (id, report_id, biomarker_name, canonical_id, flag, "
          "value, reference_low, reference_high) VALUES ")


def test_a_later_unflagged_result_supersedes():
    """Physician review: an 'A' followed by a later unflagged result for the
    same analyte is history, not an action."""
    conn = _db()
    conn.execute("INSERT INTO blood_test_reports VALUES (5, 7, '2026-10-01')")
    conn.execute(_LATER + "(20, 5, 'Potassium', 'potassium', NULL, 4.2, 3.5, 5.1)")
    # Someone else's later result never counts.
    conn.execute("INSERT INTO blood_test_reports VALUES (6, 99, '2026-10-01')")
    conn.execute(_LATER + "(21, 6, 'Troponin I', NULL, NULL, 0.01, NULL, 0.04)")
    out = bfa.sync_actions(conn, 7)
    keys = [r["dedupe_key"] for r in conn.execute("SELECT dedupe_key FROM health_actions")]
    check("superseded: both potassiums skipped", out == {"results": 3, "new": 1, "superseded": 2}, out)
    check("superseded: troponin (no canonical id) kept", keys == ["blood-flag:2026-08-14:troponin-i"], keys)
    # A later result the lab flagged too doesn't supersede.
    conn = _db()
    conn.execute("INSERT INTO blood_test_reports VALUES (5, 7, '2026-10-01')")
    conn.execute("INSERT INTO blood_test_results (id, report_id, biomarker_name, canonical_id, flag) VALUES (20, 5, 'Potassium', 'potassium', 'H')")
    check("superseded: a flagged later result doesn't", bfa.sync_actions(conn, 7)["new"] == 3)


def test_deleting_a_report_deletes_its_actions():
    conn = _db()
    bfa.sync_actions(conn, 7)
    conn.execute("UPDATE health_actions SET status = 'dismissed' WHERE dedupe_key LIKE '%troponin%'")
    # The same draw uploaded twice: report 4 is a copy of report 1's potassium.
    conn.execute("INSERT INTO blood_test_reports VALUES (4, 7, '2026-08-14')")
    conn.execute("INSERT INTO blood_test_results (id, report_id, biomarker_name, canonical_id, flag) VALUES (7, 4, 'Potassium', 'potassium', 'A')")
    n = bfa.remove_for_report(conn, 7, 1)
    keys = sorted(r["dedupe_key"] for r in conn.execute("SELECT dedupe_key FROM health_actions"))
    check("delete: the report's actions go, dismissed ones too", n == 1, n)
    check("delete: a key the copy still raises stays", keys == ["blood-flag:2026-08-14:potassium",
                                                               "blood-flag:2026-09-02:potassium"], keys)
    check("delete: someone else's report deletes nothing", bfa.remove_for_report(conn, 7, 3) == 0)
    conn.execute("INSERT INTO health_actions (user_id, title, source, dedupe_key) "
                 "VALUES (7, 'x', 'manual', 'blood-flag:2026-09-02:potassium-manual')")
    check("delete: a report with no A results deletes nothing", bfa.remove_for_report(conn, 7, 99) == 0)


def test_a_manual_title_never_collides():
    conn = _db()
    # A manual action whose title slugs to the same words.
    from backend.routers.actions import _slug
    key = _slug("blood flag 2026-08-14 potassium")
    conn.execute("INSERT INTO health_actions (user_id, title, source, dedupe_key) VALUES (7, 'x', 'manual', ?)", [key])
    check("collision: the manual key has no colon", ":" not in key, key)
    check("collision: the action is still written", bfa.sync_actions(conn, 7)["new"] == 3)


_INS = "INSERT INTO blood_test_results (id, report_id, biomarker_name, canonical_id, flag, flag_critical) VALUES "


def test_critical_with_a_direction_gets_one_action():
    """HUD-95: a critical H or L raised nothing before; it gets the same
    action as an 'A', worded with its direction."""
    conn = _db()
    conn.execute(_INS + "(30, 1, 'Calcium', 'calcium', 'L', 1)")
    conn.execute(_INS + "(31, 2, 'Glucose', 'glucose', 'H', 1)")
    conn.execute(_INS + "(32, 2, 'Sodium', 'sodium', 'H', 0)")   # high, not critical: nothing
    conn.execute(_INS + "(33, 2, 'Magnesium', 'magnesium', 'L', NULL)")  # NULL reads as not critical
    out = bfa.sync_actions(conn, 7)
    rows = {r["dedupe_key"]: r for r in conn.execute("SELECT * FROM health_actions")}
    check("critical: two critical results, two more actions", out["new"] == 5 and len(rows) == 5, out)
    cal = rows.get("blood-flag:2026-08-14:calcium")
    glu = rows.get("blood-flag:2026-09-02:glucose")
    check("critical low: titled like any other",
          cal and cal["title"] == "Talk to your doctor about your Calcium result from Aug 14, 2026", cal and cal["title"])
    check("critical low: detail says critically low", cal and cal["detail"] == "The lab marked this result critically low.")
    check("critical high: detail says critically high", glu and glu["detail"] == "The lab marked this result critically high.")
    check("critical: high priority", cal and cal["priority"] == "high" and glu["priority"] == "high")
    check("critical: an uncritical H gets none", "blood-flag:2026-09-02:sodium" not in rows)
    check("critical: NULL is not critical", "blood-flag:2026-09-02:magnesium" not in rows)
    check("critical: a second run adds nothing", bfa.sync_actions(conn, 7)["new"] == 0)


def test_critical_without_a_direction_says_critical():
    conn = _db()
    conn.execute("UPDATE blood_test_results SET flag_critical = 1 WHERE id = 3")  # Troponin I, 'A'
    bfa.sync_actions(conn, 7)
    d = conn.execute("SELECT detail FROM health_actions WHERE dedupe_key LIKE '%troponin%'").fetchone()["detail"]
    check("critical A: detail says critical", d == "The lab marked this result critical.", d)
    check("critical A: a plain A keeps its detail", conn.execute(
        "SELECT detail FROM health_actions WHERE dedupe_key = 'blood-flag:2026-09-02:potassium'"
    ).fetchone()["detail"] == bfa.DETAIL)


def test_critical_and_plain_on_one_draw_share_one_action():
    """The same analyte printed twice on one draw, once critical: one action,
    and it says critical whichever row came first."""
    conn = _db()
    conn.execute(_INS + "(40, 1, 'Potassium', 'potassium', 'H', 1)")  # report 1 already has an 'A' potassium
    out = bfa.sync_actions(conn, 7)
    rows = conn.execute("SELECT * FROM health_actions WHERE dedupe_key = 'blood-flag:2026-08-14:potassium'").fetchall()
    check("shared key: one action", len(rows) == 1 and out["new"] == 3, (len(rows), out))
    check("shared key: the critical detail wins", rows[0]["detail"] == "The lab marked this result critically high.",
          rows[0]["detail"])


def test_critical_is_superseded_by_a_later_unflagged_result():
    conn = _db()
    conn.execute(_INS + "(50, 1, 'Calcium', 'calcium', 'L', 1)")
    conn.execute("INSERT INTO blood_test_results (id, report_id, biomarker_name, canonical_id, flag, "
                 "flag_critical, value, reference_low, reference_high) "
                 "VALUES (51, 2, 'Calcium', 'calcium', NULL, 0, 9.1, 8.7, 10.2)")
    out = bfa.sync_actions(conn, 7)
    check("critical superseded: no action", conn.execute(
        "SELECT count(*) AS n FROM health_actions WHERE dedupe_key LIKE '%calcium%'").fetchone()["n"] == 0)
    check("critical superseded: counted", out["superseded"] == 1, out)


def test_only_a_later_in_range_result_supersedes():
    """Physician review (HUD-95): a later result with no flag supersedes only
    when it has a range and sits inside it. One printed with no range, or
    with no value, or outside its range with no flag, leaves the action."""
    for later, gone in (
            ("(9.1, 8.7, 10.2)", True),     # in range
            ("(9.1, 8.7, NULL)", True),     # one-sided range, inside
            ("(9.1, NULL, NULL)", False),   # no range: nothing to call it normal against
            ("(NULL, 8.7, 10.2)", False),   # no value
            ("(7.9, 8.7, 10.2)", False),    # outside its range, though unflagged
    ):
        conn = _db()
        conn.execute(_INS + "(50, 1, 'Calcium', 'calcium', 'L', 1)")
        conn.execute("INSERT INTO blood_test_results (id, report_id, biomarker_name, canonical_id, flag, "
                     f"value, reference_low, reference_high) VALUES (51, 2, 'Calcium', 'calcium', NULL, "
                     f"{later[1:-1]})")
        bfa.sync_actions(conn, 7)
        n = conn.execute("SELECT count(*) AS n FROM health_actions WHERE dedupe_key LIKE '%calcium%'").fetchone()["n"]
        check(f"supersede {later}: {'cleared' if gone else 'kept'}", (n == 0) is gone, n)


def test_an_open_a_action_is_reworded_when_the_result_is_critical():
    """An action raised as a plain 'A' (before m176) says critical once the
    same result is stored critical; a dismissed one is left alone."""
    conn = _db()
    bfa.sync_actions(conn, 7)
    conn.execute("UPDATE health_actions SET status = 'dismissed' WHERE dedupe_key LIKE '%troponin%'")
    conn.execute("UPDATE blood_test_results SET flag_critical = 1 WHERE id IN (1, 3)")
    out = bfa.sync_actions(conn, 7)
    by = {r["dedupe_key"]: r for r in conn.execute("SELECT * FROM health_actions")}
    check("reword: nothing new", out["new"] == 0, out)
    check("reword: the open potassium says critical",
          by["blood-flag:2026-08-14:potassium"]["detail"] == "The lab marked this result critical.")
    check("reword: the dismissed troponin keeps its words",
          by["blood-flag:2026-08-14:troponin-i"]["detail"] == bfa.DETAIL)
    check("reword: a non-critical one keeps its words",
          by["blood-flag:2026-09-02:potassium"]["detail"] == bfa.DETAIL)


def test_deleting_a_report_deletes_its_critical_actions():
    conn = _db()
    conn.execute(_INS + "(60, 2, 'Calcium', 'calcium', 'L', 1)")
    bfa.sync_actions(conn, 7)
    n = bfa.remove_for_report(conn, 7, 2)
    left = sorted(r["dedupe_key"] for r in conn.execute("SELECT dedupe_key FROM health_actions"))
    check("delete critical: report 2's two actions go", n == 2, n)
    check("delete critical: report 1's stay", left == ["blood-flag:2026-08-14:potassium",
                                                     "blood-flag:2026-08-14:troponin-i"], left)


def test_dates_and_names():
    from datetime import date, datetime
    check("title: a date object", bfa.title_of("CRP", date(2026, 1, 5)) ==
          "Talk to your doctor about your CRP result from Jan 5, 2026")
    check("title: a datetime", bfa.title_of("CRP", datetime(2026, 1, 5, 9)).endswith("Jan 5, 2026"))
    check("title: no date", bfa.title_of("CRP", None) == "Talk to your doctor about your CRP result")
    check("title: capped", len(bfa.title_of("X" * 400, "2026-01-05")) == bfa.TITLE_MAX)
    check("key: undated", bfa.dedupe_key(None, None, "Odd Name!") == "blood-flag:undated:odd-name")


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        try:
            t()
        except Exception as e:
            import traceback
            traceback.print_exc()
            check(t.__name__, False, f"{type(e).__name__}: {e}")
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
