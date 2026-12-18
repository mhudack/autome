#!/usr/bin/env bash
# Container entrypoint for self-hosted Autome.
#
# Supports two modes with the same image:
#   1. Single-container appliance (default when DATABASE_URL is unset, or
#      AUTOME_EMBEDDED_DB=1): runs PostgreSQL inside this container with data
#      persisted under $DATA_DIR/pgdata, auto-generates persistent secrets under
#      $DATA_DIR/.autome-secrets if unset, and defaults to single-user mode.
#   2. External PostgreSQL (when DATABASE_URL is provided, e.g. docker-compose):
#      connects directly to DATABASE_URL without starting embedded PostgreSQL.
set -euo pipefail

APP_DIR="${APP_DIR:-/app}"
DATA_DIR="${DATA_DIR:-/data}"
PORT="${PORT:-8000}"
PYTHON="$APP_DIR/.venv/bin/python"

mkdir -p "$DATA_DIR/wiki-images" "$DATA_DIR/uploads" "$DATA_DIR/cache"

# Persist auto-generated secrets across container restarts when the user didn't
# supply them via environment variables.
SECRETS_FILE="$DATA_DIR/.autome-secrets"
if [ -f "$SECRETS_FILE" ]; then
    # shellcheck disable=SC1090
    source "$SECRETS_FILE"
fi

gen_hex() {
    "$PYTHON" -c "import secrets; print(secrets.token_hex($1))"
}

SECRETS_UPDATED=0
if [ -z "${JWT_SECRET_KEY:-}" ]; then
    JWT_SECRET_KEY="$(gen_hex 32)"
    SECRETS_UPDATED=1
fi
export JWT_SECRET_KEY

if [ -z "${FULLDNA_SINGLE_USER:-}" ] && [ -z "${GOOGLE_CLIENT_ID:-}" ]; then
    export FULLDNA_SINGLE_USER="true"
fi

if [ "${FULLDNA_SINGLE_USER:-false}" = "true" ]; then
    if [ -z "${FULLDNA_ADMIN_TOKEN:-}" ]; then
        FULLDNA_ADMIN_TOKEN="$(gen_hex 24)"
        SECRETS_UPDATED=1
        echo "=================================================================="
        echo "Autome generated a single-user login token (saved in $SECRETS_FILE):"
        echo "  FULLDNA_ADMIN_TOKEN=$FULLDNA_ADMIN_TOKEN"
        echo "=================================================================="
    fi
    export FULLDNA_ADMIN_TOKEN
    export FULLDNA_OWNER_EMAIL="${FULLDNA_OWNER_EMAIL:-owner@localhost}"
fi

USE_EMBEDDED_DB=0
if [ "${AUTOME_EMBEDDED_DB:-0}" = "1" ] || [ -z "${DATABASE_URL:-}" ]; then
    USE_EMBEDDED_DB=1
    if [ -z "${AUTOME_PG_PASSWORD:-}" ]; then
        AUTOME_PG_PASSWORD="$(gen_hex 24)"
        SECRETS_UPDATED=1
    fi
fi

if [ "$SECRETS_UPDATED" = "1" ]; then
    umask 077
    {
        printf 'JWT_SECRET_KEY=%q\n' "${JWT_SECRET_KEY:-}"
        [ -n "${FULLDNA_ADMIN_TOKEN:-}" ] && printf 'FULLDNA_ADMIN_TOKEN=%q\n' "$FULLDNA_ADMIN_TOKEN"
        [ -n "${AUTOME_PG_PASSWORD:-}" ] && printf 'AUTOME_PG_PASSWORD=%q\n' "$AUTOME_PG_PASSWORD"
    } > "${SECRETS_FILE}.tmp"
    mv "${SECRETS_FILE}.tmp" "$SECRETS_FILE"
fi

PG_BIN=""
PGDATA="$DATA_DIR/pgdata"
PGSOCK="/tmp/pgsock"
PG_STARTED=0

