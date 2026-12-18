#!/usr/bin/env bash
# Cost per user (HUD-38): measure each person's storage once a day, for the
# operator cost dashboard (/admin/costs). Daily:
#
#   45 4 * * * /data/FullDNA/scripts/cost-snapshot.sh
#
# Registered as a shell job in /data/cron/jobs.json (see sync-crontab.py).
# Asks the app (cron has no DATABASE_URL); the cron token goes to curl on
# stdin, not in its arguments. The app starts the measurement in the
# background and answers at once; the result goes to the app's log.
set -uo pipefail
LOG=${COST_CRON_LOG:-/data/cost-cron.log}
TOKEN_FILE=${COST_CRON_TOKEN:-/data/cron/channel-token}
resp=$(printf 'Authorization: Bearer %s\n' "$(cat "$TOKEN_FILE")" | curl -s -m 30 -X POST -H @- \
  http://127.0.0.1:8001/api/internal/costs/snapshot 2>&1)
echo "[$(date -u '+%Y-%m-%d %H:%M:%S')] snapshot: $resp" >>"$LOG"
case "$resp" in
  *'"started"'*) exit 0 ;;
  *) exit 1 ;;
esac
