"""Is every person's table behind row-level security? A check over the whole catalog (HUD-437).

Complementary to `sql_reader.problems()`, and HUD-441's daily check runs both:

  sql_reader.problems()   starts from the tables dna_server LISTS and checks
                          each is policed exactly as upkeep wants, plus every
                          privilege and function a reader holds.
  catalog_problems()      starts from the CATALOG: every table in `public`
                          that carries a `user_id`, listed or not, must be
                          policed (RLS on, the reader policy permissive, for
                          the group, with the USING upkeep made it from and
                          no other permissive SELECT policy beside it), or be
                          named in EXEMPT with a reason and readable by no
                          reader. Every relation any reader role can read, at
                          table or column level, must be one upkeep grants.
                          Nobody but the bootstrap superuser may hold
                          SUPERUSER or BYPASSRLS, and the app role neither.

"The USING upkeep made it from" is read from the policy's comment, a marker
upkeep writes (sql_reader.policy_marker): an UNKEYED hash of the USING text
and the stored qual. It catches drift and hand edits; it does not stop a
compromised app role, which could recompute it, but that role owns the tables
and so reads past RLS anyway (HUD-438). Reader roles' memberships are walked
too: only reader -> hh_readers is allowed, and a grant WITH GRANT OPTION is a
problem even where the grant itself is wanted.

A new table holding people's rows that never reached `_SQL_OWNED_TABLES` is
invisible to the first and caught by the second.

Two halves, so a daily production check (HUD-441) can reuse the logic:

  read_catalog(cur)       catalog reads only; returns plain dicts.
  expected_policies(...)  the {table: USING} and shared set upkeep wants,
                          from dna_server's lists (sql_reader.desired).
  catalog_problems(...)   a pure function over those; returns a list of
                          plain-English problems, empty when all is well.

Out of scope: tables keyed by something other than `user_id` (`owner_id`,
`author_id`, an address); they are refused to readers by having no grant,
which the grant rule here does check. And this does NOT prove the app's own
queries are isolated: the app's role owns every table and so bypasses RLS
(HUD-438). RLS here guards the per-person SQL readers (`run_sql_query`).
"""

from __future__ import annotations

import re

from backend.services import sql_reader
from backend.services.sql_reader import GROUP, POLICY

# Tables that have a user_id but no reader policy, each with its reason. Every
# one must ALSO be unreadable by every reader role (catalog_problems checks the
# grants), so an exemption can never hide a readable table. An exemption that
# matches no table fails the check: the list can only stay true by shrinking.
# (`users` keys on `id`, and `spotify_tokens` is made by no migration, so
# neither is here; a production database that has tables a fresh bootstrap
# lacks will name them, which is the point.)
_CREDENTIAL = "credentials or sign-in state; refused by run_sql_query (_SQL_DENIED_TABLES), no reader grant"
_BOOKKEEPING = "operator bookkeeping keyed by user id; refused by run_sql_query (_SQL_DENIED_TABLES), no reader grant"
_UNDO_LOG = ("a migration's undo log holding copies of people's health rows (as JSON); refused by "
             "run_sql_query (_SQL_DENIED_TABLES), no reader grant")
_MAIL = "email outbox state (HUD-55); refused by run_sql_query (_SQL_DENIED_TABLES), no reader grant"

EXEMPT: dict[str, str] = {
    "user_sessions": _CREDENTIAL,
    "revoked_sessions": _CREDENTIAL,
    "user_identities": _CREDENTIAL,
    "mcp_tokens": _CREDENTIAL,
    "oauth_tokens": _CREDENTIAL,
    "renpho_accounts": _CREDENTIAL,
    "oauth_clients": _CREDENTIAL,
    "oauth_states": _CREDENTIAL,
    "oauth_refresh_tokens": _CREDENTIAL,
    "oauth_authorization_codes": _CREDENTIAL,
    "oauth_client_consents": _CREDENTIAL,
    "push_device_tokens": _CREDENTIAL,
    "web_push_subscriptions": _CREDENTIAL,
    "onboarding": _BOOKKEEPING,
    "ai_answer_sources": _BOOKKEEPING,
    "ai_clients": _BOOKKEEPING,
    "weekly_activity": _BOOKKEEPING,
    "notification_sends": _BOOKKEEPING,
    "account_exports": _BOOKKEEPING,
    "account_deletions": _BOOKKEEPING,
    "usage_events": _BOOKKEEPING,
    "usage_storage_snapshots": _BOOKKEEPING,
    "dedupe_log_m213": _UNDO_LOG,
    "exercise_rename_log_m217": _UNDO_LOG,
    "food_log_alcohol_fix_m238": _UNDO_LOG,
    "email_outbox": _MAIL,
    "email_preferences": _MAIL,
    "bio_age_cards": ("a shareable biological-age card (HUD-41): public by an unguessable token, a snapshot of age numbers only; refused by run_sql_query (_SQL_DENIED_TABLES), no reader grant"),
}

# RLS exists only on tables. A view or materialized view runs as its owner
# (the app's role, which bypasses RLS), so a readable one reads past it.
_TABLE_KINDS = ("r", "p")


