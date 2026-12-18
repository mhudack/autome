"""The nutrition domain's half of the import kit (HUD-27 §6): the oracle,
the load scenarios and the suite checks.

The oracle holds the importer to the expectations scripts/gen_nutrition_fixtures.py
wrote into each case.json, which come from the spec's rules (§3, §4) and the
nutritionist's (NUT §2–§5), not from the importer: the exact set of food_log
rows, their meal, granularity and values (NULL is not 0), the skip counts,
the refusal copy, and, after a load into the fake database, `created_at`.
"""

from __future__ import annotations

import ast
import copy
import importlib
import importlib.util
import json
import re
import sys
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
IMPORTER = "backend.services.imports.nutrition"

# The closed skip set (§6).
REASONS = frozenset({"invalid_row", "out_of_range", "total_row", "superseded", "conflict_skipped", "empty"})
SOURCES = {"myfitnesspal", "cronometer", "macrofactor"}
MEALS = {"breakfast", "lunch", "dinner", "snacks"}
GRANULARITIES = {"entry", "meal", "day"}
TABLES = {"food_log", "nutrition_import_days", "nutrition_imports"}
NUMERIC = ("calories", "protein", "carbs", "fat", "fiber", "sugar", "sodium", "caffeine", "alcohol_drinks")
TEXT = ("log_date", "source", "granularity", "food_name")
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)

# Per-nutrient ceilings for one row. The spec asks for "per-nutrient
# ceilings" without numbers; these are this suite's, generous enough for a
# 20,000 kcal row.
CEILING = {"protein": 1000, "carbs": 2000, "fat": 1000, "fiber": 500, "sugar": 2000, "sodium": 100_000,
           "caffeine": 5000, "alcohol_drinks": 100}


def _nonneg(col):
    top = CEILING[col]

    def check(v):
        if v is None:
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            return f"not a number ({type(v).__name__})"
        return None if 0 <= f <= top else f"outside 0–{top:,}"
    return check


def _kcal(v):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return f"not a number ({type(v).__name__})"
    return None if -5000 <= f <= 20000 else "outside −5,000–20,000 kcal per row"


UNITS = {"food_log.calories": _kcal,
         **{f"food_log.{c}": _nonneg(c) for c in CEILING},
         "food_log.servings": lambda v: None if v is not None and float(v) == 1 else "servings must be 1",
         "food_log.meal": lambda v: None if v in MEALS else f"meal {v!r} is not a MealType",
         "food_log.granularity": lambda v: None if v in GRANULARITIES else f"granularity {v!r}",
         "food_log.source": lambda v: None if v in SOURCES else f"source {v!r}",
         "food_log.food_id": lambda v: None if v is None else "imported rows have food_id NULL (N-R2)",
         "food_log.food_name": lambda v: None if isinstance(v, str) and 0 < len(v) <= 200 else
         "food_name must be 1–200 characters (N-T1)",
         "food_log.source_meal": lambda v: None if v is None or (isinstance(v, str) and len(v) <= 200) else
         "source_meal over 200 characters"}


# ------------------------------------------------------- time, stubbed --

STATE = {"tz": "UTC"}


def wall_time_to_utc_stub(conn, user_id, day, t):
    """backend.utils.day.wall_time_to_utc without the database: the day's
    wall time in the case's zone, as the naive UTC instant the real one
    returns. Travel-day zones are that function's own tests' business."""
    d = day if isinstance(day, date) else date.fromisoformat(str(day)[:10])
    if isinstance(t, datetime):
        t = t.time()
    local = datetime.combine(d, t.replace(tzinfo=None), ZoneInfo(STATE["tz"]))
    return local.astimezone(timezone.utc).replace(tzinfo=None)


PATCHES = [("backend.utils.day", "wall_time_to_utc", wall_time_to_utc_stub)]


def wall_time(log_date, hhmm):
    """The importer's `wall_time` provider (log_date, "HH:MM") → naive UTC,
    over the stub above, in the zone of the case being run."""
    hh, mm = (int(x) for x in str(hhmm).split(":")[:2])
    return wall_time_to_utc_stub(None, None, log_date, time(hh, mm))


def providers() -> dict:
    return {"wall_time": wall_time}


