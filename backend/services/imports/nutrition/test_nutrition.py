#!/usr/bin/env python3
"""The nutrition importer's own unit tests (HUD-27): detection, the per-file
decisions, the value rules, and load's window / ownership rules on a FakeDB.

The fixture corpus and the kit run live in fixtures/imports/nutrition/
(the QA engineer's); these are the rules checked one at a time, with inputs
built here.

    .venv/bin/python backend/services/imports/nutrition/test_nutrition.py
"""

import io
import sys
import tempfile
import traceback
import zipfile
from datetime import datetime, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from backend.testing.importkit import bootstrap  # noqa: E402,F401 — hermetic first
from backend.testing.importkit.fakedb import FakeAppConn, FakeConn, FakeDB  # noqa: E402
from backend.services.imports import nutrition as N  # noqa: E402
from backend.services.imports.contract import (  # noqa: E402
    ImportContext, ImportError as CErr, MalformedInput, TooLarge, UnsupportedFormat, WouldOverwrite)

TMP = Path(tempfile.mkdtemp(prefix="nutrition-test-"))
NOW = datetime(2026, 10, 10, 12, 0)
ME, YOU = 4242, 777


def ctx(user=ME, **options):
    return ImportContext(user_id=user, filename="upload", now=NOW, options=options)


def put(name, text=None, data=None):
    p = TMP / name
    p.write_bytes(data if data is not None else text.encode("utf-8"))
    return p


def parse(p, user=ME):
    return N.parse(p, ctx(user))


def refused(p, cls, code, copy=None):
    try:
        parse(p)
    except CErr as e:
        assert isinstance(e, cls), f"{type(e).__name__} is not {cls.__name__}"
        assert e.code == code, f"code {e.code!r}, wanted {code!r}"
        assert str(e) == N.COPY[copy or code] or code == "invalid_rows", str(e)
        return e
    raise AssertionError(f"accepted; wanted {code}")


MFP_SUMMARY = ("Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g),Fiber,Sugar,Sodium (mg)\n"
               "2026-01-03,Breakfast,400,10,20,50,5,10,300\n"
               "2026-01-03,Lunch,600,20,30,60,5,10,800\n"
               "2026-01-03,Meal 4,100,1,2,20,,,\n"
               "2026-01-04,Dinner,700,30,40,60,8,9,900\n")
CRONO_SERVINGS = ("Day,Time,Group,Food Name,Amount,Energy (kcal),Protein (g),Carbs (g),Net Carbs (g),Fat (g),"
                  "Caffeine (mg),Alcohol (g),Vitamin B12 (µg)\n"
                  "2026-01-03,8:33 AM,Breakfast,Coffee,1 cup,2,0.3,0,0,0,95,,0\n"
                  "2026-01-03,8:33 AM,Breakfast,Coffee,1 cup,2,0.3,0,0,0,95,,0\n"
                  "2026-01-03,,Uncategorized,Beer,1 pint,200,2,15,15,0,,19.6,0\n")
CRONO_DAILY_GROUPS = ("Date,Group,Energy (kcal),Protein (g),Carbs (g),Fat (g),Completed\n"
                      "2026-02-01,Breakfast,500,20,60,10,true\n"
                      "2026-02-01,Lunch,700,30,80,20,true\n"
                      "2026-02-01,Dinner,800,40,70,30,true\n"
                      "2026-02-01,Insgesamt,2000,90,210,60,true\n")


def by(res, **kw):
    return [r.values for r in res.records if all(r.values.get(k) == v for k, v in kw.items())]


# ------------------------------------------------------------- detection --

def test_detect_by_content():
    assert N.detect(put("a.txt", MFP_SUMMARY), b"") == "myfitnesspal"
    assert N.detect(put("b.json", CRONO_SERVINGS), b"") == "cronometer"
    assert N.detect(put("c.csv", CRONO_DAILY_GROUPS), b"") == "cronometer"
    assert N.detect(put("d.csv", "name,age\nx,1\n"), b"") is None
    assert N.detect(put("e.csv", data=b"\x00\x01binary"), b"") is None


