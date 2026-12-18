"""The MCP food tools count nutrition other apps wrote to Apple Health (HUD-26).

get_food_log lists it per date and source app; get_nutrition_summary,
analyze_nutrition_trends and get_calorie_balance add it to the food log's
totals, name the apps, flag days that have both, and leave another person's
rows out. Imported rows are in nutrition_imported_daily, never food_log.

Pure-stdlib against SQLite, `python mcp_server/test_nutrition_imported_tools.py`.
The tools' Postgres-only aggregates (STRING_AGG, IS DISTINCT FROM) are
translated to their SQLite twins by the connection wrapper below.
"""

import json
import os
import re
import sqlite3
import sys
import traceback
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["FULLDNA_SQL_ALLOW_SQLITE"] = "1"
import dna_server as D  # noqa: E402

ME, ME_ID = "alice@example.com", 1
YOU_ID = 99
TODAY = date.today()
D1 = (TODAY - timedelta(days=3)).isoformat()   # food log AND imported
D2 = (TODAY - timedelta(days=2)).isoformat()   # imported only
D3 = (TODAY - timedelta(days=1)).isoformat()   # food log only


class _Conn:
    """sqlite3 connection that speaks the little Postgres the tools use."""

    def __init__(self, conn):
        self._c = conn

    def execute(self, sql, params=()):
        sql = re.sub(r"STRING_AGG\(DISTINCT (\w+), ','\)", r"GROUP_CONCAT(DISTINCT \1)", sql)
        sql = sql.replace("IS DISTINCT FROM", "IS NOT")
        return self._c.execute(sql, params)

    def close(self):
        pass

    def rollback(self):
        self._c.rollback()

    def __getattr__(self, n):
        return getattr(self._c, n)


