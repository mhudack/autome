import { useEffect, useState } from 'react'

/** Pure calculation for unit tests and hook reuse.
 *
 *  When the iOS virtual keyboard opens on a `viewport-fit=cover` page, WebKit
 *  pans the visual viewport downward (`visualViewport.offsetTop > 0`) while
 *  `position: sticky; top: 0` (and `position: fixed; top: 0`) remain anchored
 *  to the layout viewport. Returning `offsetTop` lets the app header stay
 *  pinned flush to the top of the physical screen so page content never slides
 *  into the transparent iOS status bar (HUD-506).
 *
 *  Returns 0 when the user has intentionally pinch-zoomed (`scale > 1.01`). */
export function computeVisualViewportTop(
  vv: { offsetTop: number; scale?: number } | null | undefined,
): number {
  if (!vv) return 0
  if (typeof vv.scale === 'number' && vv.scale > 1.01) return 0
  const top = Number.isFinite(vv.offsetTop) ? vv.offsetTop : 0
  return top > 0.5 ? Math.round(top) : 0
}

/** Track `window.visualViewport.offsetTop` (px, >= 0) while unzoomed so sticky
 *  top chrome stays anchored below the iOS status bar when the virtual keyboard
 *  pans the visual viewport. */
export function useVisualViewportTop(): number {
  const [vvTop, setVvTop] = useState<number>(() =>
    typeof window !== 'undefined' ? computeVisualViewportTop(window.visualViewport) : 0,
  )

  useEffect(() => {
    if (typeof window === 'undefined' || !window.visualViewport) return
    const vv = window.visualViewport
    let rafId = 0

    const sync = () => {
      rafId = 0
      const next = computeVisualViewportTop(vv)
      setVvTop((prev) => (prev === next ? prev : next))
    }

    const schedule = () => {
      if (rafId !== 0) return
      rafId = window.requestAnimationFrame(sync)
    }

    sync()
    vv.addEventListener('scroll', schedule, { passive: true })
    vv.addEventListener('resize', schedule, { passive: true })
    window.addEventListener('scroll', schedule, { passive: true })

    return () => {
      vv.removeEventListener('scroll', schedule)
      vv.removeEventListener('resize', schedule)
      window.removeEventListener('scroll', schedule)
      if (rafId !== 0) window.cancelAnimationFrame(rafId)
    }
  }, [])

  return vvTop
}
