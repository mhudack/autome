#!/usr/bin/env python3
"""Optimistic habit checkbox toggling & mobile responsiveness tests.

Compiles `src/lib/habits.ts` with esbuild and runs pure unit tests under node
(map/list/summary optimistic updates, range gating, per-key request
serialization, and session-scoped burst/rollback coordination), then verifies
all habit checkbox surfaces and account-switch resets are wired cleanly.

`python frontend/test_habits_optimistic.py`.
"""

import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"
failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def read(rel):
    return (SRC / rel).read_text()


def run_node(script_body):
    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "mod.ts")
        with open(mod, "w") as fh:
            fh.write(read("lib/habits.ts") + "\n" + script_body)
        built = os.path.join(tmp, "mod.js")
        r = subprocess.run(
            [str(ESBUILD), mod, "--bundle", "--platform=node", "--format=cjs",
             f"--outfile={built}", "--log-level=error"],
            capture_output=True, text=True,
        )
        assert r.returncode == 0, r.stderr[-600:]
        res = subprocess.run(["node", built], capture_output=True, text=True)
        assert res.returncode == 0, res.stderr[-600:]
        return json.loads(res.stdout)


def test_optimistic_map_list_summary():
    print("\ntest_optimistic_map_list_summary")
    got = run_node("""
    const baseMap: Record<number, Record<string, number>> = {
      1: { '2026-12-07': 1 },
      2: { '2026-12-08': 1 },
    }
    const checked = applyCompletionToggleToMap(baseMap, 1, '2026-12-08', true, 1, '2026-12-01', '2026-12-08')!
    const unchecked = applyCompletionToggleToMap(checked, 1, '2026-12-08', false, 1, '2026-12-01', '2026-12-08')!
    const outOfRange = applyCompletionToggleToMap(baseMap, 1, '2026-11-01', true, 1, '2026-12-01', '2026-12-08')
    const idempotent = applyCompletionToggleToMap(baseMap, 1, '2026-12-07', true, 1, '2026-12-01', '2026-12-08')

    const baseList = [
      { date: '2026-12-05', count: 1, notes: null },
      { date: '2026-12-08', count: 1, notes: 'note' },
    ]
    const listInserted = applyCompletionToggleToList(baseList, '2026-12-07', true, 1)!
    const listRemoved = applyCompletionToggleToList(listInserted, '2026-12-08', false, 1)!
    const listOut = applyCompletionToggleToList(baseList, '2026-11-01', true, 1, '2026-12-01', '2026-12-08')

    const summary = {
      total_habits: 3,
      active_habits: 3,
      completed_today: 1,
      total_completions_today: 1,
      current_streak_average: 2.0,
      habits_with_streaks: 2,
    }
    const sumInc = applyCompletionToggleToSummary(summary, '2026-12-08', '2026-12-08', 0, 1)!
    const sumDec = applyCompletionToggleToSummary(sumInc, '2026-12-08', '2026-12-08', 1, 0)!
    const sumYesterday = applyCompletionToggleToSummary(summary, '2026-12-07', '2026-12-08', 0, 1)
    const sumFloor = applyCompletionToggleToSummary({ ...summary, completed_today: 0, total_completions_today: 0 }, '2026-12-08', '2026-12-08', 1, 0)!
    const sumCeil = applyCompletionToggleToSummary({ ...summary, completed_today: 3, total_completions_today: 3 }, '2026-12-08', '2026-12-08', 0, 1)!
    const sumMulti = applyCompletionToggleToSummary({ ...summary, completed_today: 1, total_completions_today: 1 }, '2026-12-08', '2026-12-08', 1, 3)!

    console.log(JSON.stringify({
      checkedHasDay: checked[1]['2026-12-08'],
      checkedKeptOtherHabit: checked[2]['2026-12-08'],
      baseUnmutated: baseMap[1]['2026-12-08'] ?? null,
      uncheckedRemoved: '2026-12-08' in unchecked[1],
      outOfRangeSameRef: outOfRange === baseMap,
      idempotentSameRef: idempotent === baseMap,
      listInsertedDates: listInserted.map(x => x.date),
      listRemovedDates: listRemoved.map(x => x.date),
      listOutSameRef: listOut === baseList,
      sumIncDone: sumInc.completed_today,
      sumIncTotal: sumInc.total_completions_today,
      sumDecDone: sumDec.completed_today,
      sumYesterdaySameRef: sumYesterday === summary,
      sumFloorDone: sumFloor.completed_today,
      sumFloorTotal: sumFloor.total_completions_today,
      sumCeilDone: sumCeil.completed_today,
      sumMultiDone: sumMulti.completed_today,
      sumMultiTotal: sumMulti.total_completions_today,
    }))
    """)
    check("checks target habit/date without mutating original",
          got["checkedHasDay"] == 1 and got["checkedKeptOtherHabit"] == 1 and got["baseUnmutated"] is None, got)
    check("unchecks removes date key", got["uncheckedRemoved"] is False, got)
    check("out-of-range and idempotent preserve reference identity",
          got["outOfRangeSameRef"] and got["idempotentSameRef"], got)
    check("list inserts in chronological order and deletes cleanly",
          got["listInsertedDates"] == ["2026-12-05", "2026-12-07", "2026-12-08"]
          and got["listRemovedDates"] == ["2026-12-05", "2026-12-07"]
          and got["listOutSameRef"], got)
    check("summary updates today, clamps [0, active_habits], and tracks multi-count deltas",
          got["sumIncDone"] == 2 and got["sumIncTotal"] == 2
          and got["sumDecDone"] == 1 and got["sumYesterdaySameRef"]
          and got["sumFloorDone"] == 0 and got["sumFloorTotal"] == 0
          and got["sumCeilDone"] == 3
          and got["sumMultiDone"] == 1 and got["sumMultiTotal"] == 3, got)


