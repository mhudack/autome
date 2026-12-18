"""Fails the build when an MCP tool reads a user-scoped table without saying whose.

Tenancy audit, finding 5: 41 of 85 tools queried tables carrying `user_email`
with no filter on it at all, so they returned every row in the table for every
person in it. Fixing them once is not the point — the scan that found them is
mechanical, so it lives here and runs every time.

The rule: any SQL statement in dna_server.py that reads a table with a
`user_email` column must compare `user_email` to something. Writes satisfy it
by naming the column in their INSERT list.

Two deliberate softenings, both about what a static reader can see:

  - A statement whose WHERE clause is an interpolated expression
    (`f"... WHERE {where}"`) is opaque, so the check falls back to the
    enclosing function: it passes only if that function mentions `user_email`
    somewhere. Weaker than the statement-level rule, and the reason
    `get_health_actions` and friends build `where = "user_email = ?"` as the
    FIRST condition rather than appending it.
  - Docstrings are skipped. `run_sql_query`'s lists the readable tables.

Pure-stdlib: `python mcp_server/test_tool_scoping.py`.
"""

import ast
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dna_server as D  # noqa: E402

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dna_server.py")

# Every table that holds one person's rows, taken from the SQL tool's own
# registry rather than kept by hand here. The hand-kept copy this replaced
# had fallen 14 tables behind — user_allele_matches, user_clinvar_variants,
# workout_hr_samples and the rest were being read by tools this test never
# looked at. `test_table_registry.py` holds the registry itself to the
# migrations, so a table added there reaches here on its own.
#
# The deny list is included too: credential tables are per-person, and a
# tool that reads one still has to say whose. Only tables on it with no
# owner column of their own are left out.
NO_OWNER_COLUMN = {
    # Keyed by id; the tool resolves an address to that id.
    "users",
    # One row per account, looked up by address to find the id. That lookup
    # is the one place a filter on user_id cannot come first.
    "user_identities",
    # Infrastructure and shared lists; denied for reasons other than ownership.
    "geocode_cache", "biomarker_review_queue",
    "tasks", "task_comments", "task_labels", "task_projects", "task_label_links",
    # The team's one row of goals (HUD-284, m219): nobody's data. get_team_goals
    # answers operators only, and that check is the tool's, not a filter.
    "team_goals",
}
USER_TABLES = (D._SQL_OWNED_TABLES | D._SQL_DENIED_TABLES) - NO_OWNER_COLUMN

# Tables with no owner column of their own that still hold one person's data —
# they belong to whoever owns their parent row. A read has to reach that
# parent, so the same "name the owner" rule applies. blood_test_results is why
# this set exists: `SELECT COUNT(*) FROM blood_test_results WHERE flag IS NOT
# NULL` counted every user's abnormal results and looked perfectly scoped,
# because the column it would have been filtered on isn't there.
DERIVED_TABLES = {
    child: f"{parent}.{key}" for child, (parent, key) in D._SQL_PARENT_OWNED.items()
}

