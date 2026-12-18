"""
Migration 240: a device's push token remembers the sign-in token that registered it (HUD-434).

A phone the server signs out (its token revoked) can no longer call
/api/push/unregister, because it has no token left to call it with, and
/api/push/register never re-points a claimed token. So the old account kept
pushing to that phone. `mcp_token_id` records which `mcp_tokens` row
registered the device, and revoking that token deletes the device's row.

Nullable: rows registered before this, and web pushes, have none, and stay
until unregistered or the account is deleted.
"""

MIGRATION_VERSION = 240

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    conn.execute("ALTER TABLE push_device_tokens ADD COLUMN IF NOT EXISTS mcp_token_id TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_push_tokens_mcp_token "
                 "ON push_device_tokens (mcp_token_id) WHERE mcp_token_id IS NOT NULL")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
