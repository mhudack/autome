"""Database connection management for the backend.

PostgreSQL only - requires DATABASE_URL environment variable.
Uses a thread-safe connection pool for proper concurrency.
"""

import asyncio
from collections import deque
import os
import re
import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Generator

import psycopg2
import psycopg2.errors
import psycopg2.extensions
import psycopg2.extras
import psycopg2.pool

# Require DATABASE_URL
DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL environment variable is required")

# Connection pool settings
#
# MIN == MAX on purpose. psycopg2's pool keeps only `minconn` idle connections
# and CLOSES every other one handed back to it — and it opens new ones while
# holding its lock, one at a time, ~20ms each through flycast. With min 5, every
# homepage burst (25 parallel requests) closed 20 connections and then reopened
# them serially on the next burst: every request came back ~500ms after it
# left, though each took ~20ms. Measured Oct 9 2026: 20 queries in parallel
# through raw connections, 21ms; through this pool at min 5, 369ms.
POOL_MAX_CONN = max(1, int(os.environ.get("HH_DB_POOL_MAX", "20")))
POOL_MIN_CONN = max(1, min(POOL_MAX_CONN, int(os.environ.get("HH_DB_POOL_MIN", str(POOL_MAX_CONN)))))

# Thread-local storage for per-thread connections
_thread_local = threading.local()


class DictRowWrapper(dict):
    """Wrapper to make psycopg2 rows behave like sqlite3.Row and dict."""
    __slots__ = ()

    def __getitem__(self, key):
        if isinstance(key, int):
            if key < 0:
                values = list(self.values())
                return values[key]
            for i, v in enumerate(self.values()):
                if i == key:
                    return v
            raise IndexError(f"Row index {key} out of range (row has {len(self)} columns: {list(self.keys())})")
        return super().__getitem__(key)


class CursorWrapper:
    """Wrapper to make psycopg2 cursor return wrapped rows."""
    def __init__(self, cursor):
        self._cursor = cursor

    def __getattr__(self, name):
        """Anything this wrapper doesn't implement, the real cursor does.

        Written after `cur.rowcount` — the standard DB-API way to ask "did
        that INSERT actually insert" — raised AttributeError here for the
        second time. The first was a merge script that aborted before
        committing; the second was every Apple Health mood import, which
        500ed on the line that counts inserted rows, so the feature had
        never worked. Both were the wrapper being a narrower object than the
        thing it wraps. Delegate instead of enumerating.
        """
        return getattr(self._cursor, name)

    def fetchone(self):
        try:
            row = self._cursor.fetchone()
            return DictRowWrapper(row) if row else None
        except Exception as e:
            # "no results to fetch" is expected for INSERT/UPDATE/DELETE
            if "no results to fetch" in str(e).lower():
                return None
            raise

    def scalar(self, default=None):
        """Fetch a single scalar value from the first column of the first row."""
        row = self.fetchone()
        if row is None:
            return default
        # Handle empty row edge case
        if len(row) == 0:
            return default
        return row[0]

    def fetchall(self):
        try:
            rows = self._cursor.fetchall()
            return [DictRowWrapper(r) for r in rows]
        except Exception as e:
            # "no results to fetch" is expected for INSERT/UPDATE/DELETE
            if "no results to fetch" in str(e).lower():
                return []
            raise

    def __iter__(self):
        try:
            for row in self._cursor:
                yield DictRowWrapper(row)
        except Exception as e:
            # "no results to fetch" is expected for INSERT/UPDATE/DELETE
            if "no results to fetch" in str(e).lower():
                return
            raise


import logging
import time

# Query timing logger
_query_logger = logging.getLogger("query_timing")
_query_logger.setLevel(logging.INFO)

# Track slow queries for analysis (bounded per module to avoid unbounded memory growth)
_slow_query_threshold_ms = 100  # Log queries slower than 100ms
_QUERY_STATS_MAX_PER_MODULE = 500
_QUERY_STATS_MAX_MODULES = 200
_query_stats_lock = threading.Lock()
_query_stats: dict[str, deque] = {}  # module -> deque of (query_preview, duration_ms)

# Precompiled SQLite -> PostgreSQL compatibility rewrites (HUD-524)
_RE_STRFTIME_Y = re.compile(r"strftime\('%Y',\s*(\w+)\)")
_RE_STRFTIME_YM = re.compile(r"strftime\('%Y-%m',\s*(\w+)\)")
_RE_STRFTIME_YW = re.compile(r"strftime\('%Y-W%W',\s*(\w+)\)")
_RE_STRFTIME_M = re.compile(r"strftime\('%m',\s*(\w+)\)")
_RE_CAST_EXTRACT_M = re.compile(r"cast\(EXTRACT\(MONTH FROM (\w+)::date\)::INTEGER as integer\)")
_RE_UNESCAPED_PCT = re.compile(r'%(?!s)')


def get_query_stats() -> dict:
    """Get accumulated query timing stats."""
    with _query_stats_lock:
        return {m: list(dq) for m, dq in _query_stats.items()}


def clear_query_stats():
    """Clear query stats."""
    with _query_stats_lock:
        _query_stats.clear()


def _find_query_caller() -> str:
    """Fast caller lookup via sys._getframe (no linecache / filesystem I/O)."""
    try:
        f = sys._getframe(2)
        while f is not None:
            fn = f.f_code.co_filename
            if ("/routers/" in fn or "/backend/" in fn) and not fn.endswith("/database.py"):
                return fn
            f = f.f_back
    except Exception:
        pass
    return "unknown"


def _record_query_time(query: str, duration_ms: float, caller: str = "unknown"):
    """Record query timing for analysis."""
    # Extract module from caller
    module = caller.split("/")[-1].replace(".py", "") if "/" in caller else caller

    # Store first 80 chars of query for identification
    query_preview = " ".join(query[:160].split())[:80]
    with _query_stats_lock:
        dq = _query_stats.get(module)
        if dq is None:
            if len(_query_stats) >= _QUERY_STATS_MAX_MODULES:
                module = "_other"
                dq = _query_stats.get(module)
            if dq is None:
                dq = deque(maxlen=_QUERY_STATS_MAX_PER_MODULE)
                _query_stats[module] = dq
        dq.append((query_preview, duration_ms))

    if duration_ms >= _slow_query_threshold_ms:
        _query_logger.warning(f"SLOW QUERY ({duration_ms:.1f}ms) [{module}]: {query_preview}...")


