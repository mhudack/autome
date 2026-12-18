/**
 * Support requests (HUD-68): every call the support screens make.
 *
 * The routes are the backend's, as written in docs/plans/hud-68-support-api.md.
 * Person routes answer only for the session's own requests; operator routes
 * answer 404 to anyone who isn't one, and `useIsSupportOperator` reads that
 * 404 as "hide the inbox".
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiRequestError } from '../lib/api'
import {
  toMetadata,
  type GrantedRead,
  type OperatorThread,
  type PersonReference,
  type SupportContext,
  type SupportDraft,
  type SupportEntry,
  type SupportKind,
  type SupportRequestRow,
  type SupportStatus,
  type SupportThread,
} from '../lib/support'

const BASE = '/api/support'
const OP = '/api/operator/support'

export interface NewRequest {
  kind: SupportKind
  message: string
  entry: Exclude<SupportEntry, 'mcp'>
  context: SupportContext
  reference?: { table: string; id: number } | null
  screenshot?: File | null
}

/** PATCH isn't in the shared client; the inbox's status and kind need it. */
async function patch<T>(url: string, body: unknown): Promise<T> {
  const res = await fetch(url, {
    method: 'PATCH',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) {
    const b = await res.json().catch(() => null)
    throw new ApiRequestError(res.status, typeof b?.code === 'string' ? b.code : null,
      typeof b?.detail === 'string' ? b.detail : null)
  }
  return res.json() as Promise<T>
}

/** Where a screenshot is fetched from: the person's route or the inbox's.
 *  Both check the owner (or an operator) before serving it. */
export function attachmentUrl(viewer: 'person' | 'operator', requestId: number, attachmentId: number): string {
  return viewer === 'operator'
    ? `${OP}/${requestId}/attachments/${attachmentId}`
    : `${BASE}/requests/${requestId}/attachments/${attachmentId}`
}

// ─── The person's side ─────────────────────────────────────────────────

export function useSupportRequests() {
  return useQuery({
    queryKey: ['support', 'requests'],
    queryFn: () => api.get<{ requests: SupportRequestRow[] }>(`${BASE}/requests`),
  })
}

/** Operator replies not yet opened, across every request. */
export function useSupportUnread(enabled = true) {
  return useQuery({
    queryKey: ['support', 'unread'],
    queryFn: () => api.get<{ count: number }>(`${BASE}/unread`),
    staleTime: 60_000,
    enabled,
  })
}

/** The server's labels for a record before anything is sent, and the
 *  check that it can be referenced at all (404 if not). */
export function useReferencePreview(ref: { table: string; id: number } | null | undefined) {
  return useQuery({
    queryKey: ['support', 'reference', ref?.table, ref?.id],
    queryFn: () => api.post<PersonReference>(`${BASE}/reference`, { table: ref!.table, id: ref!.id }),
    enabled: !!ref,
    retry: false,
    staleTime: 5 * 60_000,
  })
}

export function useSupportRequest(id: number | null) {
  return useQuery({
    queryKey: ['support', 'request', id],
    queryFn: () => api.get<SupportThread>(`${BASE}/requests/${id}`),
    enabled: id != null,
    retry: (n, e) => !(e instanceof ApiRequestError && e.status === 404) && n < 2,
  })
}

/** Create the request, then attach the screenshot if there is one. A
 *  screenshot the server refuses leaves the request sent without it, and
 *  the result says so. */
export function useCreateSupportRequest() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (r: NewRequest): Promise<{ id: number; screenshotError: unknown }> => {
      const created = await api.post<{ id: number }>(`${BASE}/requests`, {
        kind: r.kind,
        message: r.message,
        entry: r.entry,
        metadata: toMetadata(r.context),
        record: r.reference ? { table: r.reference.table, id: r.reference.id } : null,
      })
      let screenshotError: unknown = null
      if (r.screenshot) {
        const form = new FormData()
        form.set('file', r.screenshot)
        try { await api.post(`${BASE}/requests/${created.id}/attachments`, form) } catch (e) { screenshotError = e }
      }
      return { id: created.id, screenshotError }
    },
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ['support', 'requests'] }) },
  })
}

export function useReplyToRequest(id: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (message: string) => api.post(`${BASE}/requests/${id}/messages`, { message }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ['support'] }) },
  })
}

export function useGrantAccess(id: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (scope: 'record' | 'import') => api.post(`${BASE}/requests/${id}/grant`, { scope }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ['support', 'request', id] }) },
  })
}

