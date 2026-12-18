import { useEffect, useRef, useState } from 'react'
import { Item, ItemHead } from './SettingsKit'
import { Switch } from '../common/Switch'
import { FIELD_CLS } from '../common/controls'
import {
  useGratitudeEnabled,
  useGratitudeTime,
  useSetGratitudeEnabled,
  useSetGratitudeTime,
} from '../../hooks/useGratitude'
import { IS_NATIVE } from '../../lib/config'
import { enableNotifications, notificationsDenied } from '../../lib/push'

/**
 * Settings → Dashboard → Gratitude journal (HUD-320). Off by default. Off
 * hides the card, the nav item and the page, and keeps the entries. Turning
 * it either way sends no analytics event.
 *
 * Turning it on is when notification permission is asked for (APNs in the
 * app, Web Push in a browser), in the same click so the browser shows its
 * prompt. A refusal changes nothing else: the server emails instead. The one
 * line below says so only when notifications are refused (browser or iOS).
 *
 * The prompt time is a draft until the field loses focus or Enter is pressed
 * (HUD-364): the first digit of "19" is already a valid "01:00", so saving
 * on change, and disabling the field while that save ran, threw focus out
 * before the second digit. The draft stays on screen until the saved value
 * catches up, and stays after a failed save. Leaving the page, or the app
 * going to the background, with the field still focused saves it too.
 */
export function GratitudeSection() {
  const enabled = useGratitudeEnabled()
  const time = useGratitudeTime()
  const setEnabled = useSetGratitudeEnabled()
  const setTime = useSetGratitudeTime()
  const [denied, setDenied] = useState(false)
  const [draft, setDraft] = useState<string | null>(null)
  const flush = useRef(() => {})
  flush.current = () => { if (draft && draft !== time) setTime.mutate(draft) }

  useEffect(() => {
    let live = true
    void notificationsDenied().then(d => { if (live) setDenied(d) })
    return () => { live = false }
  }, [])

  function onToggle(on: boolean) {
    // First, inside the click: Safari shows the prompt only while the click
    // is still the current gesture.
    if (on) void enableNotifications().then(r => setDenied(r === 'denied'))
    setEnabled.mutate(on)
  }

  useEffect(() => {
    if (draft !== null && draft === time && !setTime.isPending) setDraft(null)
  }, [draft, time, setTime.isPending])

  useEffect(() => {
    const save = () => flush.current()
    const onHidden = () => { if (document.visibilityState === 'hidden') save() }
    window.addEventListener('pagehide', save)
    document.addEventListener('visibilitychange', onHidden)
    return () => {
      window.removeEventListener('pagehide', save)
      document.removeEventListener('visibilitychange', onHidden)
      save()
    }
  }, [])

  function commitTime() {
    if (draft && draft !== time) setTime.mutate(draft)
    else setDraft(null)
  }

  return (
    <Item>
      <ItemHead
        title="Gratitude journal"
        desc="Write what you're grateful for each day."
        action={
          <Switch
            checked={enabled === true}
            disabled={enabled === undefined || setEnabled.isPending}
            onChange={onToggle}
            label="Gratitude journal"
          />
        }
      />
      {setEnabled.isError && <p className="mt-2 text-xs text-red-600 dark:text-red-400">Couldn't save. Try again.</p>}
      {enabled === true && (
        <div className="mt-3 flex items-center gap-3">
          <span className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">Prompt time</span>
          <input
            type="time"
            value={draft ?? time}
            aria-label="Prompt time"
            onChange={e => setDraft(e.target.value)}
            onBlur={commitTime}
            onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229) e.currentTarget.blur() }}
            className={`${FIELD_CLS} text-sm`}
          />
          {setTime.isError && <span className="text-xs text-red-600 dark:text-red-400">Couldn't save. Try again.</span>}
        </div>
      )}
      {enabled === true && denied && (
        <p className="mt-2 text-xs text-neutral-500 dark:text-neutral-400">
          {IS_NATIVE
            ? 'Notifications are off for Autome in iOS Settings.'
            : 'Notifications are blocked in this browser. Prompts come by email.'}
        </p>
      )}
    </Item>
  )
}
