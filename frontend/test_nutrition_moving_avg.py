#!/usr/bin/env python3
"""HUD-530: 14-day moving averages on nutrition graphs.

Executes the actual TypeScript moving-average helper (`src/lib/nutritionMovingAvg.ts`)
under node via esbuild to verify:
  - lookback fetch sizing (displayDays + 13) and visible-window slicing
  - zero left-edge truncation when 43 days warm up a 30-day chart
  - exact 14-day trailing calendar math (including sparse/missing dates)
  - unfinished-today exclusion (today emits null and never drags the average)
  - missing/unlogged day handling & 7-of-14 minimum valid-day guard
  - segmented SVG path breaks across null gaps
Plus static assertions verifying wiring across CaltrackPanel, BiometricsAndBody,
DemoOverview/DemoOverviewCharts, DeficitSurplusChart, and THEME.md.

Run: `python frontend/test_nutrition_moving_avg.py`.
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
REPO = FRONTEND.parent
SRC = FRONTEND / "src"

failures: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def run_js(body: str):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    with tempfile.TemporaryDirectory() as d:
        mod = Path(d) / "nutritionMovingAvg.mjs"
        subprocess.run(
            [
                str(esbuild),
                str(SRC / "lib/nutritionMovingAvg.ts"),
                "--bundle",
                "--format=esm",
                "--platform=node",
                "--log-level=error",
                f"--outfile={mod}",
            ],
            check=True,
            cwd=FRONTEND,
        )
        runner = Path(d) / "run.mjs"
        runner.write_text(f"import * as m from {json.dumps(str(mod))};\n{body}", encoding="utf-8")
        out = subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def test_lookback_and_slicing() -> None:
    r = run_js(
        """
        const arr = Array.from({ length: 43 }, (_, i) => i + 1);
        console.log(JSON.stringify({
          window: m.NUTRITION_MA_WINDOW,
          minDays: m.NUTRITION_MA_MIN_DAYS,
          lookback: m.NUTRITION_MA_LOOKBACK,
          fetch30: m.nutritionFetchDays(30),
          fetch14: m.nutritionFetchDays(14),
          slicedLen: m.sliceVisibleNutritionDays(arr, 30).length,
          slicedFirst: m.sliceVisibleNutritionDays(arr, 30)[0],
          slicedLast: m.sliceVisibleNutritionDays(arr, 30)[29],
          shortSlice: m.sliceVisibleNutritionDays([1, 2, 3], 30),
          zeroSlice: m.sliceVisibleNutritionDays(arr, 0),
        }));
        """
    )
    check("constants match 14d window, 7d min, 13d lookback",
          r["window"] == 14 and r["minDays"] == 7 and r["lookback"] == 13, r)
    check("nutritionFetchDays adds 13 lookback days",
          r["fetch30"] == 43 and r["fetch14"] == 27, r)
    check("sliceVisibleNutritionDays returns trailing 30 items",
          r["slicedLen"] == 30 and r["slicedFirst"] == 14 and r["slicedLast"] == 43, r)
    check("sliceVisibleNutritionDays handles short and zero inputs",
          r["shortSlice"] == [1, 2, 3] and r["zeroSlice"] == [], r)


def test_full_window_no_left_truncation_and_today_exclusion() -> None:
    r = run_js(
        """
        // 43 contiguous days: 2026-10-25 .. 2026-12-06 (today = 2026-12-06).
        const startMs = Date.UTC(2026, 9, 25);
        const allDays = Array.from({ length: 43 }, (_, i) => {
          const date = new Date(startMs + i * 86400000).toISOString().slice(0, 10);
          // Values 10, 20, ..., 420 on finished days; extreme partial outlier on today.
          const val = i === 42 ? -9999 : (i + 1) * 10;
          return { date, val };
        });
        const visible = m.sliceVisibleNutritionDays(allDays, 30);
        const today = allDays[42].date;
        const ma = m.computeNutritionMovingAverage(allDays, visible, (d) => d.val, {
          excludeDate: today,
        });
        console.log(JSON.stringify({
          visibleLen: visible.length,
          maLen: ma.length,
          day1: ma[0],       // mean of 10..140 = 75
          day2: ma[1],       // mean of 20..150 = 85
          day29: ma[28],     // mean of 290..420 = 355 (yesterday)
          day30Today: ma[29],// null (today excluded)
          latest: m.latestMovingAverage(ma),
        }));
        """
    )
    check("visible window is 30 days with 1:1 MA output",
          r["visibleLen"] == 30 and r["maLen"] == 30, r)
    check("Day 1 has full 14-day lookback mean (no left truncation)",
          r["day1"] == 75 and r["day2"] == 85, r)
    check("yesterday has exact 14-day mean untouched by today's outlier",
          r["day29"] == 355, r)
    check("unfinished today emits null and latestMovingAverage uses yesterday",
          r["day30Today"] is None and r["latest"] == 355, r)


def test_missing_days_min_guard_and_calendar_span() -> None:
    r = run_js(
        """
        const startMs = Date.UTC(2026, 10, 1);
        const iso = (i) => new Date(startMs + i * 86400000).toISOString().slice(0, 10);

        // 1) Warm-up without lookback: days 0..5 (<7) stay null; day 6 (7th day) emits mean.
        const warmup = Array.from({ length: 10 }, (_, i) => ({ date: iso(i), v: 100 + i * 10 }));
        const warmMa = m.computeNutritionMovingAverage(warmup, warmup, (d) => d.v);

        // 2) Unlogged null days inside a 14-day window: 7 logged days (value 200) + 7 null days.
        const withNulls = Array.from({ length: 14 }, (_, i) => ({
          date: iso(i),
          v: i % 2 === 0 ? 200 : null,
        }));
        const nullMa = m.computeNutritionMovingAverage(withNulls, withNulls, (d) => d.v);

        // 3) Long gap drops below 7 logged days in the 14-day window -> emits null, then recovers.
        const withGap = Array.from({ length: 30 }, (_, i) => ({
          date: iso(i),
          v: (i >= 10 && i <= 18) ? null : 150, // 9 consecutive unlogged days
        }));
        const gapMa = m.computeNutritionMovingAverage(withGap, withGap, (d) => d.v);

        // 4) Sparse array with calendar dates missing (pre-filtered rows):
        //    8 rows spaced 3 days apart -> span is 21 days, so only 5 rows fall in any 14-day
        //    calendar window (< 7 minValues) -> must all be null (must NOT stretch window).
        const sparse = Array.from({ length: 8 }, (_, k) => ({ date: iso(k * 3), v: 180 }));
        const sparseMa = m.computeNutritionMovingAverage(sparse, sparse, (d) => d.v);

        // 5) Non-finite values and invalid dates are safely ignored.
        const dirty = [
          { date: '2026-02-31', v: 999 },
          { date: 'garbage', v: 999 },
          ...Array.from({ length: 8 }, (_, i) => ({
            date: iso(i),
            v: i === 3 ? Number.NaN : 100,
          })),
        ];
        const dirtyMa = m.computeNutritionMovingAverage(dirty, dirty.slice(2), (d) => d.v);

        console.log(JSON.stringify({
          warmNullCount: warmMa.slice(0, 6).filter((x) => x !== null).length,
          warmDay7: warmMa[6], // mean of 100..160 = 130
          nullDay14: nullMa[13], // 7 logged days of 200 -> 200 (nulls NOT counted as 0)
          gapBefore: gapMa[9],
          gapDuringNull: gapMa[18], // window [5..18] has only 5 logged days (5..9) -> null
          gapRecovered: gapMa[25],  // window [12..25] has 7 logged days (19..25) -> 150
          sparseAllNull: sparseMa.every((x) => x === null),
          dirtyLast: dirtyMa[7],    // 7 finite 100s (NaN skipped) -> 100
        }));
        """
    )
    check("warm-up waits for 7 valid days before emitting",
          r["warmNullCount"] == 0 and r["warmDay7"] == 130, r)
    check("null unlogged days are skipped (never averaged as 0)",
          r["nullDay14"] == 200, r)
    check("long unlogged gap drops to null below 7 valid days and recovers cleanly",
          r["gapBefore"] == 150 and r["gapDuringNull"] is None and r["gapRecovered"] == 150, r)
    check("calendar-day span prevents sparse arrays from stretching past 14 days",
          r["sparseAllNull"] is True, r)
    check("non-finite values and invalid ISO dates are ignored safely",
          r["dirtyLast"] == 100, r)


def test_segmented_path() -> None:
    r = run_js(
        """
        const toX = (i) => i * 10;
        const toY = (v) => 100 - v;
        const rows = [
          { d: '1', v: null },
          { d: '2', v: 10 },
          { d: '3', v: null },
          { d: '4', v: null },
          { d: '5', v: 20 },
          { d: '6', v: null },
        ];
        console.log(JSON.stringify({
          split: m.buildSegmentedLinePath([10, 20, null, 30, 40], toX, toY),
          isolated: m.buildSegmentedLinePath([null, 15, null, 25, 35], toX, toY),
          allNull: m.buildSegmentedLinePath([null, null], toX, toY),
          trimmed: m.trimEmptyChartEdges(rows, (x) => x.v != null).map((x) => x.d),
          trimmedEmpty: m.trimEmptyChartEdges([{ d: '1', v: null }], (x) => x.v != null),
        }));
        """
    )
    check("buildSegmentedLinePath breaks across null gaps",
          r["split"] == "M0.0,90.0 L10.0,80.0 M30.0,70.0 L40.0,60.0", r)
    check("buildSegmentedLinePath skips single-point isolated segments",
          r["isolated"] == "M30.0,75.0 L40.0,65.0", r)
    check("buildSegmentedLinePath returns empty string for all-null series",
          r["allNull"] == "", r)
    check("trimEmptyChartEdges trims edges while preserving intervening null gap rows",
          r["trimmed"] == ["2", "3", "4", "5"] and r["trimmedEmpty"] == [], r)


def test_chart_wiring() -> None:
    bio = (SRC / "components/dashboard/BiometricsAndBody.tsx").read_text(encoding="utf-8")
    cal = (SRC / "components/charts/CaltrackPanel.tsx").read_text(encoding="utf-8")
    deficit = (SRC / "components/charts/DeficitSurplusChart.tsx").read_text(encoding="utf-8")
    demo_ov = (SRC / "demo/pages/DemoOverview.tsx").read_text(encoding="utf-8")
    demo_ch = (SRC / "demo/pages/DemoOverviewCharts.tsx").read_text(encoding="utf-8")
    theme = (REPO / "THEME.md").read_text(encoding="utf-8")

    check("CaltrackSection fetches lookback days and slices visible 30d window for summaries",
          "useCalorieBalance(nutritionFetchDays(BODY_TREND_DAYS))" in bio
          and "sliceVisibleNutritionDays(allDays, BODY_TREND_DAYS)" in bio
          and "balanceAverages(days)" in bio
          and "historyDays={allDays}" in bio)

    check("CaltrackPanel computes 14d MAs excluding today and draws them on calories, protein, and fiber",
          "computeNutritionMovingAverage(" in cal
          and "excludeDate: today" in cal
          and cal.count('data-ma-series="14d"') == 2  # once in floorBand (protein+fiber) + once in Calories
          and "movingAvgs.balance" in cal
          and "movingAvgs.protein" in cal
          and "movingAvgs.fiber" in cal
          and "14d avg" in cal
          and "±0 kcal" in cal
          and "{hasMa && <TrendKey />}" in cal
          and "{hasCalMa && <TrendKey />}" in cal
          and "trackedCount > 0 && latestMa != null" in cal)

    check("DeficitSurplusChart computes 14d MA excluding today, preserves gap rows, and shows it in tooltip",
          "computeNutritionMovingAverage(" in deficit
          and "excludeDate: balanceToday()" in deficit
          and "trimEmptyChartEdges(" in deficit
          and 'dataKey="ma14"' in deficit
          and 'name="14-day avg"' in deficit
          and "14-day avg (" in deficit
          and "±0" in deficit
          and "tabular-nums" in deficit)

    check("DemoOverview and DemoOverviewCharts pass 43-day lookback history to CaltrackPanel",
          "nutritionFetchDays(PANEL_DAYS)" in demo_ov
          and "sliceVisibleNutritionDays(nutritionHistoryDays, PANEL_DAYS)" in demo_ov
          and "nutritionHistoryDays={nutritionHistoryDays}" in demo_ov
          and "historyDays={nutritionHistoryDays}" in demo_ch)

    check("THEME.md documents the nutrition 14-day moving average convention",
          "nutritionMovingAvg.ts" in theme and "14-day trailing calendar moving average" in theme)


def _run() -> int:
    for fn in (
        test_lookback_and_slicing,
        test_full_window_no_left_truncation_and_today_exclusion,
        test_missing_days_min_guard_and_calendar_span,
        test_segmented_path,
        test_chart_wiring,
    ):
        fn()
    if failures:
        print(f"\nFAILED ({len(failures)}): {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
