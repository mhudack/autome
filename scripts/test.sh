#!/usr/bin/env bash
#
# Run every test in the repo.
#
# The point of this script is the word *every*. There is no list here to keep
# in step, because a list is what failed: the tests are hand-rolled files with
# their own runners, I picked which ones to run each time, and on 2026-08-20 I
# shipped an unscoped query that `mcp_server/test_tool_scoping.py` was written
# to catch — it just was not in the handful I ran that time. The same week,
# `backend/routers/test_food_alcohol.py` turned out never to have run here at
# all: it imported pytest, which is installed in neither the venv nor the
# image, so it had been failing to start for months while looking like a test
# suite that existed.
#
# So two rules:
#
#   1. Discover, never enumerate. Anything matching test_*.py runs.
#   2. A test that cannot run is a failure, not a skip. An import error, a
#      missing dependency, a crash — all of it is red. That is the specific
#      way the alcohol tests hid.
#
# Exit code is 0 only if everything ran and everything passed.
#
#   ./scripts/test.sh              # everything
#   ./scripts/test.sh backend      # only paths matching "backend"
#   FAST=1 ./scripts/test.sh       # skip the frontend typecheck

set -uo pipefail
cd "$(dirname "$0")/.."

PY="${PY:-.venv/bin/python}"

# The same unreachable database CI uses (.github/workflows/tests.yml), so a
# test that quietly depends on a live one fails here too, not only in CI.
# Unset locally, a module that picks its path by DATABASE_URL took a
# different branch than in CI: run_sql_query's SQLite path passed here while
# CI took the Postgres path and failed, for a day (HUD-83).
export DATABASE_URL="postgresql://unused:unused@127.0.0.1:1/unused"

# Says "you were found by discovery". A test that needs something this
# machine may not have — backend/services/test_sql_reader_rls.py needs
# RLS_TEST_DATABASE_URL, a throwaway Postgres — may report and exit 0 when it
# sees this, and must fail without it. CI runs such a test directly, in its
# own job, without this marker, so there a missing prerequisite is red.
export FULLDNA_TEST_SUITE=1
# Prevent unrelated workout/Oura tests from spawning live LLM brief refreshes
# on boxes where `agy` is installed; dedicated brief tests override this.
export FITNESS_BRIEF_AUTO_REFRESH=0

# A test run is not production, even on the Fly machine (the pre-push hook
# runs this there). The SQL tools refuse their SQLite path unless
# FULLDNA_SQL_ALLOW_SQLITE=1 is set, and refuse it on Fly (FLY_APP_NAME) even
# then (HUD-93, HUD-101). The tests that pin that path need both.
unset FLY_APP_NAME
export FULLDNA_SQL_ALLOW_SQLITE=1

# Run from the pre-push hook, git exports GIT_DIR, GIT_INDEX_FILE and the
# like; any test that runs git on a throwaway repository would then act on
# this one. scripts/test_broker_drift.py did, once (HUD-102): a stray commit
# on the branch and core.bare=true in the shared config. Tests get none of it.
while IFS='=' read -r name _; do
    case "$name" in GIT_*) unset "$name" ;; esac
done < <(env)
[ -x "$PY" ] || PY="python3"

# Snapshot git cleanliness and HEAD tree BEFORE running tests so a commit or
# edit made mid-run can never poison passed-trees with an untested tree.
_START_DIRTY="$(git status --porcelain 2>/dev/null || echo dirty)"
_START_TREE="$(git rev-parse 'HEAD^{tree}' 2>/dev/null || true)"

FILTER="${1:-}"
pass=0; fail=0; failed_names=()

# Files run in parallel: serially the suite took ~10 minutes on a 16-core box,
# almost all of it one Python start-up after another. JOBS overrides the width
# (JOBS=1 is the old serial run). Each file gets its own TMPDIR so two tests'
# scratch files can't meet; files listed in SERIAL (ports, containers, shared
# paths) run on their own after the parallel batch. Output is still printed
# per file, in sorted order, as before.
JOBS="${JOBS:-$(nproc 2>/dev/null || echo 4)}"
[ "$JOBS" -ge 1 ] 2>/dev/null || JOBS=1
SERIAL_RE="${SERIAL_RE:-^$}"
RESULTS="$(mktemp -d)"; trap 'rm -rf "$RESULTS"' EXIT
export PY RESULTS