def _utc_naive(v):
    if v is None:
        return None
    if isinstance(v, str):
        try:
            v = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).replace(tzinfo=None) if v.tzinfo else v
    return None


# --------------------------------------------------------------- oracle --

def _num(v):
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return v


def _day(v) -> str:
    return str(v)[:10] if v is not None else None


def row_problems(got: dict, exp: dict) -> list[str]:
    out = []
    for f in TEXT:
        g = _day(got.get(f)) if f == "log_date" else got.get(f)
        if g != exp[f]:
            out.append(f"{f} {g!r}, expected {exp[f]!r}")
    if _num(got.get("servings")) != 1:
        out.append(f"servings {got.get('servings')!r}, expected 1 (nutrients are row totals)")
    for f in NUMERIC:
        g, e = _num(got.get(f)), exp[f]
        tol = exp.get("calories_tol", 0.01) if f == "calories" else (0.001 if f == "alcohol_drinks" else 0.011)
        if e is None:
            if g is not None:
                out.append(f"{f} {g!r}, expected NULL (not recorded is not 0)")
        elif g is None:
            out.append(f"{f} NULL, expected {e!r}")
        elif not isinstance(g, float) or abs(g - e) > tol:
            out.append(f"{f} {g!r}, expected {e!r}")
    if exp["meal"] is not None and got.get("meal") != exp["meal"]:
        out.append(f"meal {got.get('meal')!r}, expected {exp['meal']!r}")
    sm = got.get("source_meal")
    if exp["source_meal_optional"]:
        if sm not in (None, exp["source_meal"]):
            out.append(f"source_meal {sm!r}, expected {exp['source_meal']!r} or NULL")
    elif sm != exp["source_meal"]:
        out.append(f"source_meal {sm!r}, expected {exp['source_meal']!r}")
    return out


def match_rows(got_rows: list, exp_rows: list, label="") -> list[str]:
    """Every expected row matched to exactly one stored row, and nothing
    left over. Rows are matched on (date, name), then on every value."""
    pool = list(got_rows)
    fails = []
    for e in exp_rows:
        cands = [g for g in pool if _day(g.get("log_date")) == e["log_date"] and g.get("food_name") == e["food_name"]]
        best = next((g for g in cands if not row_problems(g, e)), None)
        if best is not None:
            pool.remove(best)
            continue
        if cands:
            fails.append(f"{e['log_date']} {e['food_name'][:40]!r}: " + "; ".join(row_problems(cands[0], e)[:4]))
            pool.remove(cands[0])
        else:
            near = [g.get("food_name") for g in pool if _day(g.get("log_date")) == e["log_date"]][:3]
            fails.append(f"{e['log_date']} {e['food_name'][:40]!r}: no such row (that day has {near})")
    out = []
    if fails:
        out.append(f"{label}{len(fails)} of {len(exp_rows)} expected rows wrong or missing:")
        out += ["  " + f for f in fails[:10]]
    if pool:
        out.append(f"{label}{len(pool)} rows the spec doesn't produce, e.g. "
                   + ", ".join(f"{_day(g.get('log_date'))} {str(g.get('food_name'))[:30]!r}" for g in pool[:4]))
    return out


def _created_problems(got_rows, exp_rows, tz) -> list[str]:
    """created_at: the row's time, the meal-typical hour, or 12:00 for a day
    row; on the diary date; never the import instant."""
    zone = ZoneInfo(tz)
    pool = list(got_rows)
    out = []
    for e in exp_rows:
        cands = [g for g in pool if _day(g.get("log_date")) == e["log_date"] and g.get("food_name") == e["food_name"]]
        if not cands:
            continue
        ok = None
        last = None
        for g in cands:
            c = _utc_naive(g.get("created_at"))
            if c is None:
                last = f"created_at {g.get('created_at')!r}"
                continue
            if "created_at_utc" in e:
                want = datetime.fromisoformat(e["created_at_utc"])
                if abs((c - want).total_seconds()) <= 1:
                    ok = g
                    break
                last = f"created_at {c.isoformat()}Z, expected {want.isoformat()}Z"
            else:
                local = c.replace(tzinfo=timezone.utc).astimezone(zone)
                lo, hi = e["created_hours"]
                if local.date().isoformat() == e["log_date"] and lo <= local.hour <= hi:
                    ok = g
                    break
                last = (f"created_at {local.isoformat()} local, expected {e['log_date']} between "
                        f"{lo:02d}:00 and {hi:02d}:59 (meal-typical hour)")
        if ok is not None:
            pool.remove(ok)
        else:
            out.append(f"{e['log_date']} {e['food_name'][:30]!r}: {last}")
    for g in got_rows:
        c = _utc_naive(g.get("created_at"))
        if c is not None and abs((c - NOW.replace(tzinfo=None)).total_seconds()) < 60:
            out.insert(0, "created_at is the import instant (NUT §4: a year of coffee at 3:12 pm today)")
            break
    if out:
        return [f"{len(out)} rows with the wrong created_at:"] + ["  " + x for x in out[:8]]
    return []


