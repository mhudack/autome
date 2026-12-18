#!/usr/bin/env bash
# Regenerate the life insights and narrative, once a day.
#
#   0 4 * * * /data/FullDNA/scripts/life-insights-daily.sh
#
# Runs at 04:00 London (CRON_TZ in the generated crontab, so it holds across the BST/GMT
# change), so the narrative is ready before anyone is up (HUD-247). It works
# from the previous day's data: the morning weigh-in and the night's sleep
# sync land after it, and the next day's run picks them up. Moved from 06:30
# by services/cron_registry.py RESCHEDULED_JOBS. Logs to /data/life-insights-daily.log — /data, not
# /tmp, because a machine restart wipes /tmp and takes the log of the run you
# wanted to read with it.
#
# WHY IT BOUNCES THE SESSION FIRST
#
# Generation is six prompts through the one persistent Claude Code session,
# and that session keeps everything it is sent. Three DNA regens in a day once
# saturated it — progressive slowdown, then nothing worked. A daily job is
# that problem on a schedule, so this restarts Claude first and waits for the
# channel to answer again. start.sh supervises Claude (PID 1 is a relaunch
# loop), so killing the claude process itself brings a fresh session back in
# about five seconds.
#
# Kill the claude process, NOT the claude-launch wrapper: killing the wrapper
# orphans claude, which keeps holding the channel port while the supervisor
# starts a second one.

set -uo pipefail

REPO=${LIFE_REPO:-/data/FullDNA}
LOG=${LIFE_LOG:-/data/life-insights-daily.log}
LOCK=${LIFE_LOCK:-/data/life-insights-daily.lock}
PYTHON=${LIFE_PYTHON:-/app/.venv/bin/python3}
USER_EMAIL="${LIFE_USER_EMAIL:?Set LIFE_USER_EMAIL}"
BOUNCE=${LIFE_BOUNCE:-1}

log() { echo "[$(date -u '+%Y-%m-%d %H:%M:%S')] $*" >>"$LOG"; }

# One at a time, and a stale lock can't outlive a restart.
exec 9>"$LOCK"
if ! flock -n 9; then
  log "another run holds the lock; skipping"
  exit 0
fi

cd "$REPO" || { log "FATAL: $REPO missing"; exit 1; }

if [ "$BOUNCE" = "1" ]; then
  log "bouncing the Claude session for a clean context"
  # Match the session wherever its flags sit: claude-launch.exp puts --model
  # first, so 'claude --dangerously-skip' matched nothing (HUD-550).
  # Same string as SESSION_PKILL_PATTERN in backend/services/claude_channel.py.
  pkill -f '^claude .*--dangerously-skip-permissions' >/dev/null 2>&1 \
    || log "bounce matched no process; the session was not restarted"
  # Wait for the supervisor to bring it back and the channel to answer.
  for _ in $(seq 1 30); do
    sleep 2
    code=$(curl -s -o /dev/null -w '%{http_code}' -m 3 -X POST \
             http://127.0.0.1:9877/ask 2>/dev/null || echo 000)
    # 401 means the listener is up and refusing an unauthenticated probe,
    # which is exactly what a healthy channel does.
    if [ "$code" = "401" ] || [ "$code" = "400" ]; then
      log "channel back after bounce"
      break
    fi
  done
fi

log "starting generation"
# Ask the app to start the run rather than starting Python here: cron has
# none of the app's environment (no DATABASE_URL), which killed this job on
# every run from Sep 20 to Oct 9 2026. The app starts it as its own process
# (services/life_insights._spawn_generation) and the run row tracks it; this
# script's job ends once it has started.
TOKEN_FILE=${LIFE_CRON_TOKEN:-/data/cron/channel-token}
resp=$(curl -s -m 30 -X POST \
  -H "Authorization: Bearer $(cat "$TOKEN_FILE")" \
  "http://127.0.0.1:8001/api/insights/life/daily?email=$USER_EMAIL" 2>&1)
status=$?
log "app answered: $resp"
case "$resp" in
  *'"started":true'*) log "generation started" ;;
  *'"started":false'*) log "a generation is already running; left it alone" ;;
  *) log "FAILED to start (curl exit $status)"; status=1 ;;
esac

tail -n 5000 "$LOG" > "$LOG.tmp" 2>/dev/null && mv "$LOG.tmp" "$LOG"
exit $status
