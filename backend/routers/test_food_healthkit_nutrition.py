#!/usr/bin/env python3
"""Nutrition other apps wrote to Apple Health (HUD-26, m226).

Runs the real routes on a FakeDB (backend/testing/importkit/fakedb.py):

  replace   a POST replaces the window per source app: new rows land, an edit
            overwrites, a day gone from the phone is deleted, an app named
            only in cleared_sources is emptied, other apps and days outside the
            window are untouched, a repeat changes nothing
  tenancy   one person's POST never touches another's rows; GET shows only
            your own
  limits    rows outside the window, a window over 400 days, too many rows,
            negative or absurd numbers, duplicate day+source and long strings
            are refused and write nothing
  own app   our bundle id (and anything named like us) is refused whole
  isolation imported rows never reach food_log or the Apple Health export
  totals    /log lists them, /summary adds them to the food log's totals and
            flags days with both, /summary/week and /balance do the same

    .venv/bin/python backend/routers/test_food_healthkit_nutrition.py
"""

import json
import sys
import traceback
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend.testing.importkit import bootstrap  # noqa: E402,F401 — hermetic first
from backend.testing.importkit.fakedb import FakeAppConn, FakeDB  # noqa: E402

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import backend.routers.food as FOOD  # noqa: E402
import backend.routers.food_healthkit as HK  # noqa: E402
from backend.auth.dependencies import require_auth  # noqa: E402
from backend.services import nutrition_imported as NI  # noqa: E402

ME, YOU = 4242, 777
URL = "/api/food/import/healthkit-nutrition"
MFP = "com.myfitnesspal.mfp"
CRON = "com.cronometer.app"


class U:
    def __init__(self, uid):
        self.user_id = uid
        self.email = f"u{uid}@example.test"


def row(day, bundle=MFP, name="MyFitnessPal", **kw):
    r = {"date": day, "source_bundle": bundle, "source_name": name, "calories": 500,
         "protein_g": 30, "carbs_g": 50, "fat_g": 15, "fiber_g": 5, "sugar_g": 10,
         "sodium_mg": 800, "caffeine_mg": None, "alcohol_drinks": None}
    r.update(kw)
    return r


def body(rows, frm="2026-03-01", to="2026-03-31", **kw):
    return {"from": frm, "to": to, "rows": rows, **kw}


class Env:
    def __init__(self):
        self.db = FakeDB()
        for t in ("nutrition_imported_daily", "food_log", "food_photos", "food_goals", "oura_daily_activity",
                  "withings_measurements", "nutrition_import_days"):
            self.db.seed(t, [])
        self.user = U(ME)

        @contextmanager
        def ctx():
            yield FakeAppConn(self.db)

        self._saved = [(HK, "get_db_context", HK.get_db_context),
                       (FOOD, "get_db_context", FOOD.get_db_context)]
        HK.get_db_context = ctx
        FOOD.get_db_context = ctx
        app = FastAPI()
        app.include_router(HK.router)
        app.include_router(FOOD.router)
        app.dependency_overrides[require_auth] = lambda: self.user
        self.client = TestClient(app)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        for mod, attr, v in reversed(self._saved):
            setattr(mod, attr, v)

    def post(self, b):
        return self.client.post(URL, json=b)

    def stored(self, uid=ME):
        return sorted(((str(r["date"])[:10], r["source_bundle"], r["calories"])
                       for r in self.db.rows("nutrition_imported_daily") if r["user_id"] == uid))


def test_insert_edit_delete_and_other_sources_untouched():
    with Env() as e:
        r = e.post(body([row("2026-03-02"), row("2026-03-03"), row("2026-03-02", CRON, "Cronometer", calories=900)]))
        assert r.status_code == 200, r.text
        assert r.json()["inserted"] == 3 and r.json()["deleted"] == 0
        assert len(e.stored()) == 3
        # MFP edits the 2nd and drops the 3rd; Cronometer isn't in the body.
        r = e.post(body([row("2026-03-02", calories=555)]))
        assert r.status_code == 200, r.text
        assert r.json() == {"from": "2026-03-01", "to": "2026-03-31", "inserted": 1, "deleted": 2,
                            "sources": [MFP], "cleared_sources": []}, r.json()
        assert e.stored() == [("2026-03-02", CRON, 900), ("2026-03-02", MFP, 555)], e.stored()


