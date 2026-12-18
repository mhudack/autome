/**
 * Hover / touchstart / focus static route-chunk prefetchers (HUD-537).
 *
 * Security invariant: loads ONLY public static JS chunks via dynamic `import()`
 * and NEVER fires authenticated API requests. Each path prefetches at most once.
 */

const prefetched = new Set<string>()

const ROUTE_LOADERS: Record<string, () => Promise<unknown>> = {
  '/': () => import('../pages/Dashboard'),
  '/insights': () => import('../pages/Insights'),
  '/narrative': () => import('../pages/Insights'),
  '/correlations': () => import('../pages/Insights'),
  '/food': () => import('../pages/Food'),
  '/wiki': () => import('../pages/Wiki'),
  '/workouts': () => import('../pages/Workouts'),
  '/blood': () => import('../pages/BloodTests'),
  '/dna': () => import('../pages/DNA'),
  '/oura': () => import('../pages/Oura'),
  '/scales': () => import('../pages/Withings'),
  '/supplements': () => import('../pages/Supplements'),
  '/biological-age': () => import('../pages/BiologicalAge'),
  '/habits': () => import('../pages/Habits'),
  '/mood': () => import('../pages/Mood'),
  '/settings': () => import('../pages/Settings'),
  '/glp1': () => import('../pages/Glp1'),
  '/gratitude': () => import('../pages/Gratitude'),
  '/imaging': () => import('../pages/ImagingPanel'),
  '/health-history': () => import('../pages/HealthHistory'),
  '/summary/doctor': () => import('../pages/DoctorSummary'),
  '/actions': () => import('../pages/Actions'),
}

export function prefetchRouteChunk(path: string): void {
  const clean = path.split(/[?#]/)[0]
  if (prefetched.has(clean)) return
  const loader = ROUTE_LOADERS[clean]
  if (!loader) return
  prefetched.add(clean)
  void loader().catch(() => {
    prefetched.delete(clean)
  })
}
