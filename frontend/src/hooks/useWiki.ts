import { useQuery, useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useDebouncedValue } from './useDebouncedValue'
import { localDay } from './useToday'
import { confirmSaved, markSaving, markSettled, markError } from '../lib/wikiDrafts'

const API_BASE = '/api/wiki'
const DAILY_TITLE_RE = /^\d{4}-\d{2}-\d{2}$/
const RESOLVE_BATCH_MAX = 50
const WIKI_STALE_MS = 5 * 60_000
const WIKI_GC_MS = 15 * 60_000

// Refreshing backlinks after every keystroke-save is pure churn on a slow
// link — debounce it well off the typing hot path.
let _backlinksTimer: ReturnType<typeof setTimeout> | undefined
function scheduleBacklinksRefresh(qc: QueryClient) {
  clearTimeout(_backlinksTimer)
  _backlinksTimer = setTimeout(() => {
    qc.invalidateQueries({ queryKey: ['wiki-backlinks'] })
  }, 4000)
}

export type WikiMode = 'markdown' | 'outline'
export type WikiMood = 'excellent' | 'good' | 'meh' | 'bad' | 'awful'

export const MOOD_EMOJI: Record<WikiMood, string> = {
  excellent: '😄',
  good: '🙂',
  meh: '😐',
  bad: '😔',
  awful: '😢',
}
export const MOOD_LABEL: Record<WikiMood, string> = {
  excellent: 'Excellent',
  good: 'Good',
  meh: 'Meh',
  bad: 'Bad',
  awful: 'Awful',
}
export const MOOD_VALUES: WikiMood[] = ['excellent', 'good', 'meh', 'bad', 'awful']

export interface WikiBlock {
  id: number
  page_id: number
  parent_block_id: number | null
  position: number
  content: string
  /** When the block was written (ISO 8601 with offset). Optional: older
   *  responses and freshly created blocks may not carry it. */
  created_at?: string | null
}

export interface WikiPage {
  id: number
  title: string
  content: string
  mode: WikiMode
  mood: WikiMood | null
  blocks: WikiBlock[]
  aliases: string[]
  is_daily: boolean
  created_at: string | null
  updated_at: string | null
  /** The page's AI notes: a second section, written by Claude as memory over
   *  MCP and editable here. Absent on responses other than the page GET. */
  ai_notes?: AiNotes | null
  /** The same notes, one per entry, for the operator's "Show AI" view. */
  ai_note_items?: AiNoteItem[] | null
  /** HUD-320: the day's three gratitude items on a daily page; null when
   *  the journal is off or the day has none. */
  gratitude?: string[] | null
}

export interface AiNotes {
  content: string
  updated_at: string | null
}

export interface AiNoteItem {
  id: number | string
  author: 'claude'
  content: string
  created_at: string | null
  updated_at: string | null
}

interface AiNotesResponse { ai_notes: AiNotes | null; ai_note_items?: AiNoteItem[] | null }

/** A concept: a link target or a page, keyed lower-case. `parent` is the
 *  by-meaning grouping (church → religion); null at the top of a theme or
 *  for a concept nobody has placed yet. */
export interface ConceptNode {
  id: string
  label: string
  mentions: number
  has_page: boolean
  parent: string | null
}

/** Observed in the text: bullets linking both (`same`), a link in a bullet
 *  and the other in a bullet nested under it (`nested`), or one linked from
 *  the other's page (`page`). */
export interface ConceptEdge {
  source: string
  target: string
  same: number
  nested: number
  page: number
}

export interface ConceptMap {
  nodes: ConceptNode[]
  edges: ConceptEdge[]
  stats: { bullets: number; concepts: number }
}

export interface ConceptPlacement {
  parent?: string | null
  same_as?: string | null
  hidden?: boolean
  label?: string | null
}

export interface WikiPageSummary {
  id: number
  title: string
  is_daily: boolean
  mood: WikiMood | null
  updated_at: string | null
}

export interface BacklinkBlockChild {
  id: number
  content: string
  position: number
}

export type BacklinkMatch =
  | { kind: 'block'; id: number; content: string; children: BacklinkBlockChild[] }
  | { kind: 'markdown'; snippet: string }
  /** A link from that page's AI notes — Claude's, labelled as such. */
  | { kind: 'ai'; snippet: string }

export interface BacklinkSourcePage {
  id: number
  title: string
  is_daily: boolean
  updated_at: string | null
}

export interface Backlink {
  page: BacklinkSourcePage
  matches: BacklinkMatch[]
}

async function fetchJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  const res = await fetch(url, { credentials: 'include', signal })
  if (res.status === 404) throw new Error('not_found')
  if (!res.ok) throw new Error(`API error: ${res.status}`)
  return res.json()
}

async function sendJson<T>(url: string, method: 'PUT' | 'DELETE' | 'PATCH' | 'POST', body?: unknown, signal?: AbortSignal): Promise<T> {
  const res = await fetch(url, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
    credentials: 'include',
    signal,
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Request failed' }))
    throw new Error(err.detail || `API error: ${res.status}`)
  }
  if (res.status === 204) return undefined as T
  return res.json()
}

