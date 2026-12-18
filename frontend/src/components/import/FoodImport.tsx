import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../lib/api'
import { formatDay } from '../../lib/datetime'
import { xhrSend } from '../../lib/importUpload'
import { foodUploadFailureText, GENERIC_IMPORT_TEXT } from '../../lib/importErrors'
import { importCanceled, importConfirmed, resultAction } from '../../lib/importEvents'
import {
  useFoodImports, useFoodJob, useFoodVendors, useDeleteFoodImport, invalidateFood,
  type FoodImportRow, type FoodPreview, type FoodUploadAnswer,
} from '../../hooks/useFoodImport'
import { ACTION_PILL_CLS, togglePillCls } from '../common/controls'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { DropTarget, ChooseFile } from './DropTarget'
import { ImportProgress, NotImported } from './ImportProgress'
import { DAY_OPTS } from './LabResult'
import type { Incoming, OnFiles } from './rows'
import { NextStepButton } from '../onboarding/NextStepButton'

/**
 * Food log export (HUD-27 §4, in Add data's row pattern): upload, reading,
 * a preview that is the confirmation — what the file holds, and each day
 * that already has food from another source with Skip or Add alongside —
 * then importing, done, and past imports with "Delete this import".
 *
 * Copy comes from backend/services/imports/nutrition/errors.py (COPY for
 * refusals, LABELS for the preview lines), so none of it comments on the
 * figures: no goals, no flagged days, no streaks.
 */

export const FOOD_ACCEPT = '.zip,.csv,.xlsx,application/zip,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'

const HELP: Record<string, string> = {
  myfitnesspal: 'Settings → Download Your Data (Premium). Upload the zip.',
  cronometer: 'Settings → Account → Export Data → Food & Recipe Entries or Daily Nutrition.',
  macrofactor: 'More → Data Export. Upload the .xlsx.',
}
const VENDOR_NAME: Record<string, string> = { myfitnesspal: 'MyFitnessPal', cronometer: 'Cronometer', macrofactor: 'MacroFactor' }

/** Past the plausible-day threshold the nutritionist set (HUD-27 review):
 *  a guessed unit with a median day over this is asked, not assumed. */
const ASK_UNIT_OVER_KCAL = 3500
const KJ_PER_KCAL = 4.184

const JOB_KEY = 'hh.food-import-job'
function rememberJob(id: string | null) {
  try { id ? sessionStorage.setItem(JOB_KEY, id) : sessionStorage.removeItem(JOB_KEY) } catch { /* not kept */ }
}
function rememberedJob(): string | null {
  try { return sessionStorage.getItem(JOB_KEY) } catch { return null }
}

const range = (a: string | null | undefined, b: string | null | undefined) =>
  a && b ? `${formatDay(a, DAY_OPTS)} – ${formatDay(b, DAY_OPTS)}` : null
const n = (v: number) => v.toLocaleString('en-US')
const days = (v: number) => `${n(v)} ${v === 1 ? 'day' : 'days'}`

function sourceName(s: string): string {
  if (s === 'fulldna') return 'Logged here'
  return VENDOR_NAME[s] ?? (s === 'healthkit' ? 'Apple Health' : 'Another source')
}

type Local =
  | { kind: 'idle' }
  | { kind: 'uploading'; percent: number }
  | { kind: 'duplicate'; importId: number | null }
  | { kind: 'error'; text: string }

function OpenFood({ date }: { date?: string | null }) {
  return (
    <Link to={date ? `/food?date=${date}` : '/food'} className={SECONDARY_PILL_CLS}
      onClick={() => resultAction('nutrition', 'open_data')}>Open Food log</Link>
  )
}

