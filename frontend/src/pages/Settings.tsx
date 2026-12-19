import { useState, useEffect } from 'react'
import { useIsSupportOperator, useSetSupportEmailPreference, useSupportEmailPreference } from '../hooks/useSupport'
import { Switch } from '../components/common/Switch'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'
import { TidesSection } from '../components/settings/TidesSection'
import { Glp1Section } from '../components/settings/Glp1Section'
import { GratitudeSection } from '../components/settings/GratitudeSection'
import { HabitsSection } from '../components/settings/HabitsSection'
import { DigestSection } from '../components/settings/DigestSection'
import { UnitsSection } from '../components/settings/UnitsSection'
import { SetupSection } from '../components/settings/SetupSection'
import { DashboardModulesSection } from '../components/settings/DashboardModulesSection'
import { LocationSection } from '../components/settings/LocationSection'
import { IS_NATIVE } from '../lib/config'
import { lastError, clearLastError } from '../lib/lastError'
import { isWorkoutSyncEnabled, setWorkoutSyncEnabled, lastWorkoutImport,
         resyncWorkouts, pushWorkouts, lastWorkoutExport,
         type LastWorkoutSync } from '../lib/healthSync'
import { isVitalsEnabled, setVitalsEnabled, syncVitals, lastVitalsSync, deleteVitalsData,
         type LastVitalsSync } from '../lib/healthVitals'
import { isMoodImportEnabled, setMoodImportEnabled, isMoodExportEnabled, setMoodExportEnabled } from '../lib/healthMood'
import { isNutritionExportEnabled, setNutritionExportEnabled,
         lastNutritionSync, resyncNutrition, nutritionAccess,
         grantNutritionAccess, type LastNutritionSync,
         type NutritionAccess,
         isNutritionImportEnabled, setNutritionImportEnabled, lastNutritionPull, pullNutrition,
         type LastNutritionPull } from '../lib/healthNutrition'
import { AddressesSection } from '../components/settings/AddressesSection'
import { HRZonesSection } from '../components/settings/HRZonesSection'
import FoodGoals from './FoodGoals'
import { OuraSection } from '../components/settings/OuraSection'
import { PelotonSection } from '../components/settings/PelotonSection'
import { RenphoSection } from '../components/settings/RenphoSection'
import { WithingsSection } from '../components/settings/WithingsSection'
import { useAppleHealthStatus } from '../hooks/useAppleHealth'
import { ClaudeSection } from '../components/settings/ClaudeSection'
import { AntigravitySection } from '../components/settings/AntigravitySection'
import { SettingsGroup, Item, ItemHead, SMALL_BTN_CLS } from '../components/settings/SettingsKit'
import { ACTION_PILL_CLS, FIELD_CLS, togglePillCls } from '../components/common/controls'
import { Link, useLocation } from 'react-router-dom'
import { useAuth } from '../contexts/AuthContext'
import { McpSetup } from '../components/onboarding/McpSetup'
import { useClaudeStatus } from '../hooks/useClaude'
import { InviteItem } from '../components/settings/InviteSection'
import { ApoeSetting } from '../components/genome/ApoeChoice'
import { useFeatures } from '../hooks/useFeatures'
import { formatDay, relativeTime } from '../lib/datetime'
import { localDay } from '../hooks/useToday'

interface OAuthClient {
  client_id: string
  name: string
  created_at: string
  last_used_at: string | null
  expires_at: string | null
}

interface OAuthClientListResponse {
  clients: OAuthClient[]
}

/*
 * Settings is a few groups, each one card of hairline-divided items, with a
 * list of the groups to jump between: down the side on a wide screen, a row
 * of pills across the top on a phone. It had grown into eight differently
 * styled cards in no particular order — the Claude connector between tides
 * and Apple Health, a yellow privacy box, a green credentials box, and a
 * "Food logging" card that only said the Food page exists.
 */
const GROUPS = [
  { id: 'account', label: 'Account' },
  // Food goals moved here from their own page (HUD-227). The zone 2 weekly
  // goal stays with the HR zones under Training, which it is set against.
  { id: 'goals', label: 'Goals' },
  // Display units, one per type (HUD-425).
  { id: 'units', label: 'Units' },
  { id: 'claude', label: 'AI Assistants' },
  { id: 'devices', label: 'Devices' },
  { id: 'training', label: 'Training' },
  { id: 'genome', label: 'Genome' },
  // GLP-1 tracking is for everyone; tides stay behind the operator flag.
  { id: 'dashboard', label: 'Dashboard' },
] as const

