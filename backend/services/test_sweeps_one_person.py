#!/usr/bin/env python3
"""A sweep's trouble with one person stays with that person (HUD-438).

Each pass finds people under a reason, then works as each of them, with one
connection per person. A failed checkout for one must not end the pass for
the rest, and what was already claimed must still be delivered. Also pins the
weekly digest's ritual route: it runs a pass that acts as each person, from a
request bound to the agent.

Run: .venv/bin/python backend/services/test_sweeps_one_person.py
"""
from __future__ import annotations

import asyncio
import os
import sys
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcp_server"))
os.environ.setdefault("DATABASE_URL", "postgresql://u:p@127.0.0.1:1/none")

from psycopg2.pool import PoolError  # noqa: E402

from backend.services import db_context  # noqa: E402

FAILS: list[str] = []
BAD = 2     # the person whose connection can't be had


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


class FakeConn:
    def __init__(self, rows=()):
        self.rows = rows

    def execute(self, _sql, params=()):
        # A lookup by id finds that row; anything else is the sweep's list.
        hit = [r for r in self.rows if params and r.get("id") == params[0]]
        return SimpleNamespace(fetchall=lambda: list(self.rows), fetchone=lambda: hit[0] if hit else None)

    def commit(self):
        pass

    def rollback(self):
        pass


def conn_factory(rows=(), bad=BAD):
    """A get_db_context: the sweep's own list read works; one person's checkout fails."""
    @contextmanager
    def get_conn():
        p = db_context._principal.get()
        if isinstance(p, db_context.Person) and p.user_id == bad:
            raise PoolError("connection pool exhausted")
        yield FakeConn(rows)
    return get_conn


@contextmanager
def patched(obj, **attrs):
    saved = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in saved.items():
            setattr(obj, k, v)


def test_gratitude():
    from backend.services import gratitude_prompts as G
    day = date(2026, 11, 9)
    notified = []
    with patched(G, candidates=lambda c: [(1, "21:00"), (2, "21:00"), (3, "21:00")],
                 prompt_window=lambda *a: day, _exists=lambda *a: False,
                 due=lambda *a: day, claim=lambda *a: True):
        counts = G.run(get_conn=conn_factory(), zone_fn=lambda *a: timezone.utc,
                       notify_fn=lambda uid, *a, **k: notified.append(uid) or {},
                       now_utc=datetime(2026, 11, 9, 21, tzinfo=timezone.utc))
    check("gratitude: a failed checkout for one person costs that person only",
          counts["errors"] == 1 and counts["due"] == 2, counts)
    check("gratitude: everyone already claimed is notified, and those after the failure too",
          notified == [1, 3], notified)


def test_gratitude_notify_failure():
    from backend.services import gratitude_prompts as G
    day = date(2026, 11, 9)
    notified = []

    def notify(uid, *a, **k):
        if uid == 1:
            raise RuntimeError("push provider down")
        notified.append(uid)
        return {}
    with patched(G, candidates=lambda c: [(1, "21:00"), (3, "21:00")],
                 prompt_window=lambda *a: day, _exists=lambda *a: False,
                 due=lambda *a: day, claim=lambda *a: True):
        counts = G.run(get_conn=conn_factory(), zone_fn=lambda *a: timezone.utc, notify_fn=notify,
                       now_utc=datetime(2026, 11, 9, 21, tzinfo=timezone.utc))
    check("gratitude: one failed notify leaves the rest of the claimed list running", notified == [3], notified)
    check("gratitude: and counts as an error, not a send", counts["errors"] == 1 and counts["sent"] == 1, counts)


def test_digest():
    from backend.services import weekly_digest as W
    from backend.services import mail
    pushed = []
    sent = []

    def send_one(conn, uid, today):
        sent.append(uid)
        return {"queued": True, "will_send": True}
    with patched(W, candidates=lambda c: [1, 2, 3], claim=lambda *a: True, send_one=send_one, enabled=lambda *a: True), \
            patched(mail, kick_after_commit=lambda: None):
        counts = W.run(get_conn=conn_factory(), notify_fn=lambda uid, *a, **k: pushed.append(uid),
                       today=date(2026, 11, 9))
    check("digest: a failed checkout for one person costs that person only",
          counts["errors"] == 1 and counts["queued"] == 2 and sent == [1, 3], (counts, sent))
    check("digest: the others still get their push", pushed == [1, 3], pushed)