if [ "$USE_EMBEDDED_DB" = "1" ]; then
    PG_BIN="$(ls -d /usr/lib/postgresql/*/bin 2>/dev/null | sort -V | tail -n 1 || true)"
    if [ -z "$PG_BIN" ] || [ ! -x "$PG_BIN/pg_ctl" ]; then
        echo "Error: DATABASE_URL is unset and embedded PostgreSQL binaries were not found." >&2
        exit 1
    fi

    mkdir -p "$PGDATA" "$PGSOCK"
    chmod 700 "$PGDATA" "$PGSOCK"

    if [ ! -f "$PGDATA/PG_VERSION" ]; then
        echo "Initializing embedded PostgreSQL in $PGDATA..."
        PWFILE="$(mktemp)"
        chmod 600 "$PWFILE"
        printf '%s' "$AUTOME_PG_PASSWORD" > "$PWFILE"
        "$PG_BIN/initdb" \
            -D "$PGDATA" \
            -U autome \
            --pwfile="$PWFILE" \
            --encoding=UTF8 \
            --locale=C.UTF-8 \
            --auth-local=trust \
            --auth-host=scram-sha-256 >/dev/null
        rm -f "$PWFILE"

        cat >> "$PGDATA/postgresql.conf" <<EOF

# Single-user Autome appliance defaults
listen_addresses = '127.0.0.1'
port = 5432
unix_socket_directories = '$PGSOCK'
shared_buffers = ${AUTOME_PG_SHARED_BUFFERS:-64MB}
work_mem = 4MB
maintenance_work_mem = 64MB
max_connections = ${AUTOME_PG_MAX_CONNECTIONS:-100}
log_timezone = 'UTC'
timezone = 'UTC'
EOF
    fi

    echo "Starting embedded PostgreSQL..."
    "$PG_BIN/pg_ctl" -D "$PGDATA" -l "$DATA_DIR/postgres.log" -o "-k $PGSOCK" -w start >/dev/null
    PG_STARTED=1

    for _ in $(seq 1 30); do
        if "$PG_BIN/pg_isready" -h "$PGSOCK" -U autome >/dev/null 2>&1; then
            break
        fi
        sleep 0.5
    done

    if ! "$PG_BIN/psql" -h "$PGSOCK" -U autome -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='autome'" | grep -q 1; then
        "$PG_BIN/createdb" -h "$PGSOCK" -U autome autome
    fi
    "$PG_BIN/psql" -h "$PGSOCK" -U autome -d autome -c "CREATE EXTENSION IF NOT EXISTS pg_trgm;" >/dev/null

    export DATABASE_URL="postgresql://autome:${AUTOME_PG_PASSWORD}@127.0.0.1:5432/autome"
    export FRONTEND_URL="${FRONTEND_URL:-http://localhost:${PORT}}"
    export HH_DB_POOL_MAX="${HH_DB_POOL_MAX:-8}"
    WORKERS="${UVICORN_WORKERS:-1}"
else
    WORKERS="${UVICORN_WORKERS:-2}"
fi

WORKER_PID=""
UVICORN_PID=""

cleanup() {
    trap - TERM INT EXIT
    if [ -n "$UVICORN_PID" ] && kill -0 "$UVICORN_PID" 2>/dev/null; then
        kill -TERM "$UVICORN_PID" 2>/dev/null || true
        wait "$UVICORN_PID" 2>/dev/null || true
    fi
    if [ -n "$WORKER_PID" ] && kill -0 "$WORKER_PID" 2>/dev/null; then
        kill -TERM "$WORKER_PID" 2>/dev/null || true
        wait "$WORKER_PID" 2>/dev/null || true
    fi
    if [ "$PG_STARTED" = "1" ] && [ -n "$PG_BIN" ]; then
        echo "Stopping embedded PostgreSQL..."
        "$PG_BIN/pg_ctl" -D "$PGDATA" -m fast -w stop >/dev/null 2>&1 || true
    fi
}
trap cleanup TERM INT EXIT

# Optional background import worker (set AUTOME_IMPORT_WORKER=0 to disable)
if [ "${AUTOME_IMPORT_WORKER:-1}" != "0" ]; then
    (
        while true; do
            "$PYTHON" -m backend.workers.import_worker || true
            sleep 5
        done
    ) &
    WORKER_PID=$!
fi

"$APP_DIR/.venv/bin/uvicorn" backend.main:app \
    --host 0.0.0.0 \
    --port "$PORT" \
    --workers "$WORKERS" \
    --proxy-headers &
UVICORN_PID=$!

set +e
wait "$UVICORN_PID"
STATUS=$?
exit "$STATUS"
