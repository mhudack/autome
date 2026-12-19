"""FastAPI application for the FullDNA Browser."""

import logging
import os
import threading
import time
from pathlib import Path
from dotenv import load_dotenv

# Load environment variables from .env file in project root
env_path = Path(__file__).parent.parent / ".env"
load_dotenv(env_path)

logger = logging.getLogger(__name__)

# Initialize Sentry for error tracking (before other imports). No local
# variables, and every event scrubbed of connection strings, hosts and
# passwords on the way out: a frame's locals and a psycopg2 error are where
# DATABASE_URL leaks (HUD-108, backend/services/secret_scrub.py).
# Before Sentry, the same scrubbing on stdout/stderr (HUD-111): a filter on
# every logging handler uvicorn has set up, and the excepthooks (first, so
# Sentry's excepthook wraps this one rather than replacing it).
import sentry_sdk
from .services.secret_scrub import install_log_scrubbing, sentry_options
install_log_scrubbing()
if os.getenv("SENTRY_DSN"):
    sentry_sdk.init(**sentry_options(os.getenv("SENTRY_DSN"),
                                     os.getenv("ENVIRONMENT", "production")))

from fastapi import FastAPI, HTTPException, Request
from fastapi.routing import APIRoute
from starlette.routing import Match
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from .routers import variants_router, stats_router, search_router
from .routers.blood_tests import router as blood_tests_router
from .routers.oura import router as oura_router
from .routers.peloton import router as peloton_router
from .routers.renpho import router as renpho_router
from .routers.withings import router as withings_router
from .routers.workouts import router as workouts_router
from .routers.auth import router as auth_router
from .routers.well_known import router as well_known_router
from .routers.mcp import router as mcp_router
from .routers.claude_account import router as claude_account_router
from .routers.upload import router as upload_router
from .routers.habits import router as habits_router
from .routers.clingen import router as clingen_router
from .routers.supplements import router as supplements_router
from .routers.health_history import router as health_history_router
from .routers.diary import router as diary_router
from .routers.imaging import router as imaging_router
from .routers.mood import router as mood_router
from .routers.food import router as food_router
from .routers.food_healthkit import router as food_healthkit_router
from .routers.food_import import router as food_import_router
from .routers.genome import router as genome_router
from .routers.genome_brief import router as genome_brief_router
from .routers.insights import router as insights_router
from .routers.life_insights import router as life_insights_router
from .routers.correlations import router as correlations_router
from .routers.actions import router as actions_router
from .routers.medical_documents import router as medical_documents_router
from .routers.phenoage import router as phenoage_router
from .routers.biomarkers import router as biomarkers_router
from .routers.progress_photos import router as progress_photos_router
from .routers.body_comp_scans import router as body_comp_scans_router
from .routers.addresses import router as addresses_router
from .routers.books import router as books_router
from .routers.wallets import router as wallets_router
from .routers.cron_jobs import router as cron_jobs_router
from .routers.bookmarks import router as bookmarks_router
from .routers.wiki import router as wiki_router
from .routers.genome_connect import router as genome_connect_router
from .routers.config import router as config_router
from .routers.weather import router as weather_router
from .routers.daily_locations import router as daily_locations_router
from .routers.location import router as location_router
from .routers.preferences import router as preferences_router
from .routers.apple_health import router as apple_health_router
from .routers.features import router as features_router, require_feature as _require_feature
from .services.analytics import MIKE_ONLY as _MIKE_ONLY
from fastapi import Depends as _FeatureDepends
from .routers.tides import router as tides_router
from .routers.art import router as art_router
from .routers.assistant import router as assistant_router
from .routers.agy_login import router as agy_login_router
from .routers.push import router as push_router

# Don't expose the interactive API docs / OpenAPI schema in production — they
# map the entire (auth-gated) endpoint surface to anonymous visitors, which is
# needless attack-surface disclosure (#49). Re-enable in non-prod, or in prod
# with ENABLE_DOCS=1 for debugging.
_docs_enabled = os.getenv("ENVIRONMENT", "production") != "production" or os.getenv("ENABLE_DOCS") == "1"

app = FastAPI(
    title="Autome API",
    description="API for browsing DNA variants with SNPedia annotations",
    version="1.0.0",
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)

# ─── Daily weather sync ──────────────────────────────────────────
# Open-Meteo has no API key, so we just keep a tiny background coroutine
# that wakes once a day at 04:00 London time and refreshes the previous
# few days for every user that has any weather data already (i.e. has
# been backfilled). The first-boot backfill is triggered separately via
# /api/weather/backfill.

# HUD-438: with HH_DB_ROLE set to anything but the default, open the pool now
# so a role check that fails stops this boot, instead of the first request
# failing on a process that looked healthy. Unset, nothing changes.
@app.on_event("startup")
async def refuse_unsafe_db_role_at_boot():
    import asyncio
    from .database import _get_pool, db_role_setting, refuse_on_catalog_problems
    if db_role_setting() != "owner":
        await asyncio.to_thread(_get_pool)
    if db_role_setting() == "app":
        import dna_server   # on sys.path via routers.mcp
        await asyncio.to_thread(refuse_on_catalog_problems, dna_server.reader_lists())


