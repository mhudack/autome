"""Display units (HUD-425): conversions, rounding, round trips, regional
defaults, sets_summary and the digest's weigh-in line. Pure: no database.

Run: python backend/services/test_units.py
"""

import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.services import units as U  # noqa: E402
from backend.services import weekly_digest as W  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name} {'' if cond else detail}")
    if not cond:
        failures.append(name)


def close(a, b, tol=1e-9):
    return abs(a - b) <= tol


def float32(x):
    """What a REAL column (manual_sets.weight_kg) hands back."""
    return struct.unpack("f", struct.pack("f", x))[0]


def test_conversions():
    check("1 lb is 0.45359237 kg exactly", U.lb_to_kg(1) == 0.45359237)
    check("100 kg is 220.462 lb", close(U.kg_to_lb(100), 220.46226218, 1e-6))
    check("96.7 kg is 15 st 3 lb", U.kg_to_st_lb(96.7) == (15, 3), U.kg_to_st_lb(96.7))
    check("15 st 3 lb is 96.62 kg", close(U.st_lb_to_kg(15, 3), 213 * 0.45359237))
    check("0 C is 32 F, 100 C is 212 F", U.c_to_f(0) == 32 and close(U.c_to_f(100), 212))
    check("-40 is -40 both ways", close(U.c_to_f(-40), -40) and close(U.f_to_c(-40), -40))
    check("a +0.5 C deviation is +0.9 F (a delta: no +32)", close(U.c_delta_to_f(0.5), 0.9))
    check("and back", close(U.f_delta_to_c(0.9), 0.5))
    check("1 mi is 1.609344 km exactly", U.mi_to_km(1) == 1.609344)
    check("10 km is 6.21 mi", close(U.km_to_mi(10), 6.21371192, 1e-6))
    check("100 m is 328.08 ft", close(U.m_to_ft(100), 328.0839895, 1e-6))
    check("180 cm is 5 ft 11 in", U.cm_to_ft_in(180) == (5, 11), U.cm_to_ft_in(180))
    check("182.88 cm is 6 ft 0 in", U.cm_to_ft_in(182.88) == (6, 0), U.cm_to_ft_in(182.88))
    check("5 ft 11 in is 180.34 cm", close(U.ft_in_to_cm(5, 11), 180.34))


def test_formatting():
    cases = [
        (U.format_weight(96.7, "kg"), "96.7 kg"),
        (U.format_weight(96.7, "lb"), "213.2 lb"),
        (U.format_weight(96.7, "st"), "15 st 3 lb"),
        (U.format_weight(88.9, "st"), "14 st 0 lb"),
        (U.format_load(80, "kg"), "80kg"),
        (U.format_load(82.5, "kg"), "82.5kg"),
        (U.format_load(80, "lb"), "176.4lb"),
        (U.format_load(U.lb_to_kg(225), "lb"), "225lb"),
        (U.format_temperature(21.4, "c"), "21°C"),
        (U.format_temperature(21.4, "f"), "71°F"),
        (U.format_temperature_delta(0.5, "f"), "+0.9°F"),
        (U.format_temperature_delta(-0.25, "c"), "-0.3°C"),
        (U.format_temperature_delta(0.0, "c"), "0.0°C"),
        (U.format_distance(5.234, "km"), "5.23 km"),
        (U.format_distance(0.85, "km"), "850 m"),
        (U.format_distance(5.234, "mi"), "3.25 mi"),
        (U.format_height(180, "cm"), "180 cm"),
        (U.format_height(180, "ftin"), "5′11″"),
    ]
    for got, want in cases:
        check(f"{want!r}", got == want, got)
    check("halves round up, not to even", U.round_half_up(0.05, 1) == 0.1 and U.round_half_up(2.5) == 3)
    check("binary 1.005 still rounds as written", U.round_half_up(1.005, 2) == 1.01)
    check("no negative zero", U.format_weight(-0.01, "kg") == "0.0 kg", U.format_weight(-0.01, "kg"))


