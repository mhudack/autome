import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'

const API_BASE = '/api/bookmarks'

export interface Bookmark {
  id: number
  url: string
  title: string | null
  description: string | null
  tags: string[]
  created_at: string
  updated_at: string | null
}

export interface BookmarkInput {
  url: string
  title?: string | null
  description?: string | null
  tags?: string[]
}

export interface TagSummary {
  tag: string
  count: number
}

async function fetchJson<T>(url: string): Promise<T> {
  const res = await fetch(url, { credentials: 'include' })
  if (!res.ok) throw new Error(`API error: ${res.status}`)
  return res.json()
}

async function sendJson<T>(url: string, method: 'POST' | 'PATCH' | 'DELETE', body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
    credentials: 'include',
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Request failed' }))
    throw new Error(err.detail || `API error: ${res.status}`)
  }
  if (res.status === 204) return undefined as T
  return res.json()
}

export function useBookmarks(params: { tag?: string; q?: string } = {}) {
  const search = new URLSearchParams()
  if (params.tag) search.set('tag', params.tag)
  if (params.q) search.set('q', params.q)
  const suffix = search.toString() ? `?${search}` : ''
  return useQuery<Bookmark[]>({
    queryKey: ['bookmarks', params.tag ?? '', params.q ?? ''],
    queryFn: () => fetchJson<Bookmark[]>(`${API_BASE}${suffix}`),
  })
}

export function useBookmarkTags() {
  return useQuery<TagSummary[]>({
    queryKey: ['bookmark-tags'],
    queryFn: () => fetchJson<TagSummary[]>(`${API_BASE}/tags`),
  })
}

export function useCreateBookmark() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (body: BookmarkInput) => sendJson<Bookmark>(API_BASE, 'POST', body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['bookmarks'] })
      qc.invalidateQueries({ queryKey: ['bookmark-tags'] })
    },
  })
}

export function usePatchBookmark() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, ...body }: { id: number } & Partial<BookmarkInput>) =>
      sendJson<Bookmark>(`${API_BASE}/${id}`, 'PATCH', body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['bookmarks'] })
      qc.invalidateQueries({ queryKey: ['bookmark-tags'] })
    },
  })
}

export function useDeleteBookmark() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => sendJson<void>(`${API_BASE}/${id}`, 'DELETE'),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['bookmarks'] })
      qc.invalidateQueries({ queryKey: ['bookmark-tags'] })
    },
  })
}
