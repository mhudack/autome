#!/usr/bin/env python3
"""Per-person reader roles: what gets granted, to what, and when upkeep runs.

The database is what keeps people apart in run_sql_query now (see
sql_reader.py), so the statements that set it up are the thing to pin:

  * every owned table gets a policy reading the id out of session_user,
    and a parent-owned one goes through its parent's owner;
  * nothing that runs as its owner — a view or materialized view, owned by
    the superuser — is ever granted, or it reads past every policy;
  * a table with no user_id column is not granted as "owned" at all.

And, since HUD-91, when it runs:

  * policies that are already right are left alone — no DDL, no table lock —
    so an open transaction elsewhere can't make every query fail;
  * only tables that differ are altered;
  * when upkeep can't get its lock: correct policies → the query goes ahead
    on them; missing or wrong policies → the query is refused (fails closed).

Checked against a fake catalog (FakeDB); the live proof is
test_sql_reader_rls.py, which runs these against a real Postgres in CI
(HUD-86).

`python backend/services/test_sql_reader.py`.
"""

import base64
import copy
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("JWT_SECRET_KEY", "test-secret")

from backend.services import sql_reader as R  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


class FakeLockTimeout(Exception):
    """What psycopg2.errors.LockNotAvailable reads like."""


# relname -> (relkind, has user_id)
CATALOG = {
    "variants": ("r", True),
    "food_log": ("r", True),
    "foods": ("r", False),                     # "owned" in the list, no owner column
    "user_clinvar_variants": ("m", True),      # materialized view
    "user_clinvar_rsid_decoys": ("v", True),   # view
    "blood_test_reports": ("r", True),
    "blood_test_results": ("r", False),
    "clinvar_annotations": ("r", False),
    "pgs_selected": ("v", False),              # a view in the shared list
    "snpedia_annotations": ("r", False),
}
OWNED = {"variants", "food_log", "foods", "user_clinvar_variants", "user_clinvar_rsid_decoys",
         "blood_test_reports"}
PARENT = {"blood_test_results": ("blood_test_reports", "report_id")}
SHARED = {"clinvar_annotations", "pgs_selected"}
CARRIED = {"snpedia_annotations": "EXISTS (SELECT 1 FROM public.variants v "
                                  "WHERE v.rsid = snpedia_annotations.rsid)"}
POLICED = {"variants", "food_log", "blood_test_reports", "blood_test_results", "snpedia_annotations"}

_DDL = re.compile(r"^(ALTER TABLE|DROP POLICY|CREATE POLICY|COMMENT ON POLICY)")


def deparse(using):
    """Stands in for pg_get_expr: Postgres stores its own rendering, not ours."""
    return "(" + using.replace("public.", "") + ")"


class FakeDB:
    """A catalog with transactions. DDL on a table in `held` (someone has an
    open transaction that read it) raises a lock timeout, as Postgres does
    under lock_timeout; catalog reads never wait. `advisory_held` makes the
    advisory lock time out."""

    def __init__(self, fresh=True):
        tables = {k: {"kind": v[0], "has_owner": v[1], "rls": False, "force": False, "granted": False,
                      "owner": "app"} for k, v in CATALOG.items()}
        self.committed = {"group": False, "me": "app", "function": None, "tables": tables, "policies": {},
                          "extra_grants": [], "schema_create": [],
                          "reader_functions": [("public", "hh_reader_id()", False, False, "public"),
                                               ("public", "hh_topic_shown(topic text)", False, False, "public"),
                                               ("public", "similarity(text, text)", False, True, "public")],
                          # read_role's rows: (rolname, is the role itself, 5 attribute flags)
                          "reader_groups": {R.GROUP: [False] * 5}, "reader_flags": [False] * 5,
                          "alter_flags_fails": False, "reader_exists": False}
        self.work = None
        self.log = []
        self.calls = []   # (sql, params), for what a statement carries (HUD-110)
        self.held = set()
        self.advisory_held = False
        if not fresh:
            self.committed["group"] = True
            self.committed["function"] = R.FUNCTION_ROW

    @property
    def state(self):
        if self.work is None:
            self.work = copy.deepcopy(self.committed)
        return self.work

    def commit(self):
        if self.work is not None:
            self.committed = self.work
        self.work = None

    def rollback(self):
        self.work = None

    def correct(self):
        """Bring everything to the wanted state the way upkeep would."""
        R.forget_schema()
        R.ensure_schema(FakeConn(self), OWNED, PARENT, SHARED, CARRIED)
        self.log.clear()
        R.forget_schema()


