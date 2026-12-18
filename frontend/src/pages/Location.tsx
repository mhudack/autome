import { useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { MapContainer, TileLayer, CircleMarker, Polyline, Popup, useMap } from 'react-leaflet'
import 'leaflet/dist/leaflet.css'
import type { LatLngBoundsExpression } from 'leaflet'
import { api } from '../lib/api'
import { PageErrorBoundary } from '../components/common/PageErrorBoundary'
import { EmptyState } from '../components/common/EmptyState'
import { usePanelChrome } from '../components/charts/panelChrome'
import { useTheme } from '../contexts/ThemeContext'
import { BASEMAP_ATTRIBUTION, useBasemapUrl } from '../lib/basemaps'
import { Link, useSearchParams } from 'react-router-dom'

/** Everywhere the phone has recorded being.
 *
 *  Two layers, because the database holds two different records. A **visit**
 *  is a dwell — stood still long enough for the phone to call it a place,
 *  with an arrival, usually a departure, and usually a name. A **fix** is one
 *  ping: where the phone was at an instant, saying nothing about whether it
 *  mattered. Visits alone lose the travelling between them; fixes alone lose
 *  the names.
 *
 *  Tiles are CARTO's greyscale, which is the only tile style that belongs
 *  under THEME.md — the map is chrome, and chrome is monochrome. That leaves
 *  the ink for the data: visits as filled dots, the fix trail as a hairline.
 */

interface Visit {
  arrival_utc: string
  departure_utc: string | null
  lat: number
  lon: number
  place: string | null
  /** What you called it, which beats what geocoding called the village.
   *  Also the title of its wiki page — see m114_location_places. */
  named_place: string | null
  source: string | null
}

interface Fix {
  ts_utc: string
  lat: number
  lon: number
  accuracy_m: number | null
  source: string | null
}

interface SavedPlace {
  id: number
  list_name: string
  title: string
  address: string | null
  note: string | null
  url: string | null
  lat: number
  lon: number
}

interface MapData {
  visits: Visit[]
  fixes: Fix[]
  saved: SavedPlace[]
  bounds: { min_lat: number; max_lat: number; min_lon: number; max_lon: number } | null
  counts: { visits: number; fixes: number; saved: number }
  truncated: boolean
}

/** "Aug 19, 1:48 PM" — the same voice the rest of the app writes dates in. */
function when(iso: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso.endsWith('Z') ? iso : `${iso}Z`)
  return isNaN(d.getTime())
    ? iso
    : d.toLocaleString('en-US', {
        month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
      })
}

function dwell(v: Visit): string {
  if (!v.departure_utc) return 'still there'
  const a = new Date(`${v.arrival_utc}Z`).getTime()
  const b = new Date(`${v.departure_utc}Z`).getTime()
  if (isNaN(a) || isNaN(b) || b <= a) return ''
  const mins = Math.round((b - a) / 60000)
  if (mins < 60) return `${mins}m`
  const h = Math.floor(mins / 60)
  return h < 24 ? `${h}h ${mins % 60}m` : `${Math.round(h / 24)}d`
}

/** A visit, and the way to give it a name.
 *
 *  Naming a coordinate creates a wiki page of that name, so the popup's job is
 *  to get one word out of a person and then get out of the way. Once named, it
 *  stops being a form and becomes a link to the page — which is where anything
 *  worth writing about the place actually goes. There is no notes field here
 *  on purpose: a second place to write about a place would have to be kept in
 *  step with the first.
 */
function VisitPopup({ visit }: { visit: Visit }) {
  const queryClient = useQueryClient()
  const [name, setName] = useState('')
  const [error, setError] = useState<string | null>(null)

  const save = useMutation({
    mutationFn: (n: string) =>
      api.post('/api/location/places', { name: n, lat: visit.lat, lon: visit.lon }),
    onSuccess: () => {
      setError(null)
      queryClient.invalidateQueries({ queryKey: ['location-map'] })
    },
    onError: (e: unknown) => setError(e instanceof Error ? e.message : 'Could not save'),
  })

  const fallback = `${visit.lat.toFixed(4)}, ${visit.lon.toFixed(4)}`

  return (
    <div className="text-xs">
      {visit.named_place ? (
        <Link
          to={`/wiki/${encodeURIComponent(visit.named_place)}`}
          className="font-medium underline decoration-dotted underline-offset-2"
        >
          {visit.named_place}
        </Link>
      ) : (
        <div className="font-medium">{visit.place ?? fallback}</div>
      )}

      {/* The geocoded name stays visible under a name you gave, because it is
          how you find the place on any other map. */}
      {visit.named_place && visit.place && (
        <div className="text-neutral-500">{visit.place}</div>
      )}

      <div className="text-neutral-500">
        {when(visit.arrival_utc)}
        {dwell(visit) && ` · ${dwell(visit)}`}
      </div>

      {!visit.named_place && (
        <form
          className="mt-1.5 flex gap-1"
          onSubmit={(e) => {
            e.preventDefault()
            const trimmed = name.trim()
            if (trimmed) save.mutate(trimmed)
          }}
        >
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Name this place"
            className="min-w-0 flex-1 rounded border border-neutral-300 px-1.5 py-0.5 text-xs outline-none dark:border-neutral-600 dark:bg-neutral-800"
          />
          <button
            type="submit"
            disabled={save.isPending || !name.trim()}
            className="shrink-0 rounded bg-neutral-900 px-2 py-0.5 text-xs text-white disabled:opacity-40 dark:bg-white dark:text-black"
          >
            {save.isPending ? '…' : 'Name'}
          </button>
        </form>
      )}
      {error && <div className="mt-1 text-red-600 dark:text-red-400">{error}</div>}
    </div>
  )
}


