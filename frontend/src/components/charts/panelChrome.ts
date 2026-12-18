import { useTheme } from '../../contexts/ThemeContext'
import { ALERT, RANGE_RULE } from './colors'

/** Track + axis colours following the active theme, kept free of Recharts
 *  so non-Recharts SVG/canvas panels (TidesModule, Location, PlaceVisits)
 *  don't pull vendor-charts into their route bundles. */
export function usePanelChrome() {
  const { theme } = useTheme()
  const dark = theme === 'dark'
  return {
    ink: dark ? '#F2F0EB' : '#171918',
    ink2: dark ? '#A8ACA8' : '#4A4D4B',
    ink3: dark ? '#5A5E5B' : '#969894',
    alert: ALERT,
    track: dark ? 'rgba(242,240,235,0.08)' : 'rgba(23,25,24,0.06)',
    axisStroke: dark ? '#5A5E5B' : '#969894',
    rangeRule: dark ? RANGE_RULE.dark : RANGE_RULE.light,
    cursorFill: dark ? 'rgba(242,240,235,0.10)' : 'rgba(23,25,24,0.08)',
  }
}
