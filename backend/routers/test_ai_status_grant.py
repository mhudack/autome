#!/usr/bin/env python3
"""/api/onboarding/ai-status reports a completed MCP OAuth grant (HUD-296).

The setup checklist's "Add Autome to Claude" sub-item ticks from
`mcp_granted`: true for an approved, unrevoked OAuth client (Claude's or
ChatGPT's) or any non-in-app client that has read the person's data, false
for neither. The in-app first question doesn't count as a grant.
"""

import contextlib
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://test@127.0.0.1:1/test")

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class Conn:
    def __init__(self, clients, consent):
        self.clients, self.consent = clients, consent
        self.sql = []
        self.params = []

    def execute(self, sql, params=()):
        self.sql.append(sql)
        self.params.append((sql, tuple(params)))
        rows = self.clients if "FROM ai_clients" in sql else ([{"x": 1}] if self.consent else [])
        return type("R", (), {"fetchall": lambda s: rows, "fetchone": lambda s: rows[0] if rows else None})()


def status(clients, consent):
    from backend.routers import onboarding as o
    conn = Conn(clients, consent)

    @contextlib.contextmanager
    def ctx():
        yield conn

    o.get_db_context = ctx
    o.activation.activation_state = lambda c, uid: {"activated": False}
    out = o.ai_status(type("U", (), {"user_id": 7})())
    return out, conn


def test_grant_from_consent():
    out, conn = status([], True)
    check("an unrevoked consent is a grant", out["mcp_granted"] is True)
    q = next(s for s in conn.sql if "oauth_client_consents" in s)
    check("consent is this person's and the client unrevoked",
          "c.user_id = %s" in q and "o.revoked_at IS NULL" in q)
    check("the query is bound to the caller's id", (q, (7,)) in conn.params)


def test_grant_from_client_seen():
    out, _ = status([{"client": "chatgpt", "first_seen_at": None, "last_seen_at": None}], False)
    check("a client that read their data is a grant", out["mcp_granted"] is True)


def test_in_app_is_not_a_grant():
    out, _ = status([{"client": "in_app", "first_seen_at": None, "last_seen_at": None}], False)
    check("the in-app question is not a grant", out["mcp_granted"] is False)


def test_nothing():
    out, _ = status([], False)
    check("no consent, no client: not granted", out["mcp_granted"] is False)


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            try:
                fn()
            except Exception as e:
                import traceback
                traceback.print_exc()
                failures.append(name)
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
