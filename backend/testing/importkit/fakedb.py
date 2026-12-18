"""An in-memory stand-in for a psycopg2 connection, for running `load`.

It understands the SQL that loaders actually write — the subset below — and
keeps real table state, so the kit can ask questions about what a load *did*
rather than which strings it sent:

    SELECT cols | * | count(*) | 1  FROM t [alias] [WHERE …] [ORDER BY …] [LIMIT n]
    SELECT pg_try_advisory_lock(…) / pg_advisory_unlock(…) / pg_advisory_xact_lock(…)
    INSERT INTO t (cols) VALUES (…)[, (…)] [ON CONFLICT (cols) DO NOTHING | DO UPDATE SET …]
                                            [RETURNING cols]
    INSERT INTO t [(cols)] SELECT …
    UPDATE t SET c = v, … [WHERE …] [RETURNING cols]
    DELETE FROM t [WHERE …] [RETURNING cols]
    TRUNCATE t;  CREATE / DROP / ALTER / ANALYZE / SET / LOCK … (accepted, no effect
                 beyond creating and dropping tables)
    cursor.copy_from(...), cursor.copy_expert("COPY t (cols) FROM STDIN …", f)
    psycopg2.extras.execute_values / execute_batch (via bootstrap)

WHERE is a conjunction of `col op value`, `col IS [NOT] NULL|TRUE|FALSE`,
`[NOT] col`, `col [NOT] IN (…)`, `col = ANY(%s)`, where `col` may be
`lower(col)`. Anything else — a join, an
OR, a CTE — goes to the domain's `responder(sql, params, db)` first and, if
that returns None, raises `Unsupported` naming the statement. That is
deliberate: a statement the fake silently ignored would make every check
after it meaningless.

Transactions are real: writes land in a working copy, `commit()` publishes
it, `rollback()` discards it. `fail_at_write=N` makes the Nth write raise, for
the kill-mid-import check (R10).

Values keep the Python type they arrived with (COPY gives strings), and
comparisons go through `norm()`, so `4242`, `'4242'` and a COPY field of
`4242` are the same owner.
"""

from __future__ import annotations

import copy
import csv
import io
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

try:
    import psycopg2
    _DBError = psycopg2.OperationalError
except Exception:  # noqa: BLE001
    _DBError = RuntimeError


class Unsupported(RuntimeError):
    """The fake cannot interpret a statement."""


class InjectedFailure(_DBError):
    """Raised by the write the test chose to fail (fail_at_write)."""


NOW = "2026-01-01T00:00:00+00:00"


def norm(v):
    """Comparison form of a stored or bound value."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str) and v.lower() in ("t", "true"):
        return "true"
    if isinstance(v, str) and v.lower() in ("f", "false"):
        return "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


# ------------------------------------------------------------ tokenizer --

_TOKEN = re.compile(r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<str>'(?:[^']|'')*')
  | (?P<param>%s)
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<qid>"[^"]+")
  | (?P<id>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<op><>|!=|<=|>=|::|=|<|>|\(|\)|,|\*|;|\.|\[|\]|\+|-|\|\|)
""", re.X)


@dataclass
class Tok:
    kind: str
    text: str
    value: Any = None

    @property
    def up(self):
        return self.text.upper() if self.kind == "id" else self.text


class Param:
    pass


def tokenize(sql: str, params) -> list[Tok]:
    out, pos = [], 0
    params = list(params) if params is not None else []
    pi = 0
    while pos < len(sql):
        m = _TOKEN.match(sql, pos)
        if not m:
            raise Unsupported(f"cannot tokenize near {sql[pos:pos + 30]!r}")
        pos = m.end()
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "ws":
            continue
        if kind == "param":
            if pi >= len(params):
                raise Unsupported("more %s placeholders than parameters")
            out.append(Tok("lit", text, params[pi]))
            pi += 1
            continue
        if kind == "str":
            out.append(Tok("lit", text, text[1:-1].replace("''", "'")))
            continue
        if kind == "num":
            out.append(Tok("lit", text, float(text) if "." in text else int(text)))
            continue
        if kind == "qid":
            out.append(Tok("id", text[1:-1]))
            continue
        out.append(Tok(kind, text))
    if pi != len(params):
        raise Unsupported(f"{len(params)} parameters for {pi} placeholders")
    return out


