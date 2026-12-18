#!/usr/bin/env python3
"""Tests for supplement product image extraction, magic-byte validation, local
storage isolation, SSRF/IDNA guards, HTTP/2 103 stripping, route-level auth &
scoping, and habit streak calculation.

`python backend/services/test_supplement_images.py`.
"""

from __future__ import annotations

import asyncio
import io
import os
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import BackgroundTasks, HTTPException, UploadFile  # noqa: E402
from backend.auth.dependencies import User  # noqa: E402
from backend.services import safe_fetch  # noqa: E402
from backend.services import supplement_images as SI  # noqa: E402
from backend.routers import habits as habits_router  # noqa: E402
from backend.routers import supplements as supp_router  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def test_extract_candidates() -> None:
    print("\ntest_extract_candidates")

    # Thorne-style: no og:image at all, only JSON-LD Product.image
    thorne_html = """
    <html><head>
      <script type="application/ld+json">
        {"@context":"https://schema.org","@type":"Product","name":"Mag",
         "image":"https://d1vo8zfysxy97v.cloudfront.net/media/product/m204.webp"}
      </script>
    </head></html>
    """
    cands = SI.extract_candidate_image_urls(thorne_html, "https://www.thorne.com/products/dp/mag")
    check("JSON-LD Product string image extracted",
          cands == ["https://d1vo8zfysxy97v.cloudfront.net/media/product/m204.webp"], cands)

    # Healf-style: both JSON-LD Shopify CDN image and og:image cdn-cgi proxy -> JSON-LD comes first
    healf_html = """
    <html><head>
      <meta property="og:image" content="https://healf.com/cdn-cgi/image/w=1200/img.png?a=1&amp;b=2" />
      <script type="application/ld+json">
        {"@graph": [{"@type": ["Product"], "image": [{"@type": "ImageObject", "url": "https://cdn.shopify.com/files/prod.png"}]}]}
      </script>
    </head></html>
    """
    cands2 = SI.extract_candidate_image_urls(healf_html, "https://healf.com/products/foo")
    check("JSON-LD Product image prioritized before og:image and HTML entities unescaped",
          cands2 == [
              "https://cdn.shopify.com/files/prod.png",
              "https://healf.com/cdn-cgi/image/w=1200/img.png?a=1&b=2",
          ], cands2)

    # Relative + protocol-relative + twitter + image_src + data: ignored
    mixed_html = """
    <html><head>
      <meta property="og:image" content="data:image/png;base64,AAAA" />
      <meta content="//cdn.example.com/og.jpg" property="og:image:secure_url" />
      <meta name="twitter:image" content="/assets/tw.png" />
      <link rel="image_src" href="img/rel.webp" />
    </head></html>
    """
    cands3 = SI.extract_candidate_image_urls(mixed_html, "https://shop.example.com/item/1")
    check("normalizes protocol-relative, root-relative, relative URLs and drops data: URIs",
          cands3 == [
              "https://cdn.example.com/og.jpg",
              "https://shop.example.com/assets/tw.png",
              "https://shop.example.com/item/img/rel.webp",
          ], cands3)


