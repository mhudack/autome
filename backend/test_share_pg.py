#!/usr/bin/env python3
"""The shared bio-age card against a real Postgres (HUD-41): m243 applies
twice, a card is created, fetched publicly, revoked, and then 404s.

Runs only against `SHARE_TEST_DATABASE_URL`, a throwaway local cluster (never
the ambient DATABASE_URL); `scripts/pg-suite.sh` runs it in Docker. With the
variable unset it exits 1, except under ./scripts/test.sh (FULLDNA_TEST_SUITE=1),
where it prints "needs SHARE_TEST_DATABASE_URL; run in CI" and exits 0.
"""

import contextlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

URL = os.environ.get("SHARE_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs SHARE_TEST_DATABASE_URL; run in CI (scripts/pg-suite.sh)")
        sys.exit(0)
    print("FAIL: SHARE_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

sys.path.insert(0, ROOT)
os.environ["DATABASE_URL"] = "postgresql://unused:unused@127.0.0.1:1/unused"

import psycopg2  # noqa: E402
import psycopg2.extras  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_share_test"
failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


class Conn:
    """The slice of the app's connection wrapper the share code uses."""

    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, params=()):
        cur = self.raw.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(sql, params)
        return cur

    def commit(self):
        self.raw.commit()


def main() -> int:
    dsn = parse_dsn(URL)
    if dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1"):
        sys.exit(f"FAIL: host {dsn.get('host')!r}: this test only runs against a local throwaway cluster.")
    admin = psycopg2.connect(URL)
    admin.autocommit = True
    cur = admin.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB}")
    cur.execute(f"CREATE DATABASE {TEST_DB}")
    admin.close()
    raw = psycopg2.connect(URL.rsplit("/", 1)[0] + "/" + TEST_DB)
    conn = Conn(raw)
    # What the card reads from the rest of the schema (synthetic rows only).
    conn.execute("CREATE TABLE users (id SERIAL PRIMARY KEY, name TEXT)")
    conn.execute("""CREATE TABLE invite_codes (code TEXT PRIMARY KEY, inviter_user_id INTEGER,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(), expires_at TIMESTAMPTZ NOT NULL,
        revoked_at TIMESTAMPTZ, redeemed_at TIMESTAMPTZ)""")
    conn.execute("""CREATE TABLE phenoage_results (user_id INTEGER, as_of_date TEXT, phenoage REAL,
        chronological_age REAL, phenoage_median_crp REAL)""")
    conn.execute("INSERT INTO users (name) VALUES ('Synthetic Person')")
    conn.execute("INSERT INTO invite_codes (code, inviter_user_id, expires_at) "
                 "VALUES ('ABCD2345', 1, now() + interval '10 days')")
    conn.execute("INSERT INTO phenoage_results VALUES (1, '2022-03-01', 41.4, 45.2, NULL), "
                 "(1, '2023-03-01', 43.0, 46.2, 39.6)")
    conn.commit()

    from backend.migrations import m243_bio_age_cards as M
    M.migrate(conn)
    M.migrate(conn)
    check("m243 applies twice", conn.execute("SELECT to_regclass('bio_age_cards') AS t").fetchone()["t"] is not None)

    from backend.auth.dependencies import User
    from backend.routers import share as S

    @contextlib.contextmanager
    def ctx():
        yield conn
    S.get_db_context = ctx
    user = User(email="synthetic@example.com", name="Synthetic Person", picture=None, user_id=1)
    other = User(email="other@example.com", name="Other", picture=None, user_id=2)

    out = S.create_card(S.CreateBody(include_invite=True), user)
    token = out["token"]
    check("card created with an invite", out["has_invite"] is True and len(token) >= 22)
    pub = json.loads(S.public_card(token).body)
    check("public fetch: whole years, flagged result uses the median-CRP value",
          [(p["date"], p["phenoage"]) for p in pub["points"]] == [("2022-03", 41.0), ("2023-03", 40.0)], pub["points"])
    check("public fetch carries the invite and first name", pub["invite_code"] == "ABCD2345"
          and pub["inviter_first_name"] == "Synthetic")
    check("public image renders", S.card_image(token).body[:4] == b"\x89PNG")
    conn.execute("UPDATE invite_codes SET redeemed_at = now() WHERE code = 'ABCD2345'")
    conn.commit()
    check("a used invite is dropped, the card stays",
          json.loads(S.public_card(token).body)["invite_code"] is None)

    from fastapi import HTTPException
    try:
        S.revoke_card(token, other)
        check("another user cannot revoke", False)
    except HTTPException as e:
        check("another user cannot revoke", e.status_code == 404)
    S.revoke_card(token, user)
    for name, fn in (("json", lambda: S.public_card(token)), ("image", lambda: S.card_image(token))):
        try:
            fn()
            check(f"revoked card 404s ({name})", False)
        except HTTPException as e:
            check(f"revoked card 404s ({name})", e.status_code == 404)
    check("revoked page is 404", S.card_page(token).status_code == 404)
    check("revoked card leaves the list", S.my_cards(user)["cards"] == [])
    print("FAILED: " + ", ".join(failures) if failures else "all ok")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
