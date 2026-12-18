#!/usr/bin/env python3
"""Apple Health uploads: the request-size cap, the per-person limits and the
per-item cap on deletions (HUD-25 security review).

No database: everything here is refused before a query would run.

`python backend/routers/test_apple_health_router.py`.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from backend.auth.dependencies import User, require_auth  # noqa: E402
from backend.middleware import rate_limit as RL  # noqa: E402
from backend.middleware.body_limit import BODY_LIMITS, BodyLimitMiddleware  # noqa: E402
from backend.routers import apple_health as R  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


UPLOADS = ["/api/apple-health/samples", "/api/apple-health/sleep",
           "/api/apple-health/daily-totals", "/api/apple-health/heart-rate"]


def _client():
    app = FastAPI()
    app.include_router(R.router)
    app.add_middleware(BodyLimitMiddleware)
    app.dependency_overrides[require_auth] = lambda: User(email="t@x", name="", picture="", user_id=424242)
    return TestClient(app, raise_server_exceptions=False)


def test_body_cap():
    cap = BODY_LIMITS["/api/apple-health/"]
    check("cap is about 5 MB", 4 * 2**20 <= cap <= 6 * 2**20, cap)
    c = _client()
    big = b"x" * (cap + 1)
    r = c.post("/api/apple-health/samples", content=big, headers={"Content-Type": "application/json"})
    check("a declared body over the cap is 413", r.status_code == 413, r.status_code)

    def chunks():
        for _ in range(6):
            yield b" " * (1024 * 1024)
    r = c.post("/api/apple-health/sleep", content=chunks(), headers={"Content-Type": "application/json"})
    check("a chunked body over the cap is 413", r.status_code == 413, r.status_code)
    r = c.post("/api/apple-health/samples", content=b"{", headers={"Content-Type": "application/json"})
    check("a small body is let through (to validation)", r.status_code == 422, r.status_code)


def test_main_installs_the_cap():
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")).read()
    check("main.py adds BodyLimitMiddleware", "app.add_middleware(BodyLimitMiddleware)" in src)


def test_per_person_limits():
    for path in UPLOADS:
        lim = RL.USER_LIMITS.get(("POST", path))
        check(f"{path} has a per-person limit", lim is not None)
        if lim:
            check(f"{path} allows a 90-day backfill (>=300/hour)",
                  lim.requests >= 300 and lim.window_seconds == 3600, str(lim))
    src = open(R.__file__).read()
    for path in UPLOADS:
        check(f"{path} route calls the limiter", f'_limited(user, "{path}")' in src)
    lim = RL.USER_LIMITS[("POST", "/api/apple-health/heart-rate")]
    uid = 9_999_001
    results = [RL.hit_user(uid, "POST", "/api/apple-health/heart-rate")[0] for _ in range(lim.requests + 1)]
    check("the limit refuses past its count", all(results[:-1]) and not results[-1])


def test_rate_limited_upload_is_429():
    c = _client()
    uid = 424242
    lim = RL.USER_LIMITS[("POST", "/api/apple-health/daily-totals")]
    for _ in range(lim.requests):
        RL.hit_user(uid, "POST", "/api/apple-health/daily-totals")
    r = c.post("/api/apple-health/daily-totals",
               json={"metric": "steps", "from_day": "2026-10-08", "to_day": "2026-10-09", "days": []})
    check("over the limit is 429 with Retry-After", r.status_code == 429 and "retry-after" in r.headers,
          r.status_code)


def test_deleted_items_are_capped():
    try:
        R.SamplesBody(deleted=["x" * 65])
        check("a 65-char deletion id is refused", False)
    except ValidationError:
        check("a 65-char deletion id is refused", True)
    try:
        R.SleepBody(deleted=["x" * 65])
        check("same for sleep", False)
    except ValidationError:
        check("same for sleep", True)
    check("a HealthKit UUID is accepted",
          R.SleepBody(deleted=["8F14E45F-CEEA-467A-9F06-2B0E2D3B6A11"]).deleted != [])


def test_vo2_test_type_is_a_closed_set():
    ok = R.Sample(uuid="u", metric="vo2_max", start=1.8e9, end=1.8e9, value=44, vo2_test_type="predicted_submax")
    check("a known test type is accepted", ok.vo2_test_type == "predicted_submax")
    try:
        R.Sample(uuid="u", metric="vo2_max", start=1.8e9, end=1.8e9, value=44, vo2_test_type="lab")
        check("an unknown test type is refused", False)
    except ValidationError:
        check("an unknown test type is refused", True)


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        print(t.__name__)
        try:
            t()
        except Exception as e:  # a crash is a failure, not a skip
            import traceback
            traceback.print_exc()
            failures.append(f"{t.__name__} raised {type(e).__name__}: {e}")
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print(f"\n{len(tests)}/{len(tests)} passed")


if __name__ == "__main__":
    _run()