def test_location():
    from backend import main as M
    from backend import database as DB
    from backend.services import location, weather_sync
    done = []
    get = conn_factory(rows=[{"user_id": 1}, {"user_id": 2}, {"user_id": 3}])

    def rollup(conn, uid, day, **k):
        done.append(uid)
    with patched(DB, get_db_context=get), patched(location, rollup_day=rollup), \
            patched(weather_sync, sync_recent=lambda uid: 0):
        M._weather_and_location_pass()
    check("location: the people after a failed checkout are still enriched",
          set(done) == {1, 3} and done.count(3) == 8, sorted(set(done)))


def test_genome_poll():
    from backend.routers import genome_connect as GC
    rows = [{"id": 10 + u, "user_id": u} for u in (1, 2, 3)]
    started = []

    def refresh(conn, cfg, row):
        return row

    with patched(GC, _cfg_or_none=lambda: SimpleNamespace(environment="sandbox"), _refresh=refresh,
                 _maybe_start_import=lambda row: started.append(row["user_id"]),
                 get_db_context=conn_factory(rows=rows)):
        n = GC.poll_all()
    check("genome: a failed checkout stays with that person", n == 2 and started == [1, 3], (n, started))


def test_genome_poll_any_exception():
    from backend.routers import genome_connect as GC
    rows = [{"id": 10 + u, "user_id": u} for u in (1, 2, 3)]
    started = []

    def refresh(conn, cfg, row):
        if row["user_id"] == 1:
            raise KeyError("a surprise in one row")
        return row

    def start(row):
        if row["user_id"] == 2:
            raise ValueError("import would not start")
        started.append(row["user_id"])

    with patched(GC, _cfg_or_none=lambda: SimpleNamespace(environment="sandbox"), _refresh=refresh,
                 _maybe_start_import=start, get_db_context=conn_factory(rows=rows, bad=-1)):
        n = GC.poll_all()
    check("genome: any exception in the refresh or the import start stays with that person",
          started == [3] and n == 2, (n, started))


def test_conflict_is_still_loud():
    """The try is for one person's trouble. Running a pass inside someone
    else's request is a bug in the caller, and must not read as 'errors: N'."""
    from backend.services import gratitude_prompts as G
    raised = False
    with patched(G, candidates=lambda c: [(1, "21:00")]):
        try:
            with db_context.as_user(9):
                G.run(get_conn=conn_factory(), zone_fn=lambda *a: timezone.utc, notify_fn=lambda *a, **k: {},
                      now_utc=datetime(2026, 11, 9, 21, tzinfo=timezone.utc))
        except db_context.PrincipalConflict:
            raised = True
    check("a pass run inside a different person's context raises, it isn't counted per person", raised)


def test_digest_cron_route():
    """POST /api/internal/digest/run runs detached from any user, then the pass
    acts as each person in turn inside run_in_threadpool."""
    from backend.routers import digest as D
    from backend.services import weekly_digest as W
    seen = []

    def run():
        for uid in (1, 2):
            with db_context.as_user(uid):
                seen.append(db_context._principal.get().user_id)
        return {"people": 2}

    from backend.routers import email_admin as EA
    async def call():
        return await D.cron_digest_run(request=None)

    with patched(W, run=run), patched(EA, _cron_caller=lambda req: None):
        out = asyncio.run(call())
    check("the digest cron route runs the pass detached", out.get("ran") and seen == [1, 2], (out, seen))


def _run() -> int:
    for t in (test_gratitude, test_gratitude_notify_failure, test_digest, test_location, test_genome_poll,
              test_genome_poll_any_exception, test_conflict_is_still_loud, test_digest_cron_route):
        t()
    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(_run())