class ConnectionWrapper:
    """Wrapper to provide consistent interface for PostgreSQL."""

    def __init__(self, conn):
        self._conn = conn
        self._cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    def execute(self, query: str, params: tuple = None):
        """Execute a query, converting ? to %s for Postgres compatibility."""
        # Convert SQLite strftime() to PostgreSQL to_char()/EXTRACT()
        if "strftime(" in query:
            query = _RE_STRFTIME_Y.sub(r"to_char(\1::date, 'YYYY')", query)
            query = _RE_STRFTIME_YM.sub(r"to_char(\1::date, 'YYYY-MM')", query)
            query = _RE_STRFTIME_YW.sub(r'''to_char(\1::date, 'IYYY-"W"IW')''', query)
            query = _RE_STRFTIME_M.sub(r"EXTRACT(MONTH FROM \1::date)::INTEGER", query)
            if "cast(EXTRACT(MONTH FROM " in query:
                query = _RE_CAST_EXTRACT_M.sub(r"EXTRACT(MONTH FROM \1::date)::INTEGER", query)

        # Convert ? placeholders to %s
        if "?" in query:
            query = query.replace("?", "%s")

        # Escape % signs that are not placeholders (e.g., LIKE patterns)
        if "%" in query:
            query = _RE_UNESCAPED_PCT.sub('%%', query)

        # Handle datetime('now') -> NOW()
        if "datetime('now')" in query:
            query = query.replace("datetime('now')", "NOW()")

        # Handle INSERT OR REPLACE / INSERT OR IGNORE -> INSERT ... ON CONFLICT
        #
        # These targets name user_id, matching the columns the statements now
        # write and the twin unique indexes from m101. A target naming a column
        # the INSERT does not write would set it from EXCLUDED — i.e. to NULL.
        # oauth_states used to be rewritten here, matching its exact column
        # list as a string. m106 changed those columns and the match would
        # have silently stopped firing, leaving `INSERT OR REPLACE` to reach
        # Postgres as a syntax error on the sign-in path. Its three writers
        # spell out ON CONFLICT themselves now, which cannot drift.
        if "INSERT OR " in query:
            if "INSERT OR REPLACE INTO oauth_tokens" in query:
                query = query.replace("INSERT OR REPLACE INTO oauth_tokens", "INSERT INTO oauth_tokens")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (user_id, service) DO UPDATE SET access_token = EXCLUDED.access_token, refresh_token = EXCLUDED.refresh_token, token_type = EXCLUDED.token_type, expires_at = EXCLUDED.expires_at, scope = EXCLUDED.scope, updated_at = EXCLUDED.updated_at"

            # Withings tables
            if "INSERT OR REPLACE INTO withings_sync_state" in query:
                query = query.replace("INSERT OR REPLACE INTO withings_sync_state", "INSERT INTO withings_sync_state")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (data_type, user_id) DO UPDATE SET last_sync_date = EXCLUDED.last_sync_date, last_sync_time = EXCLUDED.last_sync_time, total_records = EXCLUDED.total_records"
            if "INSERT OR REPLACE INTO withings_measurements" in query:
                query = query.replace("INSERT OR REPLACE INTO withings_measurements", "INSERT INTO withings_measurements")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (grpid, user_id) DO UPDATE SET date = EXCLUDED.date, timestamp = EXCLUDED.timestamp, weight = EXCLUDED.weight, fat_mass = EXCLUDED.fat_mass, fat_free_mass = EXCLUDED.fat_free_mass, fat_ratio = EXCLUDED.fat_ratio, muscle_mass = EXCLUDED.muscle_mass, bone_mass = EXCLUDED.bone_mass, hydration = EXCLUDED.hydration, heart_rate = EXCLUDED.heart_rate, pulse_wave_velocity = EXCLUDED.pulse_wave_velocity, raw_json = EXCLUDED.raw_json"
            if "INSERT OR REPLACE INTO withings_blood_pressure" in query:
                query = query.replace("INSERT OR REPLACE INTO withings_blood_pressure", "INSERT INTO withings_blood_pressure")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (grpid, user_id) DO UPDATE SET date = EXCLUDED.date, timestamp = EXCLUDED.timestamp, systolic = EXCLUDED.systolic, diastolic = EXCLUDED.diastolic, heart_rate = EXCLUDED.heart_rate, raw_json = EXCLUDED.raw_json"
            if "INSERT OR REPLACE INTO withings_sleep" in query:
                query = query.replace("INSERT OR REPLACE INTO withings_sleep", "INSERT INTO withings_sleep")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (date, startdate, user_id) DO UPDATE SET enddate = EXCLUDED.enddate, lightsleepduration = EXCLUDED.lightsleepduration, deepsleepduration = EXCLUDED.deepsleepduration, remsleepduration = EXCLUDED.remsleepduration, wakeupduration = EXCLUDED.wakeupduration, wakeupcount = EXCLUDED.wakeupcount, durationtosleep = EXCLUDED.durationtosleep, durationtowakeup = EXCLUDED.durationtowakeup, hr_average = EXCLUDED.hr_average, hr_min = EXCLUDED.hr_min, hr_max = EXCLUDED.hr_max, rr_average = EXCLUDED.rr_average, rr_min = EXCLUDED.rr_min, rr_max = EXCLUDED.rr_max, sleep_score = EXCLUDED.sleep_score, snoring = EXCLUDED.snoring, snoringepisodecount = EXCLUDED.snoringepisodecount, raw_json = EXCLUDED.raw_json"

            # Oura tables. Rows are keyed on Oura's own record id, so an upsert
            # must never hand a row to a different person: the update applies only
            # when the existing row is already the syncing person's. It used to SET
            # user_id = EXCLUDED.user_id, so two accounts that ever saw the same
            # Oura record took turns owning it (tenancy audit, Oct 2026).
            if "INSERT OR REPLACE INTO oura_sync_state" in query:
                query = query.replace("INSERT OR REPLACE INTO oura_sync_state", "INSERT INTO oura_sync_state")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (data_type, user_id) DO UPDATE SET last_sync_date = EXCLUDED.last_sync_date, last_sync_time = EXCLUDED.last_sync_time, total_records = EXCLUDED.total_records"
            if "INSERT OR REPLACE INTO oura_daily_sleep" in query:
                query = query.replace("INSERT OR REPLACE INTO oura_daily_sleep", "INSERT INTO oura_daily_sleep")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (id) DO UPDATE SET day = EXCLUDED.day, score = EXCLUDED.score, contributors_deep_sleep = EXCLUDED.contributors_deep_sleep, contributors_efficiency = EXCLUDED.contributors_efficiency, contributors_latency = EXCLUDED.contributors_latency, contributors_rem_sleep = EXCLUDED.contributors_rem_sleep, contributors_restfulness = EXCLUDED.contributors_restfulness, contributors_timing = EXCLUDED.contributors_timing, contributors_total_sleep = EXCLUDED.contributors_total_sleep, timestamp = EXCLUDED.timestamp, raw_json = EXCLUDED.raw_json WHERE oura_daily_sleep.user_id = EXCLUDED.user_id"
            if "INSERT OR REPLACE INTO oura_daily_activity" in query:
                query = query.replace("INSERT OR REPLACE INTO oura_daily_activity", "INSERT INTO oura_daily_activity")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (id) DO UPDATE SET day = EXCLUDED.day, score = EXCLUDED.score, active_calories = EXCLUDED.active_calories, average_met_minutes = EXCLUDED.average_met_minutes, steps = EXCLUDED.steps, equivalent_walking_distance = EXCLUDED.equivalent_walking_distance, high_activity_met_minutes = EXCLUDED.high_activity_met_minutes, high_activity_time = EXCLUDED.high_activity_time, low_activity_met_minutes = EXCLUDED.low_activity_met_minutes, low_activity_time = EXCLUDED.low_activity_time, medium_activity_met_minutes = EXCLUDED.medium_activity_met_minutes, medium_activity_time = EXCLUDED.medium_activity_time, sedentary_met_minutes = EXCLUDED.sedentary_met_minutes, sedentary_time = EXCLUDED.sedentary_time, target_calories = EXCLUDED.target_calories, total_calories = EXCLUDED.total_calories, raw_json = EXCLUDED.raw_json WHERE oura_daily_activity.user_id = EXCLUDED.user_id"
            if "INSERT OR REPLACE INTO oura_daily_readiness" in query:
                query = query.replace("INSERT OR REPLACE INTO oura_daily_readiness", "INSERT INTO oura_daily_readiness")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (id) DO UPDATE SET day = EXCLUDED.day, score = EXCLUDED.score, temperature_deviation = EXCLUDED.temperature_deviation, temperature_trend_deviation = EXCLUDED.temperature_trend_deviation, contributors_activity_balance = EXCLUDED.contributors_activity_balance, contributors_body_temperature = EXCLUDED.contributors_body_temperature, contributors_hrv_balance = EXCLUDED.contributors_hrv_balance, contributors_previous_day_activity = EXCLUDED.contributors_previous_day_activity, contributors_previous_night = EXCLUDED.contributors_previous_night, contributors_recovery_index = EXCLUDED.contributors_recovery_index, contributors_resting_heart_rate = EXCLUDED.contributors_resting_heart_rate, contributors_sleep_balance = EXCLUDED.contributors_sleep_balance, raw_json = EXCLUDED.raw_json WHERE oura_daily_readiness.user_id = EXCLUDED.user_id"
            if "INSERT OR REPLACE INTO oura_sleep_sessions" in query:
                query = query.replace("INSERT OR REPLACE INTO oura_sleep_sessions", "INSERT INTO oura_sleep_sessions")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (id) DO UPDATE SET day = EXCLUDED.day, bedtime_start = EXCLUDED.bedtime_start, bedtime_end = EXCLUDED.bedtime_end, type = EXCLUDED.type, total_sleep_duration = EXCLUDED.total_sleep_duration, awake_time = EXCLUDED.awake_time, deep_sleep_duration = EXCLUDED.deep_sleep_duration, light_sleep_duration = EXCLUDED.light_sleep_duration, rem_sleep_duration = EXCLUDED.rem_sleep_duration, restless_periods = EXCLUDED.restless_periods, sleep_efficiency = EXCLUDED.sleep_efficiency, average_heart_rate = EXCLUDED.average_heart_rate, lowest_heart_rate = EXCLUDED.lowest_heart_rate, average_hrv = EXCLUDED.average_hrv, latency = EXCLUDED.latency, raw_json = EXCLUDED.raw_json WHERE oura_sleep_sessions.user_id = EXCLUDED.user_id"
            if "INSERT OR REPLACE INTO oura_workouts" in query:
                query = query.replace("INSERT OR REPLACE INTO oura_workouts", "INSERT INTO oura_workouts")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (id) DO UPDATE SET day = EXCLUDED.day, activity = EXCLUDED.activity, start_datetime = EXCLUDED.start_datetime, end_datetime = EXCLUDED.end_datetime, duration = EXCLUDED.duration, distance = EXCLUDED.distance, calories = EXCLUDED.calories, average_heart_rate = EXCLUDED.average_heart_rate, max_heart_rate = EXCLUDED.max_heart_rate, source = EXCLUDED.source, intensity = EXCLUDED.intensity, label = EXCLUDED.label, raw_json = EXCLUDED.raw_json WHERE oura_workouts.user_id = EXCLUDED.user_id"
            if "INSERT OR REPLACE INTO oura_tags" in query:
                query = query.replace("INSERT OR REPLACE INTO oura_tags", "INSERT INTO oura_tags")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (id) DO UPDATE SET day = EXCLUDED.day, tag_type_code = EXCLUDED.tag_type_code, text = EXCLUDED.text, timestamp = EXCLUDED.timestamp, start_date = EXCLUDED.start_date, end_date = EXCLUDED.end_date, raw_json = EXCLUDED.raw_json WHERE oura_tags.user_id = EXCLUDED.user_id"
            if "INSERT OR REPLACE INTO oura_daily_stress" in query:
                query = query.replace("INSERT OR REPLACE INTO oura_daily_stress", "INSERT INTO oura_daily_stress")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (id) DO UPDATE SET day = EXCLUDED.day, stress_high = EXCLUDED.stress_high, recovery_high = EXCLUDED.recovery_high, day_summary = EXCLUDED.day_summary, timestamp = EXCLUDED.timestamp, raw_json = EXCLUDED.raw_json WHERE oura_daily_stress.user_id = EXCLUDED.user_id"
            if "INSERT OR REPLACE INTO oura_daily_cardiovascular_age" in query:
                query = query.replace("INSERT OR REPLACE INTO oura_daily_cardiovascular_age", "INSERT INTO oura_daily_cardiovascular_age")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (user_id, day) DO UPDATE SET vascular_age = EXCLUDED.vascular_age, raw_json = EXCLUDED.raw_json"
            if "INSERT OR REPLACE INTO oura_webhook_subscriptions" in query:
                query = query.replace("INSERT OR REPLACE INTO oura_webhook_subscriptions", "INSERT INTO oura_webhook_subscriptions")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (id) DO UPDATE SET data_type = EXCLUDED.data_type, event_type = EXCLUDED.event_type, callback_url = EXCLUDED.callback_url, expiration_time = EXCLUDED.expiration_time, created_at = EXCLUDED.created_at WHERE oura_webhook_subscriptions.user_id = EXCLUDED.user_id"

            # Handle INSERT OR IGNORE (skip duplicates)
            if "INSERT OR IGNORE INTO oura_heart_rate" in query:
                query = query.replace("INSERT OR IGNORE INTO oura_heart_rate", "INSERT INTO oura_heart_rate")
                if "ON CONFLICT" not in query:
                    query = query.rstrip().rstrip(";")
                    query += " ON CONFLICT (user_id, timestamp) DO NOTHING"

        # Execute the query
        start_time = time.perf_counter()
        try:
            self._cursor.execute(query, params)
        except psycopg2.errors.InFailedSqlTransaction:
            # Transaction was aborted by a previous error, rollback and retry
            self._conn.rollback()
            self._cursor.execute(query, params)
        except IndexError as e:
            # Catch potential issues with Datadog tracing/stack inspection
            # No params: they're a person's data (HUD-111).
            print(f"IndexError during execute: {_scrub(str(e))}, query preview: {_scrub(query[:100])}")
            raise

        duration_ms = (time.perf_counter() - start_time) * 1000.0
        # Only walk stack frames on slow queries (avoids expensive per-query
        # traceback.extract_stack() / linecache I/O on the hot path, HUD-524).
        try:
            caller = _find_query_caller() if duration_ms >= _slow_query_threshold_ms else "fast"
            _record_query_time(query, duration_ms, caller)
        except Exception:
            # Don't let logging failures break queries
            pass

        return CursorWrapper(self._cursor)

    def executemany(self, query: str, params_list: list):
        """Execute many queries."""
        query = query.replace("?", "%s")
        self._cursor.executemany(query, params_list)

    def execute_values(
        self,
        query: str,
        params_list: list,
        *,
        template: str | None = None,
        page_size: int = 500,
        fetch: bool = False,
    ):
        """Execute a multi-row VALUES statement via psycopg2.extras.execute_values.

        Runs on `self._cursor` so `HHConnection` RLS prefixing applies normally
        to the transaction's first statement (HUD-524).
        """
        if not params_list:
            return [] if fetch else None
        start_time = time.perf_counter()
        result = psycopg2.extras.execute_values(
            self._cursor,
            query,
            params_list,
            template=template,
            page_size=page_size,
            fetch=fetch,
        )
        duration_ms = (time.perf_counter() - start_time) * 1000.0
        try:
            caller = _find_query_caller() if duration_ms >= _slow_query_threshold_ms else "fast"
            _record_query_time(query, duration_ms, caller)
        except Exception:
            pass
        if fetch:
            return [DictRowWrapper(r) if isinstance(r, dict) else r for r in result]
        return None

    def executescript(self, script: str):
        """Execute a script."""
        script = script.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
        script = script.replace("AUTOINCREMENT", "")
        self._cursor.execute(script)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._cursor.close()
        self._conn.close()

    @property
    def lastrowid(self):
        return None  # Postgres doesn't have lastrowid, need RETURNING clause


