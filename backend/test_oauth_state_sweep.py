"""Expired OAuth states get swept, and every flow that writes one sweeps.

`oauth_states` had 48 rows when this was written, the oldest expired in May.
Consumed states are deleted; abandoned ones — tab closed, consent denied,
never returned — were not, and nothing ran on a schedule to catch them. They
were inert (expiry is checked on read since the tenancy audit, finding 12) but
they were still a pile of kept secrets.

The sweep runs on the way in, so there is no scheduler to fall behind. That
only works if every writer calls it, which is the second half of this file.

`python backend/test_oauth_state_sweep.py`.
"""

import ast
import os
import pathlib
import re
import sys
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.database import purge_expired_oauth_states  # noqa: E402


class _Cursor:
    def __init__(self, rowcount): self.rowcount = rowcount


class FakeConn:
    """Records what it was asked to run."""

    def __init__(self, rowcount=3, blow_up=False):
        self.calls, self._rowcount, self._blow_up = [], rowcount, blow_up

    def execute(self, sql, params=()):
        if self._blow_up:
            raise RuntimeError("connection is having a bad day")
        self.calls.append((sql, params))
        out = type("R", (), {})()
        out._cursor = _Cursor(self._rowcount)
        return out


def test_it_deletes_by_expiry():
    conn = FakeConn()
    n = purge_expired_oauth_states(conn)
    assert n == 3, n
    sql, params = conn.calls[0]
    assert re.search(r"DELETE\s+FROM\s+oauth_states", sql, re.I), sql
    assert "expires_at <" in sql, sql
    assert len(params) == 1


def test_the_cutoff_is_an_aware_instant_at_now():
    """expires_at is a real timestamptz since m106, so the cutoff is exact.

    It used to be text holding two shapes — some rows naive, some UTC-aware —
    and comparing them as strings only worked well away from the boundary,
    which is what the old day of grace bought. Nothing to work around now: an
    expired state is expired.
    """
    conn = FakeConn()
    purge_expired_oauth_states(conn)
    cutoff = conn.calls[0][1][0]
    assert isinstance(cutoff, datetime), type(cutoff)
    assert cutoff.tzinfo is not None, "must be comparable to a timestamptz"
    assert abs(datetime.now(timezone.utc) - cutoff) < timedelta(seconds=5)


def test_grace_is_available_but_off_by_default():
    conn = FakeConn()
    purge_expired_oauth_states(conn, grace_hours=24)
    cutoff = conn.calls[0][1][0]
    age = datetime.now(timezone.utc) - cutoff
    assert timedelta(hours=23) < age < timedelta(hours=25), age


def test_a_live_state_is_not_in_range():
    """A state minted now sits after the cutoff, so it survives."""
    conn = FakeConn()
    purge_expired_oauth_states(conn)
    cutoff = conn.calls[0][1][0]
    assert datetime.now(timezone.utc) + timedelta(minutes=10) > cutoff
    assert datetime.now(timezone.utc) - timedelta(days=30) < cutoff


def test_a_broken_sweep_does_not_block_a_sign_in():
    assert purge_expired_oauth_states(FakeConn(blow_up=True)) == 0


# ── Every writer sweeps ─────────────────────────────────────────────────────

WRITES = re.compile(r"INSERT\s+(?:OR\s+REPLACE\s+)?INTO\s+oauth_states", re.I)


def state_writers():
    """(file, line) for each statement that inserts an oauth_states row."""
    found = []
    for sub in ("routers", "auth", "services"):
        for p in sorted((ROOT / "backend" / sub).rglob("*.py")):
            if p.name.startswith("test_"):
                continue
            src = p.read_text(encoding="utf-8")
            try:
                tree = ast.parse(src)
            except SyntaxError:
                continue
            for n in ast.walk(tree):
                txt = n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else None
                if txt and WRITES.search(txt):
                    found.append((p, n.lineno))
    return found


def test_every_writer_sweeps_first():
    """The sweep has no scheduler behind it, so a writer that skips it is a leak."""
    writers = state_writers()
    assert len(writers) >= 4, f"only {len(writers)} writers found; the scan is broken"
    missing = []
    for p, lineno in writers:
        lines = p.read_text(encoding="utf-8").split("\n")
        # Look back over the enclosing block, not the whole file.
        window = "\n".join(lines[max(0, lineno - 12):lineno])
        if "purge_expired_oauth_states(" not in window:
            missing.append(f"{p.relative_to(ROOT)}:{lineno}")
    if missing:
        raise AssertionError(
            "oauth_states written without sweeping expired rows first:\n    "
            + "\n    ".join(missing))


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