SQL_START = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE|WITH)\b", re.I)
TABLE_REF = re.compile(r"\b(?:FROM|JOIN|INTO|UPDATE)\s+([a-zA-Z_][a-zA-Z0-9_]*)", re.I)
CTE_DEF = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s+AS\s*\(", re.I)
# Owner is the person id now (m099/m100). user_email still exists as a
# synchronised copy and INSERTs still name it, so a statement satisfying the
# rule either way is accepted — but a filter should be on user_id.
COMPARED = re.compile(r"user_(?:id|email)\s*(=|IN|\bIS\b)", re.I)
FILTERS_BY_ID = re.compile(r"user_id\s*(=|IN)", re.I)
FILTERS_BY_EMAIL = re.compile(r"user_email\s*(=|IN)", re.I)
INSERT_COLS = re.compile(r"INSERT\s+INTO\s+[a-zA-Z0-9_]+\s*\(([^)]*)\)", re.I)
INTERPOLATED = re.compile(r"\bWHERE\b[^;]*<expr>", re.I)


def _text(node):
    """The literal text of a str or f-string node; interpolations become
    `<expr>` so the reader can tell where it stopped being able to see."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, False
    if isinstance(node, ast.JoinedStr):
        parts, dynamic = [], False
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            else:
                parts.append(" <expr> ")
                dynamic = True
        return "".join(parts), dynamic
    return None, False


def _owned_tables(sql):
    ctes = {m.group(1).lower() for m in CTE_DEF.finditer(sql)}
    refs = {m.group(1).lower() for m in TABLE_REF.finditer(sql)} - ctes
    return (refs & USER_TABLES) | (refs & set(DERIVED_TABLES))


def _scoped(sql):
    if COMPARED.search(sql):
        return True
    m = INSERT_COLS.search(sql)
    cols = m.group(1).lower() if m else ""
    return bool(m and ("user_email" in cols or "user_id" in cols))


# Services the MCP tools write through. Their SQL is the tools' SQL, so it is
# held to the same rule: a write tool that delegates is no less a tool.
SERVICES = (
    # HUD-142: add_supplement, update_supplement_dose and the rest of the
    # supplement stack writes, shared with /api/supplements.
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 "backend", "services", "supplement_stack.py"),
)


def unscoped_statements(path=SRC):
    """(function, lineno, tables, snippet) for every statement that fails."""
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src)
    lines = src.splitlines()

    # ast.walk yields an f-string AND each literal chunk inside it. A chunk
    # like "UPDATE food_log SET " looks like unscoped SQL on its own, so only
    # the whole f-string gets judged.
    inside_fstring = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.JoinedStr):
            for v in n.values:
                inside_fstring.add(id(v))
                if isinstance(v, ast.FormattedValue):
                    for c in ast.walk(v):
                        inside_fstring.add(id(c))

    docstrings = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            first = n.body[0] if n.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                    and isinstance(first.value.value, str):
                docstrings.add(id(first.value))

    owner, bounds = {}, {}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            bounds[fn.name] = (fn.lineno, fn.end_lineno)
            for n in ast.walk(fn):
                if hasattr(n, "lineno"):
                    owner.setdefault(n.lineno, fn.name)

    bad = []
    for node in ast.walk(tree):
        if id(node) in docstrings or id(node) in inside_fstring:
            continue
        sql, dynamic = _text(node)
        if not sql or not TABLE_REF.search(sql):
            continue
        # Only whole statements are judged. A literal that begins mid-clause
        # (`" AND EXISTS (SELECT 1 FROM supplement_periods sp WHERE ...)"`) is
        # a fragment appended to a query that IS judged, and reading it alone
        # says nothing about whether the statement names its owner. The gap
        # this leaves: a fragment that joins in a table the base never
        # mentioned would go unseen.
        if not SQL_START.match(sql.lstrip()):
            continue
        tables = _owned_tables(sql)
        if not tables or _scoped(sql):
            continue

        fn = owner.get(node.lineno, "<module>")
        # An interpolated WHERE is opaque; fall back to the function.
        if dynamic and INTERPOLATED.search(sql) and fn in bounds:
            lo, hi = bounds[fn]
            body = "\n".join(lines[lo - 1:hi])
            if "user_id" in body or "user_email" in body:
                continue
        bad.append((fn, node.lineno, sorted(tables), " ".join(sql.split())[:80]))
    return sorted(bad)


def test_every_tool_names_its_owner():
    bad = unscoped_statements()
    if bad:
        report = "\n".join(
            f"    {fn} (dna_server.py:{ln})  reads {','.join(t)}\n        {snip}"
            for fn, ln, t, snip in bad)
        raise AssertionError(
            f"{len(bad)} SQL statement(s) read a user-scoped table without "
            f"filtering on user_email:\n{report}")


def test_the_services_the_tools_write_through_name_their_owner():
    for path in SERVICES:
        bad = unscoped_statements(path)
        name = os.path.basename(path)
        if bad:
            report = "\n".join(f"    {fn} ({name}:{ln})  reads {','.join(t)}\n        {snip}"
                               for fn, ln, t, snip in bad)
            raise AssertionError(f"{len(bad)} unscoped statement(s) in {name}:\n{report}")
        src = open(path, encoding="utf-8").read()
        found = sum(1 for n in ast.walk(ast.parse(src))
                    if SQL_START.match((_text(n)[0] or "").lstrip())
                    and _owned_tables(_text(n)[0] or ""))
        assert found >= 15, f"only {found} statements on owned tables seen in {name}; the scan is broken"


def test_a_planted_service_leak_is_caught():
    """The service scan fails when it should: a period UPDATE keyed by id
    alone, the shape every supplement_periods write here avoids."""
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
        fh.write('def leak(conn, pid):\n'
                 '    conn.execute("UPDATE supplement_periods SET end_date = ? WHERE id = ?", (1, pid))\n')
    try:
        bad = unscoped_statements(fh.name)
    finally:
        os.unlink(fh.name)
    assert [b[0] for b in bad] == ["leak"], bad


def test_the_table_list_is_not_empty():
    """A typo that emptied USER_TABLES would make this whole file pass."""
    assert len(USER_TABLES) > 90
    assert "food_log" in USER_TABLES and "variants" in USER_TABLES


def test_the_table_list_follows_the_registry():
    """The tables the hand-kept list had missed, and the rule that keeps a
    future one from being missed: whatever run_sql_query scopes, this scan
    checks."""
    for t in ("user_allele_matches", "user_clinvar_variants", "workout_hr_samples",
              "genome_bundles", "wiki_images", "oauth_tokens", "mcp_tokens"):
        assert t in USER_TABLES, t
    assert D._SQL_OWNED_TABLES <= USER_TABLES
    assert set(D._SQL_PARENT_OWNED) == set(DERIVED_TABLES)
    for t in NO_OWNER_COLUMN:
        assert t in D._SQL_DENIED_TABLES, f"{t} is excluded here but not denied"


def test_the_scan_actually_reads_statements():
    """And a regex that matched nothing would too."""
    src = open(SRC, encoding="utf-8").read()
    found = sum(1 for n in ast.walk(ast.parse(src))
                if (_text(n)[0] or "") and SQL_START.search(_text(n)[0] or "")
                and TABLE_REF.search(_text(n)[0] or ""))
    assert found > 150, f"only {found} SQL statements seen; the scan is broken"


def test_a_table_owned_through_its_parent_counts_too():
    """The class the first sweep missed: no user_email column, so a query
    reading it looks scoped by having no user filter to forget."""
    leak = "SELECT COUNT(*) FROM blood_test_results WHERE flag IS NOT NULL"
    assert _owned_tables(leak) == {"blood_test_results"}
    assert not _scoped(leak)
    fixed = ("SELECT COUNT(*) FROM blood_test_results b "
             "JOIN blood_test_reports r ON b.report_id = r.id "
             "WHERE r.user_email = ? AND b.flag IS NOT NULL")
    assert _scoped(fixed)


def test_filters_have_moved_to_the_person_id():
    """The migration's point: a filter names the person, not an address. An
    email can change, aliases, and is copied into 99 tables; the id is one
    row. INSERTs may still write user_email — the m100 trigger fills the id —
    so this only looks at statements that FILTER."""
    src = open(SRC, encoding="utf-8").read()
    tree = ast.parse(src)
    inside = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.JoinedStr):
            for v in n.values:
                inside.add(id(v))
    stragglers = []
    for node in ast.walk(tree):
        if id(node) in inside:
            continue
        sql, _ = _text(node)
        if not sql or not SQL_START.match(sql.lstrip()):
            continue
        if FILTERS_BY_EMAIL.search(sql):
            stragglers.append((node.lineno, " ".join(sql.split())[:70]))
    if stragglers:
        listing = "\n".join(f"    dna_server.py:{ln}  {s}" for ln, s in sorted(stragglers))
        raise AssertionError(
            f"{len(stragglers)} statement(s) still filter on user_email:\n{listing}")


def test_the_rule_catches_a_planted_leak():
    """Proof the check fails when it should."""
    assert _owned_tables("SELECT * FROM oura_daily_sleep WHERE day = ?") == {"oura_daily_sleep"}
    assert not _scoped("SELECT * FROM oura_daily_sleep WHERE day = ?")
    assert _scoped("SELECT * FROM oura_daily_sleep WHERE user_email = ? AND day = ?")
    assert _scoped("INSERT INTO food_log (user_email, meal) VALUES (?, ?)")
    # A reference table nobody owns is none of this test's business.
    assert _owned_tables("SELECT * FROM snpedia_annotations WHERE rsid = ?") == set()


# HUD-140: the GLP-1 tools do their SQL in backend/services/glp1/store.py,
# shared with the REST API, so that file is held to the same rule.
GLP1_STORE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "backend", "services", "glp1", "store.py")
# Statements that are unscoped on purpose, with the reason.
GLP1_UNSCOPED_ON_PURPOSE = {
    # The daily job deletes every past procedure date, everyone's; the
    # per-person call appends "AND user_id = ?" to the same statement.
    "purge_past_procedures": "privacy counsel: procedure dates go once they have passed",
}


def test_glp1_tools_and_their_store_name_the_owner():
    """get_glp1_log, log_glp1_dose and log_glp1_symptom: every statement of
    theirs that reads or writes a person's table filters on user_id (G2)."""
    for name in ("get_glp1_log", "log_glp1_dose", "log_glp1_symptom"):
        assert callable(getattr(D, name, None)), f"{name} is missing from dna_server"
    for t in ("glp1_regimens", "glp1_doses", "glp1_symptoms", "glp1_context"):
        assert t in USER_TABLES, t
    bad = [b for b in unscoped_statements(GLP1_STORE) if b[0] not in GLP1_UNSCOPED_ON_PURPOSE]
    assert not bad, f"unscoped GLP-1 statements: {bad}"
    src = open(GLP1_STORE, encoding="utf-8").read()
    seen = sum(1 for n in ast.walk(ast.parse(src))
               if (_text(n)[0] or "") and SQL_START.match((_text(n)[0] or "").lstrip())
               and _owned_tables(_text(n)[0] or ""))
    assert seen >= 20, f"only {seen} GLP-1 statements seen; the scan is broken"
    # And the rule catches a planted one.
    assert not _scoped("UPDATE glp1_doses SET note = ? WHERE id = ?")
    assert _owned_tables("UPDATE glp1_doses SET note = ? WHERE id = ?") == {"glp1_doses"}


GRATITUDE_SERVICE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 "backend", "services", "gratitude.py")


