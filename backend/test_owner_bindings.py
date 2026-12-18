"""Every owner filter is handed a person id, not an address.

The migration off email-as-identity moved ~800 filters across two codebases.
The failure mode it can produce is quiet: a query asking `WHERE user_id = %s`
that is handed `user.email` does not return the wrong rows, it raises — but
only on the code path that runs it, which might be a Withings sync at 4am.

So this reads every `conn.execute(sql, params)`, finds the placeholders bound
to a user_id column, and checks what sits at that position. It caught 137 of
them in one pass when a textual sweep looked clean and compiled fine.

`python backend/test_owner_bindings.py`.
"""

import ast
import os
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Expressions that are a person id. Anything else at an owner position is a
# bug, including the plausible-looking `user.email`.
OK_VALUES = {
    "user.user_id", "current_user.user_id", "user_id", "uid", "owner_id",
    "u.user_id", "self.user_id",
    # A row read back from one of these tables, and the deliberate absence of
    # an owner: a dynamically-registered OAuth client is bound to nobody until
    # someone consents to it.
    'row["user_id"]', "row['user_id']", "None",
}

# A splat hides the count, so position can't be computed; those are listed
# rather than judged.
# The left boundary matters: `oura_user_id = ?` is a filter on Oura's id
# for a person, not on ours, and without it the scan matched the tail of
# the name and demanded a person id where an opaque foreign one belongs.
FILTER = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z_][A-Za-z0-9_]*\.)?user_id\s*(?:=|IN)\s*(%s|\?)")


def _sql(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "\x00"
                       for v in node.values)
    return None


def _files():
    for sub in ("routers", "services", "auth"):
        yield from sorted((ROOT / "backend" / sub).rglob("*.py"))
    yield from sorted((ROOT / "backend").glob("*.py"))
    yield from sorted((ROOT / "mcp_server").glob("*.py"))


def wrong_bindings():
    bad, unchecked = [], []
    for p in dict.fromkeys(_files()):
        if p.name.startswith("test_") or "migrations" in str(p):
            continue
        src = p.read_text(encoding="utf-8")
        if "user_id" not in src:
            continue
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for call in ast.walk(tree):
            if not (isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "execute" and len(call.args) >= 2):
                continue
            sql = _sql(call.args[0])
            if not sql or not FILTER.search(sql):
                continue
            params = call.args[1]
            if not isinstance(params, (ast.Tuple, ast.List)):
                # Params built by concatenation — `[user.email] + aliases` —
                # are not a literal list, so position cannot be computed. They
                # used to be skipped in silence, and that is exactly where two
                # live bugs sat: the bench-press and squat charts passed an
                # address into `ms.user_id`. Position is still unknowable, but
                # an address anywhere in the expression is answer enough.
                whole = (ast.get_source_segment(src, params) or '').strip()
                if _looks_like_an_address(whole):
                    bad.append((p.name, call.args[0].lineno, whole))
                else:
                    unchecked.append((p.name, call.args[0].lineno))
                continue
            if any(isinstance(e, ast.Starred) for e in params.elts):
                unchecked.append((p.name, call.args[0].lineno))
                continue
            for m in FILTER.finditer(sql):
                i = len(re.findall(r"%s|\?", sql[:m.end()])) - 1
                if i >= len(params.elts):
                    bad.append((p.name, call.args[0].lineno, "no parameter at all"))
                    continue
                got = (ast.get_source_segment(src, params.elts[i]) or "").strip()
                # mcp_server resolves its caller from a ContextVar.
                if got in OK_VALUES or got == "current_user_id()":
                    continue
                bad.append((p.name, call.args[0].lineno, got))
    return bad, unchecked


def test_no_owner_filter_is_handed_an_address():
    bad, _ = wrong_bindings()
    if bad:
        listing = "\n".join(f"    {f}:{ln}  {got!r}" for f, ln, got in sorted(bad))
        raise AssertionError(
            f"{len(bad)} owner filter(s) handed something that is not a person "
            f"id:\n{listing}")


def test_the_scan_sees_the_queries():
    """A check that matched nothing would pass everything."""
    seen = 0
    for p in dict.fromkeys(_files()):
        if p.name.startswith("test_") or "migrations" in str(p):
            continue
        seen += len(FILTER.findall(p.read_text(encoding="utf-8")))
    assert seen > 300, f"only {seen} owner filters found; the scan is broken"


INSERT_INTO = re.compile(
    r"INSERT\s+(?:OR\s+REPLACE\s+)?INTO\s+([a-zA-Z_][\w]*)\s*\(([^)]*)\)", re.I)


def wrong_insert_values():
    """INSERTs naming user_id whose value at that position is an address.

    Filters were only half the problem: 54 INSERTs were writing an email into
    the integer column, and a check that only reads WHERE clauses sees none of
    them. Statements whose VALUES contain a literal (so the column index and
    the placeholder index differ) are skipped rather than guessed at.
    """
    bad = []
    for p in dict.fromkeys(_files()):
        if p.name.startswith("test_") or "migrations" in str(p):
            continue
        src = p.read_text(encoding="utf-8")
        if "user_id" not in src:
            continue
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for call in ast.walk(tree):
            if not (isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "execute" and len(call.args) >= 2):
                continue
            sql = _sql(call.args[0])
            if not sql:
                continue
            m = INSERT_INTO.search(sql)
            if not m or "user_id" not in [c.strip() for c in m.group(2).split(",")]:
                continue
            cols = [c.strip() for c in m.group(2).split(",")]
            values = re.search(r"VALUES\s*\(([^)]*)\)", sql, re.I)
            # Column index only equals parameter index when every value is a
            # placeholder; a literal in VALUES shifts everything after it.
            if values and len(re.findall(r"%s|\?", values.group(1))) != len(cols):
                continue
            idx = cols.index("user_id")
            params = call.args[1]
            if not isinstance(params, (ast.Tuple, ast.List)):
                continue
            if any(isinstance(e, ast.Starred) for e in params.elts) or idx >= len(params.elts):
                continue
            got = (ast.get_source_segment(src, params.elts[idx]) or "").strip()
            if got in OK_VALUES or got == "current_user_id()":
                continue
            if re.fullmatch(r"[\w.\[\]\"']*(id|_id)[\w.\[\]\"']*", got) or got.endswith("(conn)"):
                continue
            bad.append((p.name, call.args[0].lineno, m.group(1), got))
    return bad