def test_round_trips():
    """A value entered in a display unit and saved reads back as entered."""
    drift = []
    for tenth in range(500, 6001):          # 50.0 to 600.0 lb, every 0.1
        lb = tenth / 10
        if U.format_weight(U.lb_to_kg(lb), "lb") != f"{lb:.1f} lb":
            drift.append(lb)
        if U.format_load(float32(U.lb_to_kg(lb)), "lb") != f"{U._trim(lb)}lb":
            drift.append(("REAL", lb))
    check("lb -> kg -> lb, 50.0 to 600.0, no 0.1 drift (also through a REAL column)", not drift, drift[:5])
    drift = [lb for lb in range(70, 700) if U.kg_to_st_lb(U.st_lb_to_kg(*divmod(lb, 14))) != divmod(lb, 14)]
    check("st+lb -> kg -> st+lb, 5 st to 50 st", not drift, drift[:5])
    drift = [t for t in range(200, 3001) if U.format_weight(t / 10, "kg") != f"{t / 10:.1f} kg"]
    check("kg reads back as entered", not drift, drift[:5])
    drift = [i for i in range(36, 96) if U.cm_to_ft_in(U.ft_in_to_cm(*divmod(i, 12))) != divmod(i, 12)]
    check("ft+in -> cm -> ft+in, 3 ft to 8 ft", not drift, drift[:5])
    drift = [h for h in range(1, 5001) if U.format_distance(U.mi_to_km(h / 100), "mi") != f"{h / 100:.2f} mi"]
    check("mi -> km -> mi, 0.01 to 50.00", not drift, drift[:5])
    drift = [t for t in range(-400, 1201) if U._fixed(U.c_to_f(U.f_to_c(t / 10)), 1) != f"{t / 10:.1f}"]
    check("F -> C -> F, -40.0 to 120.0", not drift, drift[:5])


US_ROW = {"address": "1 Main St, Springfield, IL 62701", "postcode": None, "timezone": "America/Chicago"}
UK_ROW = {"address": "10 Downing St, London", "postcode": "SW1A 2AA", "timezone": "Europe/London"}


def test_regional_defaults():
    check("US address: lb, lb, f, mi, ftin", U.regional_defaults(US_ROW) == {
        "units.body_weight": "lb", "units.lifting": "lb", "units.temperature": "f",
        "units.distance": "mi", "units.height": "ftin", "units.labs": "us"}, U.regional_defaults(US_ROW))
    check("UK address: kg, kg, c, km, cm", U.regional_defaults(UK_ROW) == U.METRIC)
    check("no address: metric", U.regional_defaults(None) == U.METRIC)
    check("an address that names no country (GLP-1 would say US): metric",
          U.regional_defaults({"address": "Somewhere", "postcode": None, "timezone": "Asia/Tokyo"}) == U.METRIC)
    check("a US time zone and nothing else: imperial",
          U.regional_defaults({"address": "", "postcode": None, "timezone": "America/New_York"}) == U.IMPERIAL)
    check("United States as the last line", U.is_us_address("5 Elm St\nUnited States", None, "Europe/London"))
    check("France: metric", not U.is_us_address("1 rue X, Paris, France", None, "Europe/Paris"))
    # GLP-1's own default is untouched by the fallback parameter.
    from backend.services.glp1.region import region_from_address
    check("GLP-1 still falls back to US", region_from_address("Somewhere", None, "Asia/Tokyo") == "US")


def test_resolve():
    r = U.resolve({"units.body_weight": "st", "units.temperature": "c"}, US_ROW)
    check("stored values win, the rest regional (mixed units)", r == {
        "units.body_weight": "st", "units.lifting": "lb", "units.temperature": "c",
        "units.distance": "mi", "units.height": "ftin", "units.labs": "us"}, r)
    r = U.resolve({"units.body_weight": "stone", "units.lifting": None, "units.height": 5}, None)
    check("an invalid stored value falls back", r == U.METRIC, r)
    check("always exactly the keys in KEYS", set(U.resolve({}, None)) == set(U.KEYS) == set(U.ENUMS))
    for k, vals in U.ENUMS.items():
        check(f"{k}: metric and imperial are both in the enum", U.METRIC[k] in vals and U.IMPERIAL[k] in vals)