export function useWikiPages(q?: string) {
  const search = q ? `?q=${encodeURIComponent(q)}` : ''
  return useQuery<WikiPageSummary[]>({
    queryKey: ['wiki-pages', q ?? ''],
    queryFn: ({ signal }) => fetchJson<WikiPageSummary[]>(`${API_BASE}/pages${search}`, signal),
    staleTime: WIKI_STALE_MS,
    gcTime: WIKI_GC_MS,
  })
}

export function useWikiPage(title: string | undefined) {
  return useQuery<WikiPage>({
    queryKey: ['wiki-page', title],
    queryFn: ({ signal }) => fetchJson<WikiPage>(`${API_BASE}/page/${encodeURIComponent(title!)}`, signal),
    enabled: !!title,
    staleTime: WIKI_STALE_MS,
    gcTime: WIKI_GC_MS,
    retry: (failureCount, err) => err.message !== 'not_found' && failureCount < 2,
  })
}

/** `day` (the browser's local date) keys the answer by day, so a caller
 *  that stays mounted across midnight asks again rather than writing into
 *  yesterday's note: the dashboard's Diary card (HUD-420). */
export function useWikiToday(day?: string) {
  return useQuery<WikiPage>({
    queryKey: day ? ['wiki-today', day] : ['wiki-today'],
    queryFn: ({ signal }) => fetchJson<WikiPage>(`${API_BASE}/today`, signal),
  })
}

/** Full today payload (`include=full`, HUD-534) used by `/wiki` so redirecting
 *  to `/wiki/:today` seeds `['wiki-page', title]` with zero second round-trip.
 *  Keyed by browser local `YYYY-MM-DD` day so midnight rollover fetches the new
 *  day's note (HUD-420), and seeds inside `queryFn` (never during render). */
export function useWikiTodayFull(day: string = localDay()) {
  const qc = useQueryClient()
  return useQuery<WikiPage>({
    queryKey: ['wiki-today-full', day],
    queryFn: async ({ signal }) => {
      const page = await fetchJson<WikiPage>(`${API_BASE}/today?include=full`, signal)
      if (!qc.getQueryData(['wiki-page', page.title])) {
        qc.setQueryData(['wiki-page', page.title], page)
      }
      return page
    },
    staleTime: 60_000,
  })
}

/** Whether any daily note has been written in (not just opened). */
export function useWikiDiaryStatus() {
  return useQuery<{ has_entry: boolean }>({
    queryKey: ['wiki-diary-status'],
    queryFn: ({ signal }) => fetchJson<{ has_entry: boolean }>(`${API_BASE}/diary-status`, signal),
  })
}

export function useWikiBacklinks(title: string | undefined) {
  return useQuery<Backlink[]>({
    queryKey: ['wiki-backlinks', title],
    queryFn: ({ signal }) => fetchJson<Backlink[]>(`${API_BASE}/backlinks/${encodeURIComponent(title!)}`, signal),
    enabled: !!title,
    staleTime: WIKI_STALE_MS,
    gcTime: WIKI_GC_MS,
  })
}

/** One dwell on a daily note. `tz` is the zone the visit's own coordinates
 *  sit in, which is the zone its times must be read in — a New York visit is
 *  New York time no matter where the browser is. */
export interface DayVisit {
  place: string | null
  lat: number
  lon: number
  arrival_utc: string
  departure_utc: string | null
  tz: string
  /** How many stored visit rows this line stands for. The server merges a
   *  run of consecutive dwells at one place into a single span, so a day
   *  spent in one town is one line rather than seventeen. */
  visit_count: number
}

/** Exactly what `weather_sync.summarize_day` writes onto
 *  `location_days.weather_summary`. Every field is optional: a day can have
 *  a place before it has a forecast.
 *
 *  This was invented rather than read, once — the UI was typed against
 *  {high, low, aqi: number} while the producer wrote temp_max_c/f and an aqi
 *  OBJECT, so the header rendered "AQI NaN" and never showed a temperature.
 *  Two halves of one contract, written in parallel by people who didn't
 *  compare notes. If this shape changes, it changes in weather_sync first. */
export interface DayWeatherSummary {
  temp_max_c: number | null
  temp_min_c: number | null
  temp_max_f: number | null
  temp_min_f: number | null
  conditions: string | null
  weather_code?: number | null
  cloud_cover_pct?: number | null
  sunshine_seconds?: number | null
  precipitation_mm?: number | null
  wind_max_kmh?: number | null
  aqi: {
    us_aqi_max?: number | null
    european_aqi_max?: number | null
    pm2_5_mean?: number | null
  } | null
}

export interface DayLocation {
  day: string
  /** False until the phone has really reported for this day. While it's
   *  false the legacy daily_locations label stays the display path. */
  has_fixes: boolean
  tz_source: string | null
  primary_tz: string | null
  start_tz: string | null
  place: string | null
  places_visited: string[]
  distance_km: number | null
  weather: DayWeatherSummary | null
  visits: DayVisit[]
}

