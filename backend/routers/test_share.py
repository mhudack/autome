#!/usr/bin/env python3
"""Shareable biological-age card (HUD-41). Synthetic data only.

`python backend/routers/test_share.py`. No database: statements go to a fake
that records them and answers what each test sets up.
"""

import contextlib
import io
import json
import os
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# This directory holds routers/mcp.py, which would shadow the `mcp` package the
# app imports once we load backend.main; run-as-script puts it first on the path.
sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != os.path.dirname(os.path.abspath(__file__))]
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import HTTPException  # noqa: E402

from backend.auth.dependencies import User  # noqa: E402
from backend.middleware import log_redaction  # noqa: E402
from backend.routers import share as S  # noqa: E402
from backend.services import bio_age_card as C  # noqa: E402

NOW = datetime.now(timezone.utc)
failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class Conn:
    def __init__(self, answers=None):
        self.sql = []
        self.answers = list(answers or [])

    def execute(self, sql, params=()):
        self.sql.append((" ".join(sql.split()), tuple(params or ())))
        a = self.answers.pop(0) if self.answers else None

        class R:
            def fetchone(_):
                return a[0] if isinstance(a, list) and a else (None if isinstance(a, list) else a)

            def fetchall(_):
                return a if isinstance(a, list) else ([] if a is None else [a])
        return R()

    def commit(self):
        pass


def using(conn):
    @contextlib.contextmanager
    def ctx():
        yield conn
    S.get_db_context = ctx


USER = User(email="synthetic@example.com", name="Synthetic Person", picture=None, user_id=7)
ROWS = [{"as_of_date": f"202{i}-03-0{i + 1}", "phenoage": 40.0 + i * 0.44, "chronological_age": 44.0 + i,
         "delta": -4.0, "markers": {"crp": 1.0}, "used_markers": "x"} for i in range(1, 4)]
POINTS = C.snapshot_points(ROWS)
TOKEN = C.new_token()


def card_row(code="ABCD2345", redeemed=None, expires=None, name="Synthetic Person"):
    return {"token": TOKEN, "invite_code": code, "points": POINTS, "created_at": NOW, "name": name,
            "i_created": NOW - timedelta(days=1), "i_expires": expires or NOW + timedelta(days=20),
            "i_revoked": None, "i_redeemed": redeemed}


def raises(fn, status):
    try:
        fn()
    except HTTPException as e:
        return e.status_code == status
    return False


def test_token_and_snapshot():
    check("token is long and urlsafe", len(TOKEN) >= 22 and C.valid_token(TOKEN))
    for bad in ("", None, "short", "a" * 21, "a" * 65, TOKEN + "<", "../" + TOKEN, TOKEN[:-1] + "\n", TOKEN[:-1] + " "):
        check(f"rejects {bad!r}", not C.valid_token(bad))
    check("points keep three fields, rounded",
          all(set(p) == {"date", "phenoage", "chronological_age"} for p in POINTS)
          and POINTS[0]["phenoage"] == 40.0 and POINTS[1]["phenoage"] == 41.0 and POINTS[0]["date"] == "2021-03-02")
    many = [{"as_of_date": f"2020-01-{d:02d}", "phenoage": 40, "chronological_age": 44} for d in range(1, 29)]
    check("capped at 24 newest", len(C.snapshot_points(many)) == 24 and C.snapshot_points(many)[-1]["date"].endswith("28"))
    extra = C.clean_points([{"date": "2021-03-02", "phenoage": 41.4, "chronological_age": 45, "crp": 9.9,
                             "markers": {"a": 1}, "user_id": 7, "email": "x@example.com"}, "junk", 5])
    check("clean_points drops extra keys and non-dicts",
          extra == [{"date": "2021-03-02", "phenoage": 41.0, "chronological_age": 45.0}], extra)
    check("junk rows are dropped", C.snapshot_points([{"as_of_date": "x", "phenoage": 1, "chronological_age": 2},
                                                     {"as_of_date": "2020-01-01", "phenoage": None, "chronological_age": 2}]) == [])