def test_gratitude_tool_and_its_service_name_the_owner():
    """get_gratitude_entries and the diary tools read gratitude_entries only
    through backend/services/gratitude.py, whose every statement filters on
    user_id (HUD-320)."""
    assert callable(getattr(D, "get_gratitude_entries", None)), "get_gratitude_entries is missing"
    assert "gratitude_entries" in USER_TABLES
    bad = unscoped_statements(GRATITUDE_SERVICE)
    assert not bad, f"unscoped gratitude statements: {bad}"
    src = open(GRATITUDE_SERVICE, encoding="utf-8").read()
    seen = sum(1 for n in ast.walk(ast.parse(src))
               if (_text(n)[0] or "") and SQL_START.match((_text(n)[0] or "").lstrip())
               and _owned_tables(_text(n)[0] or ""))
    assert seen >= 4, f"only {seen} gratitude statements seen; the scan is broken"
    assert not _scoped("UPDATE gratitude_entries SET items = ? WHERE id = ?")


RECOMMENDATIONS_SERVICE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                       "backend", "services", "recommendations.py")


def test_recommendation_tools_and_their_service_name_the_owner():
    """add/list/update/delete_recommendation do their SQL in
    backend/services/recommendations.py, every statement of which names
    user_id (HUD-392)."""
    for name in ("add_recommendation", "list_recommendations", "update_recommendation",
                 "delete_recommendation"):
        assert callable(getattr(D, name, None)), f"{name} is missing from dna_server"
    assert "media_recommendations" in USER_TABLES
    bad = unscoped_statements(RECOMMENDATIONS_SERVICE)
    assert not bad, f"unscoped recommendation statements: {bad}"
    src = open(RECOMMENDATIONS_SERVICE, encoding="utf-8").read()
    seen = sum(1 for n in ast.walk(ast.parse(src))
               if (_text(n)[0] or "") and SQL_START.match((_text(n)[0] or "").lstrip())
               and _owned_tables(_text(n)[0] or ""))
    assert seen >= 6, f"only {seen} recommendation statements seen; the scan is broken"
    assert not _scoped("UPDATE media_recommendations SET status = ? WHERE id = ?")
    # The tools hold no SQL of their own: they name the table nowhere in dna_server.
    own = open(SRC, encoding="utf-8").read()
    assert own.count("FROM media_recommendations") == 0


def _run():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
