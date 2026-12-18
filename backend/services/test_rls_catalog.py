#!/usr/bin/env python3
"""catalog_problems() over synthetic catalog rows, no database (HUD-437).

The Postgres half (backend/test_rls_catalog_pg.py) proves it against a real
catalog; this pins each rule on its own, so a rule that stops firing fails
here in the ordinary suite."""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.services import sql_reader  # noqa: E402
from backend.services.rls_catalog import EXEMPT, POLICY, catalog_problems, expected_policies  # noqa: E402

FAILS: list[str] = []
G = "hh_readers"


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        FAILS.append(name)


def rel(kind="r", user_id=True, rls=True):
    return {"kind": kind, "has_user_id": user_id, "rls": rls, "force": False, "owner": "app"}


OWN = sql_reader.OWN_ROWS
PARENT_USING = sql_reader._using("blood_test_results", ("blood_test_reports", "report_id"))
QUAL = {"food_log": "(user_id = hh_reader_id())", "blood_test_reports": "(user_id = hh_reader_id())",
        "blood_test_results": "(report_id IN (SELECT ...))"}
EXPECTED = {"food_log": OWN, "blood_test_reports": OWN, "blood_test_results": PARENT_USING}
GRANTED = {"glossary"}


def ours(table, cmd="r", roles=(G,), permissive=True, qual=None, using=None):
    qual = qual or QUAL[table]
    return {"name": POLICY, "permissive": permissive, "cmd": cmd, "roles": list(roles), "qual": qual,
            "comment": sql_reader.policy_marker(using or EXPECTED[table], qual)}


def grant(rel_name, grantee=G, column=None, privilege="SELECT", schema="public"):
    return (schema, rel_name, column, grantee, privilege)


def clean() -> dict:
    return {
        "relations": {
            "food_log": rel(), "blood_test_reports": rel(), "blood_test_results": rel(user_id=False),
            "oauth_tokens": rel(rls=False), "glossary": rel(user_id=False, rls=False),
            "user_clinvar_variants": rel(kind="m", rls=False),
        },
        "policies": {t: [ours(t)] for t in EXPECTED},
        "reader_grants": [grant(t) for t in sorted(EXPECTED | {"glossary": None})],
        "roles": {"postgres": {"superuser": True, "bypassrls": True},
                  "app": {"superuser": False, "bypassrls": False},
                  "pg_monitor": {"superuser": False, "bypassrls": False}},
        "current_user": "app",
    }


PARENT = {"blood_test_results": ("blood_test_reports", "report_id"), "holdings": ("wallets", "wallet_id")}
EX = {"oauth_tokens": "credentials"}


def run(cat, **kw):
    args = {"expected": EXPECTED, "granted": GRANTED, "parent_owned": PARENT, "exempt": EX,
            "privileged_ok": {"postgres"}, "app_role": "app"}
    args.update(kw)
    return catalog_problems(cat, **args)


def one(name, p, *needles):
    check(name, len(p) == 1 and all(n in p[0] for n in needles), p)


def test_clean():
    p = run(clean())
    check("a correct catalog reports nothing (an absent parent-owned child is not a problem)", p == [], p)


