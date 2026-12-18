import { useEffect, useRef } from 'react'
import { MapContainer, TileLayer, CircleMarker, Circle, useMap } from 'react-leaflet'
import 'leaflet/dist/leaflet.css'
import type { LatLngBoundsExpression } from 'leaflet'
import { usePanelChrome } from '../charts/panelChrome'
import { useTheme } from '../../contexts/ThemeContext'
import { useBasemapUrl } from '../../lib/basemaps'

export interface PlaceVisitItem {
  id: number
  arrival_utc: string
  departure_utc: string | null
  lat: number
  lon: number
  resolved_place: string | null
}

export interface PlaceSummary {
  id: number
  name: string
  lat: number
  lon: number
  radius_m: number
}

/** Frame the embed once, on the place and everything recorded at it. */
function FitTo({ bounds }: { bounds: LatLngBoundsExpression | null }) {
  const map = useMap()
  const framed = useRef(false)
  useEffect(() => {
    if (!bounds || framed.current) return
    framed.current = true
    map.fitBounds(bounds, { padding: [24, 24], maxZoom: 16 })
  }, [bounds, map])
  return null
}

/** Enough map to recognise where this is.
 *
 *  Deliberately inert — no scroll-wheel zoom, no dragging, no keyboard. It
 *  sits at the top of a page of prose, and a map that pans under a scrolling
 *  finger steals the gesture the reader meant for the page. */
export function PlaceVisitsMap({ place, visits }: {
  place: PlaceSummary
  visits: PlaceVisitItem[]
}) {
  const chrome = usePanelChrome()
  const { theme } = useTheme()
  const tiles = useBasemapUrl(theme)

  const points: [number, number][] = [
    [place.lat, place.lon],
    ...visits.map((v) => [v.lat, v.lon] as [number, number]),
  ]
  const bounds: LatLngBoundsExpression | null = points.length ? points : null

  return (
    <div className="mt-2 overflow-hidden rounded-xl border border-neutral-200 dark:border-neutral-800">
      <MapContainer
        center={[place.lat, place.lon]}
        zoom={16}
        scrollWheelZoom={false}
        dragging={false}
        doubleClickZoom={false}
        zoomControl={false}
        keyboard={false}
        attributionControl={false}
        style={{ height: 240, width: '100%' }}
        className="bg-neutral-100 dark:bg-neutral-900"
      >
        {tiles && <TileLayer key={tiles} url={tiles} />}
        <FitTo bounds={bounds} />

        <Circle
          center={[place.lat, place.lon]}
          radius={place.radius_m}
          pathOptions={{ color: chrome.ink, weight: 1, fillOpacity: 0.06 }}
        />
        {visits.map((v) => (
          <CircleMarker
            key={v.id}
            center={[v.lat, v.lon]}
            radius={3}
            pathOptions={{ color: chrome.ink, fillColor: chrome.ink, weight: 0, fillOpacity: 0.55 }}
          />
        ))}
        <CircleMarker
          center={[place.lat, place.lon]}
          radius={6}
          pathOptions={{ color: chrome.ink, fillColor: chrome.ink, weight: 1, fillOpacity: 0.9 }}
        />
      </MapContainer>
    </div>
  )
}