export function useDayLocation(day: string | undefined) {
  return useQuery<DayLocation>({
    queryKey: ['wiki-day-location', day],
    queryFn: ({ signal }) => fetchJson<DayLocation>(`${API_BASE}/day/${day}/location`, signal),
    enabled: !!day,
    staleTime: WIKI_STALE_MS,
    gcTime: WIKI_GC_MS,
  })
}

export function useUpsertWikiPage() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ title, content }: { title: string; content: string }) =>
      sendJson<WikiPage>(`${API_BASE}/page/${encodeURIComponent(title)}`, 'PUT', { content }),
    onSuccess: (page) => {
      qc.setQueryData<WikiPage>(['wiki-page', page.title], (old) =>
        old ? { ...old, ...page } : page,
      )
      qc.invalidateQueries({ queryKey: ['wiki-pages'] })
      qc.invalidateQueries({ queryKey: ['wiki-today'] })
      qc.invalidateQueries({ queryKey: ['wiki-today-full'] })
      scheduleBacklinksRefresh(qc)
    },
  })
}

function useAiNotesMutation<V>(title: string, fn: (v: V) => Promise<AiNotesResponse>) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: fn,
    onSuccess: (r) => {
      qc.setQueryData<WikiPage>(['wiki-page', title], old =>
        (old ? { ...old, ai_notes: r.ai_notes, ai_note_items: r.ai_note_items ?? old.ai_note_items } : old))
      qc.invalidateQueries({ queryKey: ['wiki-backlinks'] })
    },
  })
}

export function useSetAiNotes(title: string) {
  const base = `${API_BASE}/page/${encodeURIComponent(title)}/ai-notes`
  return useAiNotesMutation<string>(title, (content) => sendJson<AiNotesResponse>(base, 'PUT', { content }))
}

/** Edit one AI note (the operator's per-note view). */
export function useEditAiNote(title: string) {
  const base = `${API_BASE}/page/${encodeURIComponent(title)}/ai-notes`
  return useAiNotesMutation<{ id: number | string; content: string }>(title, ({ id, content }) =>
    sendJson<AiNotesResponse>(`${base}/${encodeURIComponent(String(id))}`, 'PUT', { content }))
}

export function useDeleteAiNote(title: string) {
  const base = `${API_BASE}/page/${encodeURIComponent(title)}/ai-notes`
  return useAiNotesMutation<number | string>(title, (id) =>
    sendJson<AiNotesResponse>(`${base}/${encodeURIComponent(String(id))}`, 'DELETE'))
}

export function useDeleteWikiPage() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (title: string) =>
      sendJson<void>(`${API_BASE}/page/${encodeURIComponent(title)}`, 'DELETE'),
    onSuccess: (_d, title) => {
      qc.removeQueries({ queryKey: ['wiki-page', title] })
      qc.removeQueries({ queryKey: ['wiki-page-properties', title] })
      qc.removeQueries({ queryKey: ['wiki-backlinks', title] })
      qc.removeQueries({ queryKey: ['wiki-concept-context', title] })
      qc.invalidateQueries({ queryKey: ['wiki-pages'] })
      qc.invalidateQueries({ queryKey: ['wiki-backlinks'] })
      qc.invalidateQueries({ queryKey: ['wiki-collection'] })
      qc.invalidateQueries({ queryKey: ['wiki-concept-map'] })
      qc.invalidateQueries({ queryKey: ['wiki-concept-context'] })
      qc.invalidateQueries({ queryKey: ['wiki-today'] })
      qc.invalidateQueries({ queryKey: ['wiki-today-full'] })
    },
  })
}

export function useSetWikiMood() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ title, mood }: { title: string; mood: WikiMood | null }) =>
      sendJson<{ mood: WikiMood | null }>(
        `${API_BASE}/page/${encodeURIComponent(title)}/mood`,
        'POST',
        { mood },
      ),
    onSuccess: (data, { title }) => {
      qc.setQueryData<WikiPage>(['wiki-page', title], (old) =>
        old ? { ...old, mood: data.mood } : old,
      )
      qc.invalidateQueries({ queryKey: ['wiki-pages'] })
    },
  })
}

// ─── Aliases & merge ──────────────────────────────────────────────

export function useAddWikiAlias() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ title, alias }: { title: string; alias: string }) =>
      sendJson<{ aliases: string[] }>(
        `${API_BASE}/page/${encodeURIComponent(title)}/aliases`,
        'POST',
        { alias },
      ),
    onSuccess: (data, { title }) => {
      qc.setQueryData<WikiPage>(['wiki-page', title], (old) =>
        old ? { ...old, aliases: data.aliases } : old,
      )
      qc.invalidateQueries({ queryKey: ['wiki-pages'] })
    },
  })
}

export function useRemoveWikiAlias() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ title, alias }: { title: string; alias: string }) =>
      sendJson<{ aliases: string[] }>(
        `${API_BASE}/page/${encodeURIComponent(title)}/aliases/${encodeURIComponent(alias)}`,
        'DELETE',
      ),
    onSuccess: (data, { title }) => {
      qc.setQueryData<WikiPage>(['wiki-page', title], (old) =>
        old ? { ...old, aliases: data.aliases } : old,
      )
      qc.invalidateQueries({ queryKey: ['wiki-pages'] })
    },
  })
}