def test_sniff_and_storage() -> None:
    print("\ntest_sniff_and_storage")

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    jpg = b"\xff\xd8\xff\xe0" + b"\x00" * 32
    gif = b"GIF89a" + b"\x00" * 32
    webp = b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 32
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    html = b"<!DOCTYPE html><html><body>404</body></html>"

    check("sniffs PNG", SI.sniff_image_bytes(png) == ("png", "image/png"))
    check("sniffs JPEG", SI.sniff_image_bytes(jpg) == ("jpg", "image/jpeg"))
    check("sniffs GIF", SI.sniff_image_bytes(gif) == ("gif", "image/gif"))
    check("sniffs WebP", SI.sniff_image_bytes(webp) == ("webp", "image/webp"))
    check("rejects SVG", SI.sniff_image_bytes(svg) is None)
    check("rejects HTML", SI.sniff_image_bytes(html) is None)
    check("rejects empty", SI.sniff_image_bytes(b"") is None)

    prev = os.environ.get("UPLOAD_DIR")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["UPLOAD_DIR"] = tmp
        try:
            url_a, fname_a = SI.save_image_bytes("alice@example.com", 42, png)
            check("returns owner-scoped supplement image URL",
                  url_a == f"/api/supplements/42/image/{fname_a}" and fname_a.endswith(".png"), url_a)

            resolved = SI.resolve_cached_file("alice@example.com", fname_a)
            check("owner resolves their cached file",
                  resolved is not None and resolved[0].read_bytes() == png and resolved[1] == "image/png")

            # Different user cannot resolve Alice's file
            check("different user cannot resolve Alice's cached file",
                  SI.resolve_cached_file("bob@example.com", fname_a) is None)

            # Symlink inside user's directory is refused before .resolve()
            secret = Path(tmp) / "secret.png"
            secret.write_bytes(png)
            link_name = "deadbeef" * 4 + ".png"
            (SI.supplement_images_dir("alice@example.com") / link_name).symlink_to(secret)
            check("refuses symlink in user image directory",
                  SI.resolve_cached_file("alice@example.com", link_name) is None)

            # Traversal and invalid filenames refused
            for bad in ("../secret.png", f"../{SI.user_hash('alice@example.com')}/supplement_images/{fname_a}",
                        "bad.svg", "short.png", "zzzzzzzzzzzzzzzz.png", ""):
                check(f"refuses invalid filename {bad!r}",
                      SI.resolve_cached_file("alice@example.com", bad) is None)

            # Oversized and non-image rejected
            try:
                SI.save_image_bytes("alice@example.com", 42, svg)
                svg_rejected = False
            except ValueError:
                svg_rejected = True
            check("save_image_bytes rejects SVG", svg_rejected)

            try:
                SI.save_image_bytes("alice@example.com", 42, b"\x89PNG\r\n\x1a\n" + b"0" * SI.MAX_IMAGE_BYTES)
                big_rejected = False
            except ValueError:
                big_rejected = True
            check("save_image_bytes rejects > 5 MiB", big_rejected)
        finally:
            if prev is None:
                os.environ.pop("UPLOAD_DIR", None)
            else:
                os.environ["UPLOAD_DIR"] = prev


