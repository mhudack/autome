import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'

/** A person's own invitations (HUD-18): three, issued once they've
 *  activated (a two-source AI answer), single-use, 30 days each. */
export type InviteState = 'unused' | 'joined' | 'expired' | 'revoked'

export interface Invite {
  code: string
  created_at: string
  expires_at: string | null
  state: InviteState
  redeemed_at?: string | null
  /** The invitee's first name if known; never their email. */
  joined_name?: string | null
  share_url?: string | null
}

export interface InvitesResponse {
  /** Codes arrive with activation; until then there are none. */
  eligible: boolean
  remaining: number
  codes: Invite[]
}

export function useInvites() {
  return useQuery({
    queryKey: ['invites'],
    queryFn: () => api.get<InvitesResponse>('/api/invites'),
    staleTime: 60_000,
  })
}

export function useRevokeInvite() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (code: string) => api.post(`/api/invites/${encodeURIComponent(code)}/revoke`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['invites'] }),
  })
}

/** Where an invite link points. Always the public site: on iOS the page's
 *  own origin is capacitor://localhost, which means nothing to whoever
 *  receives the link. */
export function inviteLink(code: string): string {
  const origin = typeof window !== 'undefined' ? window.location.origin : 'https://example.com'
  return `${origin}/?invite=${encodeURIComponent(code)}`
}
