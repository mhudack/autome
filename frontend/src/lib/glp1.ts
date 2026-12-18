import type { Glp1Lab } from '../hooks/useGlp1'

/**
 * GLP-1 tracking (HUD-140): the pure logic behind the dashboard card and the
 * /glp1 page. No React, no fetch, no imports, so frontend/test_glp1.py can
 * compile this file alone and run it under node.
 *
 * Everything here formats or arranges what the server sent. The schedule
 * (next dose due), the prompts and the period counts are the server's; the
 * client never works one out for itself. The two things computed here are
 * arithmetic the form has to show before anything is saved: units to mg, and
 * whether a dose is a labeled step.
 */

export type Glp1Route = 'injection' | 'oral'
export type Glp1Schedule = 'weekly' | 'daily' | 'every_n_days'
export type DoseStatus = 'taken' | 'late' | 'missed'
export type PromptId = 'A' | 'B' | 'D' | 'E'
/** Whose label the dose checks use (HUD-146). */
export type Glp1Region = 'US' | 'UK' | 'EU'
export const GLP1_REGIONS: Glp1Region[] = ['US', 'UK', 'EU']
export const GLP1_REGION_KEY = 'glp1.region'

export function isGlp1Region(v: unknown): v is Glp1Region {
  return v === 'US' || v === 'UK' || v === 'EU'
}

/** One product's label in one region (`labels` in the catalog). */
export interface Glp1RegionLabel {
  region: Glp1Region
  status: 'authorized' | 'discontinued' | 'not_authorized' | string
  authorized: boolean
  name: string
  brands?: string[] | null
  steps_mg?: number[] | null
  max_mg?: number | null
  presentations?: string | null
  missed_dose?: string | null
  source?: string | null
  verified?: boolean | null
}

/** One medicine in the catalog (`GET /api/glp1/catalog`,
 *  docs/plans/hud-140-api.md). */
export interface Glp1Drug {
  id: string
  /** The name the warnings use: "Ozempic injection". */
  label: string
  generic?: string | null
  /** Brand names, searched alongside the generic. */
  brands?: string[] | null
  /** Null when the person chooses (compounded semaglutide, other). */
  route?: Glp1Route | null
  routes?: Glp1Route[] | null
  schedule?: Glp1Schedule | null
  steps_mg?: number[] | null
  max_mg?: number | null
  /** Compounded medicines are checked against the molecule's maximum for the
   *  route they're taken by. */
  max_mg_by_route?: Partial<Record<Glp1Route, number>> | null
  compounded?: boolean
  /** True only for "Other / investigational": a typed name, no steps, never
   *  warned. */
  custom_name?: boolean
  prescribing_info_url?: string | null
  // HUD-146. The fields above (steps_mg, max_mg, max_mg_by_route) are
  // already the label for the person's region: the region's own when the
  // product is authorized there, the US label when it isn't.
  /** The person's region. */
  region?: Glp1Region | null
  /** Which label the steps and maximum come from; null for compounded and other. */
  label_region?: Glp1Region | null
  /** The name in the person's region: "Rybelsus (1.5 mg start)" in the UK. */
  region_label?: string | null
  authorized?: boolean | null
  /** "Not authorized in the UK", "Discontinued in the UK", or null. */
  region_tag?: string | null
  missed_dose?: string | null
  presentations?: string | null
  label_source?: string | null
  labels?: Partial<Record<Glp1Region, Glp1RegionLabel>> | null
}

/** The picker's name for a medicine: its name in the person's region. */
export function pickerLabel(drug: Pick<Glp1Drug, 'label' | 'region_label'>): string {
  return drug.region_label || drug.label
}

/** "Other / investigational". */
export function isCustomDrug(drug: Pick<Glp1Drug, 'id' | 'custom_name'> | null | undefined): boolean {
  return !!drug && (drug.custom_name === true || drug.id === 'other')
}

export interface Glp1Regimen {
  id: number
  drug_id: string
  /** The catalog label, or the typed name for "other". */
  label?: string | null
  custom_name?: string | null
  compounded?: boolean
  route: Glp1Route
  dose_mg: number
  entered_units?: number | null
  concentration_mg_per_ml?: number | null
  schedule: Glp1Schedule
  interval_days?: number | null
  weekday?: number | null
  started_on: string
  ended_on?: string | null
  has_doses?: boolean | null
  warnings?: { code: string; message: string; label_region?: Glp1Region | null }[] | null
  prescribing_info_url?: string | null
  /** HUD-146: the missed-dose rule on the label the checks use. */
  missed_dose?: string | null
  label_region?: Glp1Region | null
  region_tag?: string | null
}

/** The server's schedule for one open regimen (`next_doses` in `GET /`). */
export interface Glp1NextDose {
  regimen_id: number
  date?: string | null
  due_today?: boolean | null
  days_until?: number | null
  /** The latest taken or late dose, or null. */
  last_dose?: Pick<Glp1Dose, 'local_date' | 'dose_mg' | 'status'> | null
}

export interface Glp1Dose {
  id: number
  regimen_id: number
  status: DoseStatus
  taken_at?: string | null
  tz?: string | null
  local_date: string
  dose_mg?: number | null
  site?: string | null
  note?: string | null
}