export function useMergeWikiPage() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ title, target_title }: { title: string; target_title: string }) =>
      sendJson<{ ok: true; target_title: string }>(
        `${API_BASE}/page/${encodeURIComponent(title)}/merge`,
        'POST',
        { target_title },
      ),
    onSuccess: (_d, { title }) => {
      qc.removeQueries({ queryKey: ['wiki-page', title] })
      qc.removeQueries({ queryKey: ['wiki-page-properties', title] })
      qc.invalidateQueries({ queryKey: ['wiki-pages'] })
      qc.invalidateQueries({ queryKey: ['wiki-page'] })
      qc.invalidateQueries({ queryKey: ['wiki-backlinks'] })
      qc.invalidateQueries({ queryKey: ['wiki-concept-context'] })
      qc.invalidateQueries({ queryKey: ['wiki-concept-map'] })
    },
  })
}

export function useRenameWikiPage() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ title, new_title }: { title: string; new_title: string }) =>
      sendJson<{ ok: true; title: string }>(
        `${API_BASE}/page/${encodeURIComponent(title)}/rename`,
        'POST',
        { new_title },
      ),
    onSuccess: (_d, { title }) => {
      // Drop the old title's cached entries so navigating back never serves stale data.
      qc.removeQueries({ queryKey: ['wiki-page', title] })
      qc.removeQueries({ queryKey: ['wiki-page-properties', title] })
      qc.invalidateQueries({ queryKey: ['wiki-pages'] })
      qc.invalidateQueries({ queryKey: ['wiki-page'] })
      qc.invalidateQueries({ queryKey: ['wiki-backlinks'] })
      qc.invalidateQueries({ queryKey: ['wiki-concept-context'] })
      // A renamed page carries its grouping across; tables and the map
      // that list it by name need the new one.
      qc.invalidateQueries({ queryKey: ['wiki-collection'] })
      qc.invalidateQueries({ queryKey: ['wiki-concept-map'] })
      qc.invalidateQueries({ queryKey: ['wiki-today'] })
      qc.invalidateQueries({ queryKey: ['wiki-today-full'] })
    },
  })
}

// ─── Mode toggle ──────────────────────────────────────────────────

export function useSetWikiMode() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ title, mode }: { title: string; mode: WikiMode }) =>
      sendJson<{ ok: true; mode: WikiMode }>(
        `${API_BASE}/page/${encodeURIComponent(title)}/mode`,
        'POST',
        { mode },
      ),
    onSuccess: (_data, { title }) => {
      qc.invalidateQueries({ queryKey: ['wiki-page', title] })
      qc.invalidateQueries({ queryKey: ['wiki-pages'] })
    },
  })
}

// ─── Block CRUD (outline mode) ────────────────────────────────────

export function useCreateBlock() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({
      title,
      parent_block_id,
      position,
      content,
    }: { title: string; parent_block_id: number | null; position: number; content: string }) =>
      sendJson<WikiBlock>(`${API_BASE}/page/${encodeURIComponent(title)}/blocks`, 'POST', {
        parent_block_id,
        position,
        content,
      }),
    onSuccess: (_b, { title }) => {
      qc.invalidateQueries({ queryKey: ['wiki-page', title] })
      qc.invalidateQueries({ queryKey: ['wiki-backlinks'] })
    },
  })
}

export function usePatchBlock() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({
      id,
      title: _title,
      ...patch
    }: {
      id: number
      title: string
      content?: string
      set_parent?: boolean
      parent_block_id?: number | null
      position?: number
    }) => sendJson<WikiBlock>(`${API_BASE}/blocks/${id}`, 'PATCH', patch),
    // Transient flaky-network failures get a few retries before we surface
    // an error; the persisted draft is the durable backstop.
    retry: 3,
    retryDelay: (n) => Math.min(1000 * 2 ** n, 8000),
    onMutate: () => { markSaving() },
    onSuccess: (block, vars) => {
      const structural = vars.set_parent !== undefined || vars.position !== undefined
      if (structural) {
        // Sibling positions can shift server-side — a refetch is correct
        // (and these ops are rare vs. content keystrokes).
        qc.invalidateQueries({ queryKey: ['wiki-page', vars.title] })
      } else {
        // Content save: patch the one block in the cached page instead of
        // refetching the whole page on every keystroke (kills the lag and
        // the refetch-vs-typing race).
        qc.setQueryData<WikiPage>(['wiki-page', vars.title], (old) =>
          old
            ? { ...old, blocks: old.blocks.map((b) => (b.id === block.id ? { ...b, ...block } : b)) }
            : old,
        )
      }
      if (vars.content !== undefined) confirmSaved(vars.id, vars.content)
      markSettled()
      scheduleBacklinksRefresh(qc)
    },
    onError: () => { markError() },
  })
}

