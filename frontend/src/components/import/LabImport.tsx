import { useEffect, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../../lib/api'
import {
  uploadFailureText, UPLOAD_FAILED_TEXT, type BloodTestUploadResult,
} from '../../hooks/useBloodTests'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { DropTarget, ChooseFile } from './DropTarget'
import { RunningDot, NotImported } from './ImportProgress'
import { LabResult, LabDuplicate } from './LabResult'
import { fileChosen } from '../../lib/importEvents'
import { INSIGHTS_QUERY_KEY } from '../../lib/dnaInsights'
import type { Incoming } from './rows'

/**
 * The lab report import: a drop target, "Reading your report…" with a
 * timer, then the result, "Already imported", or the server's coded copy.
 * The hub's lab row and the setup module's blood-test step both render this.
 *
 * `onFiles` hands a drop or a pick back to the hub, which detects it and
 * either starts it here (`incoming`) or asks first. Without it (first run)
 * the first file is sent as it is and the server decides.
 */

export const LAB_HINT = 'A PDF of your blood test results, from your lab or hospital portal.'

export function LabImport({ incoming, onFiles, compact = false, surface = 'row' }: {
  incoming?: Incoming | null
  onFiles?: (files: File[], method: 'drop' | 'picker') => void
  compact?: boolean
  surface?: 'row' | 'onboarding'
}) {
  const qc = useQueryClient()
  const [elapsed, setElapsed] = useState(0)
  const [failure, setFailure] = useState<string | null>(null)

  const upload = useMutation({
    mutationFn: (file: File) => {
      const form = new FormData()
      form.append('file', file)
      return api.post<BloodTestUploadResult>('/api/upload/blood-test', form)
    },
    onSuccess: (r) => {
      if (!r || (!r.duplicate && r.biomarkers_count === 0)) {
        setFailure(UPLOAD_FAILED_TEXT)
        return
      }
      setFailure(null)
      for (const k of ['blood-test-reports', 'blood-test-summary', 'blood-test-trends', 'phenoage', 'onboarding']) {
        qc.invalidateQueries({ queryKey: [k] })
      }
      qc.invalidateQueries({ queryKey: INSIGHTS_QUERY_KEY })
      qc.invalidateQueries({ queryKey: ['genome', 'prior-phenotype'] })
    },
    onError: (e) => {
      setFailure(uploadFailureText(e))
      qc.invalidateQueries({ queryKey: ['blood-test-failures'] })
    },
  })

  useEffect(() => {
    if (!upload.isPending) return
    setElapsed(0)
    const started = Date.now()
    const t = setInterval(() => setElapsed(Math.round((Date.now() - started) / 1000)), 1000)
    return () => clearInterval(t)
  }, [upload.isPending])

  const send = (file: File | undefined) => {
    if (!file || upload.isPending) return
    setFailure(null)
    upload.mutate(file)
  }

  // A file the hub has already identified and, where needed, confirmed.
  useEffect(() => {
    if (incoming) send(incoming.file)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [incoming?.id])

  const reset = () => { upload.reset(); setFailure(null) }
  const data = upload.data
  if (data?.duplicate) {
    return (
      <div className="space-y-3">
        <LabDuplicate result={data} />
        <button type="button" onClick={reset} className={SECONDARY_PILL_CLS}>Upload another report</button>
      </div>
    )
  }
  if (data && data.biomarkers_count > 0) return <LabResult result={data} onAnother={reset} compact={compact} />

  const choose = (files: File[], method: 'drop' | 'picker') => {
    if (onFiles) return onFiles(files, method)
    fileChosen('lab_pdf', method, surface === 'onboarding' ? 'onboarding' : 'row', true)
    send(files[0])
  }

  return (
    <div>
      {failure ? (
        <NotImported text={failure}>
          <ChooseFile onFiles={choose} accept=".pdf,application/pdf" />
        </NotImported>
      ) : (
        <DropTarget onFiles={choose} accept=".pdf,application/pdf" busy={upload.isPending}
          title="Drop a PDF here, or choose a file" hint={surface === 'onboarding' ? LAB_HINT : undefined}>
          {upload.isPending ? (
            <div aria-live="polite">
              <p className="text-sm font-semibold text-neutral-900 dark:text-white inline-flex items-center gap-2">
                <RunningDot />Reading your report…
              </p>
              <p className="mt-1 text-xs text-neutral-500 tabular-nums">
                {elapsed >= 20 ? 'Still reading. Scanned reports take longer.' : `${elapsed}s`}
              </p>
            </div>
          ) : undefined}
        </DropTarget>
      )}
    </div>
  )
}
