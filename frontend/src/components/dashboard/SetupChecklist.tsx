import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useOuraConnect, useOuraSyncStatus } from '../../hooks/useOura'
import { useWithingsConnect, useWithingsSyncStatus } from '../../hooks/useWithings'
import { connectLanding } from '../../lib/deviceConnect'
import { useStepStatuses } from '../../hooks/useStepStatuses'
import { useSetupHidden } from '../../hooks/useSetupHidden'
import {
  answersOf, buildSteps, clientNames, trackAnswered, useFinishOnboarding, useMarkStep, useOnboarding,
  VIA_APPLE_HEALTH, type StepKey,
} from '../../lib/onboarding'
import { IS_NATIVE } from '../../lib/config'
import { track } from '../../lib/analytics'
import { SetupFlowContext } from '../../lib/setupFlow'
import { aiSetupStep, parseSetupSteps, serializeSetupSteps } from '../../lib/setupCache'
import { resolveWizardState } from '../../lib/setupWizard'
import { useAnswerGlp1Setup, useGlp1SetupQuestionShown } from '../../hooks/useGlp1'
import { TrackQuestion } from '../onboarding/TrackQuestion'
import { BloodTestFirst } from '../onboarding/BloodTestFirst'
import { ConnectAI } from '../onboarding/ConnectAI'
import { GenomeImport } from '../import/GenomeImport'
import { RunningDot } from '../import/ImportProgress'
import { ACTION_PILL_CLS, togglePillCls } from '../common/controls'

/**
 * "Get set up": the whole first run (HUD-294), presented as an inline
 * step-by-step wizard at the top of the dashboard.
 *
 * Shows one focused step at a time with a numbered step bar, clear directive
 * actions, and Back / Skip / Next / Finish controls. Steps come from
 * lib/onboarding's buildSteps and tick from real data, not clicks. Results
 * appear in place; nobody leaves the dashboard to finish setup. Shown until
 * every required step is done, then once as a done line; hideable per person,
 * server-side (Settings brings it back).
 */

export { useSetupHidden }

type StepState = 'done' | 'in_progress' | 'todo'

interface Step {
  key: string
  title: string
  body: string
  state: StepState
  /** Parts of a step that tick on their own (e.g. MCP connector vs optional in-app Claude). */
  subitems?: { label: string; done: boolean; optional?: boolean }[]
  /** Shown instead of the action while something is under way. */
  status?: string
  /** A problem starting the action (e.g. connecting from the iPhone app).
   *  Live only — never cached. */
  note?: string
  /** `onClick` when the step can start itself (connecting a device goes
   *  straight to the sign-in); `to` otherwise, and as the fallback for a
   *  cached step, which can't carry a function. */
  action?: { label: string; to: string; onClick?: () => void }
  /** A second answer beside the action ("No"), for a step that is a
   *  question. Live only: a cached step drops it with its handler. */
  dismiss?: { label: string; onClick?: () => void }
  /** Sends no analytics event and is left out of the counts events carry:
   *  the step's mere presence says something about the person's health. */
  private?: boolean
  /** An answer is being saved: both buttons are disabled. Live only. */
  busy?: boolean
  /** Doesn't block the module's done state. */
  optional?: boolean
  /** What the step's done line adds ("Connected to Claude"). */
  doneNote?: string
  /** The step's interactive workspace inside the wizard. Live only. */
  panel?: ReactNode
}

/** The setup question for GLP-1 tracking (HUD-143). A generic key: it is
 *  this step's id everywhere, the browser's cached copy included. */
const OPTIONAL_TRACKING_KEY = 'optional_tracking'

/** Steps whose panel shows a result, so the wizard stays on that step once it
 *  turns done until the person moves on. */
const PINNED: string[] = ['blood_test', 'ai', 'genome', 'food']

const STEP_SHORT_LABELS: Record<string, string> = {
  track: 'Basics',
  genome: 'Genome',
  blood_test: 'Blood test',
  ai: 'Connect AI',
  oura: 'Oura',
  withings: 'Withings',
  apple_health: 'Apple Health',
  food: 'Food',
  food_goals: 'Goals',
  mood: 'Mood',
  diary: 'Diary',
  [OPTIONAL_TRACKING_KEY]: 'Extras',
}

