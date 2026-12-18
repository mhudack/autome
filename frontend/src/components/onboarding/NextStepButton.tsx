import { useContext } from 'react'
import { Link } from 'react-router-dom'
import { useNextSetupStep } from '../../hooks/useNextSetupStep'
import { SetupFlowContext, setupStepPath } from '../../lib/setupFlow'
import { ACTION_PILL_CLS } from '../common/controls'
import type { StepKey } from '../../lib/onboarding'

/**
 * HUD-294: after an import there is always somewhere to go. The primary
 * button names the next setup step ("Next: Connect your AI"); with setup
 * complete or hidden it reads "Back to dashboard". Inside the dashboard's
 * "Get set up" module it opens that step in place; on Add data it goes to
 * the dashboard with the step open.
 *
 * `prefer`: after a blood test, Connect your AI comes next if it isn't done;
 * `hint` is the line beside the button when that step is the one shown.
 */
export function NextStepButton({ prefer, hint }: { prefer?: StepKey; hint?: string }) {
  const flow = useContext(SetupFlowContext)
  const { next, loading } = useNextSetupStep(prefer)
  // Inside the module, with nothing left to do, the module's own done state
  // says so; a button back to the page you're on would be noise.
  if (flow && !next) return null
  if (loading) return null
  if (!next) return <Link to="/" className={ACTION_PILL_CLS}>Back to dashboard</Link>
  const label = `Next: ${next.title.replace(/ \(optional\)$/, '')}`
  const button = flow
    ? <button type="button" className={ACTION_PILL_CLS} onClick={() => flow.openStep(next.key)}>{label}</button>
    : <Link to={setupStepPath(next.key)} className={ACTION_PILL_CLS}>{label}</Link>
  return (
    <>
      {button}
      {hint && next.key === prefer && <span className="text-xs text-neutral-500">{hint}</span>}
    </>
  )
}