class FakeCursor:
    def __init__(self, db):
        self.db, self._rows = db, []

    def execute(self, sql, params=None):
        db, st = self.db, self.db.state
        db.log.append(sql)
        db.calls.append((sql, params))
        self._rows = []
        if sql.startswith("SET LOCAL"):
            return
        if "pg_advisory_xact_lock" in sql:
            if db.advisory_held:
                raise FakeLockTimeout("canceling statement due to lock timeout")
            return
        if "FROM pg_roles WHERE rolname" in sql:
            self._rows = [(1,)] if st["group"] else []
        elif sql == "SELECT current_user":
            self._rows = [(st["me"],)]
        elif "WITH RECURSIVE up" in sql:
            self._rows = [(params[0], True, *st["reader_flags"])] * st["reader_exists"] + [
                (g, False, *f) for g, f in st["reader_groups"].items()]
        elif "pg_init_privs" in sql:
            self._rows = list(st["reader_functions"])
        elif "FROM pg_proc" in sql:
            self._rows = [st["function"]] if st["function"] else []
        elif "attacl" in sql:
            self._rows = [("public", t, None, R.GROUP, "SELECT")
                          for t, v in st["tables"].items() if v["granted"]] + list(st["extra_grants"])
        elif "nspacl" in sql:
            self._rows = [(g,) for g in st["schema_create"]]
        elif "relrowsecurity" in sql:
            self._rows = [(k, t["kind"], t["has_owner"], t["rls"], t["force"], t["granted"], t["owner"])
                          for k, t in st["tables"].items()]
        elif "relname = 'schema_migrations'" in sql:
            self._rows = []           # no migrations table: the owner is the connected role
        elif "FROM pg_policy p JOIN pg_class" in sql:
            wanted = set(params[0])
            self._rows = [(t, p["name"], p["permissive"], p["cmd"], list(p["roles"]), p["qual"], p["comment"],
                           p.get("withcheck"))
                          for t, pols in st["policies"].items() if t in wanted for p in pols]
        elif sql.startswith("SELECT pg_get_expr"):
            table = params[0].split(".", 1)[1]
            self._rows = [(p["qual"],) for p in st["policies"].get(table, []) if p["name"] == params[1]]
        elif sql.startswith(f"CREATE ROLE {R.GROUP} "):
            st["group"] = True
        elif sql.startswith("CREATE ROLE"):
            st["reader_exists"] = True
        elif sql.startswith("CREATE OR REPLACE FUNCTION"):
            body = sql.split("$$")[1]
            config = ["search_path=pg_catalog"] if "SET search_path = pg_catalog AS" in sql else None
            st["function"] = (body, "s", False, config, "sql")
        elif sql.startswith("ALTER ROLE") and "NOSUPERUSER" in sql:
            if db.state["alter_flags_fails"]:
                raise FakeLockTimeout("permission denied to alter role")
            st["reader_flags"] = [False] * 5
        elif _DDL.match(sql):
            table = re.search(r"public\.(\w+)", sql).group(1)
            if table in db.held:
                raise FakeLockTimeout("canceling statement due to lock timeout")
            pols = st["policies"].setdefault(table, [])
            if sql.endswith("ENABLE ROW LEVEL SECURITY"):
                st["tables"][table]["rls"] = True
            elif sql.endswith("NO FORCE ROW LEVEL SECURITY"):
                st["tables"][table]["force"] = False
            elif sql.startswith("DROP POLICY"):
                pols[:] = [p for p in pols if p["name"] != R.POLICY]
            elif sql.startswith("CREATE POLICY"):
                using = sql.split(" USING (", 1)[1][:-1]
                role = re.search(r" TO (\w+) ", sql).group(1)
                pols.append({"name": R.POLICY, "permissive": True, "cmd": "r",
                             "roles": (role,), "qual": deparse(using), "comment": None})
            elif sql.startswith("COMMENT ON POLICY"):
                for p in pols:
                    if p["name"] == R.POLICY:
                        p["comment"] = params[0]
        elif sql.startswith("GRANT SELECT ON public."):
            st["tables"][sql.split("ON public.")[1].split()[0]]["granted"] = True

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeConn:
    def __init__(self, db):
        self.db = db

    def cursor(self):
        return FakeCursor(self.db)

    def commit(self):
        self.db.commit()

    def rollback(self):
        self.db.rollback()


def new_process():
    """A reload: nothing cached, no backoff."""
    R.forget_schema()


def expire_backoff():
    with R._lock:
        for k in R._backoff:
            R._backoff[k] = 0.0


def ensure(db):
    R.ensure_schema(FakeConn(db), OWNED, PARENT, SHARED, CARRIED)


def ddl(log):
    return [s for s in log if _DDL.match(s) or s.startswith(("GRANT", "CREATE ROLE", "CREATE OR REPLACE"))]


def apply():
    new_process()
    db = FakeDB()
    ensure(db)
    return db.log


def granted(log):
    return {s.split("ON public.")[1].split()[0] for s in log if s.startswith("GRANT SELECT ON public.")}


# ── What gets set up ───────────────────────────────────────────────────────

def test_owned_tables_get_a_session_user_policy():
    log = apply()
    for t in ("variants", "food_log", "blood_test_reports"):
        check(f"{t} has RLS enabled", f"ALTER TABLE public.{t} ENABLE ROW LEVEL SECURITY" in log)
        check(f"{t} filtered on hh_reader_id()",
              any(s.startswith(f"CREATE POLICY hh_reader_own_rows ON public.{t} ")
                  and R.OWN_ROWS in s and f"TO {R.GROUP}" in s for s in log))
    fn = next(s for s in log if "FUNCTION public.hh_reader_id" in s)
    check("the id comes from session_user, which a query can't change", "session_user" in fn
          and "current_user" not in fn)
    check("hh_reader_id() has its search_path pinned (HUD-94)",
          "SET search_path = pg_catalog AS" in fn and "LANGUAGE sql STABLE" in fn, fn)
    check("policies call it once per query, as a scalar subquery",
          R.OWN_ROWS == "user_id = (SELECT public.hh_reader_id())")


