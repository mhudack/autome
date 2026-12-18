/**
 * Pure state-resolution helpers for the dashboard's "Get set up" inline wizard.
 * No imports so frontend/test_setup_flow.py can bundle and unit-test every
 * transition directly under node.
 */

export type WizardStepState = 'done' | 'in_progress' | 'todo'

export interface WizardStepLike {
  key: string
  state: WizardStepState
  optional?: boolean
}

export interface WizardResolutionInput {
  steps: WizardStepLike[]
  picked: string | null
  finished: boolean
  prevActiveKey: string | null
  prevStates: Record<string, WizardStepState>
  pinnedKeys: readonly string[]
}

export interface WizardResolution {
  /** Key of the step that just transitioned from non-done -> done while active
   *  and belongs to `pinnedKeys`, so the caller can persist `setPicked(newlyPinned)`. */
  newlyPinned: string | null
  /** Effective pinned/chosen step key (synchronous, before any effect runs). */
  effectivePicked: string | null
  /** The step key currently rendered in the wizard stage. */
  activeKey: string | null
  /** Index of `activeKey` in `steps` (0 when empty). */
  activeIdx: number
  /** Whether all required steps are complete. */
  allRequiredDone: boolean
  /** Whether the wizard stays open despite all required steps being complete
   *  (e.g. holding on a pinned result, stepping into an optional step, deep link,
   *  or showing an active device sync). */
  holding: boolean
}

/** Default active step when the user hasn't explicitly picked or pinned one:
 *  1. Any step actively syncing (`in_progress`, e.g. returning from Oura/Withings OAuth)
 *  2. First incomplete required step
 *  3. First incomplete optional step
 *  4. First step */
export function defaultStepKey(steps: WizardStepLike[]): string | null {
  return (
    steps.find(st => st.state === 'in_progress')?.key ??
    steps.find(st => !st.optional && st.state !== 'done')?.key ??
    steps.find(st => st.state !== 'done')?.key ??
    steps[0]?.key ??
    null
  )
}

/** Resolve the wizard's active step and holding state synchronously during
 *  render so a PINNED step's panel (lab result, genome result, AI prompts)
 *  never unmounts for even a single frame when its status flips to `done`. */
export function resolveWizardState(input: WizardResolutionInput): WizardResolution {
  const { steps, picked, finished, prevActiveKey, prevStates, pinnedKeys } = input
  if (steps.length === 0) {
    return {
      newlyPinned: null,
      effectivePicked: null,
      activeKey: null,
      activeIdx: 0,
      allRequiredDone: true,
      holding: false,
    }
  }

  let newlyPinned: string | null = null
  if (!finished && prevActiveKey && pinnedKeys.includes(prevActiveKey)) {
    const prev = prevStates[prevActiveKey]
    const cur = steps.find(st => st.key === prevActiveKey)
    if (prev && prev !== 'done' && cur?.state === 'done') {
      newlyPinned = prevActiveKey
    }
  }

  const candidatePicked = newlyPinned ?? picked
  const effectivePicked = candidatePicked && steps.some(st => st.key === candidatePicked)
    ? candidatePicked
    : null

  const activeKey = effectivePicked ?? defaultStepKey(steps)
  const activeIdx = Math.max(0, steps.findIndex(st => st.key === activeKey))

  const required = steps.filter(st => !st.optional)
  const requiredDone = required.filter(st => st.state === 'done').length
  const allRequiredDone = requiredDone === required.length
  const hasInProgress = steps.some(st => st.state === 'in_progress')

  // Stay open after core completion while the user is viewing a pinned result,
  // stepped into an optional step, followed a deep link, or has a live sync.
  const holding = !finished && (!!effectivePicked || hasInProgress)

  return {
    newlyPinned,
    effectivePicked,
    activeKey,
    activeIdx,
    allRequiredDone,
    holding,
  }
}