class FakeConn:
    def __init__(self, prefs, address=None, fail=False):
        self.prefs, self.address, self.fail, self.sql = prefs, address, fail, []

    def execute(self, sql, params=()):
        self.sql.append((sql, params))
        if self.fail:
            raise RuntimeError("down")
        if "user_preferences" in sql:
            rows = [{"key": k, "value": v} for k, v in self.prefs.items() if k in params[1:]]
            return type("R", (), {"fetchall": lambda self: rows})()
        addr = self.address
        return type("R", (), {"fetchone": lambda self: addr})()

    def rollback(self):
        pass


def test_units_for():
    c = FakeConn({"units.lifting": "kg", "units.distance": '"km"', "glp1.region": "US"}, US_ROW)
    got = U.units_for(c, 7)
    check("stored (jsonb or SQLite text) over a US default", got == {
        "units.body_weight": "lb", "units.lifting": "kg", "units.temperature": "f",
        "units.distance": "km", "units.height": "ftin", "units.labs": "us"}, got)
    check("every read is the person's own", all(p[0] == 7 for _, p in c.sql), c.sql)
    check("a failed read gives metric, not an error", U.units_for(FakeConn({}, fail=True), 7) == U.METRIC)
    check("no user: metric", U.units_for(FakeConn({}, US_ROW), None) == U.METRIC)


def test_sets_summary():
    sets = [(80.0, 5), (82.5, 5), (None, 5), (85.0, None), (float32(U.lb_to_kg(225)), 3)]
    check("kg, as the SQL wrote it", U.sets_summary(sets, "kg") == "80kg x 5, 82.5kg x 5, 102.1kg x 3",
          U.sets_summary(sets, "kg"))
    check("lb", U.sets_summary(sets, "lb") == "176.4lb x 5, 181.9lb x 5, 225lb x 3", U.sets_summary(sets, "lb"))
    check("no complete set: None", U.sets_summary([(None, 3)], "lb") is None)
    from backend.routers.workouts import _history_row
    row = _history_row({"workout_id": 1, "date": "2026-10-30", "workout_name": "Push", "set_weights": [100.0, 100.0],
                        "set_reps": [5, 4], "max_weight": 100.0, "volume": 900.0, "set_count": 2}, "lb")
    check("history row: sets_summary in lb", row["sets_summary"] == "220.5lb x 5, 220.5lb x 4", row)
    check("history row: the same fields as before, no arrays",
          set(row) == {"workout_id", "date", "workout_name", "sets_summary", "max_weight", "volume", "set_count"}, row)


def test_digest_weight_line():
    want = {"kg": "Your last weigh-in was 80.0 kg, down 2.0 kg from the week before.",
            "lb": "Your last weigh-in was 176.4 lb, down 4.4 lb from the week before.",
            "st": "Your last weigh-in was 12 st 8 lb, down 4.4 lb from the week before."}
    for unit, line in want.items():
        now, before = {"weight_kg": 80.0}, {"weight_kg": 82.0}
        W._weigh_in_units(now, unit)
        W._weigh_in_units(before, unit)
        (m, v), = now.items()
        fact = {"metric": m, "value": round(v, 2), "prior": round(before[m], 2)}
        W.check_facts([fact])
        check(f"{unit}: metric {m}", m == W.WEIGHT_METRIC[unit])
        check(f"{unit}: the line", W.sentence(fact) == line, W.sentence(fact))
    check("15 st 3 lb without a prior", W.sentence({"metric": "weight_st", "value": U.kg_to_lb(96.7)})
          == "Your last weigh-in was 15 st 3 lb.", W.sentence({"metric": "weight_st", "value": U.kg_to_lb(96.7)}))
    for bad in ([{"metric": "weight_kg", "value": 80}, {"metric": "weight_lb", "value": 176}],
                [{"metric": "weight_stone", "value": 1}], [{"metric": "weight", "value": 1}],
                [{"metric": "weight_st", "value": 176, "unit": "st"}]):
        try:
            W.check_facts(bad)
            check(f"refused: {bad}", False)
        except ValueError:
            check(f"refused: {bad}", True)
    check("every weight metric is a body source", all(W.SOURCE[m] == "body" for m in W.WEIGHTS))


