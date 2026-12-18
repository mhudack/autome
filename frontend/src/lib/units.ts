/**
 * Display units (HUD-425). Storage is canonical (kg, °C, m and km, cm) and
 * stays that way; these pure functions convert for display and convert what
 * someone types back to canonical. One unit per type, chosen in Settings →
 * Units, so a person can mix them (kg and °F).
 *
 * Rounding, from the spec: kg and lb to 0.1, stone to the nearest whole lb
 * ("15 st 3 lb"), ft-in to the nearest whole inch, km and mi to 0.01 (metres
 * under 1 km). Temperature deltas scale by 1.8 with no +32. Pace and
 * elevation follow the distance unit.
 *
 * No React here: `frontend/test_units.py` compiles this file with esbuild and
 * runs it under node.
 */

export type BodyWeightUnit = 'kg' | 'lb' | 'st'
export type LiftingUnit = 'kg' | 'lb'
export type TemperatureUnit = 'c' | 'f'
export type DistanceUnit = 'km' | 'mi'
export type HeightUnit = 'cm' | 'ftin'
/** Blood-test series: SI as stored, or US conventional (HUD-123). */
export type LabsUnit = 'si' | 'us'

export interface Units {
  body_weight: BodyWeightUnit
  lifting: LiftingUnit
  temperature: TemperatureUnit
  distance: DistanceUnit
  height: HeightUnit
  labs: LabsUnit
}

export type UnitType = keyof Units

/** What the app showed before HUD-425, and what anyone outside the US gets
 *  until they choose. Used only until the preferences load. */
export const METRIC_UNITS: Units = { body_weight: 'kg', lifting: 'kg', temperature: 'c', distance: 'km', height: 'cm', labs: 'si' }

/** The server preference keys (GET returns each resolved; PUT takes them). */
export const BODY_WEIGHT_KEY = 'units.body_weight'
export const LIFTING_KEY = 'units.lifting'
export const TEMPERATURE_KEY = 'units.temperature'
export const DISTANCE_KEY = 'units.distance'
export const HEIGHT_KEY = 'units.height'
export const LABS_KEY = 'units.labs'

/** This device's copy of the last units seen (`useUnits`), so a page
 *  doesn't draw in kg and redraw in lb. It belongs to whoever is signed in:
 *  `lib/signOut.ts` clears it with the other account keys. */
export const UNITS_DEVICE_COPY = 'hh-units'

export const UNIT_KEYS: Record<UnitType, string> = {
  body_weight: BODY_WEIGHT_KEY,
  lifting: LIFTING_KEY,
  temperature: TEMPERATURE_KEY,
  distance: DISTANCE_KEY,
  height: HEIGHT_KEY,
  labs: LABS_KEY,
}

export const UNIT_CHOICES: { [K in UnitType]: readonly Units[K][] } = {
  body_weight: ['kg', 'lb', 'st'],
  lifting: ['kg', 'lb'],
  temperature: ['c', 'f'],
  distance: ['km', 'mi'],
  height: ['cm', 'ftin'],
  labs: ['si', 'us'],
}

/** The resolved units from a preferences answer. A missing or unknown value
 *  (an older server) falls back to metric for that type only. */
export function unitsFromPrefs(prefs: Record<string, unknown> | null | undefined): Units {
  const pick = <K extends UnitType>(type: K): Units[K] => {
    const raw = prefs?.[UNIT_KEYS[type]]
    return (UNIT_CHOICES[type] as readonly unknown[]).includes(raw) ? raw as Units[K] : METRIC_UNITS[type]
  }
  return {
    body_weight: pick('body_weight'),
    lifting: pick('lifting'),
    temperature: pick('temperature'),
    distance: pick('distance'),
    height: pick('height'),
    labs: pick('labs'),
  }
}

// ---------------------------------------------------------------- constants

export const KG_PER_LB = 0.45359237
export const LB_PER_ST = 14
export const M_PER_MI = 1609.344
export const M_PER_FT = 0.3048
export const CM_PER_IN = 2.54

const DASH = '—'
const ok = (v: number | null | undefined): v is number => typeof v === 'number' && Number.isFinite(v)

/** Rounds half away from zero at `d` decimals, on the number's decimal
 *  value (its shortest decimal spelling, so 1.005 is 1.01 and 2.5 is 3,
 *  −2.5 is −3), never `toFixed`, whose binary rounding gives 1.00. This is
 *  the rule `backend/services/units.py` follows, pinned by the shared
 *  `backend/services/units_golden.json` (HUD-425). */