def _get_schema() -> str:
    """The pre-migration schema: what an empty database is created with
    before the migrations in backend/migrations run over it.

    It is the shape from before m098-m103 moved ownership from user_email to
    user_id, so its CREATE TABLEs still name user_email; on an empty database
    the migrations add user_id beside it and m103 drops it. On a migrated
    database every CREATE TABLE here is a no-op.

    Nothing here may name a column a migration has since dropped outside a
    CREATE TABLE: on a migrated database such a statement fails on every
    boot. The plain user_email indexes that used to be here were 34 of those
    (HUD-72); m103's DROP COLUMN removed them on every database anyway.
    backend/test_fresh_database_bootstrap.py boots twice and fails on any.
    """
    return """
        -- =======================================================================
        -- AUTHENTICATION & SESSION TABLES
        -- =======================================================================

        CREATE TABLE IF NOT EXISTS users (
            id SERIAL PRIMARY KEY,
            email TEXT UNIQUE NOT NULL,
            name TEXT,
            picture TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_login TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);

        CREATE TABLE IF NOT EXISTS oauth_states (
            state TEXT PRIMARY KEY,
            expires_at TEXT NOT NULL,
            user_email TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS user_sessions (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            last_active TEXT NOT NULL,
            user_agent TEXT,
            ip_address TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_sessions_expires ON user_sessions(expires_at);

        CREATE TABLE IF NOT EXISTS mcp_tokens (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL,
            token_hash TEXT NOT NULL,
            client_id TEXT,
            client_name TEXT,
            scope TEXT DEFAULT 'mcp:read mcp:tools',
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            last_used_at TEXT,
            revoked_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_mcp_tokens_hash ON mcp_tokens(token_hash);

        CREATE TABLE IF NOT EXISTS oauth_clients (
            client_id TEXT PRIMARY KEY,
            client_secret_hash TEXT NOT NULL,
            user_email TEXT NOT NULL,
            name TEXT NOT NULL,
            scope TEXT DEFAULT 'mcp:read mcp:tools',
            created_at TEXT NOT NULL,
            expires_at TEXT,
            last_used_at TEXT,
            revoked_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_oauth_clients_secret ON oauth_clients(client_secret_hash);

        CREATE TABLE IF NOT EXISTS oauth_authorization_codes (
            code TEXT PRIMARY KEY,
            client_id TEXT NOT NULL,
            user_email TEXT NOT NULL,
            redirect_uri TEXT NOT NULL,
            scope TEXT,
            code_challenge TEXT,
            code_challenge_method TEXT,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_oauth_codes_client ON oauth_authorization_codes(client_id);

        CREATE TABLE IF NOT EXISTS oauth_refresh_tokens (
            id TEXT PRIMARY KEY,
            token_hash TEXT NOT NULL UNIQUE,
            client_id TEXT NOT NULL,
            user_email TEXT NOT NULL,
            scope TEXT,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT,
            revoked_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_oauth_refresh_hash ON oauth_refresh_tokens(token_hash);
        CREATE INDEX IF NOT EXISTS idx_oauth_refresh_client ON oauth_refresh_tokens(client_id);

        CREATE TABLE IF NOT EXISTS oauth_tokens (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            service TEXT NOT NULL,
            access_token TEXT NOT NULL,
            refresh_token TEXT,
            token_type TEXT DEFAULT 'Bearer',
            expires_at TEXT,
            scope TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_email, service)
        );

        -- =======================================================================
        -- DNA / VARIANT TABLES
        -- =======================================================================

        CREATE TABLE IF NOT EXISTS variants (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            chrom TEXT NOT NULL,
            pos INTEGER NOT NULL,
            rsid TEXT,
            ref TEXT NOT NULL,
            alt TEXT NOT NULL,
            qual REAL,
            filter TEXT,
            genotype TEXT NOT NULL,
            zygosity TEXT,
            allele_freq REAL,
            depth INTEGER,
            genotype_quality INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_variants_rsid ON variants(rsid);
        CREATE INDEX IF NOT EXISTS idx_variants_chrom_pos ON variants(chrom, pos);
        CREATE INDEX IF NOT EXISTS idx_variants_zygosity ON variants(zygosity);

        CREATE TABLE IF NOT EXISTS snpedia_annotations (
            id SERIAL PRIMARY KEY,
            rsid TEXT UNIQUE NOT NULL,
            magnitude REAL,
            repute TEXT,
            summary TEXT,
            chromosome TEXT,
            position INTEGER,
            gene TEXT,
            categories TEXT,
            last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_snpedia_magnitude ON snpedia_annotations(magnitude DESC);
        CREATE INDEX IF NOT EXISTS idx_snpedia_repute ON snpedia_annotations(repute);

        CREATE TABLE IF NOT EXISTS genotype_annotations (
            id SERIAL PRIMARY KEY,
            rsid TEXT NOT NULL,
            genotype TEXT NOT NULL,
            magnitude REAL,
            repute TEXT,
            summary TEXT,
            UNIQUE(rsid, genotype)
        );
        CREATE INDEX IF NOT EXISTS idx_genotype_rsid ON genotype_annotations(rsid);

        CREATE TABLE IF NOT EXISTS clinvar_annotations (
            id SERIAL PRIMARY KEY,
            rsid TEXT,
            chrom TEXT,
            pos INTEGER,
            ref TEXT,
            alt TEXT,
            allele_id INTEGER,
            clinical_significance TEXT,
            review_status TEXT,
            gene_symbol TEXT,
            phenotype_list TEXT,
            origin TEXT,
            last_evaluated TEXT,
            variation_id INTEGER,
            UNIQUE(chrom, pos, ref, alt)
        );
        CREATE INDEX IF NOT EXISTS idx_clinvar_rsid ON clinvar_annotations(rsid);
        CREATE INDEX IF NOT EXISTS idx_clinvar_pos ON clinvar_annotations(chrom, pos);
        -- Note: idx_clinvar_variant removed - some rows exceed btree max size, and we use rsid joins now
        CREATE INDEX IF NOT EXISTS idx_clinvar_significance ON clinvar_annotations(clinical_significance);

        CREATE TABLE IF NOT EXISTS processing_status (
            id SERIAL PRIMARY KEY,
            task_name TEXT UNIQUE NOT NULL,
            status TEXT DEFAULT 'pending',
            progress_current INTEGER DEFAULT 0,
            progress_total INTEGER DEFAULT 0,
            last_processed_id TEXT,
            started_at TIMESTAMP,
            completed_at TIMESTAMP,
            error_message TEXT
        );

        -- =======================================================================
        -- UPLOAD & PROCESSING TABLES
        -- =======================================================================

        CREATE TABLE IF NOT EXISTS upload_jobs (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL,
            job_type TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            filename TEXT NOT NULL,
            file_path TEXT,
            progress_current INTEGER DEFAULT 0,
            progress_total INTEGER DEFAULT 0,
            error_message TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            completed_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_jobs_status ON upload_jobs(status);

        -- =======================================================================
        -- BLOOD TEST TABLES
        -- =======================================================================

        CREATE TABLE IF NOT EXISTS blood_test_reports (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            test_date TEXT NOT NULL,
            lab_name TEXT,
            filename TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_blood_test_reports_date ON blood_test_reports(test_date);

        CREATE TABLE IF NOT EXISTS blood_test_results (
            id SERIAL PRIMARY KEY,
            report_id INTEGER NOT NULL REFERENCES blood_test_reports(id),
            biomarker_name TEXT NOT NULL,
            biomarker_category TEXT,
            value REAL,
            unit TEXT,
            reference_low REAL,
            reference_high REAL,
            flag TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_blood_test_results_report ON blood_test_results(report_id);
        CREATE INDEX IF NOT EXISTS idx_blood_test_results_biomarker ON blood_test_results(biomarker_name);

        -- =======================================================================
        -- LAB TEST TABLES (urine, stool, sperm) — LEGACY
        -- The user-facing "Other Tests" feature was removed in #29. These
        -- tables are retained only because the supplement engine still reads
        -- flagged lab markers from them. Blood work lives in blood_test_* and
        -- is the target for all blood-test tools/queries — do not confuse the
        -- two (see #67).
        -- =======================================================================

        CREATE TABLE IF NOT EXISTS lab_test_reports (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            test_type TEXT NOT NULL,
            test_date TEXT NOT NULL,
            lab_name TEXT,
            filename TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_lab_test_reports_type ON lab_test_reports(test_type);
        CREATE INDEX IF NOT EXISTS idx_lab_test_reports_date ON lab_test_reports(test_date);

        CREATE TABLE IF NOT EXISTS lab_test_results (
            id SERIAL PRIMARY KEY,
            report_id INTEGER NOT NULL REFERENCES lab_test_reports(id),
            marker_name TEXT NOT NULL,
            marker_category TEXT,
            value REAL,
            value_text TEXT,
            unit TEXT,
            reference_low REAL,
            reference_high REAL,
            flag TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_lab_test_results_report ON lab_test_results(report_id);
        CREATE INDEX IF NOT EXISTS idx_lab_test_results_marker ON lab_test_results(marker_name);

        -- =======================================================================
        -- IMAGING STUDIES TABLES (CT, MRI, X-Ray)
        -- =======================================================================

        CREATE TABLE IF NOT EXISTS imaging_studies (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            study_type TEXT NOT NULL,           -- 'ct', 'mri', 'xray'
            study_date TEXT NOT NULL,
            body_part TEXT,
            facility_name TEXT,
            description TEXT,
            series_count INTEGER DEFAULT 0,
            instance_count INTEGER DEFAULT 0,
            storage_path TEXT,                  -- Path to DICOM folder
            storage_size_bytes BIGINT,
            pdf_report_path TEXT,
            report_summary TEXT,
            report_findings TEXT,
            report_impression TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_imaging_studies_date ON imaging_studies(study_date);
        CREATE INDEX IF NOT EXISTS idx_imaging_studies_type ON imaging_studies(study_type);

        CREATE TABLE IF NOT EXISTS imaging_series (
            id SERIAL PRIMARY KEY,
            study_id INTEGER REFERENCES imaging_studies(id) ON DELETE CASCADE,
            series_uid TEXT,
            series_number INTEGER,
            series_description TEXT,
            modality TEXT,
            instance_count INTEGER DEFAULT 0,
            storage_path TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_imaging_series_study ON imaging_series(study_id);

        -- =======================================================================
        -- STRONG APP WORKOUT TABLES
        -- =======================================================================

        CREATE TABLE IF NOT EXISTS strong_workouts (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            date TEXT NOT NULL,
            start_time TEXT,
            name TEXT,
            duration_seconds INTEGER,
            exercise_count INTEGER,
            set_count INTEGER,
            total_volume REAL
        );
        CREATE INDEX IF NOT EXISTS idx_strong_workouts_date ON strong_workouts(date);

        CREATE TABLE IF NOT EXISTS strong_sets (
            id SERIAL PRIMARY KEY,
            workout_id INTEGER NOT NULL REFERENCES strong_workouts(id),
            exercise_name TEXT NOT NULL,
            set_order TEXT,
            weight_kg REAL,
            reps INTEGER,
            rpe REAL,
            distance_meters REAL,
            duration_seconds REAL,
            notes TEXT,
            user_email TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_strong_sets_workout ON strong_sets(workout_id);
        CREATE INDEX IF NOT EXISTS idx_strong_sets_exercise ON strong_sets(exercise_name);

        -- =======================================================================
        -- OURA RING TABLES
        -- =======================================================================

        CREATE TABLE IF NOT EXISTS oura_sync_state (
            data_type TEXT NOT NULL,
            user_email TEXT NOT NULL DEFAULT '',
            last_sync_date TEXT,
            last_sync_time TEXT,
            total_records INTEGER DEFAULT 0,
            PRIMARY KEY (data_type, user_email)
        );

        CREATE TABLE IF NOT EXISTS oura_daily_sleep (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            day TEXT NOT NULL,
            score INTEGER,
            contributors_deep_sleep INTEGER,
            contributors_efficiency INTEGER,
            contributors_latency INTEGER,
            contributors_rem_sleep INTEGER,
            contributors_restfulness INTEGER,
            contributors_timing INTEGER,
            contributors_total_sleep INTEGER,
            timestamp TEXT,
            raw_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_oura_sleep_day ON oura_daily_sleep(day);

        CREATE TABLE IF NOT EXISTS oura_daily_activity (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            day TEXT NOT NULL,
            score INTEGER,
            active_calories INTEGER,
            average_met_minutes REAL,
            steps INTEGER,
            equivalent_walking_distance INTEGER,
            high_activity_met_minutes INTEGER,
            high_activity_time INTEGER,
            low_activity_met_minutes INTEGER,
            low_activity_time INTEGER,
            medium_activity_met_minutes INTEGER,
            medium_activity_time INTEGER,
            sedentary_met_minutes INTEGER,
            sedentary_time INTEGER,
            target_calories INTEGER,
            total_calories INTEGER,
            raw_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_oura_activity_day ON oura_daily_activity(day);

        CREATE TABLE IF NOT EXISTS oura_daily_readiness (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            day TEXT NOT NULL,
            score INTEGER,
            temperature_deviation REAL,
            temperature_trend_deviation REAL,
            contributors_activity_balance INTEGER,
            contributors_body_temperature INTEGER,
            contributors_hrv_balance INTEGER,
            contributors_previous_day_activity INTEGER,
            contributors_previous_night INTEGER,
            contributors_recovery_index INTEGER,
            contributors_resting_heart_rate INTEGER,
            contributors_sleep_balance INTEGER,
            raw_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_oura_readiness_day ON oura_daily_readiness(day);

        CREATE TABLE IF NOT EXISTS oura_heart_rate (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            timestamp TEXT NOT NULL,
            day TEXT NOT NULL,
            bpm INTEGER NOT NULL,
            source TEXT,
            UNIQUE(user_email, timestamp)
        );
        CREATE INDEX IF NOT EXISTS idx_oura_hr_day ON oura_heart_rate(day);
        CREATE INDEX IF NOT EXISTS idx_oura_hr_timestamp ON oura_heart_rate(timestamp);

        CREATE TABLE IF NOT EXISTS oura_sleep_sessions (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            day TEXT NOT NULL,
            bedtime_start TEXT,
            bedtime_end TEXT,
            type TEXT,
            total_sleep_duration INTEGER,
            awake_time INTEGER,
            deep_sleep_duration INTEGER,
            light_sleep_duration INTEGER,
            rem_sleep_duration INTEGER,
            restless_periods INTEGER,
            sleep_efficiency INTEGER,
            time_in_bed INTEGER,
            average_heart_rate REAL,
            lowest_heart_rate INTEGER,
            average_hrv REAL,
            latency INTEGER,
            raw_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_oura_sleep_sessions_day ON oura_sleep_sessions(day);

        CREATE TABLE IF NOT EXISTS oura_workouts (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            day TEXT NOT NULL,
            activity TEXT,
            start_datetime TEXT,
            end_datetime TEXT,
            duration INTEGER,
            distance REAL,
            calories REAL,
            average_heart_rate REAL,
            max_heart_rate INTEGER,
            source TEXT,
            intensity TEXT,
            label TEXT,
            raw_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_oura_workouts_day ON oura_workouts(day);
        CREATE INDEX IF NOT EXISTS idx_oura_workouts_activity ON oura_workouts(activity);

        CREATE TABLE IF NOT EXISTS oura_daily_stress (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            day TEXT NOT NULL,
            stress_high INTEGER,
            recovery_high INTEGER,
            day_summary TEXT,
            timestamp TEXT,
            raw_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_oura_stress_day ON oura_daily_stress(day);

        -- Oura's own vascular-age estimate, one record per day. Keyed on
        -- (user_email, day) because this collection returns no document id.
        CREATE TABLE IF NOT EXISTS oura_daily_cardiovascular_age (
            user_email TEXT NOT NULL DEFAULT '',
            day TEXT NOT NULL,
            vascular_age REAL,
            raw_json TEXT,
            PRIMARY KEY (user_email, day)
        );
        CREATE INDEX IF NOT EXISTS idx_oura_cva_day ON oura_daily_cardiovascular_age(day);

        CREATE TABLE IF NOT EXISTS oura_webhook_subscriptions (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            data_type TEXT NOT NULL,
            event_type TEXT NOT NULL DEFAULT 'update',
            callback_url TEXT NOT NULL,
            expiration_time TEXT,
            created_at TEXT NOT NULL
        );

        -- =======================================================================
        -- WITHINGS TABLES
        -- =======================================================================

        CREATE TABLE IF NOT EXISTS withings_sync_state (
            data_type TEXT NOT NULL,
            user_email TEXT NOT NULL DEFAULT '',
            last_sync_date TEXT,
            last_sync_time TEXT,
            total_records INTEGER DEFAULT 0,
            PRIMARY KEY (data_type, user_email)
        );

        CREATE TABLE IF NOT EXISTS withings_measurements (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            grpid BIGINT NOT NULL,
            date TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            weight REAL,
            fat_mass REAL,
            fat_free_mass REAL,
            fat_ratio REAL,
            muscle_mass REAL,
            bone_mass REAL,
            hydration REAL,
            heart_rate INTEGER,
            pulse_wave_velocity REAL,
            is_outlier BOOLEAN NOT NULL DEFAULT FALSE,
            outlier_reason TEXT,
            raw_json TEXT,
            UNIQUE(grpid, user_email)
        );
        CREATE INDEX IF NOT EXISTS idx_withings_meas_date ON withings_measurements(date);
        CREATE INDEX IF NOT EXISTS idx_withings_meas_timestamp ON withings_measurements(timestamp);

        CREATE TABLE IF NOT EXISTS withings_blood_pressure (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            grpid BIGINT NOT NULL,
            date TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            systolic INTEGER,
            diastolic INTEGER,
            heart_rate INTEGER,
            raw_json TEXT,
            UNIQUE(grpid, user_email)
        );
        CREATE INDEX IF NOT EXISTS idx_withings_bp_date ON withings_blood_pressure(date);

        CREATE TABLE IF NOT EXISTS withings_sleep (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            date TEXT NOT NULL,
            startdate TEXT NOT NULL,
            enddate TEXT NOT NULL,
            lightsleepduration INTEGER,
            deepsleepduration INTEGER,
            remsleepduration INTEGER,
            wakeupduration INTEGER,
            wakeupcount INTEGER,
            durationtosleep INTEGER,
            durationtowakeup INTEGER,
            hr_average INTEGER,
            hr_min INTEGER,
            hr_max INTEGER,
            rr_average INTEGER,
            rr_min INTEGER,
            rr_max INTEGER,
            sleep_score INTEGER,
            snoring INTEGER,
            snoringepisodecount INTEGER,
            raw_json TEXT,
            UNIQUE(date, startdate, user_email)
        );
        CREATE INDEX IF NOT EXISTS idx_withings_sleep_date ON withings_sleep(date);

        -- =======================================================================
        -- HABITS TRACKING
        -- =======================================================================

        -- Habit definitions
        CREATE TABLE IF NOT EXISTS habits (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL,
            description TEXT,
            color TEXT DEFAULT '#4F46E5',
            icon TEXT DEFAULT '✓',
            frequency_type TEXT NOT NULL DEFAULT 'daily',
            frequency_value INTEGER DEFAULT 1,
            frequency_days TEXT,
            target_count INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            archived_at TIMESTAMP,
            position INTEGER DEFAULT 0
        );

        -- Habit completions (daily check-offs)
        CREATE TABLE IF NOT EXISTS habit_completions (
            id SERIAL PRIMARY KEY,
            habit_id INTEGER NOT NULL REFERENCES habits(id) ON DELETE CASCADE,
            completion_date DATE NOT NULL,
            completed_count INTEGER DEFAULT 1,
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(habit_id, completion_date)
        );
        CREATE INDEX IF NOT EXISTS idx_habit_completions_habit ON habit_completions(habit_id);
        CREATE INDEX IF NOT EXISTS idx_habit_completions_date ON habit_completions(completion_date);
        CREATE INDEX IF NOT EXISTS idx_habit_completions_habit_date ON habit_completions(habit_id, completion_date);

        -- SUPPLEMENTS TRACKING
        -- =======================================================================

        CREATE TABLE IF NOT EXISTS supplements (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL,
            brand TEXT,
            dosage TEXT,                    -- Legacy field
            frequency TEXT,                 -- Legacy field
            morning_dose TEXT,              -- e.g., "500mg", "2 capsules"
            evening_dose TEXT,              -- e.g., "500mg", "1 capsule"
            category TEXT,                  -- vitamins, minerals, herbs, amino_acids, etc.
            info_url TEXT,                  -- Link to product/info page
            image_url TEXT,                 -- OG image from info_url
            notes TEXT,
            start_date DATE,
            end_date DATE,                  -- NULL = currently taking
            position INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            archived_at TIMESTAMP           -- Soft delete
        );

        -- =======================================================================
        -- SUPPLEMENT RECOMMENDATION TABLES
        -- =======================================================================

        CREATE TABLE IF NOT EXISTS biomarker_supplement_mappings (
            id SERIAL PRIMARY KEY,
            biomarker_name TEXT NOT NULL,
            flag_direction TEXT NOT NULL,
            ingredient_key TEXT NOT NULL,
            ingredient_name TEXT NOT NULL,
            category TEXT,
            suggested_dose TEXT,
            suggested_form TEXT,
            reasoning TEXT,
            evidence_level TEXT DEFAULT 'moderate',
            UNIQUE(biomarker_name, flag_direction, ingredient_key)
        );
        CREATE INDEX IF NOT EXISTS idx_bsm_biomarker ON biomarker_supplement_mappings(biomarker_name, flag_direction);

        CREATE TABLE IF NOT EXISTS supplement_products (
            id SERIAL PRIMARY KEY,
            source TEXT NOT NULL,
            source_id TEXT,
            name TEXT NOT NULL,
            brand TEXT,
            ingredients_json TEXT,
            serving_size TEXT,
            claims TEXT,
            warnings TEXT,
            label_url TEXT,
            fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(source, source_id)
        );
        CREATE INDEX IF NOT EXISTS idx_sp_source ON supplement_products(source);
        CREATE INDEX IF NOT EXISTS idx_sp_name ON supplement_products(name);

        CREATE TABLE IF NOT EXISTS supplement_ingredient_index (
            id SERIAL PRIMARY KEY,
            ingredient_key TEXT NOT NULL,
            product_id INTEGER NOT NULL REFERENCES supplement_products(id),
            amount TEXT,
            unit TEXT,
            UNIQUE(ingredient_key, product_id)
        );
        CREATE INDEX IF NOT EXISTS idx_sii_ingredient ON supplement_ingredient_index(ingredient_key);
        CREATE INDEX IF NOT EXISTS idx_sii_product ON supplement_ingredient_index(product_id);

        CREATE TABLE IF NOT EXISTS supplement_recommendations (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            ingredient_key TEXT NOT NULL,
            ingredient_name TEXT NOT NULL,
            category TEXT,
            priority INTEGER DEFAULT 50,
            confidence REAL DEFAULT 0.5,
            reasoning TEXT,
            biomarker_triggers TEXT,
            genetic_triggers TEXT,
            suggested_dose TEXT,
            suggested_form TEXT,
            contraindications TEXT,
            matching_products TEXT,
            "references" TEXT,
            dismissed_at TIMESTAMP,
            expires_at TIMESTAMP NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_email, ingredient_key)
        );
        CREATE INDEX IF NOT EXISTS idx_sr_priority ON supplement_recommendations(priority DESC);
        CREATE INDEX IF NOT EXISTS idx_sr_expires ON supplement_recommendations(expires_at);

        -- =======================================================================
        -- PERSONAL HEALTH HISTORY
        -- =======================================================================

        -- Family medical history (parents, grandparents, siblings)
        CREATE TABLE IF NOT EXISTS family_medical_history (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            relation TEXT NOT NULL,             -- mother, father, maternal_grandmother, etc.
            condition TEXT NOT NULL,            -- diabetes, heart_disease, cancer, etc.
            age_of_onset INTEGER,               -- Age when condition developed
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        -- Personal medical conditions and history
        CREATE TABLE IF NOT EXISTS personal_medical_history (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            condition TEXT NOT NULL,            -- Condition name
            diagnosed_year INTEGER,             -- Year of diagnosis
            status TEXT DEFAULT 'active',       -- active, resolved, managed
            treatment TEXT,                     -- Current treatment if any
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        -- Health questionnaire responses
        CREATE TABLE IF NOT EXISTS health_questionnaire (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            question_key TEXT NOT NULL,         -- Unique key for the question
            answer TEXT NOT NULL,               -- yes, no, or specific value
            details TEXT,                       -- Additional details
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_email, question_key)
        );

        -- Free-form health notes
        CREATE TABLE IF NOT EXISTS health_notes (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            note_type TEXT DEFAULT 'general',   -- general, allergy, surgery, medication, etc.
            title TEXT,
            content TEXT NOT NULL,
            date DATE,                          -- Optional date for the note
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        -- User profile (DOB, etc.)
        CREATE TABLE IF NOT EXISTS user_profile (
            user_email TEXT PRIMARY KEY,
            date_of_birth DATE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        -- =======================================================================
        -- DAILY DIARY
        -- =======================================================================

        CREATE TABLE IF NOT EXISTS daily_diary (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            entry_date DATE NOT NULL,
            content TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_email, entry_date)
        );

        -- =======================================================================
        -- SCHEMA MIGRATIONS TRACKING
        -- =======================================================================

        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """


# Track if initialization has been run this session
_initialized = False
_init_lock = threading.Lock()

# Connection pool (created lazily). Under HH_DB_ROLE=app (HUD-438 (c)),
# _role_pools holds one pool per runtime role (hh_app, hh_auth, hh_ops),
# _owner_pool serves maintenance() only, and _pool aliases _role_pools["hh_app"].
_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_owner_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_role_pools: dict[str, psycopg2.pool.ThreadedConnectionPool] = {}
_conn_pools: dict[int, psycopg2.pool.ThreadedConnectionPool] = {}
_conn_last_used: dict[int, float] = {}
_conn_pools_lock = threading.Lock()
_pool_lock = threading.Lock()

# Skip redundant `SELECT 1` checkout probes for connections returned cleanly
# within this window (DISCARD ALL already confirmed wire liveness on return,
# and PooledConnectionWrapper.execute reconnects on OperationalError, HUD-524).
_LIVENESS_IDLE_S = 30.0


def close_pools() -> None:
    """Close every open connection pool and reset init state (used by tests)."""
    global _pool, _owner_pool, _initialized
    with _pool_lock:
        seen: set[int] = set()
        for p in [_pool, _owner_pool, *list(_role_pools.values())]:
            if p is not None and id(p) not in seen:
                seen.add(id(p))
                try:
                    p.closeall()
                except Exception:  # noqa: BLE001
                    pass
        _pool = None
        _owner_pool = None
        _role_pools.clear()
        with _conn_pools_lock:
            _conn_pools.clear()
            _conn_last_used.clear()
        _initialized = False


