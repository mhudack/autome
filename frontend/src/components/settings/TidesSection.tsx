import { useEffect, useState } from 'react'
import { useUnits } from '../../hooks/useUnits'
import { formatKm, toDistance } from '../../lib/units'
import { usePreferences, useUpdatePreferences, searchTideStations, suggestTideStations, type TideStation } from '../../hooks/useTides'
import { FIELD_CLS } from '../common/controls'
import { Switch } from '../common/Switch'

/** Let users select tide stations by name. */
export function TidesSection() {
  const { data: prefs } = usePreferences()
  const du = useUnits().distance
  const update = useUpdatePreferences()

  const [query, setQuery] = useState('')
  const [results, setResults] = useState<TideStation[]>([])
  const [searching, setSearching] = useState(false)
  const [nearby, setNearby] = useState<TideStation[]>([])
  const [nearbyOrigin, setNearbyOrigin] = useState<string | null>(null)
  const [outOfRange, setOutOfRange] = useState(false)

  // Seed the picker with what's close by, so an empty box isn't the whole
  // instruction. Falls back to the home address before any location fix.
  useEffect(() => {
    let cancelled = false
    suggestTideStations().then((r) => {
      if (!cancelled) {
        setNearby(r.stations)
        setNearbyOrigin(r.origin)
        setOutOfRange(!!r.out_of_range)
      }
    })
    return () => { cancelled = true }
  }, [])

  const enabled = !!prefs?.['tides.enabled']
  const stationId = prefs?.['tides.station_id'] as string | null
  const stationName = prefs?.['tides.station_name'] as string | null

  useEffect(() => {
    if (query.trim().length < 2) { setResults([]); return }
    let cancelled = false
    setSearching(true)
    const t = setTimeout(async () => {
      const found = await searchTideStations(query.trim())
      if (!cancelled) { setResults(found); setSearching(false) }
    }, 250)
    return () => { cancelled = true; clearTimeout(t) }
  }, [query])

  const choose = async (s: TideStation) => {
    await update.mutateAsync({
      'tides.station_id': s.id,
      'tides.station_name': s.state ? `${s.name}, ${s.state}` : s.name,
      // Choosing a station is the act of wanting the module.
      'tides.enabled': true,
    })
    setQuery('')
    setResults([])
  }

  return (
    <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
      <div className="p-4 sm:p-5 flex items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="text-sm font-semibold text-neutral-900 dark:text-white">
            Show tides on the dashboard
          </div>
          <div className="text-xs text-neutral-500 dark:text-neutral-400 mt-0.5">
            {stationName
              ? `High and low tides for ${stationName}, from NOAA.`
              : 'Pick a station below to switch this on.'}
          </div>
        </div>
        <Switch
          checked={enabled}
          onChange={(next) => update.mutate({ 'tides.enabled': next })}
          disabled={!stationId && !enabled}
          label="Show tides on the dashboard"
        />
      </div>

      <div className="p-4 sm:p-5 space-y-3">
        <label className="block text-[11px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
          Tide station
        </label>
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={stationName ?? 'Search for a town'}
          className={`${FIELD_CLS} w-full text-sm`}
        />
        <p className="text-xs text-neutral-400 dark:text-neutral-500">
          Type a town, harbor or island — NOAA names them by landmark, so
          “Woods Hole” and “Vineyard Haven” are stations while “Martha's
          Vineyard” is not.
          {outOfRange && ' NOAA covers US waters, and none are near you right now.'}
        </p>
        {searching && (
          <p className="text-xs text-neutral-400 dark:text-neutral-500">Searching…</p>
        )}
        {!query && nearby.length > 0 && (
          <div>
            <p className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mb-1">
              Nearest to your {nearbyOrigin ?? 'location'}
            </p>
            <ul className="border border-neutral-200 dark:border-neutral-800 rounded-xl divide-y divide-neutral-200 dark:divide-neutral-800">
              {nearby.map((s) => (
                <li key={s.id}>
                  <button
                    onClick={() => choose(s)}
                    className="w-full text-left px-3 py-2 hover:bg-neutral-50 dark:hover:bg-neutral-900 flex items-baseline justify-between gap-3"
                  >
                    <span className="text-sm text-neutral-900 dark:text-white truncate">
                      {s.name}
                      {s.state && (
                        <span className="text-xs text-neutral-400 dark:text-neutral-500 ml-2">{s.state}</span>
                      )}
                    </span>
                    {s.distance_km != null && (
                      <span className="text-[11px] text-neutral-400 dark:text-neutral-500 tabular-nums shrink-0">
                        {toDistance(s.distance_km * 1000, du) < 1 ? `<1 ${du}` : formatKm(s.distance_km, du)}
                      </span>
                    )}
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
        {results.length > 0 && (
          <ul className="border border-neutral-200 dark:border-neutral-800 rounded-xl divide-y divide-neutral-200 dark:divide-neutral-800 max-h-64 overflow-y-auto">
            {results.map((s) => (
              <li key={s.id}>
                <button
                  onClick={() => choose(s)}
                  className="w-full text-left px-3 py-2 hover:bg-neutral-50 dark:hover:bg-neutral-900"
                >
                  <span className="text-sm text-neutral-900 dark:text-white">{s.name}</span>
                  {s.state && (
                    <span className="text-xs text-neutral-400 dark:text-neutral-500 ml-2">{s.state}</span>
                  )}
                  <span className="text-[11px] text-neutral-400 dark:text-neutral-500 ml-2 tabular-nums">
                    {s.id}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  )
}