def test_ssrf_idna_and_curl_behavior() -> None:
    print("\ntest_ssrf_idna_and_curl_behavior")

    for bad in (
        "http://127.0.0.1:8001/health",
        "http://localhost/secret",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://example.com:abc/",
        "http://example.com:99999/",
        "http://[invalid/",
    ):
        body, _final, status = SI.safe_curl_get(bad, max_bytes=1024, accept="*/*")
        check(f"SSRF/malformed guard refuses {bad}", body is None and status == 0, (body, status))

    # IDNA hostname normalizes to punycode so curl --resolve pins curl's DNS cache
    real_addr = safe_fetch._addresses
    seen_hosts: list[str] = []
    def fake_addr(host: str, port: int):
        seen_hosts.append(host)
        return ["93.184.216.34"]
    safe_fetch._addresses = fake_addr
    try:
        t = safe_fetch.check("https://bücher.example/item")
        check("IDNA host normalized to punycode in Target.url, host & resolve_arg",
              t.host == "xn--bcher-kva.example"
              and t.url == "https://xn--bcher-kva.example/item"
              and t.resolve_arg == "xn--bcher-kva.example:443:93.184.216.34"
              and seen_hosts == ["xn--bcher-kva.example"], (t, seen_hosts))

        t2 = safe_fetch.check("http://straße.example/x?a=1")
        check("IDNA deviation char 'ß' rewritten to matching ASCII in Target.url",
              t2.url == "http://strasse.example/x?a=1"
              and t2.host == "strasse.example"
              and t2.resolve_arg == "strasse.example:80:93.184.216.34", t2)

        try:
            safe_fetch.check("https://user:pass@example.com/")
            userinfo_refused = False
        except safe_fetch.UnsafeURL:
            userinfo_refused = True
        check("credentials in URL refused", userinfo_refused)
    finally:
        safe_fetch._addresses = real_addr

    # Mocked curl: verify hardening flags, HTTP/2 103 Early Hints stripping,
    # redirect SSRF refusal, multi-candidate fallback, and direct image URL.
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    real_run = subprocess.run
    safe_fetch._addresses = lambda host, port: (
        ["127.0.0.1"] if host == "internal.example" else ["93.184.216.34"]
    )
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(list(cmd))
        url = cmd[-1]
        if url == "https://shop.example/early-hints":
            out = (
                b"HTTP/2 103\r\nLink: </a.css>; rel=preload\r\n\r\n"
                b"HTTP/2 200\r\nContent-Type: image/png\r\n\r\n" + png
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr=b"")
        if url == "https://shop.example/redir-private":
            out = b"HTTP/1.1 302 Found\r\nLocation: http://internal.example/secret\r\n\r\n"
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr=b"")
        if url == "https://shop.example/fallback-page":
            html = (
                b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n"
                b'<meta property="og:image" content="https://cdn.example/broken.png">'
                b'<meta name="twitter:image" content="https://cdn.example/good.png">'
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=html, stderr=b"")
        if url == "https://cdn.example/broken.png":
            return subprocess.CompletedProcess(cmd, 0, stdout=b"HTTP/1.1 404 Not Found\r\n\r\nmissing", stderr=b"")
        if url == "https://cdn.example/good.png":
            return subprocess.CompletedProcess(cmd, 0, stdout=b"HTTP/2 200\r\n\r\n" + png, stderr=b"")
        return subprocess.CompletedProcess(cmd, 22, stdout=b"", stderr=b"err")

    prev_dir = os.environ.get("UPLOAD_DIR")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["UPLOAD_DIR"] = tmp
        subprocess.run = fake_run
        try:
            body, _u, st = SI.safe_curl_get("https://shop.example/early-hints", max_bytes=4096, accept="image/*")
            check("strips HTTP/2 103 Early Hints and returns 200 PNG body",
                  st == 200 and body == png, (st, body[:16] if body else None))
            cmd0 = seen_cmds[0]
            check("curl command passes hardening flags (-g, --proto, --noproxy, --)",
                  "-g" in cmd0 and "--proto" in cmd0 and "--proto-redir" in cmd0
                  and "--noproxy" in cmd0 and "--" in cmd0 and cmd0[-2] == "--", cmd0)

            b_priv, _, st_priv = SI.safe_curl_get("https://shop.example/redir-private", max_bytes=4096, accept="*/*")
            check("refuses redirect to private IP", b_priv is None and st_priv == 0, (b_priv, st_priv))

            cached_direct = SI.fetch_and_cache_from_url("a@example.com", 7, "https://shop.example/early-hints")
            check("direct image URL is cached locally",
                  bool(cached_direct and cached_direct.startswith("/api/supplements/7/image/")), cached_direct)

            cached_fb = SI.fetch_and_cache_from_url("a@example.com", 8, "https://shop.example/fallback-page")
            check("falls back past 404 og:image to working twitter:image",
                  bool(cached_fb and cached_fb.startswith("/api/supplements/8/image/")), cached_fb)
        finally:
            subprocess.run = real_run
            safe_fetch._addresses = real_addr
            if prev_dir is None:
                os.environ.pop("UPLOAD_DIR", None)
            else:
                os.environ["UPLOAD_DIR"] = prev_dir


def test_streaks_daily_and_specific_days() -> None:
    print("\ntest_streaks_daily_and_specific_days")
    calc = habits_router.calculate_streak_from_completions

    check("empty completions give 0, 0", calc({}, "daily", 1, None, 1, today=date(2026, 2, 10)) == (0, 0))

    # Gap of 30 days: best streak must be 1, not 2
    cur, best = calc({date(2026, 1, 1): 1, date(2026, 2, 1): 1}, "daily", 1, None, 1, today=date(2026, 2, 10))
    check("gapped completions have best_streak=1", (cur, best) == (0, 1), (cur, best))

    # Partial count (1 < target_count=2) breaks streak; today-incomplete preserves yesterday's streak
    cur2, best2 = calc({
        date(2026, 1, 10): 2,
        date(2026, 1, 11): 1,  # below target_count=2
        date(2026, 1, 12): 2,
        date(2026, 1, 13): 2,
        date(2026, 2, 8): 2,
        date(2026, 2, 9): 2,   # yesterday complete, today incomplete
    }, "daily", 1, None, 2, today=date(2026, 2, 10))
    check("target_count>1 breaks on partial day and preserves yesterday's current streak",
          (cur2, best2) == (2, 2), (cur2, best2))

    # specific_days (Mon/Wed/Fri = 0,2,4): 3 scheduled days hit in Jan, then missed -> current=0, best=3
    cur3, best3 = calc({
        date(2026, 1, 5): 1,  # Mon
        date(2026, 1, 7): 1,  # Wed
        date(2026, 1, 9): 1,  # Fri
    }, "specific_days", 1, "0,2,4", 1, today=date(2026, 2, 10))
    check("specific_days computes historical best_streak even when current_streak is 0",
          (cur3, best3) == (0, 3), (cur3, best3))