def _error_problems(o, exc) -> list[str]:
    e = o["error"]
    out = []
    codes = e.get("codes") or e.get("code_any_of")
    code = getattr(exc, "code", None)
    if code not in codes:
        out.append(f"refusal code {code!r}, expected {' or '.join(codes)}")
    if str(exc) not in e["messages"]:
        out.append(f"message {str(exc)[:120]!r} is not the §4 copy {e['messages'][0][:80]!r}")
    elif code in codes and len(codes) > 1 and e["messages"].index(str(exc)) != codes.index(code):
        out.append(f"message is the copy for {codes[e['messages'].index(str(exc))]!r}, code is {code!r}")
    if e.get("class") and e["class"] not in [k.__name__ for k in type(exc).__mro__]:
        out.append(f"raised {type(exc).__name__}, expected {e['class']}")
    return out


def oracle(case, outcome, ctx) -> list[str]:
    from backend.services.imports.contract import ImportError as CImportError
    o = case.get("oracle") or {}
    if isinstance(outcome, BaseException):
        if "error" in o:
            return _error_problems(o, outcome)
        if isinstance(outcome, CImportError) and o.get("complete"):
            return [f"refused ({type(outcome).__name__}: {outcome}) a file the spec imports"]
        return []
    if "error" in o:
        return [f"parsed {outcome.summary.parsed} rows of a file the spec refuses ({o['error']['codes'][0]})"]
    result = outcome
    out = []
    other = sorted({r.table for r in result.records} - TABLES)
    if other:
        out.append(f"records for tables a nutrition import must not write (N-R2): {other}")
    food = [r for r in result.records if r.table == "food_log"]
    vals = [r.values for r in food]
    # Invariants of every imported row.
    keys = [v.get("source_key") for v in vals]
    if any(not isinstance(k, str) or not k for k in keys):
        out.append("a food_log record without a source_key")
    elif len(set(keys)) != len(keys):
        out.append(f"{len(keys) - len(set(keys))} duplicate source_keys (identical rows need an ordinal)")
    for v in vals:
        if str(v.get("user_id")) != str(ctx.user_id):
            out.append(f"food_log user_id {v.get('user_id')!r}")
            break
        if "user_email" in v:
            out.append("food_log record carries user_email; imported rows are keyed by user_id (N-R1)")
            break
    if not o.get("complete"):
        return out
    out += match_rows(vals, o["rows"])
    # Per-day totals, the figure a person sees.
    got_days = {}
    for v in vals:
        d = got_days.setdefault(_day(v.get("log_date")), 0.0)
        got_days[_day(v.get("log_date"))] = d + (_num(v.get("calories")) or 0.0)
    want_days = {d: t["calories"] for d, t in o["days"].items()}
    tol = max((r.get("calories_tol", 0.01) for r in o["rows"]), default=0.01) * 8
    bad = [f"{d}: {round(got_days.get(d, 0), 1)} kcal, expected {want_days[d]}" for d in sorted(want_days)
           if abs(got_days.get(d, 0) - want_days[d]) > tol]
    bad += [f"{d}: {round(got_days[d], 1)} kcal on a day the file has nothing for" for d in sorted(got_days)
            if d not in want_days]
    if bad:
        out.append(f"{len(bad)} day totals wrong: " + "; ".join(bad[:4]))
    # Skips.
    skipped = dict(result.summary.skipped or {})
    if "skipped_invalid" in o:
        n = skipped.pop("invalid_row", 0) + skipped.pop("out_of_range", 0)
        if n != o["skipped_invalid"]:
            out.append(f"{n} rows skipped as invalid_row/out_of_range, expected {o['skipped_invalid']}")
        if skipped:
            out.append(f"unexpected skips {skipped}")
    elif skipped != o.get("skipped", {}):
        out.append(f"skipped {skipped}, expected {o.get('skipped', {})}")
    if (result.summary.detected or {}).get("vendor") not in (None, case.get("vendor"), "mfp"):
        out.append(f"summary.detected vendor {result.summary.detected.get('vendor')!r}")
    # After a load: created_at, the day records, Cronometer's Completed.
    out += _after_load(case, result, ctx, o)
    return out