export function roundHalf(v: number, d = 0): number {
  if (!Number.isFinite(v)) return v
  const a = Math.abs(v)
  // Exponent notation (1e-7, 1e21) can't take the decimal shift; there the
  // binary product is as good as the decimal one.
  const r = /e/i.test(String(a))
    ? Math.round(a * 10 ** d) / 10 ** d
    : Number(`${Math.round(Number(`${a}e${d}`))}e-${d}`)
  return v < 0 && r !== 0 ? -r : r
}

/** Rounds to `d` decimals, then drops trailing zeros ("100", "62.5"). */
function trim(v: number, d: number): string {
  const r = roundHalf(v, d)
  return (Object.is(r, -0) ? 0 : r).toLocaleString('en-US', { maximumFractionDigits: d })
}

/** Fixed decimals with thousands separators ("1,204.5"). */
function fixed(v: number, d: number): string {
  const r = roundHalf(v, d)
  return (Object.is(r, -0) ? 0 : r).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d })
}

function sign(v: number): string {
  return v > 0 ? '+' : v < 0 ? '−' : ''
}

/** Text a person typed as a number: "213.2", "213,2" (decimal comma), " 5 ".
 *  Null for anything else, never NaN. */
export function parseNumber(text: string | number | null | undefined): number | null {
  if (typeof text === 'number') return Number.isFinite(text) ? text : null
  if (text == null) return null
  const t = String(text).trim().replace(',', '.')
  if (!/^-?\d*\.?\d+$|^-?\d+\.$/.test(t)) return null
  const v = Number(t)
  return Number.isFinite(v) ? v : null
}

/** Canonical kg to save: three decimals keeps 0.1 lb and whole-lb stone
 *  entries exact on the way back (0.001 kg is 0.002 lb). */
function kg3(v: number): number {
  return roundHalf(v * 1000) / 1000
}

// ---------------------------------------------------------------- body weight

/** Stone and whole pounds, rounded to the nearest pound (14 lb carries). */
export function stoneParts(kg: number): { st: number; lb: number } {
  const totalLb = roundHalf(Math.abs(kg) / KG_PER_LB)
  return { st: Math.floor(totalLb / LB_PER_ST), lb: totalLb % LB_PER_ST }
}

/** kg as the unit's number: kg, lb, or decimal stone (for a chart axis). */
export function toBodyWeight(kg: number, unit: BodyWeightUnit): number {
  if (unit === 'lb') return kg / KG_PER_LB
  if (unit === 'st') return kg / KG_PER_LB / LB_PER_ST
  return kg
}

export function fromBodyWeight(v: number, unit: BodyWeightUnit): number {
  if (unit === 'lb') return v * KG_PER_LB
  if (unit === 'st') return v * LB_PER_ST * KG_PER_LB
  return v
}

/** The short label beside a figure, or above a column of them. */
export function bodyWeightLabel(unit: BodyWeightUnit): string {
  return unit
}

/** The figure and its unit apart, for a `Metric` that sets them in two sizes:
 *  { value: '96.7', unit: 'kg' }, { value: '15 st 3', unit: 'lb' }. */
export function bodyWeightParts(kg: number | null | undefined, unit: BodyWeightUnit, decimals = 1): { value: string; unit: string } {
  if (!ok(kg)) return { value: DASH, unit: unit === 'st' ? 'lb' : unit }
  if (unit === 'st') {
    const { st, lb } = stoneParts(kg)
    return { value: `${kg < 0 ? '−' : ''}${st} st ${lb}`, unit: 'lb' }
  }
  return { value: fixed(toBodyWeight(kg, unit), decimals), unit }
}

/** "96.7 kg", "213.2 lb", "15 st 3 lb". */
export function formatBodyWeight(kg: number | null | undefined, unit: BodyWeightUnit, decimals = 1): string {
  if (!ok(kg)) return DASH
  const p = bodyWeightParts(kg, unit, decimals)
  return `${p.value} ${p.unit}`
}

/** A change in weight: "+1.2 kg", "−2.6 lb"; stone shows pounds under a
 *  stone ("−4 lb") and stone and pounds from there ("−1 st 2 lb").
 *  `signed: false` leaves the sign off (a magnitude, "lost 1.2 kg"). */