def test_window_bounds_the_replacement():
    with Env() as e:
        e.post(body([row("2026-02-10"), row("2026-03-10")], frm="2026-02-01", to="2026-03-31"))
        # A later sync of March only: February (outside it) stays.
        e.post(body([], frm="2026-03-01", to="2026-03-31", cleared_sources=[MFP]))
        assert e.stored() == [("2026-02-10", MFP, 500)], e.stored()


def test_cleared_source_with_no_rows_is_emptied_and_empty_body_is_a_noop():
    with Env() as e:
        e.post(body([row("2026-03-02"), row("2026-03-02", CRON, "Cronometer")]))
        r = e.post(body([], cleared_sources=[CRON]))
        assert r.status_code == 200 and r.json()["deleted"] == 1, r.text
        assert e.stored() == [("2026-03-02", MFP, 500)]
        r = e.post(body([]))
        assert r.status_code == 200 and r.json()["deleted"] == 0
        assert len(e.stored()) == 1, "no rows and no cleared sources deletes nothing"


def test_repeat_is_idempotent():
    with Env() as e:
        b = body([row("2026-03-02"), row("2026-03-04", CRON, "Cronometer")])
        e.post(b)
        first = e.stored()
        r = e.post(b)
        assert r.status_code == 200
        assert e.stored() == first and len(first) == 2


def test_tenancy():
    with Env() as e:
        e.post(body([row("2026-03-02", calories=111)]))
        e.user = U(YOU)
        e.post(body([row("2026-03-02", calories=222)]))
        assert e.stored(ME) == [("2026-03-02", MFP, 111)]
        assert e.stored(YOU) == [("2026-03-02", MFP, 222)]
        # YOU clearing MFP leaves ME's rows alone.
        e.post(body([], cleared_sources=[MFP]))
        assert e.stored(ME) == [("2026-03-02", MFP, 111)] and e.stored(YOU) == []
        got = e.client.get(URL, params={"from": "2026-03-01", "to": "2026-03-31"}).json()
        assert got["rows"] == [] and got["sources"] == []
        e.user = U(ME)
        got = e.client.get(URL, params={"from": "2026-03-01", "to": "2026-03-31"}).json()
        assert [r["calories"] for r in got["rows"]] == [111]


def test_get_summarizes_sources():
    with Env() as e:
        e.post(body([row("2026-03-02"), row("2026-03-03"), row("2026-03-03", CRON, "Cronometer")]))
        got = e.client.get(URL, params={"from": "2026-03-01", "to": "2026-03-31"})
        assert got.status_code == 200, got.text
        got = got.json()
        assert [(s["source_bundle"], s["days"]) for s in got["sources"]] == [(CRON, 1), (MFP, 2)]
        assert all(s["last_synced_at"] for s in got["sources"])
        assert len(got["rows"]) == 3 and got["rows"][0]["date"] == "2026-03-02"
        assert e.client.get(URL, params={"from": "2026-03-31", "to": "2026-03-01"}).status_code == 422
        assert e.client.get(URL, params={"from": "2024-01-01", "to": "2026-03-01"}).status_code == 422


def _refused(e, b, code=422):
    before = e.stored()
    r = e.post(b)
    assert r.status_code == code, (r.status_code, r.text)
    assert e.stored() == before, "a refused request writes nothing"