def test_escape_and_meta():
    check("esc covers quotes and angle brackets",
          C.esc('"><script>x</script>') == "&quot;&gt;&lt;script&gt;x&lt;/script&gt;")
    html = C.inject_meta("<html><head><title>App</title></head><body></body></html>", TOKEN, POINTS)
    check("tags injected", 'property="og:title"' in html and 'name="twitter:card" content="summary_large_image"' in html)
    check("og:image is absolute to the card image",
          f'content="https://example.com/s/{TOKEN}/image.png"' in html)
    check("description carries only the headline", "Estimated biological age (PhenoAge) 41 · Age 47" in html, html)
    check("old title replaced", "<title>App</title>" not in html)
    evil = C.meta_tags('x"><script>alert(1)</script>', POINTS)
    check("a hostile token cannot break out", "<script>" not in evil and "&lt;script&gt;" in evil)
    for leak in ("synthetic@example.com", "Synthetic", "crp", '"7"'):
        check(f"no {leak} in meta", leak not in html)


def test_png():
    from PIL import Image
    for pts in (POINTS, POINTS[:1], []):
        im = Image.open(io.BytesIO(C.render_png(pts)))
        check(f"png {len(pts)} points is 1200x630", im.format == "PNG" and im.size == (1200, 630), im.size)
        colors = im.convert("L").getcolors(maxcolors=1 << 20)
        light = sum(n for n, v in colors if v > 128)
        check(f"png {len(pts)} points has drawn pixels", light > 500, light)
    one = Image.open(io.BytesIO(C.render_png(POINTS[:1]))).convert("L")
    many = Image.open(io.BytesIO(C.render_png(POINTS))).convert("L")
    check("a single point draws less than a trend",
          sum(1 for v in one.getdata() if v > 128) < sum(1 for v in many.getdata() if v > 128))
    check("single point headline states its basis",
          C.headline(POINTS[:1]).endswith("Based on a blood panel from Mar 2021") and C.basis(POINTS) is None)
    check("month-year", C.month_year("2023-11-05") == "Nov 2023")


def test_create():
    conn = Conn([{"n": 0}, ROWS, {"code": "ABCD2345"}, {"created_at": NOW}])
    using(conn)
    out = S.create_card(S.CreateBody(include_invite=True), USER)
    check("returns token, url, image_url", C.valid_token(out["token"])
          and out["url"] == f"https://example.com/s/{out['token']}" and out["image_url"].endswith("/image.png"))
    check("invite attached", out["has_invite"] is True)
    ins = [p for s, p in conn.sql if s.startswith("INSERT INTO bio_age_cards")][0]
    check("insert is for this user with the code", ins[1] == 7 and ins[2] == "ABCD2345")
    stored = json.loads(ins[3])
    check("snapshot has no raw labs", all(set(p) == {"date", "phenoage", "chronological_age"} for p in stored)
          and "crp" not in ins[3])
    sel = [s for s, _ in conn.sql if "FROM invite_codes" in s][0]
    check("invite pick is own, unused, unexpired", "inviter_user_id = %s" in sel and "redeemed_at IS NULL" in sel
          and "revoked_at IS NULL" in sel and "expires_at > now()" in sel)

    conn = Conn([{"n": 0}, ROWS, None, {"created_at": NOW}])
    using(conn)
    check("no unused code: card without invite", S.create_card(S.CreateBody(include_invite=True), USER)["has_invite"] is False)

    conn = Conn([{"n": 0}, ROWS, {"created_at": NOW}])
    using(conn)
    S.create_card(S.CreateBody(include_invite=False), USER)
    check("include_invite false never looks up codes", not any("invite_codes" in s for s, _ in conn.sql))

    cnt = [(q, p) for q, p in conn.sql if "count(*)" in q][0]
    check("cap counts this user's live cards", "user_id = %s" in cnt[0] and "revoked_at IS NULL" in cnt[0] and cnt[1] == (7,))
    hist = [(q, p) for q, p in conn.sql if "FROM phenoage_results" in q][0]
    check("history is this user's, median-CRP value preferred",
          "user_id = %s" in hist[0] and hist[1] == (7,) and "COALESCE(phenoage_median_crp, phenoage)" in hist[0])
    using(Conn([{"n": 5}]))
    check("cap enforced", raises(lambda: S.create_card(S.CreateBody(), USER), 409))
    using(Conn([{"n": 0}, []]))
    check("no result yet refused", raises(lambda: S.create_card(S.CreateBody(), USER), 409))