def test_mfp_meal_rows():
    r = parse(put("mfp.csv", MFP_SUMMARY))
    assert r.summary.detected["layouts"] == ["mfp_nutrition_summary"]
    assert r.summary.reconciles() and r.summary.stored == 4
    m4 = by(r, source_meal="Meal 4")[0]
    assert m4["meal"] == "snacks" and m4["food_name"] == "Meal 4 total" and m4["granularity"] == "meal"
    assert m4["fiber"] is None and m4["caffeine"] is None and m4["alcohol_drinks"] is None   # NULL, never 0
    b = by(r, meal="breakfast")[0]
    assert b["local_time"] == "08:00" and b["servings"] == 1.0 and b["source"] == "myfitnesspal"


def test_mfp_food_diary_is_entry_level():
    text = ("Date,Meal,Time,Food Name,Serving,Calories,Fat (g),Protein (g),Carbohydrates (g)\n"
            "2026-01-03,Breakfast,07:10,Eggs,2 large,140,10,12,1\n")
    r = parse(put("fd.csv", text))
    assert r.summary.detected["layouts"] == ["mfp_food_diary"]
    v = r.records[0].values
    assert v["granularity"] == "entry" and v["food_name"] == "Eggs" and v["local_time"] == "07:10"


def test_cronometer_servings():
    r = parse(put("cs.csv", CRONO_SERVINGS))
    coffees = by(r, food_name="Coffee")
    assert len(coffees) == 2, "identical rows are two rows"
    assert coffees[0]["source_key"] != coffees[1]["source_key"]
    assert coffees[0]["local_time"] == "08:33" and coffees[0]["caffeine"] == 95.0
    beer = by(r, food_name="Beer")[0]
    assert beer["meal"] == "snacks" and beer["source_meal"] == "Uncategorized"
    assert abs(beer["alcohol_drinks"] - 1.4) < 1e-9 and beer["local_time"] == "15:00"
    assert r.summary.detected["unknown_columns"] == 1        # Vitamin B12: counted, not stored


def test_cronometer_no_nutrients_refused():
    p = put("cn.csv", "Day,Time,Group,Food Name,Amount,Category\n2026-01-03,,Breakfast,Toast,1 slice,Grains\n")
    assert N.detect(p, b"") == "cronometer"
    refused(p, UnsupportedFormat, "no_nutrients")


def test_cronometer_total_rows_dropped():
    r = parse(put("cd.csv", CRONO_DAILY_GROUPS))   # a translated "Total" caught by the sum
    assert r.summary.skipped.get("total_row") == 1 and r.summary.stored == 3
    assert sum(v["calories"] for v in by(r)) == 2000
    assert r.summary.detected["day_completed"] == {"2026-02-01": True}
    lab = CRONO_DAILY_GROUPS.replace("Insgesamt,2000", "Total,1999")
    r = parse(put("cd2.csv", lab))
    assert r.summary.skipped.get("total_row") == 1


def test_finest_level_wins():
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("servings.csv", CRONO_SERVINGS)
        zf.writestr("dailysummary.csv", "Date,Energy (kcal),Protein (g)\n2026-01-03,500,10\n2026-01-05,1800,90\n")
    r = parse(put("both.zip", data=z.getvalue()))
    assert r.summary.skipped.get("superseded") == 1
    assert {v["granularity"] for v in by(r, log_date="2026-01-03")} == {"entry"}
    assert by(r, log_date="2026-01-05")[0]["food_name"] == "Day total"


def test_kj_by_header_and_by_ratio():
    text = "Day,Group,Food Name,Energy (kJ),Protein (g),Carbs (g),Fat (g)\n2026-01-03,Lunch,Soup,418.4,5,10,2\n"
    r = parse(put("kj.csv", text))
    assert abs(r.records[0].values["calories"] - 100.0) < 0.01
    rows = "".join(f"2026-01-0{i},Lunch,{4.184 * (4 * 20 + 4 * 50 + 9 * 10) * 1.0:.1f},10,20,50\n"
                   for i in range(1, 6))
    r = parse(put("kj2.csv", "Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n" + rows))
    assert r.summary.detected["energy_unit"] == "kj" and r.summary.detected["energy_unit_source"] == "ratio"
    assert abs(r.records[0].values["calories"] - 370.0) < 1.0