const STEP_LINKS: Record<StepKey, { label: string; to: string }> = {
  track: { label: 'Answer', to: '/' },
  oura: { label: 'Connect', to: '/oura' },
  withings: { label: 'Connect', to: '/scales' },
  apple_health: { label: 'Connect', to: '/settings#devices' },
  blood_test: { label: 'Upload PDF', to: '/upload?type=lab&from=setup_checklist' },
  ai: { label: 'Connect', to: '/claude' },
  food: { label: 'Log food', to: '/food?add=1' },
  genome: { label: 'Upload', to: '/upload?type=genome&from=setup_checklist' },
  food_goals: { label: 'Set goals', to: '/settings#goals' },
  mood: { label: 'Start', to: '/mood' },
  diary: { label: 'Write', to: '/wiki' },
}

/** Every step, once its data has loaded; null until then, so the card never
 *  flashes "not done" at someone who has done it. The rules are first run's
 *  (lib/onboarding buildSteps); each step that runs inline carries its panel. */
export function useSetupSteps(onTrackDone?: () => void): Step[] | null {
  const onboarding = useOnboarding()
  const { statuses, loading, aiClients } = useStepStatuses()
  // Watching both devices' sync here also keeps the dashboard filling in
  // while a just-connected device's first import runs (the hooks reload data
  // at each step).
  const ouraSync = useOuraSyncStatus()
  const withingsSync = useWithingsSyncStatus()
  const ouraConnect = useOuraConnect()
  const withingsConnect = useWithingsConnect()
  const askGlp1 = useGlp1SetupQuestionShown()
  const answerGlp1 = useAnswerGlp1Setup()
  if (loading || onboarding.isLoading || askGlp1 === undefined) return null

  // A device whose sign-in just finished shows its first import here, line
  // by line, instead of a Connect button or a premature tick.
  const importing = (dev: 'oura' | 'withings', st: { running?: boolean; first_sync?: boolean; state?: string | null } | undefined) =>
    !!(st?.running || st?.state === 'running')
    && (!!st?.first_sync || connectLanding(dev)?.outcome === 'connected')

  const o = onboarding.data
  const answered = trackAnswered(o)
  const answers = answersOf(o)
  const all = { ...statuses, track: answered }
  const specs = buildSteps(answers, all, {
    native: IS_NATIVE,
    asking: !answered,
    completed: !!(o?.completed_at || o?.skipped_at),
  })
  const viaAppleHealth = (answers?.tracks ?? []).filter(t => VIA_APPLE_HEALTH[t]).map(t => VIA_APPLE_HEALTH[t])

  const steps = specs.map((sp): Step => {
    // The genome step opens the row for the file they said they have.
    const link = sp.key === 'genome' && answers && !answers.has_wgs && answers.has_dna_file
      ? { ...STEP_LINKS.genome, to: '/upload?type=array&from=setup_checklist' }
      : STEP_LINKS[sp.key]
    const base: Step = {
      key: sp.key, title: sp.title, body: sp.body, state: all[sp.key] ? 'done' : 'todo', action: link,
      ...(sp.optional ? { optional: true } : {}),
    }
    switch (sp.key) {
      case 'track':
        return {
          ...base,
          panel: <TrackQuestion initial={answers} prefilled={!!o?.prefilled && !o?.answered_at} onDone={onTrackDone} />,
        }
      case 'oura':
      case 'withings': {
        const dev = sp.key
        const sync = dev === 'oura' ? ouraSync.data : withingsSync.data
        const busy = importing(dev, sync)
        const connect = dev === 'oura' ? ouraConnect : withingsConnect
        const go = () => {
          trackStepClicked(base)
          connect.mutate({ entry: 'setup_checklist', returnTo: '/' })
        }
        return {
          ...base,
          state: busy ? 'in_progress' : base.state,
          status: busy ? (sync?.progress || (dev === 'oura' ? 'Connecting to Oura…' : 'Connecting to Withings…')) : undefined,
          note: (connect.error as Error | null)?.message,
          action: { ...link, onClick: go },
          panel: base.state === 'done'
            ? <p className="text-sm text-neutral-700 dark:text-neutral-300">Connected.</p>
            : <button type="button" onClick={go} className={ACTION_PILL_CLS}>Connect {dev === 'oura' ? 'Oura' : 'Withings'}</button>,
        }
      }
      // Apple Health connects from the iPhone app only.
      case 'apple_health':
        return {
          ...base,
          action: IS_NATIVE ? base.action : undefined,
          panel: base.state === 'done' ? (
            <p className="text-sm text-neutral-700 dark:text-neutral-300">Connected.</p>
          ) : (
            <div className="space-y-2">
              {IS_NATIVE ? (
                <Link
                  to="/settings#devices"
                  onClick={() => trackStepClicked(base)}
                  className={ACTION_PILL_CLS}
                >
                  Connect Apple Health
                </Link>
              ) : (
                <p className="text-xs text-neutral-500">Open Autome on your iPhone to connect Apple Health.</p>
              )}
              {viaAppleHealth.length > 0 && (
                <p className="text-xs text-neutral-500">
                  {viaAppleHealth.join(', ')} {viaAppleHealth.length > 1 ? 'come' : 'comes'} in through Apple Health on your iPhone.
                </p>
              )}
            </div>
          ),
        }
      case 'blood_test':
        return { ...base, panel: <BloodTestFirst /> }
      case 'ai':
        // MCP connector completes the step; in-app Claude is clearly optional.
        return {
          ...base,
          ...aiSetupStep(!!statuses.claude_signed_in, !!statuses.mcp_granted, !!statuses.ai_answered),
          doneNote: aiClients.length > 0 ? `Connected to ${clientNames(aiClients)}` : undefined,
          panel: <ConnectAI ai={answers?.ai ?? null} />,
        }
      case 'genome':
        // Inline format switcher so someone can upload 30x WGS (.vcf.gz/.genome)
        // or a 23andMe/Ancestry raw file without backing up to step 1.
        return {
          ...base,
          panel: (
            <GenomeStep
              defaultKind={answers && !answers.has_wgs && answers.has_dna_file ? 'array' : 'genome'}
              alreadyDone={base.state === 'done'}
            />
          ),
        }
      default:
        return base
    }
  })
  // Off unless they say yes; asked only until they answer either way. Optional
  // so it never blocks completing the core genome + labs + AI setup.
  if (askGlp1) {
    const busy = answerGlp1.isPending
    steps.push({
      key: OPTIONAL_TRACKING_KEY,
      title: 'Track a GLP-1 medicine?',
      body: 'Log doses, injection sites if you inject, and side effects. Change it any time in Settings.',
      state: 'todo',
      optional: true,
      private: true,
      busy,
      note: answerGlp1.isError ? "Couldn't save. Try again." : undefined,
      action: { label: 'Yes', to: '/settings#dashboard', onClick: () => { if (!busy) answerGlp1.mutate(true) } },
      dismiss: { label: 'No', onClick: () => { if (!busy) answerGlp1.mutate(false) } },
    })
  }
  return steps
}

