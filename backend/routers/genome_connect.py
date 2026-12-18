"""Order (or connect) a genome through Genome Computer, follow it, import it.

docs/plans/genome-computer-ordering.md has the design. In short:
  POST /api/genome/connect           → a hosted-flow URL for this user
  GET  /api/genome/connect           → where their genome is (the tracker)
  POST /api/genome/connect/permissions → ask again for download permission
  POST /api/genome/connect/import    → (re)import the bundle now
  POST /api/webhooks/genome-computer → GC's signed lifecycle events
plus a background poll (main.py) in case a webhook is missed.

A ready genome becomes an ordinary `.genome` upload: the bundle is downloaded
to the upload directory and handed to the same worker an upload uses, so
everything after it — QC, PGx, PRS, insights — is unchanged.
"""

import hashlib
import json
import logging
import os
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from ..auth.dependencies import User, require_auth
from ..database import get_db_context
from ..services import db_context
from ..services import genome_computer as gc
from .features import order_genome_enabled

logger = logging.getLogger(__name__)

router = APIRouter(tags=["genome-computer"])

FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/")
RETURN_PATH = "/genome/connect/return"
STALE_SECONDS = 10 * 60
# While GC is waiting on the person, they are usually just back from its
# checkout and watching the page. Ten minutes of staleness left them looking
# at "Complete order on Genome Computer" after they had, until they reloaded.
WAITING_STALE_SECONDS = 5
# Free space to keep on the volume beyond the bundle itself, and a ceiling
# on what we'll accept as one bundle.
DISK_MARGIN_BYTES = 2 * 1024 ** 3
MAX_BUNDLE_BYTES = 20 * 1024 ** 3

_importing: set = set()
_importing_lock = threading.Lock()


def _now():
    return datetime.now(timezone.utc)


def _cfg_or_none():
    try:
        return gc.config()
    except gc.NotConfigured:
        return None


def _row(conn, user_id, environment) -> Optional[dict]:
    r = conn.execute(
        "SELECT * FROM genome_connections WHERE user_id = %s AND environment = %s",
        (user_id, environment),
    ).fetchone()
    return dict(r) if r else None


def _has_genome(conn, user_id) -> bool:
    """Whether this person already has a genome loaded — an upload, or a
    previous import. Ordering is offered only to people who don't."""
    r = conn.execute(
        "SELECT 1 FROM upload_jobs WHERE user_id = %s AND job_type IN ('vcf', 'genome') "
        "AND status = 'completed' LIMIT 1",
        (user_id,),
    ).fetchone()
    if r:
        return True
    return bool(conn.execute("SELECT 1 FROM variants WHERE user_id = %s LIMIT 1", (user_id,)).fetchone())


def _save(conn, row_id: int, fields: dict) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k} = %s" for k in fields)
    conn.execute(f"UPDATE genome_connections SET {cols}, updated_at = now() WHERE id = %s",
                 (*fields.values(), row_id))


def _refresh(conn, cfg, row: dict) -> dict:
    """Pull GC's view of this connection and fold it in. Stages only move
    forward (gc.merge_stage); everything else mirrors GC."""
    gid = row.get("genome_connection_id")
    if not gid:
        found = gc.find_connection(cfg, row["client_user_reference"])
        if not found:
            return row
        gid = found["genome_connection_id"]
        fields = gc.connection_fields(found)
    else:
        fields = gc.connection_fields(gc.get_connection(cfg, gid))
    try:
        prog = gc.get_progress(cfg, gid)
        stage = gc.merge_stage(row.get("stage"), prog.get("stage"))
        if stage != row.get("stage"):
            fields["stage"] = stage
            fields["stage_updated_at"] = prog.get("updated_at") or _now().isoformat()
    except gc.GCError as e:
        if e.status not in (403, 404):
            raise
    fields["last_error"] = None
    _save(conn, row["id"], fields)
    conn.commit()
    return _row(conn, row["user_id"], row["environment"])