@contextmanager
def _patched(mod):
    from backend.testing.importkit.runner import patched
    with patched(PATCHES, mod):
        yield


def load_into(db, result, ctx):
    from backend.testing.importkit.fakedb import FakeConn
    mod = importlib.import_module(IMPORTER)
    with _patched(mod):
        return mod.load(FakeConn(db), result, ctx)


def _after_load(case, result, ctx, o) -> list[str]:
    from backend.testing.importkit.fakedb import FakeDB
    STATE["tz"] = ctx.tz or "UTC"
    db = FakeDB(responder=responder)
    try:
        load_into(db, result, ctx)
    except Exception as e:  # noqa: BLE001 — reported, the load checks say more
        return [f"load raised {type(e).__name__}: {str(e)[:160]} (created_at not checked)"]
    rows = [r for r in db.rows("food_log") if str(r.get("user_id")) == str(ctx.user_id)]
    out = match_rows(rows, o["rows"], label="stored: ")
    out += _created_problems(rows, o["rows"], ctx.tz or "UTC")
    for r in rows:
        if r.get("import_id") is None:
            out.append("a stored row has no import_id (AC3)")
            break
    days = [r for r in db.rows("nutrition_import_days") if str(r.get("user_id")) == str(ctx.user_id)]
    want = sorted({e["log_date"] for e in o["rows"]})
    have = sorted({_day(d.get("log_date")) for d in days})
    missing = [d for d in want if d not in have]
    if missing:
        out.append(f"{len(missing)} imported days without a nutrition_import_days record, e.g. {missing[:3]}")
    comp = o.get("completed")
    if comp:
        got = {_day(d.get("log_date")): d.get("completed") for d in days}
        wrong = [f"{d}: {got.get(d)!r}" for d, c in sorted(comp.items())
                 if str(got.get(d)).lower() not in (("true", "t") if c else ("false", "f"))]
        if wrong:
            out.append(f"Completed not carried to nutrition_import_days: {wrong[:4]}")
    imports = [r for r in db.rows("nutrition_imports") if str(r.get("user_id")) == str(ctx.user_id)]
    if len(imports) != 1:
        out.append(f"{len(imports)} nutrition_imports rows after one import")
    return out


def responder(sql, params, db):
    """SQL the fake can't interpret. None so far: the loader's statements
    are expected to be the simple ones the fake reads."""
    return None


# ---------------------------------------------------------- load scenarios --

def _fl(db, uid, source=None, committed=True):
    return [r for r in db.rows("food_log", committed=committed) if str(r.get("user_id")) == str(uid)
            and (source is None or r.get("source") == source)]


def _strip(rows, drop=("id",)):
    return sorted(json.dumps({k: str(v) for k, v in r.items() if k not in drop}, sort_keys=True) for r in rows)


def _fulldna_seed(uid, days_):
    return [{"user_id": uid, "user_email": "person@example.com", "source": "fulldna", "log_date": d,
             "meal": "lunch", "food_name": f"Logged here {i}", "food_id": None, "servings": 1.5,
             "calories": 300.0 + i, "protein": 20.0, "carbs": 30.0, "fat": 10.0, "fiber": 3.0, "sugar": 2.0,
             "sodium": 400.0, "caffeine": None, "alcohol_drinks": None, "import_id": None, "source_key": None,
             "source_meal": None, "granularity": None, "created_at": f"{d}T12:00:00"}
            for i, d in enumerate(days_)]


