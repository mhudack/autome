import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useUnits } from '../../hooks/useUnits'
import { formatBodyWeight } from '../../lib/units'
import { formatDay } from '../../lib/datetime'
import { ACTION_PILL_CLS, SECONDARY_PILL_CLS } from '../common/controls'

type History = {
  first: string
  last: string
  count: number
  fat_count: number
  latest_kg: number
  added: number
}

/**
 * File-only RENPHO CSV importer for Add Data → Sources.
 * Live RENPHO Health account syncing lives under Connections and Settings → Devices.
 */
export function RenphoCsvImport() {
  const client = useQueryClient()
  const units = useUnits()
  const [file, setFile] = useState<File>()
  const [order, setOrder] = useState('auto')
  const [preview, setPreview] = useState<History>()
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)

  function refreshCharts() {
    return client.invalidateQueries({
      predicate: ({ queryKey: [key] }) =>
        typeof key === 'string' &&
        (key.startsWith('withings-') || key === 'energy-balance'),
    })
  }

  async function submit(confirm: boolean) {
    if (!file || busy) return
    setBusy(true)
    setMessage('')
    const data = new FormData()
    data.append('file', file)
    data.append('date_order', order)
    data.append('confirm', String(confirm))
    try {
      const response = await fetch('/api/renpho/import', { method: 'POST', credentials: 'include', body: data })
      const result = await response.json()
      if (!response.ok) {
        setMessage(typeof result.detail === 'string' ? result.detail : 'Check the file and try again.')
        return
      }
      const history: History = result
      if (!confirm) {
        setPreview(history)
        return
      }
      setPreview(undefined)
      setMessage(`Added ${history.added} of ${history.count} readings. Existing readings were kept.`)
      await refreshCharts()
    } catch {
      setMessage('Could not read the response. It’s safe to retry the same file.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-3 text-xs text-neutral-600 dark:text-neutral-300">
      <p>
        In RENPHO Health, open Body Fat Scale → History → Export data. Choose one profile and a date range.
        Use an English CSV with weights in kg or lb.
      </p>
      <p className="text-neutral-500 dark:text-neutral-400">
        For automatic updates, connect your RENPHO account in Connections below (or allow RENPHO to write weight to Apple Health).
      </p>
      <input
        aria-label="RENPHO CSV"
        className="block w-full text-xs"
        disabled={busy}
        type="file"
        accept=".csv,text/csv"
        onChange={(event) => {
          setFile(event.target.files?.[0])
          setPreview(undefined)
          setMessage('')
        }}
      />
      {file && (
        <label className="flex flex-wrap items-center gap-2 text-neutral-700 dark:text-neutral-200">
          Date order
          <select
            className="rounded-lg border border-neutral-300 bg-transparent px-2 py-1 text-xs dark:border-neutral-700"
            value={order}
            disabled={busy}
            onChange={(event) => {
              setOrder(event.target.value)
              setPreview(undefined)
              setMessage('')
            }}
          >
            <option value="auto">Detect automatically</option>
            <option value="mdy">Month first</option>
            <option value="dmy">Day first</option>
          </select>
        </label>
      )}
      {preview && (
        <p aria-live="polite" className="text-neutral-900 dark:text-white">
          {preview.count} readings from {formatDay(preview.first)} to {formatDay(preview.last)}.
          {' '}{preview.fat_count} include body fat. Latest weight {formatBodyWeight(preview.latest_kg, units.body_weight)}.
        </p>
      )}
      {file && (
        <button
          type="button"
          className={preview ? ACTION_PILL_CLS : SECONDARY_PILL_CLS}
          disabled={busy}
          onClick={() => void submit(!!preview)}
        >
          {busy ? 'Processing…' : preview ? 'Import readings' : 'Preview readings'}
        </button>
      )}
      {message && <p role="status" className="text-neutral-900 dark:text-white">{message}</p>}
    </div>
  )
}
