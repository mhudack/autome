#!/usr/bin/env bash
# Cost-per-user retention (HUD-38): usage events deleted after 13 months;
# storage snapshots kept daily for 35 days, then the last of each month,
# deleted after 13 months; rows for deleted accounts removed. Daily:
#
#   25 4 * * * /data/FullDNA/scripts/cost-retention.sh
#
# Registered as a shell job in /data/cron/jobs.json (see sync-crontab.py).
# Asks the app (cron has no DATABASE_URL); the cron token goes to curl on
# stdin, not in its arguments. The answer is counts only.
set -uo pipefail
LOG=${COST_CRON_LOG:-/data/cost-cron.log}
TOKEN_FILE=${COST_CRON_TOKEN:-/data/cron/channel-token}
resp=$(printf 'Authorization: Bearer %s\n' "$(cat "$TOKEN_FILE")" | curl -s -m 110 -X POST -H @- \
  http://127.0.0.1:8001/api/internal/costs/retention 2>&1)
echo "[$(date -u '+%Y-%m-%d %H:%M:%S')] retention: $resp" >>"$LOG"
case "$resp" in
  *'"events_expired"'*|*'"skipped"'*) exit 0 ;;
  *) exit 1 ;;
esac