def _ensure_policies_on_owner(conn) -> None:
    """Bring reader and app RLS policies up to date on `conn` before the
    HH_DB_ROLE=app catalog gate runs (HUD-438 (c))."""
    try:
        mcp_dir = str(Path(__file__).resolve().parent.parent / "mcp_server")
        if mcp_dir not in sys.path:
            sys.path.insert(0, mcp_dir)
        import dna_server  # type: ignore
        from .services import app_rls, sql_reader
        lists = dna_server.reader_lists()
        sql_reader.ensure_schema(
            conn,
            lists["owned"],
            lists["parent_owned"],
            lists["shared"],
            carried=lists.get("carried"),
            gated=lists.get("gated"),
            pref_gated=lists.get("pref_gated"),
        )
        app_rls.ensure(conn, lists)
    except Exception as e:  # noqa: BLE001
        # The gate after this is what refuses a boot; this only has to say
        # plainly why the upkeep didn't happen. For a week it said "name
        # 'Path' is not defined" in a line nobody read (HUD-493).
        print(f"app_rls: startup upkeep before gate failed — {type(e).__name__}: {_scrub(str(e))[:120]}")
        logging.getLogger(__name__).error(
            "app_rls: startup upkeep before the boot gate FAILED (%s); new tables are not policed",
            type(e).__name__)
        try:
            conn.rollback()     # don't hand the pool back a connection in an aborted transaction
        except Exception:  # noqa: BLE001
            pass


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """Get or create the connection pool(s)."""
    global _pool, _owner_pool, _initialized

    if _pool is not None:
        return _pool

    with _pool_lock:
        # Double-check after acquiring lock
        if _pool is not None:
            return _pool

        from .services.db_context import HHConnection, configure, maintenance

        setting = db_role_setting()
        if setting not in DB_ROLE_SETTINGS:
            raise UnsafeDbRole(f"HH_DB_ROLE must be one of {', '.join(DB_ROLE_SETTINGS)}")

        if setting == "app":
            # HUD-438 (c): run owner-only startup (schema, migrations, agent
            # seed, runtime role LOGIN/SCRAM passwords, policy upkeep) on a
            # small owner pool, then open dedicated pools for hh_app, hh_auth
            # and hh_ops and verify the hh_app pool passes refuse_unsafe_db_role.
            from .services import app_rls
            owner_pool = None
            new_role_pools: dict[str, psycopg2.pool.ThreadedConnectionPool] = {}
            try:
                owner_pool = psycopg2.pool.ThreadedConnectionPool(
                    1, 2, DATABASE_URL, connection_factory=HHConnection,
                )
                owner_conn = owner_pool.getconn()
                try:
                    with maintenance():
                        _init_tables(owner_conn)
                        app_rls.ensure_runtime_logins(owner_conn)
                        _ensure_policies_on_owner(owner_conn)
                finally:
                    owner_pool.putconn(owner_conn)

                # MIN == MAX on auth/ops pools too (same reason as POOL_MIN_CONN:
                # psycopg2 closes excess conns on return and reopens serially under
                # lock, causing tail latency spikes on 40-request iOS bursts, HUD-524).
                auth_pool_size = max(1, min(POOL_MAX_CONN, int(os.environ.get("HH_DB_AUTH_POOL_SIZE", "8"))))
                ops_pool_size = max(1, min(POOL_MAX_CONN, int(os.environ.get("HH_DB_OPS_POOL_SIZE", "2"))))
                role_sizes = {
                    app_rls.APP: (POOL_MIN_CONN, POOL_MAX_CONN),
                    app_rls.AUTH: (auth_pool_size, auth_pool_size),
                    app_rls.OPS: (ops_pool_size, ops_pool_size),
                }
                for role, (lo, hi) in role_sizes.items():
                    new_role_pools[role] = psycopg2.pool.ThreadedConnectionPool(
                        lo, hi, app_rls.role_dsn(DATABASE_URL, role),
                        connection_factory=HHConnection,
                    )

                app_conn = new_role_pools[app_rls.APP].getconn()
                try:
                    with maintenance():
                        refuse_unsafe_db_role(app_conn)
                        _note_rls_state(app_conn)
                finally:
                    new_role_pools[app_rls.APP].putconn(app_conn)

                configure(
                    mode="bound",
                    strict=(os.environ.get("HH_DB_CONTEXT_STRICT") != "0"),
                )
                _owner_pool = owner_pool
                _role_pools.clear()
                _role_pools.update(new_role_pools)
                _pool = new_role_pools[app_rls.APP]
                _initialized = True
                return _pool
            except Exception:
                for p in [owner_pool, *list(new_role_pools.values())]:
                    if p is not None:
                        try:
                            p.closeall()
                        except Exception:  # noqa: BLE001
                            pass
                _pool = None
                _owner_pool = None
                _role_pools.clear()
                raise

        # Default ("owner"): single pool connecting as DATABASE_URL.
        # Every connection is a db_context.HHConnection: each transaction is
        # bound to the person it runs for (HUD-438; shadow mode only records
        # what would be missing while the app still connects as the owner).
        _pool = psycopg2.pool.ThreadedConnectionPool(
            POOL_MIN_CONN,
            POOL_MAX_CONN,
            DATABASE_URL,
            connection_factory=HHConnection,
        )

        # Initialize tables if not done yet
        if not _initialized:
            with _init_lock:
                if not _initialized:
                    # Any failure leaves no pool behind, so the next call
                    # runs all of this again instead of being handed a pool
                    # that was refused or never initialized.
                    try:
                        conn = _pool.getconn()
                        try:
                            with maintenance():
                                refuse_unsafe_db_role(conn)
                                _init_tables(conn)
                                _note_rls_state(conn)
                        finally:
                            _pool.putconn(conn)
                    except Exception:
                        failed, _pool = _pool, None
                        try:
                            failed.closeall()
                        except Exception:  # noqa: BLE001
                            pass
                        raise
                    _initialized = True

        return _pool


