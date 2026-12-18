#!/usr/bin/env bash
# The weekly digest (HUD-43). Mondays at 09:00:
#
#   0 9 * * 1 /data/FullDNA/scripts/weekly-digest.sh
#
# Installed by the app itself (backend/services/cron_registry.py,
# REQUIRED_JOBS); docs/recurring.md `cron/weekly-digest`. Each run asks the
# app to email and push each opted-in person their week from their own tracked
# numbers (backend/services/weekly_digest.py). Asks the app because cron has
# none of its environment (no DATABASE_URL, no mail or push keys). The
# endpoint is loopback only and takes the cron channel token, which goes to
# curl on stdin (printf is a shell builtin), never in an argument another
# process can read. Quiet on success.
set -uo pipefail
LOG=${WEEKLY_DIGEST_CRON_LOG:-/data/weekly-digest-cron.log}
TOKEN_FILE=${WEEKLY_DIGEST_CRON_TOKEN:-/data/cron/channel-token}
resp=$(printf 'Authorization: Bearer %s\n' "$(cat "$TOKEN_FILE")" | curl -s -m 120 -X POST -H @- \
  http://127.0.0.1:8001/api/internal/digest/run 2>&1)
case "$resp" in
  *'"ran":true'*|*'"skipped"'*) exit 0 ;;
  *) echo "[$(date -u '+%Y-%m-%d %H:%M:%S')] weekly digest: $resp" >>"$LOG"; exit 1 ;;
esac
