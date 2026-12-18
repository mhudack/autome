import type { ReactNode } from 'react'
import { createElement } from 'react'
import { Navigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'
import { IS_NATIVE } from '../lib/config'

/** Feature flags for the signed-in person, decided by the server (which also
 *  refuses the API behind them) from PostHog — see routers/features.py. */
export interface Features {
  mike_only: boolean
  order_genome: boolean
}

export function useFeatures() {
  return useQuery({
    queryKey: ['me-features'],
    queryFn: async () => {
      const features = await api.get<Features>('/api/me/features')
      if (IS_NATIVE) {
        void import('../lib/locationCapture').then(({ enforceLocationFlag }) =>
          enforceLocationFlag(!!features.mike_only),
        )
      }
      return features
    },
    staleTime: 5 * 60_000,
  })
}

/** Renders its page only when the flag is on; otherwise back to the
 *  dashboard. Nothing while the answer is loading. */
export function FeatureGate({ flag, children }: { flag: keyof Features; children: ReactNode }) {
  const { data, isLoading } = useFeatures()
  if (isLoading) return null
  if (!data?.[flag]) return createElement(Navigate, { to: '/', replace: true })
  return children
}