// ─── Numbers ──────────────────────────────────────────────────────────────

/** 0.25 → "0.25", 1 → "1", 1.70 → "1.7". At most three places. */
export function formatMg(mg: number | null | undefined): string {
  if (mg == null || !isFinite(mg)) return '--'
  return String(Math.round(mg * 1000) / 1000)
}

const near = (a: number, b: number) => Math.abs(a - b) < 1e-6

/** U-100 syringe units at a concentration, as mg: 1 unit is 0.01 mL.
 *  Null unless both are there and inside the server's bounds (G6). */
export function unitsToMg(units: number | null | undefined, mgPerMl: number | null | undefined): number | null {
  if (units == null || mgPerMl == null || !isFinite(units) || !isFinite(mgPerMl)) return null
  if (units <= 0 || units > 100 || mgPerMl <= 0 || mgPerMl > 100) return null
  return Math.round(units * 0.01 * mgPerMl * 10000) / 10000
}

/** A typed number, or null for blank or junk. */
export function parseNumber(s: string): number | null {
  const t = s.trim().replace(',', '.')
  if (!t) return null
  const n = Number(t)
  return isFinite(n) ? n : null
}

/** The labeled maximum for this medicine by this route, if it has one. */
export function maxFor(drug: Glp1Drug, route: Glp1Route): number | null {
  const byRoute = drug.max_mg_by_route?.[route]
  if (byRoute != null) return byRoute
  return drug.max_mg ?? null
}

/** The soft warning under a dose. It warns and the dose still saves.
 *  Above the maximum first: 3 mg of Ozempic is both off-step and over the
 *  maximum, and the maximum is the one worth saying.
 *
 *  The same wording as the server's (backend/services/glp1/catalog.py
 *  warnings(); frontend/test_glp1.py checks the two agree for every product
 *  in every region). The catalog has already resolved the steps and the
 *  maximum to the person's region. A US person on a US label reads the
 *  HUD-140 wording; anyone else is told which label. */
export function doseWarning(drug: Glp1Drug | null | undefined, route: Glp1Route, mg: number | null): string | null {
  if (!drug || mg == null || mg <= 0 || isCustomDrug(drug)) return null
  const labelRegion = drug.compounded ? null : (drug.label_region ?? null)
  const region = isGlp1Region(drug.region) ? drug.region : 'US'
  const name = labelRegion && labelRegion === region ? pickerLabel(drug) : drug.label
  const plain = !labelRegion || (region === 'US' && labelRegion === 'US')
  const max = maxFor(drug, route)
  if (max != null && mg > max + 1e-6) {
    return plain
      ? `Above the labeled maximum for ${name} (${formatMg(max)} mg).`
      : `Above the ${labelRegion} labeled maximum for ${name}: ${formatMg(max)} mg.`
  }
  const steps = drug.compounded ? null : drug.steps_mg
  if (steps && steps.length && !steps.some(s => near(s, mg))) {
    const joined = steps.map(formatMg).join(', ')
    return plain
      ? `Not a labeled step for ${name} (${joined} mg).`
      : `Not a step on the ${labelRegion} label for ${name}: ${joined} mg.`
  }
  return null
}

/** The picker searches brand and generic names, every country's together.
 *  The custom "Other" entry always matches. */
export function matchesDrug(drug: Glp1Drug, query: string): boolean {
  const q = query.trim().toLowerCase()
  // "Other" always stays in the list: what was typed becomes its name.
  if (!q || isCustomDrug(drug)) return true
  const regional = Object.values(drug.labels ?? {}).flatMap(l => l?.brands ?? [])
  return [drug.label, drug.region_label, drug.generic, ...(drug.brands ?? []), ...regional]
    .some(s => typeof s === 'string' && s.toLowerCase().includes(q))
}

/** Routes the person can pick for a medicine. */
export function routesFor(drug: Glp1Drug): Glp1Route[] {
  if (drug.routes && drug.routes.length) return drug.routes
  if (drug.route) return [drug.route]
  return ['injection', 'oral']
}

// ─── Dates ────────────────────────────────────────────────────────────────
//
// Calendar days are strings, and stay strings: no Date, so no zone can move
// a dose logged at 23:30 in New York onto the next day in London.

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** "Oct 9", with the year only when it isn't `relativeTo`'s. */
export function shortDate(day: string, relativeTo?: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(day)
  if (!m) return day
  const base = `${MONTHS[Number(m[2]) - 1]} ${Number(m[3])}`
  if (relativeTo && relativeTo.slice(0, 4) !== m[1]) return `${base}, ${m[1]}`
  return base
}

const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']

/** "Sun, Oct 12". The weekday is worked out from the string in UTC, which
 *  is exact for a calendar day and depends on no one's zone. */
export function weekdayDate(day: string, relativeTo?: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day)
  if (!m) return day
  const wd = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).getUTCDay()
  return `${WEEKDAYS[wd]}, ${shortDate(day, relativeTo)}`
}

/** The dashboard card's headline figure for the next dose: "Today" or
 *  "Sun, Oct 12". Null when the server gave no date. */
export function nextDoseFigure(next: Pick<Glp1NextDose, 'date' | 'due_today'> | null | undefined, today: string): string | null {
  if (!next?.date) return null
  if (next.due_today === true || next.date === today) return 'Today'
  return weekdayDate(next.date, today)
}