def _weather_and_location_pass() -> None:
    """One daily pass: who to refresh, read under its reason, then the work as
    each person. Each person is one connection, so a failure stays theirs."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from .database import get_db_context
    from .services import db_context
    from .services.weather_sync import sync_recent
    LONDON = ZoneInfo("Europe/London")
    try:
        with db_context.cross_user("sweep.weather"), get_db_context() as conn:
            users = [r["user_id"] for r in conn.execute(
                "SELECT DISTINCT user_id FROM weather_daily WHERE user_id IS NOT NULL").fetchall()]
        for u in users:
            try:
                with db_context.as_user(u):
                    n = sync_recent(u)
                logger.info("weather: refreshed %d days for %s", n, u)
            except Exception:
                logger.exception("weather: sync_recent failed for %s", u)
        # Location enrichment rides the same wake-up. Geocoding and weather
        # are third-party network calls, so they belong here and not in the
        # phone's upload request (see routers/location.py). Ingest builds the
        # rollup's cheap parts synchronously; this fills in the rest.
        try:
            from .services.location import rollup_day
            with db_context.cross_user("sweep.location"), get_db_context() as conn:
                loc_users = [r["user_id"] for r in conn.execute(
                    "SELECT DISTINCT user_id FROM location_fixes WHERE user_id IS NOT NULL").fetchall()]
            # A week back: enough to pick up a day whose geocode or weather
            # lookup failed, without re-walking history.
            today = datetime.now(LONDON).date()
            for u in loc_users:
                with db_context.as_user(u):
                    try:
                        with get_db_context() as conn:
                            for back in range(7, -1, -1):
                                day = (today - timedelta(days=back)).isoformat()
                                try:
                                    rollup_day(conn, u, day, geocode=True, weather=True)
                                except Exception:
                                    logger.exception("location: enrichment failed for %s %s", u, day)
                    except Exception:   # a failed checkout stays this person's
                        logger.exception("location: enrichment could not start for %s", u)
        except Exception:
            logger.exception("location: enrichment pass crashed")
    except Exception:
        logger.exception("weather: daily loop crashed; will retry tomorrow")


@app.on_event("startup")
async def schedule_weather_sync():
    import asyncio
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    # Not a day boundary: this is when a background loop wakes up, for every
    # user at once, so there is no single person's zone to resolve it against.
    # 04:00 London is just a quiet hour.
    LONDON = ZoneInfo("Europe/London")

    async def loop():
        while True:
            now = datetime.now(LONDON)
            next_run = now.replace(hour=4, minute=0, second=0, microsecond=0)
            if next_run <= now:
                next_run = next_run + timedelta(days=1)
            await asyncio.sleep((next_run - now).total_seconds())
            await asyncio.to_thread(_weather_and_location_pass)

    asyncio.create_task(loop())


async def _oura_sync_pass() -> None:
    import asyncio
    from .database import get_db_context
    from .routers.oura import _run_sync, _tracker
    from .services import db_context
    try:
        with db_context.cross_user("sweep.oura"), get_db_context() as conn:
            users = [r["user_id"] for r in conn.execute(
                "SELECT DISTINCT user_id FROM oauth_tokens WHERE service = 'oura' AND user_id IS NOT NULL").fetchall()]
        for u in users:
            # Claimed atomically, so it can't start alongside a connect's
            # first sync or a dashboard sync.
            if not _tracker.claim(u, progress="Syncing"):
                continue
            try:
                # Incremental per collection, and it resumes any history a
                # first sync didn't finish.
                with db_context.as_user(u):
                    await asyncio.to_thread(_run_sync, u, None, False)
                logger.info("oura: periodic sync done for %s", u)
            except Exception:
                logger.exception("oura: periodic sync failed for %s", u)
    except Exception:
        logger.exception("oura: periodic sync loop crashed")


@app.on_event("startup")
async def schedule_oura_sync():
    """Keep Oura data fresh server-side — so today's active calories (which
    drive the activity-adjusted food goal) update through the day without
    waiting for someone to open the dashboard. Syncs the last 2 days for
    every connected user every 30 minutes."""
    import asyncio

    INTERVAL = 30 * 60  # 30 minutes

    async def loop():
        await asyncio.sleep(120)  # let boot settle first
        while True:
            await _oura_sync_pass()
            await asyncio.sleep(INTERVAL)

    asyncio.create_task(loop())


async def _peloton_sync_pass() -> None:
    import asyncio
    from .database import get_db_context
    from .routers.peloton import _run_sync, _tracker
    from .services import db_context
    if os.getenv("PELOTON_SYNC_ENABLED", "1") == "0":
        return
    try:
        with db_context.cross_user("sweep.peloton"), get_db_context() as conn:
            users = [r["user_id"] for r in conn.execute(
                "SELECT DISTINCT user_id FROM oauth_tokens WHERE service = 'peloton' AND user_id IS NOT NULL"
            ).fetchall()]
        for u in users:
            if not _tracker.claim(u, progress="Syncing"):
                continue
            try:
                with db_context.as_user(u):
                    await asyncio.to_thread(_run_sync, u, False)
                logger.info("peloton: periodic sync done for %s", u)
            except Exception:
                logger.exception("peloton: periodic sync failed for %s", u)
    except Exception:
        logger.exception("peloton: periodic sync loop crashed")


@app.on_event("startup")
async def schedule_peloton_sync():
    """Keep Peloton workouts fresh server-side (HUD-572).
    Incrementally syncs every connected Peloton account once an hour."""
    import asyncio

    INTERVAL = 60 * 60  # 60 minutes (hourly)

    async def loop():
        await asyncio.sleep(180)  # let boot settle first
        while True:
            await _peloton_sync_pass()
            await asyncio.sleep(INTERVAL)

    asyncio.create_task(loop())


# ─── Nutrition imports (HUD-27, S3): the held-upload lifetime is enforced
# every few minutes, not only when somebody uploads or polls.
@app.on_event("startup")
async def schedule_nutrition_import_sweep():
    import asyncio
    from .routers.food_import import SWEEP_INTERVAL_SECONDS, sweep_abandoned

    async def loop():
        while True:
            await asyncio.sleep(SWEEP_INTERVAL_SECONDS)
            try:
                await asyncio.to_thread(sweep_abandoned)
            except Exception:
                logger.exception("nutrition import sweep failed")

    asyncio.create_task(loop())


# ─── Oura webhooks (HUD-58): keep the app's subscriptions present and renewed.
# Shortly after boot, then daily. Idempotent; a no-op without Oura credentials
# or a public https base (local runs, tests).
@app.on_event("startup")
async def schedule_oura_webhooks():
    import asyncio
    from .services import oura_webhooks

    async def loop():
        await asyncio.sleep(180)  # Oura verifies against us, so be serving first
        while True:
            try:
                await asyncio.to_thread(oura_webhooks.ensure)
            except oura_webhooks.NotConfigured as e:
                logger.info("oura webhooks: skipped (%s)", e)
            except Exception:
                logger.exception("oura webhooks: ensure failed; retrying tomorrow")
            await asyncio.sleep(24 * 3600)

    asyncio.create_task(loop())


# ─── Genome Computer: follow ordered genomes (docs/plans/genome-computer-ordering.md)
# Webhooks are the main signal; this catches any that were missed and starts
# imports that are due. Every 6 hours, and a no-op when GC isn't configured.
@app.on_event("startup")
async def schedule_genome_computer_poll():
    import asyncio
    from .routers.genome_connect import poll_all

    async def loop():
        await asyncio.sleep(300)  # let startup settle
        while True:
            try:
                n = await asyncio.to_thread(poll_all)
                if n:
                    logger.info("genome-computer: polled %d connections", n)
            except Exception:
                logger.exception("genome-computer: poll failed")
            await asyncio.sleep(6 * 3600)

    asyncio.create_task(loop())


# PRS panel alleles (HUD-71): 4M rows from the pinned vendored file, loaded
# once per new file, off the boot path — inline in m180 it could outlast the
# health check's grace period. Until it's done, chip strand calls use
# ClinVar and PharmCAT only (the provider checks panel_alleles.available).
@app.on_event("startup")
async def load_panel_alleles():
    import asyncio

    def run():
        from .services import panel_alleles
        panel_alleles.ensure_loaded_at_startup(log=logger.info)

    async def later():
        await asyncio.sleep(30)   # let startup settle
        try:
            await asyncio.to_thread(run)
        except Exception:
            logger.exception("prs_panel_alleles: load failed; strand calls use ClinVar and PharmCAT only")

    asyncio.create_task(later())


# SQL tool reader policies (HUD-91): brought up to date once per process, off
# the query path, after the schema and migrations have run. Only tables whose
# policy differs are altered; when all are right this takes no table lock.
@app.on_event("startup")
async def prepare_sql_readers():
    import asyncio

    def run():
        from .database import _get_pool
        _get_pool()  # schema + migrations first, so new tables get their policy
        import dna_server   # on sys.path via routers.mcp
        dna_server.prepare_sql_readers()

    async def later():
        try:
            await asyncio.to_thread(run)
        except Exception:
            logger.exception("sql_reader: startup upkeep crashed")

    asyncio.create_task(later())


# Export and deletion (HUD-34). A deploy kills the background jobs: finish
# any deletion it interrupted, and clear exports it left half-written or
# that expired while nobody asked. Then hourly: expired exports go, failed
# deletions are retried (each failure alerts the operators by user id), and
# deletion records past their 3 years are pruned.
def _account_jobs_once(startup: bool) -> None:
    from .database import get_db_context
    from .services import account_data, db_context
    with db_context.cross_user("sweep.account"), get_db_context() as conn:
        account_data.sweep_exports(conn, startup=startup)
        account_data.prune_deletion_records(conn)
        account_data.prune_deletion_notices(conn)
        # HUD-140: a procedure date that has passed is deleted, not kept.
        from .services.glp1.store import purge_past_procedures
        purge_past_procedures(conn)
    # Every open deletion at startup; failed ones every hour after.
    account_data.resume_open_deletions(get_db_context, startup=startup)
    # HUD-438: expired sign-in state and credentials, no longer reachable from
    # the request paths' keyed purges once the app isn't the owner. Last, and
    # never out of here: housekeeping can't cost a deletion its retry.
    try:
        from .services import credential_purge
        credential_purge.sweep()
    except Exception:  # noqa: BLE001
        logger.exception("credential purge: the sweep did not complete")


@app.on_event("startup")
async def schedule_account_jobs():
    import asyncio

    once = _account_jobs_once

    async def loop():
        await asyncio.sleep(30)
        startup = True
        while True:
            try:
                await asyncio.to_thread(once, startup)
                startup = False
            except Exception:
                logger.exception("account: export sweep / deletion resume failed")
            await asyncio.sleep(3600)

    asyncio.create_task(loop())


# Rule versions: when the tier rules or the PRS config in this build differ
# from what the stored rows were produced under, re-run the stage for every
# genome and regenerate the affected insights (after startup settles).
@app.on_event("startup")
async def reconcile_pipeline_versions():
    from .services.pipeline_versions import reconcile_all_in_background
    reconcile_all_in_background()


# DNA and life insights runs a restart killed (HUD-305, HUD-350): once each has been quiet past
# RUN_STALE_SECONDS, mark it failed, so the page says so instead of showing
# its last progress indefinitely. Once per process, not a schedule.
def _heal_runs_pass(heal_dna, heal_life) -> None:
    from .database import get_db_context
    from .services import db_context
    for name, heal in (("dna_insights", heal_dna), ("life_insights", heal_life)):
        try:
            with db_context.cross_user("sweep.heal_runs"), get_db_context() as conn:
                n = heal(conn)
        except Exception:
            logger.exception("%s: healing dead runs failed", name)
            continue
        if n:
            logger.warning("%s: %d run(s) stopped by a restart marked failed", name, n)


@app.on_event("startup")
async def heal_dead_insights_runs():
    import asyncio
    from .services.dna_insights import RUN_STALE_SECONDS, heal_stale_runs
    from .services.life_insights import heal_stale_runs as heal_life_runs

    async def later():
        await asyncio.sleep(RUN_STALE_SECONDS + 60)
        try:
            await asyncio.to_thread(_heal_runs_pass, heal_stale_runs, heal_life_runs)
        except Exception:
            logger.exception("dna_insights: healing dead runs failed")

    asyncio.create_task(later())


# Cron jobs the repo needs (HUD-238): add any missing from /data/cron/jobs.json
# and remove retired ones; the root watcher turns the change into the crontab.
@app.on_event("startup")
async def ensure_cron_jobs():
    try:
        from .services.cron_registry import ensure_jobs
        ensure_jobs()
    except Exception as e:  # noqa: BLE001 — never block startup on this
        logger.error("cron registry failed: %s", type(e).__name__)


# Log configuration on startup for debugging
@app.on_event("startup")
async def log_config():
    from .auth.config import auth_config
    logging.basicConfig(level=logging.DEBUG if os.getenv("DEBUG") else logging.INFO)
    # httpx logs every request URL at INFO, query string and all — which
    # wrote Genome Computer's signed bundle-download links (bearer tokens)
    # into the logs. Its warnings and errors still come through.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # And invite codes out of the access log (HUD-56).
    from .middleware import log_redaction
    log_redaction.install()
    # And on any handler added since import (basicConfig above, if the root
    # had none), connection details (HUD-111).
    install_log_scrubbing()
    logger.info("=== FullDNA Configuration ===")
    logger.info("FRONTEND_URL=%s", auth_config.frontend_url)
    logger.info("GOOGLE_REDIRECT_URI=%s", auth_config.google_redirect_uri)
    logger.info("COOKIE_SECURE=%s", auth_config.cookie_secure)
    logger.info("COOKIE_DOMAIN=%s", auth_config.cookie_domain)
    logger.info("COOKIE_SAMESITE=%s", auth_config.cookie_samesite)
    logger.info("CORS_ORIGINS=%s", os.getenv("CORS_ORIGINS", "(default dev origins)"))
    logger.info("GOOGLE_CLIENT_ID=%s", "set" if auth_config.google_client_id else "NOT SET")
    logger.info("JWT_SECRET_KEY=%s", "set" if auth_config.jwt_secret_key else "NOT SET")
    # Who may sign in — printed because a dropped ALLOWED_USERS used to open
    # the service to every Google account without failing or logging anything.
    access = auth_config.describe_access()
    if auth_config.allowed_users:
        logger.info("ACCESS: %s", access)
    else:
        logger.warning("ACCESS: %s", access)
    if auth_config.operators:
        logger.info("OPERATORS: %d account(s) may drive the server session",
                    len(auth_config.operators))
    else:
        logger.warning("OPERATORS: unset — the assistant and insight "
                       "regeneration routes are closed to everyone")
    logger.info("=============================")

# CORS configuration - allow configured origins or defaults for development
cors_origins = os.getenv("CORS_ORIGINS", "").split(",") if os.getenv("CORS_ORIGINS") else [
    "http://localhost:5173",  # Vite dev server
    "http://localhost:3000",  # Alternative port
    "http://127.0.0.1:5173",
    "http://127.0.0.1:3000",
]
# Filter out empty strings
cors_origins = [o.strip() for o in cors_origins if o.strip()]

# The Capacitor iOS app runs from these WKWebView origins and reaches the
# API cross-origin with a bearer token — always allow them regardless of
# the configured CORS_ORIGINS.
for _native_origin in ("capacitor://localhost", "https://localhost"):
    if _native_origin not in cors_origins:
        cors_origins.append(_native_origin)

# Ahead of CORS so a refused caller is refused before anything else runs.
from .middleware.rate_limit import RateLimitMiddleware  # noqa: E402
app.add_middleware(RateLimitMiddleware)
# Apple Health JSON uploads (HUD-25): Caddy's body cap covers only blood tests.
from .middleware.body_limit import BodyLimitMiddleware  # noqa: E402
app.add_middleware(BodyLimitMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Outermost, so the zone is set before anything else can want it. Reads
# X-Time-Zone into a ContextVar; see backend/utils/request_tz.py for why it is
# raw ASGI rather than a dependency. `allow_headers=["*"]` above is what lets
# the native build send it cross-origin.
from .utils.request_tz import TimeZoneMiddleware  # noqa: E402
app.add_middleware(TimeZoneMiddleware)

# The origin is locked to Cloudflare in the Caddyfile (HUD-57), not here: a
# check in the app would also refuse its own loopback callers on :8001.

# Database connection cleanup middleware (pure ASGI, HUD-524)
from .database import release_thread_connection


class _DbConnectionCleanupMiddleware:
    """Release database connections back to pool after each request."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        try:
            await self.app(scope, receive, send)
        finally:
            release_thread_connection()