export function formatBodyWeightDelta(kg: number | null | undefined, unit: BodyWeightUnit, opts: { signed?: boolean; decimals?: number } = {}): string {
  if (!ok(kg)) return DASH
  const signed = opts.signed ?? true
  const d = opts.decimals ?? 1
  if (unit === 'st') {
    const totalLb = roundHalf(Math.abs(kg) / KG_PER_LB)
    const s = signed && totalLb > 0 ? sign(kg) : ''
    const st = Math.floor(totalLb / LB_PER_ST)
    return st > 0 ? `${s}${st} st ${totalLb % LB_PER_ST} lb` : `${s}${totalLb} lb`
  }
  const v = toBodyWeight(kg, unit)
  const r = roundHalf(Math.abs(v), d)
  return `${signed && r > 0 ? sign(v) : ''}${fixed(r, d)} ${unit}`
}

/** The number a chart plots: kg, or pounds for both lb and stone, so axis
 *  bounds and ticks land on whole pounds; `bodyWeightTick` names them. */
export function chartBodyWeight(kg: number, unit: BodyWeightUnit): number {
  return unit === 'kg' ? kg : kg / KG_PER_LB
}

export function chartBodyWeightToKg(v: number, unit: BodyWeightUnit): number {
  return unit === 'kg' ? v : v * KG_PER_LB
}

/** Axis tick or point label for a `chartBodyWeight` number: "96.7", "213.2",
 *  and for stone "15 st 3". */
export function bodyWeightTick(v: number, unit: BodyWeightUnit, decimals = 1): string {
  if (!Number.isFinite(v)) return ''
  if (unit === 'st') {
    const { st, lb } = stoneParts(chartBodyWeightToKg(v, unit))
    return `${st} st ${lb}`
  }
  return trim(v, decimals)
}

/** What someone typed, back to kg. kg and lb take one field; stone takes
 *  two (`text` is stone, `lbText` pounds; either may be empty, not both). */
export function parseBodyWeight(text: string | number | null | undefined, unit: BodyWeightUnit, lbText?: string | number | null): number | null {
  if (unit === 'st') {
    const blank = (t: unknown) => t == null || String(t).trim() === ''
    if (blank(text) && blank(lbText)) return null
    const st = blank(text) ? 0 : parseNumber(text)
    const lb = blank(lbText) ? 0 : parseNumber(lbText ?? null)
    if (st == null || lb == null || st < 0 || lb < 0) return null
    return kg3((st * LB_PER_ST + lb) * KG_PER_LB)
  }
  const v = parseNumber(text)
  return v == null ? null : kg3(fromBodyWeight(v, unit))
}

/** The text to prefill an input with, from kg: what `parseBodyWeight` reads
 *  back to the same kg at the display's rounding. Stone gives two strings. */
export function bodyWeightInput(kg: number | null | undefined, unit: BodyWeightUnit): { value: string; lb: string } {
  if (!ok(kg)) return { value: '', lb: '' }
  if (unit === 'st') {
    const { st, lb } = stoneParts(kg)
    return { value: String(st), lb: String(lb) }
  }
  return { value: trim(toBodyWeight(kg, unit), 1).replace(/,/g, ''), lb: '' }
}

/** A rate of change per week ("0.5 kg / wk", "1.1 lb / wk"); stone people
 *  read a weekly rate in pounds. */
export function formatBodyWeightRate(kgPerWeek: number, unit: BodyWeightUnit): string {
  if (!ok(kgPerWeek)) return DASH
  const u = unit === 'kg' ? 'kg' : 'lb'
  return `${trim(toBodyWeight(kgPerWeek, u), 1)} ${u} / wk`
}

// ---------------------------------------------------------------- lifting

export function toLift(kg: number, unit: LiftingUnit): number {
  return unit === 'lb' ? kg / KG_PER_LB : kg
}

export function fromLift(v: number, unit: LiftingUnit): number {
  return unit === 'lb' ? v * KG_PER_LB : v
}

/** A load as a bare number ("100", "220.5"): for a cell under a unit header. */
export function liftNumber(kg: number | null | undefined, unit: LiftingUnit): string {
  return ok(kg) ? trim(toLift(kg, unit), 1) : DASH
}