def test_parent_owned_goes_through_the_parent():
    log = apply()
    pol = next(s for s in log if s.startswith("CREATE POLICY hh_reader_own_rows ON public.blood_test_results"))
    check("results filtered via their report's owner",
          "report_id IN (SELECT id FROM public.blood_test_reports WHERE user_id = (SELECT public.hh_reader_id()))" in pol, pol)


def test_nothing_that_runs_as_its_owner_is_granted():
    g = granted(apply())
    for t in ("user_clinvar_variants", "user_clinvar_rsid_decoys", "pgs_selected"):
        check(f"{t} not granted", t not in g, str(g))
    check("an owned table without user_id is not granted", "foods" not in g, str(g))
    check("shared table granted", "clinvar_annotations" in g)
    check("every policed table granted", POLICED <= g, str(g))


def test_carried_tables_are_limited_to_the_callers_variants():
    log = apply()
    pol = next(s for s in log if s.startswith("CREATE POLICY hh_reader_own_rows ON public.snpedia_annotations"))
    check("snpedia rows only where the caller has the rsID", "public.variants v" in pol and "rsid" in pol, pol)
    check("and RLS is on for it", "ALTER TABLE public.snpedia_annotations ENABLE ROW LEVEL SECURITY" in log)


def test_grant_never_precedes_its_policy():
    log = apply()
    for t in POLICED:
        g = log.index(f"GRANT SELECT ON public.{t} TO {R.GROUP}")
        c = next(i for i, s in enumerate(log) if s.startswith(f"CREATE POLICY hh_reader_own_rows ON public.{t} "))
        check(f"{t}: policy before grant", c < g)


def test_roles_and_passwords():
    check("role name carries the id", R.role_name(42) == "hh_reader_42")
    check("password is per person", R._password(1) != R._password(2))
    check("and stable", R._password(1) == R._password(1))
    db = FakeDB()
    R._ensured_roles.discard(7)
    R.ensure_role(FakeConn(db), 7)
    create = next(s for s in db.log if "ROLE hh_reader_7 WITH" in s)
    for flag in ("NOSUPERUSER", "NOBYPASSRLS", "NOCREATEROLE", "LOGIN"):
        check(f"reader role is {flag}", flag in create, create)
    check("read-only by default", any("default_transaction_read_only = on" in s for s in db.log))
    check("member of the group and nothing else",
          [s for s in db.log if s.startswith("GRANT ")] == [f"GRANT {R.GROUP} TO hh_reader_7"])


# HUD-110: a fixed salt's verifier, computed independently with OpenSSL
# (`openssl kdf … PBKDF2` for SaltedPassword, `openssl dgst -mac HMAC` for the
# keys). The real-Postgres check is test_sql_reader_rls.py: a role made by
# ensure_role stores SCRAM-SHA-256$… and its reader logs in with the password.
PENCIL_SALT = bytes(range(16))
PENCIL_VERIFIER = ("SCRAM-SHA-256$4096:AAECAwQFBgcICQoLDA0ODw==$"
                   "zHCdol2044/ZyWzPLi7oxApCkamKw9Z+E4U/QApd/5Y=:"
                   "dd5peBOitVnLNFu7VmwP+HiDaaw4OUCv396eVCWhYiE=")
_VERIFIER = re.compile(r"^SCRAM-SHA-256\$4096:[A-Za-z0-9+/]{22}==\$"
                       r"[A-Za-z0-9+/]{43}=:[A-Za-z0-9+/]{43}=$")


def _password_params(db):
    """Every parameter sent with a CREATE/ALTER ROLE … PASSWORD."""
    return [p for sql, params in db.calls if "PASSWORD" in sql for p in (params or ())]


def test_role_password_is_sent_as_a_scram_verifier():
    """psycopg2 fills parameters in on the client, so whatever is passed
    with PASSWORD is in the statement text Postgres logs on an error."""
    secret = R._password(9)
    for name, exists, known, flags in (("created", False, False, [False] * 5),
                                       ("re-set in a new process", True, False, [False] * 5),
                                       ("reasserted after drift", True, True, [False, True, False, False, False])):
        db = FakeDB()
        db.committed["reader_exists"] = exists
        db.committed["reader_flags"] = flags
        with R._lock:
            (R._ensured_roles.add if known else R._ensured_roles.discard)(9)
            R._role_verified_at.pop(9, None)
        R.ensure_role(FakeConn(db), 9)
        sent = _password_params(db)
        check(f"{name}: a PASSWORD statement ran", len(sent) == 1, str(db.log))
        leaked = [sql for sql, params in db.calls
                  if secret in sql or any(isinstance(p, str) and secret in p for p in (params or ()))]
        check(f"{name}: the derived password is in no statement or parameter", not leaked)
        check(f"{name}: PASSWORD carries a SCRAM-SHA-256 verifier",
              all(isinstance(p, str) and _VERIFIER.match(p) for p in sent) and sent, str(sent))
        if sent:
            salt = base64.b64decode(sent[0].split("$")[1].split(":")[1])
            check(f"{name}: and it is the verifier of the derived password",
                  R.scram_verifier(secret, salt) == sent[0])
    db = FakeDB()
    R._ensured_roles.discard(9)
    R.ensure_role(FakeConn(db), 9)
    check("a clean, known role: no PASSWORD statement on the next call",
          R.ensure_role(FakeConn(db), 9) is None and len(_password_params(db)) == 1)


