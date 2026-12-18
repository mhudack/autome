"""PUT /api/preferences stores only known keys, and no huge values (HUD-415).

An unknown key could otherwise park arbitrary JSON in user_preferences, or
pre-write a future gate (read by hh_pref_on) as true before the gate exists.
Every key the web app (and so the iOS build, which bundles it) writes must
stay accepted.

Run: python backend/routers/test_preferences_allowlist.py
"""

import contextlib
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from fastapi import HTTPException  # noqa: E402

from backend.routers import preferences as P  # noqa: E402
from backend.services import time_zones  # noqa: E402
from backend.services.sql_reader import _PREF_KEY_RE  # noqa: E402

failures = []

# Keys the frontend writes through PUT /api/preferences, found by hand on
# Oct 31 2026 (HUD-415). test_frontend_scan below finds any new one.
FRONTEND_KEYS = {
    "tides.enabled", "tides.station_id", "tides.station_name",   # useTides / TidesSection
    "genome.apoe_disclosure",                                    # useApoePreference
    "glp1.enabled", "glp1.region", "glp1.setup_answered",        # useGlp1, lib/glp1
    "gratitude.enabled", "gratitude.time",                       # useGratitude
    "habits.enabled",                                            # useHabits (HUD-435)
    "setup.hidden",                                              # useSetupHidden
    "digest.enabled",                                            # DigestSection
    "dashboard.layout",                                          # useDashboardLayout (HUD-413)
    "workouts.focus_lifts",                                      # Workouts Focus lifts picker
    "dna.reviewed_insights",                                     # DNA Insights Mark reviewed
}

# Dotted key constants in frontend/src that are device storage, not
# server preferences (lib/channel.ts).
NOT_SERVER_KEYS = {"hh.first_touch", "hh.last_touch", "hh.visit_invite", "hh.waitlist_entry"}

# A valid value per key, where the default itself isn't one PUT accepts.
SAMPLE = {"glp1.region": "UK", "tides.station_id": "0001", "tides.station_name": "Somewhere",
          "dashboard.layout": {"order": ["daily"], "hidden": []},
          # HUD-425: unset (None) resolves from the address; PUT takes a unit.
          "units.body_weight": "st", "units.lifting": "lb", "units.temperature": "f",
          "units.distance": "mi", "units.height": "ftin", "units.labs": "us",
          "workouts.focus_lifts": ["Bench Press (Barbell)", "Squat (Barbell)"],
          "dna.reviewed_insights": ["a1b2c3d4e5f60718"],
          "correlations.dismissed": ["a1b2c3d4e5f60718"],
          "correlations.pinned": ["b2c3d4e5f6071890"],
          "correlations.baseline": {"a1b2c3d4e5f60718": {"d": -1, "e": 0.42, "f": "2026-11-26", "s": "2026-11-26"}}}


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name} {'' if cond else detail}")
    if not cond:
        failures.append(name)


class FakeConn:
    def __init__(self):
        self.stored = {}

    def execute(self, sql, params=()):
        if sql.lstrip().startswith("INSERT INTO user_preferences"):
            self.stored[params[1]] = params[2]
        rows = [{"key": k, "value": json.loads(v)} for k, v in self.stored.items()]
        return type("R", (), {"fetchall": lambda self: rows, "fetchone": lambda self: None})()

    def commit(self):
        pass


@contextlib.contextmanager
def fake_db():
    conn = FakeConn()
    real_ctx, real_zone = P.get_db_context, time_zones.remember_request_zone
    P.get_db_context = contextlib.contextmanager(lambda: (yield conn))
    time_zones.remember_request_zone = lambda *_: None
    try:
        yield conn
    finally:
        P.get_db_context, time_zones.remember_request_zone = real_ctx, real_zone


USER = type("U", (), {"user_id": 1})()


def put(values):
    """(status, detail, stored) for one PUT."""
    with fake_db() as conn:
        try:
            P.set_preferences(P.PreferenceUpdate(values=values), user=USER)
            return 200, None, conn.stored
        except HTTPException as e:
            return e.status_code, e.detail, conn.stored