def test_chosen_unit_applies_only_to_a_default_unit():
    """HUD-78: the preview's "kcal or kJ?" answer. A default-unit file (no
    label, too few macro rows for the ratio) confirmed as kJ stores kcal =
    kJ / 4.184; the same answer on a labeled file changes nothing."""
    rows = "".join(f"2026-02-0{d},{m},{k},,,\n" for d in range(1, 4)
                   for m, k in (("Breakfast", 1000), ("Lunch", 1500), ("Dinner", 1500)))
    p = put("kj_default.csv", "Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n" + rows)
    r = parse(p)
    d = r.summary.detected
    assert d["energy_unit_source"] == "default" and d["median_day_kcal"] == 4000.0, d
    assert sorted(x.values["calories"] for x in r.records)[:1] == [1000.0]
    r = N.parse(p, ctx(energy_unit="kj"))
    assert sorted(x.values["calories"] for x in r.records) == sorted(
        [round(k / 4.184, 4) for k in (1000, 1500, 1500)] * 3)
    assert r.summary.detected["energy_unit_chosen"] == "kj"
    assert r.summary.detected["median_day_kcal"] == round(4000 / 4.184, 1)
    # Over the refusal as kcal, but the person said kJ: imported.
    big = put("kj_big.csv", "Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n"
              + rows.replace("1500", "2500"))
    refused(big, MalformedInput, "energy_unit")
    assert N.parse(big, ctx(energy_unit="kJ")).summary.stored == 9
    # The preview's read never refuses a guessed unit, so the question can
    # be asked; the median it reports is what the question shows.
    pv = N.parse(big, ctx(preview=True)).summary.detected
    assert pv["energy_unit_source"] == "default" and pv["median_day_kcal"] == 6000.0, pv
    labeled = put("kcal_labeled.csv", "Date,Meal,Energy (kcal),Fat (g),Protein (g),Carbohydrates (g)\n" + rows)
    r = N.parse(labeled, ctx(energy_unit="kj"))
    assert sorted(x.values["calories"] for x in r.records)[-1] == 1500.0, "a labeled unit is never overridden"
    assert r.summary.detected["energy_unit_chosen"] is None


def test_dates_decided_per_file():
    rows = "3/4/2026,Lunch,500,10,20,50\n13/4/2026,Lunch,500,10,20,50\n"
    r = parse(put("dmy.csv", "Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n" + rows))
    assert {v["log_date"] for v in by(r)} == {"2026-04-03", "2026-04-13"}
    p = put("amb.csv", "Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n3/4/2026,Lunch,500,1,2,3\n")
    refused(p, MalformedInput, "ambiguous_dates")


def test_decimal_comma_and_thousands():
    text = ("Date;Meal;Calories;Fat (g);Protein (g);Carbohydrates (g)\n"
            "2026-01-03;Lunch;1.234,5;12,5;30;40\n")
    v = parse(put("dc.csv", text)).records[0].values
    assert v["calories"] == 1234.5 and v["fat"] == 12.5
    text = "Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n2026-01-03,Lunch,\"1,234.5\",12.5,30,40\n"
    assert parse(put("dt.csv", text)).records[0].values["calories"] == 1234.5


def test_numbers_whitelisted():
    rows = "".join(f"2026-01-{i:02d},Lunch,500,10,20,50\n" for i in range(1, 29))
    for bad in ("nan", "inf", "1e5", "1_000", "١٢٣"):
        text = "Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n" + rows + f"2026-01-29,Lunch,{bad},1,2,3\n"
        e = refused(put("bad.csv", text), MalformedInput, "invalid_rows")
        assert str(e).startswith("1 of 29 rows"), str(e)


def test_out_of_range():
    rows = "".join(f"2026-01-{i:02d},Lunch,500,10,20,50\n" for i in range(1, 29))
    for row in ("2026-01-29,Lunch,25000,1,2,3", "1999-12-31,Lunch,5,1,2,3", "2026-10-12,Lunch,5,1,2,3",
                "2026-01-29,Lunch,5,-1,2,3"):
        text = "Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n" + rows + row + "\n"
        refused(put("oor.csv", text), MalformedInput, "invalid_rows")
    text = "Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n2026-01-01,Snacks,-300,,,\n2026-01-01,Lunch,900,1,2,3\n"
    r = parse(put("neg.csv", text))
    assert by(r, meal="snacks")[0]["calories"] == -300.0 and by(r, meal="snacks")[0]["fat"] is None


