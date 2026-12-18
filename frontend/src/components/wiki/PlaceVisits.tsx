import { lazy, Suspense } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { formatDay } from '../../lib/datetime'
import type { PlaceSummary, PlaceVisitItem } from './PlaceVisitsMap'

// Split out Leaflet (`vendor-maps`, ~165 KB JS+CSS) so ordinary non-place wiki
// pages never download the map library just to find out `place` is null.
const PlaceVisitsMap = lazy(() =>
  import('./PlaceVisitsMap').then((m) => ({ default: m.PlaceVisitsMap })),
)

interface PlaceResponse {
  place: PlaceSummary | null
  visits: PlaceVisitItem[]
}

function dayOf(iso: string): string {
  const d = new Date(iso)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

function niceDay(iso: string): string {
  return formatDay(iso, {
    weekday: 'short', month: 'short', day: 'numeric', year: 'numeric',
  })
}

function niceTime(iso: string): string {
  return new Date(iso).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })
}

function dwell(v: PlaceVisitItem): string | null {
  if (!v.departure_utc) return null
  const mins = Math.round(
    (new Date(v.departure_utc).getTime() - new Date(v.arrival_utc).getTime()) / 60000,
  )
  if (mins < 1) return null
  if (mins < 60) return `${mins}m`
  const h = Math.floor(mins / 60)
  const m = mins % 60
  return m ? `${h}h ${m}m` : `${h}h`
}

export function PlaceVisits({ title }: { title: string }) {
  const { data } = useQuery<PlaceResponse>({
    queryKey: ['place-visits', title],
    queryFn: async ({ signal }) => {
      const res = await fetch(
        `/api/location/places/by-title?title=${encodeURIComponent(title)}`,
        { credentials: 'include', signal },
      )
      if (!res.ok) throw new Error(`API error: ${res.status}`)
      return res.json()
    },
    staleTime: 5 * 60_000,
  })

  if (!data?.place) return null

  const visits = data.visits ?? []
  const first = visits.length ? visits[visits.length - 1] : null

  return (
    <div className="mb-4 border-b border-neutral-200 pb-3 dark:border-neutral-800">
      <div className="flex items-baseline justify-between gap-3">
        <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-neutral-400">
          Place
        </span>
        <span className="font-mono text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
          {visits.length === 1 ? '1 visit' : `${visits.length} visits`}
          {first && ` since ${niceDay(first.arrival_utc)}`}
        </span>
      </div>

      <Suspense
        fallback={
          <div className="mt-2 h-[240px] rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-100 dark:bg-neutral-900" />
        }
      >
        <PlaceVisitsMap place={data.place} visits={visits} />
      </Suspense>

      {visits.length > 0 && (
        <ul className="mt-2 space-y-1">
          {visits.slice(0, 12).map((v) => (
            <li key={v.id} className="flex items-baseline gap-2 font-mono text-xs">
              <Link
                to={`/wiki/${dayOf(v.arrival_utc)}`}
                className="text-neutral-900 underline decoration-dotted underline-offset-2 dark:text-neutral-100"
              >
                {niceDay(v.arrival_utc)}
              </Link>
              <span className="text-neutral-500 dark:text-neutral-400">
                {niceTime(v.arrival_utc)}
                {dwell(v) && ` · ${dwell(v)}`}
              </span>
            </li>
          ))}
        </ul>
      )}

      {visits.length > 12 && (
        <div className="mt-1 font-mono text-[11px] text-neutral-400">
          {visits.length - 12} earlier
        </div>
      )}

      <Link
        to={`/location?place=${encodeURIComponent(data.place.name)}`}
        className="mt-2 inline-block font-mono text-[11px] text-neutral-500 underline decoration-dotted underline-offset-2 dark:text-neutral-400"
      >
        Show on the map
      </Link>
    </div>
  )
}
