#!/usr/bin/env bash
# Pull delivery events (bounces, complaints, deliveries) from the Cloudflare
# queue into email_events (HUD-55). Every five minutes:
#
#   */5 * * * * /data/FullDNA/scripts/email-events.sh
#
# Registered as a shell job in /data/cron/jobs.json (see sync-crontab.py).
# Asks the app, which holds the Cloudflare token: cron has no environment.
# The app commits before it acks, so a failed run loses nothing; the batch
# comes back after its visibility timeout. The cron token goes to curl on
# stdin, not in its arguments.
set -uo pipefail
LOG=${EMAIL_CRON_LOG:-/data/email-cron.log}
TOKEN_FILE=${EMAIL_CRON_TOKEN:-/data/cron/channel-token}
resp=$(printf 'Authorization: Bearer %s\n' "$(cat "$TOKEN_FILE")" | curl -s -m 110 -X POST -H @- \
  http://127.0.0.1:8001/api/internal/email/events 2>&1)
echo "[$(date -u '+%Y-%m-%d %H:%M:%S')] events: $resp" >>"$LOG"
tail -n 5000 "$LOG" > "$LOG.tmp" 2>/dev/null && mv "$LOG.tmp" "$LOG"
case "$resp" in
  *'"pulled"'*|*'"skipped"'*) exit 0 ;;
  *) exit 1 ;;
esac