def test_validation_refuses_and_writes_nothing():
    with Env() as e:
        e.post(body([row("2026-03-02")]))
        _refused(e, body([row("2026-04-02")]))                                   # outside window
        _refused(e, body([row("2026-03-02")], frm="2026-03-31", to="2026-03-01"))  # backwards
        _refused(e, body([], frm="2025-01-01", to="2026-03-01"))                 # > 400 days
        _refused(e, body([row("2026-03-02", calories=-1)]))
        _refused(e, body([row("2026-03-02", calories=10**9)]))
        before = e.stored()
        nan = e.client.post(URL, content=json.dumps(body([row("2026-03-02")])).replace('"protein_g": 30', '"protein_g": NaN'),
                            headers={"content-type": "application/json"})
        assert nan.status_code == 422 and e.stored() == before, nan.status_code
        _refused(e, body([row("2026-03-02", alcohol_drinks=1000)]))
        _refused(e, body([row("2026-03-02"), row("2026-03-02", calories=2)]))    # duplicate day+source
        _refused(e, body([row("2026-03-02", source_name="x" * 201)]))
        _refused(e, body([row("2026-03-02", source_bundle="a" * 201)]))
        _refused(e, body([row("2026-03-02", source_bundle="not a bundle!")]))
        _refused(e, body([row("2026-03-02", source_name="bad\x00name")]))
        _refused(e, body([row("2026-03-02")], cleared_sources=["x" * 300]))
        _refused(e, body([row("2026-03-02", extra=1)]))
        _refused(e, body([row("not-a-date")]))
        rows = [row(f"2026-03-{1 + i % 28:02d}", f"com.app{i}", f"App {i}") for i in range(HK.MAX_ROWS + 1)]
        _refused(e, body(rows))
        ok = body([row("2026-03-01"), row("2026-03-31", CRON, "Cronometer", calories=0)])
        assert e.post(ok).status_code == 200, "the window's own edges are inside it"
        ok400 = body([], frm="2025-02-04", to="2026-03-10")
        assert (date(2026, 3, 10) - date(2025, 2, 4)).days + 1 == 400
        assert e.post(ok400).status_code == 200


def test_own_app_is_refused_whole():
    own = "com.example.autome"
    with Env() as e:
        for bad in (row("2026-03-02", own, "Whatever"),
                    row("2026-03-02", own.upper(), "Whatever"),
                    row("2026-03-02", own + ".widget", "Whatever"),
                    row("2026-03-02", "com.example.x", "Autome"),
                    row("2026-03-02", "com.example.x", "Autome")):
            _refused(e, body([row("2026-03-03"), bad]))
        _refused(e, body([], cleared_sources=[own]))
        assert e.stored() == []
    # The constant tracks the app's real bundle id.
    cfg = (ROOT / "frontend" / "capacitor.config.ts").read_text()
    assert f"appId: '{NI.OWN_APP_BUNDLE}'" in cfg, "OWN_APP_BUNDLE drifted from capacitor.config.ts"


def test_never_in_food_log_or_the_export():
    with Env() as e:
        e.post(body([row("2026-03-02")]))
        assert e.db.rows("food_log") == []
        assert e.db.rows("food_log_deletions") == [] if "food_log_deletions" in e.db.tables() else True
        exp = e.client.get("/api/food/export/nutrition", params={"since": "2026-03-01"})
        # The export reads food_log only; whatever it answers carries no
        # imported figure (it may need tables this fake doesn't seed).
        assert "MyFitnessPal" not in exp.text and MFP not in exp.text
    src = (ROOT / "backend/routers/food_reports.py").read_text()
    exp_src = src[src.index('@router.get("/export/nutrition")'):src.index('@router.get("/energy-balance")')]
    assert "nutrition_imported_daily" not in exp_src and "NI." not in exp_src


def test_log_lists_imported_by_source():
    with Env() as e:
        e.db.seed("food_log", [])
        e.post(body([row("2026-03-02"), row("2026-03-02", CRON, "Cronometer", calories=700)]))
        e.user = U(YOU)
        e.post(body([row("2026-03-02", calories=1)]))
        e.user = U(ME)
        r = e.client.get("/api/food/log", params={"log_date": "2026-03-02"})
        assert r.status_code == 200, r.text
        imp = r.json()["imported"]
        assert [(i["source_name"], i["calories"]) for i in imp] == [("Cronometer", 700), ("MyFitnessPal", 500)]
        assert r.json()["meals"]["breakfast"] == []
        assert e.client.get("/api/food/log", params={"log_date": "2026-03-09"}).json()["imported"] == []


def test_totals_helper_keeps_unrecorded_as_none():
    items = [{"calories": 100, "caffeine_mg": None}, {"calories": 50, "caffeine_mg": None}]
    t = NI.totals(items)
    assert t["calories"] == 150 and t["caffeine_mg"] is None
    assert NI.totals([])["calories"] is None


