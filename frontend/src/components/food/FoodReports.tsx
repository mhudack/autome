import type { CaffeineReport, AlcoholReport, AlcoholDay } from '../../hooks/useFood'
import { formatLogTime, toTitleCase } from './foodUtils'

// Daily caffeine ingestion: total + a timestamped timeline of caffeinated
// entries (coffee, tea, etc.). ~400mg/day is the commonly cited moderate
// upper limit (FDA/EFSA), used here just for the progress bar.
const CAFFEINE_DAILY_REFERENCE_MG = 400


export function CaffeineReportCard({ report }: { report?: CaffeineReport }) {
  const total = report?.total_caffeine ?? 0
  const entries = report?.entries ?? []
  const over = total > CAFFEINE_DAILY_REFERENCE_MG
  const pct = Math.min((total / CAFFEINE_DAILY_REFERENCE_MG) * 100, 100)

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5">
      <div className="flex items-center justify-between mb-3">
        <h2 className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 flex items-center gap-2">
          Caffeine
        </h2>
        <div className="text-right">
          <span className={`text-2xl font-bold ${over ? 'text-red-500' : 'text-neutral-900 dark:text-white'}`}>
            {Math.round(total)}
          </span>
          <span className="text-sm text-neutral-500 dark:text-neutral-400 ml-1">mg</span>
        </div>
      </div>

      {/* Progress vs daily reference */}
      <div className="h-1.5 rounded-full bg-neutral-100 dark:bg-neutral-700 overflow-hidden mb-1">
        <div
          className={`h-full rounded-full ${over ? 'bg-red-500' : 'bg-neutral-900 dark:bg-white'}`}
          style={{ width: `${pct}%` }}
        />
      </div>
      <div className="text-[11px] text-neutral-400 dark:text-neutral-500 mb-4">
        of ~{CAFFEINE_DAILY_REFERENCE_MG}mg/day moderate limit
      </div>

      {entries.length === 0 ? (
        <p className="text-sm text-neutral-400 dark:text-neutral-500">No caffeine logged today.</p>
      ) : (
        <ol className="relative pl-7 space-y-3">
          <span className="absolute left-[7px] top-1.5 bottom-1.5 w-px bg-neutral-200 dark:bg-neutral-700" aria-hidden />
          {entries.map((e) => (
            <li key={e.id} className="relative">
              <span className="absolute -left-[27px] top-1 w-3 h-3 rounded-full bg-neutral-900 dark:bg-white ring-2 ring-white dark:ring-black" aria-hidden />
              <div className="flex items-baseline justify-between gap-3">
                <div className="min-w-0">
                  <span className="text-sm font-medium text-neutral-900 dark:text-white">
                    {toTitleCase(e.food_name)}
                  </span>
                  <span className="text-xs text-neutral-400 dark:text-neutral-500 ml-2 tabular-nums">
                    {formatLogTime(e.logged_at)}
                  </span>
                </div>
                <span className="text-sm font-semibold text-neutral-900 dark:text-white shrink-0 tabular-nums">
                  {Math.round(e.caffeine)}mg
                </span>
              </div>
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}

/** One letter for the weekday, parsed as a local date.
 *  `new Date('2026-08-19')` is UTC midnight, which is the previous day west
 *  of Greenwich — so every bar would be labelled with the wrong weekday. */
function weekdayInitial(iso: string): string {
  const [y, m, d] = iso.split('-').map(Number)
  if (!y || !m || !d) return ''
  // Already correct: the multi-argument constructor builds a LOCAL date,
  // which is the thing `new Date('2026-08-24')` fails to do.
  // Already correct: the multi-argument constructor builds a LOCAL date,
  // which is the thing `new Date('2026-08-24')` fails to do.
  return new Date(y, m - 1, d).toLocaleDateString('en-US', { weekday: 'narrow' })
}

/** Drinks per day over the week the card covers.
 *
 * A day nothing was logged on is an empty slot, not a zero: not logging is
 * not the same as not drinking, and a full-width row of zeroes would say it
 * was. Scaled to the week's own peak with a floor of 2, so one drink on one
 * day doesn't draw itself as a full bar. */
function AlcoholWeekChart({ days, loading = false }: { days: AlcoholDay[]; loading?: boolean }) {
  if (days.length === 0) {
    if (!loading) return null
    return (
      <div className="mb-4 flex items-end justify-between gap-1.5" aria-hidden>
        {Array.from({ length: 7 }, (_, i) => (
          <div key={i} className="flex-1 flex flex-col items-center gap-1">
            <span className="text-[10px] leading-none">&nbsp;</span>
            <div className="w-full h-10 rounded-sm bg-neutral-100 dark:bg-neutral-900" />
            <span className="text-[10px] leading-none text-neutral-300 dark:text-neutral-700">·</span>
          </div>
        ))}
      </div>
    )
  }
  const peak = Math.max(...days.map((d) => d.drinks), 2)

  return (
    <div className="mb-4 flex items-end justify-between gap-1.5" aria-hidden>
      {days.map((day) => (
        <div key={day.date} className="flex-1 flex flex-col items-center gap-1">
          <span className="text-[10px] leading-none tabular-nums text-neutral-400 dark:text-neutral-500">
            {day.drinks > 0 ? day.drinks.toFixed(day.drinks % 1 === 0 ? 0 : 1) : ''}
          </span>
          <div className="w-full h-10 rounded-sm bg-neutral-100 dark:bg-neutral-800 flex items-end overflow-hidden">
            {day.tracked && day.drinks > 0 && (
              <div
                className="w-full rounded-sm bg-neutral-900 dark:bg-white"
                style={{ height: `${Math.max((day.drinks / peak) * 100, 6)}%` }}
              />
            )}
          </div>
          <span
            className={
              'text-[10px] leading-none ' +
              (day.tracked
                ? 'text-neutral-400 dark:text-neutral-500'
                : 'text-neutral-300 dark:text-neutral-700')
            }
          >
            {weekdayInitial(day.date)}
          </span>
        </div>
      ))}
    </div>
  )
}

// Daily alcohol: today's drinks, the week as a shape, and what was drunk.
// The number is the point; the card doesn't have a view about it. It used to
// fill a bar against the 14-drink weekly guideline and turn the whole thing
// red past it, which editorializes the user's week.
export function AlcoholReportCard({ report, isLoading = false }: { report?: AlcoholReport; isLoading?: boolean }) {
  const today = report?.total_alcohol_drinks ?? 0
  const week = report?.week_drinks ?? 0
  const entries = report?.entries ?? []
  const days = report?.week_by_day ?? []

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5">
      <div className="flex items-center justify-between mb-3">
        <h2 className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 flex items-center gap-2">
          Alcohol
        </h2>
        <div className="text-right">
          <span className={`text-2xl font-bold ${today > 0 ? 'text-neutral-900 dark:text-white' : 'text-neutral-400 dark:text-neutral-500'}`}>
            {today.toFixed(today % 1 === 0 ? 0 : 1)}
          </span>
          <span className="text-sm text-neutral-500 dark:text-neutral-400 ml-1">
            {today === 1 ? 'drink' : 'drinks'} today
          </span>
        </div>
      </div>

      <div className="text-[11px] text-neutral-400 dark:text-neutral-500 mb-2">
        {week.toFixed(week % 1 === 0 ? 0 : 1)} over the last 7 days
      </div>

      <AlcoholWeekChart days={days} loading={isLoading} />

      {entries.length === 0 ? (
        <p className="text-sm text-neutral-400 dark:text-neutral-500">No alcohol logged today.</p>
      ) : (
        <ol className="relative pl-7 space-y-3">
          <span className="absolute left-[7px] top-1.5 bottom-1.5 w-px bg-neutral-200 dark:bg-neutral-700" aria-hidden />
          {entries.map((e) => (
            <li key={e.id} className="relative">
              <span className="absolute -left-[27px] top-1 w-3 h-3 rounded-full bg-neutral-900 dark:bg-white ring-2 ring-white dark:ring-black" aria-hidden />
              <div className="flex items-baseline justify-between gap-3">
                <div className="min-w-0">
                  <span className="text-sm font-medium text-neutral-900 dark:text-white">
                    {toTitleCase(e.food_name)}
                  </span>
                  <span className="text-xs text-neutral-400 dark:text-neutral-500 ml-2 tabular-nums">
                    {formatLogTime(e.logged_at)}
                  </span>
                </div>
                <span className="text-sm font-semibold text-neutral-900 dark:text-white shrink-0 tabular-nums">
                  {/* Guarded: an unguarded .toFixed() on a field the server
                      stopped sending is what turned the alcohol_units ->
                      alcohol_drinks rename into a page-breaking TypeError
                      for anyone still holding the previous bundle. */}
                  {(e.alcohol_drinks ?? 0).toFixed(1)}
                </span>
              </div>
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}
