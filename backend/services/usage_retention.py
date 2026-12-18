"""How long cost-per-user telemetry is kept (HUD-38).

Daily, beside the email retention job (scripts/cost-retention.sh →
POST /api/internal/costs/retention):

* usage_events: deleted 13 months after they happened.
* usage_storage_snapshots: daily rows kept 35 days; older than that, only
  the last row of each person's month stays; those go after 13 months.
* Either table: rows for an account that no longer exists are deleted.
  Account deletion already erases them; this catches a write that raced it.

Counts only in the return value.
"""

from __future__ import annotations

EVENT_RETENTION = "13 months"
SNAPSHOT_DAILY_DAYS = 35
SNAPSHOT_MONTHLY_RETENTION = "13 months"

STATEMENTS = {
    "events_expired": (
        "DELETE FROM usage_events WHERE occurred_at < now() - interval '13 months'"),
    "events_orphaned": (
        "DELETE FROM usage_events e WHERE e.user_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM users u WHERE u.id = e.user_id)"),
    "snapshots_expired": (
        "DELETE FROM usage_storage_snapshots "
        "WHERE measured_on < (now() - interval '13 months')::date"),
    # Past 35 days, keep the latest row of each person's calendar month.
    "snapshots_thinned": (
        "DELETE FROM usage_storage_snapshots s "
        "WHERE s.measured_on < current_date - 35 "
        "AND s.measured_on < (SELECT max(t.measured_on) FROM usage_storage_snapshots t "
        "WHERE t.user_id = s.user_id "
        "AND date_trunc('month', t.measured_on) = date_trunc('month', s.measured_on))"),
    "snapshots_orphaned": (
        "DELETE FROM usage_storage_snapshots s "
        "WHERE NOT EXISTS (SELECT 1 FROM users u WHERE u.id = s.user_id)"),
}


def run_sweep() -> dict:
    """run() on its own connection, under its reason."""
    from ..database import get_db_context
    from . import db_context
    with db_context.cross_user("sweep.cost_retention"), get_db_context() as conn:
        return run(conn)


def run(conn) -> dict:
    """Apply every rule in one transaction. {rule: rows deleted}."""
    out = {}
    for name, sql in STATEMENTS.items():
        cur = conn.execute(sql)
        n = getattr(cur, "rowcount", None)
        if n is None:
            n = getattr(getattr(cur, "_cursor", None), "rowcount", 0)
        out[name] = max(int(n or 0), 0)
    conn.commit()
    return out
