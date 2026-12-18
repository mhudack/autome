"""Unit tests for m265_drop_team_and_tooling and weekly-digest cron cutover."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.migrations import m265_drop_team_and_tooling as m265
from backend.services import cron_registry


class _FakeConn:
    def __init__(self) -> None:
        self.statements: list[str] = []
        self.committed = False

    def execute(self, sql: str, params=None):
        self.statements.append(sql)

    def commit(self) -> None:
        self.committed = True


def test_m265_drops_expected_tables_policies_and_principals():
    conn = _FakeConn()
    m265.migrate(conn)

    assert conn.committed is True
    assert conn.statements[0] == m265.LOCK_TIMEOUT
    assert "DROP POLICY IF EXISTS hh_auth_keyed ON users" in conn.statements
    assert "DROP POLICY IF EXISTS hh_app_principals ON users" in conn.statements

    for t in ("wiki_pages", "wiki_blocks", "wiki_links"):
        assert f"DROP POLICY IF EXISTS hh_app_team_wiki_read ON {t}" in conn.statements
        assert f"DROP POLICY IF EXISTS hh_app_team_wiki_write ON {t}" in conn.statements

    expected_tables = {
        "agent_tokens",
        "agent_clients",
        "agent_enrollments",
        "ritual_runs",
        "ritual_alerts",
        "ritual_budget_changes",
        "ritual_state",
        "rituals",
        "rules_edits",
        "team_page_blocks",
        "team_page_revisions",
        "team_write_log",
        "team_goals",
        "linear_agent_events",
        "linear_agent_apps",
    }
    assert set(m265.DROP_TABLES) == expected_tables
    for table in expected_tables:
        assert f"DROP TABLE IF EXISTS public.{table} CASCADE" in conn.statements

    assert "DROP INDEX IF EXISTS idx_team_pages_lower_title" in conn.statements
    assert any("DELETE FROM wiki_pages" in s and "kind IN ('agent', 'team')" in s for s in conn.statements)
    assert any("DELETE FROM users WHERE kind IN ('agent', 'team')" in s for s in conn.statements)


def test_weekly_digest_cron_job_and_script():
    weekly = [j for j in cron_registry.REQUIRED_JOBS if "weekly digest" in j["name"]]
    assert len(weekly) == 1
    job = weekly[0]
    assert job["enabled"] is False
    assert job["schedule"]["expr"] == "0 9 * * 1"
    assert job["shell"] == "/data/FullDNA/scripts/weekly-digest.sh"
    assert any("rituals watchdog" in j["name"] for j in cron_registry.RETIRED_JOBS)

    import subprocess
    script = REPO_ROOT / "scripts" / "weekly-digest.sh"
    assert script.is_file()
    mode = os.stat(script).st_mode
    assert mode & stat.S_IXUSR, "scripts/weekly-digest.sh must be executable"
    syntax = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr
    text = script.read_text(encoding="utf-8")
    assert "/api/internal/digest/run" in text
    assert "127.0.0.1:8001" in text
    assert "-H @-" in text  # token passed via stdin, not argv


def test_digest_cron_endpoint_auth():
    import tempfile
    os.environ.setdefault("DATABASE_URL", "postgresql://test:test@127.0.0.1:5432/test")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.routers import digest, email_admin

    app = FastAPI()
    app.include_router(digest.router)
    loopback = TestClient(app, client=("127.0.0.1", 12345))
    remote = TestClient(app, client=("10.0.0.5", 12345))

    with tempfile.TemporaryDirectory() as td:
        tok_file = Path(td) / "channel-token"
        tok_file.write_text("secret-cron-token-value\n", encoding="utf-8")

        sample_summary = {"people": 1, "queued": 1, "skipped": {}, "errors": 0}
        with patch.object(email_admin, "CRON_TOKEN_FILE", tok_file), \
             patch("backend.services.weekly_digest.run", return_value=sample_summary):
            # Missing bearer token -> 404
            r = loopback.post("/api/internal/digest/run")
            assert r.status_code == 404, r.status_code

            # Wrong bearer token -> 404
            r_bad = loopback.post(
                "/api/internal/digest/run",
                headers={"Authorization": "Bearer wrong-token"},
            )
            assert r_bad.status_code == 404, r_bad.status_code

            # Non-loopback client with valid token -> 404
            r_remote = remote.post(
                "/api/internal/digest/run",
                headers={"Authorization": "Bearer secret-cron-token-value"},
            )
            assert r_remote.status_code == 404, r_remote.status_code

            # Loopback + valid token -> 200 and runs weekly_digest
            r_ok = loopback.post(
                "/api/internal/digest/run",
                headers={"Authorization": "Bearer secret-cron-token-value"},
            )
            assert r_ok.status_code == 200, r_ok.text
            assert r_ok.json() == {"ran": True, **sample_summary}

            # Overlap lock contention -> 200 with {"skipped": "already running"}
            assert digest._run_lock.acquire(blocking=False)
            try:
                r_busy = loopback.post(
                    "/api/internal/digest/run",
                    headers={"Authorization": "Bearer secret-cron-token-value"},
                )
                assert r_busy.status_code == 200, r_busy.text
                assert r_busy.json() == {"skipped": "already running"}
            finally:
                digest._run_lock.release()


if __name__ == "__main__":
    test_m265_drops_expected_tables_policies_and_principals()
    test_weekly_digest_cron_job_and_script()
    test_digest_cron_endpoint_auth()
    print("PASS: m265 and weekly digest cron cutover")