def test_scram_verifier():
    check("matches an independent computation", R.scram_verifier("pencil", PENCIL_SALT) == PENCIL_VERIFIER,
          R.scram_verifier("pencil", PENCIL_SALT))
    a, b = R.scram_verifier("pencil"), R.scram_verifier("pencil")
    check("random 16-byte salt, 4096 iterations", bool(_VERIFIER.match(a)) and a != b, a)
    for bad in ("", "pässword", "tab\there"):
        try:
            R.scram_verifier(bad)
            check(f"refuses {bad!r} (no SASLprep)", False)
        except ValueError:
            check(f"refuses {bad!r} (no SASLprep)", True)


# ── Desired vs existing (pure) ─────────────────────────────────────────────

def _correct_state():
    """The catalog as read_state reports it, once upkeep has run."""
    db = FakeDB()
    db.correct()
    return R.read_state(FakeCursor(db), set(OWNED) | set(PARENT) | set(CARRIED))


def _diff(state):
    if isinstance(state, FakeDB):
        db = state
        state = R.read_state(FakeCursor(db), set(OWNED) | set(PARENT) | set(CARRIED))
        db.rollback()
    pol, gr = R.desired(state, OWNED, PARENT, SHARED, CARRIED)
    return R.problems(state, pol, gr), R.plan(state, pol, gr)


def test_correct_state_has_nothing_to_do():
    bad, todo = _diff(_correct_state())
    check("no problems", bad == {}, str(bad))
    check("empty plan", R._empty(todo), str(todo))


def test_each_drift_is_seen_and_only_that_table_is_planned():
    def ours(st, t):
        return next(p for p in st["policies"][t] if p["name"] == R.POLICY)

    cases = {
        "RLS off": lambda st: st["tables"]["food_log"].update(rls=False),
        "FORCE on": lambda st: st["tables"]["food_log"].update(force=True),
        "policy missing": lambda st: st["policies"].update(food_log=[]),
        "qual changed by hand": lambda st: ours(st, "food_log").update(qual="(true)"),
        "no marker (older code)": lambda st: ours(st, "food_log").update(comment=None),
        "granted to PUBLIC": lambda st: ours(st, "food_log").update(roles=("public",)),
        "FOR ALL, not SELECT": lambda st: ours(st, "food_log").update(cmd="*"),
        "restrictive, not permissive": lambda st: ours(st, "food_log").update(permissive=False),
    }
    for name, mutate in cases.items():
        st = _correct_state()
        mutate(st)
        bad, todo = _diff(st)
        check(f"{name}: unsafe", list(bad) == ["food_log"], str(bad))
        check(f"{name}: only food_log planned", list(todo["policies"]) == ["food_log"], str(todo))
    st = _correct_state()
    st["tables"]["food_log"]["rls"] = False
    check("RLS off alone: no policy rewrite", _diff(st)[1]["policies"]["food_log"] == (True, False, False))


def test_owner_is_the_owner_not_the_connected_role():
    """HUD-438: from (c) the app connects as hh_app, which owns nothing. The
    owner check must ask who owns the migrations table, not who is
    connected, or every reader query is refused the day of the flip."""
    st = _correct_state()
    owner = st["me"]
    st["owner_role"], st["me"] = owner, "hh_app"
    bad, _ = _diff(st)
    check("connected as a role that owns nothing, tables owned by the owner are fine", bad == {}, str(bad))
    st = _correct_state()
    st["owner_role"] = "someone_else"
    bad, _ = _diff(st)
    check("tables not owned by the owner are unsafe", "food_log" in bad
          and any("owned by" in r for r in bad["food_log"]), str(bad))


def test_app_policies_are_accepted_exactly():
    """HUD-438: the app's own policies beside the reader one, accepted only
    exactly as app_rls makes them (sql_reader.desired records them)."""
    from backend.services import app_rls
    st = _correct_state()
    pol, gr = R.desired(st, OWNED, PARENT, SHARED, CARRIED)
    w = st["foreign"]["food_log"][app_rls.P_OWN]
    good = {"name": w.name, "permissive": True, "cmd": w.cmd, "roles": (w.role,), "qual": w.using,
            "withcheck": w.check, "comment": app_rls.marker(w, w.using, w.check)}
    st["policies"]["food_log"].append(dict(good))
    check("the app's own-rows policy, exactly as made, is accepted", "food_log" not in R.problems(st, pol, gr),
          str(R.problems(st, pol, gr)))
    for name, change in (("a reader's role", {"roles": ("hh_readers",)}), ("PUBLIC", {"roles": ("public",)}),
                         ("no roles", {"roles": ()}), ("hh_app and a reader", {"roles": ("hh_app", "hh_reader_5")}),
                         ("another name", {"name": "hh_app_other"})):
        st = _correct_state()
        pol, gr = R.desired(st, OWNED, PARENT, SHARED, CARRIED)
        st["policies"]["food_log"].append(dict(good, **change))
        check(f"but not with {name}", "food_log" in R.problems(st, pol, gr))
    # Out of date but naming only the app's roles: a reader isn't one of them
    # (role_problems refuses a reader in any other group), so this doesn't
    # stop the SQL tool. Upkeep repairs it; rls_catalog reports it.
    for name, change in (("WITH CHECK (true)", {"withcheck": "true"}), ("no marker", {"comment": None})):
        st = _correct_state()
        pol, gr = R.desired(st, OWNED, PARENT, SHARED, CARRIED)
        st["policies"]["food_log"].append(dict(good, **change))
        check(f"a stale copy with {name}, naming only hh_app, doesn't refuse readers",
              "food_log" not in R.problems(st, pol, gr), str(R.problems(st, pol, gr)))