class P:
    """A cursor over tokens."""

    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self, k=0):
        j = self.i + k
        return self.t[j] if j < len(self.t) else Tok("eof", "")

    def next(self):
        tok = self.peek()
        self.i += 1
        return tok

    def at(self, *words):
        tok = self.peek()
        return tok.kind in ("id", "op") and tok.up in words

    def take(self, *words):
        if self.at(*words):
            return self.next()
        return None

    def need(self, *words):
        tok = self.take(*words)
        if not tok:
            raise Unsupported(f"expected {'/'.join(words)}, got {self.peek().text!r}")
        return tok

    def ident(self):
        tok = self.next()
        if tok.kind != "id":
            raise Unsupported(f"expected a name, got {tok.text!r}")
        name = tok.text
        while self.at("."):
            self.next()
            name = name + "." + self.next().text
        return name

    def skip_cast(self):
        while self.take("::"):
            self.ident()
            if self.take("["):
                self.need("]")
            if self.take("("):
                while not self.take(")"):
                    self.next()

    def done(self):
        self.take(";")
        return self.peek().kind == "eof"


def bare(name: str) -> str:
    return name.split(".")[-1].lower()


# --------------------------------------------------------- expressions --

_FUNCS_NOW = {"NOW", "CURRENT_TIMESTAMP", "CLOCK_TIMESTAMP", "STATEMENT_TIMESTAMP", "LOCALTIMESTAMP"}


def parse_value(p: P):
    tok = p.peek()
    if tok.kind == "lit":
        p.next()
        p.skip_cast()
        return ("lit", tok.value)
    if p.take("("):
        v = parse_value(p)
        p.need(")")
        p.skip_cast()
        return v
    if tok.kind == "op" and tok.text == "-" and p.peek(1).kind == "lit":
        p.next()
        v = p.next().value
        return ("lit", -v)
    if tok.kind == "id":
        up = tok.up
        if up in ("TRUE", "FALSE"):
            p.next()
            return ("lit", up == "TRUE")
        if up == "NULL":
            p.next()
            p.skip_cast()
            return ("lit", None)
        if up in _FUNCS_NOW:
            p.next()
            if p.take("("):
                p.need(")")
            p.skip_cast()
            return ("now",)
        if up in ("CURRENT_DATE",):
            p.next()
            return ("lit", NOW[:10])
        name = p.ident()
        if name.upper() == "LOWER" and p.at("("):
            # lower(col) — the one function, for matching addresses the way
            # their case-insensitive unique indexes do.
            p.next()
            inner = parse_value(p)
            p.need(")")
            p.skip_cast()
            return ("lower", inner)
        if p.at("("):
            raise Unsupported(f"function {name}() in a value")
        p.skip_cast()
        if name.upper().startswith("EXCLUDED."):
            return ("excluded", bare(name))
        return ("col", bare(name))
    raise Unsupported(f"value expected, got {tok.text!r}")


def eval_value(expr, row=None, excluded=None):
    kind = expr[0]
    if kind == "lit":
        return expr[1]
    if kind == "now":
        return NOW
    if kind == "col":
        if row is None:
            raise Unsupported(f"column {expr[1]} where a value is required")
        return row.get(expr[1])
    if kind == "excluded":
        return (excluded or {}).get(expr[1])
    if kind == "lower":
        v = eval_value(expr[1], row, excluded)
        return v.lower() if isinstance(v, str) else v
    raise Unsupported(str(expr))


def parse_where(p: P):
    """A conjunction of predicates; stops at a clause keyword."""
    preds = [parse_pred(p)]
    while p.take("AND"):
        preds.append(parse_pred(p))
    if p.at("OR"):
        raise Unsupported("OR in a WHERE clause")
    return preds


def parse_pred(p: P):
    if p.take("NOT"):
        inner = parse_pred(p)
        return ("not", inner)
    if p.at("(") and not (p.peek(1).kind == "lit" and p.peek(2).text == ")"):
        p.next()
        preds = parse_where(p)
        p.need(")")
        return ("and", preds)
    left = parse_value(p)
    if p.take("IS"):
        neg = bool(p.take("NOT"))
        word = p.need("NULL", "TRUE", "FALSE").up
        return ("is", left, word, neg)
    neg = bool(p.take("NOT"))
    if p.take("IN"):
        p.need("(")
        vals = [parse_value(p)]
        while p.take(","):
            vals.append(parse_value(p))
        p.need(")")
        return ("in", left, vals, neg)
    if neg:
        raise Unsupported("NOT without IN")
    op = p.peek()
    if op.kind == "op" and op.text in ("=", "<>", "!=", "<", ">", "<=", ">="):
        p.next()
        if p.take("ANY"):
            p.need("(")
            right = parse_value(p)
            p.need(")")
            return ("any", left, op.text, right)
        right = parse_value(p)
        return ("cmp", left, op.text, right)
    return ("truthy", left)


