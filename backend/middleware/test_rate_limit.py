"""The expensive routes stop answering one caller who will not stop asking.

Security audit III, finding 4: there was no rate limiting anywhere. These are
the routes where a single caller costs something real per request — an
outbound call to Google, a row written from the open internet, a background
sync, a 15-second curl.

`python backend/middleware/test_rate_limit.py`.
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.middleware.rate_limit import (  # noqa: E402
    LIMITS, PREFIX_LIMITS, USER_LIMITS, Limit, _Counter, caller_key, hit_user, limit_for)


class _Client:
    def __init__(self, host): self.host = host


class _Request:
    def __init__(self, host): self.client = _Client(host)


def test_a_caller_is_allowed_up_to_the_limit_then_refused():
    c = _Counter()
    limit = Limit(3, 60)
    key = ("1.2.3.4", "/api/books/lookup")
    assert [c.hit(key, limit)[0] for _ in range(3)] == [True, True, True]
    allowed, retry = c.hit(key, limit)
    assert allowed is False
    assert 0 < retry <= 60, retry


def test_callers_are_counted_separately():
    c = _Counter()
    limit = Limit(1, 60)
    assert c.hit(("1.1.1.1", "/x"), limit)[0] is True
    assert c.hit(("2.2.2.2", "/x"), limit)[0] is True   # a different caller
    assert c.hit(("1.1.1.1", "/x"), limit)[0] is False  # the first, again


def test_routes_are_counted_separately():
    c = _Counter()
    limit = Limit(1, 60)
    assert c.hit(("1.1.1.1", "/a"), limit)[0] is True
    assert c.hit(("1.1.1.1", "/b"), limit)[0] is True


def test_the_window_reopens():
    c = _Counter()
    limit = Limit(1, 1)          # one per second, so this test can be quick
    key = ("1.1.1.1", "/x")
    assert c.hit(key, limit)[0] is True
    assert c.hit(key, limit)[0] is False
    time.sleep(1.05)
    assert c.hit(key, limit)[0] is True, "the window never reopened"


def test_the_counter_does_not_grow_without_bound():
    c = _Counter()
    limit = Limit(100, 60)
    for i in range(500):
        c.hit((f"10.0.0.{i}", "/x"), limit)
    before = len(c._hits)
    c._sweep(time.monotonic() + 4000)   # every window long over
    assert before == 500 and len(c._hits) == 0, (before, len(c._hits))


def test_the_caller_is_the_resolved_client_not_a_header():
    """uvicorn resolves X-Forwarded-For already; re-reading it lets a caller
    choose their own bucket and walk straight past the limit."""
    assert caller_key(_Request("203.0.113.9")) == "203.0.113.9"
    assert caller_key(_Request(None)) == "unknown"


def test_the_routes_that_cost_something_are_covered():
    for route in (("POST", "/api/auth/mobile/token"),
                  ("POST", "/api/auth/oauth/register"),
                  ("POST", "/api/auth/oauth/token"),
                  ("POST", "/api/oura/webhook"),
                  ("POST", "/api/books/lookup")):
        assert route in LIMITS, route
    # Registration writes a row for anyone on the internet; it gets the
    # tightest window of the five.
    assert LIMITS[("POST", "/api/auth/oauth/register")].window_seconds == 3600


def test_blood_test_upload_is_limited_per_address_and_per_person():
    route = ("POST", "/api/upload/blood-test")
    assert route in LIMITS, route
    assert USER_LIMITS[route] == Limit(10, 3600), USER_LIMITS.get(route)
    # Person 9001 gets ten; person 9002 is counted separately.
    results = [hit_user(9001, *route)[0] for _ in range(11)]
    assert results == [True] * 10 + [False], results
    assert hit_user(9002, *route)[0] is True
    # A route without a per-person limit is never refused by it.
    assert hit_user(9001, "POST", "/api/nothing") == (True, 0)


def test_exact_entries_still_match_exactly():
    """HUD-30 added prefix limits; the exact table must not have become a
    prefix table along the way. A path that merely starts with a limited one,
    or the same path under another method, is not limited by it."""
    limit, bucket = limit_for("POST", "/api/books/lookup")
    assert limit == LIMITS[("POST", "/api/books/lookup")] and bucket == "/api/books/lookup"
    assert limit_for("POST", "/api/books/lookup/extra") == (None, "/api/books/lookup/extra")
    assert limit_for("GET", "/api/books/lookup") == (None, "/api/books/lookup")
    assert limit_for("GET", "/api/blood/trends") == (None, "/api/blood/trends")
    for (method, path), lim in LIMITS.items():
        assert limit_for(method, path) == (lim, path), (method, path)


def test_the_demo_prefix_is_limited_per_address_as_one_bucket():
    """D-13: every route under /api/demo/ counts against one per-address
    budget of 600 a minute, whatever the method or the resource."""
    assert ("/api/demo/", Limit(600, 60)) in PREFIX_LIMITS
    for method, path in (("GET", "/api/demo/daily"), ("GET", "/api/demo/blood/trends"),
                         ("HEAD", "/api/demo/profile"), ("POST", "/api/demo/anything")):
        assert limit_for(method, path) == (Limit(600, 60), "/api/demo/"), (method, path)
    # Not a prefix match: /api/demofoo is not under /api/demo/.
    assert limit_for("GET", "/api/demofoo") == (None, "/api/demofoo")

    c = _Counter()
    lim, bucket = limit_for("GET", "/api/demo/daily")
    results = [c.hit(("198.51.100.7", bucket), lim)[0] for _ in range(600)]
    assert all(results)
    # The 601st, on a different demo resource, is refused: one bucket.
    lim2, bucket2 = limit_for("GET", "/api/demo/pgx")
    assert c.hit(("198.51.100.7", bucket2), lim2)[0] is False
    assert c.hit(("198.51.100.8", bucket2), lim2)[0] is True


def _run():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
