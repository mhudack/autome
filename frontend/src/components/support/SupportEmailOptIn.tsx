import { Switch } from '../common/Switch'
import { useSetSupportEmailPreference, useSupportEmailPreference } from '../../hooks/useSupport'

/**
 * The opt-in to support replies emailed in full (HUD-118). Off by default.
 * The wording comes from the server, which records the version the person
 * agreed to; nothing is shown until it has answered, so the switch never
 * sits next to words the server didn't send.
 */
export function SupportEmailOptIn({ className = '' }: { className?: string }) {
  const pref = useSupportEmailPreference()
  const set = useSetSupportEmailPreference()
  if (!pref.data) return null
  const { enabled, version, wording } = pref.data
  return (
    <div className={className}>
      <div className="flex items-start gap-3">
        <Switch
          checked={enabled}
          disabled={set.isPending}
          onChange={next => set.mutate({ enabled: next, version })}
          label="Email me replies in full"
        />
        <p className="text-xs text-neutral-600 dark:text-neutral-400">{wording}</p>
      </div>
      {set.isError && (
        <p className="mt-1 text-xs text-red-600 dark:text-red-400">Couldn't change this. Try again.</p>
      )}
    </div>
  )
}
