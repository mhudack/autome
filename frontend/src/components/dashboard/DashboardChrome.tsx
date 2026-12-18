import { useState, useEffect } from 'react'
import { Link } from 'react-router-dom'
import { AssistantLoginFlow, useAssistantStatus } from '../common/AssistantLogin'
import { useMoodSummary } from '../../hooks/useMood'
import { useClaudeStatus } from '../../hooks/useClaude'
import { useOuraSync, useOuraSyncStatus } from '../../hooks/useOura'
import { useWithingsSync, useWithingsSyncStatus } from '../../hooks/useWithings'
import { ConnectNotice } from '../devices/ConnectNotice'
import { useSetupHidden } from '../../hooks/useSetupHidden'

// Mood assessment reminder

export function MoodReminderCard() {
  const { data: summary } = useMoodSummary()
  if (!summary) return null
  // Never taken: that's a setup step (SetupChecklist), not a reminder.
  if (!summary.latest_phq9 || !summary.latest_gad7) return null
  const phq9Due = summary.phq9_due
  const gad7Due = summary.gad7_due
  if (!phq9Due && !gad7Due) return null
  // A routine check-in, in the same quiet card as everything else on the
  // page. It was an orange alert with a clock icon, which read as an
  // emergency for what is a two-minute questionnaire.
  const which = phq9Due && gad7Due ? 'low mood and anxiety checks' : phq9Due ? 'low mood check' : 'anxiety check'
  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-5 flex items-center gap-4">
      <div className="flex-1 min-w-0">
        <Link to="/mood" className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white hover:opacity-60 transition-opacity">Mood check-in</Link>
        <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-300">
          Time for your regular {which}: a couple of minutes on how the last two weeks have been.
        </p>
      </div>
      <Link to="/mood"
        className="shrink-0 px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium border border-neutral-900 dark:border-white text-neutral-900 dark:text-white hover:bg-neutral-900 hover:text-white dark:hover:bg-white dark:hover:text-black transition-colors">
        Start
      </Link>
    </div>
  )
}

// Date + live clock, with the colon blinking on the second like a digital
// display. Kept as its own component on purpose: it re-renders once a second,
// and folding that into Dashboard would re-render every chart on the page with
// it. The blink is CSS, so the tick only has to keep the digits honest.
export function DateTimeLine({ date }: { date: string }) {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    // Poll every second so the minute rolls over promptly, but return the
    // previous Date unchanged when the displayed value hasn't moved — React
    // bails out on identity, so this repaints 1×/minute rather than 60×.
    const id = setInterval(
      () =>
        setNow((prev) => {
          const next = new Date()
          return next.getMinutes() === prev.getMinutes() && next.getHours() === prev.getHours()
            ? prev
            : next
        }),
      1000,
    )
    return () => clearInterval(id)
  }, [])
  const hh = String(now.getHours()).padStart(2, '0')
  const mm = String(now.getMinutes()).padStart(2, '0')
  return (
    <div>
      <p className="text-xs uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
        {date}
        <span className="mx-2 text-neutral-300 dark:text-neutral-700">/</span>
        <span className="text-neutral-900 dark:text-white tabular-nums">
          {hh}
          <span className="animate-blink">:</span>
          {mm}
        </span>
      </p>
    </div>
  )
}

/** One quiet card, only when the assistant's server-side login has died —
 * the state where every AI feature (food estimation, extraction)
 * fails. It burned hours as a mystery 504 once; now it names itself and
 * carries the fix: the OAuth renewal runs right here, no terminal. */
export function AssistantHealthBanner() {
  // Only the operator runs on the server session; everyone else's AI is
  // their own Claude, which the setup checklist covers.
  const { data: claude } = useClaudeStatus()
  const { data } = useAssistantStatus(claude?.method === 'server')
  const state = data?.state
  if (claude?.method !== 'server') return null
  if (state !== 'expired' && state !== 'missing') return null
  return (
    <div className="rounded-2xl border border-amber-600/40 bg-amber-50 dark:bg-amber-900/15 px-4 py-3 space-y-2">
      <span className="text-xs font-semibold uppercase tracking-[0.18em] text-amber-700 dark:text-amber-400">
        Assistant offline
      </span>
      <p className="text-sm text-neutral-700 dark:text-neutral-300">
        The server's Claude login has {state === 'missing' ? 'gone missing' : 'expired'} —
        AI features (food estimates, insights) won't work until it's renewed.
      </p>
      <AssistantLoginFlow />
    </div>
  )
}

/** Connect notices for sign-ins that returned to the dashboard (the setup
 *  checklist and the empty sections start them with return_to '/'). Their
 *  sync-status subscriptions also keep the page filling in as data lands. */
export function DashboardConnectNotices() {
  const [setupHidden] = useSetupHidden()
  const { data: ouraSync } = useOuraSyncStatus()
  const { data: withingsSync } = useWithingsSyncStatus()
  const ouraSyncNow = useOuraSync()
  const withingsSyncNow = useWithingsSync()
  return (
    <>
      <ConnectNotice device="oura" sync={ouraSync} progressElsewhere={!setupHidden}
        onSyncNow={() => ouraSyncNow.mutate(undefined)} />
      <ConnectNotice device="withings" sync={withingsSync} progressElsewhere={!setupHidden}
        onSyncNow={() => withingsSyncNow.mutate(undefined)} />
    </>
  )
}