function GenomeStep({ defaultKind, alreadyDone }: { defaultKind: 'genome' | 'array'; alreadyDone: boolean }) {
  const [kind, setKind] = useState<'genome' | 'array'>(defaultKind)
  return (
    <div className="space-y-3">
      {alreadyDone && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-neutral-200 dark:border-neutral-800 px-3 py-2">
          <span className="text-xs text-neutral-700 dark:text-neutral-300">Genome on file. Upload another file below if needed.</span>
          <Link to="/dna" className={STEP_BTN_CLS}>Open DNA</Link>
        </div>
      )}
      <div className="flex flex-wrap gap-2" role="group" aria-label="Genome file type">
        <button type="button" aria-pressed={kind === 'genome'} onClick={() => setKind('genome')} className={togglePillCls(kind === 'genome')}>
          30x WGS (.vcf.gz / .genome)
        </button>
        <button type="button" aria-pressed={kind === 'array'} onClick={() => setKind('array')} className={togglePillCls(kind === 'array')}>
          23andMe / Ancestry (.txt / .zip)
        </button>
      </div>
      <GenomeImport key={kind} kind={kind} details={false} />
    </div>
  )
}

/** Analytics for a step click, never for a private one. */
function trackStepClicked(s: Step) {
  if (s.private) return
  track('setup_step_clicked', { step: s.key })
}

/** The counts setup events carry, without private steps, so a total can't
 *  say whether one was there. */
