import { GratitudeToday } from './GratitudeCard'

/** Dashboard card (HUD-320): only when switched on in Settings. Off draws
 *  nothing and sends no request beyond the preference. */
export function GratitudeDashboardCard() {
  return <GratitudeToday showTitle />
}