def test_revoke_owner_only():
    conn = Conn([{"token": TOKEN}])
    using(conn)
    S.revoke_card(TOKEN, USER)
    s, p = conn.sql[0]
    check("revoke is scoped to the owner", "user_id = %s" in s and "revoked_at IS NULL" in s and p == (TOKEN, 7))
    check("revoke sets revoked_at", s.startswith("UPDATE bio_age_cards SET revoked_at = now()"))
    using(Conn([None]))
    check("someone else's card is 404", raises(lambda: S.revoke_card(TOKEN, User(email="o@example.com", name="O", picture=None, user_id=8)), 404))
    conn = Conn()
    using(conn)
    check("malformed token is 404 with no query", raises(lambda: S.revoke_card("bad", USER), 404) and not conn.sql)


def test_list():
    conn = Conn([[{"token": TOKEN, "invite_code": None, "points": POINTS, "created_at": NOW}]])
    using(conn)
    out = S.my_cards(USER)
    q, p = conn.sql[0]
    check("list is this user's live cards", "user_id = %s" in q and "revoked_at IS NULL" in q and p == (7,))
    check("list shape", out["cards"][0]["latest"] == {"phenoage": 41.0, "chronological_age": 47.0}
          and out["cards"][0]["has_invite"] is False)


def test_public():
    conn = Conn()
    using(conn)
    check("malformed token: no database touch", S._live_card("nope") is None and not conn.sql)
    using(Conn([None]))
    check("revoked/unknown JSON 404", raises(lambda: S.public_card(TOKEN), 404))
    using(Conn([None]))
    r = S.card_page(TOKEN)
    check("revoked page is plain index with 404, no tags", r.status_code == 404 and b"og:title" not in r.body)
    using(Conn([None]))
    check("revoked image 404", raises(lambda: S.card_image(TOKEN), 404))

    conn = Conn([card_row()])
    using(conn)
    resp = S.public_card(TOKEN)
    body = json.loads(resp.body)
    q, p = conn.sql[0]
    check("lookup excludes revoked and binds the token", "c.revoked_at IS NULL" in q and p == (TOKEN,))
    check("JSON headers", resp.headers["x-robots-tag"] == "noindex, nofollow"
          and resp.headers["referrer-policy"] == "no-referrer" and "no-store" in resp.headers["cache-control"])
    check("contract keys", set(body) == {"points", "latest", "headline", "invite_code", "invite_url",
                                         "inviter_first_name", "created_at", "single_point"}, set(body))
    check("JSON dates are month and year", [x["date"] for x in body["points"]] == ["2021-03", "2022-03", "2023-03"]
          and body["single_point"] is False)
    check("invite attached while unused", body["invite_code"] == "ABCD2345"
          and body["invite_url"] == "https://example.com/?invite=ABCD2345")
    check("first name only", body["inviter_first_name"] == "Synthetic")
    blob = json.dumps(body)
    for leak in ("synthetic@example.com", "Person", "user_id", "crp"):
        check(f"no {leak} in JSON", leak not in blob)
    using(Conn([card_row(redeemed=NOW)]))
    b = json.loads(S.public_card(TOKEN).body)
    check("used code omitted, card still renders", b["invite_code"] is None and b["invite_url"] is None and b["points"])
    revoked = card_row(); revoked["i_revoked"] = NOW
    using(Conn([revoked]))
    check("revoked code omitted", json.loads(S.public_card(TOKEN).body)["invite_code"] is None)
    using(Conn([card_row(expires=NOW - timedelta(days=1))]))
    check("expired code omitted", json.loads(S.public_card(TOKEN).body)["invite_code"] is None)
    for nm in ("synthetic@example.com", "<b>x</b>", "a/b", "x" * 41):
        using(Conn([card_row(name=nm)]))
        check(f"unsafe name {nm[:12]!r} not published", json.loads(S.public_card(TOKEN).body)["inviter_first_name"] is None)
    one = card_row(); one["points"] = POINTS[:1]
    using(Conn([one]))
    b1 = json.loads(S.public_card(TOKEN).body)
    check("single point flagged with its basis", b1["single_point"] is True and "Based on a blood panel from Mar 2021" in b1["headline"])
    using(Conn([card_row(code=None)]))
    check("no code on card", json.loads(S.public_card(TOKEN).body)["invite_code"] is None)

    using(Conn([card_row()]))
    r = S.card_page(TOKEN)
    check("page has tags, no-store, noindex, no referrer", r.status_code == 200 and b"og:image" in r.body
          and "no-store" in r.headers["cache-control"] and r.headers["x-robots-tag"] == "noindex, nofollow"
          and r.headers["referrer-policy"] == "no-referrer")
    S._png_cache.clear()
    using(Conn([card_row()]))
    r = S.card_image(TOKEN)
    check("image is a png with short public cache", r.body[:8] == b"\x89PNG\r\n\x1a\n"
          and r.headers["cache-control"] == "public, max-age=60" and r.headers["x-robots-tag"] == "noindex")
    using(Conn([None]))
    check("revoked after cached render is still 404", raises(lambda: S.card_image(TOKEN), 404))