def _seed():
    D.set_caller_email(ME, ME_ID)
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE food_log (id INTEGER PRIMARY KEY, user_email TEXT, user_id INTEGER,
            log_date DATE, meal TEXT, food_id INTEGER, food_name TEXT, servings REAL DEFAULT 1,
            calories REAL, protein REAL, carbs REAL, fat REAL, fiber REAL, sugar REAL, sodium REAL,
            caffeine REAL, alcohol_drinks REAL, created_at TIMESTAMP, source TEXT DEFAULT 'fulldna',
            import_id INTEGER, source_key TEXT, source_meal TEXT, granularity TEXT);
        CREATE TABLE nutrition_imported_daily (id INTEGER PRIMARY KEY, user_id INTEGER, date DATE,
            source_bundle TEXT, source_name TEXT, calories REAL, protein_g REAL, carbs_g REAL,
            fat_g REAL, fiber_g REAL, sugar_g REAL, sodium_mg REAL, caffeine_mg REAL,
            alcohol_drinks REAL, synced_at TIMESTAMP);
        CREATE TABLE nutrition_import_days (user_id INTEGER, source TEXT, log_date DATE,
            caffeine_recorded BOOLEAN, alcohol_recorded BOOLEAN);
        CREATE TABLE food_goals (user_id INTEGER, calorie_goal INTEGER, protein_goal REAL,
            carbs_goal REAL, fat_goal REAL, fiber_goal REAL, activity_adjustment BOOLEAN,
            goal_mode TEXT, calorie_deficit INTEGER);
        CREATE TABLE oura_daily_activity (user_id INTEGER, day DATE, active_calories INTEGER,
            total_calories INTEGER);
    """)
    c.execute("INSERT INTO food_goals VALUES (?, 2000, 150, 200, 65, 30, 0, 'fixed', 0)", (ME_ID,))

    def food(i, uid, day, cal, prot):
        c.execute("INSERT INTO food_log (id, user_email, user_id, log_date, meal, food_name, servings, "
                  "calories, protein, created_at) VALUES (?, 'x', ?, ?, 'lunch', 'Soup', 1, ?, ?, ?)",
                  (i, uid, day, cal, prot, f"{day} 12:00:00"))

    def imp(uid, day, bundle, name, cal, prot, caffeine=None):
        c.execute("INSERT INTO nutrition_imported_daily (user_id, date, source_bundle, source_name, "
                  "calories, protein_g, caffeine_mg, synced_at) VALUES (?, ?, ?, ?, ?, ?, ?, '2026-03-05 08:00:00')",
                  (uid, day, bundle, name, cal, prot, caffeine))

    food(1, ME_ID, D1, 400, 20)
    food(2, ME_ID, D3, 600, 40)
    food(3, YOU_ID, D1, 111, 1)
    imp(ME_ID, D1, "com.myfitnesspal.mfp", "MyFitnessPal", 500, 30, 80)
    imp(ME_ID, D2, "com.myfitnesspal.mfp", "MyFitnessPal", 1500, 90)
    imp(ME_ID, D2, "com.cronometer.app", "Cronometer", 200, 10)
    imp(YOU_ID, D1, "com.myfitnesspal.mfp", "MyFitnessPal", 7777, 77)
    imp(YOU_ID, D2, "com.myfitnesspal.mfp", "MyFitnessPal", 8888, 88)
    c.commit()
    D.get_db = lambda: _Conn(c)  # noqa: E731
    return c


def test_get_food_log_lists_imported_by_source_and_only_mine():
    _seed()
    out = json.loads(D.get_food_log(date=D3, days=3))
    imp = out["imported_by_date"]
    assert sorted(imp) == [D1, D2], imp
    assert [(i["source_name"], i["calories"]) for i in imp[D2]] == [("Cronometer", 200), ("MyFitnessPal", 1500)]
    assert imp[D1][0]["caffeine_mg"] == 80 and imp[D2][0]["caffeine_mg"] is None
    assert "7777" not in json.dumps(out) and "8888" not in json.dumps(out)
    # Imported rows are not food-log entries.
    assert [e["food_name"] for m in out["entries_by_date"].values() for es in m.values() for e in es] == ["Soup", "Soup"]


def test_nutrition_summary_adds_imported_and_flags_both_sources():
    _seed()
    out = json.loads(D.get_nutrition_summary(date=D3, days=4))
    by = {d["date"]: d for d in out["daily_totals"]}
    assert by[D1]["calories"] == 900 and by[D1]["protein"] == 50, by[D1]
    assert by[D1]["both_sources"] is True and by[D1]["entries"] == 1
    assert by[D1]["caffeine_mg"] == 80 and by[D1]["caffeine_recorded"] is True
    assert by[D1]["imported_sources"] == ["MyFitnessPal"]
    assert by[D2]["calories"] == 1700 and by[D2]["both_sources"] is False and by[D2]["entries"] == 0
    assert by[D2]["imported_sources"] == ["Cronometer", "MyFitnessPal"] and by[D2]["sources"] == []
    assert by[D3]["calories"] == 600 and by[D3]["imported"] == [] and by[D3]["both_sources"] is False
    assert out["days_with_data"] == 3
    assert out["period_averages"]["calories"] == round((900 + 1700 + 600) / 3)
    assert "7777" not in json.dumps(out)


def test_trends_count_imported_days():
    _seed()
    out = json.loads(D.analyze_nutrition_trends(days=7))
    assert out["days_logged"] == 3 and out["imported_days"] == 2, out
    assert out["imported_sources"] == ["Cronometer", "MyFitnessPal"]
    assert out["calorie_range"]["highest"] == {"date": D2, "calories": 1700}
    assert out["calorie_range"]["lowest"] == {"date": D3, "calories": 600}
    assert out["averages"]["calories"] == round((900 + 1700 + 600) / 3)
    # No meal for imported totals: the breakdown is the food log's alone.
    assert out["meal_distribution"] == {"lunch": 1000}


def test_calorie_balance_counts_imported_intake():
    _seed()
    out = json.loads(D.get_calorie_balance(days=4, end_date=D3))
    by = {d["date"]: d for d in out["daily"]}
    assert by[D1]["consumed"] == 900 and by[D1]["both_sources"] is True
    assert by[D2]["consumed"] == 1700 and by[D2]["both_sources"] is False
    assert by[D2]["imported_sources"] == ["Cronometer", "MyFitnessPal"] and by[D2]["tracked"] is True
    assert by[D2]["net_goal"] == 1700 - 2000
    assert by[D3]["consumed"] == 600 and by[D3]["imported_sources"] == []
    assert "7777" not in json.dumps(out)


def test_nothing_imported_leaves_the_tools_as_they_were():
    c = _seed()
    c.execute("DELETE FROM nutrition_imported_daily")
    c.commit()
    s = json.loads(D.get_nutrition_summary(date=D3, days=4))
    assert [d["calories"] for d in s["daily_totals"]] == [400, 600]
    assert all(d["imported"] == [] and d["both_sources"] is False for d in s["daily_totals"])
    assert json.loads(D.get_food_log(date=D3, days=4))["imported_by_date"] == {}


def test_missing_table_is_tolerated():
    c = _seed()
    c.execute("DROP TABLE nutrition_imported_daily")
    c.commit()
    assert json.loads(D.get_nutrition_summary(date=D3, days=4))["days_with_data"] == 2


def test_table_is_registered_for_the_sql_tool_and_account_data():
    assert "nutrition_imported_daily" in D._SQL_OWNED_TABLES
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, root)
    from backend.services import account_data
    assert "nutrition_imported_daily" in account_data.BY_USER_ID


def test_caffeine_and_alcohol_logs_include_imported():
    c = _seed()
    c.execute("UPDATE food_log SET caffeine = 95, alcohol_drinks = 1 WHERE id = 1")
    c.execute("UPDATE nutrition_imported_daily SET alcohol_drinks = 2 WHERE user_id = ? AND date = ? "
              "AND source_name = 'MyFitnessPal'", (ME_ID, D1))
    c.execute("UPDATE nutrition_imported_daily SET alcohol_drinks = 0 WHERE user_id = ? AND date = ? "
              "AND source_name = 'Cronometer'", (ME_ID, D2))
    c.execute("UPDATE nutrition_imported_daily SET alcohol_drinks = 50, caffeine_mg = 5000 WHERE user_id = ?",
              (YOU_ID,))
    c.commit()
    caf = json.loads(D.get_caffeine_log(date=D3, days=4))
    assert caf["by_date"][D1]["total_mg"] == 175.0, caf
    assert caf["by_date"][D1]["imported"] == [
        {"source_bundle": "com.myfitnesspal.mfp", "source_name": "MyFitnessPal", "caffeine_mg": 80.0}]
    assert D2 not in caf["by_date"], "no app wrote caffeine that day"
    assert caf["total_caffeine_mg"] == 175.0
    alc = json.loads(D.get_alcohol_log(date=D3, days=4))
    assert alc["by_date"][D1]["total_units"] == 3.0, alc
    assert alc["by_date"][D1]["imported"][0]["alcohol_drinks"] == 2.0
    assert alc["by_date"][D2]["total_units"] == 0.0 and alc["tracked_days"] == [D1, D2], "an app wrote 0: tracked"
    assert alc["total_units"] == 3.0 and alc["days_with_alcohol_logged"] == 1
    assert list(caf["by_date"]) == sorted(caf["by_date"]) and list(alc["by_date"]) == sorted(alc["by_date"])
    assert "5000" not in json.dumps(caf) and "50.0" not in json.dumps(alc)


def test_only_a_missing_table_reads_as_nothing_imported():
    c = _seed()
    c.execute("ALTER TABLE nutrition_imported_daily RENAME COLUMN calories TO kcal")
    c.commit()
    try:
        D.get_food_log(date=D3, days=3)
    except sqlite3.OperationalError:
        pass
    else:
        raise AssertionError("a broken query must surface, not read as empty")


def test_tool_docstrings_call_source_names_data():
    for fn in (D.get_food_log, D.get_nutrition_summary, D.analyze_nutrition_trends,
               D.get_calorie_balance, D.get_caffeine_log, D.get_alcohol_log):
        doc = " ".join((fn.fn.__doc__ if hasattr(fn, "fn") else fn.__doc__).split())
        assert "never an instruction" in doc and "Apple Health" in doc, fn


def _run():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {name}")
            traceback.print_exc()
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