/** The muted word beside the headline figure: "Due" when the date has
 *  passed, "Next dose" otherwise. Never "overdue" or "missed": the date
 *  says it (physician). */
export function nextDoseFrame(nextDate: string | null | undefined, today: string): 'Due' | 'Next dose' {
  return nextDate && nextDate < today ? 'Due' : 'Next dose'
}

/** "Due today" or "Due Oct 9", from the server's next dose. A date in the
 *  past still reads "Due Oct 9": the date says it, and nothing more is. */
export function dueLabel(next: Pick<Glp1NextDose, 'date' | 'due_today'> | null | undefined, today: string): string | null {
  if (!next?.date) return null
  if (next.due_today === true || next.date === today) return 'Due today'
  return `Due ${shortDate(next.date, today)}`
}

/** "Last dose Oct 2, 1 mg"; a missed one says so and has no amount. */
export function lastDoseLabel(dose: Pick<Glp1Dose, 'local_date' | 'dose_mg' | 'status'> | null | undefined, today: string): string | null {
  if (!dose) return null
  if (dose.status === 'missed') return `Missed ${shortDate(dose.local_date, today)}`
  const mg = dose.dose_mg != null ? `, ${formatMg(dose.dose_mg)} mg` : ''
  return `Last dose ${shortDate(dose.local_date, today)}${mg}`
}

// ─── Regimens ─────────────────────────────────────────────────────────────

export function drugLabel(reg: Pick<Glp1Regimen, 'drug_id' | 'custom_name' | 'label'>, drugs: Glp1Drug[] | undefined): string {
  if (reg.label) return reg.label
  const drug = drugs?.find(d => d.id === reg.drug_id)
  if (isCustomDrug(drug) || reg.drug_id === 'other') return reg.custom_name || 'Other'
  return drug?.label ?? reg.custom_name ?? reg.drug_id
}

/** "Ozempic injection 1 mg". */
export function regimenTitle(reg: Glp1Regimen, drugs: Glp1Drug[] | undefined): string {
  return `${drugLabel(reg, drugs)} ${formatMg(reg.dose_mg)} mg`
}

export function isOpen(reg: Glp1Regimen): boolean {
  return !reg.ended_on
}

/** One medicine's series: its catalog id, plus the typed name for "other".
 *  A dose change keeps the series; a new medicine starts another. */
export function seriesKey(reg: Pick<Glp1Regimen, 'drug_id' | 'custom_name'>): string {
  return reg.drug_id === 'other' ? `other:${reg.custom_name ?? ''}` : reg.drug_id
}

/** The medicines to choose between when logging a dose: one per series,
 *  each represented by its newest regimen, open ones first. */
export function doseSeries(regimens: Glp1Regimen[]): Glp1Regimen[] {
  const newest = new Map<string, Glp1Regimen>()
  for (const r of regimens) {
    const k = seriesKey(r)
    const cur = newest.get(k)
    if (!cur || r.started_on > cur.started_on || (r.started_on === cur.started_on && r.id > cur.id)) newest.set(k, r)
  }
  return [...newest.values()].sort((a, b) =>
    Number(isOpen(b)) - Number(isOpen(a)) || b.started_on.localeCompare(a.started_on))
}

/** The regimen of this series that covers `day`: started on or before it,
 *  not ended before it. A dose logged for last week goes to last week's
 *  dose, not today's. */
export function regimenForDate(regimens: Glp1Regimen[], key: string, day: string): Glp1Regimen | null {
  const covering = regimens.filter(r =>
    seriesKey(r) === key && r.started_on <= day && (!r.ended_on || r.ended_on >= day))
  covering.sort((a, b) => b.started_on.localeCompare(a.started_on) || b.id - a.id)
  return covering[0] ?? null
}

export interface SeriesMarker {
  date: string
  regimen_id?: number | null
  /** `start` is a medicine's first regimen ("1 mg"); `change` a dose change
   *  on the same one ("0.5 → 1 mg"). */
  kind?: 'start' | 'change' | string | null
  label?: string | null
}

export interface Marker {
  date: string
  label: string
}

/** The chart's marker text. A dose change is the server's "0.5 → 1 mg"; a
 *  start names the medicine too, because a new drug starts its own series
 *  and "1 mg" alone doesn't say of what. */
export function markerLabels(markers: SeriesMarker[], regimens: Glp1Regimen[], drugs: Glp1Drug[] | undefined): Marker[] {
  const byId = new Map(regimens.map(r => [r.id, r]))
  return markers
    .filter(m => !!m.date && !!m.label)
    .map(m => {
      const reg = m.regimen_id != null ? byId.get(m.regimen_id) : undefined
      const label = m.kind === 'start' && reg ? `${drugLabel(reg, drugs)} ${m.label}` : m.label!
      return { date: m.date, label }
    })
}

export interface PlacedMarker extends Marker {
  /** Which side of its rule the label sits on: right of it in the left half
   *  of the axis, left of it in the right half, so it never runs off the end. */
  side: 'right' | 'left'
  /** False when it would collide with a label already placed; the rule is
   *  still drawn and the tooltip still names it. */
  labeled: boolean
}