def _scrub(text: str) -> str:
    # Printed, not logged, so the logging filter doesn't see it (HUD-111).
    from .services.secret_scrub import scrub_text
    return scrub_text(text)


def _init_tables(conn) -> None:
    """Initialize PostgreSQL tables."""
    cursor = conn.cursor()
    schema = _get_schema()
    # Each statement gets its own savepoint, so one failure can't abort the
    # transaction and fail every statement after it. None should fail: a
    # skipped statement is printed, and the bootstrap test treats it as red.
    # Nothing here should build or wait for long at startup: an index that
    # newly succeeds would otherwise build without CONCURRENTLY and hold its
    # lock until the commit below.
    cursor.execute("SET LOCAL lock_timeout = '5s'")
    cursor.execute("SET LOCAL statement_timeout = '60s'")
    failed: dict[str, int] = {}
    for statement in schema.split(';'):
        statement = statement.strip()
        if statement:
            cursor.execute("SAVEPOINT schema_stmt")
            try:
                cursor.execute(statement)
                cursor.execute("RELEASE SAVEPOINT schema_stmt")
            except Exception as e:
                cursor.execute("ROLLBACK TO SAVEPOINT schema_stmt")
                if "already exists" not in str(e):
                    reason = f"{type(e).__name__}: {str(e).splitlines()[0][:100]}"
                    failed[reason] = failed.get(reason, 0) + 1
    for reason, n in failed.items():
        print(f"Schema: {n} statement(s) skipped — {_scrub(reason)}")
    conn.commit()
    cursor.close()

    # Run pending migrations
    _run_migrations(conn)


