#!/usr/bin/env python3
"""Every REST reader of the protein goal applies the same 2.2 g/kg cap (HUD-128).

`/api/food/goals` capped the stored protein target at MAX_PROTEIN_G_PER_KG of
the latest weight (#41); `/api/food/balance` returned the stored column raw.
The dashboard reads both: the Food & Body panel's protein floor comes from
/balance, the macro bars from /goals. A goal saved before a weigh-in (or
before #41) sits above the cap in the table, and the two showed different
targets for the same person on the same day.

Each path gets the same case: a stored goal of 220 g against a 70 kg weight,
where the cap is round(2.2 x 70) = 154 g. The database is a fake that answers
by table, so this runs anywhere: `python backend/routers/test_protein_goal_cap.py`.
"""

import os
import sys
from contextlib import contextmanager
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.auth.dependencies import User  # noqa: E402
from backend.routers import food  # noqa: E402
from backend.services import life_insights  # noqa: E402
from backend.services.protein_goal import (  # noqa: E402
    MAX_PLAUSIBLE_WEIGHT_KG,
    MAX_PROTEIN_G_PER_KG,
    MIN_PLAUSIBLE_WEIGHT_KG,
    cap_protein_goal,
    protein_cap_g,
)

failures = []

ME = User(email="t@example.com", name="", picture="", user_id=424242)
STORED_PROTEIN = 220
WEIGHT_KG = 70.0
CAP = round(MAX_PROTEIN_G_PER_KG * WEIGHT_KG)   # 154
TODAY = date(2026, 10, 11)


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _FakeConn:
    """Answers by the table a query reads. Records which user each query was
    scoped to, so the test also notices a weight lookup that isn't."""

    def __init__(self, protein_goal=STORED_PROTEIN, weight=WEIGHT_KG, has_goals=True,
                 weights=None, weight_lookup_fails=False):
        self.goal_row = {
            "calorie_goal": 2900, "protein_goal": protein_goal, "carbs_goal": 300,
            "fat_goal": 80, "fiber_goal": 30, "protein_pct": 30.0,
            "carbs_pct": 41.0, "fat_pct": 25.0, "activity_adjustment": False,
            "goal_mode": "fixed", "calorie_deficit": 0,
            "alcohol_weekly_goal": None, "food_region": "US",
        } if has_goals else None
        # Newest first. The range filter is applied only when the SQL asks for
        # it, so a lookup that forgets the filter gets the implausible reading.
        self.weights = weights if weights is not None else ([weight] if weight else [])
        self.weight_lookup_fails = weight_lookup_fails
        self.weight_params = []
        self.statements = []

    def execute(self, sql, params=()):
        self.statements.append(" ".join(sql.split()))
        if "FROM food_goals" in sql:
            return _Result([self.goal_row] if self.goal_row else [])
        if "FROM withings_measurements" in sql:
            self.weight_params.append(tuple(params))
            if self.weight_lookup_fails:
                raise RuntimeError("relation withings_measurements does not exist")
            ws = self.weights
            if (f"BETWEEN {MIN_PLAUSIBLE_WEIGHT_KG} AND {MAX_PLAUSIBLE_WEIGHT_KG}"
                    in " ".join(sql.split())):
                ws = [w for w in ws if MIN_PLAUSIBLE_WEIGHT_KG <= w <= MAX_PLAUSIBLE_WEIGHT_KG]
            return _Result([{"weight": ws[0]}] if ws else [])
        return _Result([])

    def commit(self):
        pass


def _bind(conn):
    @contextmanager
    def ctx():
        yield conn
    food.get_db_context = ctx
    food.today_for = lambda c, uid: TODAY
    food.today_iso = lambda c, uid: TODAY.isoformat()


def _goals(conn):
    _bind(conn)
    return food.get_food_goals(user=ME)


def _balance(conn):
    _bind(conn)
    return food.get_calorie_balance(days=7, end_date=None, user=ME)


# ─── the shared helper ────────────────────────────────────────────────────

def test_helper():
    check("caps a goal above 2.2 g/kg", cap_protein_goal(STORED_PROTEIN, WEIGHT_KG) == CAP)
    check("leaves a goal under the cap alone", cap_protein_goal(120, WEIGHT_KG) == 120)
    check("unknown weight leaves the goal alone", cap_protein_goal(STORED_PROTEIN, None) == STORED_PROTEIN)
    check("zero weight is unknown, not a zero cap", cap_protein_goal(STORED_PROTEIN, 0) == STORED_PROTEIN)
    check("missing goal stays missing", cap_protein_goal(None, WEIGHT_KG) is None)
    check("cap is 154 g at 70 kg", protein_cap_g(WEIGHT_KG) == 154)
    check("food.py uses the shared constant",
          food.MAX_PROTEIN_G_PER_KG is MAX_PROTEIN_G_PER_KG)


def test_helper_ignores_implausible_weights():
    check("a 20 kg child sets no cap", cap_protein_goal(STORED_PROTEIN, 20.0) == STORED_PROTEIN)
    check("a reading in pounds (400) sets no cap", cap_protein_goal(STORED_PROTEIN, 400.0) == STORED_PROTEIN)
    check("29.9 kg is out", protein_cap_g(29.9) is None)
    check("30 kg is in", protein_cap_g(30.0) == 66)
    check("300 kg is in", protein_cap_g(300.0) == 660)
    check("300.1 kg is out", protein_cap_g(300.1) is None)


# ─── implausible weigh-ins, every path ────────────────────────────────────

# Newest first: the child stepped on the scale after the real weigh-in.
CHILD_THEN_ADULT = [20.0, WEIGHT_KG]
POUNDS_ONLY = [440.0]


