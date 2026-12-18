"""Tests for update_food_log_entry — the MCP tool that corrects a diary row.

The thing worth pinning down is partial update. A correction names one or two
fields, and every field it does not name has to survive untouched: fixing a
portion size must not blank the macros, and clearing an invented number must
still be possible. Those two requirements pull in opposite directions, which is
why omitted and null mean different things here and why that distinction is
what most of these tests are about.

Pure-stdlib against real SQLite: `python mcp_server/test_food_log_edit.py`
(also pytest-discoverable).
"""

import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dna_server as D  # noqa: E402

_REAL_LOCAL_ZONE = D._local_zone


class _KeepOpen:
    """The tools close their connection in a finally block. A test needs the
    same in-memory DB across several calls, so close() has to be a no-op."""

    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        pass


# The tools read their caller from a ContextVar the transport sets. There is
# no transport here, so the tests bind one — and binding it is now part of what
# they cover: a tool dispatched without a caller has to fail, not answer as
# whoever the module used to be hardcoded to.
ME = "alice@example.com"
ME_ID = 1


def _seed():
    D.set_caller_email(ME, ME_ID)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE food_log (
            id INTEGER PRIMARY KEY, user_email TEXT NOT NULL, user_id INTEGER,
            log_date DATE NOT NULL, meal TEXT NOT NULL, food_id INTEGER,
            food_name TEXT NOT NULL, servings REAL NOT NULL DEFAULT 1,
            calories REAL, protein REAL, carbs REAL, fat REAL, fiber REAL,
            sugar REAL, sodium REAL, caffeine REAL, alcohol_drinks REAL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            source TEXT NOT NULL DEFAULT 'fulldna', import_id INTEGER, source_key TEXT,
            source_meal TEXT, granularity TEXT);
        """
    )
    conn.execute(
        """INSERT INTO food_log
               (id, user_email, user_id, log_date, meal, food_name, servings,
                calories, protein, carbs, fat, fiber, caffeine, alcohol_drinks,
                created_at)
           VALUES (1, ?, ?, '2026-08-19', 'lunch', 'Chicken salad', 1, 450,
                   38.0, 12.0, 26.0, 4.0, NULL, NULL, '2026-08-19 12:30:00')""",
        (ME, ME_ID),
    )
    # A second user's row, to prove the tool cannot reach across accounts.
    conn.execute(
        """INSERT INTO food_log
               (id, user_email, user_id, log_date, meal, food_name, servings, calories)
           VALUES (2, 'someone-else@example.com', 99, '2026-08-19', 'lunch',
                   'Not his lunch', 1, 100)"""
    )
    conn.commit()
    D.get_db = lambda: _KeepOpen(conn)  # noqa: E731 — tools call get_db()
    D._local_zone = _REAL_LOCAL_ZONE  # undo any pin left by an earlier test
    return conn


def _row(conn, entry_id=1):
    return dict(conn.execute(
        "SELECT * FROM food_log WHERE id = ?", (entry_id,)).fetchone())


def _pin_zone(name):
    """Fix the timezone so clock assertions are independent of location history."""
    from zoneinfo import ZoneInfo
    D._local_zone = lambda day=None: ZoneInfo(name)  # noqa: E731


# ─── partial update ───────────────────────────────────────────────────────


def test_omitted_fields_keep_their_values():
    conn = _seed()
    out = json.loads(D.update_food_log_entry(1, servings=2))
    assert out["updated"] is True
    assert out["changed_fields"] == ["servings"]

    after = _row(conn)
    assert after["servings"] == 2
    # The whole point: nothing else moved.
    assert after["calories"] == 450
    assert after["protein"] == 38.0
    assert after["carbs"] == 12.0
    assert after["fat"] == 26.0
    assert after["fiber"] == 4.0
    assert after["food_name"] == "Chicken salad"
    assert after["meal"] == "lunch"


def test_explicit_null_clears_a_macro():
    conn = _seed()
    D.update_food_log_entry(1, fiber=None)
    after = _row(conn)
    assert after["fiber"] is None
    assert after["calories"] == 450          # neighbours untouched


def test_several_fields_at_once():
    conn = _seed()
    out = json.loads(
        D.update_food_log_entry(1, food_name="Chicken caesar", calories=610))
    assert out["changed_fields"] == ["calories", "food_name"]
    after = _row(conn)
    assert after["food_name"] == "Chicken caesar"
    assert after["calories"] == 610
    assert after["protein"] == 38.0


def test_nothing_to_update_is_rejected():
    _seed()
    assert D.update_food_log_entry(1).startswith("Error: nothing to update")


# ─── date and time ────────────────────────────────────────────────────────


def test_time_converts_from_local_to_utc():
    conn = _seed()
    _pin_zone("Europe/London")
    D.update_food_log_entry(1, time="13:45")
    # August is BST (UTC+1), and created_at is naive UTC.
    assert str(_row(conn)["created_at"]).startswith("2026-08-19 12:45")


def test_time_is_read_in_the_zone_he_was_in():
    conn = _seed()
    _pin_zone("America/New_York")
    D.update_food_log_entry(1, time="13:45")
    # The same wall clock, four hours further west (EDT).
    assert str(_row(conn)["created_at"]).startswith("2026-08-19 17:45")


def test_moving_the_day_stamps_the_time_on_the_new_day():
    conn = _seed()
    _pin_zone("Europe/London")
    D.update_food_log_entry(1, date="2026-08-17", time="09:00")
    after = _row(conn)
    assert str(after["log_date"])[:10] == "2026-08-17"
    assert str(after["created_at"]).startswith("2026-08-17 08:00")


def test_date_alone_leaves_the_timestamp_alone():
    conn = _seed()
    D.update_food_log_entry(1, date="2026-08-17")
    after = _row(conn)
    assert str(after["log_date"])[:10] == "2026-08-17"
    assert str(after["created_at"]).startswith("2026-08-19 12:30")


# ─── validation ───────────────────────────────────────────────────────────


def test_unknown_id_is_an_error_not_a_silent_noop():
    _seed()
    assert D.update_food_log_entry(999, calories=1).startswith(
        "Error: no food log entry with id 999")


def test_cannot_touch_another_users_row():
    conn = _seed()
    assert D.update_food_log_entry(2, calories=1).startswith("Error: no food log entry")
    assert _row(conn, 2)["calories"] == 100


def test_bad_meal_is_rejected():
    conn = _seed()
    assert D.update_food_log_entry(1, meal="brunch").startswith("Error: meal must be")
    assert _row(conn)["meal"] == "lunch"


def test_meal_is_normalised():
    conn = _seed()
    D.update_food_log_entry(1, meal="Dinner")
    assert _row(conn)["meal"] == "dinner"


def test_required_fields_cannot_be_nulled():
    conn = _seed()
    for field in ("food_name", "meal", "servings", "date"):
        assert D.update_food_log_entry(1, **{field: None}).startswith(
            f"Error: {field} cannot be null")
    assert _row(conn)["food_name"] == "Chicken salad"


def test_empty_food_name_is_rejected():
    conn = _seed()
    assert D.update_food_log_entry(1, food_name="   ").startswith(
        "Error: food_name cannot be empty")
    assert _row(conn)["food_name"] == "Chicken salad"


def test_nonpositive_servings_is_rejected():
    _seed()
    assert D.update_food_log_entry(1, servings=0).startswith(
        "Error: servings must be greater than 0")


def test_negative_macro_is_rejected():
    conn = _seed()
    assert D.update_food_log_entry(1, calories=-5).startswith(
        "Error: calories cannot be negative")
    assert _row(conn)["calories"] == 450


def test_malformed_date_and_time_are_rejected():
    conn = _seed()
    assert D.update_food_log_entry(1, date="19/08/2026").startswith(
        "Error: date must be YYYY-MM-DD")
    assert D.update_food_log_entry(1, time="lunchtime").startswith(
        "Error: time must be HH:MM")
    assert str(_row(conn)["log_date"])[:10] == "2026-08-19"


def test_a_rejected_edit_writes_nothing():
    conn = _seed()
    before = _row(conn)
    # Valid field alongside an invalid one — the whole call must be refused,
    # not applied up to the bad field.
    assert D.update_food_log_entry(1, calories=600, meal="brunch").startswith("Error:")
    assert _row(conn) == before


# ─── the id that makes editing possible ───────────────────────────────────


def test_get_food_log_exposes_the_id():
    _seed()
    out = json.loads(D.get_food_log(date="2026-08-19"))
    entries = out["entries_by_date"]["2026-08-19"]["lunch"]
    assert [e["id"] for e in entries] == [1]


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok   {name}")
            except AssertionError as e:
                failures += 1
                print(f"  FAIL {name}: {e}")
    print("all passed" if not failures else f"{failures} failed")
    sys.exit(1 if failures else 0)