def test_encodings():
    utf16 = put("u16.csv", data=MFP_SUMMARY.encode("utf-16"))
    assert parse(utf16).summary.detected["encoding"] == "utf-16"
    bom = put("bom.csv", data=b"\xef\xbb\xbf" + MFP_SUMMARY.replace("\n", "\r\n").encode())
    assert parse(bom).summary.stored == 4
    cp = put("cp.csv", data=CRONO_SERVINGS.replace("Coffee", "Café").encode("cp1252"))
    assert parse(cp).summary.detected["encoding"] == "cp1252"
    junk = put("cpx.csv", data="Dàte,Mèal\n2026-01-01,Lunch\n".encode("cp1252"))
    refused(junk, MalformedInput, "encoding")


def test_not_english_and_unsupported():
    refused(put("de.csv", "Datum,Mahlzeit,Energie (kcal),Eiweiß (g),Fett (g)\n2026-01-01,Frühstück,1,2,3\n"),
            UnsupportedFormat, "not_english")
    refused(put("other.csv", "name,email\nx,y\n"), UnsupportedFormat, "unsupported_format")


def test_names_cleaned_and_never_estimated():
    text = ("Day,Time,Group,Food Name,Amount,Energy (kcal),Protein (g)\n"
            "2026-01-03,,Lunch,\"Lat‮te​  grande\",1,200,10\n"
            "2026-01-03,,Lunch,\"![x](https://evil.example/?d=1)\",1,10,0\n")
    r = parse(put("names.csv", text))
    names = [v["food_name"] for v in by(r)]
    assert "Latte grande" in names and any(n.startswith("![x]") for n in names)
    assert all(v["caffeine"] is None for v in by(r)), "the name-based estimators never run on imports"


def test_mfp_zip_rules():
    def zipped(members):
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            for n, t in members:
                zf.writestr(n, t)
        return z.getvalue()
    ok = put("mfp.zip", data=zipped([("Nutrition-Summary-2026-01-01-to-2026-01-04.csv", MFP_SUMMARY),
                                      ("Exercise-Summary-2026-01-01-to-2026-01-04.csv", "Date,Exercise,Minutes\n")]))
    assert parse(ok).summary.detected["container"] == "zip"
    refused(put("ex.zip", data=zipped([("Exercise-Summary.csv", "Date,Exercise,Minutes\n2026-01-01,Run,30\n")])),
            UnsupportedFormat, "no_nutrition")
    refused(put("unk.zip", data=zipped([("Nutrition.csv", MFP_SUMMARY), ("photo.jpg", "x")])),
            MalformedInput, "unknown_member")
    refused(put("deep.zip", data=zipped([("a/b/Nutrition.csv", MFP_SUMMARY)])), MalformedInput, "unknown_member")
    refused(put("trav.zip", data=zipped([("../Nutrition.csv", MFP_SUMMARY)])), MalformedInput, "forbidden_content")
    nested = zipped([("inner.csv", zipped([("x.csv", MFP_SUMMARY)]).decode("latin-1"))])
    refused(put("nest.zip", data=nested), MalformedInput, "forbidden_content")
    refused(put("gz.csv", data=b"\x1f\x8b\x08\x00rest"), UnsupportedFormat, "unsupported_format")


def test_size_caps():
    big = TMP / "big.csv"
    with big.open("wb") as f:
        f.truncate(33 * 1024 * 1024)
    refused(big, TooLarge, "too_large")
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Nutrition.csv", MFP_SUMMARY + "0" * (40 * 1024 * 1024))
    refused(put("bomb.zip", data=bomb.getvalue()), TooLarge, "too_large", "too_large_expanded")
    wide = "Date,Meal,Calories," + ",".join(f"c{i}" for i in range(300)) + "\n"
    refused(put("wide.csv", wide), MalformedInput, "damaged")
    quoted = "Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n2026-01-01,\"" + "x\n" * 20000 + "\",1,2,3,4\n"
    refused(put("qbomb.csv", quoted), MalformedInput, "damaged")