/** "100 kg", "220.5 lb". */
export function formatLift(kg: number | null | undefined, unit: LiftingUnit): string {
  return ok(kg) ? `${liftNumber(kg, unit)} ${unit}` : DASH
}

/** A session's tonnage: "820 kg", "8.4 t"; in pounds, "18,563 lb". */
export function formatVolume(kg: number | null | undefined, unit: LiftingUnit): string {
  if (!ok(kg)) return DASH
  if (unit === 'lb') return `${roundHalf(toLift(kg, 'lb')).toLocaleString('en-US')} lb`
  return kg >= 1000 ? `${fixed(kg / 1000, 1)} t` : `${roundHalf(kg).toLocaleString('en-US')} kg`
}

/** A total in full ("47,303 kg", "104,286 lb"), where a row lists the sum. */
export function formatVolumeFull(kg: number | null | undefined, unit: LiftingUnit): string {
  if (!ok(kg)) return DASH
  return `${roundHalf(toLift(kg, unit)).toLocaleString('en-US')} ${unit}`
}

/** Tonnage on a chart axis: tonnes, or thousands of pounds. */
export function volumeChart(kg: number, unit: LiftingUnit): number {
  return toLift(kg, unit) / 1000
}

export function volumeChartLabel(unit: LiftingUnit): string {
  return unit === 'lb' ? 'k lb' : 't'
}

/** A typed load back to kg (three decimals, so 0.1 lb survives the trip). */
export function parseLift(text: string | number | null | undefined, unit: LiftingUnit): number | null {
  const v = parseNumber(text)
  return v == null ? null : kg3(fromLift(v, unit))
}

/** kg to the text an input shows ("" when there's none). */
export function liftInput(kg: number | null | undefined, unit: LiftingUnit): string {
  return ok(kg) ? trim(toLift(kg, unit), 1).replace(/,/g, '') : ''
}

// ---------------------------------------------------------------- temperature

export function toTemp(c: number, unit: TemperatureUnit): number {
  return unit === 'f' ? c * 1.8 + 32 : c
}

export function tempLabel(unit: TemperatureUnit): string {
  return unit === 'f' ? '°F' : '°C'
}

/** "18°C", "64°F". */
export function formatTemp(c: number | null | undefined, unit: TemperatureUnit, decimals = 0): string {
  return ok(c) ? `${fixed(toTemp(c, unit), decimals)}${tempLabel(unit)}` : DASH
}

/** A difference in temperature: ×1.8, never +32. */
export function toTempDelta(dc: number, unit: TemperatureUnit): number {
  return unit === 'f' ? dc * 1.8 : dc
}

/** "+0.3°C", "−0.5°F". */
export function formatTempDelta(dc: number | null | undefined, unit: TemperatureUnit, decimals = 1): string {
  if (!ok(dc)) return DASH
  const v = toTempDelta(dc, unit)
  const r = roundHalf(Math.abs(v), decimals)
  return `${r > 0 ? sign(v) : ''}${fixed(r, decimals)}${tempLabel(unit)}`
}

// ---------------------------------------------------------------- distance

export function distanceLabel(unit: DistanceUnit): string {
  return unit
}

/** Metres as km or miles, the number only. */
export function toDistance(m: number, unit: DistanceUnit): number {
  return unit === 'mi' ? m / M_PER_MI : m / 1000
}

/** "5.23 km", "640 m" (under 1 km, as before), "3.25 mi". */
export function formatDistance(m: number | null | undefined, unit: DistanceUnit): string {
  if (!ok(m)) return DASH
  // Metres while the rounded figure is under 1 km: 999.5 m is "1.00 km".
  if (unit === 'km' && Math.abs(roundHalf(m)) < 1000) return `${roundHalf(m)} m`
  return `${fixed(toDistance(m, unit), 2)} ${unit}`
}

/** Always in the large unit, two decimals ("0.64 km"), where a column of
 *  them must line up. */
export function formatDistanceLong(m: number | null | undefined, unit: DistanceUnit): string {
  return ok(m) ? `${fixed(toDistance(m, unit), 2)} ${unit}` : DASH
}

/** Distance from kilometres (location days, tide stations): "12 km", "7 mi". */
export function formatKm(km: number | null | undefined, unit: DistanceUnit, decimals = 0): string {
  return ok(km) ? `${fixed(toDistance(km * 1000, unit), decimals)} ${unit}` : DASH
}