app.add_middleware(_DbConnectionCleanupMiddleware)


class _PrivateByDefaultMiddleware:
    """Authenticated responses are never stored by a shared cache.

    Nothing set Cache-Control on the API or on /wiki-images/<hash>.png, and
    Cloudflare caches image extensions by default without keying on the
    cookie — so after the owner loaded an image once, anyone with the URL got
    it from the edge, past the per-owner grant check (tenancy audit, Oct
    2026). A route that sets its own header keeps it."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if not (path.startswith("/api/") or path.startswith("/wiki-images/")):
            return await self.app(scope, receive, send)

        async def send_with_private(message):
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers") or ())
                if not any(k.lower() == b"cache-control" for k, _ in headers):
                    headers.append((b"cache-control", b"private, no-store"))
                    message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_private)


app.add_middleware(_PrivateByDefaultMiddleware)


# Rolling session refresh: when a request arrives with a valid session cookie
# that is more than halfway through its lifetime, re-issue it for a fresh
# 28-day window so active users stay logged in indefinitely.
from datetime import datetime, timezone
from http.cookies import SimpleCookie as _SimpleCookie
from .auth.config import auth_config as _auth_config
from .auth.token_manager import token_manager as _token_manager
from .routers.demo import PREFIX as _DEMO_PREFIX


def _response_sets_session_cookie(response) -> bool:
    name_prefix = (_auth_config.cookie_name + "=").encode()
    for key, value in response.raw_headers:
        if key.lower() == b"set-cookie" and value.startswith(name_prefix):
            return True
    return False


def _headers_set_session_cookie(headers) -> bool:
    name_prefix = (_auth_config.cookie_name + "=").encode()
    for key, value in headers:
        if key.lower() == b"set-cookie" and value.startswith(name_prefix):
            return True
    return False


def _cookie_from_scope(scope, cookie_name: str) -> str | None:
    """Extract a single named cookie from raw ASGI request headers."""
    for key, value in scope.get("headers") or ():
        if key.lower() != b"cookie":
            continue
        raw = value.decode("latin-1")
        for chunk in raw.split(";"):
            part = chunk.strip()
            if not part or "=" not in part:
                continue
            k, v = part.split("=", 1)
            if k.strip() == cookie_name:
                v = v.strip()
                if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
                    v = v[1:-1]
                return v
    return None


def _format_session_cookie_header(token_value: str) -> bytes:
    """Build a Set-Cookie header matching Starlette's `response.set_cookie`."""
    c = _SimpleCookie()
    name = _auth_config.cookie_name
    c[name] = token_value
    morsel = c[name]
    morsel["path"] = "/"
    morsel["max-age"] = str(_auth_config.session_expire_days * 24 * 60 * 60)
    if _auth_config.cookie_domain:
        morsel["domain"] = _auth_config.cookie_domain
    if _auth_config.cookie_secure:
        morsel["secure"] = True
    if _auth_config.cookie_httponly:
        morsel["httponly"] = True
    if _auth_config.cookie_samesite:
        morsel["samesite"] = _auth_config.cookie_samesite
    return c.output(header="").strip().encode("latin-1")