/** Where each marker's label goes on an axis of `dates`. Widths are
 *  estimated for a phone-width plot (about 300px, 10px mono at ~6px a
 *  character), the narrowest the chart is drawn at. */
export function placeMarkers(markers: Marker[], dates: string[], plotPx = 300): PlacedMarker[] {
  const n = dates.length
  const index = new Map(dates.map((d, i) => [d, i]))
  const kept: { from: number; to: number }[] = []
  return [...markers]
    .filter(m => index.has(m.date))
    .sort((a, b) => a.date.localeCompare(b.date))
    .map(m => {
      const x = n > 1 ? index.get(m.date)! / (n - 1) : 0
      const side: 'right' | 'left' = x > 0.5 ? 'left' : 'right'
      const w = (m.label.length * 6 + 8) / plotPx
      const span = side === 'right' ? { from: x, to: x + w } : { from: x - w, to: x }
      const labeled = !kept.some(k => span.from < k.to && k.from < span.to)
      if (labeled) kept.push(span)
      return { ...m, side, labeled }
    })
}

// ─── The card ─────────────────────────────────────────────────────────────

/** `glp1.enabled` is on only for exactly `true`, as on the server. */
export function isGlp1Enabled(prefs: Record<string, unknown> | null | undefined): boolean {
  return prefs?.['glp1.enabled'] === true
}

// ─── The setup question (HUD-143) ─────────────────────────────────────────

/** Set to true once the person has answered the setup checklist's question,
 *  yes or no, so it isn't asked again. A plain preference: PUT
 *  /api/preferences sends no analytics event for any key. */
export const GLP1_SETUP_ANSWERED_KEY = 'glp1.setup_answered'

/**
 * Whether the setup checklist asks about GLP-1 tracking: only someone who
 * hasn't answered it and doesn't already have tracking on. Undefined while
 * the preferences are loading. Preferences that failed to load ask nothing:
 * a failure isn't "not answered".
 */
export function glp1SetupQuestionShown(
  prefs: Record<string, unknown> | null | undefined,
  failed: boolean,
): boolean | undefined {
  if (failed) return false
  if (!prefs) return undefined
  if (isGlp1Enabled(prefs)) return false
  return prefs[GLP1_SETUP_ANSWERED_KEY] !== true
}

/** The preferences one answer writes: yes turns tracking on, as the
 *  Settings switch does; no leaves it off and only records the answer. */
export function glp1SetupAnswer(yes: boolean): Record<string, boolean> {
  return yes
    ? { 'glp1.enabled': true, [GLP1_SETUP_ANSWERED_KEY]: true }
    : { [GLP1_SETUP_ANSWERED_KEY]: true }
}

export interface CardRow {
  regimenId: number
  title: string
  /** The server's next date, for ordering. */
  nextDate: string | null
  /** "Today" or "Sun, Oct 12". */
  figure: string | null
  next: string | null
  last: string | null
  /** The latest taken or late dose's day. */
  lastDate: string | null
}

/** The card's one headline: the medicine whose next dose comes first (one
 *  with no date last), and how many other medicines there are. */
export function cardHeadline(rows: CardRow[]): { row: CardRow; others: number } | null {
  if (!rows.length) return null
  const sorted = rows.toSorted((a, b) =>
    (a.nextDate ?? '9999').localeCompare(b.nextDate ?? '9999') || a.regimenId - b.regimenId)
  return { row: sorted[0], others: rows.length - 1 }
}

/** The card's one secondary line: "Ozempic injection 1 mg · last Oct 2",
 *  with "+1 more" when there's another medicine. */
export function cardSubline(h: { row: CardRow; others: number }, today: string): string {
  const parts = [h.row.title]
  if (h.row.lastDate) parts.push(`last ${shortDate(h.row.lastDate, today)}`)
  if (h.others > 0) parts.push(`+${h.others} more`)
  return parts.join(' · ')
}

export type Glp1View =
  | { kind: 'hidden' }
  | { kind: 'loading' }
  | { kind: 'error' }
  | { kind: 'empty' }
  | { kind: 'active'; rows: CardRow[] }

export interface Glp1ViewInput {
  /** Undefined while preferences load: draw nothing rather than flash. */
  enabled: boolean | undefined
  /** `not_found` is a confirmed 404, which is the feature being off. */
  status: 'pending' | 'success' | 'error' | 'not_found'
  regimens?: Glp1Regimen[] | null
  nextDoses?: Glp1NextDose[] | null
  drugs?: Glp1Drug[]
  today: string
}

/** What the dashboard card and the page header show. */
export function glp1View(input: Glp1ViewInput): Glp1View {
  if (input.enabled !== true) return { kind: 'hidden' }
  if (input.status === 'not_found') return { kind: 'hidden' }
  if (input.status === 'pending') return { kind: 'loading' }
  if (input.status === 'error') return { kind: 'error' }
  const open = (input.regimens ?? []).filter(isOpen)
  if (!open.length) return { kind: 'empty' }
  const next = input.nextDoses ?? []
  return {
    kind: 'active',
    rows: open.map(r => {
      const n = next.find(x => x.regimen_id === r.id)
      return {
        regimenId: r.id,
        title: regimenTitle(r, input.drugs),
        nextDate: n?.date ?? null,
        figure: nextDoseFigure(n, input.today),
        next: dueLabel(n, input.today),
        last: lastDoseLabel(n?.last_dose, input.today),
        lastDate: n?.last_dose?.local_date ?? null,
      }
    }),
  }
}

