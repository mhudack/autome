import { useEffect, useState } from 'react'
import { useOuraAuthStatus } from './useOura'
import { useWithingsAuthStatus } from './useWithings'
import { useBloodTestSummary } from './useBloodTests'
import { useCalorieBalance, useFoodGoals } from './useFood'
import { useMoodSummary } from './useMood'
import { useGenomeConnect } from './useGenomeConnect'
import { useWikiDiaryStatus } from './useWiki'
import { useClaudeStatus } from './useClaude'
import { connectedClients, useAiStatus, type StepStatuses } from '../lib/onboarding'
import { IS_NATIVE } from '../lib/config'
import { isAppleHealthConnected } from '../lib/healthVitals'

/**
 * What's already done, for the first-run steps and the dashboard's setup
 * card — read from data the app already loads. `loading` stays true until
 * every answer is in, so nothing flashes "not done" at someone who has done it.
 */
export function useStepStatuses(opts: { pollAi?: boolean } = {}): { statuses: StepStatuses; loading: boolean; aiClients: string[] } {
  const oura = useOuraAuthStatus()
  const withings = useWithingsAuthStatus()
  const labs = useBloodTestSummary()
  const balance = useCalorieBalance(30)
  const goals = useFoodGoals()
  const mood = useMoodSummary()
  const genome = useGenomeConnect()
  const diary = useWikiDiaryStatus()
  const ai = useAiStatus(!!opts.pollAi)
  const claude = useClaudeStatus()

  // Apple Health is "connected" when this iPhone reads from it.
  const [appleHealth, setAppleHealth] = useState<boolean | undefined>(IS_NATIVE ? undefined : false)
  useEffect(() => {
    if (!IS_NATIVE) return
    void isAppleHealthConnected().then(setAppleHealth).catch(() => setAppleHealth(false))
  }, [])

  const loading = oura.isLoading || withings.isLoading || labs.isLoading || balance.isLoading
    || goals.isLoading || mood.isLoading || genome.isLoading || diary.isLoading || ai.isLoading
    || claude.isLoading
    || appleHealth === undefined

  const aiClients = connectedClients(ai.data)

  return {
    loading,
    aiClients,
    statuses: {
      oura: !!oura.data?.connected,
      withings: !!withings.data?.connected,
      apple_health: !!appleHealth,
      blood_test: (labs.data?.total_reports ?? 0) > 0,
      // Claude or ChatGPT has connected over MCP and read their data (the
      // HUD-24 "AI connected" signal). An account that got its first answer
      // in the app before this (activation) stays done: nobody set up
      // already is sent back to a step.
      ai: aiClients.length > 0 || !!ai.data?.activation?.activated,
      ai_answered: !!ai.data?.activation?.activated,
      claude_signed_in: !!claude.data?.connected,
      mcp_granted: !!ai.data?.mcp_granted,
      food: !!balance.data?.daily?.some(d => d.consumed > 0),
      genome: !!genome.data?.has_genome,
      food_goals: !!goals.data?.is_set,
      mood: !!(mood.data?.latest_phq9 && mood.data?.latest_gad7),
      diary: !!diary.data?.has_entry,
    },
  }
}
