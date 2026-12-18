#!/usr/bin/env python3
"""services/time_zones.py (HUD-320): the browser's reported zone is kept for
cron, and read first.

    .venv/bin/python backend/services/test_time_zones.py
"""

from __future__ import annotations

import inspect
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import time_zones as TZ  # noqa: E402
from backend.utils import request_tz as RT  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


class _Cur:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class _DB:
    def __init__(self, stored=None, fix=False):
        self.stored, self.writes, self.commits, self.fix = stored, [], 0, fix

    @contextmanager
    def ctx(self):
        yield self

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        if q.startswith("INSERT INTO user_time_zones"):
            assert "updated_at = now()" in q
            self.writes.append(params)
            return _Cur(None)
        if q.startswith("SELECT tz FROM user_time_zones"):
            return _Cur({"tz": self.stored} if self.stored else None)
        if q.startswith("SELECT lat, lon, ts_utc FROM location_fixes"):
            return _Cur({"lat": 40.71, "lon": -74.0, "ts_utc": params[1] - timedelta(hours=1)} if self.fix else None)
        if q.startswith("SELECT ts_utc FROM location_fixes"):
            return _Cur({"ts_utc": params[1] - timedelta(hours=1)} if self.fix else None)
        if q.startswith("SELECT tz, updated_at FROM user_time_zones"):
            return _Cur(None)
        if q.startswith("SELECT primary_tz, tz_source FROM location_days"):
            return _Cur(None)
        if "SAVEPOINT" in q:
            return _Cur(None)
        if q.startswith("SELECT primary_tz FROM location_days"):
            return _Cur(None)
        raise AssertionError(q)

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


@contextmanager
def header(tz):
    token = RT._request_tz.set(tz)
    try:
        yield
    finally:
        RT._request_tz.reset(token)


def test_remember_writes_on_change_only():
    TZ._seen.clear()
    db = _DB()
    with header(None):
        check("no header: nothing stored", TZ.remember_request_zone(5, get_conn=db.ctx) is False and not db.writes)
    with header("America/Los_Angeles"):
        check("first sight: stored", TZ.remember_request_zone(5, get_conn=db.ctx) is True
              and db.writes == [(5, "America/Los_Angeles")] and db.commits == 1, db.writes)
        TZ.remember_request_zone(5, get_conn=db.ctx)
        check("the same zone again: no database call", len(db.writes) == 1)
    with header("Europe/Paris"):
        TZ.remember_request_zone(5, get_conn=db.ctx)
        check("a new zone: written", db.writes[-1] == (5, "Europe/Paris"))

    @contextmanager
    def broken():
        raise RuntimeError("db down")
        yield  # noqa
    with header("Asia/Tokyo"):
        check("a failure is False, never an exception", TZ.remember_request_zone(6, get_conn=broken) is False)


def test_prompt_zone_order():
    now = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
    check("the stored browser zone first, even with a fix elsewhere",
          TZ.prompt_zone(_DB("America/Los_Angeles", fix=True), 1, now) == "America/Los_Angeles")
    check("a junk stored value is ignored", TZ.prompt_zone(_DB("../../etc", fix=False), 1, now) == "Europe/London")
    from backend.services import location as L
    saved = L.timezone_at
    L.timezone_at = lambda lat, lon: "America/New_York"    # the shapefile lookup, stubbed
    try:
        check("no stored zone: the latest fix", TZ.prompt_zone(_DB(None, fix=True), 1, now) == "America/New_York")
    finally:
        L.timezone_at = saved
    check("nothing at all: London, last", TZ.prompt_zone(_DB(None, fix=False), 1, now) == "Europe/London")


def test_routes_store_it():
    """Where a person sets or reads their reminder, and where a device
    registers for push, the zone is kept."""
    from backend.routers import gratitude, preferences, push
    for fn in (gratitude.get_today, preferences.get_preferences, push.register_token, push.web_push_subscribe):
        check(f"{fn.__module__}.{fn.__name__} stores the zone", "remember_request_zone(user.user_id)" in inspect.getsource(fn))


def _run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                check(f"{name} raised", False, repr(e))
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
