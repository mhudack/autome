"""units.* preferences (HUD-425): GET returns each one resolved, and PUT
takes only each key's own values.

Run: python backend/routers/test_units_prefs.py
"""

import contextlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from fastapi import HTTPException  # noqa: E402

from backend.routers import preferences as P  # noqa: E402
from backend.services import time_zones, units as U  # noqa: E402

failures = []
USER = type("U", (), {"user_id": 1})()
US_ROW = {"address": "1 Main St, Springfield, IL 62701", "postcode": None, "timezone": "America/Chicago"}
UK_ROW = {"address": "Example Street, Sampletown", "postcode": "ZZ99 1AA", "timezone": "Europe/London"}


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name} {'' if cond else detail}")
    if not cond:
        failures.append(name)


class FakeConn:
    def __init__(self, address=None, stored=None):
        self.address, self.stored, self.reads = address, dict(stored or {}), []

    def execute(self, sql, params=()):
        self.reads.append((sql, params))
        if sql.lstrip().startswith("INSERT INTO user_preferences"):
            self.stored[params[1]] = params[2]
        if "user_addresses" in sql:
            addr = self.address
            return type("R", (), {"fetchone": lambda self: addr, "fetchall": lambda self: []})()
        rows = [{"key": k, "value": json.loads(v)} for k, v in self.stored.items()]
        return type("R", (), {"fetchall": lambda self: rows, "fetchone": lambda self: None})()

    def commit(self):
        pass


@contextlib.contextmanager
def fake_db(conn):
    real_ctx, real_zone = P.get_db_context, time_zones.remember_request_zone
    P.get_db_context = contextlib.contextmanager(lambda: (yield conn))
    time_zones.remember_request_zone = lambda *_: None
    try:
        yield conn
    finally:
        P.get_db_context, time_zones.remember_request_zone = real_ctx, real_zone


def get(address=None, stored=None):
    conn = FakeConn(address, {k: json.dumps(v) for k, v in (stored or {}).items()})
    with fake_db(conn):
        return P.get_preferences(user=USER), conn


def test_get_resolves():
    out, conn = get(US_ROW)
    check("US address: imperial", {k: out[k] for k in U.KEYS} == U.IMPERIAL, out)
    check("the address read is the person's own",
          all(p == (1,) for s, p in conn.reads if "user_addresses" in s), conn.reads)
    out, _ = get(UK_ROW)
    check("UK address: metric", {k: out[k] for k in U.KEYS} == U.METRIC, out)
    out, _ = get(None)
    check("no address: metric", {k: out[k] for k in U.KEYS} == U.METRIC, out)
    out, _ = get(US_ROW, {"units.body_weight": "kg", "units.temperature": "c"})
    check("mixed: chosen kg and c, the rest from the US address",
          {k: out[k] for k in U.KEYS} == {"units.body_weight": "kg", "units.lifting": "lb",
                                           "units.temperature": "c", "units.distance": "mi",
                                           "units.height": "ftin", "units.labs": "us"}, out)
    for addr in (US_ROW, UK_ROW, None):
        out, _ = get(addr)
        check("never None, always one of the key's values",
              all(out[k] in U.ENUMS[k] for k in U.KEYS), out)
    check("the other preferences are still there", out["digest.enabled"] is True and "glp1.region" in out)


def put(values):
    conn = FakeConn()
    with fake_db(conn):
        try:
            out = P.set_preferences(P.PreferenceUpdate(values=values), user=USER)
            return 200, out, conn.stored
        except HTTPException as e:
            return e.status_code, e.detail, conn.stored


def test_put_takes_only_each_keys_values():
    for key, vals in U.ENUMS.items():
        check(f"{key} is in DEFAULTS and ENUM_KEYS", key in P.DEFAULTS and P.ENUM_KEYS.get(key) == vals)
        for v in vals:
            status, out, stored = put({key: v})
            check(f"{key}={v} accepted and read back", status == 200 and out[key] == v, (status, out))
        for bad in ("KG", "stone", "lbs", "F", "imperial", None, 1, True, ["kg"], "", "kg "):
            status, detail, stored = put({key: bad})
            check(f"{key}={bad!r} refused", status == 400 and stored == {}, (status, detail, stored))
    status, _, stored = put({"units.lifting": "st"})
    check("stone is body weight only, not lifting", status == 400 and stored == {}, status)
    status, _, stored = put({"units.height": "in"})
    check("height takes cm or ftin", status == 400, status)
    status, _, stored = put({"units.body_weight": "kg", "units.temperature": "fahrenheit"})
    check("one bad unit refuses the batch, before any write", status == 400 and stored == {}, (status, stored))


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
