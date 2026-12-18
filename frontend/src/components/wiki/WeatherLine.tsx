import { useEffect, useRef, useState } from 'react'
import { useDayLocation } from '../../hooks/useWiki'
import { useWeatherForDate } from '../../hooks/useWeather'
import {
  useDailyLocation,
  useSetDailyLocation,
  useDeleteDailyLocation,
} from '../../hooks/useDailyLocation'

const DAILY_RE = /^\d{4}-\d{2}-\d{2}$/


/** A single one-line summary for a daily-note wiki page — weather + location
 *  flowing into the day's headline biometrics (sleep/readiness/activity
 *  scores, RHR, HRV, calories). Renders nothing if the title isn't an ISO
 *  date and there's nothing to show. */
export function WeatherLine({ title }: { title: string }) {
  const enabled = DAILY_RE.test(title)
  const { data: dayLoc, isLoading: dayLocLoading } = useDayLocation(enabled ? title : undefined)
  // Skip legacy weather + daily-location endpoints on modern days where the
  // phone already reported location fixes (`dayLoc.has_fixes === true`).
  const needsLegacy = enabled && !dayLocLoading && !dayLoc?.has_fixes
  const { data: weather } = useWeatherForDate(needsLegacy ? title : undefined)
  const { data: override } = useDailyLocation(needsLegacy ? title : undefined)
  const setDailyLocation = useSetDailyLocation()
  const deleteDailyLocation = useDeleteDailyLocation()

  // Once the phone has really reported for a day, DayLocation owns the place
  // and this chip would be a second, staler copy of it. Everything else here
  // — the manual override, the weather row's location — is still the display
  // path for every day before the cutover, including the migrated legacy
  // ones. Deleting this line and the old writer is the cutover.
  const newPipelineLive = !!dayLoc?.has_fixes

  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const inputRef = useRef<HTMLInputElement | null>(null)

  // Prefer the override label (even if unresolved) over whatever the
  // weather row reports, so an unresolved tag is still visible.
  const displayLabel = newPipelineLive ? null : (override?.label ?? weather?.location ?? null)
  const unresolved = !newPipelineLive && !!override && !override.resolved

  useEffect(() => {
    if (editing) {
      setDraft(displayLabel ?? '')
      // Focus + select on next tick so the input is mounted.
      requestAnimationFrame(() => inputRef.current?.select())
    }
  }, [editing, displayLabel])

  if (!enabled) return null

  // ── Weather parts ──────────────────────────────────────────────
  const weatherParts: Array<[string, string]> = []
  // Once a day has a place of its own, its weather is that place's — the
  // legacy row is keyed to the primary address, so a diary written in
  // Massachusetts was showing London's sky: 97% cloud on a day that was 21%
  // cloud and twelve hours of sun.
  const dayWeather = dayLoc?.weather ?? null
  const rain = newPipelineLive
    ? dayWeather?.precipitation_mm ?? null
    : weather?.precipitation_sum ?? null

  if (newPipelineLive ? !!dayWeather : !!weather) {
    // Sun hours, cloud percentage and air quality are gone from this row on
    // purpose — DayLocation says what the sky was in a word, and the numbers
    // behind it stay in the MCP tools for anything that reasons over them.
    if (rain != null && rain > 0) {
      weatherParts.push(['rain', `${rain.toFixed(1)}mm`])
    }
  }

  // ── Biometric parts ────────────────────────────────────────────

  // Sleep, readiness, activity, RHR and HRV are deliberately not shown on a
  // diary page. They have their own charts, and five scores stacked above a
  // day's writing is a dashboard to read past. Still in MCP.

  // No calorie figures here. Eaten belongs to the food log and burned to the
  // activity charts; on a diary page they were two more numbers to read past,
  // for the same reason the scores went.
  const bioParts: Array<[string, string]> = []

  if ((newPipelineLive ? weatherParts.length === 0 : !weather) && bioParts.length === 0 && !displayLabel) return null

  function commit() {
    const trimmed = draft.trim()
    if (!trimmed) {
      // Empty input deletes the override and falls back to default.
      if (override) deleteDailyLocation.mutate(title)
      setEditing(false)
      return
    }
    if (trimmed === displayLabel) {
      setEditing(false)
      return
    }
    setDailyLocation.mutate(
      { day: title, label: trimmed },
      { onSettled: () => setEditing(false) }
    )
  }

  function cancel() {
    setEditing(false)
  }

  return (
    <div className="mt-1 mb-3 flex items-center gap-x-3 gap-y-1 flex-wrap text-[10px] leading-none">
      {/* w-8 matches the MoodPicker button's text-2xl + p-1 footprint so
          the two icons share the same horizontal center. */}

      {/* Whitespace separates the readings instead of middots. Twelve
          same-weight fragments chained by "·" is what made this row read as
          clutter; a muted label against an ink value is scannable at a glance
          and takes less horizontal space than the punctuation did. */}
      {[...weatherParts, ...bioParts].map(([label, value]) => (
        <span key={label} className="inline-flex items-baseline gap-1 whitespace-nowrap">
          <span className="uppercase tracking-[0.1em] text-neutral-400 dark:text-neutral-600">{label}</span>
          <span className="tabular-nums text-neutral-700 dark:text-neutral-300">{value}</span>
        </span>
      ))}
      {!newPipelineLive && (displayLabel || editing) && (
        <span className="inline-flex items-baseline gap-1 text-neutral-400 dark:text-neutral-600">
          <span className="uppercase tracking-[0.1em]">at</span>
          {editing ? (
            <input
              ref={inputRef}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onBlur={commit}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  if (e.nativeEvent.isComposing || e.keyCode === 229) return
                  e.preventDefault()
                  commit()
                } else if (e.key === 'Escape') {
                  e.preventDefault()
                  cancel()
                }
              }}
              placeholder="Postcode or place"
              className="bg-transparent border-b border-current outline-none px-1 text-[10px] w-32"
            />
          ) : (
            <>
              <button
                type="button"
                onClick={() => setEditing(true)}
                className="text-neutral-700 dark:text-neutral-300 hover:underline cursor-pointer"
                title="Set the location for this daily note"
              >
                {displayLabel}
              </button>
              {displayLabel && !unresolved && (
                <a
                  href={`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(displayLabel)}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="hover:opacity-100 hover:underline"
                  title={`Open ${displayLabel} in Google Maps`}
                >
                  ↗
                </a>
              )}
              {unresolved && (
                <span
                  className="text-amber-500"
                  title="No coordinates known for this label yet — weather still shows the default location."
                >
                  ⚠
                </span>
              )}
            </>
          )}
        </span>
      )}
    </div>
  )
}