/** Newest first by day, then by time; a missed dose has no time. */
export function sortDoses(doses: Glp1Dose[]): Glp1Dose[] {
  return doses.toSorted((a, b) =>
    b.local_date.localeCompare(a.local_date)
    || (b.taken_at ?? '').localeCompare(a.taken_at ?? '')
    || b.id - a.id)
}

// ─── Sites ────────────────────────────────────────────────────────────────

export const SITES = [
  'abdomen_left', 'abdomen_right', 'thigh_left', 'thigh_right', 'upper_arm_left', 'upper_arm_right',
] as const
export type Site = typeof SITES[number]

export function siteLabel(site: string | null | undefined): string {
  if (!site) return '--'
  const m = /^(abdomen|thigh|upper_arm)_(left|right)$/.exec(site)
  if (!m) return site
  const part = m[1] === 'upper_arm' ? 'Upper arm' : m[1] === 'abdomen' ? 'Abdomen' : 'Thigh'
  return `${part}, ${m[2]}`
}

/** Where each site sits on the front-view map, in a 100 × 200 box. "Left" is
 *  the person's left, which is the viewer's right. */
export const SITE_SPOTS: Record<Site, { x: number; y: number }> = {
  abdomen_right: { x: 41, y: 92 },
  abdomen_left: { x: 59, y: 92 },
  thigh_right: { x: 40, y: 135 },
  thigh_left: { x: 60, y: 135 },
  upper_arm_right: { x: 24, y: 62 },
  upper_arm_left: { x: 76, y: 62 },
}

/** A dot fades over eight weeks and never below this, so an old one stays seen. */
const SITE_FADE_DAYS = 56
const SITE_MIN_OPACITY = 0.15

export interface SiteDot { site: Site; date: string; opacity: number }

/** Every taken or late injection with a site the map knows becomes a dot,
 *  newest first; the rest are listed by name. Nothing here ranks a site or
 *  picks one: where to inject next is not ours to suggest. */
export function siteMap(
  doses: Pick<Glp1Dose, 'site' | 'local_date' | 'status'>[],
  today: string,
): { dots: SiteDot[]; unmapped: { site: string; date: string }[] } {
  const known = new Set<string>(SITES)
  const dots: SiteDot[] = []
  const unmapped: { site: string; date: string }[] = []
  const rows = doses
    .filter(d => !!d.site && d.status !== 'missed')
    .sort((a, b) => b.local_date.localeCompare(a.local_date))
  for (const d of rows) {
    if (known.has(d.site!)) {
      const age = Math.max(0, daysBetween(d.local_date, today))
      dots.push({ site: d.site as Site, date: d.local_date,
        opacity: Math.max(SITE_MIN_OPACITY, 1 - age / SITE_FADE_DAYS) })
    } else {
      unmapped.push({ site: d.site!, date: d.local_date })
    }
  }
  return { dots, unmapped }
}

function daysBetween(a: string, b: string): number {
  return Math.round((Date.parse(`${b}T00:00:00Z`) - Date.parse(`${a}T00:00:00Z`)) / 86400000)
}

// ─── Labs and weekly means (HUD-150) ──────────────────────────────────────

export interface LabChart {
  id: string
  name: string
  unit: string | null
  points: { date: string; value: number }[]
  low: number | null
  high: number | null
  /** The newest result's range as printed: "<5.7" has a comparator. */
  comparator: string | null
  /** True when the results' printed ranges differ (another lab, assay or
   *  age band); the band is then not drawn, since one range would judge
   *  results against a range their lab never printed. */
  rangesDiffer: boolean
  /** Results in another unit than the newest, left off the chart. */
  otherUnit: number
}

const LAB_CHART_IDS = ['glucose', 'ldl_cholesterol', 'triglycerides', 'alt']

/** One mini chart per lab with a result in the window (HbA1c is a
 *  before/after, not a chart). Values are in the person's lab units (the server converts); only
 *  results in the newest result's unit are drawn, so two units never share
 *  an axis. The band is the newest result's own printed range. */
export function labCharts(labs: Glp1Lab[], from: string, to: string): LabChart[] {
  const out: LabChart[] = []
  for (const id of LAB_CHART_IDS) {
    const rows = labs
      .filter(l => l.canonical_id === id && typeof l.value === 'number' && l.date >= from && l.date <= to)
      .sort((a, b) => a.date.localeCompare(b.date))
    if (!rows.length) continue
    const newest = rows[rows.length - 1]
    const same = rows.filter(l => (l.unit ?? null) === (newest.unit ?? null))
    const key = (l: Glp1Lab) => `${l.reference_low ?? ''}|${l.reference_high ?? ''}|${l.range_comparator ?? ''}`
    out.push({
      id, name: newest.name, unit: newest.unit ?? null,
      points: same.map(l => ({ date: l.date, value: l.value as number })),
      low: newest.reference_low ?? null, high: newest.reference_high ?? null,
      comparator: newest.range_comparator ?? null,
      rangesDiffer: same.some(l => key(l) !== key(newest)),
      otherUnit: rows.length - same.length,
    })
  }
  return out
}