def test_keyed_serialization():
    print("\ntest_keyed_serialization")
    got = run_node("""
    (async () => {
      const queues = new Map<string, Promise<unknown>>()
      const events: string[] = []
      const delay = (ms: number) => new Promise((r) => setTimeout(r, ms))

      const p1 = serializeKeyedTask(queues, '1:2026-12-08', async () => {
        events.push('1a:start')
        await delay(40)
        events.push('1a:end')
        return 'first'
      })
      const p2 = serializeKeyedTask(queues, '1:2026-12-08', async () => {
        events.push('1b:start')
        await delay(5)
        events.push('1b:end')
        return 'second'
      })
      const pOther = serializeKeyedTask(queues, '2:2026-12-08', async () => {
        events.push('2:start')
        await delay(10)
        events.push('2:end')
        return 'other'
      })

      const results = await Promise.all([p1, p2, pOther])

      const errP = serializeKeyedTask(queues, '3:2026-12-08', async () => {
        throw new Error('boom')
      }).catch((e) => e.message)
      const afterErr = await serializeKeyedTask(queues, '3:2026-12-08', async () => 'recovered')
      const errMsg = await errP

      await delay(5)
      console.log(JSON.stringify({
        events,
        results,
        errMsg,
        afterErr,
        queuesEmpty: queues.size === 0,
      }))
    })()
    """)
    events = got["events"]
    check("same-key tasks strictly serialize (1a ends before 1b starts)",
          events.index("1a:end") < events.index("1b:start"), events)
    check("different-key tasks run concurrently (2 ends before 1a ends)",
          events.index("2:end") < events.index("1a:end"), events)
    check("error in one task does not wedge follow-up tasks and queue cleans up",
          got["errMsg"] == "boom" and got["afterErr"] == "recovered" and got["queuesEmpty"], got)


