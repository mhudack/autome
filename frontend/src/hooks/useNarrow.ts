import { useCallback, useSyncExternalStore } from 'react'

/** Tailwind's breakpoints. Below `sm` is a phone; a row whose columns need
 *  more room switches at a wider one (the PharmGKB list, at `lg`). */
const QUERIES = {
  sm: '(min-width: 640px)',
  md: '(min-width: 768px)',
  lg: '(min-width: 1024px)',
} as const

/**
 * True below the breakpoint. For the few layouts CSS can't switch alone,
 * such as a virtualized list whose row height is a number in JS. Use the
 * same breakpoint as the row's Tailwind classes.
 */
export function useNarrow(breakpoint: keyof typeof QUERIES = 'sm'): boolean {
  const query = QUERIES[breakpoint]
  const subscribe = useCallback((onChange: () => void) => {
    let mq: MediaQueryList
    try { mq = window.matchMedia(query) } catch { return () => {} }
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [query])
  const isNarrow = useCallback(() => {
    try { return !window.matchMedia(query).matches } catch { return false }
  }, [query])
  return useSyncExternalStore(subscribe, isNarrow, () => false)
}