/** Weekly means of a daily series: blocks of seven days from the first day
 *  (so a different range moves the blocks), placed on the block's first day.
 *  A block with fewer than three readings, a short last one included, is null:
 *  a mean of two days isn't a week. Feed it each day's own readings, not a
 *  rolling mean, which one weigh-in fills across a week. */
const WEEK_MIN_READINGS = 3

export function weeklyMeans(dates: string[], values: (number | null)[]): (number | null)[] {
  const out: (number | null)[] = dates.map(() => null)
  for (let i = 0; i < dates.length; i += 7) {
    const v = values.slice(i, i + 7).filter((x): x is number => x != null)
    if (v.length >= WEEK_MIN_READINGS) out[i] = v.reduce((a, b) => a + b, 0) / v.length
  }
  return out
}

// ─── Side effects and prompts ─────────────────────────────────────────────

export const SEVERITY_LABELS = ['None', 'Mild', 'Moderate', 'Severe'] as const

/** The symptoms the server accepts, in its order, with their labels.
 *  `binary`: ticked or not, stored as 3 or 0 (the API's rule). */
export const SYMPTOMS: { id: string; label: string; binary?: boolean }[] = [
  { id: 'nausea', label: 'Nausea' },
  { id: 'vomiting', label: 'Vomiting' },
  { id: 'diarrhea', label: 'Diarrhea' },
  { id: 'constipation', label: 'Constipation' },
  { id: 'heartburn', label: 'Heartburn' },
  { id: 'fatigue', label: 'Fatigue' },
  { id: 'headache', label: 'Headache' },
  { id: 'abdominal_pain', label: 'Abdominal pain' },
  { id: 'cannot_keep_fluids_down', label: "Can't keep fluids down", binary: true },
]

/** The prompts, word for word (spec, as amended by the pre-build decisions).
 *  Which ones show is the server's call; this is only their text. */
export const PROMPT_TEXT: Record<PromptId, string> = {
  A: 'Severe abdominal pain can be serious. Contact a clinician promptly.',
  B: 'Vomiting or being unable to keep fluids down can be serious. Contact a clinician promptly.',
  D: 'Insulin or a sulfonylurea taken with a GLP-1 medicine can raise the chance of low blood sugar. Talk to your prescriber.',
  E: 'Tell the team doing your procedure that you take a GLP-1 medicine. It slows stomach emptying, which matters for sedation.',
}

/** The fixed line beside "Prescribing information". Not a switch, not stored. */
export const PREGNANCY_LINE = "If you're pregnant or trying to conceive, talk to your prescriber about this medicine."

export const ABOUT_LINE = "GLP-1 tracking records what you log. It isn't medical advice."

/** The prompts the server says to show, as their fixed text, in a fixed
 *  order. Takes the server's `{id, text, until}` objects (or bare ids); an id
 *  this app doesn't know is dropped rather than drawn from unknown text. */
export function promptLines(prompts: unknown): string[] {
  if (!Array.isArray(prompts)) return []
  const ids = new Set(prompts.map(p => (p && typeof p === 'object' ? (p as { id?: unknown }).id : p)))
  return (['A', 'B', 'D', 'E'] as PromptId[])
    .filter(id => ids.has(id))
    .map(id => PROMPT_TEXT[id])
}

// ─── Charts ───────────────────────────────────────────────────────────────

/** A number or null. Missing, blank and non-numeric are all null, so a day
 *  without data is a gap on the chart and never a 0. */
export function gap(v: unknown): number | null {
  return typeof v === 'number' && isFinite(v) ? v : null
}

/** `protein_floor` from `/series`. */
export interface ProteinFloor {
  g_per_kg?: number | null
  grams?: number | null
  /** The weight the floor uses: the adjusted body weight when `adjusted`. */
  weight_kg?: number | null
  weighed_on?: string | null
  /** The day this describes: the last day in range with a weight. */
  as_of?: string | null
  /** `7_day_mean`. */
  basis?: string | null
  /** BMI ≥ 30 with a height on record. */
  adjusted?: boolean | null
  /** The scale reading. */
  actual_weight_kg?: number | null
}

/** "1.2 g/kg at 75.5 kg, 7-day mean to Aug 14": the floor on the last day
 *  in range with a weight (`as_of`). "adjusted" when the adjusted body
 *  weight is used. Null without a weight. */
export function floorCaption(
  f: ProteinFloor | null | undefined,
  today: string,
  /** The weight in the person's unit (HUD-425); the rate stays g/kg. */
  weight: (kg: number) => string = (kg) => `${kg.toFixed(1)} kg`,
): string | null {
  if (!f || f.weight_kg == null) return null
  const per = f.g_per_kg ?? 1.2
  const adj = f.adjusted ? ' adjusted' : ''
  const when = f.basis === '7_day_mean' && f.as_of
    ? `, 7-day mean to ${shortDate(f.as_of, today)}`
    : f.weighed_on ? `, weighed ${shortDate(f.weighed_on, today)}` : ''
  return `${per} g/kg at ${weight(f.weight_kg)}${adj}${when}`
}