def test_summary_balance_and_week_combine_food_log_and_imported():
    day, only = "2026-03-02", "2026-03-03"
    with Env() as e:
        e.post(body([row(day, calories=500, protein_g=30), row(only, calories=300, protein_g=10)]))
        # Aggregates the fake can't run are answered by a responder that
        # reads the same seeded food_log, so the combine logic is what's tested.
        e.db.responder = lambda sql, params, db: _agg(sql, params, db)
        e.db.seed("food_log", [{"id": 1, "user_id": ME, "log_date": day, "meal": "lunch",
                                "servings": 1, "calories": 400, "protein": 20, "carbs": 40, "fat": 10,
                                "fiber": 3, "sugar": 4, "sodium": 100, "caffeine": 50,
                                "alcohol_drinks": None, "source": "fulldna", "granularity": None,
                                "food_name": "Soup", "created_at": datetime(2026, 3, 2, 12)}])
        s = e.client.get("/api/food/summary", params={"log_date": day})
        assert s.status_code == 200, s.text
        s = s.json()
        assert s["total_calories"] == 900 and s["total_protein"] == 50, s
        assert s["both_sources"] is True and len(s["imported"]) == 1
        s2 = e.client.get("/api/food/summary", params={"log_date": only}).json()
        assert s2["total_calories"] == 300 and s2["both_sources"] is False, s2
        s3 = e.client.get("/api/food/summary", params={"log_date": "2026-03-09"}).json()
        assert s3["total_calories"] == 0 and s3["imported"] == [] and s3["both_sources"] is False
        # Another person's imported rows are not in my totals.
        e.user = U(YOU)
        e.post(body([row(day, calories=9999)]))
        e.user = U(ME)
        assert e.client.get("/api/food/summary", params={"log_date": day}).json()["total_calories"] == 900

        w = e.client.get("/api/food/summary/week", params={"log_date": "2026-03-04"})
        assert w.status_code == 200, w.text
        wd = w.json()["daily"]
        assert wd[day]["total_calories"] == 900 and wd[day]["both_sources"] is True
        assert wd[only]["total_calories"] == 300 and wd[only]["both_sources"] is False
        assert w.json()["days_logged"] == 2

        b = e.client.get("/api/food/balance", params={"days": 3, "end_date": "2026-03-04"})
        assert b.status_code == 200, b.text
        bd = {d["date"]: d for d in b.json()["daily"]}
        assert bd[day]["consumed"] == 900 and bd[day]["both_sources"] is True
        assert bd[day]["imported_sources"] == ["MyFitnessPal"]
        assert bd[only]["consumed"] == 300 and bd[only]["both_sources"] is False


