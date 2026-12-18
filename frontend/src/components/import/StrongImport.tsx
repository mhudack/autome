import { useEffect } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../../lib/api'
import { formatDay } from '../../lib/datetime'
import { strongFailureText } from '../../lib/importErrors'
import { resultAction } from '../../lib/importEvents'
import { Switch } from '../common/Switch'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { DropTarget, ChooseFile } from './DropTarget'
import { ImportProgress, NotImported } from './ImportProgress'
import { DAY_OPTS } from './LabResult'
import type { Incoming, OnFiles } from './rows'
import { NextStepButton } from '../onboarding/NextStepButton'

/**
 * Strong workouts (HUD-78 §2.4): a CSV, imported in one request. The
 * "Replace my Strong workouts" switch lives with the hub, which asks before
 * anything is deleted.
 */

export const STRONG_HELP = 'Strong: Settings → Export Strong Data. Upload the CSV.'

interface WorkoutResult {
  workouts_imported: number
  sets_imported: number
  first_date: string | null
  last_date: string | null
}

export function StrongImport({ incoming, onFiles, replace, onReplace }: {
  incoming?: Incoming | null
  onFiles: OnFiles
  replace: boolean
  onReplace: (v: boolean) => void
}) {
  const qc = useQueryClient()
  const upload = useMutation({
    mutationFn: ({ file, clear }: { file: File; clear: boolean }) => {
      const form = new FormData()
      form.append('file', file)
      return api.post<WorkoutResult>(`/api/upload/workout${clear ? '?clear_existing=true' : ''}`, form)
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['workouts'] })
      qc.invalidateQueries({ queryKey: ['workout-summary'] })
    },
  })

  useEffect(() => {
    if (incoming) upload.mutate({ file: incoming.file, clear: !!incoming.replace })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [incoming?.id])

  const r = upload.data
  if (upload.isPending) return <ImportProgress title="Importing workouts…" />
  if (r) {
    const range = r.first_date && r.last_date
      ? `${formatDay(r.first_date, DAY_OPTS)} – ${formatDay(r.last_date, DAY_OPTS)}` : null
    return (
      <div className="space-y-3">
        <p className="text-sm font-semibold text-neutral-900 dark:text-white tabular-nums">
          {[`${r.workouts_imported.toLocaleString('en-US')} ${r.workouts_imported === 1 ? 'workout' : 'workouts'}`,
            `${r.sets_imported.toLocaleString('en-US')} sets`, range].filter(Boolean).join(' · ')}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <NextStepButton />
          <Link to="/workouts" className={SECONDARY_PILL_CLS} onClick={() => resultAction('workouts', 'open_data')}>Open Workouts</Link>
          <button type="button" className={SECONDARY_PILL_CLS}
            onClick={() => { resultAction('workouts', 'another'); upload.reset() }}>Import another file</button>
        </div>
      </div>
    )
  }
  return (
    <div className="space-y-4">
      {upload.isError ? (
        <NotImported text={strongFailureText(upload.error)}>
          <ChooseFile onFiles={onFiles} accept=".csv,text/csv" />
        </NotImported>
      ) : (
        <DropTarget onFiles={onFiles} accept=".csv,text/csv" title="Drop a CSV here, or choose a file" hint={STRONG_HELP} />
      )}
      <div className="flex items-center justify-between gap-3">
        <span className="text-sm text-neutral-700 dark:text-neutral-200">Replace my Strong workouts</span>
        <Switch checked={replace} onChange={onReplace} label="Replace my Strong workouts" />
      </div>
    </div>
  )
}