def _cmp(a, op, b):
    if a is None or b is None:
        return False
    na, nb = norm(a), norm(b)
    if op == "=":
        return na == nb
    if op in ("<>", "!="):
        return na != nb
    try:
        fa, fb = float(na), float(nb)
    except ValueError:
        fa, fb = na, nb
    return {"<": fa < fb, ">": fa > fb, "<=": fa <= fb, ">=": fa >= fb}[op]


def matches(preds, row) -> bool:
    for pr in preds:
        if not _match(pr, row):
            return False
    return True


def _match(pr, row) -> bool:
    kind = pr[0]
    if kind == "not":
        return not _match(pr[1], row)
    if kind == "and":
        return matches(pr[1], row)
    if kind == "is":
        v = eval_value(pr[1], row)
        word, neg = pr[2], pr[3]
        if word == "NULL":
            res = v is None
        else:
            res = norm(v) == ("true" if word == "TRUE" else "false")
        return res != neg
    if kind == "in":
        v = eval_value(pr[1], row)
        res = any(_cmp(v, "=", eval_value(x, row)) for x in pr[2])
        return res != pr[3]
    if kind == "any":
        v = eval_value(pr[1], row)
        arr = eval_value(pr[3], row) or []
        return any(_cmp(v, pr[2], x) for x in arr)
    if kind == "cmp":
        return _cmp(eval_value(pr[1], row), pr[2], eval_value(pr[3], row))
    if kind == "truthy":
        return norm(eval_value(pr[1], row)) == "true"
    raise Unsupported(str(pr))


def where_binds(preds, column: str) -> list:
    """Values a WHERE pins `column` to with `=` (used by the owner check)."""
    out = []
    for pr in preds:
        if pr[0] == "cmp" and pr[2] == "=" and pr[1] == ("col", column) and pr[3][0] == "lit":
            out.append(pr[3][1])
        elif pr[0] == "and":
            out += where_binds(pr[1], column)
    return out


# --------------------------------------------------------------- store --

@dataclass
class Table:
    rows: list = field(default_factory=list)
    temp: bool = False
    seq: int = 0


@dataclass
class Write:
    op: str             # insert | update | delete | truncate | copy
    table: str
    sql: str
    before: list        # affected rows before (update/delete)
    after: list         # affected rows after (insert/update/copy)