def test_policies():
    c = clean(); c["relations"]["food_log"]["rls"] = False
    one("RLS off on a user_id table is reported", run(c), "food_log", "row-level security is off")

    c = clean(); c["policies"].pop("food_log")
    one("a missing policy is reported", run(c), "food_log", f"no {POLICY}")

    c = clean(); c["policies"]["food_log"] = [ours("food_log", roles=("public",))]
    one("our policy for the wrong role is reported", run(c), "not a SELECT policy")

    c = clean(); c["policies"]["food_log"] = [ours("food_log", cmd="*")]
    check("our policy with cmd '*' (ALL) is accepted", run(c) == [], run(c))

    c = clean(); c["policies"]["food_log"] = [ours("food_log", cmd="w")]
    one("our policy with cmd 'w' (UPDATE) is rejected", run(c), "not a SELECT policy")

    c = clean(); c["policies"]["food_log"] = [ours("food_log", permissive=False)]
    one("our policy made restrictive is reported", run(c), "restrictive")

    c = clean(); c["policies"]["food_log"] = [dict(ours("food_log"), qual="true")]
    one("our policy recreated USING (true) is reported (marker no longer matches)", run(c),
        "food_log", "USING is not the one upkeep wants")

    c = clean(); c["policies"]["food_log"] = [dict(ours("food_log"), comment=None)]
    one("our policy with no upkeep marker is reported", run(c), "USING is not the one")

    c = clean()
    c["policies"]["food_log"].append({"name": "open_door", "permissive": True, "cmd": "r", "roles": [G],
                                      "qual": "true", "comment": None})
    one("a second permissive SELECT policy for the readers is reported", run(c), "another permissive policy open_door")

    c = clean()
    c["policies"]["food_log"].append({"name": "narrower", "permissive": False, "cmd": "r", "roles": [G],
                                      "qual": "true", "comment": None})
    check("a second RESTRICTIVE policy is not a problem (it only narrows)", run(c) == [], run(c))

    c = clean(); c["relations"]["new_personal_table"] = rel(rls=False)
    one("a new user_id table nobody listed is reported even with no grant", run(c),
        "new_personal_table", "in no reader list")

    c = clean(); c["relations"]["blood_test_results"]["rls"] = False
    one("a parent-owned child without RLS is reported", run(c), "owned through blood_test_reports", "off")

    c = clean(); c["policies"].pop("blood_test_results")
    one("a parent-owned child with RLS on but no policy is reported", run(c),
        "blood_test_results", "owned through blood_test_reports", f"no {POLICY}")

    c = clean(); c["relations"]["glossary"]["has_user_id"] = True
    one("a shared (plainly granted) table that grows a user_id is reported", run(c), "glossary", "shared")


def test_grants():
    c = clean(); c["reader_grants"].append(grant("user_clinvar_variants"))
    one("a matview with user_id readers can SELECT is reported", run(c), "user_clinvar_variants", "materialized view")

    c = clean(); c["relations"]["my_view"] = rel(kind="v", rls=False); c["reader_grants"].append(grant("my_view"))
    one("a readable plain view with user_id is reported", run(c), "my_view", "view")

    c = clean(); c["relations"]["remote_rows"] = rel(kind="f", rls=False)
    c["reader_grants"].append(grant("remote_rows"))
    one("a readable foreign table with user_id is reported", run(c), "remote_rows", "foreign table")

    c = clean(); c["relations"]["renamed"] = rel(kind="v", user_id=False, rls=False)
    c["reader_grants"].append(grant("renamed"))
    one("a readable view that renames user_id (no user_id column) is reported", run(c), "renamed", "view")

    c = clean(); c["relations"]["holdings"] = rel(kind="v", user_id=False, rls=False)
    c["reader_grants"].append(grant("holdings"))
    one("a parent-owned child that is a readable view is reported", run(c),
        "holdings", "owned through wallets", "view")

    c = clean(); c["reader_grants"].append(grant("oauth_tokens"))
    one("an exempt table readers can read is reported", run(c), "oauth_tokens", "exempt", "can read it")

    c = clean(); c["reader_grants"].append(grant("oauth_tokens", column="id"))
    one("a column grant on an exempt table is reported", run(c), "oauth_tokens", "on column id")

    c = clean(); c["relations"]["user_sessions"] = rel(rls=False)
    c["reader_grants"].append(grant("user_sessions", grantee="hh_reader_5"))
    p = run(c, exempt={**EX, "user_sessions": "credentials"})
    one("a direct grant to one person's reader role is reported", p, "user_sessions", "hh_reader_5")

    c = clean(); c["reader_grants"].append(grant("food_log", grantee="public"))
    one("a grant to PUBLIC on a policed table is reported", run(c), "food_log", "to PUBLIC")

    c = clean(); c["reader_grants"].append(grant("food_log", privilege="TRUNCATE"))
    one("a non-SELECT privilege for readers is reported", run(c), "food_log", "TRUNCATE")

    c = clean(); c["relations"]["infra"] = rel(user_id=False, rls=False); c["reader_grants"].append(grant("infra"))
    one("an unlisted table readers can read is reported whatever its columns", run(c), "infra", "outside")