run_one() {
    local t="$1" key
    key="$(printf '%s' "$t" | tr '/.' '__')"
    local tmp; tmp="$(mktemp -d)"
    TMPDIR="$tmp" "$PY" "$t" > "$RESULTS/$key.out" 2>&1
    echo $? > "$RESULTS/$key.code"
    rm -rf "$tmp"
}
export -f run_one

mapfile -t TESTS < <(find . -name 'test_*.py' -not -path './.venv/*' -not -path './.claude/*' -not -path '*/node_modules/*' | sort)
SELECTED=()
for t in "${TESTS[@]}"; do
    [ -n "$FILTER" ] && [[ "$t" != *"$FILTER"* ]] && continue
    SELECTED+=("$t")
done

# The frontend typecheck runs alongside the Python batch.
TSC_PID=""; HOOKS_PID=""
if [ -z "${FAST:-}" ] && [ -z "$FILTER" ] && [ -d frontend/node_modules ]; then
    (cd frontend && npx tsc --noEmit -p tsconfig.json > "$RESULTS/tsc.out" 2>&1; echo $? > "$RESULTS/tsc.code") &
    TSC_PID=$!
    # Only react-hooks/rules-of-hooks, over frontend/src (HUD-372; see
    # frontend/eslint.config.js). --quiet: errors fail, warnings don't print.
    (cd frontend && npx eslint --quiet src > "$RESULTS/hooks.out" 2>&1; echo $? > "$RESULTS/hooks.code") &
    HOOKS_PID=$!
fi