def _agg(sql, params, db):
    """Stand-ins for the aggregate queries the combine routes run."""
    s = " ".join(sql.split())
    if "FROM withings_measurements" in s:
        return [], ["weight"]
    if "FROM food_log" in s and ("caffeine > 0" in s or "alcohol_drinks > 0" in s):
        col = "caffeine" if "caffeine > 0" in s else "alcohol_drinks"
        rs = [r for r in db.rows("food_log", committed=False)
              if str(r["user_id"]) == str(params[0]) and str(r["log_date"])[:10] == params[1]
              and (r.get(col) or 0) > 0]
        return ([(r["id"], r["food_name"], r["meal"], r[col] * r["servings"], r["created_at"],
                  r["source"], r["granularity"]) for r in rs],
                ["id", "food_name", "meal", "caffeine_mg" if col == "caffeine" else "drinks",
                 "created_at", "source", "granularity"])
    if "FROM food_log" in s and "alcohol_drinks" in s and "log_date <=" in s:
        hi = date.fromisoformat(params[1])
        lo = hi - timedelta(days=7)
        by = {}
        for r in db.rows("food_log", committed=False):
            d = date.fromisoformat(str(r["log_date"])[:10])
            if str(r["user_id"]) == str(params[0]) and lo < d <= hi:
                by.setdefault(d, []).append(r)
        if "GROUP BY" in s:
            return ([(d, sum((r.get("alcohol_drinks") or 0) * r["servings"] for r in rs),
                      sum(1 for r in rs if r.get("alcohol_drinks") is not None or r["source"] == "fulldna"))
                     for d, rs in sorted(by.items())], ["log_date", "drinks", "logged"])
        return ([(sum((r.get("alcohol_drinks") or 0) * r["servings"] for rs in by.values() for r in rs),)],
                ["drinks"])
    if "FROM food_log" in s and "SUM(calories * servings)" in s:
        uid = params[0]
        lo = hi = params[1]
        if "BETWEEN" in s:
            lo, hi = params[1], params[2]
        by = {}
        for r in db.rows("food_log", committed=False):
            if str(r["user_id"]) != str(uid) or not (lo <= str(r["log_date"])[:10] <= hi):
                continue
            by.setdefault(str(r["log_date"])[:10], []).append(r)

        def tot(rs, k):
            return sum((r.get(k) or 0) * (r.get("servings") or 1) for r in rs)

        if "GROUP BY meal, granularity" in s:
            rs = by.get(lo, [])
            grouped: dict[tuple, list] = {}
            for r in rs:
                grouped.setdefault((r.get("meal"), r.get("granularity")), []).append(r)
            cols = ["meal", "granularity", "total_calories", "total_protein", "total_carbs", "total_fat",
                    "total_fiber", "total_sugar", "total_sodium", "total_caffeine", "total_alcohol_drinks",
                    "n_rows", "caffeine_rows", "alcohol_rows", "sources"]
            keys = ["calories", "protein", "carbs", "fat", "fiber", "sugar", "sodium", "caffeine", "alcohol_drinks"]
            return [(m, gr, *[tot(grs, k) for k in keys], len(grs),
                     sum(1 for r in grs if r.get("caffeine") is not None or r["source"] == "fulldna"),
                     sum(1 for r in grs if r.get("alcohol_drinks") is not None or r["source"] == "fulldna"),
                     sorted({r["source"] for r in grs}))
                    for (m, gr), grs in grouped.items()], cols
        if "GROUP BY meal" in s:
            return [], ["meal", "calories", "protein", "carbs", "fat"]
        if "log_date," in s and "GROUP BY log_date" in s:
            if "total_calories" in s:
                cols = ["log_date", "total_calories", "total_protein", "total_carbs", "total_fat",
                        "total_fiber", "total_sugar", "total_sodium", "total_caffeine", "total_alcohol_drinks",
                        "caffeine_rows", "alcohol_rows"]
                keys = ["calories", "protein", "carbs", "fat", "fiber", "sugar", "sodium", "caffeine", "alcohol_drinks"]
                return [(date.fromisoformat(d), *[tot(rs, k) for k in keys],
                         sum(1 for r in rs if r.get("caffeine") is not None or r["source"] == "fulldna"),
                         sum(1 for r in rs if r.get("alcohol_drinks") is not None or r["source"] == "fulldna"))
                        for d, rs in sorted(by.items())], cols
            else:
                cols = ["log_date", "consumed", "protein", "carbs", "fat", "fiber"]
                keys = ["calories", "protein", "carbs", "fat", "fiber"]
            return [(date.fromisoformat(d), *[tot(rs, k) for k in keys]) for d, rs in sorted(by.items())], cols
        rs = by.get(lo, [])
        cols = ["total_calories", "total_protein", "total_carbs", "total_fat", "total_fiber", "total_sugar",
                "total_sodium", "total_caffeine", "total_alcohol_drinks", "n_rows", "caffeine_rows",
                "alcohol_rows", "sources"]
        keys = ["calories", "protein", "carbs", "fat", "fiber", "sugar", "sodium", "caffeine", "alcohol_drinks"]
        return [(*[tot(rs, k) for k in keys], len(rs), 0, 0, sorted({r["source"] for r in rs}))], cols
    return None


def _seed_log(e, uid, day, **kw):
    r = {"id": len(e.db.rows("food_log")) + 1, "user_id": uid, "log_date": day, "meal": "lunch",
         "servings": 1, "calories": 400, "protein": 20, "carbs": 40, "fat": 10, "fiber": 3, "sugar": 4,
         "sodium": 100, "caffeine": None, "alcohol_drinks": None, "source": "fulldna",
         "granularity": None, "food_name": "Soup", "created_at": datetime(2026, 3, 2, 12)}
    r.update(kw)
    e.db.seed("food_log", [r])


NINE = dict(calories=1000.4, protein_g=11, carbs_g=22, fat_g=33, fiber_g=44, sugar_g=55,
            sodium_mg=66, caffeine_mg=77, alcohol_drinks=3)


