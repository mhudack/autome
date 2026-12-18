#!/usr/bin/env bash
# Wake one agent job through the cron channel (HUD-257).
#
#   /data/FullDNA/scripts/cron-trigger.sh <job uuid>
#
# sync-crontab.py writes one of these per prompt job into /etc/cron.d/,
# which cron needs world-readable (0644). The cron line used to carry the
# channel's bearer token itself, so every uid on the machine could read it
# and start agent turns in the operator's session. Now the token stays in
# its 0600 file and goes to curl on stdin (printf is a shell builtin), never
# in the crontab or in an argument another process can read.
# Failures go to a log on the volume: cron mails stderr, and nothing reads it.
set -uo pipefail
TOKEN_FILE=${CRON_CHANNEL_TOKEN_FILE:-/data/cron/channel-token}
PORT=${CRON_CHANNEL_PORT:-9876}
LOG=${CRON_TRIGGER_LOG:-/data/cron-trigger.log}
job=${1:-}
fail() { echo "[$(date -u '+%Y-%m-%d %H:%M:%S')] cron-trigger: $*" >>"$LOG"; echo "cron-trigger: $*" >&2; }
# A UUID and nothing else: it is the only input, and it lands in the body.
if ! [[ "$job" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; then
  fail "not a job id"
  exit 2
fi
[ -s "$TOKEN_FILE" ] || { fail "no token file, job $job not triggered"; exit 1; }
code=$(printf 'Authorization: Bearer %s\n' "$(cat "$TOKEN_FILE")" | curl -s -m 30 -o /dev/null \
  -w '%{http_code}' -H @- -H 'Content-Type: application/json' \
  -d "{\"job_id\": \"$job\"}" "http://127.0.0.1:$PORT/trigger")
case "$code" in
  2??) exit 0 ;;
  *) fail "job $job: HTTP ${code:-none}"; exit 1 ;;
esac