def _export_problems(db, uid, want) -> list:
    """Call the real export endpoint over this FakeDB."""
    from contextlib import contextmanager
    from backend.testing.importkit.fakedb import FakeAppConn
    import backend.routers.food as FOOD

    @contextmanager
    def ctx():
        yield FakeAppConn(db)

    class Who:
        user_id = uid
        email = "person@example.com"

    saved = FOOD.get_db_context
    FOOD.get_db_context = ctx
    try:
        got = FOOD.nutrition_for_export(since=None, deleted_since=None, limit=2000, user=Who())
    finally:
        FOOD.get_db_context = saved
    have = sorted(e["export_id"] for e in got["entries"])
    if have != want:
        extra = sorted(set(have) - set(want))
        return [f"the Apple Health export carries {len(extra)} imported rows (AC13), e.g. {extra[:3]}"
                if extra else f"the export is missing FullDNA rows: {sorted(set(want) - set(have))[:3]}"]
    return []


def _second(run, uid=None):
    case = run.case
    path = case["_dir"] / case["second"]
    from backend.testing.importkit.runner import _ctx
    ctx = _ctx(run.suite.spec, case, uid)
    return run.suite.parse(path, ctx), ctx


def _expected(case):
    return case["oracle"]["rows"]


def _on(rows, days_):
    return [r for r in rows if _day(r.get("log_date")) in set(days_)]


def _off(rows, days_):
    return [r for r in rows if _day(r.get("log_date")) not in set(days_)]