export function useDeleteBlock() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, title: _title }: { id: number; title: string }) =>
      sendJson<void>(`${API_BASE}/blocks/${id}`, 'DELETE'),
    onSuccess: (_b, { title }) => {
      qc.invalidateQueries({ queryKey: ['wiki-page', title] })
      qc.invalidateQueries({ queryKey: ['wiki-backlinks'] })
    },
  })
}

// ─── Concept map ──────────────────────────────────────────────────

export function useConceptMap() {
  return useQuery<ConceptMap>({
    queryKey: ['wiki-concept-map'],
    queryFn: ({ signal }) => fetchJson<ConceptMap>(`${API_BASE}/concept-map`, signal),
    // A refetch re-runs the layout and re-fits the view under the reader.
    // Edits made here invalidate it; writing elsewhere can wait five minutes.
    staleTime: WIKI_STALE_MS,
    gcTime: WIKI_GC_MS,
    refetchOnWindowFocus: false,
  })
}

/** One page's place in the concept map, for the foot of the page. */
export interface ConceptBrief {
  id: string
  label: string
  has_page: boolean
}

export interface ConceptContext {
  /** null when the title isn't a concept: hidden, a date, or never linked. */
  concept: string | null
  path: ConceptBrief[]
  members: ConceptBrief[]
  member_count: number
  children: ConceptBrief[]
  child_count: number
  related: (ConceptBrief & { count: number })[]
}

export function useConceptContext(title: string | undefined) {
  return useQuery<ConceptContext>({
    queryKey: ['wiki-concept-context', title],
    queryFn: ({ signal }) => fetchJson<ConceptContext>(`${API_BASE}/concept-context/${encodeURIComponent(title!)}`, signal),
    enabled: !!title,
    staleTime: WIKI_STALE_MS,
    gcTime: WIKI_GC_MS,
  })
}

export function usePlaceConcept() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ concept, ...body }: ConceptPlacement & { concept: string }) =>
      sendJson<ConceptPlacement>(`${API_BASE}/concept-map/${encodeURIComponent(concept)}`, 'PUT', body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['wiki-concept-map'] })
      qc.invalidateQueries({ queryKey: ['wiki-concept-context'] })
    },
  })
}

// ─── Collections (a page that lists its members as a table) ────────

export type CollectionFieldType =
  | 'text' | 'longtext' | 'number' | 'date' | 'checkbox' | 'url' | 'select' | 'concepts'
  /** Computed: daily notes linking the row, and the latest. Never stored. */
  | 'mentions'

export interface CollectionField {
  key: string
  label: string
  type: CollectionFieldType
  /** Shown as a table column; hidden fields still show on the member's page. */
  column: boolean
  options?: string[]
}

export type FieldValue = string | string[] | number | boolean
export type FieldValues = Record<string, FieldValue>

export interface CollectionItem {
  /** Lower-case concept key; what the manual order is a list of. */
  key: string
  title: string
  has_page: boolean
  properties: FieldValues
  updated_at: string | null
  /** Daily notes that link to it, and the latest of them (YYYY-MM-DD). */
  mentions: number
  last_mentioned: string | null
}

export interface CollectionSort { key: string; dir: 'asc' | 'desc' }

export interface Collection {
  title: string
  fields: CollectionField[]
  items: CollectionItem[]
  /** What a row is called ("idea"), and the title column's header. */
  item: string
  title_label: string
  /** null: the default order. key 'manual': `order`, set by dragging rows. */
  sort: CollectionSort | null
  order: string[]
}

/** What the schema endpoint takes: the whole schema, plus select options
 *  renamed in place ({field: {old: new}}). A field without a key is new. */
export interface SchemaEdit {
  fields: (Omit<CollectionField, 'key'> & { key: string | null })[]
  item?: string
  title_label?: string
  sort?: CollectionSort | null
  order?: string[]
  option_renames?: Record<string, Record<string, string>>
}

export interface PageProperties {
  /** A collection page: `{ view: 'collection', fields, item? }`. A member:
   *  its field values. An ordinary page: `{}`. */
  properties: { view?: 'collection'; fields?: CollectionField[]; item?: string } & FieldValues
  collection: { title: string; fields: CollectionField[] } | null
}

export function usePageProperties(title: string, enabled = true) {
  return useQuery<PageProperties>({
    queryKey: ['wiki-page-properties', title],
    queryFn: ({ signal }) => fetchJson<PageProperties>(`${API_BASE}/page/${encodeURIComponent(title)}/properties`, signal),
    enabled: enabled && !!title,
    staleTime: WIKI_STALE_MS,
    gcTime: WIKI_GC_MS,
  })
}

export function useCollection(title: string, enabled: boolean) {
  return useQuery<Collection>({
    queryKey: ['wiki-collection', title],
    queryFn: ({ signal }) => fetchJson<Collection>(`${API_BASE}/collection/${encodeURIComponent(title)}`, signal),
    enabled,
    staleTime: WIKI_STALE_MS,
    gcTime: WIKI_GC_MS,
  })
}