def test_all_nine_nutrients_add_in_summary_week_and_balance():
    day = "2026-03-02"
    with Env() as e:
        e.db.responder = _agg
        _seed_log(e, ME, day, caffeine=50)
        e.post(body([row(day, **NINE)]))
        s = e.client.get("/api/food/summary", params={"log_date": day}).json()
        want = {"total_calories": 400 + 1000, "total_protein": 31, "total_carbs": 62, "total_fat": 43,
                "total_fiber": 47, "total_sugar": 59, "total_sodium": 166, "total_caffeine": 127,
                "total_alcohol_drinks": 3}
        assert {k: s[k] for k in want} == want, s
        wk = e.client.get("/api/food/summary/week", params={"log_date": day}).json()["daily"][day]
        assert {k: wk[k] for k in want} == want, wk
        bd = {d["date"]: d for d in e.client.get(
            "/api/food/balance", params={"days": 2, "end_date": day}).json()["daily"]}[day]
        assert (bd["consumed"], bd["protein"], bd["carbs"], bd["fat"], bd["fiber"]) == (1400, 31, 62, 43, 47), bd


def test_recorded_flags_on_imported_only_days():
    day, other = "2026-03-02", "2026-03-03"
    with Env() as e:
        e.db.responder = _agg
        e.post(body([row(day, caffeine_mg=None, alcohol_drinks=None),
                     row(other, caffeine_mg=0, alcohol_drinks=2)]))
        s = e.client.get("/api/food/summary", params={"log_date": day}).json()
        assert s["caffeine_recorded"] is False and s["alcohol_recorded"] is False, s
        s = e.client.get("/api/food/summary", params={"log_date": other}).json()
        assert s["caffeine_recorded"] is True and s["alcohol_recorded"] is True, s
        assert e.client.get("/api/food/summary", params={"log_date": "2026-03-09"}).json()["caffeine_recorded"] is True


def test_week_averages_use_only_days_that_recorded_the_value():
    with Env() as e:
        e.db.responder = _agg
        # Mar 1: logged here, 100 mg and 4 drinks. Mar 2: an app that records
        # neither. Mar 3: an app that wrote 0 caffeine and 2 drinks.
        _seed_log(e, ME, "2026-03-01", caffeine=100, alcohol_drinks=4)
        e.post(body([row("2026-03-02", caffeine_mg=None, alcohol_drinks=None),
                     row("2026-03-03", caffeine_mg=0, alcohol_drinks=2)]))
        w = e.client.get("/api/food/summary/week", params={"log_date": "2026-03-05"}).json()
        assert w["averages"]["caffeine"] == 50.0, w["averages"]       # (100 + 0) / 2
        assert w["averages"]["alcohol_drinks"] == 3.0, w["averages"]   # (4 + 2) / 2
        assert w["days_logged"] == 3
        assert w["daily"]["2026-03-02"]["caffeine_recorded"] is False


def test_week_crossing_a_month_boundary():
    with Env() as e:
        e.db.responder = _agg
        _seed_log(e, ME, "2026-02-27")
        e.post(body([row("2026-02-28", calories=300), row("2026-03-02", calories=700)],
                    frm="2026-02-20", to="2026-03-05"))
        w = e.client.get("/api/food/summary/week", params={"log_date": "2026-03-04"}).json()
        assert w["start_date"] == "2026-02-26"
        assert sorted(w["daily"]) == ["2026-02-27", "2026-02-28", "2026-03-02"], sorted(w["daily"])
        assert w["daily"]["2026-02-28"]["total_calories"] == 300
        b = e.client.get("/api/food/balance", params={"days": 8, "end_date": "2026-03-04"}).json()["daily"]
        assert [d["consumed"] for d in b if d["date"] in ("2026-02-28", "2026-03-02")] == [300, 700]


