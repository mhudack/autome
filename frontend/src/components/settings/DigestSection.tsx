import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Item, ItemHead } from './SettingsKit'
import { Switch } from '../common/Switch'
import { api } from '../../lib/api'
import { usePreferences } from '../../hooks/useTides'

/**
 * Settings → Dashboard → Weekly digest (HUD-43). On unless turned off (only
 * an explicit `false` is off, as on the server). Covers the email and the
 * push; the email's own unsubscribe link turns the same switch off.
 */
export function DigestSection() {
  const prefs = usePreferences()
  const qc = useQueryClient()
  const save = useMutation({
    mutationFn: (on: boolean) => api.put('/api/preferences', { values: { 'digest.enabled': on } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['preferences'] }),
  })
  const loaded = !!prefs.data
  const on = prefs.data?.['digest.enabled'] !== false
  return (
    <Item>
      <ItemHead
        title="Weekly digest"
        desc="A weekly email and push notification with your numbers from the past week."
        action={
          <Switch
            checked={on}
            disabled={!loaded || save.isPending}
            onChange={v => save.mutate(v)}
            label="Weekly digest"
          />
        }
      />
      {save.isError && <p className="mt-2 text-xs text-red-600 dark:text-red-400">Couldn't save. Try again.</p>}
    </Item>
  )
}
