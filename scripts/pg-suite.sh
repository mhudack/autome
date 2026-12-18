#!/usr/bin/env bash
#
# The tests that need a real Postgres, run here instead of only in CI (HUD-280).
#
#   scripts/pg-suite.sh
#
# Discovers every test_*.py that reads a *_TEST_DATABASE_URL (rather than a
# list, which is what failed for test.sh) and runs each against its own fresh
# Postgres in Docker, bound to 127.0.0.1 and removed afterwards. Each file
# gets a new cluster because some refuse one holding other databases, and the
# bootstrap test needs an empty one. The files run in parallel: one after
# another took 9 minutes, inside ship.py's deploy lock.
#
# ship.py runs this after ./scripts/test.sh on the merge result, so these
# tests gate a ship even when GitHub Actions has no minutes left (it refused
# every job from Oct 14 2026, and these tests ran nowhere for three days).
# No Docker is a failure, not a skip, and so is a test that exits 0 without
# running: one that says "needs X_TEST_DATABASE_URL", or prints no "ok" line.
# scripts/test_pg_suite.py tests this script.
set -uo pipefail

cd "$(dirname "$(readlink -f "$0")")/.."
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3
DOCKER=${PG_SUITE_DOCKER:-docker}
# The same image CI uses (.github/workflows/tests.yml), pinned: the RLS proof
# shouldn't depend on what a moving tag points at on the day of a ship.
IMAGE=postgres:16@sha256:ca0bd484cb98bf4b24eb1010e73fb3fcbd6714d240fbc1a10eea5b7dbecb641d
LABEL=fulldna.pg-suite=1

# As in test.sh: no git variables from a hook (HUD-102), and never Fly's.
while IFS='=' read -r name _; do
  case "$name" in GIT_*) unset "$name" ;; esac
done < <(env)
unset FLY_APP_NAME

if ! "$DOCKER" info >/dev/null 2>&1; then
  echo "pg-suite: FAIL: Docker is not available, so the Postgres tests can't run"
  exit 1
fi

# A run that was killed (ship's timeout sends SIGKILL, so no trap runs) leaves
# its containers up; the next run removes any over two hours old.
cutoff=$(( $(date +%s) - 7200 ))
for id in $("$DOCKER" ps -aq --filter "label=$LABEL" 2>/dev/null); do
  created=$("$DOCKER" inspect -f '{{.Created}}' "$id" 2>/dev/null) || continue
  ts=$(date -d "$created" +%s 2>/dev/null) || continue
  [ "$ts" -lt "$cutoff" ] && "$DOCKER" rm -f -v "$id" >/dev/null 2>&1
done

mapfile -t files < <(git ls-files -- 'test_*.py' '*/test_*.py' | xargs -r grep -l -- '_TEST_DATABASE_URL' | sort)
if [ "${#files[@]}" -eq 0 ]; then
  echo "pg-suite: FAIL: found no Postgres tests; discovery is broken"
  exit 1
fi

out_dir=$(mktemp -d)
names=()
cleanup() {
  for n in "${names[@]}"; do "$DOCKER" rm -f -v "$n" >/dev/null 2>&1 || true; done
  rm -rf "$out_dir"
}
trap cleanup EXIT

# One file against its own cluster; writes its output and exit code.
# Docker picks the host port: a fixed range overlapped the box's ephemeral
# ports (32768-60999), so an outbound connection could already hold the one
# chosen and the test failed as "couldn't start Postgres" (HUD-348).
run_one() {
  local i=$1 f=$2 name=$3 log="$out_dir/$1.log" port
  # The data directory is tmpfs, so a cluster leaves nothing on disk. With an
  # anonymous volume, every `rm -f` without -v left one behind: 2,358 of them,
  # 290 GB, filled the dev box by Oct 21 (HUD-380).
  # Throwaway test clusters disable durability overhead (fsync/initdb sync)
  # for speed without changing SQL, schema, or RLS behavior.
  if ! "$DOCKER" run -d --rm --label "$LABEL" --name "$name" -e POSTGRES_PASSWORD=pg-suite \
      -e POSTGRES_INITDB_ARGS=--no-sync \
      --mount type=tmpfs,destination=/var/lib/postgresql/data,tmpfs-size=4g \
      -p "127.0.0.1::5432" "$IMAGE" \
      -c fsync=off -c synchronous_commit=off -c full_page_writes=off \
      -c checkpoint_timeout=1h -c max_wal_size=2GB >/dev/null 2>"$log"; then
    echo "couldn't start Postgres" >>"$log"; echo 1 >"$out_dir/$i.rc"; return
  fi
  port=$("$DOCKER" port "$name" 5432/tcp 2>>"$log" | head -1)
  port=${port##*:}
  case "$port" in
    ''|*[!0-9]*) echo "couldn't read Postgres's host port" >>"$log"; echo 1 >"$out_dir/$i.rc"
      "$DOCKER" rm -f -v "$name" >/dev/null 2>&1 || true; return ;;
  esac
  local ready= _
  for _ in $(seq 300); do
    # pg_isready passes during the image's init restart; a query over TCP
    # only works once the real server is up.
    if "$DOCKER" exec "$name" psql -U postgres -h 127.0.0.1 -c 'select 1' >/dev/null 2>&1; then ready=1; break; fi
    sleep 0.2
  done
  if [ -z "$ready" ]; then
    echo "Postgres never came up" >>"$log"; echo 1 >"$out_dir/$i.rc"
    "$DOCKER" rm -f -v "$name" >/dev/null 2>&1 || true; return
  fi
  local url="postgresql://postgres:pg-suite@127.0.0.1:$port/postgres" vars=() v
  # Every *_TEST_DATABASE_URL the file names points at this cluster; the
  # ambient DATABASE_URL is CI's unreachable one, as in the suite.
  for v in $(grep -o '[A-Z0-9_]*_TEST_DATABASE_URL' "$f" | sort -u); do vars+=("$v=$url"); done
  env -u FULLDNA_TEST_SUITE "${vars[@]}" DATABASE_URL=postgresql://unused:unused@127.0.0.1:1/unused \
    FITNESS_BRIEF_AUTO_REFRESH=0 \
    timeout -k 30 900 "$PY" "$f" >>"$log" 2>&1
  echo $? >"$out_dir/$i.rc"
  # Reclaim container & tmpfs memory immediately so bounded worker waves don't stack RAM.
  "$DOCKER" rm -f -v "$name" >/dev/null 2>&1 || true
}