def _maybe_start_import(row: Optional[dict]) -> None:
    if row and gc.needs_import(row):
        start_import(row["user_id"], row["environment"])


# ─── Status / start ───────────────────────────────────────────────

@router.get("/api/genome/connect")
def connect_status(user: User = Depends(require_auth)):
    ordering_on = order_genome_enabled(user)
    cfg = _cfg_or_none()
    if not cfg or not cfg.available_to(user.email):
        # Ordering isn't offered, but whether they have a genome still is
        # useful: the dashboard's setup wizard asks.
        with get_db_context() as conn:
            return {"available": False, "has_genome": _has_genome(conn, user.user_id), "can_order": False}
    with get_db_context() as conn:
        row = _row(conn, user.user_id, cfg.environment)
        has_genome = _has_genome(conn, user.user_id)
        has_live_connection = bool(
            row and row.get("genome_connection_id") and row.get("status") != "expired"
        )
        if not ordering_on and not has_live_connection:
            return {"available": False, "has_genome": has_genome, "can_order": False}
        waiting = row and row.get("stage") in (None, "awaiting_customer")
        limit = WAITING_STALE_SECONDS if waiting else STALE_SECONDS
        stale = row and row.get("stage") != "ready" and row.get("status") != "expired" and (
            not row.get("updated_at") or (_now() - row["updated_at"]).total_seconds() > limit)
        if stale or (row and row.get("genome_connection_id") is None):
            try:
                row = _refresh(conn, cfg, row)
            except gc.GCError as e:
                logger.warning("genome-computer: refresh failed for user %s: %s", user.user_id, e)
    _maybe_start_import(row)
    return {
        "available": True,
        "environment": cfg.environment,
        "has_genome": has_genome,
        # Offer ordering only when the order-genome feature flag is enabled,
        # and only to someone with no genome and nothing under way.
        "can_order": ordering_on and not has_genome and (not row or row.get("status") == "expired"),
        "connection": gc.view(row),
    }


@router.post("/api/genome/connect")
def connect_start(user: User = Depends(require_auth)):
    """Start the hosted flow. Returns the customer_url for this response
    only: it's a bearer secret, so it's never stored or logged."""
    if not order_genome_enabled(user):
        raise HTTPException(404, "not available")
    cfg = _cfg_or_none()
    if not cfg or not cfg.available_to(user.email):
        raise HTTPException(404, "not available")
    with get_db_context() as conn:
        row = _row(conn, user.user_id, cfg.environment)
        if row and row.get("stage") == "ready":
            raise HTTPException(409, "your genome is already connected")
        if not row and _has_genome(conn, user.user_id):
            raise HTTPException(409, "you already have a genome loaded")
        if not row:
            conn.execute(
                "INSERT INTO genome_connections (user_id, environment, client_user_reference) VALUES (%s, %s, %s)",
                (user.user_id, cfg.environment, gc.new_client_user_reference()),
            )
            conn.commit()
            row = _row(conn, user.user_id, cfg.environment)
        try:
            created = gc.create_connection(cfg, row["client_user_reference"], FRONTEND_URL + RETURN_PATH,
                                           gc.new_idempotency_key())
        except gc.GCError as e:
            if e.code == "active_connection_exists":
                # One active connection per user at GC. Fold it in; the user
                # finishes it from where they started (GC can't hand us that
                # link again).
                try:
                    _refresh(conn, cfg, row)
                except gc.GCError:
                    pass
                raise HTTPException(409, "a Genome Computer connection is already under way — finish it "
                                         "where you started, or wait for it to expire")
            logger.warning("genome-computer: create failed for user %s: %s", user.user_id, e)
            raise HTTPException(502, f"Genome Computer: {e.code}")
        fields = gc.connection_fields(created["genome_connection"])
        fields["stage"] = gc.merge_stage(row.get("stage"), "awaiting_customer")
        fields["stage_updated_at"] = _now().isoformat()
        _save(conn, row["id"], fields)
        conn.commit()
    return {"customer_url": created["customer_url"], "expires_at": created.get("customer_url_expires_at")}


