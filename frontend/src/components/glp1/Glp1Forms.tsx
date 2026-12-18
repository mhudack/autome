import { useMemo, useRef, useState } from 'react'
import { ACTION_PILL_CLS, FIELD_CLS, togglePillCls } from '../common/controls'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { deviceTimeZone, fromDatetimeLocalInZone } from '../../lib/datetime'
import { localDay, shiftDay } from '../../hooks/useToday'
import {
  useCreateRegimen,
  useLogDose,
  newClientId,
} from '../../hooks/useGlp1'
import {
  SITES,
  doseWarning,
  pickerLabel,
  drugLabel,
  formatMg,
  isCustomDrug,
  matchesDrug,
  parseNumber,
  doseSeries,
  errorSentence,
  regimenForDate,
  seriesKey,
  routesFor,
  shortDate,
  siteLabel,
  unitsToMg,
  type DoseStatus,
  type Glp1Drug,
  type Glp1Regimen,
  type Glp1Route,
  type Glp1Schedule,
} from '../../lib/glp1'

/** Fields stay at 16px on a phone (THEME.md, Type): iOS zooms into anything
 *  smaller. */
const FIELD = `${FIELD_CLS} text-base sm:text-sm`
const LABEL = 'block text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1'
const ERROR = 'text-xs text-red-600 dark:text-red-400'