def test_inviter_first_name_helper():
    for nm in ("synthetic@example.com", "<b>", "a/b", "x" * 41, "", None, "   "):
        check(f"safe_first_name refuses {str(nm)[:12]!r}", C.safe_first_name(nm) is None)
    check("safe_first_name keeps a first name", C.safe_first_name("Taylor Lovelace") == "Taylor")
    from backend.services import invites as inv

    @contextlib.contextmanager
    def ctx():
        yield Conn([{"inviter_user_id": 7, "created_at": NOW, "expires_at": NOW + timedelta(days=5),
                     "revoked_at": None, "redeemed_at": None, "name": "synthetic@example.com"}])
    old = inv.get_db_context
    inv.get_db_context = ctx
    try:
        got = inv.inviter_first_name("ABCD2345")
    finally:
        inv.get_db_context = old
    check("invite lookup never returns an address as a name (name == email)", got == "", got)


def test_routing_through_the_app():
    from fastapi.testclient import TestClient
    from backend.main import app
    S._png_cache.clear()
    c = TestClient(app, raise_server_exceptions=True)
    using(Conn([card_row()]))
    r = c.get(f"/s/{TOKEN}/image.png")
    check("image routed to share, not the SPA", r.status_code == 200 and r.headers["content-type"] == "image/png"
          and r.content[:4] == b"\x89PNG", (r.status_code, r.headers.get("content-type")))
    using(Conn([card_row()]))
    r = c.get(f"/s/{TOKEN}")
    check("page routed to share with tags", r.status_code == 200 and "og:image" in r.text and "text/html" in r.headers["content-type"])
    using(Conn([None]))
    check("revoked page 404 through the app", c.get(f"/s/{TOKEN}").status_code == 404)
    using(Conn([card_row()]))
    check("public JSON through the app, no session", c.get(f"/api/share/bio-age/{TOKEN}").status_code == 200)
    check("create needs a session", c.post("/api/share/bio-age", json={}).status_code in (401, 403))


def test_sql_tool_refuses_the_table():
    import dna_server
    check("bio_age_cards is in _SQL_DENIED_TABLES", "bio_age_cards" in dna_server._SQL_DENIED_TABLES)


def test_redaction_and_limits():
    check("token redacted in page path", TOKEN not in log_redaction.redact(f"/s/{TOKEN}"))
    check("token redacted in image path", TOKEN not in log_redaction.redact(f"/s/{TOKEN}/image.png"))
    check("token redacted in api path", TOKEN not in log_redaction.redact(f"/api/share/bio-age/{TOKEN}"))
    check("other paths untouched", log_redaction.redact("/api/share/bio-age") == "/api/share/bio-age")
    from backend.middleware.rate_limit import limit_for
    check("public paths are rate limited", all(limit_for("GET", p)[0] is not None for p in
          (f"/s/{TOKEN}", f"/s/{TOKEN}/image.png", f"/api/share/bio-age/{TOKEN}")))


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback; traceback.print_exc()
                failures.append(f"{name}: {e}")
    print("FAILED: " + ", ".join(failures) if failures else "all ok")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