@router.post("/api/genome/connect/permissions")
def connect_permissions(user: User = Depends(require_auth)):
    """The user declined bundle downloads and wants to allow them."""
    cfg = _cfg_or_none()
    if not cfg or not cfg.available_to(user.email):
        raise HTTPException(404, "not available")
    with get_db_context() as conn:
        row = _row(conn, user.user_id, cfg.environment)
        if not row or not row.get("genome_connection_id"):
            raise HTTPException(404, "no connection")
        try:
            r = gc.request_permissions(cfg, row["genome_connection_id"], gc.new_idempotency_key())
        except gc.GCError as e:
            raise HTTPException(502 if e.status >= 500 else 409, f"Genome Computer: {e.code}")
        if r.get("genome_connection"):
            _save(conn, row["id"], gc.connection_fields(r["genome_connection"]))
            conn.commit()
    if not r.get("customer_url"):
        raise HTTPException(502, "Genome Computer returned no link")
    return {"customer_url": r["customer_url"], "expires_at": r.get("customer_url_expires_at")}


@router.post("/api/genome/connect/import")
def connect_import(user: User = Depends(require_auth)):
    """Import the bundle now: a retry, or a newer bundle_version the user
    chose to take (it replaces their genome, as a new upload would)."""
    cfg = _cfg_or_none()
    if not cfg or not cfg.available_to(user.email):
        raise HTTPException(404, "not available")
    with get_db_context() as conn:
        row = _row(conn, user.user_id, cfg.environment)
        if not row or row.get("stage") != "ready":
            raise HTTPException(409, "the genome isn't ready yet")
        if row.get("access_status") != "active" or not gc.permission_granted(row.get("permissions"), "genome_bundle_downloads"):
            raise HTTPException(409, "downloads aren't allowed for this genome")
    started = start_import(user.user_id, cfg.environment, force=True)
    return {"started": started}


# ─── Webhook ──────────────────────────────────────────────────────

@router.post("/api/webhooks/genome-computer")
async def webhook(request: Request):
    """GC lifecycle events. Unauthenticated by design and verified instead:
    HMAC over `${timestamp}.${rawBody}`, five-minute window, deduped by
    event id (deliveries are at-least-once and may arrive out of order).
    The payload only says something changed; GC's API is asked what."""
    cfg = _cfg_or_none()
    if not cfg:
        raise HTTPException(503, "not configured")
    raw = await request.body()
    why = gc.verify_webhook(cfg.webhook_secret, request.headers.get("gc-webhook-timestamp"),
                            request.headers.get("gc-webhook-signature"), raw)
    if why:
        logger.warning("genome-computer webhook rejected: %s", why)
        raise HTTPException(401, "invalid signature")
    try:
        event = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "not json")
    event_id, etype, data = event.get("id"), event.get("type"), event.get("data") or {}
    if not event_id or not etype:
        raise HTTPException(400, "missing id or type")

    # Run blocking DB queries and Genome Computer HTTP refresh off uvicorn's
    # event loop (preserving contextvars via asyncio.to_thread, HUD-536).
    import asyncio

    def _process_webhook() -> dict:
        with db_context.cross_user("webhook.genome_connect"), get_db_context() as conn:
            # Resolve the user only through our own mapping (narrow routing columns).
            owner_row = None
            if data.get("genome_connection_id"):
                r = conn.execute("SELECT id, user_id FROM genome_connections WHERE genome_connection_id = %s AND environment = %s",
                                 (data["genome_connection_id"], cfg.environment)).fetchone()
                owner_row = dict(r) if r else None
            if not owner_row and data.get("client_user_reference"):
                r = conn.execute("SELECT id, user_id FROM genome_connections WHERE client_user_reference = %s AND environment = %s",
                                 (data["client_user_reference"], cfg.environment)).fetchone()
                owner_row = dict(r) if r else None
            # The owner comes from our own row, never from the payload.
            owner_id = owner_row["user_id"] if owner_row else None
            inserted = conn.execute(
                "INSERT INTO genome_connection_events (event_id, user_id, genome_connection_id, type, payload) "
                "VALUES (%s, %s, %s, %s, %s::jsonb) ON CONFLICT (event_id) DO NOTHING RETURNING event_id",
                (event_id, owner_id, data.get("genome_connection_id"), etype, json.dumps(event)),
            ).fetchone()
            conn.commit()
            if not inserted:
                return {"ok": True, "duplicate": True}
            if not owner_row:
                return {"ok": True, "unknown_connection": True}

        # Switch to the resolved owner (hh_app) for connection mutations and completion.
        with db_context.as_user(owner_id), get_db_context() as conn:
            row = _row(conn, owner_id, cfg.environment)
            if not row:
                return {"ok": True, "unknown_connection": True}
            if etype.startswith("genome_connection."):
                # Fold the event's own stage in at once, then ask GC for the rest.
                stage = gc.merge_stage(row.get("stage"), data.get("stage") or ("ready" if etype.endswith(".ready") else None))
                if stage != row.get("stage"):
                    _save(conn, row["id"], {"stage": stage, "stage_updated_at": event.get("created_at") or _now().isoformat()})
                    conn.commit()
                try:
                    row = _refresh(conn, cfg, _row(conn, row["user_id"], row["environment"]))
                except gc.GCError as e:
                    _save(conn, row["id"], {"last_error": f"refresh: {e.code}"})
                    conn.commit()
            conn.execute("UPDATE genome_connection_events SET processed_at = now() WHERE event_id = %s", (event_id,))
            conn.commit()
        _maybe_start_import(row)
        return {"ok": True}

    return await asyncio.to_thread(_process_webhook)


