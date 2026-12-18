"""Cron jobs management — backed by /data/cron/jobs.json + system cron via the cron channel plugin.

API mutations write jobs.json; a root-owned watcher (scripts/cron-sync-watcher.py)
notices and re-synthesizes /etc/cron.d/fulldna-jobs within ~2s.
"""

import json
import logging
import os
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth.dependencies import require_operator, User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["cron-jobs"])

CRON_JOBS_FILE = Path(os.environ.get("CRON_JOBS_FILE", "/data/cron/jobs.json"))
CRON_TOKEN_FILE = Path(os.environ.get("CRON_CHANNEL_TOKEN_FILE", "/data/cron/channel-token"))
CRON_CHANNEL_PORT = int(os.environ.get("CRON_CHANNEL_PORT", "9876"))


def _read_jobs() -> list:
    try:
        with CRON_JOBS_FILE.open("r") as f:
            data = json.load(f)
        return data if isinstance(data, list) else data.get("jobs", [])
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _write_jobs(jobs: list) -> None:
    """Atomic write back to jobs.json, preserving the original top-level shape."""
    raw = None
    if CRON_JOBS_FILE.exists():
        try:
            raw = json.loads(CRON_JOBS_FILE.read_text())
        except json.JSONDecodeError:
            raw = None
    if isinstance(raw, dict):
        raw["jobs"] = jobs
        out = raw
    else:
        out = jobs
    tmp = CRON_JOBS_FILE.with_suffix(CRON_JOBS_FILE.suffix + ".tmp")
    tmp.write_text(json.dumps(out, indent=2))
    tmp.replace(CRON_JOBS_FILE)


def _format_schedule(job: dict) -> str:
    sched = job.get("schedule", {})
    kind = sched.get("kind", "")
    if kind == "cron":
        expr = sched.get("expr", "")
        tz = sched.get("tz", "London")
        return f"cron: {expr} ({tz})"
    elif kind == "every":
        ms = sched.get("everyMs", 0)
        if ms >= 3600000:
            h = ms / 3600000
            return f"Every {int(h)}h" if h == int(h) else f"Every {h:.1f}h"
        elif ms >= 60000:
            return f"Every {ms // 60000}m"
        else:
            return f"Every {ms // 1000}s"
    elif kind == "at":
        at = sched.get("at", "")
        return f"One-shot: {at[:16].replace('T', ' ')}"
    return str(sched)


def _extract_description(job: dict) -> str:
    payload = job.get("payload", {})
    msg = payload.get("message", "") or payload.get("text", "")
    if len(msg) > 200:
        return msg[:200] + "..."
    return msg


def _format_job(job: dict) -> dict:
    state = job.get("state", {})
    return {
        "id": job.get("id"),
        "name": job.get("name", "Unnamed"),
        "enabled": job.get("enabled", True),
        "schedule": _format_schedule(job),
        "description": _extract_description(job),
        "status": "one-shot" if job.get("schedule", {}).get("kind") == "at" else "recurring",
        "last_run_at": state.get("lastRunAtMs"),
        "last_status": state.get("lastStatus"),
        "last_duration_ms": state.get("lastDurationMs"),
        "next_run_at": state.get("nextRunAtMs"),
        "consecutive_errors": state.get("consecutiveErrors", 0),
        "delete_after_run": job.get("deleteAfterRun", False),
    }


def _trigger_now(job_id: str) -> dict:
    """POST to the cron channel plugin's /trigger endpoint."""
    if not CRON_TOKEN_FILE.exists():
        raise HTTPException(503, "cron channel token file missing — plugin not initialized")
    token = CRON_TOKEN_FILE.read_text().strip()
    if not token:
        raise HTTPException(503, "cron channel token is empty")
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(
                f"http://127.0.0.1:{CRON_CHANNEL_PORT}/trigger",
                json={"job_id": job_id},
                headers={"Authorization": f"Bearer {token}"},
            )
    except httpx.RequestError as e:
        raise HTTPException(502, f"cron channel unreachable: {e}")
    if resp.status_code == 404:
        raise HTTPException(404, "Job not found")
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("error", resp.text)
        except Exception:
            detail = resp.text
        raise HTTPException(resp.status_code, f"cron channel rejected trigger: {detail}")
    try:
        return resp.json()
    except Exception:
        return {"ok": True}


@router.get("/cron-jobs")
def list_cron_jobs(user: User = Depends(require_operator)):
    """Return all cron jobs with formatted details.

    Operator-only, and the reason is the same one that closed the assistant
    routes. These jobs are prompts that run inside the server's Claude
    session — one identity's MCP tools, plugin surface and filesystem — so
    reading them is reading what that session is told to do, and running one
    is telling it (tenancy audit IV, finding 1).

    They were readable from the open internet once: an unauthenticated GET
    returned 200 with every prompt, including a trading job naming the path
    of its own portfolio file (tenancy audit, finding 4). Requiring a session
    fixed the anonymous half and left the rest — anyone invited to the
    service could still read, toggle and run them.
    """
    jobs = _read_jobs()
    return [_format_job(j) for j in jobs]


class UpdateJobRequest(BaseModel):
    enabled: bool | None = None


@router.patch("/cron-jobs/{job_id}")
def update_cron_job(job_id: str, body: UpdateJobRequest,
                    user: User = Depends(require_operator)):
    """Enable or disable a cron job. Re-syncs /etc/cron.d/ on success.

    Operator-only: the jobs are not owned per person, so enabling one is
    enabling it for the machine."""
    if body.enabled is None:
        raise HTTPException(400, "No changes specified")
    # Locked across read-modify-write: the app's startup install
    # (services/cron_registry.py) writes the same file (HUD-238).
    from ..services.cron_registry import jobs_lock
    with jobs_lock(CRON_JOBS_FILE):
        jobs = _read_jobs()
        target = next((j for j in jobs if j.get("id") == job_id), None)
        if target is None:
            raise HTTPException(404, "Job not found")
        target["enabled"] = bool(body.enabled)
        _write_jobs(jobs)
    # cron-sync-watcher.py picks up the mtime change within ~2s and rewrites /etc/cron.d/.
    return {"ok": True, "id": job_id, "enabled": target["enabled"]}


@router.post("/cron-jobs/{job_id}/run")
def run_cron_job(job_id: str, user: User = Depends(require_operator)):
    """Trigger a cron job to run immediately.

    Operator-only, and this is the one that mattered: the trigger hands the
    job's prompt to the server's Claude session, which answers with the
    operator's tools whoever asked. `/api/assistant/ask` has required an
    operator since the first audit for exactly this reason; this reached the
    same session by another door."""
    return {"ok": True, "result": _trigger_now(job_id)}