def test_app_policy_on_a_table_without_user_id_is_refused():
    """QA Q17: app_rls wants own-rows only where a table has a user_id. A
    carried reference table has none, so an hh_app_own_rows policy there is
    never accepted as the app's. Naming only hh_app it can't reach a reader,
    so it doesn't refuse them; naming a reader it does."""
    from backend.services import app_rls
    table = next(iter(CARRIED))
    st = _correct_state()
    pol, gr = R.desired(st, OWNED, PARENT, SHARED, CARRIED)
    check("the carried table has no user_id", not st["tables"][table]["has_owner"])
    check("and app upkeep wants no own-rows policy there", app_rls.P_OWN not in st["foreign"].get(table, {}),
          str(st["foreign"].get(table)))
    w = app_rls.Want(app_rls.P_OWN, "hh_app", "*", app_rls.OWN, app_rls.OWN)
    st["policies"].setdefault(table, []).append(
        {"name": w.name, "permissive": True, "cmd": w.cmd, "roles": (w.role,), "qual": w.using,
         "withcheck": w.check, "comment": app_rls.marker(w, w.using, w.check)})
    check("an own-rows policy on it naming only hh_app can't reach a reader, so readers run",
          table not in R.problems(st, pol, gr), str(R.problems(st, pol, gr)))
    st["policies"][table][-1]["roles"] = ("hh_app", R.GROUP)
    check("the same policy also naming the readers is refused",
          table in R.problems(st, pol, gr), str(R.problems(st, pol, gr)))


def test_using_text_change_is_drift():
    st = _correct_state()
    pol, gr = R.desired(st, OWNED, PARENT, SHARED, dict(CARRIED, snpedia_annotations="rsid IS NULL"))
    check("a changed USING makes the old policy wrong", "snpedia_annotations" in R.problems(st, pol, gr))


def test_another_permissive_policy_is_unsafe_and_not_rewritten():
    st = _correct_state()
    st["policies"]["variants"].append({"name": "open_door", "permissive": True, "cmd": "r",
                                       "roles": (R.GROUP,), "qual": "(true)", "comment": None})
    bad, todo = _diff(st)
    check("flagged", "variants" in bad and "open_door" in bad["variants"][0], str(bad))
    check("our own policy is fine, so nothing to recreate", "variants" not in todo["policies"])
    # HUD-94: whatever roles it names. One person's role is a reader too.
    for roles in (("hh_reader_5",), ("someone_else",), ()):
        st["policies"]["variants"][-1]["roles"] = roles
        check(f"another permissive policy for {roles or 'no roles'} is unsafe", "variants" in _diff(st)[0])
    st["policies"]["variants"][-1].update(roles=("hh_reader_5",), cmd="*")
    check("FOR ALL counts too", "variants" in _diff(st)[0])
    st["policies"]["variants"][-1].update(cmd="w")
    check("an UPDATE-only policy doesn't filter a SELECT", "variants" not in _diff(st)[0])
    st["policies"]["variants"][-1].update(cmd="r", permissive=False)
    check("a restrictive one only narrows", "variants" not in _diff(st)[0])


def test_missing_grant_is_not_unsafe():
    st = _correct_state()
    st["tables"]["clinvar_annotations"]["granted"] = False
    bad, todo = _diff(st)
    check("closed already (permission denied)", bad == {}, str(bad))
    check("but upkeep would grant it", todo["grants"] == ["clinvar_annotations"], str(todo))


def test_wrong_function_is_unsafe():
    st = _correct_state()
    st["function"] = (" SELECT 1 ", "s", False)
    check("hh_reader_id() replaced", "<schema>" in _diff(st)[0])
    st["function"] = (R.FUNCTION_BODY, "s", True, R.FUNCTION_CONFIG, "sql")
    check("SECURITY DEFINER flagged", "<schema>" in _diff(st)[0])
    st["function"] = (R.FUNCTION_BODY, "s", False, None, "sql")
    check("search_path not pinned flagged (HUD-94)", "<schema>" in _diff(st)[0])
    st["function"] = (R.FUNCTION_BODY, "s", False, ["search_path=public"], "sql")
    check("pinned to the wrong path flagged", "<schema>" in _diff(st)[0])
    st["function"] = (R.FUNCTION_BODY, "s", False, R.FUNCTION_CONFIG, "plpgsql")
    check("another language flagged", "<schema>" in _diff(st)[0])
    check("and upkeep would recreate it", _diff(st)[1]["function"])
    st["function"] = R.FUNCTION_ROW
    check("as defined: fine", "<schema>" not in _diff(st)[0])


# ── When upkeep runs, and what a lock failure does ─────────────────────────

def test_correct_policies_take_no_lock():
    db = FakeDB()
    db.correct()
    new_process()
    ensure(db)
    check("no DDL", ddl(db.log) == [], str(ddl(db.log)))
    check("no advisory lock", not any("advisory" in s for s in db.log))


