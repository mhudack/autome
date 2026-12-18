import { LabImport } from '../import/LabImport'

/**
 * HUD-21: drop in a lab report and the result is the screen — the parsed
 * panel, what's outside the lab's range first, and PhenoAge if the report has
 * the markers for it. The person never leaves first run to see it.
 *
 * The import itself is Add data's lab row (`components/import/LabImport`),
 * so first run and the hub read a report, and show it, the same way.
 */
export function BloodTestFirst() {
  return <LabImport surface="onboarding" />
}
