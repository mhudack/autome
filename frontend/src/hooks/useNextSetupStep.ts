import { answersOf, buildSteps, nextStep, trackAnswered, useOnboarding, type StepKey, type StepSpec } from '../lib/onboarding'
import { aiSetupStep } from '../lib/setupCache'
import { useSetupHidden } from './useSetupHidden'
import { useStepStatuses } from './useStepStatuses'
import { IS_NATIVE } from '../lib/config'

/**
 * The first setup step still to do, for the Next button after an import
 * (HUD-294). null once setup is complete or hidden, or while it loads: the
 * button then says "Back to dashboard". `prefer` jumps the queue when that
 * step is open: after a blood test, Connect your AI comes next.
 */
export function useNextSetupStep(prefer?: StepKey): { next: StepSpec | null; loading: boolean } {
  const onboarding = useOnboarding()
  const { statuses, loading } = useStepStatuses()
  const [hidden, , hiddenLoaded] = useSetupHidden()
  if (loading || onboarding.isLoading || !hiddenLoaded) return { next: null, loading: true }
  if (hidden) return { next: null, loading: false }
  const answered = trackAnswered(onboarding.data)
  // Connect your AI completes as soon as an MCP connector is granted (in-app Claude is optional).
  const ai = aiSetupStep(!!statuses.claude_signed_in, !!statuses.mcp_granted, !!statuses.ai_answered).state === 'done'
  const all = { ...statuses, track: answered, ai }
  const steps = buildSteps(answersOf(onboarding.data), all, {
    native: IS_NATIVE,
    asking: !answered,
    completed: !!(onboarding.data?.completed_at || onboarding.data?.skipped_at),
  })
  const preferred = prefer ? steps.find(s => s.key === prefer && !all[s.key]) : undefined
  return { next: preferred ?? nextStep(steps, all), loading: false }
}
