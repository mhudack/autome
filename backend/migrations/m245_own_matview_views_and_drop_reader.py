"""HUD-438 (b): hh_app's way into the genome matviews, and dropping a reader role.

Materialized views have no row-level security, so hh_app holds no grant on
them. `user_clinvar_variants_own` and `variant_density_1mb_own` are
security-barrier views over the two the app reads per person: they run as
their owner and return the rows of the person bound to the transaction.

`hh_admin.drop_reader(uid)` is the half of ensure_reader that account
deletion needs: DROP ROLE needs CREATEROLE, which the runtime roles won't
have. It answers only to account.delete for that same person.

`hh_admin.detach_person(uid)` clears what other people's rows hold of a
person being erased: their task's assignee, the inviter on a grant they
issued, the redeemer on a code someone else minted. As the reason, those
UPDATEs fail: Postgres checks an UPDATE's new row against the SELECT policies
too, and a row that no longer names the person is outside every one of them.
Widening account.delete's reads to the rows with the pointer already cleared
would show it everyone's unassigned tasks and unredeemed codes. The function
does those three UPDATEs and nothing else, only for account.delete, for its
own person, while that person's deletion is open.

`hh_admin.owner_row_counts(rel)` is what the storage bill needs from a table
with an owner column: rows per person, no column of the row. Only under
costs.snapshot, and only for a table or matview in public that has a user_id.

Live database: creating a view takes ACCESS SHARE on the matview. That blocks
no read, but it waits behind a plain REFRESH (which holds ACCESS EXCLUSIVE).
So it runs under a lock timeout: on timeout the statement fails, the
migration is not recorded, _run_migrations logs "failed" and the boot goes on,
and the next boot runs it again. Nothing is rebuilt. A later migration that
recreates either matview has to drop its _own view first.
"""

MIGRATION_VERSION = 245

VIEWS = {"user_clinvar_variants_own": "user_clinvar_variants",
         "variant_density_1mb_own": "variant_density_1mb"}

DROP_READER = r"""
CREATE OR REPLACE FUNCTION hh_admin.drop_reader(uid integer)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    subject integer := NULLIF(pg_catalog.current_setting('hh.ops_subject', true), '')::integer;
    reason  text := pg_catalog.current_setting('hh.ops_reason', true);
    r       text;
BEGIN
    IF session_user IN ('hh_app', 'hh_auth', 'hh_ops')
            AND (reason IS DISTINCT FROM 'account.delete' OR uid IS NULL OR uid IS DISTINCT FROM subject) THEN
        RAISE EXCEPTION 'drop_reader: only account.delete, for its own person' USING ERRCODE = '42501';
    END IF;
    r := 'hh_reader_' || uid::text;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles AS pr WHERE pr.rolname = r) THEN
        RETURN 'absent';
    END IF;
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext(r));
    EXECUTE pg_catalog.format('DROP ROLE IF EXISTS %I', r);
    RETURN 'dropped';
END
$fn$
"""


DETACH_PERSON = r"""
CREATE OR REPLACE FUNCTION hh_admin.detach_person(uid integer)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    subject integer := NULLIF(pg_catalog.current_setting('hh.ops_subject', true), '')::integer;
    reason  text := pg_catalog.current_setting('hh.ops_reason', true);
    addrs   text[];
    n_tasks bigint := 0;
    n_grants bigint := 0;
    n_codes bigint := 0;
BEGIN
    IF session_user IN ('hh_app', 'hh_auth', 'hh_ops')
            AND (reason IS DISTINCT FROM 'account.delete' OR uid IS NULL OR uid IS DISTINCT FROM subject
                 OR NOT EXISTS (SELECT 1 FROM public.account_deletions d
                                 WHERE d.user_id = uid AND d.status = ANY (ARRAY['pending', 'running', 'failed']))) THEN
        RAISE EXCEPTION 'detach_person: only account.delete, for its own person, while their deletion is open'
            USING ERRCODE = '42501';
    END IF;
    -- The person's addresses: as hh_ops_subject_addresses(), for uid.
    SELECT COALESCE(array_agg(DISTINCT lower(a.addr)), ARRAY[]::text[]) INTO addrs
      FROM (
        SELECT u.email AS addr FROM public.users u WHERE u.id = uid
        UNION ALL
        SELECT i.email FROM public.user_identities i WHERE i.user_id = uid
        UNION ALL
        SELECT e.value
          FROM public.account_deletions d,
               LATERAL jsonb_array_elements_text(
                   CASE WHEN jsonb_typeof(d.context->'addresses') = 'array'
                        THEN d.context->'addresses' ELSE '[]'::jsonb END) AS e(value)
         WHERE d.user_id = uid
      ) a
     WHERE a.addr IS NOT NULL AND a.addr <> '';
    UPDATE public.tasks SET assignee_id = NULL WHERE assignee_id = uid;
    GET DIAGNOSTICS n_tasks = ROW_COUNT;
    UPDATE public.access_grants SET inviter_user_id = NULL WHERE inviter_user_id = uid;
    GET DIAGNOSTICS n_grants = ROW_COUNT;
    IF pg_catalog.cardinality(addrs) > 0 THEN
        UPDATE public.invite_codes SET redeemed_email = NULL WHERE lower(redeemed_email) = ANY (addrs);
        GET DIAGNOSTICS n_codes = ROW_COUNT;
    END IF;
    RETURN jsonb_build_object('tasks', n_tasks, 'access_grants', n_grants, 'invite_codes', n_codes);
END
$fn$
"""