async def _renew_session_token_if_due(session_token: str) -> str | None:
    """Validate and renew a session cookie that is past halfway through its
    lifetime, enforcing allowlist, revocation, and `issued_before_account`."""
    payload = _token_manager.decode_token(session_token)
    if not payload or payload.token_type != "session":
        return None

    # Check the halfway threshold BEFORE hitting the allowlist/revocation
    # threadpool — ~99% of requests carry a cookie in its first half and need
    # no DB/threadpool work here (actual auth is enforced by require_auth, HUD-524).
    halfway = payload.iat + (payload.exp - payload.iat) / 2
    if datetime.now(timezone.utc) < halfway:
        return None

    # Someone taken off the allowlist is not kept signed in forever, and a
    # signed-out session is not brought back.
    if not _auth_config.is_email_allowed(payload.email or ""):
        return None
    from starlette.concurrency import run_in_threadpool
    try:
        if await run_in_threadpool(_token_manager.session_is_revoked, payload.jti):
            return None
    except Exception:  # noqa: BLE001 — can't tell if it was signed out: don't renew it
        return None

    # A refresh resets `iat`, so it must not launder a cookie that was issued
    # to an earlier, deleted account at this address (HUD-34).
    from .auth.dependencies import resolve_person, issued_before_account
    person = await run_in_threadpool(resolve_person, payload.email or "")
    if person.user_id is None or getattr(person, "kind", "person") != "person" or issued_before_account(payload.iat, person):
        return None
    # Under OPEN_SIGNUPS, revoking the canonical address also stops cookie
    # renewal for a linked identity's session.
    if _auth_config.open_signups and not (
        _auth_config.is_operator(payload.email or "") or _auth_config.is_operator(person.email or "")
    ):
        if not _auth_config.is_email_allowed(person.email or ""):
            return None

    return _token_manager.create_session_token(
        email=payload.email,
        name=payload.name,
        picture=payload.picture,
    )