function nowTime(): string {
  const d = new Date()
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

/** A soft warning: the dose still saves. Ink text, no box and no color. */
function Warning({ text }: { text: string | null }) {
  if (!text) return null
  return <p className="text-xs font-semibold text-neutral-900 dark:text-white">{text}</p>
}

/** "= 0.5 mg" beside units, or nothing until both numbers are in. */
function ComputedMg({ mg }: { mg: number | null }) {
  if (mg == null) return null
  return <span className="text-sm font-semibold tabular-nums text-neutral-900 dark:text-white">= {formatMg(mg)} mg</span>
}

/** A fixed sentence keyed on the server's code. Never the server's text or
 *  an exception's (docs/plans/hud-140-api.md, Errors). */
function errorText(e: unknown): string {
  return errorSentence((e as { code?: unknown } | null)?.code)
}

// ─── Log a dose ───────────────────────────────────────────────────────────

/** Why no regimen covers this day: before the medicine started, or after
 *  its dose ended. The same sentences the server's codes get. */
function noRegimenText(regimens: Glp1Regimen[], key: string, day: string): string {
  const starts = regimens.filter(r => seriesKey(r) === key).map(r => r.started_on).sort()
  return errorSentence(starts.length && day < starts[0] ? 'dose_before_start' : 'regimen_ended')
}

export function DoseForm({
  regimens,
  drugs,
  onDone,
  onCancel,
}: {
  /** Every regimen, ended ones included: a dose is filed under the one
   *  that covers its date. */
  regimens: Glp1Regimen[]
  drugs: Glp1Drug[] | undefined
  onDone: () => void
  onCancel: () => void
}) {
  const series = useMemo(() => doseSeries(regimens), [regimens])
  const [key, setKey] = useState<string | undefined>(series[0] ? seriesKey(series[0]) : undefined)
  const [status, setStatus] = useState<DoseStatus>('taken')
  const [day, setDay] = useState(localDay())
  const regimen = key && day ? regimenForDate(regimens, key, day) : null
  const [time, setTime] = useState(nowTime())
  const [site, setSite] = useState<string | null>(null)
  const [note, setNote] = useState('')
  const [tried, setTried] = useState(false)
  // One id per dose being entered, kept across retries of the same save.
  const clientId = useRef(newClientId())
  const log = useLogDose()

  const missed = status === 'missed'
  const injection = regimen?.route === 'injection'
  // The dose is the regimen's: the server copies it onto the dose. A
  // different amount is a dose change, made from the medicine. Its warning,
  // if any, was given when it was set and stays on the medicine's row.

  const pick = (k: string) => {
    setKey(k)
    setSite(null)
  }

  const save = async () => {
    setTried(true)
    if (!regimen || !day) return
    const tz = deviceTimeZone()
    const takenAt = missed ? null : fromDatetimeLocalInZone(`${day}T${time || '00:00'}`, tz)
    if (!missed && !takenAt) return
    try {
      await log.mutateAsync({
        client_id: clientId.current,
        regimen_id: regimen.id,
        status,
        taken_at: takenAt,
        tz,
        local_date: missed ? day : null,
        site: injection && !missed ? site : null,
        note: note.trim() ? note.trim().slice(0, 500) : null,
      })
      clientId.current = newClientId()
      onDone()
    } catch { /* shown below */ }
  }

  if (!series.length) return null

  return (
    <form className="space-y-3" onSubmit={e => { e.preventDefault(); void save() }}>
      {series.length > 1 && (
        <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Medicine">
          {series.map(r => {
            const k = seriesKey(r)
            return (
              <button key={k} type="button" role="radio" aria-checked={k === key}
                className={togglePillCls(k === key)} onClick={() => pick(k)}>
                {drugLabel(r, drugs)}
              </button>
            )
          })}
        </div>
      )}

      <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Status">
        {(['taken', 'late', 'missed'] as DoseStatus[]).map(s => (
          <button key={s} type="button" role="radio" aria-checked={status === s}
            className={togglePillCls(status === s)} onClick={() => setStatus(s)}>
            {s === 'taken' ? 'Taken' : s === 'late' ? 'Late' : 'Missed'}
          </button>
        ))}
      </div>

      <div className="grid grid-cols-2 gap-2">
        <label className="min-w-0">
          <span className={LABEL}>Date</span>
          <input type="date" value={day} max={localDay()} onChange={e => setDay(e.target.value)} className={`${FIELD} w-full`} />
        </label>
        {!missed && (
          <label className="min-w-0">
            <span className={LABEL}>Time</span>
            <input type="time" value={time} onChange={e => setTime(e.target.value)} className={`${FIELD} w-full`} />
          </label>
        )}
      </div>

      {!missed && regimen && (
        <div className="space-y-1">
          <span className={LABEL}>Dose</span>
          <div className="text-sm font-semibold tabular-nums text-neutral-900 dark:text-white">
            {regimen.entered_units != null && regimen.concentration_mg_per_ml != null && (
              <span className="font-normal text-neutral-500 dark:text-neutral-400">
                {formatMg(regimen.entered_units)} units at {formatMg(regimen.concentration_mg_per_ml)} mg/mL{' '}
              </span>
            )}
            {regimen.entered_units != null && regimen.concentration_mg_per_ml != null ? '= ' : ''}{formatMg(regimen.dose_mg)} mg
          </div>
        </div>
      )}

      {injection && !missed && (
        <div>
          <span className={LABEL}>Site</span>
          <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Site">
            {SITES.map(s => (
              <button key={s} type="button" role="radio" aria-checked={site === s}
                className={togglePillCls(site === s)} onClick={() => setSite(site === s ? null : s)}>
                {siteLabel(s)}
              </button>
            ))}
          </div>
        </div>
      )}

      <label className="block">
        <span className={LABEL}>Note</span>
        <input value={note} maxLength={500} onChange={e => setNote(e.target.value)} className={`${FIELD} w-full`} />
      </label>

      {key && day && !regimen && <p className={ERROR}>{noRegimenText(regimens, key, day)}</p>}
      {tried && !day && <p className={ERROR}>Enter a date.</p>}
      {log.isError && <p className={ERROR}>{errorText(log.error)}</p>}
      <div className="flex gap-2">
        <button type="submit" className={`${ACTION_PILL_CLS} disabled:opacity-40`} disabled={log.isPending || !regimen}>
          {log.isPending ? 'Saving' : 'Log dose'}
        </button>
        <button type="button" className={SECONDARY_PILL_CLS} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  )
}

// ─── Add a medicine, or change a dose ─────────────────────────────────────

const SCHEDULES: { id: Glp1Schedule; label: string }[] = [
  { id: 'weekly', label: 'Weekly' },
  { id: 'daily', label: 'Daily' },
  { id: 'every_n_days', label: 'Every N days' },
]

/** Monday first, numbered as Python's `date.weekday()` (Monday is 0). */
const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

function weekdayOf(day: string): number | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day)
  if (!m) return null
  const js = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).getUTCDay()
  return (js + 6) % 7
}