def test_hud89_open_reader_then_first_query_in_a_fresh_process():
    """The HUD-91 sequence: a transaction is left open after reading owned
    tables (the narrative run, HUD-89), the server reloads, and the model's
    first run_sql_query lands. Before: ENABLE/DROP/CREATE on every table under
    a 5s lock_timeout, so the query — even SELECT 1 — failed. Now: the
    policies are right, nothing is altered, the query runs."""
    db = FakeDB()
    db.correct()
    db.held = set(POLICED) | set(CATALOG)    # the open transaction read everything
    new_process()
    try:
        ensure(db)
        ok = True
    except Exception as e:
        ok = False
        check("query proceeds", False, repr(e))
    check("query proceeds", ok)
    check("and nothing tried to lock a table", ddl(db.log) == [], str(ddl(db.log)))


def test_lock_failure_with_correct_policies_still_runs():
    """Policies right, a grant missing, and upkeep can't even get the advisory
    lock: the query goes ahead on the policies there."""
    db = FakeDB()
    db.correct()
    db.committed["tables"]["clinvar_annotations"]["granted"] = False
    db.advisory_held = True
    new_process()
    try:
        ensure(db)
        ok = True
    except Exception as e:
        ok = False
        check("runs despite failed upkeep", False, repr(e))
    check("runs despite failed upkeep", ok)
    db.log.clear()
    ensure(db)   # within the backoff
    check("and doesn't wait on the lock again for every query", not any("advisory" in s for s in db.log))


def test_missing_policy_and_lock_failure_refuses():
    db = FakeDB()
    db.correct()
    db.committed["policies"]["food_log"] = []
    db.held = {"food_log"}
    new_process()
    try:
        ensure(db)
        refused = False
    except R.ReaderSchemaUnsafe as e:
        refused = "not run" in str(e)
    check("refused (fails closed)", refused)
    check("table left as it was", db.committed["policies"]["food_log"] == []
          and db.committed["tables"]["food_log"]["rls"])
    # HUD-94: unsafe or not, the held table is backed off: the next query
    # is refused without queuing another lock behind it...
    db.held.clear()
    db.log.clear()
    try:
        ensure(db)
        refused = False
    except R.ReaderSchemaUnsafe:
        refused = True
    check("within the backoff: still refused", refused)
    check("and no DDL tried", ddl(db.log) == [], str(ddl(db.log)))
    # ...and once it expires, the next query fixes it and runs.
    expire_backoff()
    db.log.clear()
    ensure(db)
    check("next query repairs it", "food_log" not in _diff(db)[0])
    check("touching only food_log",
          {re.search(r"public\.(\w+)", s).group(1) for s in ddl(db.log)} == {"food_log"}, str(ddl(db.log)))


def test_rls_off_on_a_granted_table_refuses():
    db = FakeDB()
    db.correct()
    db.committed["tables"]["variants"]["rls"] = False   # granted AND unfiltered: a leak
    db.held = {"variants"}
    new_process()
    try:
        ensure(db)
        refused = False
    except R.ReaderSchemaUnsafe:
        refused = True
    check("never runs with a table readable unfiltered", refused)


def test_one_blocked_table_does_not_undo_the_others():
    db = FakeDB()
    db.correct()
    db.committed["policies"]["food_log"] = []
    db.committed["policies"]["variants"] = []
    db.held = {"variants"}
    new_process()
    try:
        ensure(db)
        refused = False
    except R.ReaderSchemaUnsafe:
        refused = True
    bad = _diff(db)[0]
    check("still refused while variants is blocked", refused)
    check("food_log fixed and committed", "food_log" not in bad, str(bad))
    check("variants still flagged", "variants" in bad)


def test_legacy_unmarked_policies_are_marked_once():
    db = FakeDB()
    db.correct()
    for pols in db.committed["policies"].values():
        for p in pols:
            p["comment"] = None
    new_process()
    ensure(db)
    check("recreated with markers", _diff(db)[0] == {})
    db.log.clear()
    new_process()
    ensure(db)
    check("and left alone after that", ddl(db.log) == [])


def test_foreign_policy_refuses_even_after_upkeep():
    db = FakeDB()
    db.correct()
    db.committed["policies"]["variants"].append({"name": "open_door", "permissive": True, "cmd": "r",
                                                 "roles": ("public",), "qual": "(true)", "comment": None})
    new_process()
    try:
        ensure(db)
        refused = False
    except R.ReaderSchemaUnsafe:
        refused = True
    check("refused", refused)
    check("the other policy is not dropped by upkeep",
          any(p["name"] == "open_door" for p in db.committed["policies"]["variants"]))


def test_catalog_read_failure_refuses():
    class Broken(FakeConn):
        def cursor(self):
            class C(FakeCursor):
                def execute(self, sql, params=None):
                    if "FROM pg_roles" in sql:
                        raise RuntimeError("connection lost")
                    super().execute(sql, params)
            return C(self.db)
    new_process()
    try:
        R.ensure_schema(Broken(FakeDB()), OWNED, PARENT, SHARED, CARRIED)
        refused = False
    except RuntimeError:
        refused = True
    check("a failed check is a refusal", refused)


# ── HUD-94: ownership, stray grants, the role, drift ───────────────────────