async def rolling_session_refresh(request: Request, call_next):
    """Helper preserved for direct unit-test invocation; runtime enforcement is
    in `_RollingSessionRefreshMiddleware` below (pure ASGI, HUD-536).
    Delegates to `_renew_session_token_if_due` (checks `issued_before_account`)."""
    response = await call_next(request)
    path = request.url.path
    if path.startswith(_DEMO_PREFIX) or path.startswith("/assets/"):
        return response
    session_token = request.cookies.get(_auth_config.cookie_name)
    if not session_token or _response_sets_session_cookie(response):
        return response
    # Enforces `issued_before_account`, revocation, and allowlist before renewal.
    new_token = await _renew_session_token_if_due(session_token)
    if new_token:
        response.set_cookie(
            key=_auth_config.cookie_name,
            value=new_token,
            httponly=_auth_config.cookie_httponly,
            secure=_auth_config.cookie_secure,
            samesite=_auth_config.cookie_samesite,
            domain=_auth_config.cookie_domain,
            max_age=_auth_config.session_expire_days * 24 * 60 * 60,
        )
    return response


class _RollingSessionRefreshMiddleware:
    """Pure ASGI rolling session refresh (HUD-536).

    Replaces the last `@app.middleware("http")` (`BaseHTTPMiddleware`) so 100%
    of HTTP requests avoid Starlette's task-group + stream-copy overhead.
    Fast-paths `/api/demo/*`, `/assets/*`, anonymous requests, and fresh
    cookies (<halfway) without even wrapping `send`.
    """

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if path.startswith(_DEMO_PREFIX) or path.startswith("/assets/"):
            return await self.app(scope, receive, send)

        session_token = _cookie_from_scope(scope, _auth_config.cookie_name)
        if not session_token:
            return await self.app(scope, receive, send)

        payload = _token_manager.decode_token(session_token)
        if not payload or payload.token_type != "session":
            return await self.app(scope, receive, send)

        halfway = payload.iat + (payload.exp - payload.iat) / 2
        if datetime.now(timezone.utc) < halfway:
            return await self.app(scope, receive, send)

        async def send_with_refresh(message):
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers") or ())
                if not _headers_set_session_cookie(headers):
                    new_token = await _renew_session_token_if_due(session_token)
                    if new_token:
                        headers.append((b"set-cookie", _format_session_cookie_header(new_token)))
                        message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_refresh)


app.add_middleware(_RollingSessionRefreshMiddleware)


async def demo_sets_no_cookies(request: Request, call_next):
    """Helper preserved for direct unit-test invocation; runtime enforcement is
    in `_DemoSetsNoCookiesMiddleware` below (HUD-30, D-03)."""
    response = await call_next(request)
    if request.url.path.startswith(_DEMO_PREFIX):
        while "set-cookie" in response.headers:
            del response.headers["set-cookie"]
    return response


class _DemoSetsNoCookiesMiddleware:
    """Outermost of the cookie-touching middleware, so it sees the response
    last: nothing under /api/demo/ leaves with a Set-Cookie, whoever added
    it (HUD-30, D-03). Pure ASGI (HUD-524)."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or not scope.get("path", "").startswith(_DEMO_PREFIX):
            return await self.app(scope, receive, send)

        async def send_without_cookies(message):
            if message.get("type") == "http.response.start":
                headers = [
                    (k, v) for k, v in (message.get("headers") or ())
                    if k.lower() != b"set-cookie"
                ]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_without_cookies)


app.add_middleware(_DemoSetsNoCookiesMiddleware)


# Self-hosting (HUD-448). Refuse to start on a configuration the mode won't
# run on, before any route exists; outermost, so the hidden surfaces answer
# 404 before anything else runs.
from .services import single_user as _single_user  # noqa: E402
_single_user.check_startup()
from fastapi.responses import JSONResponse as _JSONResponse  # noqa: E402


_NOT_FOUND_BODY = b'{"detail":"Not Found"}'


class _SingleUserHideMiddleware:
    """Pure ASGI gate hiding hosted-only routes in single-user mode (HUD-448, HUD-524)."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if (
            scope.get("type") == "http"
            and _single_user.enabled()
            and _single_user.is_hidden(scope.get("path", ""))
        ):
            await send({
                "type": "http.response.start",
                "status": 404,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(_NOT_FOUND_BODY)).encode("ascii")),
                ],
            })
            await send({"type": "http.response.body", "body": _NOT_FOUND_BODY})
            return
        await self.app(scope, receive, send)


app.add_middleware(_SingleUserHideMiddleware)


@app.on_event("startup")
async def single_user_account():
    from starlette.concurrency import run_in_threadpool
    await run_in_threadpool(_single_user.ensure_account)


# Include routers
app.include_router(auth_router)
app.include_router(well_known_router)
app.include_router(mcp_router)
app.include_router(claude_account_router)


# Any AI feature reached by someone who hasn't connected their own Claude.
# Routes catch it where they can say something more specific; this is the
# net under the ones that don't, so it reads as a setup step rather than a 500.
from .services.claude_channel import ClaudeNotConnected as _ClaudeNotConnected  # noqa: E402


@app.exception_handler(_ClaudeNotConnected)
async def _claude_not_connected(request: Request, exc: _ClaudeNotConnected):
    return _JSONResponse(status_code=409, content={"detail": str(exc), "code": "claude_not_connected"})