def test_no_insert_writes_an_address_into_user_id():
    bad = wrong_insert_values()
    if bad:
        listing = "\n".join(f"    {f}:{ln}  {t}.user_id <- {g!r}"
                             for f, ln, t, g in sorted(bad))
        raise AssertionError(f"{len(bad)} INSERT(s) writing a non-id:\n{listing}")


def test_the_rule_would_reject_an_address():
    assert "user.email" not in OK_VALUES
    assert FILTER.search("SELECT 1 FROM t WHERE user_id = %s")
    assert FILTER.search("SELECT 1 FROM t WHERE t.user_id = ?")
    assert not FILTER.search("SELECT 1 FROM t WHERE user_email = %s")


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
    _, unchecked = wrong_bindings()
    if unchecked:
        print(f"\n  ({len(unchecked)} statement(s) use a splat, so position "
              f"cannot be computed — checked by hand:)")
        for f, ln in sorted(set(unchecked)):
            print(f"      {f}:{ln}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0




# ── Third class: the argument never reaches a query in this file ─────────────
#
# The two checks above read `conn.execute(...)`. They see nothing when the
# address is handed to a *helper* that runs the query somewhere else — and
# that is where this migration actually hurt. `today_for(conn, user.email)`
# calls `tz_for`, which swallows its own exceptions and falls back to a
# default zone; so the day boundary quietly moved to London for every reader
# instead of raising. Nine of these were live, including the 4am weather job.
#
# So: any function that declares a `user_id` parameter, and every call to it.

# Calls the AST does not see as calls: the callee is an argument.
# `Thread(target=fn, args=(...))` is the one that hid a DNA-summary
# generator being handed an address instead of a person id.
DEFERRED = ("add_task", "to_thread", "run_in_executor")
TARGET_KW = ("Thread", "Process", "Timer")


def _id_param_signatures(files):
    sigs = {}
    for p in files:
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                positional = [a.arg for a in n.args.args]
                if "user_id" in positional:
                    sigs[n.name] = positional.index("user_id")
    return sigs


def _looks_like_an_address(expr: str) -> bool:
    return bool(expr) and "email" in expr.lower()


def wrong_call_arguments():
    files = [p for p in dict.fromkeys(_files())
             if not p.name.startswith("test_") and "migrations" not in str(p)]
    sigs = _id_param_signatures(files)
    bad = []
    for p in files:
        src = p.read_text(encoding="utf-8")
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call):
                continue
            name = (call.func.attr if isinstance(call.func, ast.Attribute)
                    else getattr(call.func, "id", None))
            args, shift = call.args, 0
            # `add_task(fn, a, b)` defers the call; the callee is argument one.
            if name in DEFERRED and call.args:
                inner = call.args[0]
                name = (inner.attr if isinstance(inner, ast.Attribute)
                        else getattr(inner, "id", None))
                args, shift = call.args, 1
            # `Thread(target=fn, args=(...))` names both by keyword.
            elif name in TARGET_KW:
                tgt = next((k.value for k in call.keywords if k.arg == "target"), None)
                argv = next((k.value for k in call.keywords if k.arg == "args"), None)
                if tgt is None or not isinstance(argv, (ast.Tuple, ast.List)):
                    continue
                name = (tgt.attr if isinstance(tgt, ast.Attribute)
                        else getattr(tgt, "id", None))
                args, shift = argv.elts, 0
            if name not in sigs:
                continue
            i = sigs[name] + shift
            candidates = [args[i]] if i < len(args) else []
            candidates += [kw.value for kw in call.keywords if kw.arg == "user_id"]
            for node in candidates:
                got = (ast.get_source_segment(src, node) or "").strip()
                if _looks_like_an_address(got):
                    rel = str(p.relative_to(ROOT))
                    bad.append((rel, call.lineno, name, got))
    return sorted(set(bad))


def test_no_helper_is_handed_an_address():
    bad = wrong_call_arguments()
    if bad:
        listing = "\n".join(f"    {f}:{ln}  {fn}(… {got} …)" for f, ln, fn, got in bad)
        raise AssertionError(
            f"{len(bad)} call(s) passing an address where the callee declares a "
            f"user_id parameter:\n{listing}")


def test_the_call_scan_sees_the_helpers():
    files = [p for p in dict.fromkeys(_files())
             if not p.name.startswith("test_") and "migrations" not in str(p)]
    sigs = _id_param_signatures(files)
    assert len(sigs) > 40, f"only {len(sigs)} id-taking helpers found; scan is broken"
    assert _looks_like_an_address("user.email")
    assert not _looks_like_an_address("user.user_id")


if __name__ == "__main__":
    sys.exit(_run())