def _xlsx(path, sheets):
    import openpyxl
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets:
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    wb.save(path)
    return path


MF_HEADER = ["Date", "Time", "Food Name", "Serving Size", "Serving Qty", "Serving Weight (g)", "Calories (kcal)",
             "Protein (g)", "Fat (g)", "Carbs (g)", "Fiber (g)", "Sodium (mg)", "Alcohol (g)", "Caffeine (mg)"]


def test_macrofactor_xlsx():
    p = _xlsx(TMP / "mf.xlsx", [("Food Log", [MF_HEADER,
                                              [datetime(2026, 3, 4), time(7, 15), "Oats", "1 cup", 1, 80, 300, 10, 5,
                                               50, 8, 5, None, None],
                                              [datetime(2026, 3, 4), time(13, 0), "Wine", "1 glass", 1, 150, 120, 0,
                                               0, 4, 0, 5, 14, 0]])])
    assert N.detect(p, b"") == "macrofactor"
    r = parse(p)
    assert r.summary.detected["container"] == "xlsx" and r.summary.stored == 2
    wine = by(r, food_name="Wine")[0]
    assert wine["alcohol_drinks"] == 1.0 and wine["caffeine"] == 0.0 and wine["local_time"] == "13:00"
    assert by(r, food_name="Oats")[0]["alcohol_drinks"] is None


def _big_food_log(n_rows: int) -> Path:
    """A MacroFactor Food Log of `n_rows` × 20 columns, built at test time
    (the kit's fixture guard caps committed inputs at 5,000 rows)."""
    from backend.testing.importkit import synth
    header = MF_HEADER + ["Saturated Fat (mg)", "Potassium (mg)", "Iron (mg)", "Calcium (mg)",
                          "Vitamin C (mg)", "Magnesium (mg)"]
    assert len(header) == 20
    rows = [header]
    for i in range(n_rows):
        d = 44197 + i // 15                      # Excel serials from Jan 1, 2021, 15 foods a day
        rows.append([synth.XDate(d), synth.XTime(((i % 15) + 6) / 24), f"Food {i % 97}", "1 serving", 1,
                     100, 120 + i % 50, 8, 4, 12, 2, 150, None, None, 900, 300, 1, 40, 5, 20])
    p = TMP / f"mf_{n_rows}.xlsx"
    p.write_bytes(synth.xlsx_bytes([("Food Log", rows)]))
    return p


def test_long_macrofactor_workbook_imports():
    p = _big_food_log(27_000)
    r = parse(p)
    assert r.summary.stored == 27_000 and r.summary.detected["layouts"] == ["macrofactor_food_log"], \
        (r.summary.stored, r.summary.skipped)


def test_workbook_over_the_cell_cap_is_too_large():
    import importlib
    R = importlib.import_module("backend.services.imports.nutrition.read")
    p = _big_food_log(27_000)                    # 540,000 cells
    saved = R.MAX_CELLS
    R.MAX_CELLS = 500_000                        # stands in for 5M: the same check, a tenth the build
    try:
        e = refused(p, TooLarge, "too_large", "too_large_expanded")
        assert str(e) == "This file is too large to import."
    finally:
        R.MAX_CELLS = saved


def test_other_workbooks_refused():
    p = _xlsx(TMP / "budget.xlsx", [("Sheet1", [["Month", "Spend"], ["Jan", 100]])])
    assert N.detect(p, b"") is None
    refused(p, UnsupportedFormat, "unsupported_format")


# ------------------------------------------------------------------ load --

def _seeded():
    db = FakeDB()
    db.seed("food_log", [
        {"id": 1, "user_id": ME, "source": "fulldna", "log_date": "2026-01-04", "meal": "lunch",
         "food_name": "Soup", "servings": 1, "calories": 250},
        {"id": 2, "user_id": YOU, "source": "myfitnesspal", "log_date": "2026-01-03", "meal": "lunch",
         "food_name": "Lunch total", "servings": 1, "calories": 999, "source_key": "x:1"},
    ])
    db.seed("nutrition_imports", [])
    db.seed("nutrition_import_days", [])
    return db


