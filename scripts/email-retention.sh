#!/usr/bin/env bash
# Email retention (HUD-55): clear message bodies 30 days after a final
# status, delete outbox rows after 13 months, reduce event payloads after 90
# days, drop expired suppressions. Daily:
#
#   15 4 * * * /data/FullDNA/scripts/email-retention.sh
#
# Registered as a shell job in /data/cron/jobs.json (see sync-crontab.py).
# Asks the app (cron has no DATABASE_URL); the cron token goes to curl on
# stdin, not in its arguments. The answer is counts only.
set -uo pipefail
LOG=${EMAIL_CRON_LOG:-/data/email-cron.log}
TOKEN_FILE=${EMAIL_CRON_TOKEN:-/data/cron/channel-token}
resp=$(printf 'Authorization: Bearer %s\n' "$(cat "$TOKEN_FILE")" | curl -s -m 110 -X POST -H @- \
  http://127.0.0.1:8001/api/internal/email/retention 2>&1)
echo "[$(date -u '+%Y-%m-%d %H:%M:%S')] retention: $resp" >>"$LOG"
case "$resp" in
  *'"bodies_cleared"'*|*'"skipped"'*) exit 0 ;;
  *) exit 1 ;;
esac