def test_goals_skips_an_implausible_latest_weighin():
    out = _goals(_FakeConn(weights=CHILD_THEN_ADULT))
    check("/goals caps against the latest plausible weight", out["protein_goal"] == CAP,
          f"got {out['protein_goal']}, want {CAP}")
    check("/goals reports that weight", out["body_weight_kg"] == WEIGHT_KG,
          f"got {out['body_weight_kg']}")
    check("/goals reports the cap in grams", out["protein_cap_g"] == CAP,
          f"got {out.get('protein_cap_g')}")
    out = _goals(_FakeConn(weights=POUNDS_ONLY))
    check("/goals with no plausible weight is uncapped", out["protein_goal"] == STORED_PROTEIN,
          f"got {out['protein_goal']}")
    check("/goals with no plausible weight has no cap", out["protein_cap_g"] is None)


def test_balance_skips_an_implausible_latest_weighin():
    out = _balance(_FakeConn(weights=CHILD_THEN_ADULT))
    check("/balance caps against the latest plausible weight", out["protein_goal"] == CAP,
          f"got {out['protein_goal']}, want {CAP}")
    out = _balance(_FakeConn(weights=POUNDS_ONLY))
    check("/balance with no plausible weight is uncapped", out["protein_goal"] == STORED_PROTEIN,
          f"got {out['protein_goal']}")


def test_life_insights_skips_an_implausible_latest_weighin():
    got = life_insights._gather_nutrition(
        _FakeConn(weights=CHILD_THEN_ADULT), ME.user_id)["goals"]["protein_goal"]
    check("life insights caps against the latest plausible weight", got == CAP,
          f"got {got}, want {CAP}")
    got = life_insights._gather_nutrition(
        _FakeConn(weights=POUNDS_ONLY), ME.user_id)["goals"]["protein_goal"]
    check("life insights with no plausible weight is uncapped", got == STORED_PROTEIN,
          f"got {got}")


def test_life_insights_survives_a_failed_weight_lookup():
    """A failed lookup costs the cap, not the section, and is rolled back to a
    savepoint so the shared Postgres transaction stays usable for the
    gatherers after this one."""
    conn = _FakeConn(weight_lookup_fails=True)
    out = life_insights._gather_nutrition(conn, ME.user_id)
    got = out.get("goals", {}).get("protein_goal")
    check("nutrition goals still present, protein uncapped", got == STORED_PROTEIN,
          f"got {got}")
    stmts = conn.statements
    sp = [i for i, q in enumerate(stmts) if q.startswith("SAVEPOINT ")]
    rb = [i for i, q in enumerate(stmts) if q.startswith("ROLLBACK TO SAVEPOINT ")]
    wq = [i for i, q in enumerate(stmts) if "FROM withings_measurements" in q]
    check("the lookup ran under a savepoint and was rolled back to it",
          sp and rb and wq and sp[0] < wq[0] < rb[0], str(stmts))
    ok = _FakeConn()
    life_insights._gather_nutrition(ok, ME.user_id)
    check("a successful lookup releases its savepoint",
          any(q.startswith("RELEASE SAVEPOINT ") for q in ok.statements))


# ─── /api/food/goals ──────────────────────────────────────────────────────

def test_goals_caps_a_stored_goal_above_the_cap():
    conn = _FakeConn()
    out = _goals(conn)
    check("/goals protein_goal is capped", out["protein_goal"] == CAP,
          f"got {out['protein_goal']}, want {CAP}")
    check("/goals weight lookup is scoped to the person",
          conn.weight_params and all(ME.user_id in p for p in conn.weight_params))


# ─── /api/food/balance ────────────────────────────────────────────────────

def test_balance_caps_a_stored_goal_above_the_cap():
    """The bug: this returned 220 while /goals returned 154."""
    conn = _FakeConn()
    out = _balance(conn)
    check("/balance protein_goal is capped", out["protein_goal"] == CAP,
          f"got {out['protein_goal']}, want {CAP}")
    check("/balance weight lookup is scoped to the person",
          conn.weight_params and all(ME.user_id in p for p in conn.weight_params))


def test_balance_and_goals_agree():
    for label, conn_args in (
        ("stored above cap", {}),
        ("stored under cap", {"protein_goal": 120}),
        ("no weight on record", {"weight": None}),
        ("no goals row", {"has_goals": False}),
        ("no goals row, light person", {"has_goals": False, "weight": 55.0}),
    ):
        g = _goals(_FakeConn(**conn_args))["protein_goal"]
        b = _balance(_FakeConn(**conn_args))["protein_goal"]
        check(f"{label}: /balance ({b}) == /goals ({g})", g == b)


def test_balance_keeps_its_fields():
    """Swift widgets decode these as required: none may go missing."""
    out = _balance(_FakeConn())
    for key in ("start_date", "end_date", "daily", "protein_goal",
                "carbs_goal", "fat_goal", "fiber_goal"):
        check(f"/balance still returns {key}", key in out)


# ─── life insights ────────────────────────────────────────────────────────

def test_life_insights_caps_the_goal_it_hands_the_model():
    conn = _FakeConn()
    out = life_insights._gather_nutrition(conn, ME.user_id)
    got = out.get("goals", {}).get("protein_goal")
    check("life insights protein_goal is capped", got == CAP, f"got {got}, want {CAP}")
    check("life insights weight lookup is scoped to the person",
          conn.weight_params and all(ME.user_id in p for p in conn.weight_params))


def _run():
    real = (food.get_db_context, food.today_for, food.today_iso)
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
        food.get_db_context, food.today_for, food.today_iso = real
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