def test_coordinator_rollback_and_session_reset():
    print("\ntest_coordinator_rollback_and_session_reset")
    got = run_node("""
    (async () => {
      // (a) Offline rapid Check (0 -> 1) then Uncheck (1 -> 0), BOTH fail:
      // must roll back to server baseline 0 (never intermediate optimistic 1).
      const c1 = createHabitToggleCoordinator()
      const ctx1a = c1.begin(1, '2026-12-08', 0, 1)
      const ctx1b = c1.begin(1, '2026-12-08', 1, 0)
      const err1a = c1.onError(ctx1a)
      const set1a = c1.onSettled(ctx1a)
      const err1b = c1.onError(ctx1b)
      const set1b = c1.onSettled(ctx1b)

      // (b) Check (0 -> 1) SUCCEEDS, then Uncheck (1 -> 0) FAILS:
      // must roll back to confirmed baseline 1.
      const c2 = createHabitToggleCoordinator()
      const ctx2a = c2.begin(1, '2026-12-08', 0, 1)
      const ctx2b = c2.begin(1, '2026-12-08', 1, 0)
      c2.onSuccess(ctx2a)
      const set2a = c2.onSettled(ctx2a)
      const err2b = c2.onError(ctx2b)
      const set2b = c2.onSettled(ctx2b)

      // (c) Multi-habit burst accumulates all dirtyHabitIds and flushes once at 0.
      const c3 = createHabitToggleCoordinator()
      const h1 = c3.begin(10, '2026-12-08', 0, 1)
      const h2 = c3.begin(20, '2026-12-08', 0, 1)
      c3.onSuccess(h1)
      const flushMid = c3.onSettled(h1)
      c3.onSuccess(h2)
      const flushEnd = c3.onSettled(h2)

      // (d) Account switch reset() cancels stale session callbacks and queued sends.
      const c4 = createHabitToggleCoordinator()
      const staleCtx = c4.begin(7, '2026-12-08', 0, 1)
      let ranAfterReset = false
      const staleEpoch = c4.epoch
      c4.reset()
      await c4.enqueue('7:2026-12-08', staleEpoch, async () => {
        ranAfterReset = true
        return 'should-not-run'
      })
      const staleErr = c4.onError(staleCtx)
      const staleSettle = c4.onSettled(staleCtx)

      console.log(JSON.stringify({
        err1a, set1a, err1b, set1b,
        set2a, err2b, set2b,
        flushMid, flushEnd,
        ranAfterReset, staleErr, staleSettle,
      }))
    })()
    """)
    check("offline double-tap (0->1->0, both fail) skips v1 rollback and restores baseline 0",
          not got["err1a"]["shouldRollback"]
          and got["set1a"] is None
          and got["err1b"]["shouldRollback"]
          and got["err1b"]["baselineCount"] == 0
          and got["set1b"] == [1], got)
    check("check succeeds then uncheck fails rolls back to confirmed baseline 1",
          got["set2a"] is None
          and got["err2b"]["shouldRollback"]
          and got["err2b"]["baselineCount"] == 1
          and got["set2b"] == [1], got)
    check("multi-habit burst flushes all dirty habit ids once when last settles",
          got["flushMid"] is None and sorted(got["flushEnd"]) == [10, 20], got)
    check("account switch reset() suppresses stale queued work, rollbacks, and invalidations",
          got["ranAfterReset"] is False
          and got["staleErr"]["shouldRollback"] is False
          and got["staleSettle"] is None, got)


def test_mobile_wiring():
    print("\ntest_mobile_wiring")
    hook = read("hooks/useHabits.ts")
    check("useToggleCompletion has synchronous onMutate (not async)",
          "onMutate: ({" in hook and "onMutate: async" not in hook)
    check("useToggleCompletion uses habitToggleCoordinator and freshest cache reader",
          "habitToggleCoordinator" in hook and "dataUpdatedAt" in hook and "onSuccess:" in hook)

    app_qp = read("components/AppQueryProvider.tsx")
    sign_out = read("lib/signOut.ts")
    check("AppQueryProvider and signOut reset habit toggle state on account switch/logout",
          "resetHabitToggleState()" in app_qp and "resetHabitToggleState()" in sign_out)

    habits_page = read("pages/Habits.tsx")
    check("Habits page checkboxes have touch-manipulation and aria-pressed",
          "touch-manipulation" in habits_page and "aria-pressed={isCompleted}" in habits_page)
    check("Habits page gates draggable to fine-pointer desktop devices",
          "SUPPORTS_DESKTOP_DRAG" in habits_page and "draggable={SUPPORTS_DESKTOP_DRAG || undefined}" in habits_page)
    check("HabitAdherenceGraph defers completions updates into memoized HabitAdherenceChart with cv-auto-chart",
          "useDeferredValue(completions)" in habits_page
          and "const HabitAdherenceChart = memo(" in habits_page
          and "cv-auto-chart" in habits_page)

    dashboard = read("pages/Dashboard.tsx")
    check("Dashboard habit checkboxes have touch-manipulation, hit-area expansion, and sm:hover:scale-110",
          "touch-manipulation" in dashboard
          and "after:-inset-y-2" in dashboard
          and "sm:hover:scale-110" in dashboard
          and "aria-pressed={isCompleted}" in dashboard)

    detail = read("pages/HabitDetail.tsx")
    check("HabitDetail toggle button has touch-manipulation, mobile min-h-[36px], guarded error seq, and does not block on isPending",
          "touch-manipulation" in detail
          and "min-h-[36px]" in detail
          and "toggleSeqRef" in detail
          and "disabled={toggleCompletion.isPending}" not in detail)

    css = read("index.css")
    check("index.css provides @supports fallback containment for cv-auto-chart",
          "@supports not (content-visibility: auto)" in css and "contain: layout style paint;" in css)


for t in (
    test_optimistic_map_list_summary,
    test_keyed_serialization,
    test_coordinator_rollback_and_session_reset,
    test_mobile_wiring,
):
    t()
print()
if failures:
    print(f"{len(failures)} failed: {', '.join(failures)}")
    sys.exit(1)
print("all passed")