export function useSetPageProperties(title: string, collection: string | null) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (properties: FieldValues) =>
      sendJson<{ properties: FieldValues }>(`${API_BASE}/page/${encodeURIComponent(title)}/properties`, 'PUT', { properties }),
    onSuccess: (r) => {
      qc.setQueryData<PageProperties>(['wiki-page-properties', title], old => old ? { ...old, properties: r.properties } : old)
      if (collection) qc.invalidateQueries({ queryKey: ['wiki-collection', collection] })
    },
  })
}

export function useSetCollectionSchema(collection: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (edit: SchemaEdit) =>
      sendJson<{ properties: unknown }>(`${API_BASE}/collection/${encodeURIComponent(collection)}/schema`, 'PUT',
        { properties: { view: 'collection', ...edit } }),
    // Columns move and rename under the cursor; show it now, reconcile after.
    onMutate: async (edit) => {
      await qc.cancelQueries({ queryKey: ['wiki-collection', collection] })
      const prev = qc.getQueryData<Collection>(['wiki-collection', collection])
      if (prev) {
        qc.setQueryData<Collection>(['wiki-collection', collection], {
          ...prev,
          fields: edit.fields.filter(f => f.key) as CollectionField[],
          ...(edit.title_label !== undefined ? { title_label: edit.title_label } : {}),
          ...(edit.sort !== undefined ? { sort: edit.sort } : {}),
          ...(edit.order !== undefined ? { order: edit.order } : {}),
        })
      }
      return { prev }
    },
    onError: (_e, _v, ctx) => { if (ctx?.prev) qc.setQueryData(['wiki-collection', collection], ctx.prev) },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ['wiki-collection', collection] })
      qc.invalidateQueries({ queryKey: ['wiki-page-properties'] })
    },
  })
}

/** One cell: merges into the row's values (null clears), so two quick edits
 *  on a row can't overwrite each other. */
export function usePatchCollectionItem(collection: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ title, values }: { title: string; values: Record<string, FieldValue | null> }) =>
      sendJson<{ properties: FieldValues }>(`${API_BASE}/page/${encodeURIComponent(title)}/properties`, 'PATCH',
        { properties: values }),
    onMutate: async ({ title, values }) => {
      await qc.cancelQueries({ queryKey: ['wiki-collection', collection] })
      const prev = qc.getQueryData<Collection>(['wiki-collection', collection])
      if (prev) {
        qc.setQueryData<Collection>(['wiki-collection', collection], {
          ...prev,
          items: prev.items.map(it => {
            if (it.title !== title) return it
            const props = { ...it.properties }
            for (const [k, v] of Object.entries(values)) { if (v === null) delete props[k]; else props[k] = v }
            return { ...it, properties: props }
          }),
        })
      }
      return { prev }
    },
    onError: (_e, _v, ctx) => { if (ctx?.prev) qc.setQueryData(['wiki-collection', collection], ctx.prev) },
    onSuccess: (r, { title }) => {
      qc.setQueryData<Collection>(['wiki-collection', collection], old => old && {
        ...old, items: old.items.map(it => it.title === title ? { ...it, properties: r.properties } : it),
      })
      qc.invalidateQueries({ queryKey: ['wiki-page-properties', title] })
    },
  })
}

export function useAddCollectionItem(collection: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (body: { title: string; properties?: FieldValues }) =>
      sendJson<{ title: string }>(`${API_BASE}/collection/${encodeURIComponent(collection)}/items`, 'POST', body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['wiki-collection', collection] })
      qc.invalidateQueries({ queryKey: ['wiki-pages'] })
      qc.invalidateQueries({ queryKey: ['wiki-concept-map'] })
    },
  })
}

// ─── Typed wikilink resolution ────────────────────────────────────

export type WikiLinkType = 'book' | 'song' | 'album' | 'artist' | 'supp' | 'metric' | 'gene' | 'exercise' | 'workout'

export interface ResolvedLink {
  type: WikiLinkType
  id: string | number
  title: string
  author?: string | null
  artist?: string | null
  album?: string | null
  cover_url?: string | null
  // Supplement extras.
  active?: boolean
  status?: string
  dose?: string | null
  period_count?: number
  brand?: string | null
  // Gene extras.
  variant_count?: number
  max_magnitude?: number | null
  // Exercise extras.
  workout_count?: number
  total_sets?: number
  max_weight?: number | null
  total_volume?: number
  first_performed?: string | null
  last_performed?: string | null
  // Workout extras.
  source?: string
  workout_id?: string
  workout_date?: string | null
  duration_minutes?: number | null
  exercise_count?: number | null
  set_count?: number | null
  total_volume_kg?: number | null
  calories?: number | null
  distance_m?: number | null
  average_heart_rate?: number | null
  max_heart_rate?: number | null
  intensity?: string | null
  strain?: number | null
  href: string
}

export interface Suggestion {
  type: 'page' | 'book' | 'song' | 'album' | 'artist' | 'supp' | 'metric' | 'gene' | 'exercise' | 'workout'
  label: string
  subtitle: string
  insert: string  // exactly what to put inside [[…]]
  cover_url: string | null
}