def test_caffeine_and_alcohol_reports_include_imported():
    day = "2026-03-02"
    with Env() as e:
        e.db.responder = _agg
        _seed_log(e, ME, day, food_name="Coffee", caffeine=95, alcohol_drinks=1)
        e.post(body([row(day, caffeine_mg=40, alcohol_drinks=2),
                     row(day, CRON, "Cronometer", caffeine_mg=None, alcohol_drinks=None),
                     row("2026-03-01", alcohol_drinks=0, caffeine_mg=None),
                     row("2026-02-20", alcohol_drinks=9)], frm="2026-02-01", to="2026-03-31"))
        e.user = U(YOU)
        e.post(body([row(day, caffeine_mg=999, alcohol_drinks=99)]))
        e.user = U(ME)
        c = e.client.get("/api/food/caffeine", params={"log_date": day}).json()
        assert c["total_caffeine"] == 135.0, c
        assert c["imported"] == [{"source_bundle": MFP, "source_name": "MyFitnessPal", "caffeine_mg": 40.0}]
        a = e.client.get("/api/food/alcohol", params={"log_date": day}).json()
        assert a["total_alcohol_drinks"] == 3.0 and a["week_drinks"] == 3.0, a   # Feb 20 is outside the week
        assert a["imported"] == [{"source_bundle": MFP, "source_name": "MyFitnessPal", "alcohol_drinks": 2.0}]
        days = {d["date"]: d for d in a["week_by_day"]}
        assert days[day]["drinks"] == 3.0 and days[day]["tracked"] is True
        assert days["2026-03-01"]["tracked"] is True and days["2026-03-01"]["drinks"] == 0.0, "an app wrote 0: tracked, dry"
        assert days["2026-02-28"]["tracked"] is False


def test_delete_is_scoped_and_optionally_by_source():
    with Env() as e:
        e.post(body([row("2026-03-02"), row("2026-03-02", CRON, "Cronometer")]))
        e.user = U(YOU)
        e.post(body([row("2026-03-02", calories=222)]))
        e.user = U(ME)
        r = e.client.delete(URL, params={"source_bundle": CRON})
        assert r.status_code == 200 and r.json() == {"deleted": 1}, r.text
        assert e.stored(ME) == [("2026-03-02", MFP, 500)]
        assert e.client.delete(URL, params={"source_bundle": "bad bundle!"}).status_code == 422
        r = e.client.delete(URL)
        assert r.json() == {"deleted": 1} and e.stored(ME) == []
        assert e.stored(YOU) == [("2026-03-02", MFP, 222)], "another person's rows survive"
        assert e.client.delete(URL).json() == {"deleted": 0}


def test_source_name_rules_and_body_size():
    with Env() as e:
        _refused(e, body([row("2026-03-02", source_name="x" * 81)]))
        _refused(e, body([row("2026-03-02", source_name="Safe\u202eApp")]))      # bidi override (Cf)
        _refused(e, body([row("2026-03-02", source_name="Zero\u200bwidth")]))    # zero-width space (Cf)
        assert e.post(body([row("2026-03-02", source_name="x" * 80)])).status_code == 200
        big = e.client.post(URL, content=b"{" + b" " * (HK.MAX_BODY_BYTES + 1) + b"}",
                            headers={"content-type": "application/json"})
        assert big.status_code == 413, big.status_code


def test_cleared_sources_refuse_our_bundle_variants():
    with Env() as e:
        e.post(body([row("2026-03-02")]))
        for b in ("com.example.autome", "COM.EXAMPLE.AUTOME", "com.example.autome.widget", "com.example.autome.x.y"):
            _refused(e, body([], cleared_sources=[b]))
        _refused(e, body([], cleared_sources=[MFP, "com.example.autome"]))
        assert e.stored() == [("2026-03-02", MFP, 500)], "a refused clear deletes nothing"


def test_caffeine_only_imported_day_is_not_a_zero_kcal_day():
    with Env() as e:
        e.db.responder = _agg
        _seed_log(e, ME, "2026-03-01", caffeine=10)
        e.post(body([row("2026-03-02", calories=None, protein_g=None, carbs_g=None, fat_g=None,
                         fiber_g=None, sugar_g=None, sodium_mg=None, caffeine_mg=120, alcohol_drinks=None)]))
        w = e.client.get("/api/food/summary/week", params={"log_date": "2026-03-04"}).json()
        assert w["averages"]["calories"] == 400.0 and w["averages"]["protein"] == 20.0, w["averages"]
        assert w["days_logged"] == 1
        assert w["averages"]["caffeine"] == 65.0, w["averages"]    # (10 + 120) / 2
        assert "_cal" not in w["daily"]["2026-03-02"] and w["daily"]["2026-03-02"]["total_caffeine"] == 120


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
