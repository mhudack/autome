import { useEffect, useRef, useState, type ReactNode } from 'react'

/**
 * Defers mounting heavy below-the-fold sections (lazy chunks, charts, and
 * their API queries) until the placeholder approaches the viewport.
 *
 * Once triggered, stays mounted so scrolling back up never tears down state.
 * Falls back to immediate rendering when `eager` is true (e.g. `#hash` deep
 * link) or when `IntersectionObserver` is unavailable.
 */
export function DeferredViewport({
  children,
  fallback = null,
  rootMargin = '400px 0px',
  eager = false,
  id,
}: {
  children: ReactNode
  fallback?: ReactNode
  rootMargin?: string
  eager?: boolean
  id?: string
}) {
  const ref = useRef<HTMLDivElement>(null)
  const [visible, setVisible] = useState(
    () => eager || typeof IntersectionObserver === 'undefined',
  )

  useEffect(() => {
    if (eager) {
      setVisible(true)
      return
    }
    if (visible) return
    const el = ref.current
    if (!el || typeof IntersectionObserver === 'undefined') {
      setVisible(true)
      return
    }
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setVisible(true)
          io.disconnect()
        }
      },
      { rootMargin },
    )
    io.observe(el)
    return () => io.disconnect()
  }, [eager, visible, rootMargin])

  if (visible) return <>{children}</>
  return (
    <div ref={ref} id={id}>
      {fallback}
    </div>
  )
}