/** Frame the map on what came back, rather than a hardcoded centre. The
 *  record spans Norfolk to Massachusetts; any fixed centre is wrong for one
 *  of them. */
function FitTo({ bounds }: { bounds: LatLngBoundsExpression | null }) {
  const map = useMap()
  // useEffect, not useMemo: moving the map is a side effect, and useMemo may
  // run whenever React feels like it. Framing the map is also a once-per-load
  // job — re-running it every render would fight anything the reader does,
  // dragging the view back the moment they panned away from it.
  const framed = useRef(false)
  useEffect(() => {
    if (!bounds || framed.current) return
    framed.current = true
    map.fitBounds(bounds, { padding: [40, 40], maxZoom: 14 })
  }, [bounds, map])
  return null
}

type Layer = 'all' | 'visits' | 'fixes' | 'saved'

function LocationMap() {
  const [layer, setLayer] = useState<Layer>('all')
  // Leaflet draws paths as SVG with inline attributes, so these two cannot be
  // Tailwind classes — they are the same case `usePanelChrome` exists for.
  // A near-black visit dot on the dark basemap is an invisible visit dot.
  const chrome = usePanelChrome()
  const { theme } = useTheme()
  const tiles = useBasemapUrl(theme)
  const { data, isLoading, error } = useQuery({
    queryKey: ['location-map'],
    queryFn: () => api.get<MapData>('/api/location/map'),
  })

  // `?place=<name>` frames one named place instead of everything.
  //
  // The wiki's "Show on the map" used to link to a bare /location, which
  // navigated fine and then showed every visit ever recorded — the reader
  // arrived at a world map and had to go looking for the place the page they
  // came from was about.
  const [params] = useSearchParams()
  const focusName = params.get('place')

  const bounds = useMemo<LatLngBoundsExpression | null>(() => {
    if (focusName && data?.visits?.length) {
      const at = data.visits.filter((v) => v.named_place === focusName)
      if (at.length) {
        const lats = at.map((v) => v.lat)
        const lons = at.map((v) => v.lon)
        // A pad, so a place with one visit is not framed to a single point —
        // fitBounds on a zero-size box zooms to the maximum and shows a
        // rooftop with no context around it.
        const pad = 0.002
        return [
          [Math.min(...lats) - pad, Math.min(...lons) - pad],
          [Math.max(...lats) + pad, Math.max(...lons) + pad],
        ]
      }
    }
    if (!data?.bounds) return null
    const b = data.bounds
    return [[b.min_lat, b.min_lon], [b.max_lat, b.max_lon]]
  }, [data, focusName])

  // The trail, in the order the pings came in.
  const trail = useMemo<[number, number][]>(
    () => (data?.fixes ?? []).map((f) => [f.lat, f.lon]),
    [data],
  )

  if (isLoading) {
    return <div className="text-sm text-neutral-500 dark:text-neutral-400">Loading…</div>
  }
  if (error) {
    return <div className="text-sm text-neutral-500 dark:text-neutral-400">Couldn't load locations.</div>
  }
  if (!data || (data.counts.visits === 0 && data.counts.fixes === 0)) {
    // Fed by the iPhone app (LocationPlugin) in the background; the web
    // can't record it, so the empty state says where it comes from.
    return (
      <EmptyState
        title="No places recorded yet"
        body="The Autome iPhone app records where you go in the background once location access is allowed."
      />
    )
  }

  const showVisits = layer === 'all' || layer === 'visits'
  const showFixes = layer === 'all' || layer === 'fixes'
  const showSaved = layer === 'all' || layer === 'saved'

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <div className="flex gap-1">
          {(['all', 'visits', 'fixes', 'saved'] as Layer[]).map((l) => (
            <button
              key={l}
              onClick={() => setLayer(l)}
              className={`px-2.5 py-1 text-[11px] uppercase tracking-[0.14em] rounded-full border transition-colors ${
                layer === l
                  ? 'bg-neutral-900 dark:bg-white text-white dark:text-black border-neutral-900 dark:border-white'
                  : 'border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-400 hover:bg-neutral-50 dark:hover:bg-neutral-900'
              }`}
            >
              {l}
            </button>
          ))}
        </div>
        <div className="text-[11px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 tabular-nums">
          {data.counts.visits.toLocaleString()} visits · {data.counts.fixes.toLocaleString()} fixes
          {data.counts.saved > 0 && ` · ${data.counts.saved.toLocaleString()} saved`}
          {data.truncated && ' (capped)'}
        </div>
      </div>

      {focusName && (
        <div className="mb-2 flex items-baseline justify-between gap-3 font-mono text-xs">
          <Link
            to={`/wiki/${encodeURIComponent(focusName)}`}
            className="text-neutral-900 underline decoration-dotted underline-offset-2 dark:text-neutral-100"
          >
            {focusName}
          </Link>
          <Link to="/location" className="text-neutral-500 dark:text-neutral-400">
            Show everything
          </Link>
        </div>
      )}

      <div className="rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden">
        <MapContainer
          center={[41.35, -70.59]}
          zoom={3}
          scrollWheelZoom
          style={{ height: '65vh', width: '100%' }}
          className="bg-neutral-100 dark:bg-neutral-900"
        >
          {/* Greyscale, so the data is the only thing on the page with tone.
              One layer chosen by theme rather than two with one hidden in
              CSS: both would be mounted, and both would fetch their tiles. */}
          {tiles && <TileLayer key={tiles} url={tiles} attribution={BASEMAP_ATTRIBUTION} />}

          <FitTo bounds={bounds} />

          {showFixes && trail.length > 1 && (
            <Polyline positions={trail} pathOptions={{ color: chrome.ink2, weight: 1, opacity: 0.7 }} />
          )}

          {showFixes && (data.fixes ?? []).map((f, i) => (
            <CircleMarker
              key={`f${i}`}
              center={[f.lat, f.lon]}
              radius={2.5}
              pathOptions={{ color: chrome.ink2, weight: 1, fillOpacity: 0.6 }}
            >
              <Popup autoPan={false}>
                <div className="text-xs">
                  <div className="font-medium">{when(f.ts_utc)}</div>
                  <div className="text-neutral-500">
                    {f.lat.toFixed(4)}, {f.lon.toFixed(4)}
                    {f.accuracy_m ? ` · ±${Math.round(f.accuracy_m)}m` : ''}
                  </div>
                </div>
              </Popup>
            </CircleMarker>
          ))}

          {showVisits && (data.visits ?? []).map((v, i) => (
            <CircleMarker
              key={`v${i}`}
              center={[v.lat, v.lon]}
              // A named place is drawn a size larger. Naming one is the only
              // thing on this map a person does deliberately, and it should be
              // findable among the hundreds they did not.
              radius={v.named_place ? 9 : 7}
              pathOptions={{ color: chrome.ink, fillColor: chrome.ink, weight: 1, fillOpacity: 0.85 }}
            >
              {/* autoPan off: panning under the finger that opened the popup
                  moves every other marker out from under it. */}
              <Popup autoPan={false} minWidth={200}>
                <VisitPopup visit={v} />
              </Popup>
            </CircleMarker>
          ))}
        </MapContainer>
      </div>

          {showSaved && (data.saved ?? []).map((s) => (
            <CircleMarker
              key={`s${s.id}`}
              center={[s.lat, s.lon]}
              radius={6}
              // Hollow, so a place you chose reads differently from a place
              // you happened to be. Same ink; the fill is the distinction.
              pathOptions={{ color: chrome.ink, weight: 2, fillOpacity: 0 }}
            >
              <Popup autoPan={false}>
                <div className="text-xs">
                  <div className="font-medium">{s.title}</div>
                  {s.address && <div className="text-neutral-500">{s.address}</div>}
                  {s.note && <div className="text-neutral-500 italic">{s.note}</div>}
                  <div className="text-neutral-400 uppercase tracking-[0.1em] text-[10px] mt-1">
                    {s.list_name}
                  </div>
                </div>
              </Popup>
            </CircleMarker>
          ))}

      {/* What the two marks mean. The map has no legend of its own and the
          difference between a dwell and a ping is the whole reading. */}
      <div className="flex items-center gap-4 text-[11px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block h-2.5 w-2.5 rounded-full bg-neutral-900 dark:bg-white" />
          Visit
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block h-1.5 w-1.5 rounded-full bg-neutral-400" />
          Fix
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block h-2.5 w-2.5 rounded-full border-2 border-neutral-900 dark:border-white" />
          Saved
        </span>
      </div>
    </div>
  )
}

export function Location() {
  return (
    <div className="space-y-6">
      <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
        Location
      </h1>
      <PageErrorBoundary>
        <LocationMap />
      </PageErrorBoundary>
    </div>
  )
}

export default Location
