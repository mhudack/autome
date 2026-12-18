/**
 * /newtab — a browser new-tab page: one public-domain painting, full screen,
 * with the work's label (HUD-416). No clock (HUD-421): the painting has the
 * screen. Unlinked on purpose; it's meant to be set as a homepage or new-tab
 * URL, not found in the nav.
 *
 * The art comes from /api/art/random (The Met and the Cleveland Museum of
 * Art). The next piece is fetched and decoded before it replaces the current
 * one, so "Another" never flashes an empty screen.
 */
import { useCallback, useEffect, useState } from 'react'

interface Artwork {
  id: string
  title: string
  artist: string
  date: string
  medium: string
  museum: string
  image: string
  url: string | null
}

async function fetchArtwork(): Promise<Artwork> {
  const res = await fetch('/api/art/random', { credentials: 'include' })
  if (!res.ok) throw new Error('Failed to load artwork')
  const art: Artwork = await res.json()
  // Decode before showing, so the swap is one frame, not a progressive paint.
  const img = new Image()
  img.referrerPolicy = 'no-referrer'
  img.src = art.image
  await img.decode().catch(() => undefined)
  return art
}

export default function NewTab() {
  const [art, setArt] = useState<Artwork | null>(null)
  const [loading, setLoading] = useState(true)
  const [failed, setFailed] = useState(false)

  const next = useCallback(async () => {
    setLoading(true)
    try {
      setArt(await fetchArtwork())
      setFailed(false)
    } catch {
      setFailed(true)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    document.title = 'New Tab'
    void next()
  }, [next])

  const byline = [art?.artist, art?.date].filter(Boolean).join(', ')

  return (
    <div className="fixed inset-0 bg-neutral-950 text-white overflow-hidden select-none">
      {art && (
        <img
          key={art.id}
          src={art.image}
          alt={art.title}
          referrerPolicy="no-referrer"
          className="absolute inset-0 w-full h-full object-contain px-4 pt-[calc(1rem+env(safe-area-inset-top))] pb-32 sm:px-16 sm:pt-16 sm:pb-36"
        />
      )}

      <div className="absolute inset-x-0 bottom-0 px-4 pb-[calc(1rem+env(safe-area-inset-bottom))] sm:px-8 sm:pb-8 flex items-end justify-between gap-4">
        <div className="min-w-0">
          {art && (
            <>
              <div className="text-base sm:text-lg font-medium line-clamp-2 sm:truncate">{art.title}</div>
              {byline && <div className="text-sm text-neutral-300 line-clamp-2 sm:truncate">{byline}</div>}
              <div className="mt-1 text-xs text-neutral-500 truncate">
                {art.medium && <span>{art.medium} · </span>}
                {art.url ? (
                  <a href={art.url} target="_blank" rel="noopener noreferrer" className="underline decoration-dotted underline-offset-2 hover:decoration-solid hover:text-neutral-300 focus-visible:ring-white">
                    {art.museum}
                  </a>
                ) : art.museum}
              </div>
            </>
          )}
          {failed && !art && <div className="text-sm text-neutral-400">No artwork available</div>}
        </div>
        <button
          type="button"
          onClick={() => void next()}
          disabled={loading}
          className="shrink-0 px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium border border-neutral-700 text-neutral-300 hover:border-white hover:text-white disabled:opacity-50 focus-visible:ring-white"
        >
          {loading ? 'Loading…' : failed ? 'Try again' : 'Another'}
        </button>
      </div>
    </div>
  )
}