function jumpTo(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  try { history.replaceState(null, '', `#${id}`) } catch { /* not kept */ }
}

/** Which group is on screen, for the nav. */
function useActiveGroup(): string {
  const [active, setActive] = useState<string>(GROUPS[0].id)
  useEffect(() => {
    const onScroll = () => {
      let current: string = GROUPS[0].id
      const present = GROUPS.filter(g => document.getElementById(g.id))
      for (const g of present) {
        if (document.getElementById(g.id)!.getBoundingClientRect().top < 140) current = g.id
      }
      // At the foot of the page the last groups can't scroll up to the line,
      // so whatever is last is the one being read.
      const atBottom = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4
      if (atBottom && present.length) current = present[present.length - 1].id
      setActive(current)
    }
    onScroll()
    window.addEventListener('scroll', onScroll, { passive: true })
    return () => window.removeEventListener('scroll', onScroll)
  }, [])
  return active
}

export function Settings() {
  const active = useActiveGroup()
  const { hash } = useLocation()
  const mikeOnly = !!useFeatures().data?.mike_only
  const groups = GROUPS.filter(g => !('mikeOnly' in g) || mikeOnly)

  // Arriving at /settings#claude or /settings#device-peloton — the groups
  // render after their data, so the browser's own jump can miss.
  useEffect(() => {
    const id = hash.slice(1)
    if (!id) return
    const timer = window.setTimeout(
      () => document.getElementById(id)?.scrollIntoView({ block: 'start' }),
      300,
    )
    return () => window.clearTimeout(timer)
  }, [hash])

  return (
    <div className="max-w-5xl mx-auto">
      <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
        Settings
      </h1>

      {/* Phone: one row of pills, pinned while scrolling. */}
      <nav className="md:hidden sticky top-[calc(3.5rem+env(safe-area-inset-top))] z-10 -mx-4 px-4 py-3 bg-neutral-50/95 dark:bg-neutral-900/95 backdrop-blur flex gap-2 overflow-x-auto">
        {groups.map(g => (
          <button key={g.id} type="button" onClick={() => jumpTo(g.id)} className={togglePillCls(active === g.id)}>
            {g.label}
          </button>
        ))}
      </nav>

      <div className="mt-4 md:grid md:grid-cols-[10rem_1fr] md:gap-8">
        {/* Wide: the groups down the side. */}
        <nav className="hidden md:block">
          <ul className="sticky top-24 space-y-1">
            {groups.map(g => (
              <li key={g.id}>
                <button type="button" onClick={() => jumpTo(g.id)}
                  className={`w-full text-left px-3 py-1.5 rounded-full text-sm transition-colors ${
                    active === g.id
                      ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                      : 'text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white'
                  }`}>
                  {g.label}
                </button>
              </li>
            ))}
          </ul>
        </nav>

        <div className="space-y-8 min-w-0">
          <SettingsGroup id="account" title="Account">
            <AccountItem />
            <InviteItem />
            <Item><AddressesSection /></Item>
            <WaitlistAdminItem />
            <CostAdminItem />
            <SupportInboxItem />
            <SupportEmailItem />
            <LegalItem />
            <ExportItem />
            <DeleteAccountItem />
          </SettingsGroup>

          {/* Not a SettingsGroup card: the goals form is already its own
              stack of cards, and a card around cards is a second idiom. */}
          <section id="goals" className="scroll-mt-32 md:scroll-mt-24">
            <h2 className="mb-2 px-1 text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
              Goals
            </h2>
            <FoodGoals embedded />
          </section>

          <SettingsGroup id="units" title="Units">
            <UnitsSection />
          </SettingsGroup>

          <SettingsGroup id="claude" title="AI Assistants">
            <Item><ClaudeSection /></Item>
            <AntigravitySection />
            <Item><ConnectorSection /></Item>
          </SettingsGroup>

          <SettingsGroup id="devices" title="Devices">
            {/* Every live device/service connection lives here with the same
                contract: status, Connect/Reconnect, Sync now, and 2-step
                Disconnect. Add Data and domain pages link straight here. */}
            <Item id="device-oura"><OuraSection /></Item>
            <Item id="device-withings"><WithingsSection /></Item>
            <Item id="device-renpho"><RenphoSection /></Item>
            <Item id="device-peloton"><PelotonSection /></Item>
            {IS_NATIVE ? <AppleHealthItems /> : <AppleHealthWebItem />}
            {mikeOnly && <LocationSection />}
            {IS_NATIVE && <LastErrorRow />}
          </SettingsGroup>

          <SettingsGroup id="training" title="Training">
            <Item><HRZonesSection /></Item>
          </SettingsGroup>

          <SettingsGroup id="genome" title="Genome">
            <Item><ApoeSetting /></Item>
          </SettingsGroup>

          <SettingsGroup id="dashboard" title="Dashboard">
            <DashboardModulesSection />
            <SetupSection />
            <Glp1Section />
            <GratitudeSection />
            <HabitsSection />
            <DigestSection />
            {mikeOnly && <TidesSection />}
          </SettingsGroup>
        </div>
      </div>
    </div>
  )
}

