import { memo, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import ReactMarkdown, { type Components } from 'react-markdown'
import { safeUrlTransform, wikiTypedTarget } from '../../lib/safeMarkdown'
import { expireHold, holdKeyboard, releaseKeyboard, takeHeldText } from '../../lib/keyboardBridge'
import {
  useCreateBlock,
  useDeleteBlock,
  usePatchBlock,
  prefetchWikiPage,
  schedulePrefetchWikiPage,
  cancelScheduledPrefetch,
  type WikiBlock,
} from '../../hooks/useWiki'
import { WikiLink } from './WikiLink'
import { WikiImage } from './WikiImage'
import { WikiEmbed } from './WikiEmbed'
import { standaloneEmbed } from '../../lib/embeds'
import { WikilinkPopover } from './WikilinkPopover'
import {
  persistDraft,
  peekDraft,
  allDrafts,
  subscribeStatus,
  type SaveStatus,
} from '../../lib/wikiDrafts'
import { IS_NATIVE } from '../../lib/config'
import { interleave, DEFAULT_TREATMENT, type AgentTreatment, type DiaryEntry } from '../../lib/agentDiary'
import { ClaudeNoteRow } from './AiNotes'
import { BlockBullet, BlockTime } from './AgentDiary'
import { App as CapApp } from '@capacitor/app'

interface PopoverState {
  query: string
  start: number      // textarea index just AFTER the opening `[[`
  end: number        // current caret position
  anchor: { left: number; top: number }
}

const SAVE_DEBOUNCE_MS = 500

interface OutlinerProps {
  title: string
  blocks: WikiBlock[]
  /** Prompt shown while the page is a single empty line — e.g. the daily
   *  note asking what happened. Defaults to the generic one. */
  placeholder?: string
  /** AI notes to lay in among the top-level bullets (HUD-260).
   *  Never part of `blocks`, so they can't be saved as user blocks here. */
  agentEntries?: readonly DiaryEntry[]
  agentTreatment?: AgentTreatment
  /** Focus the line seeded into an empty page. Off on the dashboard's Diary
   *  card (HUD-420): loading the dashboard mustn't take focus, or raise a
   *  phone's keyboard. */
  autoFocus?: boolean
  /** The time column, on daily notes only (HUD-261). Where it shows, on
   *  desktop, it takes the bullet's place. */
  showTimes?: boolean
}

interface TreeNode extends WikiBlock {
  children: TreeNode[]
}

function buildTree(blocks: WikiBlock[]): TreeNode[] {
  const byId = new Map<number, TreeNode>()
  blocks.forEach(b => byId.set(b.id, { ...b, children: [] }))
  const roots: TreeNode[] = []
  byId.forEach(node => {
    if (node.parent_block_id == null) roots.push(node)
    else byId.get(node.parent_block_id)?.children.push(node)
  })
  const sortRec = (arr: TreeNode[]) => {
    arr.sort((a, b) => a.position - b.position || a.id - b.id)
    arr.forEach(n => sortRec(n.children))
  }
  sortRec(roots)
  return roots
}

/** Flatten the visible blocks (in render order) for ↑/↓ navigation. */
function flatten(roots: TreeNode[]): TreeNode[] {
  const out: TreeNode[] = []
  const walk = (n: TreeNode) => { out.push(n); n.children.forEach(walk) }
  roots.forEach(walk)
  return out
}

export function Outliner({ title, blocks, placeholder, agentEntries, agentTreatment = DEFAULT_TREATMENT, showTimes = false, autoFocus = true }: OutlinerProps) {
  const create = useCreateBlock()
  const patch = usePatchBlock()
  const del = useDeleteBlock()

  const tree = useMemo(() => buildTree(blocks), [blocks])
  const flat = useMemo(() => flatten(tree), [tree])
  // AI notes go between top-level bullets only; children stay inside theirs.
  const rows = useMemo(() => interleave(tree, agentEntries ?? []), [tree, agentEntries])

  const [focusId, setFocusId] = useState<number | null>(null)
  // Each BlockRow registers its textarea here when editing — kept for
  // moveFocus()/indent flows that need to manipulate the DOM directly.
  const inputRefs = useRef<Map<number, HTMLTextAreaElement>>(new Map())
  // Lets the parent ask a not-yet-mounted BlockRow's focus effect to place
  // the caret at a specific offset rather than the default (end of value).
  // Used when splitting a line on Enter so the caret lands at the start of
  // the new block instead of after the inherited "right-of-cursor" text.
  const pendingCaretRef = useRef<Map<number, number>>(new Map())
  // The row whose textarea is handing the keyboard to a row that doesn't
  // exist yet (see lib/keyboardBridge). Its blur is the hand-off, not the
  // person leaving the line, so it neither saves nor clears focusId.
  const handoffRef = useRef<number | null>(null)
  // The live keyboard hold, if any, so leaving the page mid-create lets the
  // keyboard go instead of leaving it typing into the hidden holder.
  const holdRef = useRef<symbol | null>(null)
  useEffect(() => () => {
    if (holdRef.current) releaseKeyboard(holdRef.current)
  }, [])

  const blocksById = useMemo(() => {
    const m = new Map<number, TreeNode>()
    flat.forEach(b => m.set(b.id, b))
    return m
  }, [flat])

  // Track the focused block and its ancestor chain so unfocused top-level
  // branches receive `focusId={null}` and bail out cleanly in `React.memo`.
  const focusedBranch = useMemo(() => {
    const s = new Set<number>()
    let cur = focusId
    while (cur != null) {
      s.add(cur)
      cur = blocksById.get(cur)?.parent_block_id ?? null
    }
    return s
  }, [focusId, blocksById])

  // Empty page → seed with one root block.
  useEffect(() => {
    if (blocks.length === 0) {
      void create.mutateAsync({ title, parent_block_id: null, position: 0, content: '' })
        .then(b => { if (autoFocus) setFocusId(b.id) })
    }
  }, [blocks.length, title]) // eslint-disable-line react-hooks/exhaustive-deps

  // Runs `work` with the keyboard held up, in the keypress, so the row it
  // focuses afterwards gets the keyboard on a phone. Must be called before
  // the first await: that's what keeps it inside the gesture.
  const withKeyboardHeld = async (current: TreeNode, work: () => Promise<void>, carry = '') => {
    handoffRef.current = current.id
    const token = holdKeyboard(inputRefs.current.get(current.id), carry)
    holdRef.current = token
    try {
      await work()
    } catch (err) {
      // Back to the line we left. focusId never moved off it (the hand-off
      // blur was skipped), so focus it directly while the keyboard is still
      // up, then drop the hold and whatever it caught.
      inputRefs.current.get(current.id)?.focus()
      releaseKeyboard(token)
      setFocusId(current.id)
      throw err
    } finally {
      handoffRef.current = null
      if (holdRef.current === token) holdRef.current = null
      expireHold(token)
    }
  }

  const onEnter = (current: TreeNode, before: string, after: string, carry = '') =>
    withKeyboardHeld(current, async () => {
      // Split the current line at the caret: keep `before` on the existing
      // block, seed the new sibling with `after`. When the caret was at the
      // end (Notion-style "new empty line" Enter) `after` is just '' and this
      // collapses to the old behavior.
      if (before !== current.content) {
        patch.mutate({ id: current.id, title, content: before })
      }
      const newBlock = await create.mutateAsync({
        title,
        parent_block_id: current.parent_block_id,
        position: current.position + 1,
        content: after,
      })
      pendingCaretRef.current.set(newBlock.id, 0)
      setFocusId(newBlock.id)
    }, carry)

  const onIndent = async (current: TreeNode, contentOverride?: string) => {
    // Find previous sibling in the same parent group; that becomes the new
    // parent. Position resets to a high number so the new child lands at end.
    const sibs = current.parent_block_id == null
      ? tree
      : (blocksById.get(current.parent_block_id)?.children ?? [])
    const idx = sibs.findIndex(s => s.id === current.id)
    if (idx <= 0) return // can't indent the first block in a group
    const newParent = sibs[idx - 1]
    await patch.mutateAsync({
      id: current.id,
      title,
      set_parent: true,
      parent_block_id: newParent.id,
      position: newParent.children.length,
      // Bundle the local draft so the post-indent refetch doesn't clobber
      // unsaved edits — the textarea hasn't blurred on mobile (preventDefault
      // on the indent button keeps it focused) so otherwise this could lose work.
      ...(contentOverride !== undefined ? { content: contentOverride } : {}),
    })
    setFocusId(current.id)
  }

  const onOutdent = async (current: TreeNode, contentOverride?: string) => {
    if (current.parent_block_id == null) return
    const parent = blocksById.get(current.parent_block_id)
    if (!parent) return
    const grandparentId = parent.parent_block_id // could be null (root level)
    // Position right after the parent in the grandparent's child group.
    await patch.mutateAsync({
      id: current.id,
      title,
      set_parent: true,
      parent_block_id: grandparentId,
      position: parent.position + 1,
      ...(contentOverride !== undefined ? { content: contentOverride } : {}),
    })
    setFocusId(current.id)
  }

  const onDelete = async (current: TreeNode) => {
    const idx = flat.findIndex(b => b.id === current.id)
    const focusNext = idx > 0 ? flat[idx - 1].id : null
    if (focusNext == null) {
      await del.mutateAsync({ id: current.id, title })
      return
    }
    await withKeyboardHeld(current, async () => {
      await del.mutateAsync({ id: current.id, title })
      setFocusId(focusNext)
    })
  }

  const moveFocus = (current: TreeNode, dir: -1 | 1) => {
    const idx = flat.findIndex(b => b.id === current.id)
    const next = flat[idx + dir]
    if (next) setFocusId(next.id)
  }

  // Re-send any drafts that didn't make it (offline / failed save) when the
  // connection returns or the app comes back to the foreground.
  useEffect(() => {
    const flush = () => {
      for (const d of allDrafts()) {
        patch.mutate({ id: d.id, title: d.title, content: d.content })
      }
    }
    window.addEventListener('online', flush)
    let sub: { remove: () => void } | undefined
    if (IS_NATIVE) {
      CapApp.addListener('appStateChange', ({ isActive }) => { if (isActive) flush() })
        .then((s) => { sub = s })
        .catch(() => {})
    }
    return () => {
      window.removeEventListener('online', flush)
      sub?.remove()
    }
  }, [patch])

  return (
    <div className="space-y-1 font-sans">
      <SaveStatusBadge />
      {rows.map(row => row.kind === 'agent' ? (
        <ClaudeNoteRow
          key={`ai-${row.entry.id}`}
          entry={row.entry}
          title={title}
          treatment={agentTreatment}
          timed={showTimes}
        />
      ) : (
        <BlockRow
          key={row.block.id}
          node={row.block}
          depth={0}
          showTimes={showTimes}
          title={title}
          patch={patch}
          inputRefs={inputRefs}
          pendingCaretRef={pendingCaretRef}
          handoffRef={handoffRef}
          focusId={focusedBranch.has(row.block.id) ? focusId : null}
          onFocus={setFocusId}
          onBlur={(id) => setFocusId(prev => (prev === id ? null : prev))}
          onEnter={onEnter}
          onIndent={onIndent}
          onOutdent={onOutdent}
          onDelete={onDelete}
          moveFocus={moveFocus}
          emptyPlaceholder={tree.length === 1 && row.block.children.length === 0 ? placeholder : undefined}
        />
      ))}
    </div>
  )
}

const STATUS_TEXT: Record<SaveStatus, string> = {
  saved: 'Saved',
  saving: 'Saving…',
  offline: 'Offline — changes saved on this device, will sync',
  error: "Couldn't save — will retry",
}

export function SaveStatusBadge() {
  const [status, setStatus] = useState<SaveStatus>('saved')
  useEffect(() => subscribeStatus(setStatus), [])
  // Stay quiet in the normal "saved" state to avoid chrome noise.
  if (status === 'saved') return null
  const color =
    status === 'offline' || status === 'error'
      ? 'text-amber-600 dark:text-amber-400'
      : 'text-neutral-400 dark:text-neutral-500'
  return (
    <div className={`text-xs ${color} px-1 pb-1`} role="status" aria-live="polite">
      {STATUS_TEXT[status]}
    </div>
  )
}

interface RowProps {
  node: TreeNode
  depth: number
  showTimes: boolean
  title: string
  patch: ReturnType<typeof usePatchBlock>
  inputRefs: React.MutableRefObject<Map<number, HTMLTextAreaElement>>
  pendingCaretRef: React.MutableRefObject<Map<number, number>>
  handoffRef: React.MutableRefObject<number | null>
  focusId: number | null
  onFocus: (id: number) => void
  onBlur: (id: number) => void
  onEnter: (b: TreeNode, before: string, after: string, carry?: string) => void
  onIndent: (b: TreeNode, contentOverride?: string) => void
  onOutdent: (b: TreeNode, contentOverride?: string) => void
  onDelete: (b: TreeNode) => void
  moveFocus: (b: TreeNode, dir: -1 | 1) => void
  emptyPlaceholder?: string
}

function areBlockRowPropsEqual(prev: RowProps, next: RowProps): boolean {
  // Any row whose branch holds or just held focus re-renders so callbacks stay fresh.
  if (prev.focusId !== next.focusId || next.focusId !== null) return false
  return (
    prev.node === next.node &&
    prev.depth === next.depth &&
    prev.showTimes === next.showTimes &&
    prev.title === next.title &&
    prev.emptyPlaceholder === next.emptyPlaceholder
  )
}

function samePopover(a: PopoverState | null, b: PopoverState | null): boolean {
  if (a === b) return true
  if (!a || !b) return false
  return (
    a.query === b.query &&
    a.start === b.start &&
    a.end === b.end &&
    a.anchor.left === b.anchor.left &&
    a.anchor.top === b.anchor.top
  )
}

const BlockRow = memo(function BlockRow(props: RowProps) {
  const { node, depth, showTimes, title, patch, inputRefs, pendingCaretRef, handoffRef, focusId, onFocus, onBlur,
          onEnter, onIndent, onOutdent, onDelete, moveFocus } = props
  const editing = focusId === node.id
  const [draft, setDraft] = useState(node.content)
  const taRef = useRef<HTMLTextAreaElement | null>(null)
  const [popover, setPopover] = useState<PopoverState | null>(null)
  const setPopoverIfChanged = (next: PopoverState | null) => {
    setPopover((prev) => (samePopover(prev, next) ? prev : next))
  }

  // Sync draft when the server-side content changes (e.g. another tab
  // edits or after a non-content patch like indent/outdent). NOT while
  // this row is being edited — the post-debounced-save refetch races
  // with keystrokes typed during the roundtrip, and overwriting draft
  // with the just-saved server value swallows any character typed
  // between the patch firing and the refetch landing. The local draft
  // is the source of truth while editing.
  useEffect(() => {
    if (editing) return
    // Prefer a locally-persisted draft (unsaved/offline edit) over the
    // server content, so restored work survives a refetch / reload.
    const pending = peekDraft(node.id)
    setDraft(pending ? pending.content : node.content)
  }, [node.content, editing])

  // Mirror unsaved edits to local storage (so a failed save / app kill /
  // navigation can't lose them); cleared by confirmSaved once the server
  // acknowledges. A leftover draft on mount is re-sent.
  useEffect(() => {
    if (draft !== node.content) persistDraft(node.id, draft, title)
  }, [draft, node.content, node.id, title])

  useEffect(() => {
    const pending = peekDraft(node.id)
    if (pending && pending.content !== node.content) {
      patch.mutate({ id: node.id, title, content: pending.content })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // When this row becomes the focused one, mount/focus the textarea and
  // place the cursor at the end (default) — or at a specific offset if the
  // parent queued one (e.g. caret-at-0 for the new block produced by an
  // Enter-mid-line split). Re-runs every time `editing` flips to true.
  useEffect(() => {
    if (!editing) return
    const el = taRef.current
    if (!el) return
    // Whatever was typed while the keyboard was held for this row's
    // creation (lib/keyboardBridge) goes in at the caret. Taken before
    // focus(), which ends the hold.
    const held = takeHeldText()
    el.focus()
    const pending = pendingCaretRef.current.get(node.id)
    if (held) {
      const at = pending ?? el.value.length
      pendingCaretRef.current.delete(node.id)
      const nl = held.indexOf('\n')
      if (nl !== -1) {
        // Enter was pressed during the hold too: split here again. The
        // rest of what was typed goes back in the holder for the next new
        // line, which splits again at its own Enter, if there was one.
        const before = el.value.slice(0, at) + held.slice(0, nl)
        const after = el.value.slice(at)
        el.value = before
        setDraft(before)
        onEnter(node, before, after, held.slice(nl + 1))
        return
      }
      const next = el.value.slice(0, at) + held + el.value.slice(at)
      el.value = next
      setDraft(next)
      el.setSelectionRange(at + held.length, at + held.length)
    } else if (pending !== undefined) {
      el.setSelectionRange(pending, pending)
      pendingCaretRef.current.delete(node.id)
    } else {
      const len = el.value.length
      el.setSelectionRange(len, len)
    }
    // Auto-grow on first paint.
    el.style.height = 'auto'
    el.style.height = `${el.scrollHeight}px`
  }, [editing])

  // Debounced save while typing.
  useEffect(() => {
    if (!editing) return
    if (draft === node.content) return
    const t = setTimeout(() => {
      patch.mutate({ id: node.id, title, content: draft })
    }, SAVE_DEBOUNCE_MS)
    return () => clearTimeout(t)
  }, [draft, editing, node.id, node.content, patch, title])

  // iOS Safari with predictive text fires keydown with key="Process" /
  // keyCode=229 instead of "Enter", so the keydown branch below misses
  // the soft-keyboard return key. The native `beforeinput` event fires
  // reliably with inputType="insertLineBreak" in that case — intercept
  // it here and treat as a new-block command. Stays compatible with
  // hardware-keyboard Enter, which keydown still preventDefaults first.
  const draftRef = useRef(draft)
  const popoverRef = useRef(popover)
  // Track the latest server-side content so the flush-on-leave effect
  // below can decide whether to save without depending on node.content
  // directly (which would make the effect re-run on every refetch).
  const nodeContentRef = useRef(node.content)
  useEffect(() => { draftRef.current = draft }, [draft])
  useEffect(() => { popoverRef.current = popover }, [popover])
  useEffect(() => { nodeContentRef.current = node.content }, [node.content])

  // Flush any unsaved draft when this row leaves edit mode. The debounce
  // effect above gets its timer cancelled when `editing` flips to false
  // (cleanup fires before the new effect bails), so without this hop the
  // last <500ms of keystrokes are silently dropped if the user navigates
  // away via arrow keys, indent/outdent buttons, or any other path that
  // shifts focusId without first triggering the textarea's onBlur.
  //
  // Deps deliberately omit `patch` and `title`: useMutation returns a
  // fresh object on every state transition, so including `patch` would
  // re-fire this effect each time a mutation went pending→success and,
  // when draftRef still differed from nodeContentRef (refetch in flight),
  // dispatch another mutation — looping until the refetch landed and
  // blanking the wiki page while the in-flight saves piled up. patch.mutate
  // is stable across renders and title is fixed for this BlockRow's
  // lifetime, so reading them via closure is safe.
  useEffect(() => {
    if (editing) return
    const d = draftRef.current
    if (d === nodeContentRef.current) return
    patch.mutate({ id: node.id, title, content: d })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editing, node.id])
  useEffect(() => {
    if (!editing) return
    const el = taRef.current
    if (!el) return
    const handler = (e: Event) => {
      const ie = e as InputEvent
      if (ie.inputType !== 'insertLineBreak') return
      // Always swallow the textarea's default newline — when the
      // wikilink popover is open we let it pick the suggestion via its
      // own keydown listener; otherwise we split the line at the caret.
      e.preventDefault()
      if (popoverRef.current) return
      const d = draftRef.current
      const caret = el.selectionStart ?? d.length
      const before = d.slice(0, caret)
      const after = d.slice(caret)
      // Reflect the truncation locally so the row doesn't flash with the
      // pre-split text while the patch is in flight.
      if (before !== d) setDraft(before)
      onEnter(node, before, after)
    }
    el.addEventListener('beforeinput', handler)
    return () => el.removeEventListener('beforeinput', handler)
  }, [editing, node, patch, title, onEnter])

  return (
    <div>
      <div className="group flex items-start gap-2 px-1 py-1 hover:bg-neutral-50 dark:hover:bg-neutral-800/50 rounded">
        {/* Daily notes, desktop only, and outside the edit/read switch
            below, so the row keeps its shape when it opens for editing.
            Indent comes after it, so the times line up in one column at
            every depth. */}
        {showTimes && <BlockTime iso={node.created_at} />}
        {depth > 0 && <span aria-hidden className="shrink-0" style={{ width: `calc(${depth * 1.25}rem - 0.5rem)` }} />}
        <BlockBullet timed={showTimes} />
        <div className="flex-1 min-w-0">
          {editing ? (
            <>
              <textarea
                ref={(el) => {
                  taRef.current = el
                  if (el) inputRefs.current.set(node.id, el)
                  else inputRefs.current.delete(node.id)
                }}
                value={draft}
                rows={1}
                onChange={(e) => {
                  setDraft(e.target.value)
                  e.target.style.height = 'auto'
                  e.target.style.height = `${e.target.scrollHeight}px`
                  setPopoverIfChanged(detectPopover(e.target, popoverRef.current))
                }}
                onKeyUp={(e) => {
                  // KeyUp catches caret moves that onChange/onSelect miss.
                  setPopoverIfChanged(detectPopover(e.currentTarget, popoverRef.current))
                }}
                onClick={(e) => setPopoverIfChanged(detectPopover(e.currentTarget, popoverRef.current))}
                onSelect={(e) => setPopoverIfChanged(detectPopover(e.currentTarget, popoverRef.current))}
                onBlur={() => {
                  // Handing the keyboard on after Enter or Backspace: the
                  // caller saves the split itself, and this closure's draft
                  // still holds the text from before the split.
                  if (handoffRef.current === node.id) return
                  onBlur(node.id)
                  setPopover(null)
                  if (draft !== node.content) {
                    patch.mutate({ id: node.id, title, content: draft })
                  }
                }}
                onPaste={async (e) => {
                  // If the clipboard carries an image (screenshot, copied
                  // file, etc.), intercept the paste, upload to the
                  // backend, and splice a markdown image reference into
                  // the block at the caret. Text pastes fall through to
                  // the default handler.
                  const items = Array.from(e.clipboardData?.items || [])
                  const imageItem = items.find(it => it.type.startsWith('image/'))
                  if (!imageItem) return
                  const file = imageItem.getAsFile()
                  if (!file) return
                  e.preventDefault()
                  const ta = e.currentTarget
                  const start = ta.selectionStart
                  const end = ta.selectionEnd
                  const placeholder = '![uploading…]()'
                  const before = draft.slice(0, start)
                  const after = draft.slice(end)
                  setDraft(before + placeholder + after)
                  try {
                    const fd = new FormData()
                    fd.append('file', file, file.name || 'pasted-image')
                    const r = await fetch('/api/wiki/images', {
                      method: 'POST',
                      credentials: 'include',
                      body: fd,
                    })
                    if (!r.ok) throw new Error(`upload failed: ${r.status}`)
                    const { url } = await r.json()
                    const insert = `![](${url})`
                    setDraft(prev => prev.replace(placeholder, insert))
                  } catch (err) {
                    console.error('[wiki paste] image upload failed', err)
                    setDraft(prev => prev.replace(placeholder, ''))
                  }
                }}
                onKeyDown={(e) => {
                  // Cmd/Ctrl-B/I: toggle bold/italic markers around the
                  // selection.
                  if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey) {
                    const mark = FORMAT_KEYS[e.key.toLowerCase()]
                    if (mark) {
                      e.preventDefault()
                      toggleFormat(e.currentTarget, mark, setDraft)
                      return
                    }
                  }
                  // Cmd/Ctrl-K: force-open a popover with the current
                  // partial query. Diagnostic for users where the auto
                  // detection never fires.
                  if ((e.metaKey || e.ctrlKey) && e.key === 'k') {
                    e.preventDefault()
                    const ta = e.currentTarget
                    const rect = ta.getBoundingClientRect()
                    setPopover({
                      query: '',
                      start: ta.selectionStart,
                      end: ta.selectionStart,
                      anchor: { left: rect.left, top: rect.top + 24 },
                    })
                    console.debug('[wiki autocomplete] forced popover open via ⌘K')
                    return
                  }
                  // The popover swallows ArrowUp/Down/Enter/Tab/Escape via
                  // a capture-phase listener — but only when it's actually
                  // open. Read from the ref as well as state so we still
                  // bail correctly if React hasn't yet committed the most
                  // recent popover update (or if state's stale closure
                  // shows null while the popover is visibly open).
                  if ((popover || popoverRef.current)
                      && (e.key === 'ArrowUp' || e.key === 'ArrowDown'
                       || e.key === 'Enter' || e.key === 'Tab'
                       || e.key === 'Escape')) {
                    return
                  }
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault()
                    const ta = e.currentTarget
                    const caret = ta.selectionStart
                    const before = draft.slice(0, caret)
                    const after = draft.slice(caret)
                    // Snap the local view to the truncated half so the row
                    // doesn't briefly show the pre-split content.
                    if (before !== draft) setDraft(before)
                    onEnter(node, before, after)
                  } else if (e.key === 'Tab' && !e.shiftKey) {
                    e.preventDefault()
                    onIndent(node, draft !== node.content ? draft : undefined)
                  } else if (e.key === 'Tab' && e.shiftKey) {
                    e.preventDefault()
                    onOutdent(node, draft !== node.content ? draft : undefined)
                  } else if (e.key === 'Backspace' && draft === '' && node.children.length === 0) {
                    e.preventDefault()
                    onDelete(node)
                  } else if (e.key === 'ArrowUp') {
                    const ta = e.currentTarget
                    if (ta.selectionStart === 0 && ta.selectionEnd === 0) {
                      e.preventDefault()
                      moveFocus(node, -1)
                    }
                  } else if (e.key === 'ArrowDown') {
                    const ta = e.currentTarget
                    if (ta.selectionStart === ta.value.length && ta.selectionEnd === ta.value.length) {
                      e.preventDefault()
                      moveFocus(node, 1)
                    }
                  }
                }}
                // 16px on a phone, and it has to stay 16px: iOS zooms the
                // whole page into any field it focuses below that, and there
                // is no `maximum-scale` in the viewport tag to stop it (nor
                // should there be — that would kill pinch-zoom).
                //
                // The reading view below matches this exactly, at every
                // width. It used to be 14px on a phone, which made a tapped
                // bullet jump 2px as it opened — and the note here called
                // that an unavoidable trade against the zoom. It was not:
                // only the FIELD has to clear 16px. Nothing stopped the
                // rendered row from being 16px too.
                className="prose-body w-full bg-transparent text-base sm:text-[15px] text-neutral-900 dark:text-neutral-100 placeholder-neutral-400 outline-none resize-none no-focus-ring"
                placeholder={props.emptyPlaceholder ?? 'Write something… [[Page]] for links'}
              />
              {/* Mobile-only indent/outdent buttons. Phones don't have a
                  Tab key, so without these you can't nest a bullet.
                  preventDefault on pointerdown keeps the textarea
                  focused (no blur → no save trigger, keyboard stays). */}
              <div className="sm:hidden mt-1 flex items-center gap-2 text-neutral-500 dark:text-neutral-400">
                <button
                  type="button"
                  aria-label="Outdent"
                  onMouseDown={(e) => e.preventDefault()}
                  onTouchStart={(e) => e.preventDefault()}
                  onClick={() => onOutdent(node, draft !== node.content ? draft : undefined)}
                  className="px-2 py-1 rounded border border-neutral-300 dark:border-neutral-600 text-sm leading-none active:bg-neutral-100 dark:active:bg-neutral-700"
                >
                  ←
                </button>
                <button
                  type="button"
                  aria-label="Indent"
                  onMouseDown={(e) => e.preventDefault()}
                  onTouchStart={(e) => e.preventDefault()}
                  onClick={() => onIndent(node, draft !== node.content ? draft : undefined)}
                  className="px-2 py-1 rounded border border-neutral-300 dark:border-neutral-600 text-sm leading-none active:bg-neutral-100 dark:active:bg-neutral-700"
                >
                  →
                </button>
              </div>
              {popover && (
                <WikilinkPopover
                  query={popover.query}
                  anchor={popover.anchor}
                  onPick={(s) => {
                    const before = draft.slice(0, popover.start - 2) // strip "[["
                    const after = draft.slice(popover.end)
                    // If user already typed `]]`, don't double-close.
                    const closing = after.startsWith(']]') ? '' : ']]'
                    const next = `${before}[[${s.insert}${closing}${after.startsWith(']]') ? '' : ''}`
                    const insertedTo = (before + '[[' + s.insert + ']]').length
                    setDraft(next)
                    setPopover(null)
                    // Restore cursor + auto-grow on next paint.
                    requestAnimationFrame(() => {
                      const ta = taRef.current
                      if (!ta) return
                      ta.value = next
                      ta.style.height = 'auto'
                      ta.style.height = `${ta.scrollHeight}px`
                      ta.focus()
                      ta.setSelectionRange(insertedTo, insertedTo)
                    })
                    patch.mutate({ id: node.id, title, content: next })
                  }}
                  onClose={() => setPopover(null)}
                />
              )}
            </>
          ) : (
            <div
              onClick={() => onFocus(node.id)}
              // Must match the textarea above character for character, or
              // the row resizes under the finger that tapped it. That means
              // the textarea's 16px floor sets this too, even though nothing
              // is focused here for iOS to zoom.
              className="prose-body text-base sm:text-[15px] text-neutral-900 dark:text-neutral-100 cursor-text min-h-[1.6em]"
            >
              {draft.trim()
                ? <RenderedBlockContent content={draft} embeds />
                : <span className="text-neutral-400">{props.emptyPlaceholder ?? 'Click to write…'}</span>}
            </div>
          )}
        </div>
      </div>
      {node.children.map(c => (
        <BlockRow {...props} key={c.id} node={c} depth={depth + 1} emptyPlaceholder={undefined} />
      ))}
    </div>
  )
}, areBlockRowPropsEqual)

// Inline formatting, as plain markdown.
type FormatMark = { open: string; close: string }
const BOLD: FormatMark = { open: '**', close: '**' }
const ITALIC: FormatMark = { open: '*', close: '*' }
const FORMAT_KEYS: Record<string, FormatMark> = { b: BOLD, i: ITALIC }

const leadingStars = (s: string) => s.length - s.replace(/^\*+/, '').length
const trailingStars = (s: string) => s.length - s.replace(/\*+$/, '').length

/** Is `left`/`right` the edge of a span carrying `mark`? Bold and italic
 *  share `*`, so they're told apart by the run length: `***x***` is both,
 *  `**x**` only bold, `*x*` only italic. */
function hasMark(left: string, right: string, mark: FormatMark): boolean {
  const run = Math.min(trailingStars(left), leadingStars(right))
  return mark === BOLD ? run >= 2 : run % 2 === 1
}

/** Wrap the selection in `mark`, or unwrap it if it's already carrying it
 *  (markers just outside the selection, or included in it). Goes through
 *  execCommand so the edit lands on the native undo stack. */
function toggleFormat(
  ta: HTMLTextAreaElement,
  mark: FormatMark,
  setDraft: (v: string) => void,
) {
  const value = ta.value
  const s = ta.selectionStart
  const e = ta.selectionEnd
  const sel = value.slice(s, e)
  const { open, close } = mark

  let from: number, to: number, text: string, selStart: number, selEnd: number
  if (hasMark(value.slice(0, s), value.slice(e), mark)) {
    from = s - open.length; to = e + close.length; text = sel
    selStart = from; selEnd = from + sel.length
  } else if (sel.length >= open.length + close.length
             && sel.startsWith(open) && sel.endsWith(close)
             && hasMark(sel.slice(0, open.length), sel.slice(-close.length), mark)) {
    from = s; to = e; text = sel.slice(open.length, sel.length - close.length)
    selStart = s; selEnd = s + text.length
  } else {
    // `** word**` doesn't parse as bold — keep the selection's edge
    // whitespace outside the markers.
    const lead = sel.length - sel.trimStart().length
    const core = sel.trim()
    from = s + lead; to = from + core.length; text = open + core + close
    selStart = from + open.length; selEnd = selStart + core.length
  }

  ta.focus()
  ta.setSelectionRange(from, to)
  // insertText fires `input`, so onChange picks up the new draft. An
  // empty replacement is a no-op for execCommand; that's only reachable
  // unwrapping an empty span, which the fallback handles.
  const ok = text !== '' && document.execCommand('insertText', false, text)
  if (!ok) {
    const next = value.slice(0, from) + text + value.slice(to)
    ta.value = next
    setDraft(next)
  }
  ta.setSelectionRange(selStart, selEnd)
}

/** Inspect the textarea: if the caret is inside an open `[[…` token (with no
 *  closing `]]` between the brackets and the caret, and no newline), return
 *  the in-progress query and a viewport-anchored caret position so the
 *  popover can render below it. */
function detectPopover(ta: HTMLTextAreaElement, prev?: PopoverState | null): PopoverState | null {
  const caret = ta.selectionStart
  if (caret !== ta.selectionEnd) return null
  const value = ta.value
  if (!value.includes('[[')) return null
  // Walk backwards from caret looking for `[[`. Bail on `]]` or newline.
  for (let i = caret; i >= 1; i--) {
    if (i < value.length && value[i] === '\n') break
    if (value[i - 1] === ']' && value[i] === ']') return null
    if (value[i - 1] === '[' && value[i] === '[') {
      const start = i + 1 // first char inside [[
      const query = value.slice(start, caret)
      if (/[\n]/.test(query) || query.length > 100) return null
      // Reuse the cached anchor while still inside the same `[[` token to avoid
      // forcing getComputedStyle + DOM mirror reflow on every typed character.
      const anchor = prev && prev.start === start ? prev.anchor : caretViewportAnchor(ta)
      return {
        start,
        end: caret,
        query,
        anchor,
      }
    }
  }
  return null
}

/** Approximate the caret's viewport coordinates by mirroring the textarea's
 *  styles into an off-screen <div>, slicing the text to the caret, and
 *  reading the offsetTop/Left of a sentinel span. */
function caretViewportAnchor(ta: HTMLTextAreaElement): { left: number; top: number } {
  const rect = ta.getBoundingClientRect()
  const mirror = document.createElement('div')
  const cs = window.getComputedStyle(ta)
  const props: (keyof CSSStyleDeclaration)[] = [
    'boxSizing', 'width', 'fontFamily', 'fontSize', 'fontWeight', 'fontStyle',
    'letterSpacing', 'textTransform', 'lineHeight', 'paddingTop', 'paddingRight',
    'paddingBottom', 'paddingLeft', 'borderTopWidth', 'borderRightWidth',
    'borderBottomWidth', 'borderLeftWidth', 'whiteSpace', 'wordSpacing', 'wordWrap',
  ]
  props.forEach(p => { (mirror.style as any)[p] = cs[p as any] as any })
  Object.assign(mirror.style, {
    position: 'absolute', left: '-9999px', top: '0', visibility: 'hidden',
    overflow: 'hidden', whiteSpace: 'pre-wrap', wordWrap: 'break-word',
  } as CSSStyleDeclaration)
  const before = ta.value.substring(0, ta.selectionStart)
  mirror.textContent = before
  const span = document.createElement('span')
  span.textContent = '\u200b'
  mirror.appendChild(span)
  document.body.appendChild(mirror)
  const top = rect.top + span.offsetTop - ta.scrollTop
  const left = rect.left + span.offsetLeft - ta.scrollLeft
  document.body.removeChild(mirror)
  return { left, top }
}

// Pre-process the block source so [[wikilinks]] survive markdown parsing
// (we map them to a custom URL scheme our `a` component recognises) and
// bare http(s) URLs auto-link via markdown's <…> autolink syntax.
const TYPED_PREFIX_RE_BLOCK = /^(book|song|album|artist|supp|metric|gene|exercise|workout):/i
const WIKILINK_RE_BLOCK = /\[\[([^\[\]\n]{1,500})\]\]/g
const BARE_URL_RE = /(?<![\w<(])((?:https?|ftp):\/\/[^\s)<>]+)(?![\w>)])/g

export function preprocessBlock(md: string): string {
  let out = md.replace(WIKILINK_RE_BLOCK, (_full, target: string) => {
    const t = target.trim()
    if (TYPED_PREFIX_RE_BLOCK.test(t)) {
      return `[${t}](wiki-typed:${encodeURIComponent(t)})`
    }
    return `[${t}](/wiki/${encodeURIComponent(t)})`
  })
  // Wrap bare URLs in <…> so react-markdown auto-links without GFM.
  out = out.replace(BARE_URL_RE, '<$1>')
  return out
}

function OutlinerWikiLink({ href, children }: { href: string; children: ReactNode }) {
  const qc = useQueryClient()
  const rawTarget = href.startsWith('/wiki/') && !href.startsWith('/wiki/graph')
    ? href.slice('/wiki/'.length)
    : ''
  let targetTitle = ''
  if (rawTarget) {
    try { targetTitle = decodeURIComponent(rawTarget) } catch { targetTitle = rawTarget }
  }
  return (
    <Link
      to={href}
      onClick={(e) => e.stopPropagation()}
      onMouseEnter={targetTitle ? () => schedulePrefetchWikiPage(qc, targetTitle) : undefined}
      onMouseLeave={targetTitle ? cancelScheduledPrefetch : undefined}
      onFocus={targetTitle ? () => prefetchWikiPage(qc, targetTitle) : undefined}
      className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid"
    >
      {children}
    </Link>
  )
}

/** Outside the component, and it has to stay there. ReactMarkdown uses these
 *  as element types, so a new function on each render makes React remount the
 *  element and everything under it. AuthedImage starts empty on mount and
 *  fetches its bytes again, so every picture on the page blinked each time
 *  focus moved to another row, which is what Enter does (HUD-465). */
const BLOCK_MARKDOWN: Components = {
  // Blocks render inline; collapse paragraphs to spans so multiple
  // text runs sit on one visual line.
  p: ({ children }) => <span>{children}</span>,
  a: ({ href, children }) => {
    if (href?.startsWith('wiki-typed:')) {
      const raw = wikiTypedTarget(href)
      if (raw === null) return <span>{children}</span>
      return (
        <WikiLink
          raw={raw}
          onClick={(e) => e.stopPropagation()}
        />
      )
    }
    if (href?.startsWith('/wiki/')) {
      return <OutlinerWikiLink href={href}>{children}</OutlinerWikiLink>
    }
    return (
      <a
        href={href}
        target="_blank"
        rel="noopener noreferrer"
        onClick={(e) => e.stopPropagation()}
        className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid break-all"
      >
        {children}
      </a>
    )
  },
  code: ({ children }) => (
    <code className="px-1 py-0.5 rounded text-[0.85em] bg-neutral-100 dark:bg-neutral-700 font-mono">
      {children}
    </code>
  ),
  // Pasted screenshots, capped to the column width so they don't blow
  // out the page. Fetched through WikiImage rather than linked: the
  // route needs a session, and it wasn't even absolutised for native
  // before, so this had been broken in the iOS app all along.
  img: ({ src, alt }) => (
    src ? (
      <WikiImage
        src={src}
        alt={alt || ''}
        className="my-2 max-w-full rounded border border-neutral-200 dark:border-neutral-800"
      />
    ) : null
  ),
}

/** Render a block's content as inline markdown — bold/italic/code +
 *  [[wikilinks]] (entity chips or page links) + auto-linked URLs. */
export const RenderedBlockContent = memo(function RenderedBlockContent({ content, embeds = false }: {
  content: string
  /** A block that is only a YouTube or Google Docs link shows the video or
   *  document (HUD-562). Off for collection cells, where a frame would
   *  swallow the click that edits the cell. */
  embeds?: boolean
}) {
  const processed = useMemo(() => preprocessBlock(content), [content])
  const embed = embeds ? standaloneEmbed(content) : null
  if (embed) return <WikiEmbed embed={embed} href={content.trim().replace(/^<|>$/g, '')} />
  return (
    <ReactMarkdown
      // Allows our wiki-typed: scheme; drops javascript: and the like.
      urlTransform={safeUrlTransform}
      components={BLOCK_MARKDOWN}
    >
      {processed}
    </ReactMarkdown>
  )
})
