/**
 * The demo's events (HUD-30, D-12). Three names and nothing about the data:
 * `demo_opened`, `demo_screen_viewed {screen}`, `demo_signup_clicked
 * {placement, target}`. Every event, the pageview included, carries
 * `demo: true`, so a signed-in person browsing the demo isn't counted as
 * using the product. Nobody is identified here: the demo has no AuthProvider
 * and never calls identify(), and PostHog's ids live in memory on a demo page
 * (lib/analytics demoPersistence), so a visit leaves nothing stored.
 */
import { routeShape, track, trackPageview } from '../lib/analytics'

type Props = Record<string, string | number | boolean | null | undefined>

export function demoTrack(event: 'demo_opened' | 'demo_screen_viewed' | 'demo_signup_clicked',
  props: Props = {}, opts: { beacon?: boolean } = {}) {
  track(event, { ...props, demo: true }, opts)
}

/** The screen name for an event: the route shape's second part, or "overview". */
export function demoScreen(pathname: string): string {
  const parts = routeShape(pathname).split('/').filter(Boolean)
  return parts[1] ?? 'overview'
}

export function demoPageview(pathname: string) {
  trackPageview(pathname, { demo: true })
  demoTrack('demo_screen_viewed', { screen: demoScreen(pathname) })
}
