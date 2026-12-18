/**
 * The Add data funnel's client events (HUD-78 §1.4). Enums and booleans
 * only: no filename, no vendor outside an enum, no value, no count. The
 * server sends `import_outcome`; these are the steps before it.
 */
import { track } from './analytics'
import type { ImportType } from './importDetect'

export type HubEntry = 'nav' | 'setup_checklist' | 'empty_state' | 'dna_upgrade' | 'deep_link' | 'other'
export type ChoiceMethod = 'drop' | 'picker'
export type ChoiceSurface = 'hub' | 'row' | 'onboarding'
export type CancelStage = 'confirm' | 'uploading' | 'preview'
export type ResultAction = 'open_data' | 'another'

const ENTRIES: HubEntry[] = ['nav', 'setup_checklist', 'empty_state', 'dna_upgrade', 'deep_link', 'other']

/** The `from=` parameter as an entry. Absent is a deep link (a bookmark, a
 *  typed URL); anything not in the enum is `other`, never passed through. */
export function entryOf(from: string | null): HubEntry {
  if (!from) return 'deep_link'
  return (ENTRIES as string[]).includes(from) ? (from as HubEntry) : 'other'
}

export function hubViewed(entry: HubEntry, typeOpen: string, hasAnyImport: boolean) {
  track('import_hub_viewed', { entry, type_open: typeOpen, has_any_import: hasAnyImport })
}

export function fileChosen(type: ImportType, method: ChoiceMethod, surface: ChoiceSurface, matchedRow: boolean) {
  track('import_file_chosen', { type, method, surface, matched_row: matchedRow })
}

export function importConfirmed(type: ImportType, replaces: boolean) {
  track('import_confirmed', { type, replaces })
}

export function importCanceled(type: ImportType, stage: CancelStage) {
  track('import_canceled', { type, stage })
}

export function resultAction(type: ImportType, action: ResultAction) {
  track('import_result_action', { type, action })
}