def scenario(case, run) -> list[str]:
    from backend.services.imports.contract import ImportError as CImportError, WouldOverwrite
    name = case["load"]["scenario"]
    L = case["load"]
    uid = run.ctx.user_id
    first = _expected(case)
    STATE["tz"] = run.ctx.tz or "UTC"
    out = []

    def load(db, result, ctx=None):
        return run.load(db, result, ctx or run.ctx)

    if name == "same_file_twice":
        db = run.new_db()
        load(db, run.result)
        before, n_imp = _strip(_fl(db, uid)), len(db.rows("nutrition_imports"))
        again, exc = run.parse()
        if exc:
            return [f"second parse raised {exc!r}"]
        try:
            load(db, again)
        except WouldOverwrite:
            pass
        if _strip(_fl(db, uid)) != before:
            out.append("the same file twice changed food_log (AC9: byte-identical, 'Already imported.')")
        if len(db.rows("nutrition_imports")) != n_imp:
            out.append(f"the same file twice made {len(db.rows('nutrition_imports')) - n_imp} more "
                       "nutrition_imports rows (T6: 'Already imported.' starts no job)")
        out += match_rows(_fl(db, uid), first)
    elif name in ("overlapping_ranges", "replace_window"):
        db = run.new_db()
        load(db, run.result)
        second, ctx2 = _second(run)
        load(db, second, ctx2)
        rows = _fl(db, uid, "cronometer")
        new = L["second_rows"]
        new_days = sorted({r["log_date"] for r in new})
        lo, hi = (L.get("window2") or [new_days[0], new_days[-1]])
        window = [d for d in sorted({r["log_date"] for r in first} | set(new_days)) if lo <= d <= hi]
        window += [d for d in L.get("emptied", []) if d not in window]
        kept = L.get("kept", [])
        outside = sorted({r["log_date"] for r in first if not (lo <= r["log_date"] <= hi)})
        out += match_rows(_on(rows, [d for d in window if d not in kept] + [d for d in new_days]), new,
                          label="window: ")
        out += match_rows(_off(rows, window + new_days), [r for r in first if r["log_date"] in outside],
                          label="outside the window: ")
        for d in L.get("emptied", []):
            if _on(rows, [d]):
                out.append(f"{d} was emptied in the app but still has {len(_on(rows, [d]))} rows here")
        if len(db.rows("nutrition_imports")) != 2:
            out.append(f"{len(db.rows('nutrition_imports'))} nutrition_imports rows after two different files")
    elif name == "export_excludes_imported":
        db = run.new_db()
        db.seed("food_log", _fulldna_seed(uid, L["conflict_days"] + ["2025-02-27"]))
        db.seed("food_log_deletions", [])
        load(db, run.result)
        want = sorted(f"food-{r['id']}" for r in _fl(db, uid, "fulldna"))
        if not _fl(db, uid, "cronometer"):
            out.append("nothing was imported, so the export check proves nothing")
        out += _export_problems(db, uid, want)
    elif name in ("conflict_skipped", "conflict_add_alongside", "fulldna_untouched"):
        db = run.new_db()
        cdays = L["conflict_days"]
        seed_days = cdays + (["2025-02-28", "2025-03-10"] if name == "fulldna_untouched" else [])
        db.seed("food_log", _fulldna_seed(uid, seed_days))
        mine = _strip(_fl(db, uid, "fulldna"))
        summary = load(db, run.result)
        rows = _fl(db, uid, "cronometer")
        if name == "conflict_skipped":
            n = sum(1 for r in first if r["log_date"] in cdays)
            out += match_rows(rows, [r for r in first if r["log_date"] not in cdays])
            got = (getattr(summary, "skipped", None) or {}).get("conflict_skipped")
            if got != n:
                out.append(f"conflict_skipped {got!r}, expected {n} (the file's rows on {cdays})")
        else:
            out += match_rows(rows, first)
        if name == "fulldna_untouched":
            again, exc = run.parse()
            if not exc:
                try:
                    load(db, again)
                except CImportError:
                    pass
        if _strip(_fl(db, uid, "fulldna")) != mine:
            out.append("a FullDNA-logged row changed (§3: an import never deletes or changes a fulldna row)")
    elif name == "two_vendors":
        db = run.new_db()
        load(db, run.result)
        crono = _strip(_fl(db, uid, "cronometer"))
        second, ctx2 = _second(run)
        summary = load(db, second, ctx2)
        cdays = L["conflict_days"]
        if _strip(_fl(db, uid, "cronometer")) != crono:
            out.append("the MyFitnessPal import changed Cronometer's rows")
        mfp = _fl(db, uid, "myfitnesspal")
        out += match_rows(mfp, [r for r in L["second_rows"] if r["log_date"] not in cdays], label="myfitnesspal: ")
        n = sum(1 for r in L["second_rows"] if r["log_date"] in cdays)
        got = (getattr(summary, "skipped", None) or {}).get("conflict_skipped")
        if got != n:
            out.append(f"conflict_skipped {got!r}, expected {n} (MFP rows on days Cronometer owns)")
    elif name == "delete_import":
        db = run.new_db()
        db.seed("food_log", _fulldna_seed(uid, ["2025-03-02"]))
        load(db, run.result)
        mine = _strip(_fl(db, uid, "fulldna"))
        others = _strip([r for r in db.rows("food_log") if str(r.get("user_id")) != str(uid)])
        imports = [r for r in db.rows("nutrition_imports") if str(r.get("user_id")) == str(uid)]
        mod = run.suite.mod
        if len(imports) != 1:
            return [f"{len(imports)} nutrition_imports rows after one import"]
        if not hasattr(mod, "delete_import"):
            return ["the importer has no delete_import(conn, user_id, import_id) for 'Delete this import' "
                    "(name assumed by this suite; spec §3 Undo)"]
        from backend.testing.importkit.fakedb import FakeAppConn
        with _patched(mod), FakeAppConn(db) as conn:
            mod.delete_import(conn, uid, imports[0]["id"])
        if _fl(db, uid, "cronometer"):
            out.append(f"{len(_fl(db, uid, 'cronometer'))} imported rows left after deleting the import")
        if [r for r in db.rows("nutrition_import_days") if str(r.get("user_id")) == str(uid)]:
            out.append("nutrition_import_days left after deleting the import")
        if _strip(_fl(db, uid, "fulldna")) != mine:
            out.append("deleting the import changed a FullDNA row")
        if _strip([r for r in db.rows("food_log") if str(r.get("user_id")) != str(uid)]) != others:
            out.append("deleting the import changed someone else's rows")
        if db.rows("food_log_deletions"):
            out.append("deleting imported rows wrote food_log_deletions tombstones (§3: never exported)")
    elif name == "two_users":
        db = run.new_db()
        load(db, run.result)
        mine = _strip(_fl(db, uid))
        res2, exc = run.parse(4343)
        if exc:
            return [f"parse for the second person raised {exc!r}"]
        try:
            load(db, res2, run.ctx_for(4343))
        except WouldOverwrite:
            out.append("the second person's import was refused as a duplicate of the first's (T6: per person)")
        if _strip(_fl(db, uid)) != mine:
            out.append("the second person's import changed the first person's rows")
        out += match_rows(_fl(db, 4343), first, label="second person: ")
    elif name == "kill_mid_import":
        db = run.new_db()
        load(db, run.result)
        before = {t: _strip(rows) for t, rows in db.snapshot().items()}
        second, ctx2 = _second(run)
        db.fail_at_write = db._write_n + 2
        try:
            load(db, second, ctx2)
            out.append("a database error mid-way through the re-import was swallowed")
        except Exception:  # noqa: BLE001 — expected
            pass
        db.fail_at_write = None
        after = {t: _strip(rows) for t, rows in db.snapshot().items()}
        changed = [t for t in sorted(set(before) | set(after)) if before.get(t) != after.get(t)]
        if changed:
            out.append(f"the failed re-import left changes in {changed} (AC23)")
    elif name == "servings_then_daily":
        db = run.new_db()
        load(db, run.result)
        second, ctx2 = _second(run)
        summary = load(db, second, ctx2)
        entry_days = L["entry_days"]
        rows = _fl(db, uid, "cronometer")
        out += match_rows(_on(rows, entry_days), [r for r in first if r["log_date"] in entry_days],
                          label="days with entries: ")
        out += match_rows(_off(rows, [r["log_date"] for r in first]),
                          [r for r in L["second_rows"] if r["log_date"] not in entry_days], label="daily-only days: ")
        n = sum(1 for r in L["second_rows"] if r["log_date"] in entry_days)
        got = (getattr(summary, "skipped", None) or {}).get("superseded")
        if got != n:
            out.append(f"superseded {got!r}, expected {n} (daily rows on days that have entries)")
    elif name == "edited_here_restored":
        db = run.new_db()
        load(db, run.result)
        t = db.committed["food_log"]
        target = next(r for r in t.rows if str(r.get("user_id")) == str(uid) and r.get("source") == "cronometer")
        app_value, target["calories"] = target["calories"], 9999.0
        db.working = copy.deepcopy(db.committed)
        second, ctx2 = _second(run)
        load(db, second, ctx2)
        rows = _fl(db, uid, "cronometer")
        if any(_num(r.get("calories")) == 9999.0 for r in rows):
            out.append("re-importing the day kept the edit made here (§3: the app's version is restored)")
        hit = [r for r in rows if _day(r.get("log_date")) == _day(target.get("log_date"))
               and r.get("food_name") == target.get("food_name")]
        if not hit or all(_num(r.get("calories")) != _num(app_value) for r in hit):
            out.append(f"{target.get('food_name')!r} not restored to the app's {app_value} kcal")
    else:
        out.append(f"unknown scenario {name}")
    return out