# A second request while the person's Claude is still on the first: refused at
# once by the broker rather than queued (HUD-28). Same net as above.
from .services.claude_channel import ClaudeBusy as _ClaudeBusy  # noqa: E402


@app.exception_handler(_ClaudeBusy)
async def _claude_busy(request: Request, exc: _ClaudeBusy):
    return _JSONResponse(status_code=429, content={"detail": str(exc), "code": "claude_busy"},
                         headers={"Retry-After": "30"})


# A route's own refusal with a stable code beside the text (HUD-28: the blood
# test upload). Registered for the subclass, so a plain HTTPException keeps
# FastAPI's default {"detail": ...} body.
from .errors import CodedHTTPException as _CodedHTTPException, coded_error_response  # noqa: E402

app.add_exception_handler(_CodedHTTPException, coded_error_response)
app.include_router(variants_router, prefix="/api/variants", tags=["variants"])
app.include_router(stats_router, prefix="/api/stats", tags=["statistics"])
app.include_router(search_router, prefix="/api/search", tags=["search"])
app.include_router(blood_tests_router)
app.include_router(oura_router)
app.include_router(withings_router)
app.include_router(renpho_router)
app.include_router(peloton_router)
app.include_router(workouts_router)
app.include_router(apple_health_router)
app.include_router(upload_router)
app.include_router(habits_router)
app.include_router(clingen_router, prefix="/api", tags=["clingen"])
app.include_router(supplements_router)
app.include_router(health_history_router)
app.include_router(diary_router)
app.include_router(imaging_router)
app.include_router(mood_router)
app.include_router(food_router)
# Before food_import_router: its GET /import/{job_id} would capture /import/healthkit-nutrition.
app.include_router(food_healthkit_router)
app.include_router(food_import_router)
app.include_router(genome_router)
app.include_router(insights_router)
app.include_router(life_insights_router)
app.include_router(correlations_router)
app.include_router(actions_router)
app.include_router(medical_documents_router)
app.include_router(phenoage_router)
app.include_router(biomarkers_router)
# Books and Wallets sit behind the "Operator-Personal-Modules"
# PostHog flag (Jobs and Tides too, in their routers). Jobs' routes are
# operator-only as well.
_mike_only = [_FeatureDepends(_require_feature(_MIKE_ONLY))]
app.include_router(progress_photos_router)
app.include_router(body_comp_scans_router)
app.include_router(addresses_router)
app.include_router(books_router, dependencies=_mike_only)
app.include_router(wallets_router, dependencies=_mike_only)
app.include_router(cron_jobs_router)
app.include_router(bookmarks_router)
app.include_router(wiki_router)
app.include_router(genome_connect_router)
app.include_router(config_router)
app.include_router(weather_router)
app.include_router(daily_locations_router)
app.include_router(location_router)
app.include_router(preferences_router)
app.include_router(features_router)
app.include_router(tides_router)
app.include_router(art_router)
app.include_router(assistant_router)
app.include_router(agy_login_router)
# The users router is gone. `GET /api/users` answered any signed-in caller
# with the email, name and photo of a hardcoded pair, to fill the Tasks
# share and assignee pickers. Tasks has no routes and no page, nothing in
# the frontend called it, and it was the only route of 228 that returned
# another account's data when run as one (tenancy audit IV, finding 2).
app.include_router(push_router)
from .routers.waitlist import router as waitlist_router  # noqa: E402
app.include_router(waitlist_router)
# First run, suggested questions, activation (HUD-20/21/22).
from .routers.onboarding import router as onboarding_router  # noqa: E402
app.include_router(onboarding_router)
from .routers.invites import router as invites_router  # noqa: E402
app.include_router(invites_router)
from .routers.share import router as share_router  # noqa: E402
app.include_router(share_router)
# Transactional email (HUD-55): operator preview + the cron doors.
from .routers.email_admin import router as email_router  # noqa: E402
app.include_router(email_router)
# Cost per user (HUD-38): the operator dashboard and the storage snapshot.
from .routers.costs import router as costs_router  # noqa: E402
app.include_router(costs_router)
# Export everything, delete everything (HUD-34).
from .routers.account import router as account_router  # noqa: E402
app.include_router(account_router)
# Support and feedback, and the operators' inbox (HUD-68).
from .routers.support import router as support_router, operator_router as support_operator_router  # noqa: E402
app.include_router(support_router)
app.include_router(support_operator_router)
# Terms and privacy: versions and recorded acceptance (HUD-62).
# The one-page summary to take to the doctor (HUD-40).
from .routers.summary import router as summary_router  # noqa: E402
app.include_router(summary_router)
# GLP-1 tracking (HUD-140): per person, 404 everywhere while it is off.
from .routers.glp1 import router as glp1_router  # noqa: E402
app.include_router(glp1_router)
from .routers.gratitude import router as gratitude_router  # noqa: E402
app.include_router(gratitude_router)
from .routers.recommendations import router as recommendations_router  # noqa: E402
app.include_router(recommendations_router)
# Scheduled reminders' cron doors (HUD-320): the daily gratitude prompt.
from .routers.reminders import router as reminders_router  # noqa: E402
app.include_router(reminders_router)
# The public demo (HUD-30): static fixtures, GET only, no session, no DB.
from .routers.demo import router as demo_router  # noqa: E402
app.include_router(demo_router)
from .routers.digest import router as digest_router  # noqa: E402
app.include_router(digest_router)
app.include_router(genome_brief_router)
# Unified Imports v2 API + shared chunked upload transport (HUD-513 / HUD-514).
from .routers.imports import router as imports_router  # noqa: E402
app.include_router(imports_router)


# /health's git answer, cached briefly (HUD-130). Fly checks every 10s and
# server-reload.sh polls once a second, and each uncached answer is three git
# processes. Five seconds is far below anything a person or the reload waits
# on (the reload allows 30s, and uvicorn's restart after a reload starts a
# fresh process with an empty cache anyway). One lock, so concurrent checks
# share a single read instead of each starting its own three.
_SOURCE_TTL = 5.0
_source_lock = threading.Lock()
_source_cache: "tuple[float, dict] | None" = None