def test_policed_table_owned_by_another_role_is_unsafe():
    st = _correct_state()
    st["tables"]["food_log"]["owner"] = "postgres"
    bad, todo = _diff(st)
    check("flagged", list(bad) == ["food_log"] and "owned by postgres" in bad["food_log"][0], str(bad))
    check("nothing upkeep can do about it, so nothing planned", "food_log" not in todo["policies"], str(todo))
    st["tables"]["clinvar_annotations"]["owner"] = "postgres"
    check("a shared table's owner isn't checked", "clinvar_annotations" not in _diff(st)[0])


def test_stray_grants_are_unsafe():
    cases = {
        "an unlisted table to hh_readers": ("public", "users", None, R.GROUP, "SELECT"),
        "a materialized view to hh_readers": ("public", "user_clinvar_variants", None, R.GROUP, "SELECT"),
        "a view in the shared list": ("public", "pgs_selected", None, R.GROUP, "SELECT"),
        "an unlisted table to PUBLIC": ("public", "users", None, "public", "SELECT"),
        "an unlisted table to one person": ("public", "users", None, "hh_reader_5", "SELECT"),
        "a column of an unlisted table": ("public", "users", "email", R.GROUP, "SELECT"),
        "TRUNCATE on a policed table": ("public", "food_log", None, R.GROUP, "TRUNCATE"),
        "INSERT on a shared table": ("public", "clinvar_annotations", None, R.GROUP, "INSERT"),
        "SELECT on a policed table to PUBLIC": ("public", "food_log", None, "public", "SELECT"),
        "a table in another schema": ("private", "notes", None, R.GROUP, "SELECT"),
        "a sequence": ("public", "users_id_seq", None, "public", "USAGE"),
    }
    for name, grant in cases.items():
        st = _correct_state()
        st["reader_grants"].append(grant)
        bad = _diff(st)[0]
        where = grant[1] if grant[0] == "public" else f"{grant[0]}.{grant[1]}"
        check(f"{name}: unsafe", where in bad and grant[4] in bad[where][0], str(bad))
    check("the wanted grants alone are fine", _diff(_correct_state())[0] == {})


def test_create_on_schema_public_is_a_warning_not_a_refusal():
    db = FakeDB()
    db.correct()
    db.committed["schema_create"] = ["public"]
    new_process()
    ensure(db)    # runs
    check("reported", R.last_warnings and "hud-94-revoke-create" in R.last_warnings[0], R.last_warnings)
    check("not a problem", _diff(db)[0] == {})
    db.committed["schema_create"] = []
    new_process()
    ensure(db)
    check("and gone once revoked", R.last_warnings == [], R.last_warnings)


def test_recheck_after_the_interval():
    db = FakeDB()
    db.correct()
    new_process()
    ensure(db)
    db.log.clear()
    # Drift after the first query, by hand: RLS off on food_log.
    db.committed["tables"]["food_log"]["rls"] = False
    ensure(db)
    check("within RECHECK_S the cached verdict stands: no catalog query", db.log == [], str(db.log))
    for fp in R._ensured_schema:
        R._ensured_schema[fp] -= R.RECHECK_S + 1
    ensure(db)
    check("after it, the next query reads the catalog", any("relrowsecurity" in s for s in db.log))
    check("and the drift is repaired", db.committed["tables"]["food_log"]["rls"])
    # Drift upkeep can't repair: refused on the recheck.
    db.log.clear()
    db.committed["policies"]["variants"].append({"name": "open_door", "permissive": True, "cmd": "r",
                                                 "roles": ("hh_reader_5",), "qual": "(true)", "comment": None})
    ensure(db)
    check("still cached right after a clean check", db.log == [])
    for fp in R._ensured_schema:
        R._ensured_schema[fp] -= R.RECHECK_S + 1
    try:
        ensure(db)
        refused = False
    except R.ReaderSchemaUnsafe:
        refused = True
    check("unrepairable drift refuses on the recheck", refused)
    check("RECHECK_S is minutes, not per query", 60 <= R.RECHECK_S <= 900, R.RECHECK_S)


def _role_attempt(db, uid=8):
    try:
        R.ensure_role(FakeConn(db), uid)
        return None
    except R.ReaderSchemaUnsafe as e:
        return e


def test_reader_role_is_checked_before_every_connection():
    R._ensured_roles.discard(8)
    R.forget_schema()
    db = FakeDB()
    check("a clean role passes", _role_attempt(db) is None)
    db.log.clear()
    check("within RECHECK_S the cached role verdict stands: no catalog query",
          _role_attempt(db) is None and db.log == [], str(db.log))
    # After RECHECK_S expires, the role is re-checked with no DDL when clean.
    R._role_verified_at[8] -= R.RECHECK_S + 1
    db.log.clear()
    check("after RECHECK_S the role is checked again", _role_attempt(db) is None
          and any("WITH RECURSIVE up" in s for s in db.log), str(db.log))
    check("with nothing else run when nothing has drifted",
          [s for s in db.log if not s.startswith("WITH RECURSIVE")] == [], str(db.log))
    # BYPASSRLS (index 1) set by hand; on recheck the app can reassert it here.
    R._role_verified_at[8] -= R.RECHECK_S + 1
    db.log.clear()
    db.committed["reader_flags"] = [False, True, False, False, False]
    check("drifted BYPASSRLS is reasserted on recheck", _role_attempt(db) is None
          and any("NOSUPERUSER NOBYPASSRLS" in s for s in db.log), str(db.log))
    # ...and where the app isn't privileged enough to, the query is refused.
    R._role_verified_at[8] -= R.RECHECK_S + 1
    db.committed["reader_flags"] = [True, False, False, False, False]
    db.committed["alter_flags_fails"] = True
    check("SUPERUSER that can't be reasserted: refused", _role_attempt(db) is not None)
    db.committed["reader_flags"] = [False] * 5
    db.committed["alter_flags_fails"] = False
    check("clean again: passes", _role_attempt(db) is None)
    R._role_verified_at[8] -= R.RECHECK_S + 1
    db.committed["reader_groups"] = {R.GROUP: [False] * 5, "pg_read_all_data": [False] * 5}
    check("a member of another role: refused", _role_attempt(db) is not None)
    db.committed["reader_groups"] = {R.GROUP: [True] + [False] * 4}
    check("hh_readers itself a superuser: refused", _role_attempt(db) is not None)
    db.committed["reader_groups"] = {}
    check("not a member of hh_readers: refused", _role_attempt(db) is not None)
    check("a refused role isn't cached", 8 not in R._ensured_roles and 8 not in R._role_verified_at)