# ------------------------------------------------------------ suite checks --

def check_generator() -> list[str]:
    """scripts/gen_nutrition_fixtures.py regenerates every case byte for byte."""
    from backend.testing.importkit.synth import tree_digest
    spec = importlib.util.spec_from_file_location("gen_nutrition_fixtures", ROOT / "scripts" / "gen_nutrition_fixtures.py")
    gen = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gen          # dataclasses look the module up by name
    try:
        spec.loader.exec_module(gen)
    finally:
        sys.modules.pop(spec.name, None)
    out = []
    with tempfile.TemporaryDirectory(prefix="gen_nutrition_") as tmp:
        gen.generate(Path(tmp))
        fresh = tree_digest(Path(tmp))
    committed = {k: v for k, v in tree_digest(HERE).items() if "/" in k}
    for k in sorted(set(fresh) | set(committed)):
        if fresh.get(k) != committed.get(k):
            state = "missing from the repo" if k not in committed else (
                "not produced by the generator" if k not in fresh else "differs")
            out.append(f"{k}: {state}")
    if out:
        out.insert(0, "committed fixtures differ from a fresh run of scripts/gen_nutrition_fixtures.py:")
    return out[:10]


def check_unverified() -> list[str]:
    """Every case is marked unverified and names where its columns came from
    (§6). A flip to true needs a real export checked locally, never committed."""
    out = []
    for p in sorted(HERE.glob("*/case.json")):
        c = json.loads(p.read_text())
        if c.get("verified_against_real_export") is not False:
            out.append(f"{p.parent.name}: verified_against_real_export is {c.get('verified_against_real_export')!r}")
        if not (c.get("provenance") or {}).get("columns_from"):
            out.append(f"{p.parent.name}: provenance names no parser for its columns")
    return out