function publicCounts(steps: Step[]): { done: number; total: number } {
  const pub = steps.filter(s => !s.private)
  return { done: pub.filter(s => s.state === 'done').length, total: pub.length }
}

// The last state this browser saw, so the card draws at once on the next
// visit instead of waiting for seven requests; the live answer replaces it as
// soon as it lands. Per-browser convenience only — never the source of truth.
const CACHE_KEY = 'hh.setup-steps'

function readCachedSteps(): Step[] | null {
  try {
    return parseSetupSteps<Step>(localStorage.getItem(CACHE_KEY))
  } catch {
    return null
  }
}

export function NextSetupStepCard() {
  const setupSteps = useSetupSteps()
  const next = setupSteps?.find(st => st.state === 'todo' && st.action)
  if (!next) return null
  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-6">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div>
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Next: {next.title}</h2>
          <p className="prose-body text-[15px] text-neutral-600 dark:text-neutral-300 mt-1">{next.body}</p>
        </div>
        {next.action!.onClick ? (
          <button type="button" onClick={next.action!.onClick} className={ACTION_PILL_CLS}>{next.action!.label}</button>
        ) : (
          <Link to={next.action!.to} className={ACTION_PILL_CLS}>{next.action!.label}</Link>
        )}
      </div>
    </div>
  )
}

export function SetupChecklist({
  onSettled,
  visible = true,
}: {
  onSettled?: () => void
  visible?: boolean
} = {}) {
  const [hidden, setHidden, hiddenLoaded] = useSetupHidden()
  const onboarding = useOnboarding()
  const askGlp1 = useGlp1SetupQuestionShown()
  const [params] = useSearchParams()
  const want = params.get('setup')

  const skipForCompleted = Boolean(
    (onboarding.data?.completed_at || onboarding.data?.skipped_at) && askGlp1 === false && !want,
  )
  const outerSettled = (hiddenLoaded && hidden) || skipForCompleted
  useLayoutEffect(() => {
    if (outerSettled) onSettled?.()
  }, [outerSettled, onSettled])

  // Gate the 10+ setup status queries so users who hid setup or already
  // completed onboarding (and don't have a ?setup= deep link or pending GLP-1
  // setup question) don't fire a fan-out storm on every Dashboard load.
  if (hidden || !hiddenLoaded) return null
  if (skipForCompleted) return null
  return (
    <SetupChecklistInner
      hidden={hidden}
      setHidden={setHidden}
      hiddenLoaded={hiddenLoaded}
      onSettled={onSettled}
      visible={visible}
    />
  )
}