def _running_source() -> dict:
    """`_read_running_source()`, at most once per `_SOURCE_TTL` seconds.
    Returns a copy, so a caller can't change what the next one sees."""
    global _source_cache
    cached = _source_cache
    if cached is not None and time.monotonic() - cached[0] < _SOURCE_TTL:
        return dict(cached[1])
    with _source_lock:
        # Another thread may have refreshed it while this one waited.
        cached = _source_cache
        if cached is not None and time.monotonic() - cached[0] < _SOURCE_TTL:
            return dict(cached[1])
        # Timed from before the read: the answer is as old as its first git call.
        started = time.monotonic()
        info = _read_running_source()
        _source_cache = (started, info)
        return dict(info)


def _read_running_source() -> dict:
    """Which source tree is actually serving requests, and is it clean.

    The backend can run from the image (/app) or hot-reload from the volume
    checkout (/data/FullDNA). Drift between what's deployed and what's in git
    is exactly how a PhenoAge fix went missing for a week, so make the answer
    observable rather than something you have to SSH in to discover."""
    root = Path(__file__).resolve().parent.parent
    info = {"path": str(root), "commit": None, "dirty": None, "branch": None,
            "detached": None, "warning": None}
    git_dir = root / ".git"
    if not git_dir.exists():
        return info  # running from the image; the deployed release is the truth
    import subprocess
    # Read-only, and it must stay that way (HUD-126). Plain `git status`
    # refreshes the index's stat cache and takes .git/index.lock to write it
    # back; Fly hits this every 10s and server-reload.sh polls it, so a check
    # held the lock during a reload's checkout and left the tree half moved
    # (Oct 11 2026). --no-optional-locks, and GIT_OPTIONAL_LOCKS=0 for good
    # measure, mean git never writes the index from here.
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    # None means "couldn't tell", never "clean": a git that exits non-zero
    # ("dubious ownership" when the volume's owner and the server's user
    # differ, a corrupt index) prints nothing on stdout, and "" read as
    # `dirty: false` would report an unknown tree as a clean one (HUD-130).
    def _git(*args):
        try:
            done = subprocess.run(
                ["git", "--no-optional-locks", "-C", str(root), *args],
                capture_output=True, text=True, timeout=5, env=env,
            )
        except Exception:
            return None
        if done.returncode != 0:
            return None
        return done.stdout.strip()
    info["commit"] = _git("rev-parse", "--short", "HEAD")
    info["branch"] = _git("rev-parse", "--abbrev-ref", "HEAD")
    status = _git("status", "--porcelain")
    info["dirty"] = bool(status) if status is not None else None
    # Detached HEAD (HUD-130). server-reload.sh falls back to a detached
    # checkout when refs/heads/main.lock is held; until someone runs
    # `git checkout main` (or the next reload, which reattaches it), a commit
    # made here is on no branch. `--abbrev-ref HEAD` says "HEAD" exactly then.
    if info["branch"]:
        info["detached"] = info["branch"] == "HEAD"
        if info["detached"]:
            info["warning"] = ("detached HEAD: the checkout is on no branch, so a "
                               "commit made here is on none either. Run "
                               "`git checkout main` (or scripts/server-reload.sh, "
                               "which reattaches main).")
    return info


@app.get("/health")
def health():
    # Plain def, so it runs in a thread: it shells out to git and probes the
    # channel socket, and as `async def` both blocked every other request.
    """Health check endpoint. `assistant` reports the state of the Claude
    session's credentials — 'expired'/'missing' means every AI feature is
    down with a named cause, not a mystery 504."""
    from .services.claude_channel import channel_status, credentials_status
    from .services.broker_files import broker_files
    from .database import schema_version as _schema_version
    return {
        "status": "healthy",
        "source": _running_source(),
        # Both halves. Credentials being valid says nothing about the
        # channel being up, and it was reporting `ok` through an outage that
        # had every AI feature offline.
        # States only. This is public, and the full dicts carried the
        # operator's Claude credential expiry and the internal channel URL
        # (tenancy audit, Oct 2026); the state is what a monitor needs.
        "assistant": {"state": (credentials_status() or {}).get("state")},
        "channel": {"state": (channel_status() or {}).get("state")},
        # The root brokers run from the image, the app from the checkout;
        # `match: false` means a deploy is owed (HUD-102).
        "brokers": broker_files(Path(__file__).resolve().parent.parent),
        # The highest applied migration, as this process last saw it when
        # its pool opened: no query here. null until then (HUD-241).
        "schema_version": _schema_version(),
        # The APOE position list (HUD-109): `ok: false` means it was refused
        # and the whole chr19:44.4-45.4 Mb window is hidden. No content,
        # only whether it loaded.
        "apoe_list": _apoe_list_state(),
        # Whether a DNA import or insights run is in progress in this
        # process, or a script started with prod-job.sh is alive (HUD-352): a restart kills it, so ship.py waits for false (HUD-305).
        # Only a yes or no, since this is public.
        "background_busy": _background_busy(),
        # Row-level security on the app's own connection (HUD-438). Coarse,
        # since this is public. `rls`, read from the catalog when the pool
        # opened: "bypassed" while the app's role owns tables (or is a
        # superuser or BYPASSRLS), "applies" once it doesn't, null before the
        # pool opened. `context`: "shadow" only records what would be
        # missing, "bound" applies the person to every transaction.
        "database": _database_state(),
    }


def _database_state() -> dict:
    from .database import rls_state
    from .services import db_context
    return {"rls": rls_state(), "context": db_context.mode()}


def _database_detail() -> dict:
    """The operator's view of the database context (HUD-438). Counts, a role
    name and a timestamp: no person, no query text, no credential. No query
    either: everything here was recorded when the pool opened or when the
    catalog check ran at startup."""
    from .database import connection_role, db_role_setting, rls_state
    from .services import db_context, rls_catalog
    s, check = db_context.stats(), rls_catalog.last_check()
    return {
        "role": connection_role(),
        "db_role_setting": db_role_setting(),
        "rls": rls_state(),
        "mode": db_context.mode(),
        "strict": db_context.is_strict(),
        "catalog_checked_at": check.get("at"),
        "catalog_problems": check.get("problems"),
        "context_missing_since_boot": s["context_missing"],
        "principal_changes_since_boot": s["principal_changes"],
        "thread_changes_since_boot": s["thread_changes"],
        "cross_user_blocks_since_boot": s["cross_user_blocks"],
        "person_conflicts_since_boot": s["person_conflicts"],
    }


def _background_busy() -> bool:
    from .services.background_work import detached_jobs, snapshot
    return any(snapshot().values()) or detached_jobs() > 0


def _apoe_list_state() -> dict:
    try:
        from .services.disclosure import list_state
        return list_state()
    except Exception:  # noqa: BLE001
        return {"ok": False, "records": 0}