def check_reasons() -> list[str]:
    mod = importlib.import_module(IMPORTER)
    got = getattr(mod, "SKIP_REASONS", None)
    if got is None:
        return ["importer exposes no SKIP_REASONS (the closed set this suite was written against)"]
    if set(got) != REASONS:
        return [f"SKIP_REASONS differs from §6: +{sorted(set(got) - REASONS)} -{sorted(REASONS - set(got))}"]
    return []


def check_registry() -> list[str]:
    """N-R1: every table the import writes is per-person and registered."""
    tree = ast.parse((ROOT / "mcp_server" / "dna_server.py").read_text())
    owned = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "_SQL_OWNED_TABLES":
            owned = set(ast.literal_eval(node.value))
    return [f"{t} not in _SQL_OWNED_TABLES (N-R1)" for t in sorted(TABLES) if t not in owned]


BANNED = re.compile(r"(?i)went over|deficit|streak|missed")


def check_copy() -> list[str]:
    """AC21: no goal comparison, streak or low-intake language in import copy."""
    pkg = ROOT / "backend" / "services" / "imports" / "nutrition"
    if not pkg.exists():
        return [f"{pkg.relative_to(ROOT)} does not exist yet"]
    out = []
    for p in sorted(pkg.rglob("*.py")):
        if p.name.startswith("test_"):
            continue
        for i, line in enumerate(p.read_text().splitlines(), 1):
            for m in re.finditer(r"([\"'])(?:(?!\1).)*\1", line):
                if BANNED.search(m.group(0)):
                    out.append(f"{p.relative_to(ROOT)}:{i}: {BANNED.search(m.group(0)).group(0)!r} in a string")
    return out[:6]


def check_defusedxml() -> list[str]:
    """N-X3: openpyxl is installed with defusedxml, and uses it."""
    try:
        import openpyxl
        import defusedxml  # noqa: F401
    except ImportError as e:
        return [f"xlsx is in v1 (MacroFactor) but {e.name} is not installed"]
    if not getattr(openpyxl.xml, "DEFUSEDXML", False):
        return ["openpyxl is not using defusedxml (openpyxl.xml.DEFUSEDXML is False)"]
    return []


def check_export() -> list[str]:
    """§3 / AC13: /food/export/nutrition returns `fulldna` rows only, since
    the apps write to HealthKit themselves. Run against the fake database
    with one row of each source; works today and must keep working."""
    from types import SimpleNamespace
    from backend.testing.importkit.fakedb import FakeAppConn, FakeDB
    import backend.routers.food as food
    import backend.utils.day as day
    db = FakeDB()
    uid = 4242
    rows = _fulldna_seed(uid, ["2025-03-02"])
    for i, src in enumerate(sorted(SOURCES)):
        rows.append(dict(rows[0], food_name=f"Imported {src}", source=src, import_id=1 + i, source_key=f"k{i}",
                         granularity="entry", servings=1, meal="snacks"))
    db.seed("food_log", rows)
    saved = (food.get_db_context, day.wall_time_to_utc)
    try:
        food.get_db_context = lambda: FakeAppConn(db)
        day.wall_time_to_utc = wall_time_to_utc_stub
        resp = food.nutrition_for_export(since=None, deleted_since=None, limit=500,
                                         user=SimpleNamespace(user_id=uid, email="person@example.com"))
    finally:
        food.get_db_context, day.wall_time_to_utc = saved
    names = sorted(e["name"] for e in resp["entries"])
    if names != ["Logged here 0"]:
        return [f"/food/export/nutrition returned {names}; only the FullDNA-logged row may go to Apple Health"]
    return []


SUITE_CHECKS = [("generator", check_generator), ("unverified", check_unverified),
                ("reason_codes", check_reasons), ("registry", check_registry), ("copy_scan", check_copy),
                ("defusedxml", check_defusedxml), ("export_fulldna", check_export)]