# The highest migration version this process has seen applied, recorded by
# _run_migrations when the pool first opens. /health reports it without a
# query of its own (HUD-241); None until this process has opened its pool.
_schema_version: int | None = None


def schema_version() -> int | None:
    return _schema_version


# Whether row-level security can apply to the role this process's pool logs in
# as, read once when the pool opens (HUD-438). "bypassed": a superuser, a
# BYPASSRLS role, or the owner of a table in public (an owner skips its own
# tables' policies; nothing uses FORCE). "applies": none of those. That says
# policies are not skipped, not that every table has one: the catalog check
# (backend/services/rls_catalog.py) says that. None until the pool opens or if
# the read failed.
_rls_state: str | None = None

RLS_STATE_SQL = (
    "SELECT r.rolsuper OR r.rolbypassrls OR EXISTS ("
    "SELECT 1 FROM pg_catalog.pg_class c WHERE c.relowner = r.oid AND c.relkind IN ('r', 'p') "
    "AND c.relnamespace = 'public'::regnamespace) "
    "FROM pg_catalog.pg_roles r WHERE r.rolname = current_user")


def rls_state() -> str | None:
    return _rls_state


# The role this process's pool logs in as, read with _rls_state; for the
# operator's health detail. None until the pool opens or if the read failed.
_connection_role: str | None = None


def connection_role() -> str | None:
    return _connection_role


# What the app's database login should be (HUD-438). "owner", the default and
# production today. "app" says the flip at (c) has happened: the runtime roles
# must then be safe to log in as, or the process refuses to start. This
# setting does not change the connection; (c) does that.
DB_ROLE_SETTINGS = ("owner", "app")
APP_ROLE = "hh_app"


def db_role_setting() -> str:
    return os.environ.get("HH_DB_ROLE", "owner")


class UnsafeDbRole(RuntimeError):
    """The process must not start: HH_DB_ROLE=app and the role check found
    something, could not run, or HH_DB_ROLE is not a known value."""


def refuse_unsafe_db_role(conn) -> None:
    """Raise UnsafeDbRole unless it is safe to run with this HH_DB_ROLE. Runs
    when the pool first opens, after migrations. A failed check refuses too:
    it is the only thing standing between (c) and a role that reads past RLS."""
    setting = db_role_setting()
    if setting not in DB_ROLE_SETTINGS:
        raise UnsafeDbRole(f"HH_DB_ROLE must be one of {', '.join(DB_ROLE_SETTINGS)}")
    if setting != "app":
        return
    from .services import rls_catalog
    try:
        rls, role = read_pool_identity(conn)
        cur = conn.cursor()
        try:
            bad = rls_catalog.runtime_role_problems(rls_catalog.read_runtime_roles(cur), login_ok=True)
        finally:
            cur.close()
            conn.rollback()
    except Exception as e:  # noqa: BLE001
        raise UnsafeDbRole(f"HH_DB_ROLE=app: the role check could not run ({type(e).__name__})") from None
    if role != APP_ROLE:
        bad.append(f"the pool logs in as {role}, not {APP_ROLE}")
    if rls != "applies":
        bad.append(f"row-level security doesn't apply to the pool's role (read {rls!r})")
    if bad:
        raise UnsafeDbRole("HH_DB_ROLE=app, and the runtime roles are unsafe: " + "; ".join(bad))


def refuse_on_catalog_problems(lists: dict) -> None:
    """The whole catalog check, gating a boot with HH_DB_ROLE=app. Runs after
    the pool opened and the role check passed. A check that can't run refuses."""
    if db_role_setting() != "app":
        return
    from .services import rls_catalog
    from .services.db_context import maintenance
    with maintenance():
        conn = get_raw_connection()
        try:
            cur = conn.cursor()
            found = rls_catalog.run_and_note(cur, lists, runtime_login_ok=True)
            conn.rollback()
        except Exception as e:  # noqa: BLE001
            raise UnsafeDbRole(f"HH_DB_ROLE=app: the catalog check could not run ({type(e).__name__})") from None
        finally:
            return_raw_connection(conn)
    if found:
        raise UnsafeDbRole(f"HH_DB_ROLE=app, and the catalog check found {len(found)} problem(s): " + "; ".join(found[:10]))


def read_rls_state(conn) -> str:
    cur = conn.cursor()
    try:
        cur.execute(RLS_STATE_SQL)
        bypassed = cur.fetchone()[0]
    finally:
        cur.close()
        conn.rollback()
    return "bypassed" if bypassed else "applies"


def read_pool_identity(conn) -> tuple[str, str]:
    """(read_rls_state, current_user) for this connection. Raises if either
    can't be read: the boot check must not take a missing answer for a yes."""
    cur = conn.cursor()
    try:
        cur.execute("SELECT current_user")
        role = cur.fetchone()[0]
    finally:
        cur.close()
    return read_rls_state(conn), role


def _note_rls_state(conn) -> None:
    global _rls_state, _connection_role
    try:
        cur = conn.cursor()
        try:
            cur.execute("SELECT current_user")
            _connection_role = cur.fetchone()[0]
        finally:
            cur.close()
        _rls_state = read_rls_state(conn)
    except Exception as e:  # noqa: BLE001
        _rls_state = None
        _connection_role = None
        print(f"rls state: could not read — {_scrub(str(e))[:120]}")
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass


def _note_schema_version(versions) -> None:
    global _schema_version
    nums = [v for v in versions if isinstance(v, int) and not isinstance(v, bool)]
    if nums:
        _schema_version = max(nums)


def _run_migrations(conn) -> None:
    """Run any pending schema migrations."""
    import importlib
    import pkgutil

    cursor = conn.cursor()

    # Get already-applied versions. If the read fails (usually a poisoned
    # transaction from schema-init noise), roll back and retry once — falling
    # through with an empty set means re-attempting every migration ever,
    # which is how a partially-aborted boot re-runs 76 migrations.
    try:
        cursor.execute("SELECT version FROM schema_migrations")
        applied = {row[0] for row in cursor.fetchall()}
    except Exception:
        conn.rollback()
        try:
            cursor.execute("SELECT version FROM schema_migrations")
            applied = {row[0] for row in cursor.fetchall()}
        except Exception:
            conn.rollback()
            applied = set()  # table genuinely absent: first-ever boot

    # Discover and run migration modules
    try:
        from . import migrations as migrations_pkg
    except ImportError:
        return

    for importer, modname, ispkg in pkgutil.iter_modules(migrations_pkg.__path__):
        if not modname.startswith("m"):
            continue
        try:
            mod = importlib.import_module(f".migrations.{modname}", package="backend")
            version = getattr(mod, "MIGRATION_VERSION", None)
            if version is not None and version not in applied:
                print(f"Running migration {modname} (version {version})...")
                wrapper = ConnectionWrapper(conn)
                mod.migrate(wrapper)
                cursor.execute(
                    "INSERT INTO schema_migrations (version) VALUES (%s) ON CONFLICT DO NOTHING",
                    (version,),
                )
                conn.commit()
                applied.add(version)
                print(f"Migration {version} applied successfully.")
        except Exception as e:
            conn.rollback()
            print(f"Migration {modname} failed: {_scrub(str(e))}")
    _note_schema_version(applied)


# How long a request waits for a free connection before failing. psycopg2's
# pool doesn't wait at all: with every connection out it raises PoolError at
# once. The iOS app opens with ~40 parallel requests, so a burst past
# POOL_MAX_CONN failed a few of them outright, and the one that failed inside
# the sign-in check became a 401 that signed the app out (HUD-433).
#
# Under Fly's 5 s health check timeout, so /health can't be starved behind
# sleeping threads. And never on the event loop: a sleep there stops every
# request, including the ones that would give a connection back.
POOL_WAIT_S = 3.0
_POOL_POLL_S = 0.02


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _getconn(pool):
    """pool.getconn(), waiting up to POOL_WAIT_S for a connection to come back
    (in a worker thread; on the event loop it fails at once, as before)."""
    deadline = time.monotonic() + (0.0 if _on_event_loop() else POOL_WAIT_S)
    while True:
        try:
            return pool.getconn()
        except psycopg2.pool.PoolError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(_POOL_POLL_S)


