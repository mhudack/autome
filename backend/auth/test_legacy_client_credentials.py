#!/usr/bin/env python3
"""HUD-299: no new static client credentials, and legacy use is logged.

`python backend/auth/test_legacy_client_credentials.py`.
"""

import logging
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.auth import token_manager as TM  # noqa: E402
from backend.routers import auth as A  # noqa: E402

failures = []


def check(name, ok):
    if not ok:
        failures.append(name)
        print(f"  FAIL {name}")


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def test_legacy_use_is_logged_with_user_and_client():
    h = _Capture()
    log = logging.getLogger(TM.__name__)
    log.setLevel(logging.INFO)
    log.addHandler(h)
    try:
        TM._log_legacy_static("hh_abc123", 7)
        TM._log_legacy_static("hh_dcr_xyz", 7)
    finally:
        log.removeHandler(h)
    check("legacy client logged once", len(h.lines) == 1)
    check("log names user and client", h.lines and "user_id=7" in h.lines[0] and "client_id=hh_abc123" in h.lines[0])
    check("log carries no secret", not any("secret" in l.lower().replace("static client credential", "") for l in h.lines))


def test_nothing_creates_static_credentials():
    check("no create_oauth_client", not hasattr(TM.TokenManager, "create_oauth_client"))
    posts = [r for r in A.router.routes
             if getattr(r, "path", "").endswith("/oauth/clients") and "POST" in getattr(r, "methods", ())]
    check("no POST /oauth/clients", not posts)
    kept = {(m, r.path) for r in A.router.routes for m in getattr(r, "methods", ())}
    check("list stays", any(m == "GET" and p.endswith("/oauth/clients") for m, p in kept))
    check("revoke stays", any(m == "DELETE" and p.endswith("/oauth/clients/{client_id}") for m, p in kept))


def _run():
    for t in (test_legacy_use_is_logged_with_user_and_client, test_nothing_creates_static_credentials):
        print(t.__name__)
        t()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