function SetupChecklistInner({
  hidden,
  setHidden,
  hiddenLoaded,
  onSettled,
  visible,
}: {
  hidden: boolean
  setHidden: (v: boolean) => void
  hiddenLoaded: boolean
  onSettled?: () => void
  visible: boolean
}) {
  const [picked, setPicked] = useState<string | null>(null)
  const [finished, setFinished] = useState(false)
  const live = useSetupSteps(() => {
    // Advance past intake automatically once answers are saved.
    setPicked(null)
  })
  const [cached] = useState(readCachedSteps)
  // Cached without private steps, notes, live status lines or handlers
  // (lib/setupCache).
  const liveJson = live ? serializeSetupSteps(live) : null
  useEffect(() => {
    if (!liveJson) return
    try { localStorage.setItem(CACHE_KEY, liveJson) } catch { /* not kept */ }
  }, [liveJson])
  const steps = live ?? cached
  const onboarding = useOnboarding()
  const markStep = useMarkStep()
  const finish = useFinishOnboarding()
  const [params, setParams] = useSearchParams()
  const wizardRef = useRef<HTMLElement | null>(null)
  const pillRefs = useRef<Record<string, HTMLButtonElement | null>>({})

  // Required steps decide "done"; optional steps never block it.
  const liveRequired = live ? live.filter(s => !s.optional) : []
  const liveDone = liveRequired.filter(s => s.state === 'done').length
  const allDone = !!live && liveDone === liveRequired.length
  // A visit that began with something left shows a done line when it ends;
  // the next load shows nothing.
  const startedIncomplete = useRef(false)
  if (live && !allDone) startedIncomplete.current = true

  // setup_completed, once ever per browser: the first time every step is done.
  useEffect(() => {
    if (!live || !allDone || !startedIncomplete.current) return
    try {
      if (localStorage.getItem('hh.setup-completed') === '1') return
      localStorage.setItem('hh.setup-completed', '1')
    } catch { return }
    const c = publicCounts(live)
    track('setup_completed', { steps_done: c.done, total: c.total })
  }, [live, allDone])

  // First run finishes with the module: the server's onboarding_completed
  // event, once, when the last required step is done.
  const o = onboarding.data
  const finishing = useRef(false)
  useEffect(() => {
    if (!allDone || !o || o.completed_at || o.skipped_at || finishing.current) return
    finishing.current = true
    finish.mutate('complete')
  }, [allDone, o, finish])

  // Each step the first time it's done: onboarding_step_completed, once per
  // step (the server ignores repeats).
  const recorded = useMemo(() => new Set(o?.steps_done ?? []), [o?.steps_done])
  useEffect(() => {
    if (!live) return
    for (const st of live) {
      if (st.state === 'done' && st.key !== 'track' && !st.private && !recorded.has(st.key)) { recorded.add(st.key); markStep.mutate(st.key) }
    }
  }, [live, recorded, markStep])

  // Synchronously resolve active step and pin any PINNED step the exact render
  // it transitions from non-done -> done, so lab/genome/AI result panels never
  // unmount or lose local state for even a single frame.
  const prevLiveRef = useRef<{ activeKey: string | null; states: Record<string, StepState> }>({
    activeKey: null,
    states: {},
  })
  const wiz = resolveWizardState({
    steps: steps ?? [],
    picked,
    finished,
    prevActiveKey: prevLiveRef.current.activeKey,
    prevStates: prevLiveRef.current.states,
    pinnedKeys: PINNED,
  })
  const { activeKey, activeIdx, holding, newlyPinned } = wiz

  useEffect(() => {
    if (newlyPinned && picked !== newlyPinned) setPicked(newlyPinned)
  }, [newlyPinned, picked])

  useEffect(() => {
    if (!live) return
    const nextStates: Record<string, StepState> = {}
    for (const st of live) nextStates[st.key] = st.state
    prevLiveRef.current = { activeKey, states: nextStates }
  }, [live, activeKey])

  // Keep the active step pill visible in the horizontal strip on narrow screens.
  useEffect(() => {
    if (!activeKey) return
    pillRefs.current[activeKey]?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [activeKey])

  const openStep = (key: string) => {
    setFinished(false)
    setPicked(key)
    setTimeout(() => wizardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 50)
  }

  // /?setup=<key>: where Next on Add data lands.
  const want = params.get('setup')
  useEffect(() => {
    if (!want || !live) return
    openStep(want)
    const next = new URLSearchParams(params)
    next.delete('setup')
    setParams(next, { replace: true })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [want, !!live])

  const innerSettled = (hiddenLoaded && hidden) || steps !== null
  useLayoutEffect(() => {
    if (innerSettled) onSettled?.()
  }, [innerSettled, onSettled])

  if (!visible || !steps || steps.length === 0 || hidden || !hiddenLoaded) return null
  const required = steps.filter(st => !st.optional)
  const done = required.filter(st => st.state === 'done').length
  if (done === required.length && !holding) {
    return live && startedIncomplete.current ? (
      <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-6">
        <p className="text-sm text-neutral-900 dark:text-white">You&apos;re set up.</p>
      </section>
    ) : null
  }

  const s = steps[activeIdx]
  const prevStep = activeIdx > 0 ? steps[activeIdx - 1] : null
  const nextStepObj = activeIdx < steps.length - 1 ? steps[activeIdx + 1] : null
  const progressPct = required.length > 0 ? Math.round((done / required.length) * 100) : 0
  const cleanTitle = (t: string) => t.replace(/ \(optional\)$/, '')
  const shortLabel = (st: Step) => STEP_SHORT_LABELS[st.key] ?? cleanTitle(st.title)
  // Result cards inside blood_test and genome render their own primary NextStepButton,
  // and once all required steps are complete Finish setup is the primary CTA.
  const footerNextIsSecondary = done === required.length || s.key === 'blood_test' || s.key === 'genome'

  return (
    <SetupFlowContext.Provider value={{ openStep }}>
      <section
        ref={wizardRef}
        className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-6"
      >
        {/* Top bar: title, core progress, Hide setup */}
        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
            <span className="shrink-0 text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Get set up</span>
            <span className="text-[11px] text-neutral-500 tabular-nums">
              {done} of {required.length} core done
            </span>
          </div>
          <button
            type="button"
            onClick={() => { track('setup_hidden', publicCounts(steps)); setHidden(true) }}
            className="min-h-[32px] py-1.5 text-[10px] uppercase tracking-[0.12em] text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
          >
            Hide setup
          </button>
        </div>

        {/* Hairline completion bar */}
        <div className="mt-2.5 h-1 w-full rounded-full bg-neutral-100 dark:bg-neutral-900 overflow-hidden" aria-hidden="true">
          <div
            className="h-full bg-neutral-900 dark:bg-white transition-all duration-300"
            style={{ width: `${progressPct}%` }}
          />
        </div>

        {/* Numbered step strip */}
        <nav aria-label="Setup steps" className="mt-4">
          <ol className="flex items-center gap-1.5 overflow-x-auto pb-1">
            {steps.map((st, i) => {
              const isCurrent = st.key === s.key
              const label = shortLabel(st)
              const optBorder = st.optional && st.state === 'todo' ? 'border-dashed ' : ''
              return (
                <li key={st.key} className="shrink-0">
                  <button
                    ref={el => { pillRefs.current[st.key] = el }}
                    type="button"
                    aria-current={isCurrent ? 'step' : undefined}
                    onClick={() => { setFinished(false); setPicked(st.key) }}
                    className={
                      'inline-flex items-center gap-2 min-h-[32px] px-2.5 py-1 rounded-full text-[11px] whitespace-nowrap transition-colors ' +
                      (isCurrent
                        ? 'bg-neutral-900 dark:bg-white text-white dark:text-black font-medium'
                        : st.state === 'done'
                          ? 'border border-neutral-200 dark:border-neutral-800 text-neutral-500 dark:text-neutral-400 hover:border-neutral-900 dark:hover:border-white hover:text-neutral-900 dark:hover:text-white'
                          : `${optBorder}border border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white`)
                    }
                  >
                    <StepBadge state={st.state} index={i + 1} active={isCurrent} />
                    <span>{label}</span>
                  </button>
                </li>
              )
            })}
          </ol>
        </nav>

        {/* Focused active step stage */}
        <div id={`setup-step-${s.key}`} className="mt-5 pt-5 border-t border-neutral-100 dark:border-neutral-900">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-[10px] font-medium uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 tabular-nums">
              Step {activeIdx + 1} of {steps.length}
              {s.optional ? ' · Optional' : ''}
            </p>
            {s.state === 'done' && (
              <span className="inline-flex items-center gap-1 text-[10px] font-medium uppercase tracking-[0.12em] text-neutral-600 dark:text-neutral-300">
                ✓ {s.doneNote || 'Completed'}
              </span>
            )}
          </div>

          <h2 className="mt-1.5 text-base sm:text-lg font-semibold text-neutral-900 dark:text-white">
            {cleanTitle(s.title)}
          </h2>
          <p className="prose-body mt-1 text-[15px] text-neutral-600 dark:text-neutral-300">
            {s.body}
          </p>

          {s.state === 'in_progress' && s.status && (
            <p aria-live="polite" className="mt-2 inline-flex items-center gap-2 text-xs text-neutral-500">
              <RunningDot />
              {s.status}
            </p>
          )}
          {s.note && (
            <p className="mt-2 text-xs text-neutral-500">{s.note}</p>
          )}

          {/* Step interactive body */}
          <div className="mt-4">
            {s.panel && s.state !== 'in_progress' ? (
              s.panel
            ) : !s.panel && s.state === 'todo' && s.key !== 'track' && (s.action || s.dismiss?.onClick) ? (
              <div className="flex flex-wrap items-center gap-3">
                {s.dismiss?.onClick && (
                  <button
                    type="button"
                    onClick={s.dismiss.onClick}
                    disabled={s.busy} aria-busy={s.busy || undefined}
                    className={`${STEP_DISMISS_CLS}${s.busy ? BUSY_CLS : ''}`}
                  >
                    {s.dismiss.label}
                  </button>
                )}
                {s.action && (s.action.onClick ? (
                  <button
                    type="button"
                    onClick={() => { trackStepClicked(s); s.action!.onClick!() }}
                    disabled={s.busy} aria-busy={s.busy || undefined}
                    className={`${STEP_BTN_CLS}${s.busy ? BUSY_CLS : ''}`}
                  >
                    {s.action.label}
                  </button>
                ) : (
                  <Link
                    to={s.action.to}
                    onClick={() => trackStepClicked(s)}
                    className={STEP_BTN_CLS}
                  >
                    {s.action.label}
                  </Link>
                ))}
              </div>
            ) : s.state === 'done' && !s.panel && s.action?.to ? (
              <Link to={s.action.to} className={STEP_BTN_CLS}>
                Open {shortLabel(s)}
              </Link>
            ) : null}
          </div>
        </div>

        {/* Wizard footer navigation */}
        <div className="mt-6 pt-4 border-t border-neutral-100 dark:border-neutral-900 flex flex-wrap items-center justify-between gap-3">
          <div>
            {prevStep && (
              <button
                type="button"
                onClick={() => { setFinished(false); setPicked(prevStep.key) }}
                className="min-h-[32px] px-2 text-[11px] uppercase tracking-[0.12em] text-neutral-500 hover:text-neutral-900 dark:hover:text-white transition-colors"
              >
                ← Back
              </button>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-3">
            {nextStepObj && s.key !== 'track' && s.state !== 'done' && (
              <button
                type="button"
                onClick={() => { setFinished(false); setPicked(nextStepObj.key) }}
                className="min-h-[32px] px-2 text-[11px] uppercase tracking-[0.12em] text-neutral-500 hover:text-neutral-900 dark:hover:text-white transition-colors"
              >
                Skip for now →
              </button>
            )}

            {nextStepObj && s.key !== 'track' && s.state === 'done' && (
              <button
                type="button"
                onClick={() => { setFinished(false); setPicked(nextStepObj.key) }}
                className={footerNextIsSecondary ? STEP_BTN_CLS : ACTION_PILL_CLS}
              >
                Next: {shortLabel(nextStepObj)}
              </button>
            )}

            {done === required.length && (
              <button
                type="button"
                onClick={() => { setFinished(true); setPicked(null) }}
                className={ACTION_PILL_CLS}
              >
                Finish setup
              </button>
            )}
          </div>
        </div>
      </section>
    </SetupFlowContext.Provider>
  )
}

const STEP_BTN_CLS =
  'shrink-0 px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium border border-neutral-900 dark:border-white text-neutral-900 dark:text-white hover:bg-neutral-900 hover:text-white dark:hover:bg-white dark:hover:text-black transition-colors'

const STEP_DISMISS_CLS =
  'px-1 py-1.5 text-[10px] uppercase tracking-[0.12em] text-neutral-500 hover:text-neutral-900 dark:hover:text-white'

const BUSY_CLS = ' opacity-50 pointer-events-none'

function StepBadge({ state, index, active }: { state: StepState; index: number; active: boolean }) {
  if (state === 'done') {
    return (
      <>
        <span
          className={`w-4 h-4 rounded-full text-[9px] flex items-center justify-center leading-none ${
            active
              ? 'bg-white text-black dark:bg-black dark:text-white'
              : 'bg-neutral-900 dark:bg-white text-white dark:text-black'
          }`}
          aria-hidden="true"
        >
          ✓
        </span>
        <span className="sr-only">Done: </span>
      </>
    )
  }
  if (state === 'in_progress') {
    return (
      <>
        <span
          className={`w-4 h-4 rounded-full border-2 ${
            active ? 'border-white dark:border-black' : 'border-neutral-900 dark:border-white'
          } border-r-transparent dark:border-r-transparent`}
          aria-hidden="true"
        />
        <span className="sr-only">In progress: </span>
      </>
    )
  }
  return (
    <span
      className={`w-4 h-4 rounded-full text-[9px] tabular-nums flex items-center justify-center leading-none ${
        active
          ? 'bg-white/20 dark:bg-black/20'
          : 'border border-neutral-300 dark:border-neutral-700 text-neutral-500 dark:text-neutral-400'
      }`}
      aria-hidden="true"
    >
      {index}
    </span>
  )
}
