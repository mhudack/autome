/**
 * Recommendations (HUD-392): books, movies and TV Claude suggested.
 * Pure grouping rules; no imports, so frontend/test_recommendations.py can
 * compile and run this file alone.
 */

export type MediaType = 'book' | 'movie' | 'tv'
export type RecStatus = 'queued' | 'in_progress' | 'done' | 'dropped'
export type RecRating = 'loved' | 'liked' | 'meh' | 'disliked'

export interface Recommendation {
  id: number
  media_type: MediaType
  title: string
  creator: string | null
  year: number | null
  status: RecStatus
  rating: RecRating | null
  why: string | null
  where_to_watch: string | null
  recommended_by: string | null
  notes: string | null
  created_at: string | null
  updated_at: string | null
  completed_at: string | null
}

export const MEDIA_TABS: { type: MediaType; label: string }[] = [
  { type: 'book', label: 'Books' },
  { type: 'movie', label: 'Movies' },
  { type: 'tv', label: 'TV' },
]

export const STATUS_ORDER: RecStatus[] = ['in_progress', 'queued', 'done', 'dropped']

export const STATUS_LABEL: Record<RecStatus, string> = {
  in_progress: 'In progress',
  queued: 'Queued',
  done: 'Done',
  dropped: 'Dropped',
}

export const RATINGS: RecRating[] = ['loved', 'liked', 'meh', 'disliked']

export const RATING_LABEL: Record<RecRating, string> = {
  loved: 'Loved',
  liked: 'Liked',
  meh: 'Meh',
  disliked: 'Disliked',
}

/** A rating is only offered once the item is finished or abandoned. */
export function canRate(status: RecStatus): boolean {
  return status === 'done' || status === 'dropped'
}

/** Dropped is collapsed by default. */
export function collapsedByDefault(status: RecStatus): boolean {
  return status === 'dropped'
}

/** Items of one media type, grouped by status in display order; empty groups
 *  are omitted. Order inside a group is preserved (the API sends newest first). */
export function groupByStatus(
  items: Recommendation[] | null | undefined,
  type: MediaType,
): { status: RecStatus; items: Recommendation[] }[] {
  const mine = (items ?? []).filter(i => i.media_type === type)
  return STATUS_ORDER
    .map(status => ({ status, items: mine.filter(i => i.status === status) }))
    .filter(g => g.items.length > 0)
}

/** "Author · 2019", each part only when present. */
export function creatorLine(item: Pick<Recommendation, 'creator' | 'year'>): string {
  return [item.creator?.trim() || null, item.year != null ? String(item.year) : null]
    .filter(Boolean).join(' · ')
}

/** PATCH body: a rating is never sent for a status that can't hold one. */
export function patchBody(
  status: RecStatus, rating: RecRating | null, notes: string,
): { status: RecStatus; rating: RecRating | null; notes: string | null } {
  return {
    status,
    rating: canRate(status) ? rating : null,
    notes: notes.trim() ? notes.trim() : null,
  }
}
