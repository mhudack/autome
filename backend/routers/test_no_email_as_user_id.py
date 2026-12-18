"""Guard: no router binds the caller's email where a user_id belongs.

The ASRM and SHAPS submit endpoints passed `user.email` into the integer
`user_id` column after the move to person ids, so every submit was a 500.
This scans the routers for a query parameter tuple that starts with
`user.email`, which is the shape that bug took.

That pattern missed two more (tenancy audit, Oct 2026): the Strong CSV import
put `user.email` LAST in a tuple fed to executemany, and the book update
appended it with `params.extend([...])`. So the second check is structural:
`user.email` anywhere in a tuple or list literal in backend code — which is
what a parameter list is — fails unless it's on the short list below.
"""
import ast
import pathlib
import re
import sys

ROUTERS = pathlib.Path(__file__).resolve().parent
PATTERN = re.compile(r'""",\s*\(\s*user\.email\s*,')


def test_no_email_bound_as_first_param():
    hits = []
    for path in sorted(ROUTERS.glob("*.py")):
        if path.name.startswith("test_"):
            continue
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            if PATTERN.search(line):
                hits.append(f"{path.name}:{lineno}: {line.strip()}")
    assert not hits, "user.email bound as a query parameter:\n" + "\n".join(hits)


BACKEND = ROUTERS.parent
# Tuples that hold an address for a reason that isn't SQL: (file, the text of
# the line). The MCP SSE session table records whose session it is.
NOT_SQL = {("routers/mcp.py", "_sse_sessions[session_id] = (user.email, queue)")}
# SQL that records WHICH OPERATOR acted, as an audit label — a column that is
# meant to hold an address and is never matched against user_id (HUD-16/17:
# access_grants.granted_by, waitlist.approved_by / declined_by).
AUDIT_LABELS = {
    ("routers/waitlist.py", '(r["email"].lower(), user.email, r["email"])).fetchone()'),
    ("routers/waitlist.py", '(user.email, r["id"]))'),
    ("routers/waitlist.py", '(user.email, list(body.ids))).fetchall()'),
    # revoked_by on a waitlist row: which operator withdrew the approval.
    ("routers/waitlist.py", '"updated_at = now() WHERE id = %s", (user.email, r["id"]))'),
    ("routers/waitlist.py", '(user.email, r["email"]))'),
}

# Tables keyed by address on purpose: access_grants says which Google
# addresses may sign in, before any person row exists for them (HUD-16).
EMAIL_KEYED = {
    ("routers/auth.py", '(user.email,)).fetchone()'),
}


def test_no_email_in_any_parameter_list():
    hits = []
    for path in sorted(BACKEND.rglob("*.py")):
        rel = str(path.relative_to(BACKEND))
        if path.name.startswith("test_") or rel.startswith("migrations/"):
            continue
        src = path.read_text()
        lines = src.splitlines()
        for node in ast.walk(ast.parse(src)):
            if not isinstance(node, (ast.Tuple, ast.List)):
                continue
            for e in node.elts:
                if (isinstance(e, ast.Attribute) and e.attr == "email"
                        and isinstance(e.value, ast.Name) and e.value.id in ("user", "current_user")):
                    line = lines[e.lineno - 1].strip()
                    if (rel, line) not in NOT_SQL and (rel, line) not in AUDIT_LABELS \
                            and (rel, line) not in EMAIL_KEYED:
                        hits.append(f"{rel}:{e.lineno}: {line}")
    assert not hits, ("user.email in a tuple/list — a parameter list binds the person's id, "
                      "not their address:\n" + "\n".join(hits))


def _run():
    failed = 0
    for t in (test_no_email_bound_as_first_param, test_no_email_in_any_parameter_list):
        try:
            t()
        except AssertionError as e:
            print(f"FAIL {t.__name__}: {e}")
            failed += 1
    print("ok" if not failed else f"{failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