class FakeDB:
    """Tables, transactions, a write log, and the knobs the checks turn."""

    def __init__(self, responder: Optional[Callable] = None):
        self.committed: dict[str, Table] = {}
        self.working: dict[str, Table] = {}
        self.responder = responder
        self.writes: list[Write] = []
        self.statements: list[tuple] = []
        self.fail_at_write: Optional[int] = None
        self._write_n = 0
        self.locks: set = set()
        self.commits = 0

    # -- seeding and reading ---------------------------------------------
    def seed(self, table: str, rows: list[dict]) -> None:
        t = self.committed.setdefault(table, Table())
        for r in rows:
            r = dict(r)
            if "id" not in r:
                t.seq += 1
                r["id"] = t.seq
            else:
                t.seq = max(t.seq, int(r["id"]))
            t.rows.append(r)
        self.working = copy.deepcopy(self.committed)

    def rows(self, table: str, committed: bool = True) -> list[dict]:
        src = self.committed if committed else self.working
        return [dict(r) for r in src.get(table, Table()).rows]

    def tables(self, committed: bool = True) -> list[str]:
        return sorted((self.committed if committed else self.working).keys())

    def snapshot(self) -> dict:
        return {k: copy.deepcopy(v.rows) for k, v in self.committed.items() if not v.temp}

    # -- transactions ------------------------------------------------------
    def commit(self):
        for name in [n for n, t in self.working.items() if t.temp and getattr(t, "on_commit_drop", False)]:
            del self.working[name]
        self.committed = copy.deepcopy(self.working)
        self.commits += 1

    def rollback(self):
        self.working = copy.deepcopy(self.committed)

    def _table(self, name, create=False) -> Table:
        name = bare(name)
        if name not in self.working:
            if not create:
                self.working[name] = Table()
            else:
                self.working[name] = Table()
        return self.working[name]

    def _count_write(self):
        self._write_n += 1
        if self.fail_at_write is not None and self._write_n >= self.fail_at_write:
            self.fail_at_write = None
            raise InjectedFailure("importkit: injected failure mid-import")

    # -- statements ----------------------------------------------------------
    def execute(self, sql: str, params=None):
        """Run one statement; returns (rows, columns, rowcount)."""
        if not isinstance(sql, str):
            if isinstance(sql, bytes):
                sql = sql.decode()
            else:
                raise Unsupported(f"non-string SQL ({type(sql).__name__}); pass plain strings")
        if params is not None and not isinstance(params, (list, tuple)):
            if isinstance(params, dict):
                raise Unsupported("named %(x)s parameters")
            params = [params]
        # With parameters, psycopg2 reads `%%` as a literal `%`; without, it
        # leaves the text alone.
        text = sql.replace("%%", "%") if params is not None else sql
        flat = " ".join(sql.split())
        self.statements.append((flat, tuple(params) if params else ()))
        toks = tokenize(text, params if params is not None else [])
        if not toks:
            return [], [], 0
        p = P(toks)
        head = p.peek().up
        if head == "SELECT":
            return self._select_or_respond(flat, params, p)
        if head == "WITH":
            return self._respond_or_fail(flat, params)
        if head == "INSERT":
            return self._insert(p, flat)
        if head == "UPDATE":
            return self._update(p, flat)
        if head == "DELETE":
            return self._delete(p, flat)
        if head == "TRUNCATE":
            p.next()
            p.take("TABLE")
            name = bare(p.ident())
            t = self._table(name)
            self._count_write()
            self.writes.append(Write("truncate", name, flat, list(t.rows), []))
            t.rows = []
            return [], [], 0
        if head == "CREATE":
            return self._create(p, flat)
        if head == "DROP":
            m = re.search(r"DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?([A-Za-z_][\w.]*)", flat, re.I)
            if m:
                self.working.pop(bare(m.group(1)), None)
            return [], [], 0
        if head in ("ALTER", "ANALYZE", "VACUUM", "SET", "LOCK", "BEGIN", "SAVEPOINT", "RELEASE",
                    "REINDEX", "COMMENT", "GRANT", "REFRESH", "NOTIFY", "LISTEN"):
            return [], [], 0
        if head == "COMMIT":
            self.commit()
            return [], [], 0
        if head == "ROLLBACK":
            self.rollback()
            return [], [], 0
        return self._respond_or_fail(flat, params)

    def _respond_or_fail(self, flat, params):
        if self.responder:
            got = self.responder(flat, tuple(params or ()), self)
            if got is not None:
                rows, cols = got if isinstance(got, tuple) else (got, [])
                return [tuple(r) for r in rows], list(cols), len(rows)
        raise Unsupported(f"fakedb cannot interpret: {flat[:240]}")

    def _create(self, p, flat):
        m = re.match(r"CREATE\s+(?:(?:GLOBAL|LOCAL)\s+)?(TEMP(?:ORARY)?\s+|UNLOGGED\s+)?TABLE\s+"
                     r"(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_][\w.]*)(.*)$", flat, re.I)
        if not m:
            return [], [], 0        # CREATE INDEX / VIEW / EXTENSION: no effect here
        name = bare(m.group(2))
        rest = m.group(3)
        if re.match(r"\s*AS\s+SELECT", rest, re.I):
            raise Unsupported(f"CREATE TABLE … AS SELECT: {flat[:200]}")
        if name not in self.working:
            t = Table(temp=bool(m.group(1) and m.group(1).upper().startswith("TEMP")))
            t.on_commit_drop = bool(re.search(r"ON\s+COMMIT\s+DROP", rest, re.I))
            self.working[name] = t
        return [], [], 0

    # -- SELECT ----------------------------------------------------------
    def _select_or_respond(self, flat, params, p):
        if self.responder:
            got = self.responder(flat, tuple(params or ()), self)
            if got is not None:
                rows, cols = got if isinstance(got, tuple) else (got, [])
                return [tuple(r) for r in rows], list(cols), len(rows)
        try:
            return self._select(p)
        except Unsupported as e:
            raise Unsupported(f"fakedb cannot interpret: {flat[:240]} ({e})") from None

    def _select(self, p: P, for_insert=False):
        p.need("SELECT")
        distinct = bool(p.take("DISTINCT"))
        items = []
        while True:
            items.append(self._select_item(p))
            if not p.take(","):
                break
        if not p.take("FROM"):
            row, cols = [], []
            for kind, val, alias in items:
                if kind == "lock":
                    row.append(True)
                elif kind == "unlock":
                    row.append(True)
                elif kind == "xactlock":
                    row.append(None)
                elif kind == "expr":
                    row.append(eval_value(val))
                else:
                    raise Unsupported("SELECT without FROM")
                cols.append(alias or "?column?")
            if not p.done():
                raise Unsupported("trailing clause")
            return [tuple(row)], cols, 1
        name = bare(p.ident())
        alias = None
        if p.take("AS"):
            alias = p.ident()
        elif p.peek().kind == "id" and p.peek().up not in (
                "WHERE", "ORDER", "LIMIT", "OFFSET", "FOR", "GROUP", "JOIN", "LEFT", "INNER",
                "RIGHT", "FULL", "CROSS", "UNION", "ON", "HAVING", "NATURAL"):
            alias = p.ident()
        if p.at("JOIN", "LEFT", "INNER", "RIGHT", "FULL", "CROSS", "NATURAL", ",", "GROUP", "UNION",
                "HAVING"):
            raise Unsupported("joins, GROUP BY and UNION go to the responder")
        preds = parse_where(p) if p.take("WHERE") else []
        order = []
        if p.take("ORDER"):
            p.need("BY")
            while True:
                col = bare(p.ident())
                desc = bool(p.take("DESC"))
                p.take("ASC")
                if p.take("NULLS"):
                    p.need("FIRST", "LAST")
                order.append((col, desc))
                if not p.take(","):
                    break
        limit = None
        if p.take("LIMIT"):
            limit = int(parse_value(p)[1])
        offset = 0
        if p.take("OFFSET"):
            offset = int(parse_value(p)[1])
        if p.take("FOR"):
            p.need("UPDATE", "SHARE")
            p.take("SKIP")
            p.take("LOCKED")
            p.take("NOWAIT")
        if not for_insert and not p.done():
            raise Unsupported(f"unexpected {p.peek().text!r}")
        rows = [r for r in self._table(name).rows if matches(preds, r)]
        for col, desc in reversed(order):
            rows.sort(key=lambda r: (r.get(col) is None, norm(r.get(col)) or ""), reverse=desc)
        if distinct:
            pass
        if any(k == "count" for k, _, _ in items):
            if len(items) != 1:
                raise Unsupported("count(*) with other columns")
            return [(len(rows),)], [items[0][2] or "count"], 1
        rows = rows[offset:]
        if limit is not None:
            rows = rows[:limit]
        out, cols = [], []
        for kind, val, alias_ in items:
            if kind == "star":
                cols += sorted({k for r in self._table(name).rows for k in r}) or ["id"]
            else:
                cols.append(alias_ or (val[1] if val[0] == "col" else "?column?"))
        for r in rows:
            vals = []
            for kind, val, _ in items:
                if kind == "star":
                    allcols = sorted({k for rr in self._table(name).rows for k in rr}) or ["id"]
                    vals += [r.get(c) for c in allcols]
                else:
                    vals.append(eval_value(val, r))
            out.append(tuple(vals))
        if distinct:
            seen, uniq = set(), []
            for r in out:
                k = tuple(norm(v) for v in r)
                if k not in seen:
                    seen.add(k)
                    uniq.append(r)
            out = uniq
        return out, cols, len(out)

    def _select_item(self, p: P):
        if p.take("*"):
            return ("star", None, None)
        tok = p.peek()
        if tok.kind == "id" and p.peek(1).text == "(":
            fn = tok.up
            if fn in ("COUNT",):
                p.next()
                p.need("(")
                if not p.take("*"):
                    parse_value(p)
                p.need(")")
                alias = p.ident() if p.take("AS") else None
                return ("count", None, alias)
            if fn in ("PG_TRY_ADVISORY_LOCK", "PG_ADVISORY_LOCK", "PG_TRY_ADVISORY_XACT_LOCK",
                      "PG_ADVISORY_UNLOCK", "PG_ADVISORY_XACT_LOCK"):
                p.next()
                p.need("(")
                depth = 1
                while depth:
                    t = p.next()
                    if t.text == "(":
                        depth += 1
                    elif t.text == ")":
                        depth -= 1
                kind = {"PG_ADVISORY_UNLOCK": "unlock", "PG_ADVISORY_XACT_LOCK": "xactlock"}.get(fn, "lock")
                alias = p.ident() if p.take("AS") else None
                return (kind, None, alias)
            raise Unsupported(f"function {tok.text}() in a select list")
        val = parse_value(p)
        alias = None
        if p.take("AS"):
            alias = p.ident()
        return ("expr", val, alias)

    # -- INSERT ------------------------------------------------------------
    def _insert(self, p: P, flat):
        p.need("INSERT")
        p.need("INTO")
        name = bare(p.ident())
        if p.take("AS"):
            p.ident()
        cols = None
        if p.at("(") and p.peek(1).up != "SELECT":
            p.next()
            cols = [bare(p.ident())]
            while p.take(","):
                cols.append(bare(p.ident()))
            p.need(")")
        new_rows = []
        if p.take("VALUES"):
            while True:
                p.need("(")
                vals = [parse_value(p)]
                while p.take(","):
                    vals.append(parse_value(p))
                p.need(")")
                if cols is None or len(vals) != len(cols):
                    raise Unsupported("INSERT VALUES needs a column list of the same length")
                new_rows.append({c: eval_value(v) for c, v in zip(cols, vals)})
                if not p.take(","):
                    break
        elif p.at("SELECT") or (p.at("(") and p.peek(1).up == "SELECT"):
            paren = bool(p.take("("))
            rows, scols, _ = self._select(p, for_insert=True)
            if paren:
                p.need(")")
            names = cols or scols
            new_rows = [dict(zip(names, r)) for r in rows]
        elif p.take("DEFAULT"):
            p.need("VALUES")
            new_rows = [{}]
        else:
            raise Unsupported(f"INSERT form: {flat[:200]}")
        conflict = None
        if p.take("ON"):
            p.need("CONFLICT")
            target = []
            if p.take("("):
                target = [bare(p.ident())]
                while p.take(","):
                    target.append(bare(p.ident()))
                p.need(")")
                if p.take("WHERE"):
                    parse_where(p)
            elif p.at("ON"):
                raise Unsupported("ON CONFLICT ON CONSTRAINT")
            p.need("DO")
            if p.take("NOTHING"):
                conflict = ("nothing", target, [])
            else:
                p.need("UPDATE")
                p.need("SET")
                sets = self._parse_sets(p)
                if p.take("WHERE"):
                    raise Unsupported("ON CONFLICT … DO UPDATE … WHERE")
                conflict = ("update", target, sets)
        returning = self._parse_returning(p)
        if not p.done():
            raise Unsupported(f"unexpected {p.peek().text!r} in INSERT")
        t = self._table(name)
        out, after = [], []
        for r in new_rows:
            self._count_write()
            existing = None
            if conflict and conflict[1]:
                for e in t.rows:
                    if all(norm(e.get(c)) == norm(r.get(c)) for c in conflict[1]):
                        existing = e
                        break
            if existing is not None:
                if conflict[0] == "nothing":
                    continue
                before = dict(existing)
                for c, v in conflict[2]:
                    existing[c] = eval_value(v, existing, excluded=r)
                self.writes.append(Write("update", name, flat, [before], [dict(existing)]))
                out.append(existing)
                continue
            r = dict(r)
            if "id" not in r or r["id"] is None:
                t.seq += 1
                r["id"] = t.seq
            t.rows.append(r)
            after.append(dict(r))
            out.append(r)
        if after:
            self.writes.append(Write("insert", name, flat, [], after))
        if returning:
            return [tuple(r.get(c) for c in returning) for r in out], returning, len(out)
        return [], [], len(out)

    def _parse_sets(self, p):
        sets = []
        while True:
            col = bare(p.ident())
            p.need("=")
            sets.append((col, parse_value(p)))
            if not p.take(","):
                break
        return sets

    def _parse_returning(self, p):
        if not p.take("RETURNING"):
            return None
        if p.take("*"):
            raise Unsupported("RETURNING *")
        cols = [bare(p.ident())]
        while p.take(","):
            cols.append(bare(p.ident()))
        return cols

    # -- UPDATE / DELETE ---------------------------------------------------
    def _update(self, p: P, flat):
        p.need("UPDATE")
        name = bare(p.ident())
        if p.peek().kind == "id" and p.peek().up != "SET":
            p.ident()
        p.need("SET")
        sets = self._parse_sets(p)
        if p.at("FROM"):
            raise Unsupported("UPDATE … FROM")
        preds = parse_where(p) if p.take("WHERE") else []
        returning = self._parse_returning(p)
        if not p.done():
            raise Unsupported(f"unexpected {p.peek().text!r} in UPDATE")
        t = self._table(name)
        before, after, out = [], [], []
        for r in t.rows:
            if matches(preds, r):
                self._count_write()
                before.append(dict(r))
                new = {c: eval_value(v, r) for c, v in sets}
                r.update(new)
                after.append(dict(r))
                out.append(r)
        self.writes.append(Write("update", name, flat, before, after))
        if returning:
            return [tuple(r.get(c) for c in returning) for r in out], returning, len(out)
        return [], [], len(out)

    def _delete(self, p: P, flat):
        p.need("DELETE")
        p.need("FROM")
        name = bare(p.ident())
        if p.peek().kind == "id" and p.peek().up not in ("WHERE", "RETURNING", "USING"):
            p.ident()
        if p.at("USING"):
            raise Unsupported("DELETE … USING")
        preds = parse_where(p) if p.take("WHERE") else []
        returning = self._parse_returning(p)
        if not p.done():
            raise Unsupported(f"unexpected {p.peek().text!r} in DELETE")
        t = self._table(name)
        keep, gone = [], []
        for r in t.rows:
            (gone if matches(preds, r) else keep).append(r)
        if gone:
            self._count_write()
        t.rows = keep
        self.writes.append(Write("delete", name, flat, [dict(r) for r in gone], []))
        if returning:
            return [tuple(r.get(c) for c in returning) for r in gone], returning, len(gone)
        return [], [], len(gone)

    # -- COPY ------------------------------------------------------------------
    def copy_rows(self, table: str, columns: list, rows: list[list], sql: str):
        name = bare(table)
        t = self._table(name)
        after = []
        self._count_write()
        for vals in rows:
            if len(vals) != len(columns):
                raise Unsupported(f"COPY {name}: {len(vals)} fields for {len(columns)} columns")
            r = dict(zip(columns, vals))
            if "id" not in r:
                t.seq += 1
                r["id"] = t.seq
            t.rows.append(r)
            after.append(dict(r))
        self.writes.append(Write("copy", name, sql, [], after))