GOLDEN = os.path.join(ROOT, "backend", "services", "units_golden.json")
FORMAT = {"weight": U.format_weight, "load": U.format_load, "temperature": U.format_temperature,
          "temperature_delta": U.format_temperature_delta, "distance": U.format_distance,
          "height": U.format_height}


def test_golden_fixture():
    """units_golden.json is the rounding contract with frontend/src/lib/units.ts
    (frontend/test_units.py reads the same file)."""
    import json
    with open(GOLDEN, encoding="utf-8") as fh:
        g = json.load(fh)
    cases = g["cases"]
    check("about 200 cases", len(cases) >= 200, len(cases))
    check("every kind and unit is covered",
          {(c["kind"], c["unit"]) for c in cases} == {(k, u) for k, units in (
              ("weight", ("kg", "lb", "st")), ("load", ("kg", "lb")), ("temperature", ("c", "f")),
              ("temperature_delta", ("c", "f")), ("distance", ("km", "mi")), ("height", ("cm", "ftin")))
              for u in units})
    bad = [(c, FORMAT[c["kind"]](c["value"], c["unit"])) for c in cases
           if FORMAT[c["kind"]](c["value"], c["unit"]) != c["text"]]
    check("units.py produces every case's text", not bad, bad[:5])
    # Written by hand, not generated: the ties the rule exists for.
    by = {(c["kind"], c["value"], c["unit"]): c["text"] for c in cases}
    for key, want in ((("weight", 96.25, "kg"), "96.3 kg"), (("weight", 40.05, "kg"), "40.1 kg"),
                      (("weight", 0.05, "kg"), "0.1 kg"), (("weight", 96.7, "st"), "15 st 3 lb"),
                      (("weight", 88.9, "st"), "14 st 0 lb"), (("temperature_delta", -0.25, "c"), "-0.3°C"),
                      (("temperature_delta", 0.25, "f"), "+0.5°F"), (("temperature", 21.5, "c"), "22°C"),
                      (("temperature", -2.5, "c"), "-3°C"), (("distance", 1.005, "km"), "1.01 km"),
                      (("distance", 0.9995, "km"), "1.00 km"), (("distance", 0.85, "km"), "850 m"),
                      (("load", 1.25, "kg"), "1.3kg"), (("height", 180, "ftin"), "5′11″")):
        check(f"tie by hand: {key} is {want!r}", by.get(key) == want, by.get(key))


def test_digest_uses_the_one_rule():
    check("digest 96.25 kg is 96.3 (not half-even 96.2)",
          W.sentence({"metric": "weight_kg", "value": 96.25}) == "Your last weigh-in was 96.3 kg.",
          W.sentence({"metric": "weight_kg", "value": 96.25}))
    check("digest change 0.25 kg rounds to 0.3",
          W.sentence({"metric": "weight_kg", "value": 80.25, "prior": 80.0})
          == "Your last weigh-in was 80.3 kg, up 0.3 kg from the week before.",
          W.sentence({"metric": "weight_kg", "value": 80.25, "prior": 80.0}))
    check("digest percent 2.5% rounds to 3%",
          W.sentence({"metric": "steps", "value": 10250, "prior": 10000})
          == "You averaged 10,250 steps a day, up 3% from the week before.",
          W.sentence({"metric": "steps", "value": 10250, "prior": 10000}))
    check("digest sleep 6.85 is 6.9", W.sentence({"metric": "sleep_hours", "value": 6.85})
          == "Sleep averaged 6.9 hours a night.", W.sentence({"metric": "sleep_hours", "value": 6.85}))


def _run():
    for name in [n for n in list(globals()) if n.startswith("test_")]:
        print(f"\n{name}")
        try:
            globals()[name]()
        except Exception as e:  # noqa: BLE001 - a crash is a failure
            import traceback
            traceback.print_exc()
            check(f"{name} raised", False, repr(e))
    if failures:
        print(f"\n{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