/** Elevation and short heights: metres or feet, whole. */
export function formatElevation(m: number | null | undefined, unit: DistanceUnit): string {
  if (!ok(m)) return DASH
  return unit === 'mi' ? `${roundHalf(m / M_PER_FT).toLocaleString('en-US')} ft` : `${roundHalf(m).toLocaleString('en-US')} m`
}

/** Speed from km/h: "32.2 km/h" or "20.0 mph". */
export function formatSpeed(kmh: number | null | undefined, unit: DistanceUnit): string {
  if (!ok(kmh) || kmh < 0) return DASH
  if (unit === 'mi') return `${fixed(kmh * (1000 / M_PER_MI), 1)} mph`
  return `${fixed(kmh, 1)} km/h`
}

/** Seconds per km to "m:ss /km" or "m:ss /mi". */
export function formatPace(secPerKm: number | null | undefined, unit: DistanceUnit): string {
  if (!ok(secPerKm) || secPerKm <= 0) return DASH
  const s = roundHalf(unit === 'mi' ? secPerKm * (M_PER_MI / 1000) : secPerKm)
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')} /${unit}`
}

/** A typed distance (km or mi) back to metres. */
export function parseDistance(text: string | number | null | undefined, unit: DistanceUnit): number | null {
  const v = parseNumber(text)
  if (v == null) return null
  return roundHalf((unit === 'mi' ? v * M_PER_MI : v * 1000) * 10) / 10
}

// ---------------------------------------------------------------- height

/** Feet and whole inches (12 in carries). */
export function heightParts(cm: number): { ft: number; in: number } {
  const totalIn = roundHalf(cm / CM_PER_IN)
  return { ft: Math.floor(totalIn / 12), in: totalIn % 12 }
}

/** "180 cm" (whole cm, as the backend), "5′11″". */
export function formatHeight(cm: number | null | undefined, unit: HeightUnit): string {
  if (!ok(cm)) return DASH
  if (unit === 'ftin') {
    const { ft, in: inch } = heightParts(cm)
    return `${ft}′${inch}″`
  }
  return `${roundHalf(cm)} cm`
}

/** Typed height back to cm (one decimal, the column's precision). ft-in
 *  takes two fields; either may be blank, not both. */
export function parseHeight(text: string | number | null | undefined, unit: HeightUnit, inText?: string | number | null): number | null {
  if (unit === 'ftin') {
    const blank = (t: unknown) => t == null || String(t).trim() === ''
    if (blank(text) && blank(inText)) return null
    const ft = blank(text) ? 0 : parseNumber(text)
    const inch = blank(inText) ? 0 : parseNumber(inText ?? null)
    if (ft == null || inch == null || ft < 0 || inch < 0 || inch > 11) return null
    return roundHalf((ft * 12 + inch) * CM_PER_IN * 10) / 10
  }
  const v = parseNumber(text)
  return v == null ? null : roundHalf(v * 10) / 10
}

/** cm to the input text: { value, in } (in is used by ft-in only). */
export function heightInput(cm: number | null | undefined, unit: HeightUnit): { value: string; in: string } {
  if (!ok(cm)) return { value: '', in: '' }
  if (unit === 'ftin') {
    const p = heightParts(cm)
    return { value: String(p.ft), in: String(p.in) }
  }
  return { value: trim(cm, 1), in: '' }
}

// ---------------------------------------------------------------- a load box

/** A weight box in the workout logger: the text, and the unit it was typed
 *  in. The unit travels with the text, so changing Settings → Units while a
 *  box holds unsaved typing can't save "100" typed as kg as 100 lb. */
export interface LiftBox { text: string; unit: LiftingUnit }

export function liftBox(kg: number | null | undefined, unit: LiftingUnit): LiftBox {
  return { text: liftInput(kg, unit), unit }
}

/** The stored value or the unit changed under the box. Untouched, it redraws
 *  in the current unit; with unsaved typing, it keeps the text and the unit
 *  it was typed in. */
export function followLiftBox(box: LiftBox, dirty: boolean, kg: number | null | undefined, unit: LiftingUnit): LiftBox {
  return dirty ? box : liftBox(kg, unit)
}

/** The kg to save from the box, read in the unit it was typed in. */
export function liftBoxKg(box: LiftBox): number | null {
  return parseLift(box.text, box.unit)
}
