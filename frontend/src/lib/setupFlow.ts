import { createContext } from 'react'
import type { StepKey } from './onboarding'

/** Provided by the dashboard's "Get set up" module, so a Next button inside
 *  it opens the next step in place instead of navigating. Absent elsewhere
 *  (Add data), where the button links to the dashboard. */
export const SetupFlowContext = createContext<{ openStep: (key: string) => void } | null>(null)

/** The dashboard link that opens a step: `/?setup=<key>`. */
export function setupStepPath(key: StepKey | string): string {
  return `/?setup=${encodeURIComponent(key)}`
}