# ─── Retrieval → import ───────────────────────────────────────────

def start_import(user_id, environment: str, force: bool = False) -> bool:
    """Retrieve and import in a background thread; one at a time per user."""
    key = (user_id, environment)
    with _importing_lock:
        if key in _importing:
            return False
        _importing.add(key)

    def run():
        from ..services.background_work import running
        try:
            # The download too, not only the import it hands to: counted on
            # /health, so a ship waits for it (HUD-305).
            with running("dna_import"):
                _import(user_id, environment, force)
        except Exception:
            logger.exception("genome-computer: import failed for user %s", user_id)
        finally:
            with _importing_lock:
                _importing.discard(key)

    db_context.spawn(run, as_user_id=int(user_id), name=f"gc-import-{user_id}")
    return True


def _download(cfg, gid: str, dest: Path) -> tuple[str, str, int]:
    """Stream the bundle to `dest`. The signed URL lives ~15 minutes; if it
    expires mid-download, ask for a new one and start again."""
    for attempt in range(3):
        link = gc.bundle_link(cfg, gid)
        h, size = hashlib.sha256(), 0
        try:
            with httpx.stream("GET", link["download_url"], timeout=httpx.Timeout(60.0, connect=15.0),
                              follow_redirects=True) as resp:
                if resp.status_code in (401, 403) and attempt < 2:
                    continue  # expired link: get a fresh one
                resp.raise_for_status()
                expected = int(resp.headers.get("content-length") or 0)
                if expected > MAX_BUNDLE_BYTES:
                    raise RuntimeError(f"bundle is {expected} bytes, over the {MAX_BUNDLE_BYTES} limit")
                free = shutil.disk_usage(dest.parent).free
                if expected and free - expected < DISK_MARGIN_BYTES:
                    raise RuntimeError(f"not enough disk: bundle {expected} bytes, {free} free")
                with open(dest, "wb") as f:
                    for chunk in resp.iter_bytes(1024 * 1024):
                        size += len(chunk)
                        if size > MAX_BUNDLE_BYTES:
                            raise RuntimeError("bundle exceeded the size limit while downloading")
                        h.update(chunk)
                        f.write(chunk)
            return h.hexdigest(), link.get("bundle_version") or "", size
        except httpx.HTTPError:
            if attempt == 2:
                raise
    raise RuntimeError("could not download the bundle")


