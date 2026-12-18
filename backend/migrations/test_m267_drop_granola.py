"""Unit tests for m267_drop_granola and full Granola removal (HUD-564)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@127.0.0.1:5432/test")

from backend.migrations import m267_drop_granola as m267
from backend.routers import search as search_router
from backend.services import account_data, app_rls, db_context, rls_catalog


class _FakeConn:
    def __init__(self) -> None:
        self.statements: list[str] = []
        self.committed = False

    def execute(self, sql: str, params=None):
        self.statements.append(sql)

    def commit(self) -> None:
        self.committed = True


def test_m267_drops_granola_tables():
    assert m267.MIGRATION_VERSION == 267
    conn = _FakeConn()
    m267.migrate(conn)

    assert conn.committed is True
    assert conn.statements[0] == m267.LOCK_TIMEOUT

    expected = {"granola_transcripts", "granola_auth", "granola_oauth_state"}
    assert set(m267.DROP_TABLES) == expected
    for table in expected:
        assert f"DROP TABLE IF EXISTS public.{table} CASCADE" in conn.statements


def test_granola_removed_from_registries_and_modules():
    assert not (REPO_ROOT / "backend" / "routers" / "granola.py").exists()
    assert not (REPO_ROOT / "backend" / "services" / "granola.py").exists()
    assert not (REPO_ROOT / "frontend" / "src" / "pages" / "Transcripts.tsx").exists()

    for table in ("granola_transcripts", "granola_auth", "granola_oauth_state"):
        assert table in account_data.BY_USER_ID  # kept classified for pre-m267 backup erasure
        assert table not in app_rls.CREDENTIAL_TABLES
        assert table not in app_rls.OPS_SPEC
        assert table not in rls_catalog.EXEMPT

    assert "sweep.granola" not in db_context.CROSS_USER_REASONS
    assert "transcripts" not in search_router.ALL_SOURCE_KEYS

    from backend.mcp_tools import TOOLS
    assert "get_transcripts" not in TOOLS

    from mcp_server import dna_server
    for table in ("granola_transcripts", "granola_auth", "granola_oauth_state"):
        assert table not in dna_server._SQL_OWNED_TABLES
        assert table not in dna_server._SQL_DENIED_TABLES
    assert not hasattr(dna_server, "get_granola_transcripts")
    assert not hasattr(dna_server, "get_granola_transcript")

    from backend import main as backend_main
    granola_routes = [
        getattr(r, "path", "") for r in backend_main.app.routes
        if getattr(r, "path", "").startswith("/api/granola")
    ]
    assert not granola_routes, f"leftover /api/granola routes: {granola_routes}"
    assert not hasattr(backend_main, "_granola_pass")
    assert not hasattr(backend_main, "schedule_granola_sync")

    app_routes = (REPO_ROOT / "frontend" / "src" / "AppRoutes.tsx").read_text(encoding="utf-8")
    assert '<Route path="/transcripts" element={<Navigate to="/" replace />} />' in app_routes
    layout = (REPO_ROOT / "frontend" / "src" / "components" / "layout" / "Layout.tsx").read_text(encoding="utf-8")
    assert "'/transcripts'" not in layout
    nav_icons = (REPO_ROOT / "frontend" / "src" / "components" / "layout" / "NavIcons.tsx").read_text(encoding="utf-8")
    assert "'transcripts'" not in nav_icons
    use_search = (REPO_ROOT / "frontend" / "src" / "hooks" / "useUniversalSearch.ts").read_text(encoding="utf-8")
    assert "key: 'transcripts'" not in use_search

    for ext in ("html", "txt"):
        tpl = (REPO_ROOT / "backend" / "services" / "mail" / "templates" / f"account_deleted.{ext}").read_text(encoding="utf-8")
        assert "granola" not in tpl.lower(), f"account_deleted.{ext} still mentions Granola"


if __name__ == "__main__":
    test_m267_drops_granola_tables()
    test_granola_removed_from_registries_and_modules()
    print("PASS: m267_drop_granola and Granola removal")
