#!/usr/bin/env bash
# Send what's due in the email outbox (HUD-55). Every minute:
#
#   * * * * * /data/FullDNA/scripts/email-dispatch.sh
#
# Registered as a shell job in /data/cron/jobs.json (see sync-crontab.py).
# Mail normally goes out the moment its transaction commits (the post-commit
# kick); this run catches retries, backoffs and anything a kick missed.
#
# It asks the app rather than running Python: cron has none of the app's
# environment (no DATABASE_URL, no Cloudflare token). The endpoint is loopback
# only and takes the cron channel token, which goes to curl on stdin (printf
# is a shell builtin), never in an argument another process can read.
# Quiet on success; logs to /data so a restart doesn't take the log with it.
set -uo pipefail
LOG=${EMAIL_CRON_LOG:-/data/email-cron.log}
TOKEN_FILE=${EMAIL_CRON_TOKEN:-/data/cron/channel-token}
resp=$(printf 'Authorization: Bearer %s\n' "$(cat "$TOKEN_FILE")" | curl -s -m 20 -X POST -H @- \
  http://127.0.0.1:8001/api/internal/email/dispatch 2>&1)
case "$resp" in
  *'"kicked":true'*) exit 0 ;;
  *) echo "[$(date -u '+%Y-%m-%d %H:%M:%S')] dispatch: $resp" >>"$LOG"; exit 1 ;;
esac