def test_unknown_key_refused():
    for key in ("future.gate.enabled", "Glp1.enabled", "x", "glp1.enabled ", "a" * 500):
        status, detail, stored = put({key: True})
        check(f"unknown {key[:30]!r} -> 400", status == 400, status)
        check(f"unknown {key[:30]!r}: message doesn't echo the key",
              detail == "unknown preference key" and key not in str(detail), detail)
        check(f"unknown {key[:30]!r}: nothing stored", stored == {}, stored)
    # One bad key in a batch refuses the whole batch, before any write.
    status, _, stored = put({"setup.hidden": True, "nope.nope": 1})
    check("a batch with one unknown key stores nothing", status == 400 and stored == {}, (status, stored))


def test_oversized_value_refused():
    big = "x" * (P.MAX_VALUE_BYTES + 1)
    for key in ("tides.station_name", "tides.station_id"):
        status, detail, stored = put({key: big})
        check(f"{key}: oversized -> 413", status == 413, status)
        check(f"{key}: fixed wording", detail == "preference value too large", detail)
        check(f"{key}: nothing stored", stored == {}, stored)
    # Multi-byte text is measured in bytes, not characters.
    status, _, _ = put({"tides.station_name": "é" * (P.MAX_VALUE_BYTES // 2)})
    check("multi-byte value over the byte cap -> 413", status == 413, status)
    status, _, _ = put({"tides.station_name": "x" * (P.MAX_VALUE_BYTES - 10)})
    check("a value just under the cap is accepted", status == 200, status)


def test_reviewed_insights_validation():
    status, _, stored = put({"dna.reviewed_insights": ["a1b2c3d4e5f60718", "0011223344556677"]})
    check("dna.reviewed_insights accepts valid 16-hex list", status == 200 and "dna.reviewed_insights" in stored, (status, stored))
    status, _, stored = put({"dna.reviewed_insights": []})
    check("dna.reviewed_insights accepts empty list", status == 200 and stored.get("dna.reviewed_insights") == "[]", (status, stored))
    status, _, _ = put({"dna.reviewed_insights": None})
    check("dna.reviewed_insights accepts None", status == 200, status)
    max_list = [f"{i:016x}" for i in range(P.REVIEWED_INSIGHTS_MAX)]
    status, _, _ = put({"dna.reviewed_insights": max_list})
    check("dna.reviewed_insights accepts max-size 150-item list under byte cap", status == 200, status)
    for label, bad in (
        ("raw APOE", ["APOE"]),
        ("non-hex", ["not-hex-string!!"]),
        ("uppercase hex", ["A1B2C3D4E5F60718"]),
        ("trailing newline", ["a1b2c3d4e5f60718\n"]),
        ("non-string", [123]),
        ("duplicate", ["a1b2c3d4e5f60718", "a1b2c3d4e5f60718"]),
        ("bare string", "a1b2c3d4e5f60718"),
        ("over max count", [f"{i:016x}" for i in range(P.REVIEWED_INSIGHTS_MAX + 1)]),
    ):
        status, _, stored = put({"dna.reviewed_insights": bad})
        check(f"dna.reviewed_insights rejects invalid ({label}) -> 400", status == 400 and stored == {}, (status, stored))


def test_non_finite_refused():
    for name, value in (("NaN", float("nan")), ("Infinity", float("inf")), ("-Infinity", float("-inf")),
                        ("nested NaN", {"order": [float("nan")]})):
        key = "dashboard.layout" if name.startswith("nested") else "tides.station_id"
        status, detail, stored = put({key: value})
        check(f"{name} -> 400", status == 400, status)
        check(f"{name}: fixed wording", detail == "preference value must be finite JSON", detail)
        check(f"{name}: nothing stored", stored == {}, stored)


def test_largest_layout_fits():
    layout = {"order": [f"{i:02d}" + "x" * 30 for i in range(P.LAYOUT_MAX_IDS)],
              "hidden": [f"{i:02d}" + "y" * 30 for i in range(P.LAYOUT_MAX_IDS)]}
    check("the largest valid dashboard.layout is valid", P.valid_layout(layout))
    check("and fits the cap", len(json.dumps(layout).encode()) <= P.MAX_VALUE_BYTES)
    status, _, _ = put({"dashboard.layout": layout})
    check("and is accepted", status == 200, status)


def test_every_default_accepted():
    for key, default in P.DEFAULTS.items():
        value = SAMPLE.get(key, default)
        status, detail, stored = put({key: value})
        check(f"DEFAULTS {key} accepted", status == 200 and key in stored, (status, detail))


def test_keys_match_reader_regex():
    for key in P.DEFAULTS:
        check(f"{key} matches sql_reader._PREF_KEY_RE", bool(_PREF_KEY_RE.match(key)))
    # Every gate hh_pref_on reads is a known, boolean-only key.
    from backend.services.glp1.store import SQL_PREF_GATED as G1
    from backend.services.gratitude import SQL_PREF_GATED as G2
    for key in set(G1.values()) | set(G2.values()):
        check(f"gate {key} is in DEFAULTS and boolean-only", key in P.DEFAULTS and key in P.BOOLEAN_KEYS)


def test_frontend_keys_accepted():
    for key in sorted(FRONTEND_KEYS):
        check(f"frontend key {key} in DEFAULTS", key in P.DEFAULTS)
        status, detail, _ = put({key: SAMPLE.get(key, P.DEFAULTS.get(key))})
        check(f"frontend key {key} accepted", status == 200, (status, detail))
    status, _, _ = put({"glp1.enabled": True, "glp1.setup_answered": True})
    check("the GLP-1 setup answer (both keys at once) is accepted", status == 200, status)


def test_frontend_scan():
    """Any dotted key constant or inline `values: {'a.b': ...}` in
    frontend/src is either a known preference key or listed as device
    storage, so a new one can't ship without being in DEFAULTS."""
    src = os.path.join(ROOT, "frontend", "src")
    found = scan_frontend()
    # Every hand-listed key is found by the scan on its own, so the scan
    # (not FRONTEND_KEYS) is what catches a key someone adds later: the
    # tides keys go through useUpdatePreferences().mutate({...}) and
    # 'glp1.enabled' is a bare literal in lib/glp1.ts.
    for key in sorted(FRONTEND_KEYS):
        check(f"the scan finds {key} by itself", key in found)
    for key in sorted(found - NOT_SERVER_KEYS):
        check(f"scanned frontend key {key} is in DEFAULTS", key in P.DEFAULTS)
    # And the patterns catch the shapes they're for.
    sample = ("update.mutate({ 'tides.enabled': next })\n"
              "mutateAsync({\n  \"a.b\": 1,\n})\n"
              "prefs['c.d'] = 1\n"
              "const X_KEY = 'e.f'\n"
              "{ [K]: true, 'g.h' : 2 }\n")
    got = scan_text(sample)
    check("patterns: object keys, [ ] access, constants",
          {"tides.enabled", "a.b", "c.d", "e.f", "g.h"} <= got, got)


DOTTED = r"""['"]([a-z0-9_]+(?:\.[a-z0-9_]+)+)['"]"""
_SCAN = [
    re.compile(r"""const\s+[A-Z0-9_]*KEY\s*=\s*""" + DOTTED),   # const X_KEY = 'a.b'
    re.compile(DOTTED + r"""\s*:"""),                              # { 'a.b': ... }
    re.compile(r"""\[\s*""" + DOTTED + r"""\s*\]"""),             # prefs['a.b']
]


def scan_text(text):
    return {k for rx in _SCAN for k in rx.findall(text)}


def scan_frontend():
    """Every dotted key literal in frontend/src (not tests) that looks like
    a preference: a KEY constant, an object-literal key, or a [ ] index."""
    src = os.path.join(ROOT, "frontend", "src")
    found = set()
    for dirpath, _, files in os.walk(src):
        for f in files:
            if f.endswith((".ts", ".tsx")) and ".test." not in f:
                with open(os.path.join(dirpath, f), encoding="utf-8") as fh:
                    found |= scan_text(fh.read())
    return found


# The keys hh_pref_on gates on today. A row under any other key may have
# been stored by PUT before HUD-415 refused unknown keys, so it could
# already hold true for some person.
GATE_KEYS = {"glp1.enabled", "gratitude.enabled"}
GATE_MESSAGE = ("a new hh_pref_on gate key needs a migration that deletes stale user_preferences "
                "rows for that key, written and applied before the gate goes live; then add it to "
                "GATE_KEYS here")


def gate_keys_in_code():
    """Every key hh_pref_on is called with: literal hh_pref_on('k') in
    Python or SQL (migrations included), and every SQL_PREF_GATED map."""
    lit = re.compile(r"""hh_pref_on\(\s*['"]([^'"{}]+)['"]""")
    defines = re.compile(r"^\s*SQL_PREF_GATED\s*=", re.M)
    keys, modules = set(), set()
    for top in ("backend", "mcp_server", "scripts", "pipeline"):
        for dirpath, dirs, files in os.walk(os.path.join(ROOT, top)):
            dirs[:] = [d for d in dirs if d not in ("node_modules", ".venv", "__pycache__")]
            for f in files:
                if f.startswith("test_") or not f.endswith((".py", ".sql")):
                    continue
                path = os.path.join(dirpath, f)
                with open(path, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
                keys |= set(lit.findall(text))
                if defines.search(text):
                    modules.add(os.path.relpath(path, ROOT))
    return keys, modules


def test_gate_tripwire():
    keys, modules = gate_keys_in_code()
    known = {"backend/services/glp1/store.py", "backend/services/gratitude.py"}
    check("SQL_PREF_GATED is defined only by the GLP-1 and gratitude modules", modules == known,
          f"{sorted(modules)}: {GATE_MESSAGE}")
    from backend.services.glp1.store import SQL_PREF_GATED as G1
    from backend.services.gratitude import SQL_PREF_GATED as G2
    keys |= set(G1.values()) | set(G2.values())
    check("hh_pref_on gates on exactly GATE_KEYS", keys == GATE_KEYS,
          f"found {sorted(keys)}, pinned {sorted(GATE_KEYS)}: {GATE_MESSAGE}")


def test_focus_lifts_validation():
    for good in (None, [], ["Bench Press (Barbell)"], [f"Lift {i}" for i in range(P.FOCUS_LIFTS_MAX)]):
        status, detail, _ = put({"workouts.focus_lifts": good})
        check(f"focus_lifts valid {type(good).__name__} ({len(good) if isinstance(good, list) else 'None'}) -> 200",
              status == 200, (status, detail))
    for label, bad in (
        ("not a list", "Bench Press (Barbell)"),
        ("non-string item", [123]),
        ("empty name", [""]),
        ("untrimmed name", [" Bench Press "]),
        ("duplicate", ["Bench Press (Barbell)", "Bench Press (Barbell)"]),
        ("too many", [f"Lift {i}" for i in range(P.FOCUS_LIFTS_MAX + 1)]),
        ("name too long", ["x" * (P.FOCUS_LIFT_NAME_MAX + 1)]),
    ):
        status, _, stored = put({"workouts.focus_lifts": bad})
        check(f"focus_lifts invalid ({label}) -> 400", status == 400 and stored == {}, (status, stored))


def test_correlations_prefs_validation():
    for key in ("correlations.dismissed", "correlations.pinned"):
        for good in (None, [], ["a1b2c3d4e5f60718"]):
            status, detail, _ = put({key: good})
            check(f"{key} valid -> 200", status == 200, (status, detail))
        for label, bad in (
            ("not a list", "a1b2c3d4e5f60718"),
            ("non-hex APOE text", ["APOE_e4_status"]),
            ("duplicate", ["a1b2c3d4e5f60718", "a1b2c3d4e5f60718"]),
        ):
            status, _, stored = put({key: bad})
            check(f"{key} invalid ({label}) -> 400", status == 400 and stored == {}, (status, stored))
    for label, bad in (
        ("bool direction", {"a1b2c3d4e5f60718": {"d": True, "e": 0.5, "f": "2026-11-26", "s": "2026-11-26"}}),
        ("non-hex key", {"apoe_finding": {"d": 1, "e": 0.5, "f": "2026-11-26", "s": "2026-11-26"}}),
        ("extra key", {"a1b2c3d4e5f60718": {"d": 1, "e": 0.5, "f": "2026-11-26", "s": "2026-11-26", "x": 1}}),
        ("bad date", {"a1b2c3d4e5f60718": {"d": 1, "e": 0.5, "f": "Nov 26", "s": "2026-11-26"}}),
    ):
        status, _, stored = put({"correlations.baseline": bad})
        check(f"correlations.baseline invalid ({label}) -> 400", status == 400 and stored == {}, (status, stored))


def _run():
    test_unknown_key_refused()
    test_oversized_value_refused()
    test_non_finite_refused()
    test_largest_layout_fits()
    test_focus_lifts_validation()
    test_reviewed_insights_validation()
    test_correlations_prefs_validation()
    test_every_default_accepted()
    test_keys_match_reader_regex()
    test_frontend_keys_accepted()
    test_frontend_scan()
    test_gate_tripwire()
    if failures:
        print(f"\nFAILED: {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