def _load(db, path, user=ME, **opts):
    r = parse(path, user)
    return N.load(FakeConn(db), r, ctx(user, **opts))


def mine(db, user=ME, source=None):
    return [r for r in db.rows("food_log") if r["user_id"] == user and (source is None or r.get("source") == source)]


def test_load_conflict_skipped_then_alongside():
    db = _seeded()
    p = put("mfp.csv", MFP_SUMMARY)
    s = _load(db, p)
    assert s.skipped.get("conflict_skipped") == 1 and s.detected["conflict_days"] == ["2026-01-04"]
    assert s.reconciles()
    assert {r["log_date"] for r in mine(db, source="myfitnesspal")} == {"2026-01-03"}
    assert [r["food_name"] for r in mine(db, source="fulldna")] == ["Soup"], "a fulldna row is never touched"
    assert all(r["created_at"] for r in mine(db, source="myfitnesspal"))
    # The other person's identical-looking row is theirs, untouched.
    assert [r["calories"] for r in mine(db, YOU)] == [999]
    db2 = _seeded()
    _load(db2, p, choices={"2026-01-04": "alongside"})
    assert {r["log_date"] for r in mine(db2, source="myfitnesspal")} == {"2026-01-03", "2026-01-04"}
    assert len(mine(db2, source="fulldna")) == 1


def test_same_file_twice_is_already_imported():
    db = _seeded()
    p = put("mfp.csv", MFP_SUMMARY)
    _load(db, p)
    db.rows("nutrition_imports")
    before = db.snapshot()
    try:
        _load(db, p)
        raise AssertionError("second import accepted")
    except WouldOverwrite as e:
        assert str(e) == "Already imported."
    assert db.snapshot() == before
    # Someone else's identical file is a separate import.
    _load(db, p, user=YOU)
    assert len(mine(db, YOU, "myfitnesspal")) >= 3


def test_reimport_replaces_the_window():
    db = _seeded()
    _load(db, put("w1.csv", MFP_SUMMARY), choices={"2026-01-04": "alongside"})
    edited = ("Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n"
              "2026-01-03,Breakfast,450,10,20,50\n"
              "2026-01-04,Dinner,650,30,40,60\n")
    _load(db, put("w2.csv", edited))
    got = sorted((r["log_date"], r["food_name"], r["calories"]) for r in mine(db, source="myfitnesspal"))
    assert got == [("2026-01-03", "Breakfast total", 450.0), ("2026-01-04", "Dinner total", 650.0)], got
    days = sorted(r["log_date"] for r in db.rows("nutrition_import_days") if r["user_id"] == ME)
    assert days == ["2026-01-03", "2026-01-04"]
    # A day emptied in the app is emptied here.
    _load(db, put("w3.csv", "Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n"
                            "2026-01-03,Breakfast,450,10,20,50\n2026-01-05,Lunch,500,1,2,3\n"))
    assert {r["log_date"] for r in mine(db, source="myfitnesspal")} == {"2026-01-03", "2026-01-05"}


def test_delete_import_and_kill_mid_import():
    db = _seeded()
    s = _load(db, put("mfp.csv", MFP_SUMMARY))
    out = N.delete_import(FakeAppConn(db), ME, s.detected["import_id"])
    db.commit()
    assert out["rows_deleted"] == 3 and not mine(db, source="myfitnesspal")
    assert [r["food_name"] for r in mine(db)] == ["Soup"]
    assert N.delete_import(FakeAppConn(db), YOU, s.detected["import_id"]) is None
    assert not db.rows("food_log_deletions"), "imported rows are never tombstoned"
    db = _seeded()
    before = db.snapshot()
    db.fail_at_write = 3
    try:
        _load(db, put("mfp.csv", MFP_SUMMARY))
        raise AssertionError("injected failure swallowed")
    except Exception as e:  # noqa: BLE001
        assert "injected" in str(e)
    assert db.snapshot() == before, "a kill mid-load leaves nothing"