export function useWikiSuggest(q: string, opts: { enabled?: boolean; type?: Suggestion['type'] } = {}) {
  // Debounce so fast typing doesn't hammer the suggest endpoint, but
  // keep it short so the popover updates feel close to instant. At
  // 80ms a typical typing burst (~100ms between keys) still coalesces
  // mid-word; the request fires within a frame of the pause.
  const debouncedQ = useDebouncedValue(q, 80)
  const t = opts.type ? `&type=${opts.type}` : ''
  return useQuery<Suggestion[]>({
    queryKey: ['wiki-suggest', debouncedQ, opts.type ?? 'all'],
    queryFn: async ({ signal }) => {
      const res = await fetch(`${API_BASE}/suggest?q=${encodeURIComponent(debouncedQ)}${t}`, {
        credentials: 'include',
        signal,
      })
      if (!res.ok) throw new Error(`API error: ${res.status}`)
      return res.json()
    },
    enabled: opts.enabled !== false,
    staleTime: 30_000,
    placeholderData: (prev) => prev,
  })
}

// ─── Batched typed wikilink resolution (HUD-534) ──────────────────

interface ResolveWaiter {
  resolve: (link: ResolvedLink) => void
  reject: (err: Error) => void
  signal?: AbortSignal
}

interface ResolveQueueEntry {
  type: WikiLinkType
  q: string
  waiters: ResolveWaiter[]
}

const resolveQueue = new Map<string, ResolveQueueEntry>()
let resolveFlushScheduled = false

function makeAbortError(): Error {
  const err = new Error('The operation was aborted')
  err.name = 'AbortError'
  return err
}

async function resolveSingleLink(type: WikiLinkType, q: string, signal?: AbortSignal): Promise<ResolvedLink> {
  const res = await fetch(
    `${API_BASE}/resolve?type=${type}&q=${encodeURIComponent(q)}`,
    { credentials: 'include', signal },
  )
  if (res.status === 404) throw new Error('not_found')
  if (!res.ok) throw new Error(`API error: ${res.status}`)
  return res.json()
}

function flushResolveBatch() {
  resolveFlushScheduled = false
  if (resolveQueue.size === 0) return
  const entries = Array.from(resolveQueue.values())
  resolveQueue.clear()

  // Drop entries where every caller already aborted before the microtask fired.
  const live: ResolveQueueEntry[] = []
  for (const entry of entries) {
    const active = entry.waiters.filter((w) => !w.signal?.aborted)
    for (const w of entry.waiters) {
      if (w.signal?.aborted) w.reject(makeAbortError())
    }
    if (active.length > 0) live.push({ ...entry, waiters: active })
  }
  if (live.length === 0) return

  // Single item: hit the single-item endpoint directly (zero batch overhead).
  if (live.length === 1) {
    const only = live[0]
    const controller = new AbortController()
    const onAbort = () => {
      if (only.waiters.every((w) => w.signal?.aborted)) controller.abort()
    }
    for (const w of only.waiters) w.signal?.addEventListener('abort', onAbort, { once: true })
    resolveSingleLink(only.type, only.q, controller.signal)
      .then((data) => { for (const w of only.waiters) w.resolve(data) })
      .catch((err) => { for (const w of only.waiters) w.reject(err) })
      .finally(() => {
        for (const w of only.waiters) w.signal?.removeEventListener('abort', onAbort)
      })
    return
  }

  // Coalesce up to RESOLVE_BATCH_MAX (50) items per POST /api/wiki/resolve-batch.
  for (let i = 0; i < live.length; i += RESOLVE_BATCH_MAX) {
    const chunk = live.slice(i, i + RESOLVE_BATCH_MAX)
    const allWaiters = chunk.flatMap((e) => e.waiters)
    const controller = new AbortController()
    const onAbort = () => {
      if (allWaiters.every((w) => w.signal?.aborted)) controller.abort()
    }
    for (const w of allWaiters) w.signal?.addEventListener('abort', onAbort, { once: true })

    fetch(`${API_BASE}/resolve-batch`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'include',
      signal: controller.signal,
      body: JSON.stringify({ items: chunk.map((e) => ({ type: e.type, q: e.q })) }),
    })
      .then(async (res) => {
        // Rolling-deploy fallback if the batch endpoint is unavailable.
        if (res.status === 404 || res.status === 405) {
          await Promise.all(chunk.map((entry) =>
            resolveSingleLink(entry.type, entry.q, controller.signal)
              .then((data) => { for (const w of entry.waiters) w.resolve(data) })
              .catch((err) => { for (const w of entry.waiters) w.reject(err) }),
          ))
          return
        }
        if (!res.ok) throw new Error(`API error: ${res.status}`)
        const payload = (await res.json()) as { results?: Array<ResolvedLink | null> }
        const results = Array.isArray(payload?.results) ? payload.results : []
        chunk.forEach((entry, idx) => {
          const item = results[idx]
          if (item) {
            for (const w of entry.waiters) w.resolve(item)
          } else {
            const notFound = new Error('not_found')
            for (const w of entry.waiters) w.reject(notFound)
          }
        })
      })
      .catch((err) => {
        for (const w of allWaiters) w.reject(err)
      })
      .finally(() => {
        for (const w of allWaiters) w.signal?.removeEventListener('abort', onAbort)
      })
  }
}

