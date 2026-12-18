import { useEffect, useState } from 'react'

/** Whether the element is on screen, so an operator list polls only while it
 *  can be read. Without IntersectionObserver, assume it is. */
export function useOnScreen(ref: React.RefObject<HTMLElement | null>): boolean {
  const [on, setOn] = useState(typeof IntersectionObserver === 'undefined')
  useEffect(() => {
    const el = ref.current
    if (!el || typeof IntersectionObserver === 'undefined') return
    const io = new IntersectionObserver(([entry]) => setOn(entry.isIntersecting))
    io.observe(el)
    return () => io.disconnect()
  }, [ref])
  return on
}
