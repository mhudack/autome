"""dashboard.layout: each person's dashboard modules, order and hidden (HUD-413).

The ids belong to the client; the server stores only a value of the right
shape, so nothing else can ride along under this key.

Run: python backend/routers/test_dashboard_layout_pref.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fastapi import HTTPException  # noqa: E402

from backend.routers import preferences as P  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name} {'' if cond else detail}")
    if not cond:
        failures.append(name)


def test_default():
    check("unset means the default layout", P.DEFAULTS["dashboard.layout"] is None)


def test_accepts():
    for good in (
        None,
        {"order": ["daily", "food"], "hidden": []},
        {"order": [], "hidden": ["body_dna"]},
        {"hidden": ["mood"]},
        {"order": ["x" * 32] + [f"m{i}" for i in range(39)]},
    ):
        check(f"accepts {str(good)[:60]}", P.valid_layout(good))


def test_refuses():
    bad = {
        "a list": ["daily"],
        "a string": "daily",
        "a boolean": True,
        "an extra key": {"order": [], "note": "hi"},
        "order not a list": {"order": "daily"},
        "a number id": {"order": [1]},
        "an uppercase id": {"order": ["Daily"]},
        "an id with a newline": {"order": ["daily\n"]},
        "an id with markup": {"hidden": ["<b>"]},
        "an empty id": {"order": [""]},
        "a 33-char id": {"order": ["x" * 33]},
        "a duplicate": {"order": ["daily", "daily"]},
        "41 ids": {"order": [f"m{i}" for i in range(41)]},
        "a nested object": {"order": [{"id": "daily"}]},
    }
    for name, value in bad.items():
        check(f"refuses {name}", not P.valid_layout(value))


def test_put_refuses_with_400():
    user = type("U", (), {"user_id": 1})()
    for value in ({"order": "daily"}, ["daily"], {"order": ["Daily"]}):
        try:
            P.set_preferences(P.PreferenceUpdate(values={"dashboard.layout": value}), user=user)
            check(f"PUT {value!r} refused", False)
        except HTTPException as e:
            check(f"PUT {value!r} refused", e.status_code == 400)


def test_valid_put_is_stored_as_json():
    """A good layout reaches the database as the JSON object it was, and
    comes back from GET as that object, not a string."""
    import contextlib
    from backend.services import time_zones
    stored = {}

    class Conn:
        def execute(self, sql, params=()):
            if sql.lstrip().startswith("INSERT INTO user_preferences"):
                stored[params[1]] = params[2]
            rows = [{"key": k, "value": __import__("json").loads(v)} for k, v in stored.items()]
            return type("R", (), {"fetchall": lambda self: rows, "fetchone": lambda self: None})()

        def commit(self):
            pass

    real_ctx, real_zone = P.get_db_context, time_zones.remember_request_zone
    P.get_db_context = contextlib.contextmanager(lambda: (yield Conn()))
    time_zones.remember_request_zone = lambda *_: None
    try:
        layout = {"order": ["habits", "daily"], "hidden": ["mood"]}
        out = P.set_preferences(P.PreferenceUpdate(values={"dashboard.layout": layout}),
                                user=type("U", (), {"user_id": 1})())
        check("stored as JSON text of the object", stored.get("dashboard.layout") == __import__("json").dumps(layout),
              stored)
        check("read back as the same object", out["dashboard.layout"] == layout, out.get("dashboard.layout"))
        out = P.set_preferences(P.PreferenceUpdate(values={"dashboard.layout": None}),
                                user=type("U", (), {"user_id": 1})())
        check("reset stores null", out["dashboard.layout"] is None, out.get("dashboard.layout"))
    finally:
        P.get_db_context, time_zones.remember_request_zone = real_ctx, real_zone


def _run():
    test_default()
    test_accepts()
    test_refuses()
    test_put_refuses_with_400()
    test_valid_put_is_stored_as_json()
    if failures:
        print(f"\nFAILED: {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