class _SqlitePgConn:
    """Thin SQLite adapter supporting `%s` placeholders & dict rows for route unit tests."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def execute(self, sql: str, params=()):
        q = sql.replace("%s", "?").replace(" FOR UPDATE", "")
        converted = tuple(
            p.isoformat() if isinstance(p, (date, datetime)) else p
            for p in (params or ())
        )
        return self._db.execute(q, converted)

    def commit(self) -> None:
        self._db.commit()

    def rollback(self) -> None:
        self._db.rollback()


def _status_of(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
        return None
    except HTTPException as e:
        return e.status_code


def test_routes_habits_and_supplement_images() -> None:
    print("\ntest_routes_habits_and_supplement_images")

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE habits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            description TEXT,
            color TEXT DEFAULT '#4F46E5',
            icon TEXT DEFAULT '✓',
            frequency_type TEXT DEFAULT 'daily',
            frequency_value INTEGER DEFAULT 1,
            frequency_days TEXT,
            target_count INTEGER DEFAULT 1,
            position INTEGER DEFAULT 0,
            created_at TEXT DEFAULT '2024-01-01T00:00:00',
            archived_at TEXT
        );
        CREATE TABLE habit_completions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            habit_id INTEGER NOT NULL,
            completion_date TEXT NOT NULL,
            completed_count INTEGER DEFAULT 1,
            notes TEXT,
            UNIQUE(habit_id, completion_date)
        );
        CREATE TABLE supplement_definitions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'supplement',
            category TEXT,
            info_url TEXT,
            image_url TEXT,
            notes TEXT,
            active_ingredients TEXT,
            target_biomarkers TEXT,
            position INTEGER DEFAULT 0,
            created_at TEXT DEFAULT '2026-01-01T00:00:00',
            updated_at TEXT DEFAULT '2026-01-01T00:00:00',
            archived_at TEXT
        );
        CREATE TABLE supplement_periods (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            definition_id INTEGER NOT NULL,
            brand TEXT,
            morning_dose TEXT,
            evening_dose TEXT,
            notes TEXT,
            start_date TEXT,
            end_date TEXT,
            morning_amount REAL,
            evening_amount REAL,
            dose_unit TEXT,
            form TEXT,
            frequency TEXT,
            end_reason TEXT,
            created_at TEXT DEFAULT '2026-01-01T00:00:00'
        );
    """)

    # Seed habits for user A (1) and user B (2), including completions > 365 days ago
    db.execute("INSERT INTO habits (id, user_id, name, frequency_type) VALUES (10, 1, 'Meditate', 'daily')")
    db.execute("INSERT INTO habits (id, user_id, name, frequency_type, archived_at) VALUES (11, 1, 'Old', 'daily', '2025-05-01T00:00:00')")
    for d in ("2024-06-01", "2024-06-02", "2024-06-03", "2024-06-04", "2026-11-20", "2026-11-21"):
        db.execute("INSERT INTO habit_completions (habit_id, completion_date, completed_count) VALUES (10, ?, 1)", (d,))

    # Seed supplements for user A (1) and user B (2)
    db.execute("INSERT INTO supplement_definitions (id, user_id, name, info_url) VALUES (20, 1, 'Mag', 'https://shop.example/mag')")
    db.execute("INSERT INTO supplement_definitions (id, user_id, name, info_url) VALUES (21, 1, 'Zinc', NULL)")
    db.execute("INSERT INTO supplement_periods (definition_id, brand) VALUES (20, 'Thorne')")
    db.execute("INSERT INTO supplement_periods (definition_id, brand) VALUES (21, 'Thorne')")
    db.commit()

    # Custom adapter that converts ISO date strings back into date objects on read
    class _DateRow(dict):
        pass

    class _HabitConn(_SqlitePgConn):
        def execute(self, sql: str, params=()):
            cur = super().execute(sql, params)
            class _WrapCur:
                def __init__(self, inner):
                    self._inner = inner
                def _convert(self, row):
                    if row is None:
                        return None
                    d = _DateRow(row)
                    for k in ("completion_date", "start_date", "end_date"):
                        if isinstance(d.get(k), str) and len(d[k]) == 10:
                            d[k] = date.fromisoformat(d[k])
                    for k in ("created_at", "archived_at"):
                        if isinstance(d.get(k), str) and "T" in d[k]:
                            d[k] = datetime.fromisoformat(d[k])
                    return d
                def fetchone(self):
                    return self._convert(self._inner.fetchone())
                def fetchall(self):
                    return [self._convert(r) for r in self._inner.fetchall()]
            return _WrapCur(cur)

    @contextmanager
    def fake_db():
        yield _HabitConn(db)

    user_a = User(email="alice@example.com", name="Alice", picture="", user_id=1)
    user_b = User(email="bob@example.com", name="Bob", picture="", user_id=2)

    orig_h_db = habits_router.get_db_context
    orig_h_today = habits_router.today_for
    orig_s_db = supp_router.get_db_context
    orig_s_fetch = supp_router._fetch_supplement
    orig_s_cache = supp_router._fetch_and_cache_for_supplement
    orig_upload_dir = os.environ.get("UPLOAD_DIR")

    def fake_fetch_supp(conn, def_id: int, user_id: int):
        r = conn.execute(
            "SELECT d.*, p.id AS period_id, p.brand, p.morning_dose, p.evening_dose, "
            "p.start_date, p.end_date, p.morning_amount, p.evening_amount, p.dose_unit, "
            "p.form, p.frequency, 1 AS period_count "
            "FROM supplement_definitions d LEFT JOIN supplement_periods p ON p.definition_id = d.id "
            "WHERE d.id = %s AND d.user_id = %s",
            (def_id, user_id),
        ).fetchone()
        return r

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["UPLOAD_DIR"] = tmp
        habits_router.get_db_context = fake_db
        habits_router.today_for = lambda conn, uid: date(2026, 11, 22)
        supp_router.get_db_context = fake_db
        supp_router._fetch_supplement = fake_fetch_supp
        try:
            # --- Habits route tests ---
            h = habits_router.get_habit(10, user=user_a)
            check("GET /api/habits/{id} computes full-history best_streak > 365d ago",
                  h.id == 10 and h.current_streak == 2 and h.best_streak == 4, h)
            check("GET /api/habits/{id} allows reading archived habit",
                  habits_router.get_habit(11, user=user_a).archived_at is not None)
            check("GET /api/habits/{id} returns 404 for another user",
                  _status_of(habits_router.get_habit, 10, user=user_b) == 404)

            c_default = habits_router.get_completions(10, user=user_a)
            c_all = habits_router.get_completions(10, all=True, user=user_a)
            c_bounded = habits_router.get_completions(10, start_date="2026-11-01", all=True, user=user_a)
            check("GET completions default returns 90d (2 rows), all=true returns full history (6 rows)",
                  len(c_default) == 2 and len(c_all) == 6 and len(c_bounded) == 2,
                  (len(c_default), len(c_all), len(c_bounded)))
            check("GET completions?all=true returns 404 for another user",
                  _status_of(habits_router.get_completions, 10, all=True, user=user_b) == 404)

            # --- Supplement image route tests ---
            png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
            up = UploadFile(filename="mag.png", file=io.BytesIO(png))
            resp = asyncio.run(supp_router.upload_supplement_image(20, file=up, user=user_a))
            fname = resp.image_url.rsplit("/", 1)[-1]
            check("POST /api/supplements/{id}/image stores and returns local URL",
                  resp.image_url == f"/api/supplements/20/image/{fname}", resp.image_url)

            # Owner GET succeeds with strict cache & nosniff headers
            file_resp = supp_router.get_supplement_image(20, fname, user=user_a)
            check("GET image succeeds for owner with Cache-Control and nosniff",
                  file_resp.media_type == "image/png"
                  and file_resp.headers.get("x-content-type-options") == "nosniff"
                  and "private" in (file_resp.headers.get("cache-control") or ""), file_resp.headers)

            # Cross-user GET -> 404
            check("GET image returns 404 for another user",
                  _status_of(supp_router.get_supplement_image, 20, fname, user=user_b) == 404)
            # Same user, wrong supplement id -> 404
            check("GET image returns 404 for same user's other supplement id",
                  _status_of(supp_router.get_supplement_image, 21, fname, user=user_a) == 404)

            # Upload validations: empty -> 400, SVG -> 415, >5 MiB -> 413, cross-user -> 404
            check("POST image empty -> 400",
                  _status_of(lambda: asyncio.run(supp_router.upload_supplement_image(
                      20, file=UploadFile(filename="e.png", file=io.BytesIO(b"")), user=user_a))) == 400)
            check("POST image SVG -> 415",
                  _status_of(lambda: asyncio.run(supp_router.upload_supplement_image(
                      20, file=UploadFile(filename="x.svg", file=io.BytesIO(b"<svg></svg>" + b" " * 16)), user=user_a))) == 415)
            check("POST image >5MB -> 413",
                  _status_of(lambda: asyncio.run(supp_router.upload_supplement_image(
                      20, file=UploadFile(filename="big.png", file=io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"0" * SI.MAX_IMAGE_BYTES)), user=user_a))) == 413)
            check("POST image cross-user -> 404",
                  _status_of(lambda: asyncio.run(supp_router.upload_supplement_image(
                      20, file=UploadFile(filename="a.png", file=io.BytesIO(png)), user=user_b))) == 404)

            # PUT changing info_url preserves existing locally cached photo even when scrape returns None
            supp_router._fetch_and_cache_for_supplement = lambda email, sid, url: None
            updated = supp_router.update_supplement(
                20, supp_router.SupplementUpdate(info_url="https://blocked.example/mag"),
                BackgroundTasks(), user=user_a,
            )
            check("PUT changing info_url preserves locally uploaded photo",
                  updated.image_url == resp.image_url, updated.image_url)

            # Refresh image endpoint: no URL -> 422, failed scrape -> 422, cross-user -> 404, success updates DB
            check("POST refresh-image with no info_url -> 422",
                  _status_of(supp_router.refresh_supplement_image, 21, None, user=user_a) == 422)
            check("POST refresh-image failed scrape -> 422",
                  _status_of(supp_router.refresh_supplement_image, 20, None, user=user_a) == 422)
            check("POST refresh-image cross-user -> 404",
                  _status_of(supp_router.refresh_supplement_image, 20, None, user=user_b) == 404)

            jpg = b"\xff\xd8\xff\xe0" + b"\x00" * 32
            new_url, new_fname = SI.save_image_bytes(user_a.email, 20, jpg)
            supp_router._fetch_and_cache_for_supplement = lambda email, sid, url: new_url
            refreshed = supp_router.refresh_supplement_image(
                20, supp_router.RefreshImageRequest(url="https://shop.example/override"), user=user_a,
            )
            check("POST refresh-image updates image_url and invalidates old filename",
                  refreshed.image_url == new_url
                  and _status_of(supp_router.get_supplement_image, 20, fname, user=user_a) == 404
                  and supp_router.get_supplement_image(20, new_fname, user=user_a).media_type == "image/jpeg",
                  refreshed.image_url)
        finally:
            habits_router.get_db_context = orig_h_db
            habits_router.today_for = orig_h_today
            supp_router.get_db_context = orig_s_db
            supp_router._fetch_supplement = orig_s_fetch
            supp_router._fetch_and_cache_for_supplement = orig_s_cache
            if orig_upload_dir is None:
                os.environ.pop("UPLOAD_DIR", None)
            else:
                os.environ["UPLOAD_DIR"] = orig_upload_dir


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print()
    if failures:
        print(f"FAILED: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
