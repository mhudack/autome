"""
Migration 244: views run as their reader, and the genome views refresh through one fixed function (HUD-438 a2).

The app still connects as the owner, so nothing here changes what a query
returns today. Both pieces are needed before the app's role stops owning the
tables (docs/design/hud-438-app-rls.md, 3.1):

  views      A plain view runs with its OWNER's privileges, and the owner
             bypasses row-level security: granted to hh_app, the view
             `user_clinvar_rsid_decoys` would hand over every person's
             variants (security review finding 4). `security_invoker = true`
             makes it run as whoever reads it, so `variants`' policies apply.
             Every view in public gets it; rls_catalog requires it of any
             view an hh_* role can read. A migration that DROPs and CREATEs
             a view must set it again (the catalog check catches one that
             doesn't).
  refresh    REFRESH MATERIALIZED VIEW needs the owner. It runs from request
             and job paths (genome import, the refresh endpoint, account
             deletion), which at HUD-438 (c) run as hh_app; it would fail
             there, and deletion would leave a deleted person's genome in
             the matviews (finding 7). hh_admin.refresh_genome_views() takes
             NO argument and refreshes a fixed list: SECURITY DEFINER, search
             path pinned with pg_temp last, every name qualified, EXECUTE for
             hh_app and hh_ops only. Each view in its own subtransaction, so
             one failing still lets the others rebuild (the old behavior);
             it returns one row per view saying whether it rebuilt. A view
             on the list that no longer exists is skipped (refreshed, error
             'absent'): it holds nobody's rows, and failing every deletion
             until a migration replaced the function would be worse.

  indexes    Policies compare `user_id` on every query, so every policed
             table needs an index led by it (rls_catalog checks). These had
             none; each is a small per-person table.

Raw cursor, as in m241. HUD-438 claims m244 (renumbered from m242, which fell
below production's schema_version after HUD-41 shipped m243).
"""

MIGRATION_VERSION = 244

# backend/services/genome_views.GENOME_VIEWS, in the same order. Fixed here
# on purpose: the function must not take a name from its caller.
GENOME_VIEWS = ("variant_density_1mb", "user_clinvar_variants", "genome_clinvar_hits")

# Policed on user_id and had no index led by it (HUD-438 catalog rule).
USER_ID_INDEXES = (
    "account_deletions", "email_preferences", "genome_reads", "granola_oauth_state",
    "insight_rejections", "oauth_states", "prs_runs", "revoked_sessions",
    "support_access_log", "support_attachments", "support_grants",
)

REFRESH = """
CREATE OR REPLACE FUNCTION hh_admin.refresh_genome_views()
RETURNS TABLE (view_name text, refreshed boolean, seconds double precision, error text)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v text;
    started timestamptz;
BEGIN
    FOREACH v IN ARRAY ARRAY[__VIEWS__] LOOP
        started := pg_catalog.clock_timestamp();
        view_name := v;
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_catalog.pg_class c
                       JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                       WHERE n.nspname = 'public' AND c.relname = v AND c.relkind = 'm') THEN
                EXECUTE pg_catalog.format('REFRESH MATERIALIZED VIEW public.%I', v);
                refreshed := true;
                error := NULL;
            ELSE
                -- Gone (a later migration dropped it): it holds nobody's
                -- rows, so there is nothing to rebuild and nothing to fail.
                -- rls_catalog fails on a matview with a user_id this list
                -- doesn't name, so a renamed one can't hide here.
                refreshed := true;
                error := 'absent';
            END IF;
        EXCEPTION WHEN OTHERS THEN
            refreshed := false;
            error := SQLSTATE;
        END;
        seconds := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp() - started);
        RETURN NEXT;
    END LOOP;
END
$fn$
""".replace("__VIEWS__", ", ".join(f"'{v}'" for v in GENOME_VIEWS))


def migrate(conn) -> None:
    raw = conn._conn
    cur = raw.cursor()
    cur.execute("SELECT c.relname FROM pg_catalog.pg_class c "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind = 'v' ORDER BY 1")
    views = [r[0] for r in cur.fetchall()]
    for v in views:
        cur.execute(f'ALTER VIEW public."{v}" SET (security_invoker = true)')
    for t in USER_ID_INDEXES:
        cur.execute("SELECT to_regclass(%s)", (f"public.{t}",))
        if cur.fetchone()[0] is not None:
            cur.execute(f'CREATE INDEX IF NOT EXISTS "idx_{t}_user_id" ON public."{t}" (user_id)')
    cur.execute("CREATE SCHEMA IF NOT EXISTS hh_admin")
    cur.execute(REFRESH)
    cur.execute("REVOKE ALL ON FUNCTION hh_admin.refresh_genome_views() FROM PUBLIC")
    for role in ("hh_app", "hh_ops"):
        cur.execute(f"GRANT EXECUTE ON FUNCTION hh_admin.refresh_genome_views() TO {role}")
    cur.execute("GRANT USAGE ON SCHEMA hh_admin TO hh_ops")
    raw.commit()
    print(f"  Migration {MIGRATION_VERSION}: {len(views)} view(s) security_invoker, "
          "hh_admin.refresh_genome_views()")