/** What each direction of the workout sync last did.
 *
 *  Both halves are fire-and-forget on launch, and neither could be seen from
 *  the outside. The pull needed a line because HealthKit hides read
 *  authorization — a query for data you may not read comes back empty and
 *  without an error, so "no workouts" and "not allowed to look" are the same
 *  observation. The push needed one for the same reason from the other side:
 *  it was writing a second copy of every workout into Health on any launch
 *  where that read failed, and said so only to the console.
 */
function WorkoutSyncStatus() {
  const [pull, setPull] = useState<LastWorkoutSync | null>(null)
  const [push, setPush] = useState<LastWorkoutSync | null>(null)
  const [busy, setBusy] = useState<'pull' | 'push' | null>(null)

  const refresh = () => {
    void lastWorkoutImport().then(setPull)
    void lastWorkoutExport().then(setPush)
  }
  useEffect(refresh, [])

  if (!IS_NATIVE) return null

  const run = async (which: 'pull' | 'push') => {
    setBusy(which)
    try { await (which === 'pull' ? resyncWorkouts() : pushWorkouts()) } finally { setBusy(null); refresh() }
  }

  const line = (label: string, last: LastWorkoutSync | null, which: 'pull' | 'push') => (
    <div className="flex items-start justify-between gap-4">
      <p className="text-xs text-neutral-500 dark:text-neutral-400">
        {last
          ? `Last ${label} ${new Date(last.at).toLocaleString()} — ${last.detail}`
          : `Not ${label === 'pull' ? 'pulled' : 'pushed'} yet on this device.`}
      </p>
      <button
        onClick={() => void run(which)}
        disabled={busy !== null}
        className={`${SMALL_BTN_CLS} shrink-0`}
      >
        {busy === which ? '…' : which === 'pull' ? 'Pull now' : 'Push now'}
      </button>
    </div>
  )

  return (
    <div className="mt-3 space-y-2">
      {line('pull', pull, 'pull')}
      {line('push', push, 'push')}
    </div>
  )
}

/** What the last Apple Health read did, and the two things to do about it.
 *
 *  The line exists for the reason the workout pull's does: a refused read
 *  and an empty Health look the same from in here, so "nothing arrived" has
 *  to be said as what was observed. */
function VitalsSyncStatus() {
  const [last, setLast] = useState<LastVitalsSync | null>(null)
  const [busy, setBusy] = useState<'read' | 'delete' | null>(null)
  const [deleted, setDeleted] = useState<string | null>(null)
  const queryClient = useQueryClient()
  const refresh = () => { void lastVitalsSync().then(setLast) }
  useEffect(refresh, [])

  if (!IS_NATIVE) return null

  const read = async () => {
    setBusy('read')
    try {
      await syncVitals()
      void queryClient.invalidateQueries({ queryKey: ['vitals-summary'] })
      void queryClient.invalidateQueries({ queryKey: ['apple-health-status'] })
    } finally { setBusy(null); refresh() }
  }
  const remove = async () => {
    if (!window.confirm('Delete everything imported from Apple Health? Apple Health itself is not changed.')) return
    setBusy('delete')
    try {
      const ok = await deleteVitalsData()
      setDeleted(ok ? 'Deleted.' : 'Not deleted. Try again.')
      void queryClient.invalidateQueries({ queryKey: ['vitals-summary'] })
      void queryClient.invalidateQueries({ queryKey: ['apple-health-status'] })
    } finally { setBusy(null) }
  }

  return (
    <div className="mt-3 space-y-2">
      <div className="flex items-start justify-between gap-4">
        <p className="text-xs text-neutral-500 dark:text-neutral-400">
          {last
            ? `Last read ${new Date(last.at).toLocaleString('en-US')} — ${last.detail}`
            : 'Not read yet on this device.'}
        </p>
        <button onClick={() => void read()} disabled={busy !== null} className={`${SMALL_BTN_CLS} shrink-0`}>
          {busy === 'read' ? '…' : 'Read now'}
        </button>
      </div>
      <div className="flex items-start justify-between gap-4">
        <p className="text-xs text-neutral-500 dark:text-neutral-400">{deleted ?? 'Imported Apple Health data'}</p>
        <button onClick={() => void remove()} disabled={busy !== null} className={`${SMALL_BTN_CLS} shrink-0`}>
          {busy === 'delete' ? '…' : 'Delete'}
        </button>
      </div>
    </div>
  )
}

