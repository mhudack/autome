import { useEffect, useState } from 'react'

/** A value that lags behind, so typing doesn't become one request per keypress.
 *
 *  Lived inside useWiki.ts until the workout search needed the same thing.
 *  Pick the delay for what is waiting on it: the wiki's link suggester runs at
 *  80ms because the popover has to feel attached to the keyboard, a list that
 *  redraws underneath you can afford more.
 */
export function useDebouncedValue<T>(value: T, ms: number): T {
  const [debounced, setDebounced] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => setDebounced(value), ms)
    return () => clearTimeout(t)
  }, [value, ms])
  return debounced
}
