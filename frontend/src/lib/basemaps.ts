import { useQuery } from '@tanstack/react-query'
import { api } from './api'

/** The one basemap the app draws: CARTO's greyscale, light or dark by theme.
 *
 *  CARTO put a key on every tile URL on 2026-09-23. Tiles without one are
 *  still served, but stamped "API KEY REQUIRED" with no map underneath, which
 *  is how the Location page looked for two days. The key lives on the server
 *  as a Fly secret and comes down through `/api/config/basemaps-key`, so the
 *  iOS bundle and the web bundle pick it up without a rebuild.
 *
 *  Returns `null` until the key request settles: mounting the TileLayer
 *  keyless and re-keying it a moment later would fetch every tile twice and
 *  flash the watermark in between. A settled request with no key still
 *  returns a URL — an unkeyed map beats no map.
 */
export const BASEMAP_ATTRIBUTION =
  '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; <a href="https://carto.com/attributions">CARTO</a>'

export function useBasemapUrl(theme: string): string | null {
  const style = theme === 'dark' ? 'dark_all' : 'light_all'
  const { data, isPending } = useQuery({
    queryKey: ['basemaps-key'],
    queryFn: () => api.get<{ key: string | null }>('/api/config/basemaps-key'),
    staleTime: Infinity,
    retry: false,
  })
  if (isPending) return null
  const base = `https://basemaps.cartocdn.com/rastertiles/${style}/{z}/{x}/{y}{r}.png`
  return data?.key ? `${base}?key=${encodeURIComponent(data.key)}` : base
}