/** Coalesce same-tick typed wikilink resolutions into a single `POST /api/wiki/resolve-batch`
 *  request (1..50 items), deduplicating identical `(type, q)` pairs and respecting AbortSignal. */
export function resolveWikiLinkBatched(
  type: WikiLinkType,
  q: string,
  signal?: AbortSignal,
): Promise<ResolvedLink> {
  if (signal?.aborted) return Promise.reject(makeAbortError())
  return new Promise<ResolvedLink>((resolve, reject) => {
    const key = `${type}\0${q}`
    let entry = resolveQueue.get(key)
    if (!entry) {
      entry = { type, q, waiters: [] }
      resolveQueue.set(key, entry)
    }
    entry.waiters.push({ resolve, reject, signal })
    if (!resolveFlushScheduled) {
      resolveFlushScheduled = true
      queueMicrotask(flushResolveBatch)
    }
  })
}

export function useResolvedLink(type: WikiLinkType, q: string) {
  return useQuery<ResolvedLink>({
    queryKey: ['wiki-resolve', type, q],
    queryFn: ({ signal }) => resolveWikiLinkBatched(type, q, signal),
    enabled: !!q,
    retry: (n, e) => e.message !== 'not_found' && n < 1,
    staleTime: WIKI_STALE_MS,
    gcTime: WIKI_GC_MS,
  })
}

// ─── Deduped hover / focus prefetching (HUD-534) ──────────────────

/** Warm React Query's cache for a wiki page and its companion panels so
 *  clicking a sidebar item, backlink, or `[[wikilink]]` renders immediately.
 *  Safe to call repeatedly: `prefetchQuery` skips fresh entries and dedupes
 *  in-flight requests automatically. */
export function prefetchWikiPage(qc: QueryClient, title: string): void {
  const clean = title.trim()
  if (!clean) return
  const enc = encodeURIComponent(clean)
  void qc.prefetchQuery({
    queryKey: ['wiki-page', clean],
    queryFn: ({ signal }) => fetchJson<WikiPage>(`${API_BASE}/page/${enc}`, signal),
    staleTime: WIKI_STALE_MS,
  })
  void qc.prefetchQuery({
    queryKey: ['wiki-backlinks', clean],
    queryFn: ({ signal }) => fetchJson<Backlink[]>(`${API_BASE}/backlinks/${enc}`, signal),
    staleTime: WIKI_STALE_MS,
  })
  void qc.prefetchQuery({
    queryKey: ['wiki-concept-context', clean],
    queryFn: ({ signal }) => fetchJson<ConceptContext>(`${API_BASE}/concept-context/${enc}`, signal),
    staleTime: WIKI_STALE_MS,
  })
  if (DAILY_TITLE_RE.test(clean)) {
    void qc.prefetchQuery({
      queryKey: ['wiki-day-location', clean],
      queryFn: ({ signal }) => fetchJson<DayLocation>(`${API_BASE}/day/${clean}/location`, signal),
      staleTime: WIKI_STALE_MS,
    })
  } else {
    void qc.prefetchQuery({
      queryKey: ['wiki-page-properties', clean],
      queryFn: ({ signal }) => fetchJson<PageProperties>(`${API_BASE}/page/${enc}/properties`, signal),
      staleTime: WIKI_STALE_MS,
    })
  }
}

export function prefetchWikiPages(qc: QueryClient): void {
  void qc.prefetchQuery({
    queryKey: ['wiki-pages', ''],
    queryFn: ({ signal }) => fetchJson<WikiPageSummary[]>(`${API_BASE}/pages`, signal),
    staleTime: WIKI_STALE_MS,
  })
}

export function prefetchConceptMap(qc: QueryClient): void {
  void qc.prefetchQuery({
    queryKey: ['wiki-concept-map'],
    queryFn: ({ signal }) => fetchJson<ConceptMap>(`${API_BASE}/concept-map`, signal),
    staleTime: WIKI_STALE_MS,
  })
}

let _hoverPrefetchTimer: ReturnType<typeof setTimeout> | undefined

/** Debounced hover/focus prefetch: ignores fast cursor sweeps across long
 *  lists and fires once the pointer pauses for `delayMs` (default 60ms). */
export function schedulePrefetchWikiPage(qc: QueryClient, title: string, delayMs = 60): void {
  clearTimeout(_hoverPrefetchTimer)
  const clean = title.trim()
  if (!clean) return
  if (delayMs <= 0) {
    prefetchWikiPage(qc, clean)
    return
  }
  _hoverPrefetchTimer = setTimeout(() => {
    _hoverPrefetchTimer = undefined
    prefetchWikiPage(qc, clean)
  }, delayMs)
}

export function cancelScheduledPrefetch(): void {
  if (_hoverPrefetchTimer !== undefined) {
    clearTimeout(_hoverPrefetchTimer)
    _hoverPrefetchTimer = undefined
  }
}