def test_days_record_whether_the_file_had_caffeine_and_alcohol():
    db = _seeded()
    _load(db, put("mfp.csv", MFP_SUMMARY))
    days = [r for r in db.rows("nutrition_import_days") if r["user_id"] == ME]
    assert days and not any(r["caffeine_recorded"] or r["alcohol_recorded"] for r in days), \
        "MyFitnessPal has neither column: not recorded"
    db = _seeded()
    _load(db, put("cs.csv", CRONO_SERVINGS))
    days = [r for r in db.rows("nutrition_import_days") if r["user_id"] == ME]
    assert days and all(r["caffeine_recorded"] and r["alcohol_recorded"] for r in days), \
        "Cronometer has both columns: recorded, blanks and all (M1)"


def test_translated_total_on_two_row_days():
    text = ("Date,Group,Energy (kcal),Protein (g),Carbs (g),Fat (g)\n"
            "2025-03-20,Breakfast,500,20,60,20\n2025-03-20,Gesamt,500,20,60,20\n"
            "2025-03-21,Breakfast,300,10,40,10\n2025-03-21,Lunch,300,10,40,10\n"
            "2025-03-21,Dinner,600,30,60,20\n2025-03-21,Gesamt,1200,50,140,40\n")
    r = parse(put("w1.csv", text))
    kcal = {}
    for v in by(r):
        kcal[v["log_date"]] = kcal.get(v["log_date"], 0) + v["calories"]
    assert kcal == {"2025-03-20": 500, "2025-03-21": 1200}, kcal
    no_total = ("Date,Group,Energy (kcal),Protein (g),Carbs (g),Fat (g)\n"
                "2025-03-21,Breakfast,300,10,40,10\n2025-03-21,Lunch,300,10,40,10\n"
                "2025-03-21,Dinner,600,30,60,20\n")
    r = parse(put("w2.csv", no_total))
    assert len(r.records) == 3 and not r.summary.skipped, "a dinner equal in kcal alone is a meal (W2)"


def test_unknown_units_not_read_and_kj_without_macros_refused():
    text = ("Day,Time,Group,Food Name,Amount,Energy (kcal),Protein (oz),Alcohol (drinks)\n"
            "2025-01-01,19:00,Dinner,Wine,1 glass,120,0,1\n")
    v = parse(put("w4.csv", text)).records[0].values
    assert v["protein"] is None and v["alcohol_drinks"] is None and v["calories"] == 120
    rows = "".join(f"2025-01-0{d},{m},{k}\n" for d in range(1, 5)
                   for m, k in (("Breakfast", 2100), ("Lunch", 3300), ("Dinner", 3800)))
    refused(put("w3.csv", "Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n"
                          + rows.replace("\n", ",,,\n")), MalformedInput, "energy_unit")


def test_only_finished_imports_can_be_deleted():
    db = _seeded()
    db.seed("nutrition_imports", [{"id": 50, "user_id": ME, "status": "preview"}])
    assert N.delete_import(FakeAppConn(db), ME, 50) is None
    assert any("pg_try_advisory_xact_lock" in sql for sql, _ in db.statements), "under the per-person lock"


def test_delete_while_an_import_holds_the_lock_is_busy_not_a_wait():
    """HUD-82: a delete never waits on the lock a load holds; it says busy."""
    from backend.services.imports.nutrition.load import Locked
    db = _seeded()
    db.seed("nutrition_imports", [{"id": 51, "user_id": ME, "status": "done"}])

    class Held(FakeAppConn):
        def execute(self, sql, params=()):
            if "pg_try_advisory_xact_lock" in sql:
                class R:
                    def fetchone(self_inner):
                        return {"ok": False}
                return R()
            return super().execute(sql, params)
    try:
        N.delete_import(Held(db), ME, 51)
    except Locked:
        pass
    else:
        raise AssertionError("delete went ahead while the lock was held")
    assert db.rows("nutrition_imports")[0]["status"] == "done"


def test_errors_never_quote_the_file():
    sentinel = "ZZSENTINEL9"
    rows = "".join(f"2026-01-{i:02d},Lunch,500,10,20,50\n" for i in range(1, 5))
    p = put("s.csv", "Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n" + rows
            + f"2026-01-09,Lunch,{sentinel},1,2,3\n")
    try:
        parse(p)
    except CErr as e:
        assert sentinel not in str(e)
    for code, text in N.COPY.items():
        for word in ("went over", "deficit", "streak", "missed"):
            assert word not in text.lower(), (code, word)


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
