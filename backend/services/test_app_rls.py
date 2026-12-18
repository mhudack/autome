#!/usr/bin/env python3
"""What app upkeep wants, and when it says a policy is wrong (HUD-438 a2).

`python backend/services/test_app_rls.py`. Pure: desired() over synthetic
relations, matches() and its marker, plan() over synthetic catalog states.
backend/test_rls_catalog_pg.py and backend/test_app_rls_pg.py prove the same
on a real Postgres.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import app_rls as A  # noqa: E402

FAILS: list[str] = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


RELS = {
    "food_log": {"kind": "r", "has_user_id": True},
    "users": {"kind": "r", "has_user_id": False,
              "columns": {"id", "email", "kind", "slug", "analytics_id", "name", "activated_at",
                          "activation_sources", "activation_client"}},
    "gnomad_frequencies": {"kind": "r", "has_user_id": False},
    "blood_test_reports": {"kind": "r", "has_user_id": True},
    "blood_test_results": {"kind": "r", "has_user_id": False},
    "tasks": {"kind": "r", "has_user_id": False},
    "mcp_tokens": {"kind": "r", "has_user_id": True},
    "snpedia_annotations": {"kind": "r", "has_user_id": False},
    "geocode_cache": {"kind": "r", "has_user_id": False},
    "user_clinvar_variants": {"kind": "m", "has_user_id": True},
    "user_clinvar_rsid_decoys": {"kind": "v", "has_user_id": True},
    "dedupe_log_m213": {"kind": "r", "has_user_id": True},
    "waitlist": {"kind": "r", "has_user_id": False},
    "brand_new_person_table": {"kind": "r", "has_user_id": True},
}
LISTS = dict(owned={"food_log", "blood_test_reports"},
             parent_owned={"blood_test_results": ("blood_test_reports", "report_id")},
             shared={"snpedia_annotations"}, carried={"gnomad_frequencies": "rsid IS NOT NULL"})


def test_desired():
    w = A.desired(RELS, **LISTS)
    own = w.policies["food_log"][A.P_OWN]
    check("an owned table: hh_app_own_rows FOR ALL to hh_app, USING and WITH CHECK on user_id",
          own.role == "hh_app" and own.cmd == "*" and own.using == A.OWN and own.check == A.OWN)
    check("and DML for hh_app, SELECT for hh_ops under a reason",
          w.grants[("food_log", "hh_app")] == A.DML and w.grants[("food_log", "hh_ops")] == frozenset({"SELECT", "DELETE"})
          and w.policies["food_log"][A.P_OPS].using == A.ops_all_using("user_id = " + A.OPS_SUBJECT) and w.policies["food_log"][A.P_OPS].cmd == "r")
    check("a table with a user_id that no list names is still policed (fails closed for hh_app)",
          A.P_OWN in w.policies["brand_new_person_table"])
    child = w.policies["blood_test_results"][A.P_OWN]
    want_child = ("report_id IN (SELECT blood_test_reports.id FROM public.blood_test_reports "
                  "WHERE blood_test_reports.user_id = (SELECT public.hh_app_user_id()))")
    check("a parent-owned child goes through its parent's own rows, exactly (QA Q15)",
          child.using == want_child, child.using)
    check("for writes too", child.check == want_child)
    users = w.policies["users"][A.P_OWN]
    check("users: own row by id, for writes too (WITH CHECK is the same id = me)",
          users.using == A.OWN_USERS and users.check == A.OWN_USERS and users.cmd == "*")
    check("users: table-level SELECT only (no INSERT, no DELETE, no table-wide UPDATE)",
          w.grants[("users", "hh_app")] == A.READ)
    check("every own-rows and team policy checks writes exactly as it filters reads",
          all(x.check == x.using for pols in w.policies.values() for n, x in pols.items()
              if n in (A.P_OWN, A.P_TEAM)))
    upd = w.column_grants.get(("users", "hh_app", "UPDATE"), frozenset())
    check("users: UPDATE only on the columns the app writes", upd == A.USERS_UPDATE_COLUMNS, sorted(upd))
    check("never on id, kind, slug, email or analytics_id",
          not (upd & {"id", "kind", "slug", "email", "analytics_id"}))
    narrow = dict(RELS, users=dict(RELS["users"], columns={"id", "activated_at"}))
    check("a column the table doesn't have is not granted",
          A.desired(narrow, **LISTS).column_grants[("users", "hh_app", "UPDATE")] == {"activated_at"})
    check("carried reference tables: RLS required, hh_app reads them, hh_ops holds nothing",
          "gnomad_frequencies" in w.rls and "UPDATE" not in w.grants[("gnomad_frequencies", "hh_app")]
          and "DELETE" not in w.grants[("gnomad_frequencies", "hh_app")]
          and w.policies["gnomad_frequencies"][A.P_APP_CARRIED_INSERT].check == "true"
          and A.P_APP_CARRIED in w.policies["gnomad_frequencies"] and ("gnomad_frequencies", "hh_ops") not in w.grants)
    team = w.policies["tasks"][A.P_TEAM]
    check("a team table: hh_app_team by principal kind, no person's rows",
          team.using == A.TEAM and "agent" in team.using and "operator" in team.using
          and A.P_OWN not in w.policies["tasks"])
    check("a credential table: own rows for hh_app, for hh_ops only account.delete's DELETE and revoke",
          A.P_OWN in w.policies["mcp_tokens"] and A.P_OPS not in w.policies["mcp_tokens"]
          and w.grants.get(("mcp_tokens", "hh_ops")) == frozenset({"DELETE"})
          and "SELECT" not in w.grants[("mcp_tokens", "hh_ops")])
    check("shared reference data: SELECT, no policy",
          w.grants[("snpedia_annotations", "hh_app")] == A.READ and "snpedia_annotations" not in w.policies)
    check("geocode_cache: read and insert only (no UPDATE, no DELETE)",
          w.grants[("geocode_cache", "hh_app")] == {"SELECT", "INSERT"})
    check("a materialized view: nothing at all",
          "user_clinvar_variants" not in w.policies and ("user_clinvar_variants", "hh_app") not in w.grants)
    check("a listed view: SELECT (it is security_invoker)", w.grants[("user_clinvar_rsid_decoys", "hh_app")] == A.READ)
    check("an undo log: exempt from hh_app; only account.delete may remove its person's rows", "dedupe_log_m213" in w.exempt
          and ("dedupe_log_m213", "hh_app") not in w.grants and A.P_OWN not in w.policies["dedupe_log_m213"]
          and w.grants[("dedupe_log_m213", "hh_ops")] == frozenset({"SELECT", "DELETE"}) and A.P_OPS not in w.policies["dedupe_log_m213"])
    check("an auth table without a user_id: no table-level grant, hh_auth's key and the person's own address",
          ("waitlist", "hh_app") not in w.grants and {A.P_AUTH, A.P_APP_ADDRESS} <= set(w.policies["waitlist"]))
    check("RLS on for every policed table", {"food_log", "users", "tasks", "blood_test_results"} <= w.rls)
    check("hh_ops's table-level grants are SELECT, plus DELETE for account.delete; no INSERT or UPDATE at table level",
          all(p <= frozenset({"SELECT", "DELETE"}) for (t, r), p in w.grants.items() if r == "hh_ops"))
    check("every policy names one role, its audience's", all(
        A.AUDIENCE[n] == want.role for pols in w.policies.values() for n, want in pols.items()))


def _pol(w: A.Want, **over):
    p = {"name": w.name, "permissive": True, "cmd": w.cmd, "roles": (w.role,), "qual": w.using,
         "withcheck": w.check}
    p["comment"] = A.marker(w, p["qual"], p["withcheck"])
    p.update(over)
    return p


def test_matches():
    w = A.Want(A.P_OWN, "hh_app", "*", A.OWN, A.OWN)
    check("the policy upkeep made matches", A.matches(w, _pol(w)))
    check("WITH CHECK (true) under the old comment doesn't", not A.matches(w, _pol(w, withcheck="true")))
    check("no WITH CHECK at all doesn't", not A.matches(w, _pol(w, withcheck=None)))
    check("USING (true) under the old comment doesn't", not A.matches(w, _pol(w, qual="true")))
    check("a second role doesn't", not A.matches(w, _pol(w, roles=("hh_app", "hh_readers"))))
    check("a reader's role doesn't", not A.matches(w, _pol(w, roles=("hh_readers",))))
    check("restrictive doesn't", not A.matches(w, _pol(w, permissive=False)))
    check("another command doesn't", not A.matches(w, _pol(w, cmd="r")))
    check("no marker doesn't", not A.matches(w, _pol(w, comment=None)))
    check("another name doesn't", not A.matches(w, _pol(w, name="hh_app_other")))
    w2 = A.Want(A.P_OWN, "hh_app", "*", A.OWN_USERS, A.OWN_USERS)
    check("a marker made for other USING text doesn't", not A.matches(w2, _pol(w, name=A.P_OWN)))
    check("nothing wanted: nothing matches", not A.matches(None, _pol(w)))


def _state(w: A.Wanted, rels=RELS):
    st = {"relations": {n: dict(r, rls=n in w.rls, force=False) for n, r in rels.items()},
          "policies": {t: [_pol(x) for x in pols.values()] for t, pols in w.policies.items()},
          "grants": {k: {"privs": set(v), "grantable": False} for k, v in w.grants.items()},
          "column_grants": [(rel, col, role, priv) for (rel, role, priv), cols in (w.column_grants or {}).items()
                            for col in cols],
          "sequences": {"food_log": ["food_log_id_seq"]}, "seq_grants": {},
          "roles": list(A.RUNTIME_ROLES)}
    st["seq_grants"] = {k: set(v) for k, v in A.wanted_sequences(st, w).items()}
    return st


def test_plan():
    w = A.desired(RELS, **LISTS)
    st = _state(w)
    check("a catalog already as wanted plans nothing", A.plan(st, w) == {}, A.plan(st, w))
    st["relations"]["food_log"]["rls"] = False
    st["policies"]["food_log"][0]["withcheck"] = "true"
    st["grants"][("food_log", "hh_app")]["grantable"] = True
    st["grants"][("waitlist", "hh_app")] = {"privs": {"SELECT"}, "grantable": False}
    st["column_grants"].append(("users", "email", "hh_app", "SELECT"))
    st["column_grants"].append(("users", "kind", "hh_app", "UPDATE"))
    st["seq_grants"].pop(("food_log_id_seq", "hh_app"))
    st["policies"].setdefault("tasks", []).append(
        {"name": A.P_OPS, "permissive": True, "cmd": "r", "roles": ("hh_ops",), "qual": "true",
         "withcheck": None, "comment": None})
    p = A.plan(st, w)
    acts = {(rel, a[0]) for rel, items in p.items() for a in items}
    check("RLS off is turned on", ("food_log", "rls_on") in acts)
    check("a loosened policy is dropped and recreated", ("food_log", "drop") in acts and ("food_log", "create") in acts)
    check("a grant WITH GRANT OPTION is redone", ("food_log", "grants") in acts)
    check("a grant nothing wants is revoked",
          any(a == ("grants", "hh_app", frozenset()) for a in p.get("waitlist", [])), p.get("waitlist"))
    cols = [a for a in p.get("users", []) if a[0] == "columns"]
    check("a stray column grant is revoked, and UPDATE ends up exactly on the allowed columns",
          any(a[1:3] == ("hh_app", "SELECT") and a[4] == frozenset() for a in cols)
          and any(a[1:3] == ("hh_app", "UPDATE") and a[4] == A.USERS_UPDATE_COLUMNS for a in cols), cols)
    check("a missing sequence USAGE is granted", ("food_log_id_seq", "seq") in acts)
    check("a duplicate audience policy is replaced", ("tasks", "drop") in acts)


def test_open_policies():
    """A policy with no TO clause is stored as PUBLIC and applies to hh_app
    (a2a review): reported, whatever its name or command; only the app's own,
    exactly as made, are not."""
    w = A.desired(RELS, **LISTS)
    st = _state(w)
    check("a catalog as wanted has no open policy", A.open_policies(st, w) == [])
    st["policies"].setdefault("mcp_tokens", []).append(
        {"name": "evil", "permissive": True, "cmd": "*", "roles": ("public",), "qual": "true",
         "withcheck": None, "comment": None})
    st["policies"].setdefault("tasks", []).append(
        {"name": "evil2", "permissive": True, "cmd": "r", "roles": ("hh_app",), "qual": "true",
         "withcheck": None, "comment": None})
    st["policies"]["food_log"].append(
        {"name": A.P_OWN, "permissive": True, "cmd": "*", "roles": ("public",), "qual": "true",
         "withcheck": "true", "comment": None})
    st["policies"]["food_log"].append(
        {"name": "narrowing", "permissive": False, "cmd": "*", "roles": ("public",), "qual": "true",
         "withcheck": None, "comment": None})
    got = {(t, n) for t, n, _ in A.open_policies(st, w)}
    check("a PUBLIC policy on a credential table is reported", ("mcp_tokens", "evil") in got, got)
    check("a policy naming hh_app on a team table is reported", ("tasks", "evil2") in got, got)
    check("an app-named policy made open to PUBLIC is reported", ("food_log", A.P_OWN) in got, got)
    check("a restrictive policy (it only narrows) is not", ("food_log", "narrowing") not in got, got)


def test_lists_are_disjoint_and_named():
    check("team, credential and exempt sets don't overlap",
          not (A.TEAM_TABLES & A.CREDENTIAL_TABLES) and not (set(A.APP_EXEMPT) & (A.TEAM_TABLES | A.CREDENTIAL_TABLES)))
    check("every shared table the app writes is shared",
          set(A.APP_WRITES_SHARED) <= A.APP_SHARED_EXTRA | {"gnomad_frequencies", "alphagenome_avi_scores"})
    check("no shared table the app writes allows DELETE",
          all("DELETE" not in v for v in A.APP_WRITES_SHARED.values()))
    import re
    for pol in (A.OWN, A.OWN_USERS, A.TEAM, A.ops_all_using()):
        check(f"{pol[:40]}… reads the context through a scalar subquery (once per query)",
              re.search(r"\(SELECT public\.hh_\w+\(\)\)", pol) is not None)


def test_auth_spec():
    rels = {t: {"kind": "r", "has_user_id": False} for t in A.AUTH_SPEC}
    w = A.desired(rels, owned=set(), parent_owned={}, shared=set(), carried={})
    for t, spec in A.AUTH_SPEC.items():
        if spec.insert_check is None:
            check(f"{t}: hh_auth_keyed, FOR ALL, TO hh_auth", w.policies[t][A.P_AUTH] == A.Want(
                A.P_AUTH, A.AUTH, "*", spec.using, spec.check))
        check(f"{t}: RLS on", t in w.rls)
        check(f"{t}: USING and WITH CHECK read the presented credential",
              "hh.auth_" in spec.using and "hh.auth_" in spec.check and "true" not in spec.using.lower().split("current_setting")[0])
        check(f"{t}: nothing granted at table level but DELETE",
              w.grants.get((t, A.AUTH), frozenset()) <= {"DELETE"} and ("DELETE" in w.grants.get((t, A.AUTH), ())) == spec.delete)
        check(f"{t}: column grants are the spec's",
              w.column_grants.get((t, A.AUTH, "SELECT")) == spec.select
              and w.column_grants.get((t, A.AUTH, "INSERT"), frozenset()) == spec.insert
              and w.column_grants.get((t, A.AUTH, "UPDATE"), frozenset()) == spec.update)
        check(f"{t}: UPDATE never covers an owner or identity column", not (spec.update & A.AUTH_NEVER_UPDATE))
        check(f"{t}: nothing selects a provider token", not (spec.select & A.AUTH_NEVER_SELECT))
    check("an unset, empty or other-table credential matches nothing",
          "NULLIF" in A.AUTH_EMAIL and all(f"'{t}:'" in A._key(t) and "length" in A._key(t) for t in ("mcp_tokens", "oauth_states")))
    check("users is reached through its own address, an identity, bio-age card or invite code",
          all(x in A.AUTH_SPEC["users"].using for x in ("user_identities", "bio_age_cards", "invite_codes")))
    check("but a write is checked on the address alone", A.AUTH_SPEC["users"].check == A._BY_EMAIL)
    check("no column grant on a table the spec doesn't name",
          {t for (t, r, _p) in w.column_grants if r == A.AUTH} == set(A.AUTH_SPEC))
    narrowed = A.desired({"users": {"kind": "r", "has_user_id": False, "columns": {"id", "email"}}},
                         owned=set(), parent_owned={}, shared=set(), carried={})
    check("with columns known, grants are limited to columns that exist",
          narrowed.column_grants[("users", A.AUTH, "SELECT")] == {"id", "email"}
          and ("users", A.AUTH, "UPDATE") not in narrowed.column_grants)

    # A serial default is drawn on any INSERT, listed columns or not.
    st = {"sequences": {"users": ["users_id_seq"]}, "seq_grants": {}}
    check("a column INSERT wants the table's sequence",
          A.wanted_sequences(st, w).get(("users_id_seq", A.AUTH)) == {"USAGE"})
    state = _state(w, rels)
    state["column_grants"] = [("mcp_tokens", "id", A.AUTH, "SELECT")]
    state["column_grantable"] = {("mcp_tokens", A.AUTH, "SELECT")}
    acts = A.plan(state, w).get("mcp_tokens", [])
    check("a column grant WITH GRANT OPTION is replanned even if the columns match",
          any(a[0] == "columns" and a[1] == A.AUTH and a[2] == "SELECT" for a in acts), acts)


def test_auth_and_ops_contract():
    from backend.services import db_context as D
    keyed = {t for t in A.AUTH_SPEC if "hh.auth_key" in A.AUTH_SPEC[t].using and t not in ("users",)}
    check("every table a policy keys has a namespace in the binder", keyed <= set(D.AUTH_KEY_TABLES),
          keyed - set(D.AUTH_KEY_TABLES))
    check("user_identities: no INSERT for hh_auth (a keyed one could attach an address to anyone)",
          not A.AUTH_SPEC["user_identities"].insert)
    rels = {t: {"kind": "r", "has_user_id": False} for t in set(A.AUTH_SPEC) | set(A.OPS_SPEC)}
    w = A.desired(rels, owned=set(), parent_owned={}, shared=set(), carried={})
    ag = w.policies["access_grants"]
    check("access_grants: a SELECT, an UPDATE and a separate INSERT policy, no FOR ALL",
          (ag[A.P_AUTH].cmd, ag[A.P_AUTH_UPDATE].cmd, ag[A.P_AUTH_INVITE].cmd) == ("r", "w", "a"))
    ins = ag[A.P_AUTH_INVITE]
    check("the INSERT requires source = 'invite' and the presented invite code",
          ins.using is None and "source = 'invite'" in ins.check and "invite_code =" in ins.check
          and "'invite_codes:'" in ins.check, ins.check)
    for t, specs in A.OPS_SPEC.items():
        for spec in specs:
            check(f"{t}: {spec.reason} is registered", spec.reason in D.CROSS_USER_REASONS)
            reason = D.CROSS_USER_REASONS[spec.reason]
            writes = spec.insert or spec.update or spec.all_dml or spec.delete
            check(f"{t}: {spec.reason} writes only if the registry says so", (not writes) or t in reason.writes)
    for name, r in D.CROSS_USER_REASONS.items():
        for t in r.writes:
            check(f"{name}: {t} has a spec", t in A.OPS_SHARED_WRITES or any(sp.reason == name for sp in A.OPS_SPEC.get(t, ())))
    check("account.delete is the only reason that deletes everywhere", [n for n, r in D.CROSS_USER_REASONS.items() if r.owned_writes] == ["account.delete"])
    w_del = A.desired({"food_log": {"kind": "r", "has_user_id": True}, "mcp_tokens": {"kind": "r", "has_user_id": True}}, owned={"food_log"}, parent_owned={}, shared=set(), carried={})
    d = w_del.policies["food_log"][A.P_OPS_DELETE]
    check("account.delete deletes a person's rows only, under hh.ops_subject", "account.delete" in d.using and "user_id = " + A.OPS_SUBJECT in d.using, d.using)
    check("and keeps hh_ops's SELECT on an owned table beside DELETE", w_del.grants[("food_log", "hh_ops")] == frozenset({"SELECT", "DELETE"}), w_del.grants[("food_log", "hh_ops")])
    check("no registered reason opens hh_ops_all today", "ARRAY[]" in A.ops_all_using(), A.ops_all_using())
    w2 = A.desired({**rels, "food_log": {"kind": "r", "has_user_id": True}}, owned={"food_log"}, parent_owned={},
                   shared=set(), carried={})
    check("hh_ops_all's USING is the allowlist, not 'a reason is set'",
          w2.policies["food_log"][A.P_OPS].using == A.ops_all_using("user_id = " + A.OPS_SUBJECT) and "IS NOT NULL" not in A.ops_all_using())
    u = w2.policies["users"]
    check("per-command policies: read and delete are separate, and no FOR ALL",
          A.P_OPS_SCOPED not in u and all(w.cmd != "*" for n, w in w2.policies["revoked_sessions"].items() if n.startswith("hh_ops")))
    rs = w2.policies["revoked_sessions"]
    check("DELETE on revoked_sessions is auth.purge's alone, and only what expired",
          rs[A.P_OPS_DELETE].cmd == "d" and "auth.purge" in rs[A.P_OPS_DELETE].using
          and "auth.revoked_sessions" not in rs[A.P_OPS_DELETE].using and "expires_at <" in rs[A.P_OPS_DELETE].using)
    check("no invite.landing left", "invite.landing" not in D.CROSS_USER_REASONS)
    oc = w2.policies["oauth_clients"][A.P_OPS_UPDATE]
    check("a client update finds only one nobody owns, and can bind it only to the named person",
          "user_id IS NULL" in oc.using and "user_id = " in oc.check and "hh.ops_subject" in oc.check, oc)
    check("users: per-column for hh_ops, no table-level read",
          "SELECT" not in w2.grants.get(("users", A.OPS), frozenset()) and {"id", "name", "email"} <= w2.column_grants[("users", A.OPS, "SELECT")])
    check("revoked_sessions: hh_auth has no DELETE", ("revoked_sessions", A.AUTH) not in w.grants)


def test_first_reads_all_reason_does_not_reopen_users():
    from backend.services import db_context as D
    rels = {t: {"kind": "r", "has_user_id": False} for t in set(A.AUTH_SPEC) | set(A.OPS_SPEC)}
    D.CROSS_USER_REASONS["x.everyone"] = D.Reason("t", reads_all=True, sites=frozenset({"a.py:f"}))
    try:
        w = A.desired(rels, owned=set(), parent_owned={}, shared=set(), carried={})
        check("a reads_all reason gets no table-level read on a narrowed table", "SELECT" not in w.grants.get(("users", A.OPS), frozenset()), w.grants.get(("users", A.OPS)))
    finally:
        del D.CROSS_USER_REASONS["x.everyone"]


def test_refresh_list_matches_genome_views():
    """m244's fixed list is the one genome_views and the catalog rule use
    (QA Q7): a drift would leave a matview's rows after a deletion, or skip
    one as absent that exists."""
    import importlib
    import re
    from backend.services.genome_views import GENOME_VIEWS
    m = importlib.import_module("backend.migrations.m244_invoker_views_and_genome_refresh")
    check("m244.GENOME_VIEWS is genome_views.GENOME_VIEWS", tuple(m.GENOME_VIEWS) == tuple(GENOME_VIEWS),
          (m.GENOME_VIEWS, GENOME_VIEWS))
    arr = re.search(r"FOREACH v IN ARRAY ARRAY\[([^\]]*)\]", m.REFRESH)
    listed = tuple(x.strip().strip("'") for x in arr.group(1).split(",")) if arr else ()
    check("and the function body loops over exactly that list", listed == tuple(GENOME_VIEWS), listed)


def test_shared_tables_stay_out_of_rls():
    """A table on the readers' shared list has no reader policy, so RLS on it
    (from any of the app's specs) leaves run_sql_query with zero rows."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcp_server"))
    import dna_server as D
    lists = D.reader_lists()
    shared = set(lists["shared"]) | set(A.APP_SHARED_EXTRA)
    check("OPS_SPEC names no shared table", not (shared & set(A.OPS_SPEC)), sorted(shared & set(A.OPS_SPEC)))
    check("AUTH_SPEC names no shared table", not (shared & set(A.AUTH_SPEC)), sorted(shared & set(A.AUTH_SPEC)))
    check("APP_ADDRESS_READS names no shared table", not (shared & set(A.APP_ADDRESS_READS)))
    check("the carried list names no shared table", not (shared & set(lists["carried"])))
    check("OPS_SHARED_WRITES holds shared tables only", set(A.OPS_SHARED_WRITES) <= shared,
          sorted(set(A.OPS_SHARED_WRITES) - shared))
    rels = {t: {"kind": "r", "has_user_id": False} for t in shared}
    for t in set(A.OPS_SPEC) | set(A.AUTH_SPEC):
        rels.setdefault(t, {"kind": "r", "has_user_id": False})
    w = A.desired_from_lists(rels, {"owned": set(), "parent_owned": {}, "shared": shared, "carried": {}})
    check("desired() turns RLS on for no shared table", not (w.rls & shared), sorted(w.rls & shared))
    check("and writes no policy on one", not (set(w.policies) & shared), sorted(set(w.policies) & shared))
    check("hh_ops writes biomarker_aliases by column",
          w.column_grants[("biomarker_aliases", "hh_ops", "UPDATE")] == frozenset({"canonical_id", "match_type", "notes"}))


def test_role_dsn_timeouts():
    from urllib.parse import parse_qsl, urlsplit
    base = "postgresql://owner:secret@db.internal:5432/fulldna?sslmode=disable"
    for role, (stmt_ms, idle_ms) in A.ROLE_TIMEOUTS.items():
        dsn = A.role_dsn(base, role, password="pw")
        parts = urlsplit(dsn)
        check(f"role_dsn({role}) uses %20 not + in query", "+" not in parts.query, parts.query)
        params = dict(parse_qsl(parts.query))
        check(f"role_dsn({role}) preserves sslmode", params.get("sslmode") == "disable", params)
        opts = params.get("options", "")
        check(f"role_dsn({role}) carries statement_timeout and idle_in_transaction_session_timeout",
              f"-c statement_timeout={stmt_ms}" in opts and f"-c idle_in_transaction_session_timeout={idle_ms}" in opts,
              opts)
    # No query string, IPv6 host, blank options=, and non-runtime role.
    no_q = A.role_dsn("postgresql://owner:secret@[::1]:5432/fulldna", A.APP, password="pw")
    no_q_parts = urlsplit(no_q)
    check("role_dsn handles IPv6 host and empty query",
          no_q_parts.hostname == "::1"
          and dict(parse_qsl(no_q_parts.query)).get("options") == A.role_connect_options(A.APP),
          no_q)
    blank_opt = A.role_dsn(base + "&options=", A.AUTH, password="pw")
    check("role_dsn fills blank options= with role defaults",
          dict(parse_qsl(urlsplit(blank_opt).query)).get("options") == A.role_connect_options(A.AUTH),
          blank_opt)
    other_role = A.role_dsn("postgresql://owner:secret@db.internal:5432/fulldna", "hh_reader_1", password="pw")
    check("role_dsn leaves non-runtime role without options", urlsplit(other_role).query == "", other_role)
    with_existing = A.role_dsn(base + "&options=-c%20statement_timeout%3D5000", A.APP, password="pw")
    opts = dict(parse_qsl(urlsplit(with_existing).query))["options"]
    check("role_dsn prepends defaults ahead of existing options so explicit overrides win",
          opts.startswith(A.role_connect_options(A.APP)) and opts.endswith("-c statement_timeout=5000"), opts)
    # set_local_timeouts is a no-op on non-psycopg2 stubs.
    class _Stub:
        def execute(self, *_a, **_kw):
            raise AssertionError("should not execute on non-psycopg2 stub")
    A.set_local_timeouts(_Stub(), statement="5min", idle_in_transaction="15min")
    check("set_local_timeouts is a no-op on non-psycopg2 stubs", True)
    rels = {t: {"kind": "r", "has_user_id": False} for t in set(A.OPS_SPEC)}
    w = A.desired(rels, owned=set(), parent_owned={}, shared=set(), carried={})
    ins = w.policies["email_outbox"][A.P_OPS_INSERT].check
    sel = w.policies["email_outbox"][A.P_OPS_SELECT].using
    check("email_outbox policies contain no removed ritual reasons",
          "ritual.alert" not in ins and "ritual.watchdog" not in ins
          and "ritual.alert" not in sel and "ritual.watchdog" not in sel,
          (ins, sel))


def _run() -> int:
    test_shared_tables_stay_out_of_rls()
    test_auth_spec()
    test_auth_and_ops_contract()
    test_first_reads_all_reason_does_not_reopen_users()
    test_role_dsn_timeouts()
    for t in (test_desired, test_matches, test_plan, test_open_policies, test_lists_are_disjoint_and_named,
              test_refresh_list_matches_genome_views):
        t()
    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(_run())
