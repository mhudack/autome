/**
 * Gratitude journal (HUD-320, HUD-571): the pure parts. No imports, so
 * frontend/test_gratitude.py can compile and run it alone.
 */

export const GRATITUDE_PREF_KEY = 'gratitude.enabled'
export const GRATITUDE_TIME_KEY = 'gratitude.time'
export const GRATITUDE_PATH = '/gratitude'
export const GRATITUDE_DEFAULT_TIME = '21:00'
export const GRATITUDE_MAX_LEN = 2000
export const GRATITUDE_MAX_ITEMS = 3

/** On only for exactly `true`, as on the server. */
export function isGratitudeEnabled(prefs: Record<string, unknown> | null | undefined): boolean {
  return prefs?.['gratitude.enabled'] === true
}

/** The prompt time as "HH:MM"; the default for anything else. */
export function gratitudeTime(prefs: Record<string, unknown> | null | undefined): string {
  const t = prefs?.['gratitude.time']
  return typeof t === 'string' && /^([01]\d|2[0-3]):[0-5]\d$/.test(t) ? t : GRATITUDE_DEFAULT_TIME
}

/** What a saved entry shows: non-blank trimmed strings (1 for single-field
 *  entries, up to 3 for legacy multi-item entries). */
export function shownItems(items: unknown): string[] {
  if (!Array.isArray(items)) return []
  return items
    .slice(0, GRATITUDE_MAX_ITEMS)
    .filter((s): s is string => typeof s === 'string')
    .map(s => s.trim())
    .filter(s => s !== '')
}

/** Flatten any saved entry (new single-text or legacy 3-item) into the
 *  single textarea's initial text. */
export function toEntryText(items: unknown): string {
  return shownItems(items).join('\n')
}

/** Save is allowed once the field has non-whitespace text. */
export function canSaveGratitude(text: string): boolean {
  return text.trim() !== ''
}

/** The body of the save: a single trimmed string, capped at GRATITUDE_MAX_LEN
 *  Unicode code points (never splitting a UTF-16 emoji surrogate pair). */
export function payloadItems(text: string): string[] {
  return [Array.from(text.trim()).slice(0, GRATITUDE_MAX_LEN).join('').trim()]
}