# Schedule the slowest test files first (longest-processing-time-first) so no
# single file starts at the end of the alphabetical list while cores sit idle.
# Output is still printed in sorted SELECTED order below.
SLOW_FIRST_RE='^\./(scripts/test_ship\.py|fixtures/imports/genome_array/test_import_genome_array\.py|backend/services/test_panel_alleles\.py|backend/test_db_context_lint\.py|backend/test_owner_bindings\.py|backend/routers/test_agy_login\.py|backend/test_single_user\.py|backend/services/test_pdf_sandbox\.py|scripts/test_broker_hardening\.py)$'
if [ ${#SELECTED[@]} -gt 0 ]; then
    {
        printf '%s\n' "${SELECTED[@]}" | grep -Ev "$SERIAL_RE" | grep -E "$SLOW_FIRST_RE" || true
        printf '%s\n' "${SELECTED[@]}" | grep -Ev "$SERIAL_RE" | grep -Ev "$SLOW_FIRST_RE" || true
    } | xargs -r -P "$JOBS" -I{} bash -c 'run_one "$1"' _ {}
    printf '%s\n' "${SELECTED[@]}" | grep -E "$SERIAL_RE" | grep -v '^$' | while IFS= read -r t; do run_one "$t"; done
fi

echo "── Python ─────────────────────────────────────────────────────────────"
for t in "${SELECTED[@]}"; do
    name="${t#./}"
    key="$(printf '%s' "$t" | tr '/.' '__')"
    out="$(cat "$RESULTS/$key.out" 2>/dev/null)"
    code="$(cat "$RESULTS/$key.code" 2>/dev/null || echo 99)"
    # The last line is a summary when the file has one; when it crashed on
    # import there is no summary at all, which is the case worth catching.
    summary="$(printf '%s\n' "$out" | tail -1)"
    if [ "$code" -eq 0 ]; then
        printf "  \033[32mok\033[0m   %-52s %s\n" "$name" "$summary"
        pass=$((pass + 1))
    else
        printf "  \033[31mFAIL\033[0m %-52s exit=%s\n" "$name" "$code"
        printf '%s\n' "$out" | sed 's/^/         /' | tail -15
        fail=$((fail + 1)); failed_names+=("$name")
    fi
done

if [ -n "$TSC_PID" ]; then
    wait "$TSC_PID"
    echo
    echo "── TypeScript ─────────────────────────────────────────────────────────"
    # Twice this week a page shipped with a type error that tsc catches in two
    # seconds: a component imported from the wrong path, and a helper that
    # never existed on the api client.
    if [ "$(cat "$RESULTS/tsc.code" 2>/dev/null || echo 1)" -eq 0 ]; then
        printf "  \033[32mok\033[0m   frontend typecheck\n"
        pass=$((pass + 1))
    else
        cat "$RESULTS/tsc.out"
        printf "  \033[31mFAIL\033[0m frontend typecheck\n"
        fail=$((fail + 1)); failed_names+=("frontend typecheck")
    fi
fi

if [ -n "$HOOKS_PID" ]; then
    wait "$HOOKS_PID"
    echo
    echo "── Rules of hooks ─────────────────────────────────────────────────────"
    # A hook under a condition or after an early return throws "Rendered
    # fewer hooks than expected" only when the data arrives in the wrong order.
    if [ "$(cat "$RESULTS/hooks.code" 2>/dev/null || echo 1)" -eq 0 ]; then
        printf "  \033[32mok\033[0m   react-hooks/rules-of-hooks\n"
        pass=$((pass + 1))
    else
        cat "$RESULTS/hooks.out"
        printf "  \033[31mFAIL\033[0m react-hooks/rules-of-hooks\n"
        fail=$((fail + 1)); failed_names+=("react-hooks/rules-of-hooks")
    fi
fi

echo
if [ $fail -eq 0 ]; then
    printf "\033[32m%d passed\033[0m, 0 failed\n" "$pass"
    # Record a full, clean-tree pass (Python + tsc + rules-of-hooks) keyed by
    # HEAD's git tree SHA in the shared git common dir so .githooks/pre-push
    # and scripts/ship.py can skip re-running test.sh on the exact same tree.
    if [ -z "$FILTER" ] && [ -z "${FAST:-}" ] && [ "$SERIAL_RE" = "^$" ] \
       && [ -n "$TSC_PID" ] && [ -n "$HOOKS_PID" ] \
       && [ -z "$_START_DIRTY" ] \
       && [ -z "$(git status --porcelain 2>/dev/null || echo dirty)" ]; then
        _tree="$(git rev-parse 'HEAD^{tree}' 2>/dev/null || true)"
        _common="$(git rev-parse --git-common-dir 2>/dev/null || true)"
        if [ "$_tree" = "$_START_TREE" ] && [[ "$_tree" =~ ^[0-9a-f]{40}$ ]] && [ -n "$_common" ] && [ -d "$_common" ]; then
            "$PY" - "$_common/passed-trees" "$_tree" <<'PY' 2>/dev/null || true
import fcntl, os, re, stat, sys, tempfile, time
path, tree = sys.argv[1], sys.argv[2]
now = int(time.time())
nofollow = getattr(os, "O_NOFOLLOW", 0)
lock_path = path + ".lock"
fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | nofollow, 0o600)
try:
    fcntl.flock(fd, fcntl.LOCK_EX)
    entries = {}
    try:
        rfd = os.open(path, os.O_RDONLY | nofollow)
    except OSError:
        rfd = None
    if rfd is not None:
        try:
            if stat.S_ISREG(os.fstat(rfd).st_mode):
                with os.fdopen(rfd, "r", encoding="utf-8") as f:
                    rfd = None
                    for line in f:
                        parts = line.strip().split()
                        if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{40}", parts[0]):
                            try:
                                entries[parts[0]] = int(parts[1])
                            except ValueError:
                                pass
        finally:
            if rfd is not None:
                os.close(rfd)
    entries[tree] = now
    # Keep the 50 most recent trees.
    recent = sorted(entries.items(), key=lambda kv: kv[1], reverse=True)[:50]
    tmp_fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".passed-trees.")
    try:
        os.fchmod(tmp_fd, 0o600)
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            for sha, ts in recent:
                f.write(f"{sha} {ts}\n")
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
finally:
    os.close(fd)
PY
        fi
    fi
    exit 0
fi
printf "\033[31m%d failed\033[0m, %d passed\n" "$fail" "$pass"
for n in "${failed_names[@]}"; do echo "    $n"; done
exit 1
