/**
 * Prefetches the entry demo endpoints in parallel with the lazy DemoRoot chunk
 * so /demo avoids a JS → mount → API sequential waterfall.
 *
 * Called only after installDemoFetch() has installed the demo network guard,
 * and sends credentials: 'omit' just like demo/api.ts.
 */
const inflight = new Map<string, Promise<Response>>()

const INITIAL_PATHS = ['/api/demo/profile', '/api/demo/daily?days=90', '/api/demo/workouts?days=90']

export function prefetchDemoData(): void {
  for (const path of INITIAL_PATHS) {
    if (!inflight.has(path)) {
      inflight.set(path, fetch(path, { credentials: 'omit' }))
    }
  }
}

export function takePrefetchedDemo(path: string): Promise<Response> | undefined {
  const p = inflight.get(path)
  if (p) inflight.delete(path)
  return p
}