function NutritionImportStatus() {
  const [last, setLast] = useState<LastNutritionPull | null>(null)
  const [busy, setBusy] = useState(false)
  const refresh = () => { void lastNutritionPull().then(setLast) }
  useEffect(refresh, [])

  if (!IS_NATIVE) return null

  const sync = async () => {
    setBusy(true)
    try {
      await pullNutrition()
      refresh()
    } finally {
      setBusy(false)
    }
  }

  const when = last ? new Date(last.at).toLocaleString() : null
  let line = 'Not synced yet on this device.'
  if (last && !last.ok) line = `Last attempt ${when} — ${last.detail}`
  else if (last?.none) line = `No nutrition from other apps found. Last sync ${when}.`
  else if (last) line = `From ${last.sources.map((s) => s.name).join(', ')}. Last sync ${when}.`

  return (
    <div className="mt-3 flex items-center justify-between gap-4">
      <p className="text-xs text-neutral-500 dark:text-neutral-400">{line}</p>
      <button onClick={sync} disabled={busy} className={`${SMALL_BTN_CLS} shrink-0`}>
        {busy ? '…' : 'Sync now'}
      </button>
    </div>
  )
}

function NutritionSyncStatus() {
  const [last, setLast] = useState<LastNutritionSync | null>(null)
  const [access, setAccess] = useState<NutritionAccess | null>(null)
  const [busy, setBusy] = useState(false)

  const refresh = () => {
    void lastNutritionSync().then(setLast)
    void nutritionAccess().then(setAccess)
  }
  useEffect(refresh, [])

  if (!IS_NATIVE) return null

  const resync = async () => {
    setBusy(true)
    try {
      await resyncNutrition()
      refresh()
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="mt-3 flex items-center justify-between gap-4">
      <div className="text-xs text-neutral-500 dark:text-neutral-400">
        <p>
          {last
            ? `Last attempt ${new Date(last.at).toLocaleString()} — ${last.detail}`
            : 'Not synced yet on this device.'}
        </p>
        {/* Two different problems, two different instructions. Merging them
            offered an Allow button for types that had been refused, where
            tapping it does nothing at all — iOS never re-asks. */}
        {access?.askable.length ? (
          <p className="mt-1">
            Apple Health hasn&rsquo;t been asked about: {access.askable.join(', ')}.{' '}
            <button
              onClick={async () => { await grantNutritionAccess(); refresh() }}
              className="underline decoration-dotted underline-offset-2"
            >
              Ask now
            </button>
          </p>
        ) : null}
        {access?.refused.length ? (
          <p className="mt-1">
            Apple Health is refusing: {access.refused.join(', ')}. iOS will not
            ask again once a sheet has been declined, so this can only be
            changed in the Health app: <b>Health → Profile → Apps &amp;
            Services → Autome</b>, and turn each one on.
          </p>
        ) : null}
      </div>
      <button
        onClick={resync}
        disabled={busy}
        className={`${SMALL_BTN_CLS} shrink-0`}
      >
        {busy ? 'Syncing…' : 'Resync'}
      </button>
    </div>
  )
}

/** The last unhandled JavaScript error, if there was one.
 *
 *  Here because "the app crashes" needed disambiguating: an unhandled JS
 *  error blanks the webview and looks exactly like the process dying, but
 *  only one of the two leaves a crash log. If this row is empty after a
 *  crash, it was native.
 */
function LastErrorRow() {
  const [err, setErr] = useState(() => lastError())
  if (!err) return null
  return (
    <Item>
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <p className="text-sm font-semibold text-neutral-900 dark:text-white">Last error</p>
          <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-0.5 break-words">
            {new Date(err.at).toLocaleString()} — {err.message}
            {err.source ? ` (${err.source})` : ''}
          </p>
          {err.stack && (
            <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words text-[10px] leading-snug text-neutral-400">
              {err.stack}
            </pre>
          )}
        </div>
        <button
          onClick={() => { clearLastError(); setErr(null) }}
          className={`${SMALL_BTN_CLS} shrink-0`}
        >
          Clear
        </button>
      </div>
    </Item>
  )
}

function HealthToggleRow({
  title,
  description,
  load,
  apply,
  children,
}: {
  title: string
  description: string
  load: () => Promise<boolean>
  apply: (on: boolean) => Promise<string | null>
  children?: React.ReactNode
}) {
  const [enabled, setEnabled] = useState(false)
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState<string | null>(null)

  useEffect(() => {
    load().then(setEnabled)
  }, [])

  const toggle = async () => {
    const next = !enabled
    setBusy(true)
    setStatus(null)
    try {
      setEnabled(next)
      const msg = await apply(next)
      setStatus(msg)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Item>
      <ItemHead
        title={title}
        desc={description}
        action={<Switch checked={enabled} onChange={toggle} disabled={busy} label={title} />}
      />
      {status && <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-2">{status}</p>}
      {children}
    </Item>
  )
}

function AppleHealthWebItem() {
  const { data: status, isLoading } = useAppleHealthStatus()
  const connected = !!status?.connected
  const synced = relativeTime(status?.last_sync ?? null)

  return (
    <Item id="device-apple-health">
      <div className="mb-1 flex items-center justify-between gap-3 flex-wrap">
        <h3 className="text-sm font-semibold text-neutral-900 dark:text-white">Apple Health</h3>
        <span
          className={`inline-block h-2 w-2 rounded-full shrink-0 ${
            isLoading
              ? 'bg-neutral-300 dark:bg-neutral-700 animate-pulse'
              : connected
                ? 'bg-green-500'
                : 'bg-neutral-300 dark:bg-neutral-700'
          }`}
        />
      </div>
      <p className="text-xs text-neutral-600 dark:text-neutral-300">
        {isLoading
          ? 'Checking…'
          : connected
            ? (synced ? `Connected on iPhone · synced ${synced}` : 'Connected on iPhone.')
            : 'Not connected.'}
      </p>
      <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">
        {connected
          ? 'Manage Apple Health sync toggles in Settings → Devices in the Autome iPhone app.'
          : 'Open Autome on your iPhone to connect Apple Health (vitals, workouts, mood, and nutrition).'}
      </p>
    </Item>
  )
}

function AppleHealthItems() {
  return (
    <div id="device-apple-health" className="scroll-mt-32 md:scroll-mt-24 divide-y divide-neutral-100 dark:divide-neutral-800">
      <HealthToggleRow
        title="Read from Apple Health"
        description="Steps, active energy, heart rate, resting heart rate, HRV, sleep, VO2 max and weight. Read only; the first read goes back through all of Apple Health's history."
        load={isVitalsEnabled}
        apply={async (on) => {
          const r = await setVitalsEnabled(on)
          if (!on) return null
          if (!r) return 'Apple Health is unavailable on this device.'
          return r.detail
        }}
      >
        <VitalsSyncStatus />
      </HealthToggleRow>
      {/* "to Apple Health" was the whole label while this switch also gated
          the IMPORT, so there was no reason to turn it on unless you wanted
          the export — and the Peloton rides it was quietly holding back were
          invisible either way. It says both directions now. */}
      <HealthToggleRow
        title="Sync workouts with Apple Health"
        description="Writes your logged workouts to Apple Health, and brings back workouts other apps recorded there — Peloton, Strava, Apple Fitness. Oura's are skipped; they already arrive through Oura."
        load={isWorkoutSyncEnabled}
        apply={async (on) => {
          const r = await setWorkoutSyncEnabled(on)
          if (!r) return 'Apple Health is unavailable on this device.'
          if (r.authorized === false) return 'Apple Health write access is off — open Health → Sharing → Apps → Autome and turn on “Workouts”, then toggle this off and on.'
          if (r.error) return `Synced ${r.synced}. Issue: ${r.error}`
          return `Synced ${r.synced} workout${r.synced === 1 ? '' : 's'}${r.rewritten ? `, corrected the times on ${r.rewritten}` : ''}${r.skipped ? ` (${r.skipped} already there)` : ''}.`
        }}
      >
        <WorkoutSyncStatus />
      </HealthToggleRow>
      <HealthToggleRow
        title="Import mood from Apple Health"
        description="Imports your Apple Health “State of Mind” entries and charts them with your diary mood."
        load={isMoodImportEnabled}
        apply={async (on) => {
          const r = await setMoodImportEnabled(on)
          if (!r) return 'Apple Health is unavailable on this device.'
          if (!r.available) return 'Needs iOS 18+ (that’s when Apple exposes State of Mind to apps).'
          if (r.error) return `Import error: ${r.error}`
          if (r.queried === 0) {
            return 'Found 0 State of Mind entries. In the Health permission sheet, make sure “State of Mind” is turned ON for Autome (Health → Sharing → Apps → Autome), then toggle this off and on.'
          }
          return `Imported ${r.imported} new of ${r.queried} State of Mind entries found.`
        }}
      />
      <HealthToggleRow
        title="Export food log to Apple Health"
        description="Writes each entry as a Health “food” with its calories and macros. Caffeine and alcohol go with it."
        load={isNutritionExportEnabled}
        apply={async (on) => {
          const r = await setNutritionExportEnabled(on)
          // `null` here means the toggle went OFF, which is a success. The
          // old text claimed Apple Health was unavailable — the one message
          // guaranteed to be wrong, since it only appears when everything
          // worked.
          if (!r) return on ? 'Apple Health is unavailable on this device.' : null
          if (!r.available) return 'Apple Health is unavailable on this device.'
          if (r.error) return `Export error: ${r.error}`
          if (r.pending === 0) return 'Nothing in the food log to export yet.'
          return `Wrote ${r.saved} of ${r.pending}${r.skipped ? ` (${r.skipped} already there)` : ''}.`
        }}
      >
        <NutritionSyncStatus />
      </HealthToggleRow>
      <HealthToggleRow
        title="Import nutrition from Apple Health"
        description="Reads the calories and nutrients other apps log in Apple Health, by app, and shows them with your food log. Read-only; nothing is written back. Turning it off removes the data already imported."
        load={isNutritionImportEnabled}
        apply={async (on) => {
          const r = await setNutritionImportEnabled(on)
          if (!r) return on ? 'Apple Health is unavailable on this device.' : null
          if (!on) return r.detail
          if (!r.ok) return `Import error: ${r.detail}`
          if (r.none) return 'No nutrition from other apps found.'
          return `Found ${r.sources.map((s) => s.name).join(', ')}.`
        }}
      >
        <NutritionImportStatus />
      </HealthToggleRow>
      <HealthToggleRow
        title="Export questionnaires to Apple Health"
        description="Writes your low mood and anxiety check-ins to Apple Health as scored assessments. The high mood & energy and enjoyment checks stay here — Apple has no type for them."
        load={isMoodExportEnabled}
        apply={async (on) => {
          const r = await setMoodExportEnabled(on)
          if (!r) return 'Apple Health is unavailable on this device.'
          if (!r.available) return r.error ?? 'Needs iOS 18+ for scored assessments.'
          if (r.error) return `Export error: ${r.error}`
          if (r.pending === 0) return 'No low mood or anxiety check-ins to export yet.'
          return `Wrote ${r.saved} of ${r.pending}${r.skipped ? ` (${r.skipped} already there)` : ''}.`
        }}
      />
    </div>
  )
}


/** Operators only: the waitlist approvals page. The operator is the account
 *  whose AI runs on the server session (Claude status method "server"); the
 *  page's API refuses everyone else regardless. */
function WaitlistAdminItem() {
  const { data } = useClaudeStatus()
  if (data?.method !== 'server') return null
  return (
    <Item>
      <ItemHead
        title="Access"
        desc="The waitlist and approvals, everyone with access, and invite codes."
        action={<Link to="/admin/waitlist" className={SMALL_BTN_CLS}>Open</Link>}
      />
    </Item>
  )
}

/** Operators only: cost per user (HUD-38). Same gate as Access: the
 *  account on the server session; the API refuses everyone else. */
function CostAdminItem() {
  const { data } = useClaudeStatus()
  if (data?.method !== 'server') return null
  return (
    <Item>
      <ItemHead
        title="Costs"
        desc="What each person costs to run, by month."
        action={<Link to="/admin/costs" className={SMALL_BTN_CLS}>Open</Link>}
      />
    </Item>
  )
}

/** HUD-118: the opt-in to support replies emailed in full, also on the
 *  support form and each request's page. */
function SupportEmailItem() {
  const pref = useSupportEmailPreference()
  const set = useSetSupportEmailPreference()
  if (!pref.data) return null
  const { enabled, version, wording } = pref.data
  return (
    <Item>
      <ItemHead
        title="Support replies by email"
        desc={wording}
        action={<Switch checked={enabled} disabled={set.isPending} label="Email me replies in full"
          onChange={next => set.mutate({ enabled: next, version })} />}
      />
      {set.isError && <p className="text-xs text-red-600 dark:text-red-400 mt-2">Couldn't change this. Try again.</p>}
    </Item>
  )
}

/** Operators only: the support inbox (HUD-68). Drawn only once the inbox
 *  has answered; to anyone else it's a 404 and this renders nothing. */
function SupportInboxItem() {
  const isOperator = useIsSupportOperator()
  if (!isOperator) return null
  return (
    <Item>
      <ItemHead
        title="Support inbox"
        desc="Requests, replies and granted records."
        action={<Link to="/operator/support" className={SMALL_BTN_CLS}>Open</Link>}
      />
    </Item>
  )
}

function AccountItem() {
  const { user, logout } = useAuth()
  return (
    <Item>
      <ItemHead
        title={user?.name || 'Signed in'}
        desc={<>Signed in with Google as {user?.email}.</>}
        action={
          <button type="button" onClick={() => void logout()} className={SMALL_BTN_CLS}>
            Sign out
          </button>
        }
      />
    </Item>
  )
}

function LegalItem() {
  return (
    <Item>
      <ItemHead
        title="Privacy & terms"
        desc={
          <span className="flex flex-wrap gap-x-4 gap-y-1">
            <Link to="/privacy" className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid">Privacy policy</Link>
            <Link to="/terms" className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid">Terms of service</Link>
          </span>
        }
      />
    </Item>
  )
}

interface AccountExport {
  id: string
  status: 'pending' | 'running' | 'ready' | 'downloaded' | 'expired' | 'failed'
  size_bytes: number | null
  expires_at: string | null
}

function formatBytes(n: number | null): string {
  if (!n) return ''
  if (n < 1024 * 1024) return `${Math.max(1, Math.round(n / 1024))} KB`
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`
  return `${(n / 1024 ** 3).toFixed(2)} GB`
}

/** Everything in the account as one zip (HUD-34). Built in the background;
 *  the archive downloads once, then the server deletes it. */
function ExportItem() {
  const queryClient = useQueryClient()
  const [error, setError] = useState<string | null>(null)
  const [downloading, setDownloading] = useState(false)
  const { data } = useQuery<{ export: AccountExport | null }>({
    queryKey: ['accountExport'],
    queryFn: () => api.get('/api/account/export'),
    refetchInterval: (q) => {
      const s = q.state.data?.export?.status
      return s === 'pending' || s === 'running' ? 3000 : false
    },
  })
  const start = useMutation({
    mutationFn: () => api.post<AccountExport>('/api/account/export'),
    onSuccess: (d) => { setError(null); queryClient.setQueryData(['accountExport'], { export: d }) },
    onError: (e: Error) => setError(e.message),
  })
  const exp = data?.export ?? null
  const working = exp?.status === 'pending' || exp?.status === 'running'

  async function download(e: AccountExport) {
    setDownloading(true)
    setError(null)
    try {
      const r = await fetch(`/api/account/export/${encodeURIComponent(e.id)}/download`, { credentials: 'include' })
      if (!r.ok) throw new Error((await r.json().catch(() => null))?.detail ?? `Download failed (${r.status})`)
      const blob = await r.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `autome-export-${localDay()}.zip`
      document.body.appendChild(a)
      a.click()
      a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 60_000)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Download failed')
    } finally {
      setDownloading(false)
      void queryClient.invalidateQueries({ queryKey: ['accountExport'] })
    }
  }

  let desc: string = 'Everything in your account as a zip: a CSV per table, your genome as a VCF, and the files you uploaded.'
  if (working) desc = 'Preparing your export.'
  else if (exp?.status === 'ready')
    desc = `Ready${exp.size_bytes ? `, ${formatBytes(exp.size_bytes)}` : ''}. Downloads once; available until ${
      exp.expires_at ? new Date(exp.expires_at).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : 'it expires'}.`
  else if (exp?.status === 'failed') desc = 'The last export failed.'

  return (
    <Item>
      <ItemHead
        title="Export your data"
        desc={<>{desc}{error && <span className="block mt-1 text-neutral-900 dark:text-white">{error}</span>}</>}
        action={exp?.status === 'ready'
          ? <button type="button" className={SMALL_BTN_CLS} disabled={downloading} onClick={() => void download(exp)}>
              {downloading ? 'Downloading' : 'Download'}
            </button>
          : <button type="button" className={SMALL_BTN_CLS} disabled={working || start.isPending} onClick={() => start.mutate()}>
              {working || start.isPending ? 'Preparing' : 'Export'}
            </button>}
      />
    </Item>
  )
}

/** Deletes the account and everything in it. The address has to be typed. */
function DeleteAccountItem() {
  const { user, logout } = useAuth()
  const [open, setOpen] = useState(false)
  const [typed, setTyped] = useState('')
  const [error, setError] = useState<string | null>(null)
  const email = user?.email ?? ''
  const matches = !!email && typed.trim().toLowerCase() === email.toLowerCase()
  const del = useMutation({
    mutationFn: () => api.post('/api/account/delete', { confirm: typed.trim() }),
    onSuccess: () => { void logout() },
    onError: (e: Error) => setError(e.message),
  })
  return (
    <Item>
      <ItemHead
        title="Delete your account"
        desc="This deletes your account, your records, your genome and your files within 30 days. It can't be undone. Download your export first. Withings and Spotify: disconnect us there too."
        action={!open && (
          <button type="button" className={SMALL_BTN_CLS} onClick={() => setOpen(true)}>Delete</button>
        )}
      />
      {open && (
        <form
          className="mt-3 flex flex-col sm:flex-row gap-2"
          onSubmit={(e) => { e.preventDefault(); if (matches) del.mutate() }}
        >
          <label className="sr-only" htmlFor="delete-confirm">Type your email address to confirm</label>
          <input
            id="delete-confirm"
            type="email"
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
            placeholder={`Type ${email} to confirm`}
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            className={`${FIELD_CLS} text-sm flex-1 min-w-0`}
          />
          <div className="flex gap-2">
            <button type="submit" className={`${ACTION_PILL_CLS} disabled:opacity-40`} disabled={!matches || del.isPending}>
              {del.isPending ? 'Deleting' : 'Delete account'}
            </button>
            <button type="button" className={SMALL_BTN_CLS} onClick={() => { setOpen(false); setTyped(''); setError(null) }}>
              Cancel
            </button>
          </div>
          {error && <p className="text-xs text-neutral-900 dark:text-white sm:basis-full">{error}</p>}
        </form>
      )}
    </Item>
  )
}

/** Claude (claude.ai, the desktop app) reading this account's data, as a
 *  custom connector. OAuth does the sign-in, so this shows the URL, the
 *  steps and the connections already made (HUD-299). */
function ConnectorSection() {
  const queryClient = useQueryClient()

  const { data, isLoading } = useQuery<OAuthClientListResponse>({
    queryKey: ['oauthClients'],
    queryFn: () => api.get<OAuthClientListResponse>('/api/auth/oauth/clients'),
  })

  const revokeClient = useMutation({
    mutationFn: (clientId: string) => api.delete(`/api/auth/oauth/clients/${clientId}`),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['oauthClients'] }),
  })

  const clients = data?.clients ?? []

  return (
    <div className="space-y-4">
      <ItemHead
        title="Use your data in your AI"
        desc="Add Autome to Claude, Claude Code, Antigravity, ChatGPT, or Codex as an MCP connector."
      />
      <McpSetup />

      {!isLoading && clients.length > 0 && (
        <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
          {clients.map((c) => (
            <li key={c.client_id} className="py-2.5 flex items-center justify-between gap-3">
              <div className="min-w-0">
                <div className="text-sm text-neutral-900 dark:text-white truncate">{c.name}</div>
                <div className="text-[11px] text-neutral-400 dark:text-neutral-500 tabular-nums">
                  Created {formatDay(c.created_at)}
                  {c.last_used_at && <> · last used {formatDay(c.last_used_at)}</>}
                </div>
              </div>
              <button type="button" onClick={() => revokeClient.mutate(c.client_id)}
                disabled={revokeClient.isPending}
                className="shrink-0 text-[10px] uppercase tracking-[0.12em] text-neutral-400 hover:text-red-600 dark:hover:text-red-400">
                Revoke
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