def read_catalog(cur, group: str = GROUP) -> dict:
    """Catalog reads only. `cur` is any cursor on the database to check.

    Returns {"relations": {name: {kind, has_user_id, rls, force, owner}},
             "columns": {name: {column, ...}},
             "policies": {table: [{name, permissive, cmd, roles, qual, comment}]},
             "reader_grants": [(schema, relation, column | None, grantee, privilege, grantable)]
                              held by PUBLIC, the group or any one person's reader role,
             "memberships": [(member, role it is a member of)] for the group, every
                            person's reader role, and every role those reach, recursively,
             "roles": {name: {superuser, bypassrls}},
             "current_user": the connected role}."""
    cur.execute(
        "SELECT c.relname, c.relkind, "
        "EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid "
        "        AND a.attname = 'user_id' AND NOT a.attisdropped), "
        "c.relrowsecurity, c.relforcerowsecurity, pg_get_userbyid(c.relowner)::text "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')")
    relations = {r[0]: {"kind": r[1], "has_user_id": bool(r[2]), "rls": bool(r[3]), "force": bool(r[4]),
                        "owner": r[5]} for r in cur.fetchall()}
    cur.execute(
        "SELECT c.relname, a.attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND a.attnum > 0 AND NOT a.attisdropped "
        "AND c.relkind IN ('r', 'p', 'v', 'm', 'f')")
    columns: dict = {}
    for t, col in cur.fetchall():
        columns.setdefault(t, set()).add(col)
    cur.execute(
        "SELECT c.relname, p.polname, p.polpermissive, p.polcmd, "
        "ARRAY(SELECT CASE WHEN r = 0 THEN 'public' ELSE pg_get_userbyid(r)::text END "
        "      FROM unnest(p.polroles) r), "
        "pg_get_expr(p.polqual, p.polrelid), obj_description(p.oid, 'pg_policy'), "
        "pg_get_expr(p.polwithcheck, p.polrelid) "
        "FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'")
    policies: dict = {}
    for name, polname, permissive, cmd, roles, qual, comment, withcheck in cur.fetchall():
        policies.setdefault(name, []).append({"name": polname, "permissive": bool(permissive), "cmd": cmd,
                                              "roles": sorted(roles or ()), "qual": qual, "comment": comment,
                                              "withcheck": withcheck})
    # Table- and column-level, to the group, to PUBLIC, or to one person's
    # role: the same reader set sql_reader.read_state uses (HUD-94).
    g, rx = sql_reader._GRANTEE_NAME, sql_reader._READER_GRANTEE
    cur.execute(
        f"SELECT n.nspname, c.relname, NULL::text, {g}, x.privilege_type, x.is_grantable "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "CROSS JOIN LATERAL aclexplode(c.relacl) x "
        f"WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND {rx} "
        "UNION ALL "
        f"SELECT n.nspname, c.relname, a.attname::text, {g}, x.privilege_type, x.is_grantable "
        "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "CROSS JOIN LATERAL aclexplode(a.attacl) x "
        "WHERE a.attacl IS NOT NULL AND NOT a.attisdropped "
        f"AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND {rx}",
        (group, sql_reader._READER_ROLE_RE, group, sql_reader._READER_ROLE_RE))
    reader_grants = [tuple(r) for r in cur.fetchall()]
    # Whatever the readers are members of, they hold: a GRANT pg_read_all_data
    # TO hh_readers, or a role holding SELECT granted to it, reads past every
    # grant check above. Walked recursively from every reader role.
    cur.execute(
        "WITH RECURSIVE up(member, roleid) AS ("
        "  SELECT m.member, m.roleid FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member "
        "  WHERE r.rolname = %s OR r.rolname ~ %s "
        "  UNION SELECT m.member, m.roleid FROM pg_auth_members m JOIN up ON m.member = up.roleid) "
        "SELECT pg_get_userbyid(member)::text, pg_get_userbyid(roleid)::text FROM up",
        (group, sql_reader._READER_ROLE_RE))
    memberships = sorted({tuple(r) for r in cur.fetchall()})
    cur.execute("SELECT rolname, rolsuper, rolbypassrls FROM pg_roles")
    roles = {r[0]: {"superuser": bool(r[1]), "bypassrls": bool(r[2])} for r in cur.fetchall()}
    cur.execute("SELECT current_user")
    me = cur.fetchone()[0]
    out = {"relations": relations, "columns": columns, "policies": policies, "reader_grants": reader_grants,
           "memberships": memberships, "roles": roles, "current_user": me}
    out.update(read_app_catalog(cur))
    return out


# ── The app's own roles (HUD-438) ──────────────────────────────────────────

# The only SECURITY DEFINER functions allowed outside the system schemas, and
# who may execute each (the owner aside). Pinned search path, pg_temp last.
DEFINERS = {
    ("hh_admin", "ensure_reader(uid integer, verifier text)"): {"hh_app"},
    ("hh_admin", "refresh_genome_views()"): {"hh_app", "hh_ops"},
    ("hh_admin", "drop_reader(uid integer)"): {"hh_ops"},
    ("hh_admin", "detach_person(uid integer)"): {"hh_ops"},
    ("hh_admin", "owner_row_counts(rel text)"): {"hh_ops"},
}
# The context functions the app's policies call: not definers, pinned, and
# executable by their one audience only (m241).
CONTEXT_FUNCTIONS = {
    ("public", "hh_app_user_id()"): {"hh_app"},
    ("public", "hh_principal_kind()"): {"hh_app"},
    ("public", "hh_ops_reason()"): {"hh_ops"},
    ("public", "hh_ops_subject_addresses()"): {"hh_ops"},
}
PINNED = ["search_path=pg_catalog, pg_temp"]
# hh_admin's USAGE: the roles that call its functions.
HH_ADMIN_USAGE = {"hh_app", "hh_ops"}
_SYSTEM_SCHEMA = "n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'"


def read_runtime_roles(cur) -> dict:
    """The roles' flags, settings and memberships: what `runtime_role_problems`
    reads. Readable by any role, so the boot check works whoever connects."""
    from backend.services import app_rls
    runtime = list(app_rls.RUNTIME_ROLES)
    cur.execute("SELECT rolname FROM pg_roles WHERE oid = 10")
    bootstrap = cur.fetchone()[0]
    cur.execute("SELECT pg_get_userbyid(c.relowner)::text FROM pg_class c "
                "WHERE c.relnamespace = 'public'::regnamespace AND c.relname = 'schema_migrations'")
    row = cur.fetchone()
    owner = row[0] if row else None
    cur.execute("SELECT rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolcanlogin, rolreplication, "
                "rolbypassrls, rolconfig FROM pg_roles WHERE rolname = ANY(%s)", (runtime,))
    runtime_roles = {r[0]: {"superuser": r[1], "inherit": r[2], "createrole": r[3], "createdb": r[4],
                            "login": r[5], "replication": r[6], "bypassrls": r[7], "config": r[8] or []}
                     for r in cur.fetchall()}
    cur.execute("SELECT r.rolname, count(*) FROM pg_db_role_setting s JOIN pg_roles r ON r.oid = s.setrole "
                "WHERE r.rolname = ANY(%s) GROUP BY 1", (runtime,))
    db_settings = dict(cur.fetchall())
    cur.execute("SELECT pg_get_userbyid(m.roleid)::text, pg_get_userbyid(m.member)::text, m.admin_option, "
                "m.inherit_option, m.set_option, pg_get_userbyid(m.grantor)::text FROM pg_auth_members m "
                "WHERE pg_get_userbyid(m.roleid) = ANY(%s) OR pg_get_userbyid(m.member) = ANY(%s)",
                (runtime, runtime))
    memberships = [tuple(r) for r in cur.fetchall()]
    cur.execute("SELECT pg_get_userbyid(c.relowner)::text, c.relname FROM pg_class c "
                "WHERE c.relnamespace = 'public'::regnamespace AND pg_get_userbyid(c.relowner) = ANY(%s) "
                "UNION ALL SELECT pg_get_userbyid(p.proowner)::text, p.proname FROM pg_proc p "
                "WHERE p.pronamespace = 'public'::regnamespace AND pg_get_userbyid(p.proowner) = ANY(%s) "
                "UNION ALL SELECT pg_get_userbyid(t.typowner)::text, t.typname FROM pg_type t "
                "WHERE t.typnamespace = 'public'::regnamespace AND t.typtype <> 'c' "
                "AND pg_get_userbyid(t.typowner) = ANY(%s)", (runtime, runtime, runtime))
    owned = [tuple(r) for r in cur.fetchall()]
    return {"bootstrap": bootstrap, "owner": owner, "runtime_roles": runtime_roles,
            "runtime_db_settings": db_settings, "runtime_memberships": memberships, "runtime_owned": owned}


def read_app_catalog(cur) -> dict:
    """Catalog reads for the app's runtime roles (HUD-438, design 3.3)."""
    from backend.services import app_rls
    runtime = list(app_rls.RUNTIME_ROLES)
    roles_part = read_runtime_roles(cur)
    # Anything a runtime role holds outside public (public is app_rls's to plan).
    cur.execute(
        "SELECT n.nspname, c.relname, pg_get_userbyid(x.grantee)::text, x.privilege_type "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "CROSS JOIN LATERAL aclexplode(c.relacl) x "
        f"WHERE {_SYSTEM_SCHEMA} AND n.nspname <> 'public' AND x.grantee <> 0 "
        "AND pg_get_userbyid(x.grantee) = ANY(%s)", (runtime,))
    elsewhere = [tuple(r) for r in cur.fetchall()]
    cur.execute(
        "SELECT n.nspname, p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')', "
        "p.prosecdef, p.proconfig, "
        "COALESCE(ARRAY(SELECT CASE WHEN x.grantee = 0 THEN 'public' ELSE pg_get_userbyid(x.grantee)::text END "
        "               FROM aclexplode(p.proacl) x WHERE x.privilege_type = 'EXECUTE'), ARRAY['public']), "
        "p.proacl IS NULL, "
        "EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid "
        "        AND d.deptype = 'e'), pg_get_userbyid(p.proowner)::text "
        "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        f"WHERE {_SYSTEM_SCHEMA}")
    functions = [{"schema": r[0], "sig": r[1], "secdef": bool(r[2]), "config": list(r[3] or []),
                  "execute": set(r[4]) | ({"public"} if r[5] else set()), "extension": bool(r[6]),
                  "owner": r[7]} for r in cur.fetchall()]
    cur.execute(
        "SELECT n.nspname, CASE WHEN x.grantee = 0 THEN 'public' ELSE pg_get_userbyid(x.grantee)::text END, "
        "x.privilege_type, pg_get_userbyid(n.nspowner)::text FROM pg_namespace n "
        "CROSS JOIN LATERAL aclexplode(COALESCE(n.nspacl, acldefault('n', n.nspowner))) x "
        f"WHERE {_SYSTEM_SCHEMA}")
    schema_acl = [tuple(r) for r in cur.fetchall()]
    cur.execute("SELECT pg_get_userbyid(d.defaclrole)::text, COALESCE(n.nspname, '*'), d.defaclobjtype, "
                "d.defaclacl::text FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace")
    default_acl = [tuple(r) for r in cur.fetchall()]
    cur.execute("SELECT c.relname, COALESCE(c.reloptions, '{}') FROM pg_class c "
                "WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'v'")
    views = {r[0]: list(r[1]) for r in cur.fetchall()}
    cur.execute("SELECT c.relname, a.attname FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid "
                "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0] "
                "WHERE c.relnamespace = 'public'::regnamespace")
    lead: dict = {}
    for t, col in cur.fetchall():
        lead.setdefault(t, set()).add(col)
    cur.execute(
        "WITH RECURSIVE m(member) AS ("
        "  SELECT a.member FROM pg_auth_members a JOIN pg_roles g ON g.oid = a.roleid "
        "  WHERE g.rolname IN ('pg_read_all_stats', 'pg_monitor') "
        "  UNION SELECT a.member FROM pg_auth_members a JOIN m ON a.roleid = m.member) "
        "SELECT DISTINCT pg_get_userbyid(member)::text FROM m")
    stats_readers = sorted(r[0] for r in cur.fetchall() if not r[0].startswith("pg_"))
    return {**roles_part,
            "runtime_elsewhere": elsewhere, "functions": functions, "schema_acl": schema_acl,
            "default_acl": default_acl, "views": views, "lead_columns": lead,
            "stats_readers": stats_readers, "app": app_rls.read(cur)}


def expected_policies(catalog: dict, *, owned, parent_owned: dict, shared, carried: dict | None = None,
                      gated: dict | None = None, pref_gated: dict | None = None) -> tuple[dict, set]:
    """({table: USING upkeep wants}, {tables granted plainly}) from dna_server's
    lists (`dna_server.reader_lists()`), through sql_reader.desired so the two
    checks can't disagree on what "right" is. Pure: reads only `catalog`."""
    gated = {t: v for t, v in (gated or {}).items() if t in owned}
    pref_gated = {t: k for t, k in (pref_gated or {}).items() if t in owned}
    state = {"tables": {n: {"kind": r["kind"], "has_owner": r["has_user_id"]}
                        for n, r in catalog["relations"].items()},
             "columns": catalog.get("columns", {})}
    return sql_reader.desired(state, set(owned), parent_owned, set(shared), carried or {}, gated, pref_gated)


def _policed(name: str, rel: dict, policies: dict, using: str | None, group: str,
             app_policies: dict | None = None) -> list[str]:
    """Why `name` is not policed for readers as wanted; empty when it is.
    `using` is what upkeep makes the policy from (None: no list names it)."""
    why = []
    if not rel["rls"]:
        why.append("row-level security is off")
    pols = policies.get(name, [])
    ours = [p for p in pols if p["name"] == POLICY]
    if not ours:
        why.append(f"no {POLICY} policy")
    else:
        p = ours[0]
        if not p.get("permissive", True):
            why.append(f"{POLICY} is restrictive, not permissive")
        if p["cmd"] not in ("r", "*") or p["roles"] != [group]:
            why.append(f"{POLICY} is not a SELECT policy for {group} alone")
        # Postgres stores a deparsed qual, so the marker upkeep writes in the
        # comment ties the two together (sql_reader.policy_marker): a policy
        # recreated by hand, USING (true) say, no longer matches.
        if using is not None and p.get("comment") != sql_reader.policy_marker(using, p.get("qual") or ""):
            why.append(f"{POLICY}'s USING is not the one upkeep wants")
    # Permissive policies OR together: any other that can apply to a SELECT
    # widens what a reader sees, whichever role it names.
    # The one exception (HUD-438): the app's own audiences' policies, exactly
    # as app_rls makes them on this table: name, roles, command and marker.
    from backend.services import app_rls
    mine = (app_policies or {}).get(name, {})
    for p in pols:
        if p["name"] != POLICY and p.get("permissive", True) and p["cmd"] in ("r", "*"):
            if app_rls.matches(mine.get(p["name"]), p):
                continue
            why.append(f"another permissive policy {p['name']} ({', '.join(p['roles']) or 'no roles'})")
    return why


def catalog_problems(catalog: dict, *, expected: dict, granted: set, parent_owned: dict,
                     exempt: dict | None = None, privileged_ok: set | frozenset = frozenset(),
                     app_role: str | None = None, group: str = GROUP, app=None,
                     runtime_login_ok: bool = False) -> list[str]:
    """Every way the catalog falls short; empty when it doesn't. Pure: no database.

    catalog       what read_catalog returned.
    expected      {table: USING} upkeep polices (expected_policies()[0]).
    granted       tables granted to readers plainly (expected_policies()[1]).
    parent_owned  {child: (parent, key)} (dna_server._SQL_PARENT_OWNED), for the wording.
    exempt        {table: reason}: a user_id and no policy (default EXEMPT).
    privileged_ok roles allowed SUPERUSER or BYPASSRLS (the bootstrap superuser).
    app_role      the role the app connects as; it must hold neither.
    app           app_rls.Wanted (app_rls.desired_from_lists): when given, the
                  app's own roles are checked too (app_problems), and their
                  policies are the one exception to "no other permissive
                  policy" beside the reader one.
    runtime_login_ok  the runtime roles may have LOGIN (from HUD-438 (c))."""
    exempt = EXEMPT if exempt is None else exempt
    rels, policies, roles = catalog["relations"], catalog["policies"], catalog["roles"]
    out: list[str] = []

    # 1. Every user_id table, listed or not; every policed one.
    for name in sorted(rels):
        rel = rels[name]
        if rel["kind"] not in _TABLE_KINDS or name in exempt:
            continue
        if name in expected:
            why = _policed(name, rel, policies, expected[name], group, app.policies if app else None)
            if why:
                via = f"owned through {parent_owned[name][0]}" if name in parent_owned else "policed"
                out.append(f"{name}: {via} but {', '.join(why)}")
        elif rel["has_user_id"] and name not in granted:
            why = _policed(name, rel, policies, None, group, app.policies if app else None)
            out.append(f"{name}: has user_id but is in no reader list"
                       + (f" and {', '.join(why)}" if why else "") + " (police it, or exempt it with a reason)")
        elif rel["has_user_id"]:
            out.append(f"{name}: has user_id but is granted to readers as shared reference data")

    # 2. Exemptions must be true.
    for name, reason in sorted(exempt.items()):
        rel = rels.get(name)
        if rel is None or not rel["has_user_id"] or rel["kind"] not in _TABLE_KINDS:
            out.append(f"{name}: exempt ({reason}) but matches no table with a user_id; drop the exemption")

    # 3. What readers can read: only what upkeep grants, SELECT on the whole
    #    table, to the group. Anything else, any role, any column, any kind.
    wanted = set(expected) | set(granted)
    stray: dict = {}
    for schema, rel_name, column, grantee, privilege, *rest in catalog.get("reader_grants", []):
        grantable = bool(rest and rest[0])
        if (schema == "public" and rel_name in wanted and column is None
                and grantee == group and privilege == "SELECT" and not grantable):
            continue
        where = rel_name if schema == "public" else f"{schema}.{rel_name}"
        who = "PUBLIC (every role)" if grantee == "public" else grantee
        stray.setdefault(where, []).append(f"{privilege} to {who}" + (f" on column {column}" if column else "")
                                           + (" WITH GRANT OPTION" if grantable else ""))
    for where, held in sorted(stray.items()):
        rel = rels.get(where)
        what = ", ".join(sorted(set(held)))
        if where in exempt:
            out.append(f"{where}: exempt from a policy, but readers can read it ({what}); "
                       "that reads every person's rows")
        elif rel is not None and rel["kind"] not in _TABLE_KINDS:
            via = f"owned through {parent_owned[where][0]}, " if where in parent_owned else ""
            out.append(f"{where}: {via}a view, materialized view or foreign table readers can read ({what}); "
                       "it runs past row-level security")
        else:
            out.append(f"{where}: readers hold {what}, outside what upkeep grants")

    # 4. Memberships: a person's reader role is a member of the group, and
    #    nothing else is a member of anything.
    for member, role in catalog.get("memberships", []):
        if role == group and re.match(sql_reader._READER_ROLE_RE, member):
            continue
        out.append(f"role {member} is a member of {role}; readers would hold whatever {role} holds")

    # 5. Roles.
    for name, flags in sorted(roles.items()):
        held = [f for f, on in (("SUPERUSER", flags["superuser"]), ("BYPASSRLS", flags["bypassrls"])) if on]
        if held and name not in privileged_ok:
            out.append(f"role {name} has {' and '.join(held)}, which reads past every policy")
    if app_role is not None:
        if app_role not in roles:
            out.append(f"app role {app_role} does not exist")
        elif roles[app_role]["superuser"] or roles[app_role]["bypassrls"]:
            out.append(f"app role {app_role} is a superuser or has BYPASSRLS")
    if app is not None:
        out += app_problems(catalog, app, runtime_login_ok=runtime_login_ok)
    return out


def _describe(rel: str, a: tuple, have: dict) -> str | None:
    kind = a[0]
    if kind == "rls_on":
        return f"{rel}: row-level security is off, and the app's policies need it"
    if kind == "no_force":
        return f"{rel}: FORCE row-level security is set"
    if kind == "drop":
        return f"{rel}: policy {a[1]} is not what app upkeep makes (name, role, command, USING or WITH CHECK)"
    if kind == "create":
        if a[1].name in have:
            return None   # reported by its drop
        return f"{rel}: no {a[1].name} policy for {a[1].role}"
    if kind == "grants":
        return f"{rel}: {a[1]}'s privileges are not exactly {', '.join(sorted(a[2])) or 'none'}"
    if kind == "columns":
        if a[3] == a[4]:
            if len(a) > 5 and a[5]:
                return f"{rel}: {a[1]}'s {a[2]} is on columns {', '.join(sorted(a[3]))} WITH GRANT OPTION"
            return None   # re-granted after a table-level repair; the grants line reports it
        return (f"{rel}: {a[1]}'s {a[2]} is on columns {', '.join(sorted(a[3])) or 'none'}, "
                f"wanted {', '.join(sorted(a[4])) or 'none'}")
    if kind == "public_revoke":
        return f"{rel}: {a[1]} granted to PUBLIC, which every role holds"
    if kind == "seq":
        return f"{rel}: {a[2]}'s sequence privileges are not exactly {', '.join(sorted(a[3])) or 'none'}"
    return f"{rel}: {a}"


def runtime_role_problems(catalog: dict, *, login_ok: bool = False) -> list[str]:
    """Why the runtime roles aren't safe to log in as (HUD-438): flags,
    role-level settings, memberships. Pure. This is the check that refuses a
    boot with HH_DB_ROLE=app (database.refuse_unsafe_db_role). It is not
    sql_reader.role_problems, which wants membership of hh_readers, the
    opposite of what these roles may have."""
    from backend.services import app_rls
    runtime = set(app_rls.RUNTIME_ROLES)
    owner, bootstrap = catalog.get("owner"), catalog.get("bootstrap")
    out: list[str] = []
    for r in sorted(runtime):
        f = catalog["runtime_roles"].get(r)
        if f is None:
            out.append(f"role {r} does not exist")
            continue
        bad = [k.upper() for k in ("superuser", "inherit", "createrole", "createdb", "replication", "bypassrls")
               if f[k]]
        if f["login"] and not login_ok:
            bad.append("LOGIN (before HUD-438 (c))")
        if bad:
            out.append(f"role {r} has {', '.join(bad)}")
        if f["config"] or catalog["runtime_db_settings"].get(r):
            out.append(f"role {r} has role-level settings")
    for role, member, admin, inherit, set_, grantor in catalog["runtime_memberships"]:
        if (role in runtime and member == owner and admin and not inherit and not set_
                and grantor == bootstrap):
            continue   # Postgres 16's grant of a new role to its creator, WITH ADMIN, nothing else
        out.append(f"membership: {member} in {role} (admin={admin}, inherit={inherit}, set={set_}, by {grantor}); "
                   "a runtime role is a member of nothing and held by nobody but the owner")
    for owner_role, name in sorted(catalog.get("runtime_owned", [])):
        out.append(f"{owner_role} owns {name} in public; an owner reads past row-level security")
    return out


# An equality against the exact expression that reads a presented credential
# (as Postgres deparses app_rls.AUTH_EMAIL and _key). `IS NOT NULL` on the
# setting names it too, and matches every row.
_KEY_EQUALITY = re.compile(r"=\s*\(\s*SELECT\s+(NULLIF\(\s*(pg_catalog\.)?current_setting\('hh\.auth_email'|"
                           r"(pg_catalog\.)?substr\(k\.v,)")


def _auth_problems(st: dict) -> list[str]:
    """hh_auth's standing rules, over what the catalog holds (design 3.4)."""
    from backend.services import app_rls
    out: list[str] = []
    for t, pols in sorted(st["policies"].items()):
        for p in pols:
            if p["name"] not in (app_rls.P_AUTH, app_rls.P_AUTH_UPDATE, app_rls.P_AUTH_INVITE):
                continue
            wanted = [p.get("qual")] if p["cmd"] != "a" else []
            wanted += [p.get("withcheck")] if p["cmd"] != "r" else []
            if not all(_KEY_EQUALITY.search(expr or "") for expr in wanted):
                out.append(f"{t}: {p['name']} doesn't compare the presented credential in USING and WITH CHECK")
    for rel, column, role, priv in st["column_grants"]:
        if role != app_rls.AUTH:
            continue
        if priv == "SELECT" and column in app_rls.AUTH_NEVER_SELECT:
            out.append(f"{rel}: hh_auth can read {column}, a provider token")
        if priv == "UPDATE" and column in app_rls.AUTH_NEVER_UPDATE:
            out.append(f"{rel}: hh_auth can UPDATE {column}, which moves a row to another owner or identity")
    for (rel, role), held in sorted(st["grants"].items()):
        extra = set(held["privs"]) - {"DELETE"}
        if role == app_rls.AUTH and extra and rel in st["relations"]:
            out.append(f"{rel}: hh_auth holds table-level {', '.join(sorted(extra))}; its grants are per column")
    rels = st["relations"]
    for t, spec in sorted(app_rls.AUTH_SPEC.items()):
        have = rels.get(t, {}).get("columns")
        if have:
            missing = sorted((spec.select | spec.insert | spec.update) - set(have))
            if missing:
                out.append(f"{t}: AUTH_SPEC names columns that don't exist: {', '.join(missing)}")
    return out


def app_problems(catalog: dict, want, *, runtime_login_ok: bool = False) -> list[str]:
    """The app's own roles (HUD-438): what app upkeep would still change, and
    every role, membership, function, schema privilege, view, default
    privilege and index rule the design names (3.3). Pure."""
    from backend.services import app_rls
    st = catalog["app"]
    out: list[str] = []
    runtime = set(app_rls.RUNTIME_ROLES)

    # 1. Policies, RLS, grants, column grants, sequences: exactly as upkeep.
    for rel, acts in sorted(app_rls.plan(st, want).items()):
        have = {p["name"] for p in st["policies"].get(rel, [])}
        for a in acts:
            msg = _describe(rel, a, have)
            if msg:
                out.append(msg)
    # 2. Every plain table with a user_id is policed for hh_app, or exempt
    #    from it with a reason; an exemption must match a table.
    rels = st["relations"]
    for t, r in sorted(rels.items()):
        if r["kind"] in _TABLE_KINDS and r["has_user_id"] and t not in want.policies and t not in want.exempt:
            out.append(f"{t}: has user_id but no hh_app policy (police it in app_rls, or exempt it in APP_EXEMPT)")
    for t, reason in sorted(app_rls.APP_EXEMPT.items()):
        if not (t in rels and rels[t]["has_user_id"] and rels[t]["kind"] in _TABLE_KINDS):
            out.append(f"{t}: app-exempt ({reason}) but matches no table with a user_id; drop it")
    # 3. No other permissive policy applies to a runtime role: not one that
    #    names it, and not one that names PUBLIC (a CREATE POLICY with no TO
    #    clause is stored as PUBLIC, and opened mcp_tokens to hh_app in the
    #    review's probe). Permissive policies OR together, so any of them
    #    widens what hh_app reads.
    for t, name, roles in app_rls.open_policies(st, want):
        if name in app_rls.AUDIENCE and set(roles) <= runtime:
            continue   # one of ours, made wrong: reported by its plan above
        out.append(f"{t}: policy {name} applies to {', '.join(r for r in roles if r == 'public' or r in runtime)}, "
                   "and app upkeep didn't make it")
    # 3a. An own-rows or team policy checks writes exactly as it filters
    #     reads: its stored WITH CHECK is its stored USING. Independent of
    #     what upkeep wants, so a wanted set that drifted (WITH CHECK (true)
    #     on users, QA's mutant) is caught by the catalog itself.
    for t, pols in sorted(st["policies"].items()):
        for p in pols:
            if (p["name"] in (app_rls.P_OWN, app_rls.P_TEAM) and p.get("withcheck") != p.get("qual")
                    and t not in app_rls.OWN_CHECKS):
                out.append(f"{t}: {p['name']}'s WITH CHECK ({p.get('withcheck')}) is not its USING; "
                           "a write could leave the rows it may read")
    # 3b. Every materialized view with a user_id is one the fixed refresh
    #     covers, or a deletion would leave its rows behind.
    from backend.services.genome_views import GENOME_VIEWS
    for t, r in sorted(rels.items()):
        if r["kind"] == "m" and r["has_user_id"] and t not in GENOME_VIEWS:
            out.append(f"{t}: a materialized view with a user_id that hh_admin.refresh_genome_views() "
                       "doesn't refresh; a deletion would leave its rows")
    # 3c. hh_auth reaches only what the presented credential matches, by
    #     column. Read from the catalog itself, so a wanted set that drifted
    #     (an AuthSpec with USING (true), a token column added) is caught.
    out += _auth_problems(st)
    # 4. The roles: flags, settings, memberships.
    out += runtime_role_problems(catalog, login_ok=runtime_login_ok)
    for schema, rel, grantee, priv in catalog["runtime_elsewhere"]:
        out.append(f"{schema}.{rel}: {grantee} holds {priv} outside public")
    # 5. Functions.
    seen = set()
    for fn in catalog["functions"]:
        key = (fn["schema"], fn["sig"])
        execute = fn["execute"] - {fn["owner"]}
        if key in DEFINERS or key in CONTEXT_FUNCTIONS:
            seen.add(key)
            definer = key in DEFINERS
            who = DEFINERS.get(key) or CONTEXT_FUNCTIONS[key]
            if fn["secdef"] != definer:
                out.append(f"{key[0]}.{key[1]}: SECURITY DEFINER is {fn['secdef']}, wanted {definer}")
            if fn["config"] != PINNED:
                out.append(f"{key[0]}.{key[1]}: search_path is {fn['config'] or 'unset'}, wanted {PINNED[0]}")
            if execute != who:
                out.append(f"{key[0]}.{key[1]}: executable by {', '.join(sorted(execute)) or 'nobody'}, "
                           f"wanted {', '.join(sorted(who))}")
        elif fn["secdef"] and not fn["extension"]:
            out.append(f"{key[0]}.{key[1]}: SECURITY DEFINER outside the listed few (rls_catalog.DEFINERS); "
                       "it runs as its owner, past every policy")
        elif fn["schema"] == "hh_admin":
            out.append(f"hh_admin.{key[1]}: a function in hh_admin that isn't listed")
    for key in sorted(set(DEFINERS) | set(CONTEXT_FUNCTIONS)):
        if key not in seen:
            out.append(f"{key[0]}.{key[1]}: missing")
    # 6. Schemas: nobody but the owner creates; hh_admin is used by its callers only.
    usage_admin = set()
    for schema, grantee, priv, schema_owner in catalog["schema_acl"]:
        if grantee == schema_owner:
            continue
        if priv == "CREATE" and (grantee == "public" or grantee in runtime or grantee.startswith(GROUP)
                                 or re.match(sql_reader._READER_ROLE_RE, grantee)):
            out.append(f"schema {schema}: {grantee} may CREATE in it")
        if schema == "hh_admin" and priv == "USAGE":
            usage_admin.add(grantee)
    if any(s == "hh_admin" for s, *_ in catalog["schema_acl"]) and usage_admin != HH_ADMIN_USAGE:
        out.append(f"schema hh_admin: USAGE held by {', '.join(sorted(usage_admin)) or 'nobody'}, "
                   f"wanted {', '.join(sorted(HH_ADMIN_USAGE))}")
    # 7. Views run as their reader.
    from . import app_rls
    for v, opts in sorted(catalog["views"].items()):
        if v in app_rls.APP_MATVIEW_VIEWS:
            if not any(o in ("security_barrier=true", "security_barrier=on", "security_barrier=1") for o in opts):
                out.append(f"{v}: not a security-barrier view, so a function in a query can see past its filter")
            continue
        if not any(o in ("security_invoker=true", "security_invoker=on", "security_invoker=1") for o in opts):
            out.append(f"{v}: a view that runs as its owner (not security_invoker), past every policy")
    # 8. No default privileges: a new table gets nothing until upkeep lists it.
    for role, schema, objtype, acl in catalog["default_acl"]:
        out.append(f"default privileges for {role} in {schema} on {objtype}: {acl}")
    # 9. Every own-rows policy has an index led by the column it compares.
    for t, pols in sorted(want.policies.items()):
        w = pols.get(app_rls.P_OWN)
        if w is None:
            continue
        if w.using == app_rls.OWN:
            col = "user_id"
        elif w.using == app_rls.OWN_USERS:
            col = "id"
        else:
            col = w.using.split(" ", 1)[0]
        if col not in catalog["lead_columns"].get(t, set()):
            out.append(f"{t}: no index led by {col}, which its policy compares on every query")
    return out


# The last run of the whole check in this process (`run_and_note`), for the
# operator's health detail. {} until it has run.
_last_check: dict = {}


def last_check() -> dict:
    return dict(_last_check)


# Roles Fly Postgres manages and the app doesn't, allowed SUPERUSER or
# BYPASSRLS beside the bootstrap role (confirmed against production).
FLY_MANAGED_ROLES = frozenset({"postgres", "flypgadmin", "repluser", "repmgr"})


def run_and_note(cur, lists: dict, *, runtime_login_ok: bool = False) -> list[str]:
    """Run the whole check once, as startup does (dna_server.prepare_sql_readers),
    and remember when and how many it found. Catalog reads only; problems are
    logged by name (tables and roles, never a row). Reporting, not gating:
    refusing a boot over it comes with the flip (HUD-438 (c))."""
    import logging
    from datetime import datetime, timezone
    from backend.services import app_rls
    catalog = read_catalog(cur)
    expected, granted = expected_policies(catalog, owned=lists["owned"], parent_owned=lists["parent_owned"],
                                          shared=lists["shared"], carried=lists.get("carried"),
                                          gated=lists.get("gated"), pref_gated=lists.get("pref_gated"))
    relations = {n: {"kind": r["kind"], "has_user_id": r["has_user_id"], "columns": r["columns"]}
                 for n, r in catalog["app"]["relations"].items()}
    found = catalog_problems(catalog, expected=expected, granted=granted, parent_owned=lists["parent_owned"],
                             privileged_ok={catalog["bootstrap"]} | FLY_MANAGED_ROLES, app_role=catalog["current_user"],
                             app=app_rls.desired_from_lists(relations, lists), runtime_login_ok=runtime_login_ok)
    _last_check.update({"at": datetime.now(timezone.utc).isoformat(), "problems": len(found)})
    if found:
        logging.getLogger(__name__).error("rls_catalog: %d problem(s): %s", len(found), "; ".join(found[:20]))
    return found


def notices(catalog: dict) -> list[str]:
    """Reported, not failed (design: threat model, finding 12)."""
    out = ["pg_stat_activity: every connection of one role sees the query text of that role's other "
           "connections, literal values included; at HUD-438 (c) that is all of hh_app's requests. "
           "Members of pg_read_all_stats see every role's."]
    if catalog.get("stats_readers"):
        out.append(f"pg_read_all_stats / pg_monitor members: {', '.join(catalog['stats_readers'])}")
    return out


def summary(catalog: dict, *, expected: dict, exempt: dict | None = None, app=None) -> dict:
    """Counts for a report line. `app`: app_rls.Wanted, so the app's own
    policies count as the accepted exception, as in catalog_problems."""
    exempt = EXEMPT if exempt is None else exempt
    rels, policies = catalog["relations"], catalog["policies"]
    owned = [n for n, r in rels.items() if r["has_user_id"] and r["kind"] in _TABLE_KINDS]
    app_pol = app.policies if app is not None else None
    ok = [n for n in expected if n in rels and not _policed(n, rels[n], policies, expected[n], GROUP, app_pol)]
    return {"user_id_tables": len(owned), "policed": len(ok), "policed_with_user_id": len(set(ok) & set(owned)),
            "exempt": len([n for n in owned if n in exempt])}