def test_grant_option_and_memberships():
    c = clean(); c["reader_grants"] = [g + (True,) if g[1] == "food_log" else g + (False,) for g in c["reader_grants"]]
    one("a wanted grant WITH GRANT OPTION is reported", run(c), "food_log", "WITH GRANT OPTION")

    c = clean(); c["reader_grants"] = [g + (False,) for g in c["reader_grants"]]
    check("six-column grants with no grant option are clean", run(c) == [], run(c))

    c = clean(); c["memberships"] = [("hh_reader_5", G), ("hh_reader_77", G)]
    check("a person's reader role in hh_readers is fine", run(c) == [], run(c))

    c = clean(); c["memberships"] = [(G, "pg_read_all_data")]
    one("hh_readers in pg_read_all_data is reported", run(c), "hh_readers", "pg_read_all_data")

    c = clean(); c["memberships"] = [("hh_reader_5", G), ("hh_reader_5", "app")]
    one("a reader role in another role is reported", run(c), "hh_reader_5", "member of app")

    c = clean(); c["memberships"] = [(G, "selector"), ("selector", "pg_read_all_data")]
    p = run(c)
    check("a chain of memberships is reported link by link", len(p) == 2, p)


def test_exemptions_and_roles():
    one("an exemption matching no table is reported", run(clean(), exempt={**EX, "gone_table": "old"}), "gone_table")
    one("an exemption on a table without user_id is reported",
        run(clean(), exempt={**EX, "glossary": "no user_id"}), "glossary", "matches no table")
    one("an exemption naming a matview is reported as matching no table",
        run(clean(), exempt={**EX, "user_clinvar_variants": "matview"}), "user_clinvar_variants", "matches no table")

    c = clean(); c["roles"]["pg_monitor"]["bypassrls"] = True
    one("a stray BYPASSRLS role is reported", run(c), "pg_monitor", "BYPASSRLS")

    c = clean(); c["roles"]["app"]["superuser"] = True
    p = run(c)
    check("an app role that is a superuser is reported twice (as a role and as the app)",
          len(p) == 2 and all("app" in x for x in p), p)

    one("a missing app role is reported", run(clean(), app_role="nobody"), "does not exist")


def test_expected_policies():
    cat = clean()
    cat["columns"] = {}
    exp, granted = expected_policies(cat, owned={"food_log", "blood_test_reports", "oauth_tokens_missing"},
                                     parent_owned={"blood_test_results": ("blood_test_reports", "report_id")},
                                     shared={"glossary", "user_clinvar_variants"})
    check("expected_policies matches sql_reader.desired: owned, parent-owned; matviews never granted",
          exp == EXPECTED and granted == {"glossary"}, (exp, granted))


def test_exempt_is_denied():
    os.environ.setdefault("JWT_SECRET_KEY", "rls-catalog-unit")
    sys.path.insert(0, os.path.join(ROOT, "mcp_server"))
    import dna_server as D
    stray = sorted(t for t in EXEMPT if t not in D._SQL_DENIED_TABLES)
    check("every exempt table is also refused by run_sql_query (_SQL_DENIED_TABLES)", not stray, stray)
    listed = set(D._SQL_OWNED_TABLES) | set(D._SQL_PARENT_OWNED) | set(D._SQL_SHARED_TABLES) | set(D._SQL_CARRIED_TABLES)
    both = sorted(set(EXEMPT) & listed)
    check("no exempt table is also on a readable list", not both, both)