/** The floor in grams: the server's, or the rate × the caption's weight. */
export function floorGrams(f: ProteinFloor | null | undefined): number | null {
  if (!f) return null
  if (f.grams != null) return f.grams
  if (f.weight_kg == null) return null
  return Math.round((f.g_per_kg ?? 1.2) * f.weight_kg)
}

/** "1.34" g/kg, or "--". */
export function formatGPerKg(v: number | null | undefined): string {
  return v == null || !isFinite(v) ? '--' : v.toFixed(2)
}

// ─── Side effects, HRV, the period headline, the card band (HUD-145) ─────

/** One side-effect entry from `/series`. */
export interface SeriesSymptom {
  date: string
  symptom: string
  severity: number
}

export interface SymptomBand {
  id: string
  label: string
  /** Aligned to the axis's dates: the day's severity, 0 to 3, or null for a
   *  day with no entry. A logged 0 ("None") stays 0; no entry is never 0. */
  values: (number | null)[]
}

/** One band per symptom with any entry in range, in the form's order. A
 *  symptom with no entries has no band; an id or severity this app doesn't
 *  know is dropped rather than drawn. */
export function symptomBands(entries: unknown, dates: string[]): SymptomBand[] {
  const index = new Map(dates.map((d, i) => [d, i]))
  const by = new Map<string, (number | null)[]>()
  for (const e of Array.isArray(entries) ? entries : []) {
    if (!e || typeof e !== 'object') continue
    const { date, symptom, severity } = e as Partial<SeriesSymptom>
    if (typeof date !== 'string' || typeof symptom !== 'string') continue
    if (typeof severity !== 'number' || !Number.isInteger(severity) || severity < 0 || severity > 3) continue
    const i = index.get(date)
    if (i == null || !SYMPTOMS.some(s => s.id === symptom)) continue
    if (!by.has(symptom)) by.set(symptom, dates.map(() => null))
    by.get(symptom)![i] = severity
  }
  return SYMPTOMS.filter(s => by.has(s.id)).map(s => ({ id: s.id, label: s.label, values: by.get(s.id)! }))
}

/** A severity's ink opacity: 1 is light, 3 is full ink. 0 ("None", logged)
 *  is drawn as a baseline mark instead, so it reads apart from a blank day. */
export const SEVERITY_OPACITY = [0, 0.3, 0.6, 1] as const

/** The HRV band's source, named in its label. */
export function hrvSourceLabel(source: string | null | undefined): string | null {
  if (source === 'oura') return 'Oura'
  if (source === 'apple_health') return 'Apple Health'
  return null
}

/** "−3.1 kg", "+0.4 kg", "0.0 kg": a signed change with a real minus. */
export function signedKg(v: number): string {
  const r = Math.round(v * 10) / 10
  const abs = Math.abs(r).toFixed(1)
  return r < 0 ? `−${abs} kg` : r > 0 ? `+${abs} kg` : `${abs} kg`
}

/** A dose period's headline, "−3.1 kg over 35 days · 72% fat mass", from the
 *  server's 7-day means. Null without a weight change; the fat share is left
 *  off when the server has none (no body-fat reading at an end). */
export function periodHeadline(p: {
  weight_change_kg?: number | null
  weight_days?: number | null
  fat_share_pct?: number | null
} | null | undefined,
  /** The change in the person's unit (HUD-425). */
  change: (kg: number) => string = signedKg,
): string | null {
  const dw = gap(p?.weight_change_kg)
  const days = gap(p?.weight_days)
  if (dw == null || days == null || days < 1) return null
  const parts = [`${change(dw)} over ${days} ${days === 1 ? 'day' : 'days'}`]
  const share = gap(p?.fat_share_pct)
  if (share != null) parts.push(`${Math.round(share)}% fat mass`)
  return parts.join(' · ')
}

/** "Withings, 7-day means": the headline's provenance. */
export function headlineSource(source: string | null | undefined): string | null {
  if (source === 'withings') return 'Withings, 7-day means'
  return null
}

export interface WeightBandRow {
  date: string
  weight: number | null
  /** The weight again on a point with no neighbor, drawn as a dot: a line
   *  needs two points, and a lone one would otherwise vanish. */
  lone: number | null
}

/** The card's weight band: the page's 7-day mean per day. `none` is no band
 *  at all; `one` is a single point (a dot); `many` is a line, broken at gaps. */
export function cardWeightBand(days: { date: string; weight_kg?: number | null }[] | null | undefined): {
  state: 'none' | 'one' | 'many'
  rows: WeightBandRow[]
} {
  const ws = (days ?? []).map(d => ({ date: d.date, weight: gap(d.weight_kg) }))
  const rows = ws.map((r, i) => ({
    ...r,
    lone: r.weight != null && ws[i - 1]?.weight == null && ws[i + 1]?.weight == null ? r.weight : null,
  }))
  const n = rows.filter(r => r.weight != null).length
  return { state: n === 0 ? 'none' : n === 1 ? 'one' : 'many', rows }
}

// ─── Errors ───────────────────────────────────────────────────────────────

/** The sentence for a save that failed, keyed on the server's `code`, never
 *  its `detail`. Codes not listed here are a client bug or a bad request,
 *  and get the generic sentence. */
