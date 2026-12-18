/**
 * Scroll `el` to the top of the viewport and keep it there while content
 * above it settles (HUD-548): the Daily Brief's lazily mounted sections grow
 * from skeletons after the first scroll lands, which would push a deep-linked
 * target down. Re-aims on every layout change for `settleMs`, and stops at
 * once if the person scrolls, taps or presses a key themselves.
 */
export function scrollIntoViewSettled(el: HTMLElement, settleMs = 2500): () => void {
  const prefersReduced =
    typeof window !== 'undefined' &&
    window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  el.scrollIntoView({ behavior: prefersReduced ? 'auto' : 'smooth', block: 'start' })
  if (typeof ResizeObserver === 'undefined' || typeof document === 'undefined') {
    return () => {}
  }
  let done = false
  const ro = new ResizeObserver(() => {
    if (!done) el.scrollIntoView({ behavior: 'auto', block: 'start' })
  })
  const stop = () => {
    if (done) return
    done = true
    ro.disconnect()
    window.clearTimeout(timer)
    for (const ev of USER_EVENTS) window.removeEventListener(ev, stop)
  }
  const timer = window.setTimeout(stop, settleMs)
  ro.observe(document.body)
  for (const ev of USER_EVENTS) window.addEventListener(ev, stop, { passive: true, once: true })
  return stop
}

const USER_EVENTS = ['wheel', 'touchstart', 'keydown', 'mousedown'] as const
