#!/bin/bash
# Run a long one-off command on production so a deploy waits for it (HUD-352).
#
#   nohup scripts/prod-job.sh regen-insights python3 scripts/regen-insights.py > /data/insights-regen.log 2>&1 &
#
# Writes $PROD_JOBS_DIR/<name>.pid (default /data/run/jobs) holding this
# wrapper's pid, runs the command, removes the file on exit and passes the
# command's exit status through. /health reports background_busy while any
# pid there is alive (stale pids are ignored, including ones a restart left behind), and ship.sh waits for it
# before a deploy or reload. A restart still kills the job; this is only so
# nobody restarts under it by accident.
set -u
LC_ALL=C
if [ "$#" -lt 2 ]; then
  echo "usage: prod-job.sh <name> <command> [args...]" >&2
  exit 64
fi
name=$1; shift
case "$name" in
  ''|*[!a-z0-9_-]*) echo "prod-job: name must be lowercase letters, digits, - or _" >&2; exit 64 ;;
esac
dir=${PROD_JOBS_DIR:-/data/run/jobs}
mkdir -p "$dir" || exit 1
file="$dir/$name.pid"
child=
trap 'rm -f "$file"' EXIT
# bash holds a trap until its foreground child exits, so run the command in
# the background and wait: a kill reaches the job, not just the wrapper.
trap '[ -n "$child" ] && kill "$child" 2>/dev/null; exit 143' TERM INT HUP
# A pid file whose process is gone, or is no longer a prod-job.sh wrapper
# (a deploy kills it without cleanup and pids restart low), is stale.
if [ -f "$file" ]; then
  old=$(cat "$file" 2>/dev/null)
  if [ -n "$old" ] && tr '\0' ' ' < "/proc/$old/cmdline" 2>/dev/null | grep -q 'prod-job\.sh'; then
    trap - EXIT
    echo "prod-job: $name is already running (pid $old)" >&2
    exit 75
  fi
  rm -f "$file"
fi
# noclobber makes the claim atomic: of two simultaneous starts, one loses.
if ! ( set -C; echo $$ > "$file" ) 2>/dev/null; then
  trap - EXIT
  echo "prod-job: $name is already starting" >&2
  exit 75
fi
"$@" &
child=$!
wait "$child"