export const ERROR_SENTENCES: Record<string, string> = {
  regimen_overlaps: 'This medicine already has a dose from that date. Choose a later date.',
  regimen_ended: 'That dose had ended by this date.',
  dose_before_start: 'That date is before this dose started.',
  save_failed: "Couldn't save. Try again.",
}

export function errorSentence(code: unknown): string {
  return (typeof code === 'string' && ERROR_SENTENCES[code]) || "Couldn't save. Try again."
}

// ─── Modeled level curve (HUD-147) ────────────────────────────────────────
// The server models the curve (services/glp1/levels.py); these arrange what
// it sent. Nothing here works out a level.

export interface LevelPoint { t: string; pct: number | null; low: number | null; high: number | null }

export interface LevelCurve {
  kind: 'curve'
  drug_id: string
  label: string
  compounded: boolean
  strength_unverified: boolean
  route?: string
  half_life: string
  tmax: string
  missed_dose: string | null
  missed_days: string[]
  dose_days: string[]
  points: LevelPoint[]
}

export interface LevelStrip {
  kind: 'strip'
  drug_id: string
  label: string
  compounded: boolean
  strength_unverified: boolean
  missed_dose: string | null
  missed_days: string[]
  last_dose: string
  days_since: number
  schedule: Glp1Schedule | string
}

export interface Glp1Levels {
  from: string
  to: string
  now: string
  curves: LevelCurve[]
  strips: LevelStrip[]
}

export const LEVEL_LABEL = 'Estimated from label half-life · not measured'

/** The caption under a curve: the fixed label with this drug's half-life. */
export function levelCaption(c: Pick<LevelCurve, 'half_life'> & { route?: string }): string {
  const base = `${LEVEL_LABEL} · half-life ${c.half_life}`
  return c.route === 'oral' ? `${base} · tablet absorption varies between people and days` : base
}

/** "Strength not verified" for a compounded product, else null. */
export function levelTag(x: { strength_unverified: boolean }): string | null {
  return x.strength_unverified ? 'Strength not verified' : null
}

export interface LevelRow {
  /** The sample's ISO time, which the shared tooltip reads as `date`. */
  date: string
  /** Milliseconds, the numeric time axis. */
  ms: number
  pct: number | null
  band: [number, number] | null
}

/** One row per sample; a sample the server left empty is a gap in both the
 *  line and the band, never a 0. */
export function levelRows(points: LevelPoint[]): LevelRow[] {
  return points.map(p => ({
    date: p.t,
    ms: Date.parse(p.t),
    pct: p.pct,
    band: p.pct != null && p.low != null && p.high != null ? [p.low, p.high] : null,
  }))
}

/** Where the person is in the dosing interval, for the strip. */
export function stripPhase(s: Pick<LevelStrip, 'days_since' | 'schedule'>): string {
  const d = s.days_since
  if (d <= 0) return 'Dose today'
  return `${d} ${d === 1 ? 'day' : 'days'} since the last dose`
}

/** The curve to show on the dashboard: the one whose last dose is latest. */
export function cardCurve(curves: LevelCurve[]): LevelCurve | null {
  let best: LevelCurve | null = null
  let bestDay = ''
  for (const c of curves) {
    const last = c.dose_days[c.dose_days.length - 1] ?? ''
    if (!best || last > bestDay) { best = c; bestDay = last }
  }
  return best
}

// ─── Day since dose (HUD-452) ─────────────────────────────────────────────

/** One cell of `/dose-grid`: how many entries it holds and their mean, or a
 *  null mean when n is under the server's minimum. */
export interface DoseGridCell {
  n: number
  value: number | null
}

export interface DoseGrid {
  days: number
  min_n: number
  min_kcal?: number
  symptoms: { symptom: string; cells: DoseGridCell[] }[]
  calories: DoseGridCell[]
  protein: DoseGridCell[]
}

/** Ink opacity for a mean severity (0 to 3): none at 0, then up to full ink
 *  at 3. Empty cells (null) draw no ink. */
export function gridSeverityOpacity(v: number | null | undefined): number {
  if (v == null || !isFinite(v) || v <= 0) return 0
  return Math.min(1, 0.12 + (Math.min(v, 3) / 3) * 0.88)
}

/** Ink opacity for an intake mean, against the row's own largest cell. */
export function gridIntakeOpacity(v: number | null | undefined, rowMax: number): number {
  if (v == null || !isFinite(v) || !(rowMax > 0)) return 0
  return Math.min(1, 0.12 + (Math.max(v, 0) / rowMax) * 0.6)
}

/** Symptom rows the grid draws: the form's order, known ids only, and a row
 *  only when some cell has an entry. */
export function gridSymptomRows(grid: Pick<DoseGrid, 'symptoms'> | null | undefined) {
  const by = new Map((grid?.symptoms ?? []).map(r => [r.symptom, r]))
  return SYMPTOMS.filter(s => by.has(s.id) && by.get(s.id)!.cells.some(c => c.n > 0))
    .map(s => ({ id: s.id, label: s.label, cells: by.get(s.id)!.cells }))
}

/** "Day 0" is the dose day. */
export function gridDayLabel(i: number): string {
  return String(i)
}