export function RegimenForm({
  drugs,
  replaces,
  onDone,
  onCancel,
}: {
  drugs: Glp1Drug[]
  /** Set for a dose change: the medicine is fixed and the old regimen ends. */
  replaces?: Glp1Regimen
  onDone: () => void
  onCancel: () => void
}) {
  const [query, setQuery] = useState('')
  const [drugId, setDrugId] = useState<string | null>(replaces?.drug_id ?? null)
  const drug = drugs.find(d => d.id === drugId) ?? null
  const routes = drug ? routesFor(drug) : []
  const [route, setRoute] = useState<Glp1Route | null>(replaces?.route ?? null)
  const effRoute: Glp1Route | null = route && routes.includes(route) ? route : (routes.length === 1 ? routes[0] : null)
  const [customName, setCustomName] = useState(replaces?.custom_name ?? '')
  const [mode, setMode] = useState<'mg' | 'units'>(replaces?.concentration_mg_per_ml != null ? 'units' : 'mg')
  const [mgText, setMgText] = useState('')
  const [unitsText, setUnitsText] = useState('')
  const [concText, setConcText] = useState(replaces?.concentration_mg_per_ml != null ? String(replaces.concentration_mg_per_ml) : '')
  const [schedule, setSchedule] = useState<Glp1Schedule | null>(replaces?.schedule ?? null)
  const effSchedule: Glp1Schedule = schedule ?? drug?.schedule ?? 'weekly'
  const [intervalText, setIntervalText] = useState(replaces?.interval_days != null ? String(replaces.interval_days) : '')
  const [startedOn, setStartedOn] = useState(localDay())
  const [weekday, setWeekday] = useState<number | null>(replaces?.weekday ?? null)
  const effWeekday = weekday ?? weekdayOf(startedOn)
  const [tried, setTried] = useState(false)
  const create = useCreateRegimen()

  // Catalog matches first; "Other" always last, carrying what was typed.
  const matches = useMemo(() => drugs.filter(d => matchesDrug(d, query))
    .sort((a, b) => Number(isCustomDrug(a)) - Number(isCustomDrug(b))), [drugs, query])
  const steps = drug && !drug.compounded && !isCustomDrug(drug) ? (drug.steps_mg ?? []) : []
  const units = effRoute === 'injection' && mode === 'units'
  const conc = parseNumber(concText)
  const mg = units ? unitsToMg(parseNumber(unitsText), conc) : parseNumber(mgText)
  const mgValid = mg != null && mg > 0 && mg <= 100
  const interval = parseNumber(intervalText)
  const intervalValid = effSchedule !== 'every_n_days' || (interval != null && Number.isInteger(interval) && interval >= 1 && interval <= 30)
  const custom = isCustomDrug(drug)
  const nameValid = !custom || customName.trim().length > 0
  const warning = drug && effRoute ? doseWarning(drug, effRoute, mg) : null

  const chooseDrug = (d: Glp1Drug) => {
    setDrugId(d.id)
    setRoute(null)
    setSchedule(null)
    setMgText('')
    setMode('mg')
    // "Other" takes what was typed as its name.
    if (isCustomDrug(d)) setCustomName(query.trim().slice(0, 80))
    setQuery('')
  }

  const save = async () => {
    setTried(true)
    if (!drug || !effRoute || !mgValid || !intervalValid || !nameValid || !startedOn) return
    if (units && (conc == null || unitsToMg(parseNumber(unitsText), conc) == null)) return
    try {
      await create.mutateAsync({
        drug_id: drug.id,
        custom_name: custom ? customName.trim().slice(0, 80) : null,
        route: effRoute,
        dose_mg: mg!,
        entered_units: units ? parseNumber(unitsText) : null,
        concentration_mg_per_ml: units ? conc : null,
        schedule: effSchedule,
        interval_days: effSchedule === 'every_n_days' ? interval : null,
        weekday: effSchedule === 'weekly' ? effWeekday : null,
        started_on: startedOn,
      })
      onDone()
    } catch { /* shown below */ }
  }

  return (
    <form className="space-y-4" onSubmit={e => { e.preventDefault(); void save() }}>
      {/* The medicine: searched by brand or generic, every country's at once. */}
      {replaces ? (
        <div className="text-sm font-semibold text-neutral-900 dark:text-white">
          {drugLabel(replaces, drugs)}
          <span className="ml-2 font-normal text-neutral-500 dark:text-neutral-400 tabular-nums">now {formatMg(replaces.dose_mg)} mg</span>
        </div>
      ) : drug ? (
        <div className="flex items-baseline justify-between gap-3">
          <span className="text-sm font-semibold text-neutral-900 dark:text-white">
            {pickerLabel(drug)}
            {drug.region_tag && <span className="ml-2 text-[11px] font-normal text-neutral-500 dark:text-neutral-400">{drug.region_tag}</span>}
          </span>
          <button type="button" onClick={() => setDrugId(null)}
            className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:decoration-solid">
            Change
          </button>
        </div>
      ) : (
        <div>
          <label className="block">
            <span className={LABEL}>Medicine</span>
            <input value={query} onChange={e => setQuery(e.target.value)} placeholder="Brand or generic name"
              className={`${FIELD} w-full`} autoFocus />
          </label>
          <ul className="mt-2 rounded-xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800 max-h-72 overflow-y-auto">
            {matches.map(d => (
              <li key={d.id}>
                <button type="button" onClick={() => chooseDrug(d)}
                  className="w-full text-left px-3 py-2 hover:bg-neutral-50 dark:hover:bg-neutral-900 transition-colors">
                  <span className="block text-sm text-neutral-900 dark:text-white">
                    {isCustomDrug(d) && query.trim() ? query.trim() : pickerLabel(d)}
                  </span>
                  {d.region_tag && (
                    <span className="block text-[11px] text-neutral-500 dark:text-neutral-400">{d.region_tag}</span>
                  )}
                  {isCustomDrug(d) && query.trim() && (
                    <span className="block text-[11px] text-neutral-500 dark:text-neutral-400">{d.label}</span>
                  )}
                  {(d.generic || d.brands?.length) && (
                    <span className="block text-[11px] text-neutral-500 dark:text-neutral-400">
                      {[d.generic, ...(d.brands ?? [])].filter(Boolean).join(' · ')}
                    </span>
                  )}
                </button>
              </li>
            ))}
            {!matches.some(d => !isCustomDrug(d)) && query.trim() && (
              <li className="px-3 py-2 text-xs text-neutral-500 dark:text-neutral-400">No match in the catalog.</li>
            )}
          </ul>
          {tried && <p className={`${ERROR} mt-1`}>Choose a medicine.</p>}
        </div>
      )}

      {drug && (
        <>
          {custom && !replaces && (
            <label className="block">
              <span className={LABEL}>Name</span>
              <input value={customName} maxLength={80} onChange={e => setCustomName(e.target.value)} className={`${FIELD} w-full`} />
              {tried && !nameValid && <span className={`${ERROR} block mt-1`}>Enter a name.</span>}
            </label>
          )}

          {routes.length > 1 && !replaces && (
            <div>
              <span className={LABEL}>Route</span>
              <div className="flex gap-1.5" role="radiogroup" aria-label="Route">
                {routes.map(r => (
                  <button key={r} type="button" role="radio" aria-checked={effRoute === r}
                    className={togglePillCls(effRoute === r)} onClick={() => setRoute(r)}>
                    {r === 'injection' ? 'Injection' : 'Oral'}
                  </button>
                ))}
              </div>
              {tried && !effRoute && <p className={`${ERROR} mt-1`}>Choose a route.</p>}
            </div>
          )}

          <div className="space-y-2">
            <span className={LABEL}>Dose</span>
            {steps.length > 0 && !units && (
              <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Labeled steps">
                {steps.map(s => {
                  const on = mg != null && Math.abs(mg - s) < 1e-6
                  return (
                    <button key={s} type="button" role="radio" aria-checked={on}
                      className={`${togglePillCls(on)} tabular-nums`} onClick={() => setMgText(formatMg(s))}>
                      {formatMg(s)} mg
                    </button>
                  )
                })}
              </div>
            )}
            {effRoute === 'injection' && (
              <div className="flex gap-1.5" role="radiogroup" aria-label="Measured in">
                <button type="button" role="radio" aria-checked={mode === 'mg'} className={togglePillCls(mode === 'mg')} onClick={() => setMode('mg')}>mg</button>
                <button type="button" role="radio" aria-checked={mode === 'units'} className={togglePillCls(mode === 'units')} onClick={() => setMode('units')}>Units</button>
              </div>
            )}
            {units ? (
              <div className="flex flex-wrap items-end gap-3">
                <label className="w-40">
                  <span className={LABEL}>Units (U-100 syringe)</span>
                  <input inputMode="decimal" value={unitsText} onChange={e => setUnitsText(e.target.value)} className={`${FIELD} w-full`} />
                </label>
                <label className="w-40">
                  <span className={LABEL}>Concentration (mg/mL)</span>
                  <input inputMode="decimal" value={concText} onChange={e => setConcText(e.target.value)} className={`${FIELD} w-full`} />
                </label>
                <div className="pb-2"><ComputedMg mg={mg} /></div>
              </div>
            ) : (
              <label className="flex items-center gap-2">
                <span className="sr-only">Dose (mg)</span>
                <input inputMode="decimal" value={mgText} onChange={e => setMgText(e.target.value)} className={`${FIELD} w-28`} />
                <span className="text-sm text-neutral-500 dark:text-neutral-400">mg</span>
              </label>
            )}
            <Warning text={warning} />
            {tried && units && conc == null && <p className={ERROR}>Enter the concentration.</p>}
            {tried && !mgValid && !(units && conc == null) && <p className={ERROR}>Enter a dose.</p>}
          </div>

          <div className="space-y-2">
            <span className={LABEL}>Schedule</span>
            <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Schedule">
              {SCHEDULES.map(s => (
                <button key={s.id} type="button" role="radio" aria-checked={effSchedule === s.id}
                  className={togglePillCls(effSchedule === s.id)} onClick={() => setSchedule(s.id)}>
                  {s.label}
                </button>
              ))}
            </div>
            {effSchedule === 'weekly' && (
              <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Day of the week">
                {WEEKDAYS.map((w, i) => (
                  <button key={w} type="button" role="radio" aria-checked={effWeekday === i}
                    className={togglePillCls(effWeekday === i)} onClick={() => setWeekday(i)}>
                    {w}
                  </button>
                ))}
              </div>
            )}
            {effSchedule === 'every_n_days' && (
              <label className="block w-32">
                <span className={LABEL}>Days apart</span>
                <input inputMode="numeric" value={intervalText} onChange={e => setIntervalText(e.target.value)} className={`${FIELD} w-full`} />
                {tried && !intervalValid && <span className={`${ERROR} block mt-1`}>1 to 30 days.</span>}
              </label>
            )}
          </div>

          <label className="block w-44">
            <span className={LABEL}>{replaces ? 'New dose from' : 'Started'}</span>
            <input type="date" value={startedOn} onChange={e => setStartedOn(e.target.value)} className={`${FIELD} w-full`} />
          </label>
          {replaces && startedOn && (
            <p className="text-[11px] text-neutral-500 dark:text-neutral-400">
              {formatMg(replaces.dose_mg)} mg ends {shortDate(shiftDay(startedOn, -1), localDay())}.
            </p>
          )}
        </>
      )}

      {create.isError && <p className={ERROR}>{errorText(create.error)}</p>}
      <div className="flex gap-2">
        <button type="submit" className={`${ACTION_PILL_CLS} disabled:opacity-40`} disabled={create.isPending || !drug}>
          {create.isPending ? 'Saving' : replaces ? 'Change dose' : 'Add medicine'}
        </button>
        <button type="button" className={SECONDARY_PILL_CLS} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  )
}
