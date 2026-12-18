#!/usr/bin/env bash
#
# Screenshot the web app's public pages and the demo at 375x812 and 1280x800,
# light and dark (HUD-228). Local only: builds frontend/dist, serves it with
# the demo API from fixtures (scripts/screenshot_server.py), and never talks
# to production or uses any credential.
#
#   scripts/screenshot.sh [--signed-in] [out-dir] [route ...]
#   SHOT_NO_BUILD=1     reuse the existing frontend/dist
#   SHOT_DRIVER=questionnaire_e2e.mjs   run another driver in scripts/ against
#                       the signed-in app (--signed-in only)
#   SHOT_VIEWPORTS=375x812   SHOT_SCHEMES=dark   narrow the matrix
#   SHOT_CHROME=/usr/bin/google-chrome-stable   use an installed Chrome
#
# Needs Playwright in ~/.local/share/autome-shots, and for
# --signed-in, Docker.
#
# --signed-in shoots the pages behind sign-in (dashboard, habits, mood,
# supplements, body comp, food, workouts, GLP-1, ...). It starts a throwaway
# postgres:16 container on loopback, migrates it, seeds the demo's synthetic
# person (scripts/screenshot_seed.py), runs the real backend against it with
# a scrubbed environment (env -i: no ambient secret reaches it) and a fresh
# random JWT secret, mints that person a session cookie offline with the
# app's token manager, and turns GLP-1 tracking on through the app's API.
# There is no sign-in endpoint for this; nothing it adds exists in
# production. The container and the backend are removed on exit.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SIGNED_IN=""
if [ "${1:-}" = "--signed-in" ]; then SIGNED_IN=1; shift; fi
OUT="${1:-${TMPDIR:-/tmp}/autome-shots}"
shift || true
PORT="${SHOT_PORT:-4318}"

PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || PY="$(git -C "$ROOT" worktree list | head -1 | cut -d' ' -f1)/.venv/bin/python"

if [ -z "${SHOT_NO_BUILD:-}" ]; then
    (cd "$ROOT/frontend" && npx vite build --logLevel warn)
fi

if [ -z "$SIGNED_IN" ]; then
    "$PY" "$ROOT/scripts/screenshot_server.py" "$PORT" &
    SERVER=$!
    trap 'kill $SERVER 2>/dev/null || true' EXIT
    for _ in $(seq 50); do
        curl -sf "http://127.0.0.1:$PORT/" >/dev/null && break
        sleep 0.2
    done
    node "$ROOT/scripts/screenshot.mjs" "http://127.0.0.1:$PORT" "$OUT" "$@"
    echo "Screenshots in $OUT"
    exit 0
fi

PORT="${SHOT_PORT:-4319}"
PG_PORT="${SHOT_PG_PORT:-55450}"
PG="autome-shots-pg-$$"
SERVER=""
cleanup() {
    [ -n "$SERVER" ] && kill "$SERVER" 2>/dev/null || true
    docker stop "$PG" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker run -d --rm --name "$PG" -e POSTGRES_PASSWORD=pw -p "127.0.0.1:$PG_PORT:5432" postgres:16 >/dev/null
for _ in $(seq 60); do
    docker exec "$PG" pg_isready -U postgres -h 127.0.0.1 -q 2>/dev/null && break
    sleep 1
done
docker exec "$PG" psql -q -U postgres -h 127.0.0.1 \
    -c "CREATE ROLE hh_shots LOGIN CREATEROLE NOSUPERUSER PASSWORD 'hh-shots'" \
    -c "CREATE DATABASE hh_shots OWNER hh_shots"

# Everything the app and the seed see, and nothing else from this shell.
JWT="$(openssl rand -hex 32)"
LOCAL_ENV=(env -i "PATH=$PATH" "HOME=$HOME" "TZ=Europe/London"
    "DATABASE_URL=postgresql://hh_shots:hh-shots@127.0.0.1:$PG_PORT/hh_shots"
    "SEED_ADMIN_URL=postgresql://postgres:pw@127.0.0.1:$PG_PORT/postgres"
    "JWT_SECRET_KEY=$JWT" "EMAIL_PROVIDER=stdout"
    "FRONTEND_DIST_DIR=$ROOT/frontend/dist" "FRONTEND_URL=http://127.0.0.1:$PORT")

echo "Seeding the demo person (migrations take about 30s)"
"${LOCAL_ENV[@]}" "$PY" "$ROOT/scripts/screenshot_seed.py" db | tail -1
LOG="$(mktemp)"
(cd "$ROOT" && exec "${LOCAL_ENV[@]}" "$(dirname "$PY")/uvicorn" backend.main:app \
    --host 127.0.0.1 --port "$PORT" --log-level warning) >"$LOG" 2>&1 &
SERVER=$!
for _ in $(seq 120); do
    curl -sf "http://127.0.0.1:$PORT/health" >/dev/null && break
    sleep 1
done
curl -sf "http://127.0.0.1:$PORT/health" >/dev/null || { cat "$LOG"; exit 1; }
COOKIE="$("${LOCAL_ENV[@]}" "$PY" "$ROOT/scripts/screenshot_seed.py" cookie | tail -1)"
"${LOCAL_ENV[@]}" "SHOT_COOKIE=$COOKIE" "$PY" "$ROOT/scripts/screenshot_seed.py" api "http://127.0.0.1:$PORT"

SHOT_COOKIE="$COOKIE" node "$ROOT/scripts/${SHOT_DRIVER:-screenshot.mjs}" "http://127.0.0.1:$PORT" "$OUT" "$@"
echo "Output in $OUT"
