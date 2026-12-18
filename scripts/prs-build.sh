#!/usr/bin/env bash
# Build the outstanding PRS reference distributions, safely and repeatedly.
#
# The dense psychiatric scores are 12-20 hours of remote tabix each, and a
# an image deploy restarts the app container — so the build WILL be interrupted. That is
# fine as long as two things hold:
#
#   1. Progress survives the restart. The pipeline checkpoints after every
#      chromosome into backend/data/prs_reference/.PGSxxxxxxx.ckpt.json.gz, and
#      this script runs from /data/FullDNA — the persistent volume — so the
#      checkpoints are still there afterwards. Running from /app would put them
#      on the image's ephemeral filesystem and lose everything on restart.
#   2. Something starts it again. Resumable is not the same as resumed. Run
#      this from cron every 15 minutes: the lock below makes a second copy a
#      no-op while one is working, and the first tick after a deploy picks the
#      build back up from its last checkpoint.
#
# Finishing is detected by the pipeline itself — it skips any score whose
# artifact already exists, so once every score is built this exits in seconds.
#
#   Register it (on the server):
#     */15 * * * * /data/FullDNA/scripts/prs-build.sh
#
#   Watch it:
#     tail -f /data/prs-build.log
#
#   Start over on one score:
#     rm /data/FullDNA/backend/data/prs_reference/.PGS000133.ckpt.json.gz

set -uo pipefail

REPO=${PRS_REPO:-/data/FullDNA}
LOG=${PRS_LOG:-/data/prs-build.log}
LOCK=${PRS_LOCK:-/data/prs-build.lock}
PYTHON=${PRS_PYTHON:-python3}   # stdlib-only pipeline; any python3 works

log() { echo "[$(date -u '+%Y-%m-%d %H:%M:%S')] $*" >>"$LOG"; }

# One at a time. flock holds the lock for the life of this script and releases
# it if the process is killed, so a machine restart doesn't leave a stale lock
# that blocks every later tick — which a plain "does the pidfile exist" check
# would have done.
exec 9>"$LOCK"
if ! flock -n 9; then
  exit 0        # already building; nothing to say
fi

if [ ! -d "$REPO" ]; then
  log "FATAL: $REPO does not exist — is this the server, and is the volume mounted?"
  exit 1
fi

if ! command -v tabix >/dev/null 2>&1; then
  log "FATAL: tabix not on PATH; the build reads 1000G by remote range query"
  exit 1
fi

cd "$REPO" || exit 1

log "starting (or resuming) PRS reference build"
"$PYTHON" pipeline/prs_reference.py >>"$LOG" 2>&1
status=$?

if [ $status -eq 0 ]; then
  log "pipeline exited cleanly"
  # Artifacts belong in git; checkpoints do not (they're .gitignored). Left
  # uncommitted they make the tree dirty, and scripts/server-reload.sh refuses
  # to run against a dirty tree — so an unfinished commit here would quietly
  # block the next deploy.
  if [ -n "$(git status --porcelain backend/data/prs_reference)" ]; then
    log "NOTE: new artifacts are uncommitted in backend/data/prs_reference —"
    log "      commit them before the next reload, or server-reload.sh will refuse"
  fi
else
  log "pipeline exited $status — will resume on the next tick"
fi

exit $status
