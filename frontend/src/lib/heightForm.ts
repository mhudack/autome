import { CM_PER_IN, formatHeight, heightInput, parseNumber, parseHeight, type HeightUnit } from './units'

/** What Health History's height Save does with the boxes (HUD-425 review).
 *  Pure, so `frontend/test_units.py` runs it under node. */
export type HeightSave =
  | { kind: 'unchanged' }
  | { kind: 'save'; cm: number }
  | { kind: 'error'; message: string }

export const HEIGHT_MIN_CM = 100
export const HEIGHT_MAX_CM = 250

/**
 * - Boxes still showing the stored height (180 cm opened in ft-in reads
 *   5 ft 11 in) write nothing: saving them would store 180.3.
 * - Both boxes blank says so. The profile API can't clear a height (it
 *   keeps the old value on a null), so blank is never a silent no-op.
 * - Inches outside 0–11, or a height outside 100–250 cm, are refused.
 */
export function heightSave(text: string, inText: string, unit: HeightUnit, currentCm: number | null): HeightSave {
  const start = heightInput(currentCm, unit)
  if (currentCm != null && text.trim() === start.value && (unit !== 'ftin' || inText.trim() === start.in)) {
    return { kind: 'unchanged' }
  }
  const blank = text.trim() === '' && (unit !== 'ftin' || inText.trim() === '')
  if (blank) return { kind: 'error', message: 'Enter a height.' }
  if (unit === 'ftin' && inText.trim() !== '') {
    const inch = parseNumber(inText)
    if (inch == null || inch < 0 || inch > 11) return { kind: 'error', message: 'Inches are 0 to 11.' }
  }
  const cm = parseHeight(text, unit, inText)
  if (cm == null || cm < HEIGHT_MIN_CM || cm > HEIGHT_MAX_CM) {
    const range = unit === 'ftin'
      ? `${formatHeight(Math.ceil(HEIGHT_MIN_CM / CM_PER_IN) * CM_PER_IN, 'ftin')} and ${formatHeight(Math.floor(HEIGHT_MAX_CM / CM_PER_IN) * CM_PER_IN, 'ftin')}`
      : `${HEIGHT_MIN_CM} and ${HEIGHT_MAX_CM} cm`
    return { kind: 'error', message: `Enter a height between ${range}.` }
  }
  return { kind: 'save', cm }
}