def _unescape_text(field_: str, null: str):
    if field_ == null:
        return None
    if "\\" not in field_:
        return field_
    out, i = [], 0
    while i < len(field_):
        c = field_[i]
        if c == "\\" and i + 1 < len(field_):
            n = field_[i + 1]
            out.append({"t": "\t", "n": "\n", "r": "\r", "\\": "\\"}.get(n, n))
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


class FakeCursor:
    _importkit_fake = True

    def __init__(self, db: FakeDB, dict_rows=False):
        self.db, self.dict_rows = db, dict_rows
        self._rows, self._cols = [], []
        self.rowcount = -1
        self.description = None
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def __iter__(self):
        while True:
            r = self.fetchone()
            if r is None:
                return
            yield r

    def close(self):
        self.closed = True

    def _shape(self, r):
        return dict(zip(self._cols, r)) if self.dict_rows else r

    def execute(self, sql, params=None):
        rows, cols, n = self.db.execute(sql, params)
        self._rows, self._cols, self.rowcount = list(rows), cols, n
        self.description = [(c, None, None, None, None, None, None) for c in cols] if cols else None
        return None

    def executemany(self, sql, seq):
        total = 0
        for params in seq:
            self.execute(sql, params)
            total += max(self.rowcount, 0)
        self.rowcount = total

    def _execute_values(self, sql, argslist, template, fetch):
        argslist = list(argslist)
        if sql.count("%s") != 1:
            raise Unsupported("execute_values SQL must have exactly one %s")
        results = []
        for chunk_start in range(0, len(argslist), 500):
            chunk = argslist[chunk_start:chunk_start + 500]
            if not chunk:
                continue
            n = len(chunk[0])
            tpl = template or "(" + ",".join(["%s"] * n) + ")"
            text = sql.replace("%s", ",".join([tpl] * len(chunk)))
            flat = [v for row in chunk for v in row]
            self.execute(text, flat)
            results += self._rows
        if fetch:
            return [self._shape(r) for r in results]
        return None

    def fetchone(self):
        if not self._rows:
            return None
        return self._shape(self._rows.pop(0))

    def fetchall(self):
        rows, self._rows = self._rows, []
        return [self._shape(r) for r in rows]

    def fetchmany(self, size=None):
        size = size or 1
        rows, self._rows = self._rows[:size], self._rows[size:]
        return [self._shape(r) for r in rows]

    def copy_from(self, file, table, sep="\t", null="\\N", size=8192, columns=None):
        text = file.read()
        if isinstance(text, bytes):
            text = text.decode()
        if columns is None:
            raise Unsupported(f"copy_from into {table} without a column list")
        rows = [[_unescape_text(f, null) for f in line.split(sep)]
                for line in text.split("\n") if line != ""]
        self.db.statements.append((f"COPY {table} ({', '.join(columns)}) FROM STDIN", ()))
        self.db.copy_rows(table, list(columns), rows, f"COPY {table}")

    def copy_expert(self, sql, file, size=8192):
        flat = " ".join(sql.split())
        m = re.match(r"COPY\s+([A-Za-z_][\w.]*)\s*\(([^)]*)\)\s+FROM\s+STDIN(.*)$", flat, re.I)
        if not m:
            raise Unsupported(f"copy_expert form: {flat[:200]}")
        table, cols, opts = m.group(1), [bare(c.strip().strip('"')) for c in m.group(2).split(",")], m.group(3)
        text = file.read()
        if isinstance(text, bytes):
            text = text.decode()
        self.db.statements.append((flat, ()))
        if re.search(r"\bcsv\b", opts, re.I):
            nm = re.search(r"NULL\s+'([^']*)'", opts, re.I)
            null = nm.group(1) if nm else ""
            header = bool(re.search(r"HEADER", opts, re.I))
            rows = list(csv.reader(io.StringIO(text)))
            if header:
                rows = rows[1:]
            rows = [[None if f == null else f for f in r] for r in rows if r]
        else:
            nm = re.search(r"NULL\s+'([^']*)'", opts, re.I)
            null = nm.group(1).replace("\\\\", "\\") if nm else "\\N"
            rows = [[_unescape_text(f, null) for f in line.split("\t")]
                    for line in text.split("\n") if line != ""]
        self.db.copy_rows(table, cols, rows, flat)

    def mogrify(self, sql, params=None):
        raise Unsupported("mogrify needs a real connection")


