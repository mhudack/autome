/**
 * Pages whose address is never sent to analytics, not even as a route shape.
 *
 * `/glp1` (HUD-140): that someone opened a GLP-1 page says they take, or are
 * thinking about, a weight-loss or diabetes medicine. Privacy counsel's call:
 * no GLP-1 event, and the path isn't recorded. lib/analytics drops any event
 * whose page is one of these and strips them from referrers.
 *
 * `/gratitude` (HUD-320): a journal page, dropped the same way.
 *
 * No imports, so frontend/test_glp1.py can compile and run it alone.
 */
const UNRECORDED = ['/glp1', '/gratitude']

/** True for `/glp1`, `/glp1/…` and a full URL on either. */
export function isUnrecordedPath(pathOrUrl: unknown): boolean {
  if (typeof pathOrUrl !== 'string') return false
  let path = pathOrUrl
  const m = /^[a-z][a-z0-9+.-]*:\/\/[^/]*(\/[^?#]*)?/i.exec(pathOrUrl)
  if (m) path = m[1] || '/'
  path = path.split(/[?#]/)[0].toLowerCase().replace(/\/+$/, '') || '/'
  return UNRECORDED.some(p => path === p || path.startsWith(p + '/'))
}