def _pool_for_current_principal() -> tuple[psycopg2.pool.ThreadedConnectionPool, str]:
    """Select the connection pool matching the active db_context principal."""
    default_pool = _get_pool()
    if not _role_pools:
        return default_pool, "owner"
    from .services.db_context import role_for_principal
    role = role_for_principal()
    if role == "owner":
        return (_owner_pool or default_pool), "owner"
    return _role_pools.get(role, default_pool), role


def _probe_connection(conn) -> None:
    """Run a liveness probe, close the cursor, and leave the connection IDLE.

    Running SELECT 1 in a non-autocommit transaction leaves psycopg2 INTRANS
    with HHConnection._hh_thread set to the checkout thread (e.g. FastAPI's
    get_db() generator thread). If a sync route handler then executes on a
    different worker thread, _hh_decide raises PrincipalChanged (HUD-438).
    """
    if hasattr(conn, "autocommit"):
        _rollback_if_needed(conn)
        was = conn.autocommit
        try:
            conn.autocommit = True
            cur = conn.cursor()
            try:
                cur.execute("SELECT 1")
            finally:
                cur.close()
        finally:
            if not getattr(conn, "closed", 0):
                conn.autocommit = was
    else:
        cur = conn.cursor()
        try:
            cur.execute("SELECT 1")
        finally:
            cur.close()
        _rollback_if_needed(conn)


def _rollback_if_needed(conn) -> None:
    """Skip no-op ROLLBACK round-trips when psycopg2 already knows the conn is IDLE."""
    info = getattr(conn, "info", None)
    if info is None or info.transaction_status != psycopg2.extensions.TRANSACTION_STATUS_IDLE:
        conn.rollback()


def get_raw_connection(*, force_liveness: bool = False):
    """Get a raw psycopg2 connection from the pool matching the active principal."""
    pool, _role = _pool_for_current_principal()
    conn = _getconn(pool)
    with _conn_pools_lock:
        last_used = _conn_last_used.pop(id(conn), None)
    needs_probe = (
        force_liveness
        or getattr(conn, "closed", 0) != 0
        or last_used is None
        or (time.monotonic() - last_used) >= _LIVENESS_IDLE_S
    )
    # Verify the connection is still alive when idle past threshold; if not, replace it
    if needs_probe:
        try:
            _probe_connection(conn)
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            try:
                pool.putconn(conn, close=True)
            except Exception:
                pass
            conn = _getconn(pool)
            with _conn_pools_lock:
                _conn_last_used.pop(id(conn), None)
    with _conn_pools_lock:
        _conn_pools[id(conn)] = pool
    return conn


def return_raw_connection(conn):
    """Return a raw connection to the pool it was checked out from."""
    with _conn_pools_lock:
        pool = _conn_pools.pop(id(conn), None)
        _conn_last_used.pop(id(conn), None)
    if pool is None:
        pool = _get_pool()
    try:
        # Reset connection state before returning to pool: the transaction,
        # then everything a session can keep (settings, temp tables, held
        # cursors, session advisory locks), so nothing one caller left
        # reaches the next (HUD-438, security review finding 2).
        _rollback_if_needed(conn)
        from .services.db_context import discard
        discard(conn)
        with _conn_pools_lock:
            _conn_last_used[id(conn)] = time.monotonic()
        pool.putconn(conn)
    except Exception:
        # Connection is bad, remove it from pool
        try:
            pool.putconn(conn, close=True)
        except Exception:
            pass


def _is_connection_drop(conn, exc: BaseException) -> bool:
    """Return True only when an OperationalError indicates a dropped/dead
    connection, never for query-level cancellations (57014 statement_timeout)
    or lock timeouts (55P03)."""
    if getattr(conn, "closed", 0) != 0:
        return True
    pgcode = getattr(exc, "pgcode", None)
    if pgcode is None:
        return True
    return pgcode.startswith("08") or pgcode in ("57P01", "57P02", "57P03")


class PooledConnectionWrapper(ConnectionWrapper):
    """ConnectionWrapper that returns itself to the pool when released."""

    def __init__(self, conn):
        super().__init__(conn)
        self._released = False

    def _reconnect(self):
        """Replace a dead connection with a fresh one from the pool."""
        try:
            self._cursor.close()
        except Exception:
            pass
        return_raw_connection(self._conn)
        self._conn = get_raw_connection(force_liveness=True)
        self._cursor = self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    def execute(self, query: str, params: tuple = None):
        """Execute with automatic reconnect on dropped/stale connections."""
        try:
            return super().execute(query, params)
        except psycopg2.OperationalError as exc:
            if not _is_connection_drop(self._conn, exc):
                raise
            # Connection was closed by the server — reconnect and retry once
            self._reconnect()
            return super().execute(query, params)

    def execute_values(
        self,
        query: str,
        params_list: list,
        *,
        template: str | None = None,
        page_size: int = 500,
        fetch: bool = False,
    ):
        """Execute multi-row VALUES with automatic reconnect on dropped/stale connections."""
        try:
            return super().execute_values(
                query, params_list, template=template, page_size=page_size, fetch=fetch
            )
        except psycopg2.OperationalError as exc:
            if not _is_connection_drop(self._conn, exc):
                raise
            self._reconnect()
            return super().execute_values(
                query, params_list, template=template, page_size=page_size, fetch=fetch
            )

    def release(self):
        """Return this connection to the pool."""
        if not self._released:
            self._released = True
            try:
                self._cursor.close()
            except Exception:
                pass
            return_raw_connection(self._conn)

    def close(self):
        """Alias for release() - returns connection to pool instead of closing."""
        self.release()


def get_db_connection() -> PooledConnectionWrapper:
    """Get a wrapped database connection from the pool."""
    conn = get_raw_connection()
    return PooledConnectionWrapper(conn)


def get_db() -> Generator[PooledConnectionWrapper, None, None]:
    """Generator for database connections - use with FastAPI Depends()."""
    conn = get_db_connection()
    try:
        yield conn
    finally:
        conn.release()


@contextmanager
def get_db_context() -> Generator[PooledConnectionWrapper, None, None]:
    """Context manager for database connections - use with 'with' statements."""
    conn = get_db_connection()
    try:
        yield conn
    finally:
        conn.release()


def get_connection() -> PooledConnectionWrapper:
    """Get a database connection for the current thread.

    Uses thread-local storage to ensure each thread gets its own connection.
    The connection is automatically managed per-thread.
    """
    from .services.db_context import role_for_principal
    want_role = role_for_principal() if _role_pools else "owner"
    # Check if this thread already has a valid connection for the same role
    if hasattr(_thread_local, 'connection') and _thread_local.connection is not None:
        conn = _thread_local.connection
        cached_role = getattr(conn, "_hh_role", "owner")
        if conn._released or cached_role != want_role:
            if not conn._released:
                try:
                    conn.release()
                except Exception:
                    pass
            _thread_local.connection = None
        else:
            # Verify connection is still valid (skip redundant SELECT 1 if used recently)
            try:
                last_used = getattr(conn, "_hh_last_used", 0.0)
                if getattr(conn._conn, "closed", 0) != 0 or (time.monotonic() - last_used) >= _LIVENESS_IDLE_S:
                    conn._cursor.execute("SELECT 1")
                    conn._cursor.fetchone()
                _rollback_if_needed(conn._conn)  # Reset transaction state
                from .services.db_context import discard
                discard(conn._conn)  # and session state (HUD-438)
                conn._hh_last_used = time.monotonic()
                return conn
            except Exception:
                # Connection is dead, get a new one
                try:
                    conn.release()
                except Exception:
                    pass
                _thread_local.connection = None

    # Get a new connection from the pool
    conn = get_db_connection()
    conn._hh_role = role_for_principal() if _role_pools else "owner"
    conn._hh_last_used = time.monotonic()
    _thread_local.connection = conn
    return conn


def release_thread_connection():
    """Release the current thread's connection back to the pool.

    Call this at the end of a request to return the connection.
    """
    if hasattr(_thread_local, 'connection') and _thread_local.connection is not None:
        try:
            _thread_local.connection.release()
        except Exception:
            pass
        _thread_local.connection = None


def is_postgres() -> bool:
    """Check if using PostgreSQL (always True now)."""
    return True


def purge_expired_oauth_states(conn, grace_hours: int = 0) -> int:
    """Delete OAuth states that expired a good while ago. Returns the count.

    States live ten minutes and are consumed on use, but a flow the user
    abandons — closes the tab, denies at the provider, never comes back —
    leaves its row behind forever. Nothing ever swept them, so the table was
    an append-only log of 48 state values going back to May, every one of them
    long dead. Expiry has been enforced on read since the tenancy audit
    (finding 12), so those rows were inert; they were still a list of secrets
    kept for no reason.

    Called on the way in rather than on a schedule: each new state pays for
    the sweep, which needs no scheduler and cannot fall behind.

    `expires_at` was text holding two shapes — some rows naive, some UTC-aware
    — so this needed a day of grace to compare safely. m106 made it a real
    timestamptz, so the comparison is exact and the default grace is zero: an
    expired state is expired. The parameter stays for a caller that wants to
    keep recent rows around while debugging a flow.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(hours=grace_hours)
    try:
        cur = conn.execute("DELETE FROM oauth_states WHERE expires_at < ?", (cutoff,))
        return getattr(getattr(cur, "_cursor", None), "rowcount", 0) or 0
    except Exception:
        # A failed sweep must never be the reason a sign-in cannot start.
        logging.getLogger(__name__).exception("oauth_states: sweep failed")
        return 0