/** The person closes their own request (marks it resolved). Ends any live
 *  grant on the server, like an operator's resolve. */
export function useCloseRequest(id: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => api.post(`${BASE}/requests/${id}/close`, {}),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ['support'] }) },
  })
}

export function useRevokeAccess(id: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => api.delete(`${BASE}/requests/${id}/grant`),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ['support', 'request', id] }) },
  })
}

// ─── Drafts from the person's AI ───────────────────────────────────────

export function useSupportDraft(id: string | null) {
  return useQuery({
    queryKey: ['support', 'draft', id],
    queryFn: () => api.get<SupportDraft>(`${BASE}/drafts/${encodeURIComponent(id ?? '')}`),
    enabled: !!id,
    retry: false,
  })
}

/** Sending a draft is the person's own click, from their signed-in page:
 *  a cookie session, our Origin, and the confirm header (S12). A bearer
 *  token — the iOS app's — is refused by design. */
export function useSendDraft(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (v: { contentHash: string; context: SupportContext }) =>
      api.post<{ id: number }>(`${BASE}/drafts/${encodeURIComponent(id)}/send`,
        { content_hash: v.contentHash, metadata: toMetadata(v.context) },
        { headers: { 'X-HH-Confirm': 'send' } }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ['support'] }) },
  })
}

export function useDiscardDraft(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => api.delete(`${BASE}/drafts/${encodeURIComponent(id)}`),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ['support', 'draft', id] }) },
  })
}

// ─── Operators ─────────────────────────────────────────────────────────

/** True only once the inbox has answered. A 404 (or anything else) means
 *  the person isn't an operator, and nothing about the inbox is drawn. */
export function useIsSupportOperator() {
  const q = useQuery({
    queryKey: ['support', 'operator', 'probe'],
    queryFn: () => api.get<{ requests: SupportRequestRow[] }>(`${OP}?status=open`),
    retry: false,
    staleTime: 10 * 60_000,
  })
  return q.isSuccess
}

export function useOperatorInbox(status: SupportStatus | 'all') {
  return useQuery({
    queryKey: ['support', 'operator', 'inbox', status],
    queryFn: () => api.get<{ requests: (SupportRequestRow & { user_id: number })[] }>(
      status === 'all' ? OP : `${OP}?status=${status}`),
    retry: false,
  })
}

export function useOperatorRequest(id: number | null) {
  return useQuery({
    queryKey: ['support', 'operator', 'request', id],
    queryFn: () => api.get<OperatorThread>(`${OP}/${id}`),
    enabled: id != null,
    retry: false,
  })
}

export function useOperatorUpdate(id: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (p: { status?: SupportStatus; kind?: SupportKind }) => patch(`${OP}/${id}`, p),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ['support', 'operator'] }) },
  })
}

export function useOperatorReply(id: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (v: { message: string; status?: SupportStatus }) =>
      api.post(`${OP}/${id}/messages`, { message: v.message, ...(v.status ? { status: v.status } : {}) }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ['support', 'operator'] }) },
  })
}

/** Reads the granted record. Every call writes an access-log row the person
 *  sees, so it runs only when the operator asks for it — never on load. */
export function useGrantedRecord(id: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => api.get<GrantedRead>(`${OP}/${id}/granted`),
    onSettled: () => { void qc.invalidateQueries({ queryKey: ['support', 'operator', 'request', id] }) },
  })
}

// ─── Replies by email in full (HUD-118) ───────────────────────────────

export interface SupportEmailPreference {
  enabled: boolean
  consented_at: string | null
  /** The wording's version; sent back when turning it on. */
  version: string
  /** Shown verbatim next to the switch. The server holds the only copy. */
  wording: string
}

const EMAIL_PREF = `${BASE}/email-preference`

export function useSupportEmailPreference() {
  return useQuery({
    queryKey: ['support', 'email-preference'],
    queryFn: () => api.get<SupportEmailPreference>(EMAIL_PREF),
    staleTime: 60_000,
  })
}

/** Turning it on is consent: it sends the wording version the person was
 *  shown, and the server takes it only from their own app session. */
export function useSetSupportEmailPreference() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ enabled, version }: { enabled: boolean; version: string }) =>
      // The confirm header is the CSRF check the server takes from the web
      // cookie when turning it on (the same one sending a draft uses).
      api.put<SupportEmailPreference>(EMAIL_PREF, enabled ? { enabled, version } : { enabled },
        { headers: { 'X-HH-Confirm': 'send' } }),
    onSuccess: data => qc.setQueryData(['support', 'email-preference'], data),
  })
}
