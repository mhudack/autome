import { ItemHead } from './SettingsKit'
import { ACTION_PILL_CLS } from '../common/controls'
import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../../lib/api'

export interface Address {
  id: number
  label: string
  address: string | null
  postcode: string | null
  latitude: number | null
  longitude: number | null
  timezone: string
  is_primary: boolean
  aliases: string | null
}

const BLANK = {
  label: '',
  address: '',
  postcode: '',
  aliases: '',
  is_primary: false,
}

/**
 * Manage saved addresses for weather lookups.
 *
 * The primary address is the fallback location for a daily note with no
 * explicit override. Coordinates are geocoded server-side from the postcode on
 * save and stored, so weather never waits on a geocoder.
 */
export function AddressesSection() {
  const qc = useQueryClient()
  const { data, isLoading } = useQuery({
    queryKey: ['addresses'],
    queryFn: () => api.get<{ data: Address[] }>('/api/addresses'),
  })
  const [editing, setEditing] = useState<number | 'new' | null>(null)
  const [form, setForm] = useState<typeof BLANK>(BLANK)

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ['addresses'] })
    // The daily-note weather line reads through these, so it has to refetch too.
    qc.invalidateQueries({ queryKey: ['weather'] })
    setEditing(null)
  }

  const create = useMutation({
    mutationFn: (body: typeof BLANK) => api.post('/api/addresses', body),
    onSuccess: invalidate,
  })
  const update = useMutation({
    mutationFn: ({ id, body }: { id: number; body: typeof BLANK }) =>
      api.put(`/api/addresses/${id}`, body),
    onSuccess: invalidate,
  })
  const remove = useMutation({
    mutationFn: (id: number) => api.delete(`/api/addresses/${id}`),
    onSuccess: invalidate,
  })

  const addresses = data?.data ?? []

  const startEdit = (a: Address) => {
    setForm({
      label: a.label,
      address: a.address ?? '',
      postcode: a.postcode ?? '',
      aliases: a.aliases ?? '',
      is_primary: a.is_primary,
    })
    setEditing(a.id)
  }

  const save = () => {
    if (!form.label.trim()) return
    if (editing === 'new') create.mutate(form)
    else if (typeof editing === 'number') update.mutate({ id: editing, body: form })
  }

  const field = (
    label: string,
    key: keyof typeof BLANK,
    placeholder: string,
  ) => (
    <label className="block">
      <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
        {label}
      </span>
      <input
        value={form[key] as string}
        onChange={(e) => setForm({ ...form, [key]: e.target.value })}
        placeholder={placeholder}
        className="mt-1 w-full px-3 py-1.5 text-sm border border-neutral-300 dark:border-neutral-700 rounded-full bg-white dark:bg-black text-neutral-900 dark:text-white placeholder-neutral-400"
      />
    </label>
  )

  return (
    <div className="space-y-4">
      <ItemHead
        title="Addresses"
        desc="The primary address sets the weather for daily notes that don't name a place."
        action={
          <button
            onClick={() => {
              setForm(BLANK)
              setEditing('new')
            }}
            className={ACTION_PILL_CLS}
          >
            New
          </button>
        }
      />

      {isLoading ? (
        <p className="text-sm text-neutral-400">Loading…</p>
      ) : (
        <div className="divide-y divide-neutral-100 dark:divide-neutral-800 border-t border-neutral-100 dark:border-neutral-800">
          {addresses.map((a) => (
            <div key={a.id} className="py-3">
              {editing === a.id ? (
                <div className="space-y-2">
                  {field('Label', 'label', 'Home')}
                  {field('Address', 'address', '1 High Street, London')}
                  {field('Postcode', 'postcode', 'SW1A 1AA')}
                  {field('Aliases', 'aliases', 'home, london')}
                  <label className="flex items-center gap-2 text-xs text-neutral-600 dark:text-neutral-300">
                    <input
                      type="checkbox"
                      checked={form.is_primary}
                      onChange={(e) => setForm({ ...form, is_primary: e.target.checked })}
                    />
                    Primary — the default weather location
                  </label>
                  <div className="flex items-center gap-2 pt-1">
                    <button
                      onClick={save}
                      disabled={update.isPending}
                      className="px-3 py-1 rounded-full bg-neutral-900 dark:bg-white text-white dark:text-black text-[11px] uppercase tracking-[0.14em] hover:opacity-80 disabled:opacity-50"
                    >
                      Save
                    </button>
                    <button
                      onClick={() => setEditing(null)}
                      className="px-3 py-1 rounded-full border border-neutral-200 dark:border-neutral-800 text-[11px] uppercase tracking-[0.14em] text-neutral-500"
                    >
                      Cancel
                    </button>
                    <button
                      onClick={() => remove.mutate(a.id)}
                      className="ml-auto px-3 py-1 rounded-full border border-neutral-200 dark:border-neutral-800 text-[11px] uppercase tracking-[0.14em] text-neutral-400 hover:border-red-500 hover:text-red-600 dark:hover:text-red-400"
                    >
                      Delete
                    </button>
                  </div>
                </div>
              ) : (
                <button onClick={() => startEdit(a)} className="w-full text-left group">
                  <div className="flex items-baseline gap-2 flex-wrap">
                    <span className="text-sm font-medium text-neutral-900 dark:text-white group-hover:opacity-60">
                      {a.label}
                    </span>
                    {a.is_primary && (
                      <span className="text-[9px] uppercase tracking-[0.14em] px-1.5 py-0.5 rounded-full bg-neutral-900 dark:bg-white text-white dark:text-black">
                        primary
                      </span>
                    )}
                    {a.latitude == null && (
                      <span className="text-[9px] uppercase tracking-[0.14em] text-red-600 dark:text-red-400">
                        no coordinates
                      </span>
                    )}
                  </div>
                  {a.address && (
                    <div className="text-xs text-neutral-500 dark:text-neutral-400 mt-0.5">{a.address}</div>
                  )}
                </button>
              )}
            </div>
          ))}

          {addresses.length === 0 && editing !== 'new' && (
            <p className="py-3 text-sm text-neutral-500 dark:text-neutral-400">
              No addresses yet.
            </p>
          )}

          {editing === 'new' && (
            <div className="py-3 space-y-2">
              {field('Label', 'label', 'Home')}
              {field('Address', 'address', '1 High Street, London')}
              {field('Postcode', 'postcode', 'SW1A 1AA')}
              {field('Aliases', 'aliases', 'home, london')}
              <label className="flex items-center gap-2 text-xs text-neutral-600 dark:text-neutral-300">
                <input
                  type="checkbox"
                  checked={form.is_primary}
                  onChange={(e) => setForm({ ...form, is_primary: e.target.checked })}
                />
                Primary — the default weather location
              </label>
              <div className="flex items-center gap-2 pt-1">
                <button
                  onClick={save}
                  disabled={create.isPending}
                  className="px-3 py-1 rounded-full bg-neutral-900 dark:bg-white text-white dark:text-black text-[11px] uppercase tracking-[0.14em] hover:opacity-80 disabled:opacity-50"
                >
                  Save
                </button>
                <button
                  onClick={() => setEditing(null)}
                  className="px-3 py-1 rounded-full border border-neutral-200 dark:border-neutral-800 text-[11px] uppercase tracking-[0.14em] text-neutral-500"
                >
                  Cancel
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
