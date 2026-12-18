"""Make an import test hermetic before anything else is imported.

`import backend.testing.importkit` runs this first. It:

  * puts the repo root on `sys.path` and sets the env the backend modules
    want at import time (a DATABASE_URL that points nowhere);
  * blocks the network: any socket connect outside AF_UNIX raises
    `NetworkBlocked`. A parse is pure (contract.py), and a test run must not
    reach Ensembl, UCSC or GitHub — only `gen_array_fixtures.py --refresh`
    does;
  * swaps the backend's connection getters for ones that raise: `load`
    writes through the connection it is handed, and an importer that opens
    its own would write somewhere the kit can't see;
  * routes `psycopg2.extras.execute_values` / `execute_batch` through the
    fake cursor as plain statements, so loaders that use them work on
    `fakedb` unchanged.
"""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "importkit")


class NetworkBlocked(RuntimeError):
    """An import test tried to open a network connection."""


_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _guarded(real):
    def connect(self, address):
        if self.family == getattr(socket, "AF_UNIX", None):
            return real(self, address)
        raise NetworkBlocked(f"network access during an import test: {address!r}")
    return connect


def block_network() -> None:
    socket.socket.connect = _guarded(_real_connect)
    socket.socket.connect_ex = _guarded(_real_connect_ex)


def allow_network() -> None:
    socket.socket.connect = _real_connect
    socket.socket.connect_ex = _real_connect_ex


class OwnConnection(RuntimeError):
    """`load` tried to open its own database connection."""


def _refuse(*_a, **_k):
    raise OwnConnection("an importer must write through the connection `load` is given, "
                        "not open its own")


def guard_database() -> None:
    """Replace every connection getter in backend.database with `_refuse`."""
    try:
        import backend.database as D
    except Exception:  # noqa: BLE001 — a backend that can't import is reported elsewhere
        return
    for name in ("get_raw_connection", "get_connection", "get_db_connection", "get_db",
                 "get_db_context", "get_conn"):
        if hasattr(D, name):
            setattr(D, name, _refuse)


def _patch_psycopg2_extras() -> None:
    try:
        import psycopg2.extras as X
    except Exception:  # noqa: BLE001
        return
    real_values, real_batch = X.execute_values, X.execute_batch

    def execute_values(cur, sql, argslist, template=None, page_size=100, fetch=False):
        if getattr(cur, "_importkit_fake", False):
            return cur._execute_values(sql, argslist, template, fetch)
        return real_values(cur, sql, argslist, template=template, page_size=page_size, fetch=fetch)

    def execute_batch(cur, sql, argslist, page_size=100):
        if getattr(cur, "_importkit_fake", False):
            for args in argslist:
                cur.execute(sql, args)
            return None
        return real_batch(cur, sql, argslist, page_size=page_size)

    X.execute_values, X.execute_batch = execute_values, execute_batch


block_network()
_patch_psycopg2_extras()