def _app_catalog():
    """A synthetic catalog in which the app's roles are exactly as upkeep
    makes them: app_problems() over it is empty."""
    from backend.services import app_rls as A
    from backend.services import rls_catalog as RC
    rels = {"food_log": {"kind": "r", "has_user_id": True}, "users": {"kind": "r", "has_user_id": False},
            "tasks": {"kind": "r", "has_user_id": False}}
    rels.update({t: {"kind": "r", "has_user_id": True} for t in A.APP_EXEMPT})
    want = A.desired(rels, owned={"food_log"}, parent_owned={}, shared=set(), carried={})

    def pol(x):
        p = {"name": x.name, "permissive": True, "cmd": x.cmd, "roles": (x.role,), "qual": x.using,
             "withcheck": x.check}
        p["comment"] = A.marker(x, p["qual"], p["withcheck"])
        return p
    st = {"relations": {n: dict(r, rls=True, force=False, columns=set()) for n, r in rels.items()},
          "policies": {t: [pol(x) for x in ps.values()] for t, ps in want.policies.items()},
          "grants": {k: {"privs": set(v), "grantable": False} for k, v in want.grants.items()},
          "column_grants": [(r, c, role, pr) for (r, role, pr), cs in want.column_grants.items() for c in cs],
          "sequences": {}, "seq_grants": {}, "roles": list(A.RUNTIME_ROLES)}
    flags = {k: False for k in ("superuser", "inherit", "createrole", "createdb", "login", "replication",
                                "bypassrls")}
    fns = [{"schema": sch, "sig": sig, "secdef": (sch, sig) in RC.DEFINERS, "config": list(RC.PINNED),
            "execute": set(who), "extension": False, "owner": "owner"}
           for (sch, sig), who in list(RC.DEFINERS.items()) + list(RC.CONTEXT_FUNCTIONS.items())]
    cat = {"app": st, "owner": "owner", "bootstrap": "postgres",
           "runtime_roles": {r: dict(flags, config=[]) for r in A.RUNTIME_ROLES}, "runtime_db_settings": {},
           "runtime_memberships": [(r, "owner", True, False, False, "postgres") for r in A.RUNTIME_ROLES],
           "runtime_elsewhere": [], "functions": fns,
           "schema_acl": [("hh_admin", r, "USAGE", "owner") for r in RC.HH_ADMIN_USAGE],
           "default_acl": [], "views": {}, "lead_columns": {"food_log": {"user_id"}, "users": {"id"}},
           "stats_readers": []}
    return cat, want


def test_app_problems():
    """app_problems over synthetic rows (HUD-438 a2a; QA's Q2 and Q3)."""
    import copy
    from backend.services import app_rls as A
    from backend.services.rls_catalog import app_problems
    cat, want = _app_catalog()
    check("a catalog exactly as app upkeep makes it: no problems", app_problems(cat, want) == [],
          app_problems(cat, want))
    c = copy.deepcopy(cat)
    c["app"]["policies"]["food_log"] = [p for p in c["app"]["policies"]["food_log"] if p["name"] != A.P_OWN]
    got = app_problems(c, want)
    check("a table whose hh_app_own_rows policy is gone is named (Q3)",
          any(p.startswith("food_log:") and "no hh_app_own_rows policy" in p for p in got), got)
    c = copy.deepcopy(cat)
    for p in c["app"]["policies"]["users"]:
        if p["name"] == A.P_OWN:
            p["withcheck"] = "true"
    got = app_problems(c, want)
    check("users' policy with WITH CHECK (true) is named, even under its old marker (Q2)",
          any(p.startswith("users:") and "WITH CHECK" in p for p in got), got)
    drifted = copy.deepcopy(want)
    drifted.policies["users"][A.P_OWN] = A.Want(A.P_OWN, "hh_app", "*", A.OWN_USERS, "true")
    c = copy.deepcopy(cat)
    for p in c["app"]["policies"]["users"]:
        if p["name"] == A.P_OWN:
            p["withcheck"] = "true"
            p["comment"] = A.marker(drifted.policies["users"][A.P_OWN], p["qual"], "true")
    got = app_problems(c, drifted)
    check("and when the wanted set itself drifted to WITH CHECK (true): WITH CHECK must equal USING",
          any(p.startswith("users:") and "is not its USING" in p for p in got), got)
    c = copy.deepcopy(cat)
    c["app"]["policies"]["tasks"].append({"name": "x", "permissive": True, "cmd": "r", "roles": ("public",),
                                          "qual": "true", "withcheck": None, "comment": None})
    got = app_problems(c, want)
    check("a PUBLIC policy on a team table is named", any(p.startswith("tasks: policy x applies to public")
                                                         for p in got), got)


def _run() -> int:
    for t in (test_clean, test_policies, test_grants, test_grant_option_and_memberships, test_exemptions_and_roles, test_expected_policies,
              test_exempt_is_denied, test_app_problems):
        print(t.__name__)
        try:
            t()
        except Exception as e:  # a crash is a failure
            import traceback
            traceback.print_exc()
            check(f"{t.__name__} raised", False, repr(e))
    if FAILS:
        print(f"\n{len(FAILS)} failed: " + ", ".join(FAILS))
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
