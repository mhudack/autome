"""
Migration 174: mark the iOS app's own bearer tokens (HUD-34).

The account routes (export everything, delete the account) accept a bearer
token only when it is the app's: minted by one of the two native sign-in
routes. They told it apart by `client_name`, which POST /api/auth/mcp/token
let any caller choose — so a connector's token could mint an "iOS App" one
(security review). `native_app` is set only by those two routes.

No backfill: an existing row named "iOS App" can't be told from a forged
one. The app's next sign-in mints a marked token; until then export and
delete need the web session, and everything else works as before.
"""

MIGRATION_VERSION = 174


def migrate(conn) -> None:
    conn.execute("ALTER TABLE mcp_tokens ADD COLUMN IF NOT EXISTS native_app BOOLEAN NOT NULL DEFAULT FALSE")
    conn.commit()