export function FoodImport({ incoming, onFiles }: { incoming?: Incoming | null; onFiles?: OnFiles }) {
  const qc = useQueryClient()
  const vendors = useFoodVendors()
  const past = useFoodImports()
  const [local, setLocal] = useState<Local>({ kind: 'idle' })
  const [jobId, setJobId] = useState<string | null>(() => rememberedJob())
  const job = useFoodJob(jobId)
  const [choices, setChoices] = useState<Record<string, 'skip' | 'alongside'>>({})
  const [unit, setUnit] = useState<'kcal' | 'kj' | null>(null)
  const [busy, setBusy] = useState(false)

  const forget = () => { setJobId(null); rememberJob(null); setChoices({}); setUnit(null) }

  const start = async (file: File) => {
    forget()
    setLocal({ kind: 'uploading', percent: 0 })
    const form = new FormData()
    form.append('file', file)
    try {
      const r = await xhrSend({
        method: 'POST', url: '/api/food/import', body: form,
        onProgress: (loaded, total) => setLocal({ kind: 'uploading', percent: Math.round((loaded / total) * 100) }),
      })
      const a = r.body as FoodUploadAnswer
      if (a?.duplicate) { setLocal({ kind: 'duplicate', importId: a.import_id ?? null }); return }
      if (!a?.job_id) { setLocal({ kind: 'error', text: GENERIC_IMPORT_TEXT }); return }
      setLocal({ kind: 'idle' })
      setJobId(a.job_id)
      rememberJob(a.job_id)
    } catch (err) {
      setLocal({ kind: 'error', text: foodUploadFailureText(err) })
    }
  }

  useEffect(() => {
    if (incoming) void start(incoming.file)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [incoming?.id])

  const j = job.data
  // A remembered job that's gone (another person's session, an old id).
  useEffect(() => { if (job.isError) forget() }, [job.isError])
  useEffect(() => {
    if (j?.status === 'done') invalidateFood(qc)
  }, [j?.status, qc])

  const choose: OnFiles = (files, method) => (onFiles ? onFiles(files, method) : void start(files[0]))
  const another = <ChooseFile onFiles={choose} accept={FOOD_ACCEPT} />

  const cancel = async (stage: 'uploading' | 'preview') => {
    importCanceled('nutrition', stage)
    if (jobId) await api.delete(`/api/food/import/${jobId}`).catch(() => undefined)
    forget()
  }

  const confirm = async (p: FoodPreview) => {
    if (!jobId) return
    setBusy(true)
    importConfirmed('nutrition', false)
    try {
      const body: { choices: Record<string, 'alongside'>; energy_unit?: 'kcal' | 'kj' } = {
        choices: Object.fromEntries(Object.entries(choices).filter(([, v]) => v === 'alongside')) as Record<string, 'alongside'>,
      }
      if (askUnit(p) && unit) body.energy_unit = unit
      await api.post(`/api/food/import/${jobId}/confirm`, body)
      await job.refetch()
    } catch (err) {
      forget()
      setLocal({ kind: 'error', text: foodUploadFailureText(err) })
    } finally {
      setBusy(false)
    }
  }

  let body
  if (local.kind === 'uploading') {
    body = <ImportProgress title="Uploading" percent={local.percent} figure={`${local.percent}%`} />
  } else if (local.kind === 'duplicate' || (j?.status === 'cancelled' && j.message)) {
    // The earlier import, from the list: vendor and range.
    const earlier = local.kind === 'duplicate' && local.importId != null
      ? (past.data?.imports ?? []).find(r => r.id === local.importId) : undefined
    body = (
      <div>
        <p className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Already imported</p>
        {earlier && (
          <p className="mt-1 text-sm text-neutral-700 dark:text-neutral-200 tabular-nums">
            {[earlier.vendor_label, range(earlier.date_from, earlier.date_to)].filter(Boolean).join(' · ')}
          </p>
        )}
        <div className="mt-3 flex flex-wrap gap-2"><OpenFood date={earlier?.date_to} />{another}</div>
      </div>
    )
  } else if (local.kind === 'error') {
    body = <NotImported text={local.text}>{another}</NotImported>
  } else if (j?.status === 'reading') {
    body = (
      <ImportProgress title={j.vendor_label ? `Reading ${j.vendor_label} export` : 'Reading export'}
        onCancel={() => void cancel('uploading')} />
    )
  } else if (j?.status === 'preview' && j.preview) {
    body = (
      <Preview p={j.preview} choices={choices} setChoice={(d, v) => setChoices(c => ({ ...c, [d]: v }))}
        unit={unit} setUnit={setUnit} busy={busy}
        onImport={() => void confirm(j.preview!)} onCancel={() => void cancel('preview')} />
    )
  } else if (j?.status === 'importing') {
    body = <ImportProgress title={j.vendor_label ? `Importing ${j.vendor_label} export` : 'Importing export'} />
  } else if (j?.status === 'done' && j.result) {
    const r = j.result
    const span = range(r.date_from, r.date_to)
    body = (
      <div className="space-y-3">
        <p className="text-sm font-semibold text-neutral-900 dark:text-white tabular-nums">
          {days(r.days_imported)} imported{span ? `, ${span}` : ''}
          {r.days_skipped_conflict > 0 ? ` · ${days(r.days_skipped_conflict)} skipped, already had food` : ''}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <NextStepButton />
          <OpenFood date={r.date_to} />
          <button type="button" className={SECONDARY_PILL_CLS}
            onClick={() => { resultAction('nutrition', 'another'); forget() }}>Import another file</button>
        </div>
      </div>
    )
  } else if (j?.status === 'failed') {
    body = <NotImported text={j.error?.message || GENERIC_IMPORT_TEXT}>{another}</NotImported>
  } else {
    const list = (vendors.data?.vendors ?? []).filter(v => v.available)
    body = (
      <div className="space-y-3">
        {list.length > 0 && (
          <dl className="grid grid-cols-1 sm:grid-cols-[8rem_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
            {list.map(v => (
              <div key={v.vendor} className="contents">
                <dt className="font-semibold text-neutral-900 dark:text-white">{v.label}</dt>
                <dd className="text-neutral-500 dark:text-neutral-400 mb-1.5 sm:mb-0">{HELP[v.vendor] ?? ''}</dd>
              </div>
            ))}
          </dl>
        )}
        <DropTarget onFiles={choose} accept={FOOD_ACCEPT} title="Drop an export here, or choose a file"
          hint="A .zip, .csv or .xlsx, at most 32 MB." />
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {body}
      <PastImports rows={past.data?.imports ?? []} />
    </div>
  )
}

function askUnit(p: FoodPreview): boolean {
  return p.energy_unit_source === 'default' && (p.median_day_kcal ?? 0) > ASK_UNIT_OVER_KCAL
}

function Preview({ p, choices, setChoice, unit, setUnit, busy, onImport, onCancel }: {
  p: FoodPreview
  choices: Record<string, 'skip' | 'alongside'>
  setChoice: (date: string, v: 'skip' | 'alongside') => void
  unit: 'kcal' | 'kj' | null
  setUnit: (u: 'kcal' | 'kj') => void
  busy: boolean
  onImport: () => void
  onCancel: () => void
}) {
  const ask = askUnit(p)
  const span = range(p.date_from, p.date_to)
  return (
    <div className="space-y-4">
      <p className="text-sm font-semibold text-neutral-900 dark:text-white tabular-nums">
        {[p.vendor_label, p.granularity_label.join(', '), `${days(p.days)}${span ? `, ${span}` : ''}`].filter(Boolean).join(' · ')}
      </p>

      {ask && (
        <div>
          <p className="text-sm text-neutral-900 dark:text-white">kcal or kJ?</p>
          <p className="mt-0.5 text-xs text-neutral-500 dark:text-neutral-400 tabular-nums">
            Median day in the file: {n(Math.round(p.median_day_kcal ?? 0))} per day.
          </p>
          <div className="mt-2 flex gap-2" role="radiogroup" aria-label="Energy unit">
            {(['kcal', 'kj'] as const).map(u => (
              <button key={u} type="button" role="radio" aria-checked={unit === u}
                className={`${togglePillCls(unit === u)} normal-case`} onClick={() => setUnit(u)}>{u === 'kcal' ? 'kcal' : 'kJ'}</button>
            ))}
          </div>
        </div>
      )}

      {p.conflicts.length > 0 && (
        <div>
          <p className="text-xs text-neutral-700 dark:text-neutral-200">{p.conflicts_message}</p>
          <ul className="mt-1 max-h-80 overflow-y-auto divide-y divide-neutral-100 dark:divide-neutral-900">
            {p.conflicts.map(c => {
              const v = choices[c.date] ?? 'skip'
              const here = (c.existing_sources?.length ? c.existing_sources.map(sourceName) : ['Logged here']).join(', ')
              // An unlabeled unit is a guess: the file's figure isn't shown
              // as kcal until the person has said which it is.
              const fileKcal = !ask ? c.file_kcal : unit === 'kcal' ? c.file_kcal : unit === 'kj' ? c.file_kcal / KJ_PER_KCAL : null
              return (
                <li key={c.date} className="py-2 flex items-center justify-between gap-3">
                  <span className="min-w-0 text-xs tabular-nums">
                    <span className="block text-neutral-900 dark:text-white">{formatDay(c.date, DAY_OPTS)}</span>
                    <span className="block text-neutral-500 dark:text-neutral-400">
                      {here} {n(c.existing_kcal)} kcal{fileKcal != null ? ` · file ${n(Math.round(fileKcal))} kcal` : ''}
                    </span>
                  </span>
                  <span className="shrink-0 flex gap-1.5">
                    <button type="button" aria-pressed={v === 'skip'} className={togglePillCls(v === 'skip')} onClick={() => setChoice(c.date, 'skip')}>Skip</button>
                    <button type="button" aria-pressed={v === 'alongside'} className={togglePillCls(v === 'alongside')} onClick={() => setChoice(c.date, 'alongside')}>Add alongside</button>
                  </span>
                </li>
              )
            })}
          </ul>
        </div>
      )}

      <div className="flex flex-wrap gap-2">
        <button type="button" className={`${ACTION_PILL_CLS} disabled:opacity-40`} disabled={busy || (ask && !unit)} onClick={onImport}>Import</button>
        <button type="button" className={SECONDARY_PILL_CLS} disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </div>
  )
}

// THEME Controls, destructive: outlined and muted, red only on hover.
const DANGER_CLS =
  'px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium ' +
  'border border-neutral-200 dark:border-neutral-800 text-neutral-500 dark:text-neutral-400 ' +
  'hover:border-red-500 hover:text-red-600 dark:hover:text-red-400 transition-colors disabled:opacity-50'

function PastImports({ rows }: { rows: FoodImportRow[] }) {
  const del = useDeleteFoodImport()
  const [asking, setAsking] = useState<number | null>(null)
  if (!rows.length) return null
  return (
    <div className="pt-3 border-t border-neutral-100 dark:border-neutral-800">
      <p className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Past imports</p>
      <ul className="mt-1 divide-y divide-neutral-100 dark:divide-neutral-900">
        {rows.map(r => (
          <li key={r.id} className="py-2.5">
            <div className="flex items-baseline justify-between gap-3">
              <div className="min-w-0 text-xs tabular-nums">
                <div className="text-neutral-900 dark:text-white">
                  {[r.vendor_label, range(r.date_from, r.date_to), days(r.days_imported)].filter(Boolean).join(' · ')}
                </div>
                {r.imported_at && <div className="text-neutral-500 dark:text-neutral-400">Imported {formatDay(r.imported_at, DAY_OPTS)}</div>}
              </div>
              {asking !== r.id && (
                <button type="button" onClick={() => setAsking(r.id)}
                  className="shrink-0 text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 hover:text-red-600 dark:hover:text-red-400">
                  Delete this import
                </button>
              )}
            </div>
            {asking === r.id && (
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <span className="text-xs text-neutral-700 dark:text-neutral-200">
                  Delete the {days(r.days_imported)} imported from {r.vendor_label}? Food logged here stays.
                </span>
                <button type="button" className={DANGER_CLS} disabled={del.isPending}
                  onClick={() => del.mutate(r.id, { onSettled: () => setAsking(null) })}>Delete</button>
                <button type="button" className={SECONDARY_PILL_CLS} onClick={() => setAsking(null)}>Keep</button>
              </div>
            )}
          </li>
        ))}
      </ul>
      {del.isError && <p className="mt-2 text-xs text-neutral-700 dark:text-neutral-200">{foodUploadFailureText(del.error)}</p>}
    </div>
  )
}
