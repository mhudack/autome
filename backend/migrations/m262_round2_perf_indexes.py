"""
Migration 262: Round 2 composite and partial indexes for hot dashboard, labs,
genome highlights, and correlations queries (HUD-536).

Indexes added:
- manual_sets (user_id, workout_id): matches MANUAL_SQL's owner-scoped join
  `ms.workout_id = mw.id AND ms.user_id = mw.user_id` on /api/workouts/home.
- manual_workouts (user_id, start_time DESC) WHERE status = 'in_progress':
  partial index turning active-workout & stale-prune lookups on every dashboard
  load into an instant 0-row index check.
- blood_test_reports (user_id, test_date DESC): accelerates /api/blood/reports,
  /api/blood/trends, and insight_reconcile.latest_labs.
- blood_test_results (report_id, canonical_id): accelerates canonical biomarker
  trend and reconciliation joins.
- user_allele_matches (user_id, source, magnitude) WHERE magnitude IS NOT NULL:
  accelerates /api/genome/highlights and MCP get_high_magnitude_variants.
- habit_completions (habit_id, completion_date): accelerates correlations.py
  and habit streak queries.

All index builds use `CREATE INDEX CONCURRENTLY IF NOT EXISTS` in autocommit
mode on PostgreSQL so live traffic is never blocked.
"""

from __future__ import annotations

MIGRATION_VERSION = 262

# (table_name, index_name, expression_sql)
INDEXES: tuple[tuple[str, str, str], ...] = (
    ("manual_sets", "idx_manual_sets_user_workout", "(user_id, workout_id)"),
    (
        "manual_workouts",
        "idx_manual_workouts_user_in_progress",
        "(user_id, start_time DESC) WHERE status = 'in_progress'",
    ),
    ("blood_test_reports", "idx_btr_reports_user_date", "(user_id, test_date DESC)"),
    ("blood_test_results", "idx_btr_results_report_canonical", "(report_id, canonical_id)"),
    (
        "user_allele_matches",
        "idx_uam_user_source_mag",
        "(user_id, source, magnitude) WHERE magnitude IS NOT NULL",
    ),
    ("habit_completions", "idx_habit_completions_habit_date", "(habit_id, completion_date)"),
)


def _is_postgres(conn) -> bool:
    raw = getattr(conn, "_conn", conn)
    return any(cls.__module__.startswith("psycopg2") for cls in type(raw).__mro__)


def migrate(conn) -> None:
    if not _is_postgres(conn):
        for table, name, expr in INDEXES:
            try:
                conn.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} {expr}")
            except Exception:
                pass
        conn.commit()
        print(f"  Migration {MIGRATION_VERSION} complete (SQLite)")
        return

    raw = getattr(conn, "_conn", conn)
    conn.commit()
    prev_autocommit = raw.autocommit
    created = 0
    skipped = 0
    try:
        raw.autocommit = True
        cur = raw.cursor()
        try:
            for table, name, expr in INDEXES:
                cur.execute("SELECT to_regclass(%s)", (f"public.{table}",))
                if cur.fetchone()[0] is None:
                    skipped += 1
                    continue
                sql = f'CREATE INDEX CONCURRENTLY IF NOT EXISTS "{name}" ON public."{table}" {expr}'
                try:
                    cur.execute(sql)
                    created += 1
                except Exception as exc:  # noqa: BLE001
                    print(f"    skip {table}.{name}: {type(exc).__name__}: {exc}")
                    skipped += 1
        finally:
            cur.close()
    finally:
        raw.autocommit = prev_autocommit

    print(f"  Migration {MIGRATION_VERSION}: {created} index(es) ensured, {skipped} skipped")