# Pasted-image storage. This was a StaticFiles mount, which sits ahead of any
# dependency — so every pasted image in the wiki was readable by anyone who
# had the URL, with no session at all. Content-hash filenames are not
# guessable, but the URLs travel in page markdown and in referrers (tenancy
# audit, finding 11). It is a route now, and it needs a session.
from fastapi import Depends as _Depends  # noqa: E402
from .auth.dependencies import require_auth as _require_auth, User as _User  # noqa: E402
from .auth.dependencies import require_operator_hidden as _require_operator_hidden  # noqa: E402
from .routers.wiki import WIKI_IMAGES_DIR  # noqa: E402


@app.get("/api/operator/health")
async def operator_health(user: _User = _Depends(_require_operator_hidden)):
    """/health's detail, for operators only (404 to anyone else, HUD-438)."""
    return _database_detail()


@app.get("/wiki-images/{filename}")
def wiki_image(filename: str, user: _User = _Depends(_require_auth)):
    """Serve a pasted wiki image to the people who own it.

    m107 recovered ownership from the page and block content that references
    each image, so there is finally something to check: a grant per (file,
    person), because content-addressed storage means two people pasting the
    same screenshot share one file and both own it.

    A missing grant answers 404 rather than 403, so the response does not
    confirm that a file exists for someone else.
    """
    from fastapi import HTTPException as _HTTPException
    from .database import get_db_context as _ctx
    from .services import blob_store as _blob
    # Reject traversal/crafted names before touching the DB or object store.
    if _blob.wiki_image_key(filename) is None:
        raise _HTTPException(status_code=404, detail="Not found")
    with _ctx() as conn:
        owns = conn.execute(
            "SELECT 1 FROM wiki_images WHERE filename = %s AND user_id = %s",
            (filename.lower(), user.user_id),
        ).fetchone()
    if not owns:
        raise _HTTPException(status_code=404, detail="Not found")
    from .utils.http_cache import PRIVATE_IMMUTABLE_HEADERS
    resp = _blob.wiki_image_http_response(
        filename,
        local_dir=WIKI_IMAGES_DIR,
        headers=PRIVATE_IMMUTABLE_HEADERS,
    )
    if resp is None:
        raise _HTTPException(status_code=404, detail="Not found")
    return resp


# Serve MCP remote server script
MCP_SERVER_PATH = Path(__file__).parent.parent / "mcp_server" / "remote_server.py"


@app.get("/mcp/remote_server.py")
async def serve_mcp_script():
    """Serve the MCP remote server script for uv run --script."""
    if MCP_SERVER_PATH.exists():
        return FileResponse(
            MCP_SERVER_PATH,
            media_type="text/plain",
            filename="remote_server.py"
        )
    return {"detail": "MCP server script not found"}


# Static file serving for production (frontend build).
#
# Normally this resolves next to the source. On production, start.sh sets
# FRONTEND_DIST_DIR=/data/frontend-dist/current, which server-reload.sh
# atomically flips to newly built bundles on hot reload (falling back to the
# image's /app/frontend/dist). Mobile native updates still need a TestFlight build.
from .utils.paths import file_within  # noqa: E402

FRONTEND_DIR = Path(
    os.getenv("FRONTEND_DIST_DIR") or (Path(__file__).parent.parent / "frontend" / "dist")
)

if FRONTEND_DIR.exists():
    # Serve content-hashed static assets (JS, CSS, fonts, images) with long-lived
    # immutable caching so browsers and Cloudflare don't fall back to 4h default TTL.
    class _ImmutableStaticFiles(StaticFiles):
        async def get_response(self, path: str, scope):
            response = await super().get_response(path, scope)
            if response.status_code == 200:
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return response

    app.mount("/assets", _ImmutableStaticFiles(directory=FRONTEND_DIR / "assets"), name="assets")

    # index.html must always revalidate: it is the only file whose name doesn't
    # change between builds, and it points at the hashed asset bundles. Using
    # `no-cache` (instead of `no-store`) forces revalidation on every navigation
    # while still allowing the browser's Back/Forward Cache (bfcache).
    NO_CACHE = {
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Expires": "0",
    }
    # /sw.js keeps `no-store` so neither Cloudflare nor the browser stores an
    # old push service worker copy (HUD-320).
    NO_STORE = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    }

    class _NonApiRoute(APIRoute):
        """SPA catch-all route that never claims /api or /.well-known paths, so
        unmatched API paths return a genuine 404 for every HTTP method rather
        than 200 (GET) or 405 (PUT/DELETE)."""

        def matches(self, scope):
            path = scope.get("path", "")
            if (
                path == "/api"
                or path.startswith("/api/")
                or path == "/.well-known"
                or path.startswith("/.well-known/")
            ):
                return Match.NONE, {}
            return super().matches(scope)

    @app.get("/")
    async def serve_index():
        """Serve the frontend index.html."""
        return FileResponse(FRONTEND_DIR / "index.html", headers=NO_CACHE)

    async def serve_spa(request: Request, full_path: str):
        """Serve the SPA for all non-API routes."""
        # Defense in depth: _NonApiRoute already excludes /api and /.well-known.
        if (
            full_path == "api"
            or full_path.startswith("api/")
            or full_path == ".well-known"
            or full_path.startswith(".well-known/")
        ):
            raise HTTPException(status_code=404, detail="Not found")

        # Try to serve the exact file first — but only from inside the build.
        # uvicorn decodes %2f before routing and nothing normalizes `..`, so
        # `/..%2f..%2fetc%2fhostname` reached this as a relative path and was
        # served unauthenticated on an early deployment.
        file_path = file_within(FRONTEND_DIR, full_path)
        if file_path:
            # The service worker (HUD-320, web push) has a fixed name like
            # index.html, so a cached copy at Cloudflare or in the browser
            # would keep running old code: never stored.
            if full_path == "sw.js":
                return FileResponse(file_path, headers=NO_STORE, media_type="text/javascript")
            return FileResponse(file_path)

        # Fall back to index.html for SPA routing
        return FileResponse(FRONTEND_DIR / "index.html", headers=NO_CACHE)

    app.router.routes.append(_NonApiRoute("/{full_path:path}", serve_spa, methods=["GET"]))
else:
    @app.get("/")
    async def root():
        """Root endpoint with API info (no frontend build available)."""
        return {
            "name": "Autome API",
            "version": "1.0.0",
            "docs": "/docs",
        }