class FakeAppConn:
    """The app's `get_db_context()` connection over a FakeDB: `?`
    placeholders (backend/database.py ConnectionWrapper turns them into
    `%s`) and dict rows, for code that takes the app's connection rather
    than a raw psycopg2 one."""

    def __init__(self, db: FakeDB):
        self.db = db

    def execute(self, sql, params=None):
        cur = FakeCursor(self.db, dict_rows=True)
        cur.execute(sql.replace("?", "%s"), params)
        return cur

    def commit(self):
        self.db.commit()

    def rollback(self):
        self.db.rollback()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        if exc_type:
            self.rollback()
        else:
            self.commit()
        return False


class FakeConn:
    """What `load(conn, …)` receives."""

    def __init__(self, db: FakeDB):
        self.db = db
        self.autocommit = False
        self.closed = 0
        self.closed_by_importer = False

    def cursor(self, *args, cursor_factory=None, **kw):
        dict_rows = bool(cursor_factory) and "dict" in getattr(cursor_factory, "__name__", "").lower()
        return FakeCursor(self.db, dict_rows=dict_rows)

    def execute(self, sql, params=None):
        cur = self.cursor()
        cur.execute(sql, params)
        return cur

    def commit(self):
        self.db.commit()

    def rollback(self):
        self.db.rollback()

    def close(self):
        self.closed_by_importer = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        if exc_type:
            self.rollback()
        else:
            self.commit()
        return False