# Bound concurrent Postgres containers to CPU count (starting 42 initdbs at once
# thrashes a 10-core box) and launch the heaviest tests first so no slow file
# becomes a long tail. Output is still printed in sorted `files` order below.
MAX_JOBS="${PG_SUITE_JOBS:-$(nproc 2>/dev/null || echo 8)}"
[ "$MAX_JOBS" -ge 1 ] 2>/dev/null || MAX_JOBS=4
HEAVY_RE='^(backend/test_two_user_isolation_pg\.py|backend/test_app_rls_pg\.py|backend/services/test_bundle_depth_pg\.py|backend/test_role_coverage_pg\.py|backend/test_fresh_database_bootstrap\.py|backend/services/test_sql_reader_rls\.py|backend/services/test_genome_load_rollback_pg\.py|backend/test_boot_upkeep_pg\.py)$'
order=()
for i in "${!files[@]}"; do
  [[ "${files[$i]}" =~ $HEAVY_RE ]] && order+=("$i")
done
for i in "${!files[@]}"; do
  [[ "${files[$i]}" =~ $HEAVY_RE ]] || order+=("$i")
done

pids=()
for i in "${order[@]}"; do
  while [ "$(jobs -rp | wc -l)" -ge "$MAX_JOBS" ]; do
    wait -n 2>/dev/null || sleep 0.1
  done
  name="pg-suite-$$-$i"; names+=("$name")
  run_one "$i" "${files[$i]}" "$name" &
  pids+=($!)
done
wait "${pids[@]}"

failed=()
for i in "${!files[@]}"; do
  f=${files[$i]} log="$out_dir/$i.log" why=
  if [ "$(cat "$out_dir/$i.rc" 2>/dev/null)" != 0 ]; then
    # Every FAIL line (a flaky check's name is lost if only the tail is kept,
    # HUD-387), then other matches, then the log's end: a timeout or a crash
    # names itself there and not in a FAIL line (HUD-351).
    # The looser match is only for a crash with no FAIL line: with one, it
    # drags in the logged errors a test provokes on purpose ("failed: must be
    # owner of function" from test_sql_reader_rls.py), which read as the cause
    # of a failure that was somewhere else (HUD-378).
    why=$(grep -E 'FAIL' "$log" | head -40
          grep -qE 'FAIL' "$log" || grep -E 'Error|failed|Postgres' "$log" | head -5
          echo "(exit $(cat "$out_dir/$i.rc" 2>/dev/null); last lines:)"; tail -n 15 "$log")
  elif grep -qE 'needs [A-Z0-9_]*_TEST_DATABASE_URL' "$log"; then
    why="exited 0 but skipped: $(grep -m1 -E 'needs [A-Z0-9_]*_TEST_DATABASE_URL' "$log")"
  elif ! grep -qE '^[[:space:]]*ok\b' "$log"; then
    why="exited 0 but printed no \"ok\" line, so nothing ran"
  else
    echo "ok    $f"; continue
  fi
  echo "FAIL  $f"; echo "$why" | sed 's/^/      /'
  failed+=("$f")
done

if [ "${#failed[@]}" -gt 0 ]; then
  echo "pg-suite: ${#failed[@]} of ${#files[@]} Postgres tests failed: ${failed[*]}"
  exit 1
fi
echo "pg-suite: all ${#files[@]} Postgres tests passed"