def test_one_held_table_no_lock_storm():
    """HUD-94: after a deploy every policy is rewritten. One table held by an
    open transaction (here the first in order) must not stop the rest, and
    queries arriving meanwhile must not each queue a lock on it."""
    db = FakeDB()
    db.correct()
    for pols in db.committed["policies"].values():
        for p in pols:
            p["comment"] = None          # every policy wants rewriting
    first = sorted(POLICED)[0]
    db.held = {first}
    new_process()
    try:
        ensure(db)
        refused = False
    except R.ReaderSchemaUnsafe:
        refused = True
    bad = _diff(db)[0]
    check("refused while the held table is wrong", refused)
    check("every other table was rewritten", list(bad) == [first], str(bad))
    tries = lambda: sum(1 for s in db.log if _DDL.match(s) and re.search(r"public\.(\w+)", s).group(1) == first)
    for _ in range(20):
        try:
            ensure(db)
        except R.ReaderSchemaUnsafe:
            pass
    check("twenty more queries in the backoff: one lock attempt on it in all", tries() == 1, tries())
    db.held.clear()
    expire_backoff()
    ensure(db)
    check("once free and the backoff over, it is rewritten and queries run", _diff(db)[0] == {})


def test_functions_readers_can_execute():
    """HUD-94: ours, an extension's and Postgres's own as shipped are fine;
    SECURITY DEFINER anywhere, anything else in public, or a system function
    granted beyond its default refuses."""
    check("ours and pg_trgm's: fine", _diff(_correct_state())[0] == {})
    cases = {
        "a SECURITY DEFINER function in public": ("public", "leak()", True, False, "public"),
        "a SECURITY DEFINER extension member": ("public", "ext_fn()", True, True, "public"),
        "SECURITY DEFINER in pg_catalog": ("pg_catalog", "x()", True, False, "hh_readers"),
        "an app function readers can call": ("public", "update_updated_at()", False, False, "public"),
        "one granted to one person": ("public", "helper(integer)", False, False, "hh_reader_5"),
        "a function in another schema": ("util", "f()", False, False, "public"),
        "pg_read_file granted to PUBLIC": ("pg_catalog", "pg_read_file(text)", False, False, "public"),
        "ours, but with other arguments": ("public", "hh_reader_id(integer)", False, False, "public"),
    }
    for name, fn in cases.items():
        st = _correct_state()
        st["reader_functions"].append(fn)
        bad = _diff(st)[0]
        check(f"{name}: unsafe", f"{fn[0]}.{fn[1]}" in bad, str(bad))


def _run():
    for t in (test_owned_tables_get_a_session_user_policy, test_parent_owned_goes_through_the_parent,
              test_nothing_that_runs_as_its_owner_is_granted, test_carried_tables_are_limited_to_the_callers_variants,
              test_grant_never_precedes_its_policy, test_roles_and_passwords,
              test_role_password_is_sent_as_a_scram_verifier, test_scram_verifier,
              test_correct_state_has_nothing_to_do, test_each_drift_is_seen_and_only_that_table_is_planned,
              test_using_text_change_is_drift, test_another_permissive_policy_is_unsafe_and_not_rewritten,
              test_owner_is_the_owner_not_the_connected_role, test_app_policies_are_accepted_exactly,
              test_app_policy_on_a_table_without_user_id_is_refused,
              test_missing_grant_is_not_unsafe, test_wrong_function_is_unsafe,
              test_correct_policies_take_no_lock, test_hud89_open_reader_then_first_query_in_a_fresh_process,
              test_lock_failure_with_correct_policies_still_runs, test_missing_policy_and_lock_failure_refuses,
              test_rls_off_on_a_granted_table_refuses, test_one_blocked_table_does_not_undo_the_others,
              test_legacy_unmarked_policies_are_marked_once, test_foreign_policy_refuses_even_after_upkeep,
              test_catalog_read_failure_refuses,
              test_policed_table_owned_by_another_role_is_unsafe, test_stray_grants_are_unsafe,
              test_create_on_schema_public_is_a_warning_not_a_refusal, test_recheck_after_the_interval,
              test_reader_role_is_checked_before_every_connection, test_one_held_table_no_lock_storm,
              test_functions_readers_can_execute):
        print(t.__name__)
        t()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