def _failed(row: dict) -> dict:
    """Fields recording one more failed attempt; needs_import backs off on
    them (1h, 6h, 24h) so status reads stop re-downloading a bad bundle."""
    return {"import_failures": int(row.get("import_failures") or 0) + 1,
            "import_failed_at": _now().isoformat()}


def _import(user_id, environment: str, force: bool) -> None:
    # Imported here, not at module load: upload.py is large and imports this
    # router's neighbors; the worker is what's needed, at the moment it is.
    from .upload import UPLOAD_DIR, _create_job, _process_genome_background
    cfg = gc.config()
    if cfg.environment != environment:
        return
    with get_db_context() as conn:
        row = _row(conn, user_id, environment)
    if not row or not (force or gc.needs_import(row)):
        return

    dest_dir = Path(UPLOAD_DIR) / "genome_computer"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{uuid.uuid4()}.genome"
    try:
        digest, version, size = _download(cfg, row["genome_connection_id"], dest)
    except Exception as e:
        dest.unlink(missing_ok=True)
        with get_db_context() as conn:
            _save(conn, row["id"], {"last_error": f"download: {str(e)[:300]}", **_failed(row)})
            conn.commit()
        raise
    logger.info("genome-computer: downloaded bundle %s (%d bytes) for user %s", version, size, user_id)

    with get_db_context() as conn:
        job_id = _create_job(conn, user_id, "genome", f"Genome Computer {row.get('client_genome_id') or ''}".strip()
                             + ".genome", str(dest), file_sha256=digest)
        _save(conn, row["id"], {"import_job_id": job_id, "bundle_version": version or None, "last_error": None})
        conn.commit()

    # The same worker an upload runs: import_bundle → QC → PGx, PRS, insights.
    _process_genome_background(job_id, str(dest), user_id, source="genome_computer")

    with get_db_context() as conn:
        status = conn.execute("SELECT status, error_message FROM upload_jobs WHERE id = %s", (job_id,)).fetchone()
        if status and status["status"] == "completed":
            # Clear any error from an earlier attempt — including a second
            # attempt that was turned away while this one ran, which wrote its
            # "already running" message after this one had cleared it.
            _save(conn, row["id"], {"imported_at": _now().isoformat(),
                                    "imported_bundle_version": version or None,
                                    "last_error": None,
                                    "import_failures": 0, "import_failed_at": None})
        else:
            _save(conn, row["id"], {"last_error": f"import: {(status or {}).get('error_message') or 'failed'}"[:300],
                                    **_failed(row)})
        conn.commit()


# ─── Poll (main.py runs this every few hours) ─────────────────────

def poll_all() -> int:
    """Refresh every connection that isn't finished, in case a webhook was
    missed, and start any import that's due. Returns how many it touched."""
    cfg = _cfg_or_none()
    if not cfg:
        return 0
    n = 0
    with db_context.cross_user("sweep.genome_connect"), get_db_context() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, user_id FROM genome_connections WHERE environment = %s "
            "AND COALESCE(status, '') <> 'expired' AND (imported_at IS NULL OR stage IS DISTINCT FROM 'ready')",
            (cfg.environment,),
        ).fetchall()]
    for row in rows:
        with db_context.as_user(row["user_id"]):
            # Whatever goes wrong stays with this person: a checkout, a bad
            # row or a failed import start must not end the poll for the rest.
            try:
                with get_db_context() as conn:
                    # The whole row only here, as its owner.
                    full = conn.execute("SELECT * FROM genome_connections WHERE id = %s AND user_id = %s",
                                        (row["id"], row["user_id"])).fetchone()
                    if not full:
                        continue
                    row = _refresh(conn, cfg, dict(full))
                n += 1
                _maybe_start_import(row)
            except gc.GCError as e:
                logger.warning("genome-computer: poll failed for connection %s: %s", row.get("id"), e)
            except Exception as e:  # noqa: BLE001
                logger.error("genome-computer: poll failed for connection %s: %s", row.get("id"), type(e).__name__)
    return n
