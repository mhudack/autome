#!/usr/bin/env python3
"""GET /api/dna/insights/glossary answers (HUD-438: a missing import made it a
NameError, and every test passed because nothing called it).

Run: .venv/bin/python backend/routers/test_insights_glossary.py
"""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("DATABASE_URL", "postgresql://u:p@127.0.0.1:1/none")


def _run() -> int:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.auth import dependencies as dep
    from backend.routers import insights as I

    @contextmanager
    def fake_db():
        yield SimpleNamespace(execute=lambda *_a, **_k: SimpleNamespace(
            fetchall=lambda: [{"term": "allele", "definition": "one version of a gene"}]))

    if not hasattr(I, "get_db_context"):
        print("FAIL routers/insights.py doesn't import get_db_context, which the glossary route calls")
        return 1
    I.get_db_context = fake_db
    app = FastAPI()
    app.include_router(I.router)
    app.dependency_overrides[dep.require_auth] = lambda: dep.User(email="a@example.test", name="A", picture="", user_id=1)
    client = TestClient(app, raise_server_exceptions=False)
    r = client.get("/api/dna/insights/glossary")
    ok = r.status_code == 200 and r.json() == {"terms": [{"term": "allele", "definition": "one version of a gene"}]}
    print(("ok   " if ok else "FAIL ") + f"the glossary route answers 200 with its terms  ({r.status_code} {r.text[:120]})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_run())
