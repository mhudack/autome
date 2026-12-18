#!/usr/bin/env bash
# The daily gratitude prompt (HUD-320). Every minute:
#
#   * * * * * /data/FullDNA/scripts/gratitude-prompts.sh
#
# Installed by the app itself (backend/services/cron_registry.py,
# REQUIRED_JOBS); docs/recurring.md `cron/gratitude-prompts`. Each run asks the
# app to prompt whoever has the journal on and is in their reminder window
# (backend/services/gratitude_prompts.py); a person is prompted at most once a
# local day. Asks the app because cron has none of its environment (no
# DATABASE_URL, no APNs or VAPID keys). The endpoint is loopback only and
# takes the cron channel token, which goes to curl on stdin (printf is a shell
# builtin), never in an argument another process can read. Quiet on success.
set -uo pipefail
LOG=${GRATITUDE_CRON_LOG:-/data/gratitude-cron.log}
TOKEN_FILE=${GRATITUDE_CRON_TOKEN:-/data/cron/channel-token}
resp=$(printf 'Authorization: Bearer %s\n' "$(cat "$TOKEN_FILE")" | curl -s -m 50 -X POST -H @- \
  http://127.0.0.1:8001/api/internal/gratitude/prompts 2>&1)
case "$resp" in
  *'"ran":true'*|*'"skipped"'*) exit 0 ;;
  *) echo "[$(date -u '+%Y-%m-%d %H:%M:%S')] gratitude prompts: $resp" >>"$LOG"; exit 1 ;;
esac