SUBJECT_ADDRESSES = r"""
CREATE OR REPLACE FUNCTION public.hh_ops_subject_addresses()
RETURNS text[]
LANGUAGE sql
STABLE
SET search_path = pg_catalog, pg_temp
AS $fn$
    SELECT COALESCE(array_agg(DISTINCT lower(a.addr)), ARRAY[]::text[])
    FROM (
        SELECT u.email AS addr FROM public.users u
         WHERE u.id = NULLIF(current_setting('hh.ops_subject', true), '')::integer
        UNION ALL
        SELECT i.email FROM public.user_identities i
         WHERE i.user_id = NULLIF(current_setting('hh.ops_subject', true), '')::integer
        UNION ALL
        SELECT e.value
          FROM public.account_deletions d,
               LATERAL jsonb_array_elements_text(
                   CASE WHEN jsonb_typeof(d.context->'addresses') = 'array'
                        THEN d.context->'addresses' ELSE '[]'::jsonb END) AS e(value)
         WHERE d.user_id = NULLIF(current_setting('hh.ops_subject', true), '')::integer
    ) a
    WHERE a.addr IS NOT NULL AND a.addr <> ''
$fn$
"""

ROW_COUNTS = r"""
CREATE OR REPLACE FUNCTION hh_admin.owner_row_counts(rel text)
RETURNS TABLE (user_id integer, n bigint)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
BEGIN
    IF session_user IN ('hh_app', 'hh_auth', 'hh_ops')
            AND pg_catalog.current_setting('hh.ops_reason', true) IS DISTINCT FROM 'costs.snapshot' THEN
        RAISE EXCEPTION 'owner_row_counts: only costs.snapshot' USING ERRCODE = '42501';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class c
                   JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attname = 'user_id' AND NOT a.attisdropped
                   WHERE c.relnamespace = 'public'::regnamespace AND c.relname = rel AND c.relkind IN ('r', 'p', 'm')) THEN
        RAISE EXCEPTION 'owner_row_counts: not a table with an owner' USING ERRCODE = '22023';
    END IF;
    RETURN QUERY EXECUTE pg_catalog.format(
        'SELECT user_id::integer, COUNT(*) FROM public.%I WHERE user_id IS NOT NULL GROUP BY user_id', rel);
END
$fn$
"""


_VIEW_SQL = {
    "user_clinvar_variants_own":
        "CREATE OR REPLACE VIEW user_clinvar_variants_own WITH (security_barrier = true) AS "
        "SELECT * FROM public.user_clinvar_variants WHERE user_id = (SELECT public.hh_app_user_id())",
    "variant_density_1mb_own":
        "CREATE OR REPLACE VIEW variant_density_1mb_own WITH (security_barrier = true) AS "
        "SELECT * FROM public.variant_density_1mb WHERE user_id = (SELECT public.hh_app_user_id())",
}


def migrate(conn):
    from backend.database import is_postgres
    if not is_postgres():
        print(f"  Migration {MIGRATION_VERSION}: Postgres only, skipped")
        return
    raw = conn._conn
    cur = raw.cursor()
    cur.execute("SET LOCAL lock_timeout = '5s'")
    for view, matview in VIEWS.items():
        cur.execute("SELECT to_regclass(%s)", (f"public.{matview}",))
        if cur.fetchone()[0] is None:
            continue
        cur.execute(_VIEW_SQL[view])
        cur.execute(f'REVOKE ALL ON public."{view}" FROM PUBLIC')
        cur.execute(f'GRANT SELECT ON public."{view}" TO hh_app')
    # The reportable-variant gate these reads call (m225 revoked it from PUBLIC).
    cur.execute("SELECT to_regprocedure('public.variant_call_low_quality(integer)')")
    if cur.fetchone()[0] is not None:
        cur.execute("GRANT EXECUTE ON FUNCTION public.variant_call_low_quality(integer) TO hh_app")
    cur.execute("CREATE SCHEMA IF NOT EXISTS hh_admin")
    cur.execute(SUBJECT_ADDRESSES)
    cur.execute("REVOKE ALL ON FUNCTION public.hh_ops_subject_addresses() FROM PUBLIC")
    cur.execute("GRANT EXECUTE ON FUNCTION public.hh_ops_subject_addresses() TO hh_ops")
    cur.execute(DROP_READER)
    cur.execute(DETACH_PERSON)
    cur.execute(ROW_COUNTS)
    cur.execute("REVOKE ALL ON FUNCTION hh_admin.owner_row_counts(text) FROM PUBLIC")
    cur.execute("GRANT EXECUTE ON FUNCTION hh_admin.owner_row_counts(text) TO hh_ops")
    cur.execute("REVOKE ALL ON FUNCTION hh_admin.drop_reader(integer) FROM PUBLIC")
    cur.execute("GRANT EXECUTE ON FUNCTION hh_admin.drop_reader(integer) TO hh_ops")
    cur.execute("REVOKE ALL ON FUNCTION hh_admin.detach_person(integer) FROM PUBLIC")
    cur.execute("GRANT EXECUTE ON FUNCTION hh_admin.detach_person(integer) TO hh_ops")
    raw.commit()
    print(f"  Migration {MIGRATION_VERSION}: own-rows views over the genome matviews, hh_admin.drop_reader, detach_person and owner_row_counts")
