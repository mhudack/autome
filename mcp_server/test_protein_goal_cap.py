"""The MCP goal tools cap protein the same way the REST endpoints do (HUD-128).

A stored protein goal above 2.2 g/kg of the latest weight has to come back
capped from get_food_goals, and set_food_goals has to store the capped figure
and say so. Both now go through backend/services/protein_goal.py, the helper
the REST layer uses; backend/routers/test_protein_goal_cap.py covers that side.

Stored goal 220 g, weight 70 kg, cap round(2.2 x 70) = 154 g.

Pure-stdlib against in-memory SQLite: `python mcp_server/test_protein_goal_cap.py`.
"""

import json
import os
import sqlite3
import sys
from datetime import date

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dna_server as D  # noqa: E402

ME = "alice@example.com"
ME_ID = 1
STORED_PROTEIN = 220
WEIGHT_KG = 70.0
CAP = round(D.MAX_PROTEIN_G_PER_KG * WEIGHT_KG)   # 154

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


class _KeepOpen:
    """The tools close their connection in a finally block; the test needs
    the same in-memory DB across calls."""

    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        pass


def _seed(weight=WEIGHT_KG, later=None):
    D.set_caller_email(ME, ME_ID)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE food_goals (
            user_id INTEGER PRIMARY KEY, calorie_goal INTEGER,
            protein_goal INTEGER, carbs_goal INTEGER, fat_goal INTEGER,
            fiber_goal INTEGER, protein_pct REAL, carbs_pct REAL, fat_pct REAL,
            activity_adjustment BOOLEAN, goal_mode TEXT, calorie_deficit INTEGER,
            alcohol_weekly_goal REAL, food_region TEXT, updated_at TIMESTAMP);
        CREATE TABLE withings_measurements (
            user_id INTEGER, timestamp INTEGER, weight REAL,
            is_outlier BOOLEAN DEFAULT FALSE);
        CREATE TABLE oura_daily_activity (
            user_id INTEGER, day TEXT, active_calories INTEGER, total_calories INTEGER);
    """)
    # A goal saved before the weigh-in that now puts it over the cap.
    conn.execute("""
        INSERT INTO food_goals VALUES (?, 2900, ?, 300, 80, 30, 30.3, 41.4, 24.8,
                                       0, 'fixed', 0, NULL, 'US', NULL)
    """, (ME_ID, STORED_PROTEIN))
    if weight:
        conn.execute("INSERT INTO withings_measurements (user_id, timestamp, weight) VALUES (?, 1, 90.0)", (ME_ID,))
        conn.execute("INSERT INTO withings_measurements (user_id, timestamp, weight) VALUES (?, 2, ?)", (ME_ID, weight))
    for ts, w in enumerate(later or [], start=10):
        conn.execute("INSERT INTO withings_measurements (user_id, timestamp, weight) VALUES (?, ?, ?)", (ME_ID, ts, w))
    # Someone else, lighter, with a later weigh-in. Their weight must not cap mine.
    conn.execute("INSERT INTO withings_measurements (user_id, timestamp, weight) VALUES (99, 99, 40.0)")
    conn.commit()
    D.get_db = lambda: _KeepOpen(conn)  # noqa: E731
    D._local_today = lambda: date(2026, 10, 11)  # noqa: E731
    return conn


def test_get_food_goals_caps_a_stored_goal_above_the_cap():
    _seed()
    out = json.loads(D.get_food_goals(target_date="2026-10-11"))
    got = out["goals"]["protein"]
    check("get_food_goals protein is capped", got == CAP, f"got {got}, want {CAP}")


def test_get_food_goals_without_weight_returns_stored():
    _seed(weight=None)
    out = json.loads(D.get_food_goals(target_date="2026-10-11"))
    got = out["goals"]["protein"]
    check("no weight on record leaves the stored goal", got == STORED_PROTEIN,
          f"got {got}, want {STORED_PROTEIN}")


def test_get_food_goals_skips_an_implausible_latest_weighin():
    """A child on the family scale after the real weigh-in, then a reading in
    pounds: neither may set the cap."""
    _seed(later=[20.0, 440.0])
    got = json.loads(D.get_food_goals(target_date="2026-10-11"))["goals"]["protein"]
    check("caps against the latest plausible weight", got == CAP, f"got {got}, want {CAP}")


def test_get_food_goals_with_only_implausible_weights_is_uncapped():
    _seed(weight=None, later=[18.0])
    got = json.loads(D.get_food_goals(target_date="2026-10-11"))["goals"]["protein"]
    check("no plausible weight leaves the stored goal", got == STORED_PROTEIN,
          f"got {got}, want {STORED_PROTEIN}")


def test_set_food_goals_skips_an_implausible_latest_weighin():
    conn = _seed(later=[20.0])
    out = json.loads(D.set_food_goals(calorie_goal=3000, protein_pct=30))
    stored = conn.execute("SELECT protein_goal FROM food_goals WHERE user_id = ?",
                          (ME_ID,)).fetchone()["protein_goal"]
    check("set_food_goals stores the cap from the plausible weight", stored == CAP,
          f"got {stored}")
    check("the reason names the plausible weight",
          "70.0 kg" in out.get("protein_capped", {}).get("reason", ""),
          str(out.get("protein_capped")))


def test_set_food_goals_stores_the_capped_goal():
    conn = _seed()
    out = json.loads(D.set_food_goals(calorie_goal=3000, protein_pct=30))
    stored = conn.execute("SELECT protein_goal FROM food_goals WHERE user_id = ?",
                          (ME_ID,)).fetchone()["protein_goal"]
    check("set_food_goals returns the capped goal", out["goals"]["protein"] == CAP,
          f"got {out['goals']['protein']}")
    check("set_food_goals stores the capped goal", stored == CAP, f"got {stored}")
    check("set_food_goals says it capped",
          out.get("protein_capped", {}).get("requested_g") == 225
          and out["protein_capped"]["stored_g"] == CAP, str(out.get("protein_capped")))


class _PostgresLike:
    """SQLite underneath, Postgres' transaction rules on top: in a
    transaction, one failed statement aborts it and every later statement
    fails until a ROLLBACK TO SAVEPOINT; SAVEPOINT outside one is an error.
    That is the hazard a bare try/except around a query can't see on SQLite,
    where a failed statement leaves the transaction usable."""

    def __init__(self, conn):
        self._conn = conn
        self.in_transaction = False
        self.aborted = False
        self.statements = []
        self.fail_on = "withings_measurements"

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        self.statements.append(q)
        if q.startswith("SAVEPOINT") and not self.in_transaction:
            raise RuntimeError("SAVEPOINT can only be used in transaction blocks")
        if self.aborted:
            if q.startswith("ROLLBACK TO SAVEPOINT"):
                self.aborted = False
                return self._conn.execute(sql, params)
            raise RuntimeError("current transaction is aborted")
        if self.fail_on and self.fail_on in q:
            if self.in_transaction:
                self.aborted = True
            raise RuntimeError("relation withings_measurements does not exist")
        return self._conn.execute(sql, params)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        pass

    def transaction(self):
        from contextlib import contextmanager

        @contextmanager
        def tx():
            self.in_transaction = True
            self._conn.execute("BEGIN")
            try:
                yield self
                if self.aborted:
                    raise RuntimeError("COMMIT of an aborted transaction rolls back")
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            finally:
                self.in_transaction = False
                self.aborted = False
        return tx()


def _pg_like():
    conn = _seed()
    conn.isolation_level = None  # BEGIN/COMMIT are issued by the fake
    pg = _PostgresLike(conn)
    D.get_db = lambda: pg  # noqa: E731
    return conn, pg


def test_failed_lookup_in_a_transaction_does_not_abort_it():
    """The set_food_goals case: the weight lookup fails mid-transaction and
    the INSERT after it must still land."""
    conn, pg = _pg_like()
    with pg.transaction():
        cfg = D._load_food_goal_config(pg)
        pg.execute("UPDATE food_goals SET fiber_goal = 35 WHERE user_id = ?", (ME_ID,))
    check("the goal comes back uncapped", cfg["protein_goal"] == STORED_PROTEIN,
          f"got {cfg['protein_goal']}")
    fiber = conn.execute("SELECT fiber_goal FROM food_goals WHERE user_id = ?",
                         (ME_ID,)).fetchone()["fiber_goal"]
    check("the write after the failed lookup committed", fiber == 35, f"got {fiber}")
    st = pg.statements
    sp = [i for i, q in enumerate(st) if q == "SAVEPOINT protein_cap_weight"]
    wq = [i for i, q in enumerate(st) if "withings_measurements" in q]
    rb = [i for i, q in enumerate(st) if q == "ROLLBACK TO SAVEPOINT protein_cap_weight"]
    check("the lookup ran under a savepoint and was rolled back to it",
          sp and wq and rb and sp[0] < wq[0] < rb[0], str(st))


def test_successful_lookup_in_a_transaction_releases_its_savepoint():
    conn, pg = _pg_like()
    pg.fail_on = None
    with pg.transaction():
        cfg = D._load_food_goal_config(pg)
    check("capped inside a transaction", cfg["protein_goal"] == CAP, f"got {cfg['protein_goal']}")
    check("savepoint released", "RELEASE SAVEPOINT protein_cap_weight" in pg.statements)


def test_autocommit_lookup_takes_no_savepoint():
    """The MCP connection is in autocommit outside _write_transaction, and
    Postgres refuses SAVEPOINT there; taking one would turn every lookup into
    a failure and silently uncap every goal."""
    conn, pg = _pg_like()
    pg.fail_on = None
    cfg = D._load_food_goal_config(pg)
    check("capped in autocommit", cfg["protein_goal"] == CAP, f"got {cfg['protein_goal']}")
    check("no SAVEPOINT in autocommit",
          not any(q.startswith("SAVEPOINT") for q in pg.statements))


def test_set_food_goals_survives_a_failed_weight_lookup():
    conn, pg = _pg_like()
    out = json.loads(D.set_food_goals(calorie_goal=3000, protein_pct=30))
    stored = conn.execute("SELECT protein_goal FROM food_goals WHERE user_id = ?",
                          (ME_ID,)).fetchone()["protein_goal"]
    check("set_food_goals still writes", out.get("updated") is True, str(out))
    check("and stores the uncapped goal", stored == 225, f"got {stored}")
    check("and claims no cap", "protein_capped" not in out)


def test_the_postgres_wrapper_reports_its_transaction_state():
    class _Raw:
        autocommit = True
    w = D.PostgresConnectionWrapper(_Raw())
    check("autocommit is not a transaction", w.in_transaction is False)
    _Raw.autocommit = False
    check("out of autocommit is a transaction", w.in_transaction is True)


def test_the_mcp_server_uses_the_shared_helper():
    from backend.services import protein_goal as shared
    check("MAX_PROTEIN_G_PER_KG is the shared constant",
          D.MAX_PROTEIN_G_PER_KG is shared.MAX_PROTEIN_G_PER_KG)
    check("the cap goes through the shared function",
          D._shared_cap_protein_goal is shared.cap_protein_goal)


def _run():
    real_get_db, real_today = D.get_db, D._local_today
    try:
        for name, fn in sorted(globals().items()):
            if name.startswith("test_") and callable(fn):
                print(f"\n{name}")
                try:
                    fn()
                except Exception as e:  # an error is a failure, not a skip
                    print(f"  FAIL {name} raised {type(e).__name__}: {e}")
                    failures.append(name)
    finally:
        D.get_db, D._local_today = real_get_db, real_today
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
