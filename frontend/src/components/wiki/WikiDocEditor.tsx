import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { InputRule, Node, mergeAttributes, type Editor } from '@tiptap/core'
import { EditorContent, NodeViewWrapper, ReactNodeViewRenderer, useEditor, type NodeViewProps } from '@tiptap/react'
import StarterKit from '@tiptap/starter-kit'
import LinkMark from '@tiptap/extension-link'
import Placeholder from '@tiptap/extension-placeholder'
import { Markdown } from 'tiptap-markdown'
import type MarkdownIt from 'markdown-it'
import { WikiLink } from './WikiLink'
import { WikiImage } from './WikiImage'
import { WikiEmbed } from './WikiEmbed'
import { escapeEmbedUrl, isBareLinkText, parseEmbed } from '../../lib/embeds'
import { WikilinkPopover } from './WikilinkPopover'
import { prefetchWikiPage, schedulePrefetchWikiPage, cancelScheduledPrefetch } from '../../hooks/useWiki'

/**
 * A markdown wiki page, edited in place. What you see is the rendered page;
 * there's no separate edit mode and no save button. Changes save on a short
 * debounce and on blur, the same as the outliner.
 *
 * Storage stays markdown. Two things the stock tiptap-markdown setup would
 * have broken, and why there are custom nodes below:
 *
 * - `[[wikilinks]]`. Plain text runs through prosemirror-markdown's escaper,
 *   which writes `[[Page]]` back as `\[\[Page\]\]` — every link on the page
 *   gone on the first save. They're an inline atom node here instead, parsed
 *   by a markdown-it rule and written back verbatim.
 * - Images. StarterKit has no image node, so a pasted screenshot (or one
 *   carried over when an outline page is flattened to markdown) would be
 *   dropped silently on save.
 *
 * And one that isn't stock at all: a bare YouTube or Google Docs link shows
 * the video or document (HUD-562). Stored as the bare URL, so the markdown
 * is the same as before and a page opened anywhere else still has the link.
 */

const SAVE_DEBOUNCE_MS = 600
const TYPED_PREFIX_RE = /^(book|song|album|artist|supp|metric|gene|exercise|workout):/i

// ─── [[wikilink]] node ────────────────────────────────────────────

function WikilinkView({ node }: NodeViewProps) {
  const qc = useQueryClient()
  const target: string = node.attrs.target
  return (
    <NodeViewWrapper as="span" contentEditable={false} className="wikilink-node">
      {TYPED_PREFIX_RE.test(target)
        ? <WikiLink raw={target} />
        : <Link to={`/wiki/${encodeURIComponent(target)}`}
            onMouseEnter={() => schedulePrefetchWikiPage(qc, target)}
            onMouseLeave={cancelScheduledPrefetch}
            onFocus={() => prefetchWikiPage(qc, target)}
            className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid">
            {target}
          </Link>}
    </NodeViewWrapper>
  )
}

/** markdown-it rule: `[[target]]` → one token, rendered as a span the node
 *  parses back. Runs before the link rule, which would otherwise read the
 *  inner `[target]` as a reference link with no definition. */
function wikilinkPlugin(md: MarkdownIt) {
  md.inline.ruler.before('link', 'wikilink', (state, silent) => {
    const src = state.src.slice(state.pos)
    const m = /^\[\[([^[\]\n]{1,500})\]\]/.exec(src)
    if (!m) return false
    if (!silent) {
      const tok = state.push('wikilink', '', 0)
      tok.content = m[1].trim()
    }
    state.pos += m[0].length
    return true
  })
  md.renderer.rules.wikilink = (tokens, idx) =>
    `<span data-wikilink="${md.utils.escapeHtml(tokens[idx].content)}"></span>`
}

export const WikilinkNode = Node.create({
  name: 'wikilink',
  group: 'inline',
  inline: true,
  atom: true,
  selectable: true,
  addAttributes() {
    return { target: { default: '' } }
  },
  parseHTML() {
    return [{ tag: 'span[data-wikilink]', getAttrs: el => ({ target: (el as HTMLElement).dataset.wikilink ?? '' }) }]
  },
  renderHTML({ node, HTMLAttributes }) {
    return ['span', mergeAttributes(HTMLAttributes, { 'data-wikilink': node.attrs.target }), `[[${node.attrs.target}]]`]
  },
  renderText({ node }) {
    return `[[${node.attrs.target}]]`
  },
  addNodeView() {
    return ReactNodeViewRenderer(WikilinkView)
  },
  // Typing the closing `]]` turns `[[Page]]` into a link without the popover.
  // Not tiptap's nodeInputRule: given a capture group, that replaces only the
  // group, which left the brackets standing as text around the new link.
  addInputRules() {
    const type = this.type
    return [new InputRule({
      find: /\[\[([^[\]\n]{1,500})\]\]$/,
      handler: ({ state, range, match }) => {
        state.tr.replaceWith(range.from, range.to, type.create({ target: match[1].trim() }))
      },
    })]
  },
  addStorage() {
    return {
      markdown: {
        serialize(state: { write: (s: string) => void }, node: { attrs: { target: string } }) {
          state.write(`[[${node.attrs.target}]]`)
        },
        parse: {
          setup(md: MarkdownIt & { __wikilink?: boolean }) {
            // setup runs on every parse; register the rule once.
            if (md.__wikilink) return
            md.__wikilink = true
            wikilinkPlugin(md)
          },
        },
      },
    }
  },
})

// ─── Image node ───────────────────────────────────────────────────

function ImageView({ node, selected }: NodeViewProps) {
  return (
    <NodeViewWrapper as="span" contentEditable={false}
      className={`block my-2 ${selected ? 'outline outline-2 outline-neutral-900 dark:outline-white rounded' : ''}`}>
      {node.attrs.src
        ? <WikiImage src={node.attrs.src} alt={node.attrs.alt ?? ''}
            className="max-w-full rounded border border-neutral-200 dark:border-neutral-800" />
        : <span className="text-xs text-neutral-400">Uploading image…</span>}
    </NodeViewWrapper>
  )
}

// Named `image` so tiptap-markdown serializes it with its stock `![alt](src)`.
const ImageNode = Node.create({
  name: 'image',
  group: 'inline',
  inline: true,
  atom: true,
  draggable: true,
  addAttributes() {
    return { src: { default: null }, alt: { default: null }, title: { default: null } }
  },
  parseHTML() {
    return [{ tag: 'img[src]' }]
  },
  renderHTML({ HTMLAttributes }) {
    return ['img', HTMLAttributes]
  },
  addNodeView() {
    return ReactNodeViewRenderer(ImageView)
  },
})

// ─── Embed node (HUD-562) ─────────────────────────────────────────

function EmbedView({ node, editor, deleteNode, selected }: NodeViewProps) {
  const src: string = node.attrs.src
  const embed = parseEmbed(src)
  return (
    <NodeViewWrapper as="span" contentEditable={false}
      className={`block ${selected ? 'outline outline-2 outline-neutral-900 dark:outline-white rounded' : ''}`}>
      {embed
        ? <WikiEmbed embed={embed} href={src} onRemove={editor.isEditable ? deleteNode : undefined} />
        : <span>{src}</span>}
    </NodeViewWrapper>
  )
}

/** Typed URL + space. Autolink would make it a plain link otherwise. */
const EMBED_TYPED_RE = /(https:\/\/(?:(?:www\.|m\.)?youtube\.com|youtu\.be|(?:www\.)?youtube-nocookie\.com|docs\.google\.com\/(?:presentation|document|spreadsheets))\/[^\s<>)]+)\s$/

/** The link is its paragraph's or list item's only content. */
function aloneInLine(a: HTMLElement): boolean {
  const parent = a.parentElement
  if (!parent || !['P', 'LI'].includes(parent.tagName)) return false
  return Array.from(parent.childNodes).every((n) => n === a || (n.nodeType === 3 && !(n.textContent ?? '').trim()))
}

const EmbedNode = Node.create({
  name: 'embed',
  group: 'inline',
  inline: true,
  atom: true,
  selectable: true,
  priority: 1100,
  addAttributes() {
    return { src: { default: '' } }
  },
  parseHTML() {
    // The stored `<url>` (or a bare URL, via linkify) comes back as
    // `<a href=u>u</a>`. It embeds only alone on its line: a link with words
    // of its own, or one inside a sentence, stays a link.
    return [{
      tag: 'a[href]',
      priority: 1100,
      getAttrs: (el) => {
        const a = el as HTMLAnchorElement
        const href = (a.getAttribute('href') ?? '').trim()
        if (!parseEmbed(href) || !isBareLinkText(href, a.textContent ?? '')) return false
        if (!aloneInLine(a)) return false
        return { src: href }
      },
    }]
  },
  renderHTML({ node }) {
    return ['a', { href: node.attrs.src }, node.attrs.src]
  },
  addNodeView() {
    return ReactNodeViewRenderer(EmbedView)
  },
  addInputRules() {
    const type = this.type
    return [new InputRule({
      find: EMBED_TYPED_RE,
      handler: ({ state, range, match }) => {
        // Only a link typed on an otherwise empty line; in a sentence it
        // stays a link.
        const url = match[1]
        const $at = state.doc.resolve(range.from)
        if (!parseEmbed(url) || $at.parent.type.name !== 'paragraph') return null
        if (range.from !== $at.start() || range.to !== $at.end()) return null
        state.tr.replaceWith(range.from, range.to, type.create({ src: url }))
      },
    })]
  },
  addStorage() {
    return {
      markdown: {
        serialize(state: { write: (s: string) => void }, node: { attrs: { src: string } }) {
          // Angle brackets end the URL, so text typed straight after it isn't
          // read back as part of the address; the characters that could end
          // it early or read as markdown are escaped (ids never use them).
          state.write(`<${escapeEmbedUrl(node.attrs.src)}>`)
        },
      },
    }
  },
})

// ─── Editor ───────────────────────────────────────────────────────

export interface PopoverState {
  query: string
  from: number
  anchor: { left: number; top: number }
}

/** If the caret sits after an unclosed `[[` in the current paragraph,
 *  return what's been typed since and where the `[[` starts. */
export function detectPopover(editor: Editor): PopoverState | null {
  const { state, view } = editor
  const { from, empty, $from } = state.selection
  if (!empty || !$from.parent.isTextblock) return null
  const before = $from.parent.textBetween(0, $from.parentOffset, undefined, '￼')
  const open = before.lastIndexOf('[[')
  if (open < 0) return null
  const query = before.slice(open + 2)
  if (query.includes(']]') || query.includes('￼') || query.length > 100) return null
  const coords = view.coordsAtPos(from)
  return { query, from: from - query.length - 2, anchor: { left: coords.left, top: coords.top } }
}

async function uploadImage(file: File): Promise<string> {
  const fd = new FormData()
  fd.append('file', file, file.name || 'pasted-image')
  const r = await fetch('/api/wiki/images', { method: 'POST', credentials: 'include', body: fd })
  if (!r.ok) throw new Error(`upload failed: ${r.status}`)
  return (await r.json()).url
}

function samePopover(a: PopoverState | null, b: PopoverState | null): boolean {
  if (a === b) return true
  if (!a || !b) return false
  return (
    a.query === b.query &&
    a.from === b.from &&
    a.anchor.left === b.anchor.left &&
    a.anchor.top === b.anchor.top
  )
}

const DOC_EDITOR_EXTENSIONS = [
  StarterKit,
  LinkMark.configure({
    // Clicking a link puts the caret in it, like any other text; ⌘-click
    // follows it (handleClick below).
    openOnClick: false,
    autolink: true,
    HTMLAttributes: { rel: 'noopener noreferrer', target: '_blank' },
  }),
  Placeholder.configure({ placeholder: 'Write something… [[Page]] for links' }),
  WikilinkNode,
  ImageNode,
  Markdown.configure({ html: false, tightLists: true, breaks: false, linkify: true }),
]
const DOC_EDITOR_EXTENSIONS_WITH_EMBEDS = [...DOC_EDITOR_EXTENSIONS, EmbedNode]

export function WikiDocEditor({ initial, onSave, embeds = true }: {
  /** The page's markdown when it was opened. Server updates after that are
   *  ignored: the open editor is the source of truth until it's left. */
  initial: string
  /** Called with the whole page as markdown, only after an edit. */
  onSave: (markdown: string) => void
  /** Bare YouTube and Google Docs links show the video or document
   *  (HUD-562). Off where the AI writes on its own (AI notes): a frame loads
   *  with no click, and an id the AI was steered into choosing would tell
   *  its owner the page was opened. */
  embeds?: boolean
}) {
  const [popover, setPopover] = useState<PopoverState | null>(null)
  const popoverRef = useRef(popover)
  popoverRef.current = popover
  const setPopoverIfChanged = (next: PopoverState | null) => {
    setPopover((prev) => (samePopover(prev, next) ? prev : next))
  }
  // Set by an edit, cleared by a save. Saving is driven by this rather than
  // by comparing text: the editor re-spells markdown it loads (`*` bullets
  // as `-`, trailing-space line breaks as `\`), so "differs from what was
  // stored" is true of a page nobody has touched, and comparing that way made
  // merely opening a page and leaving it write it back.
  const dirtyRef = useRef(false)
  const timerRef = useRef<ReturnType<typeof setTimeout>>()
  const onSaveRef = useRef(onSave)
  onSaveRef.current = onSave

  const flush = (editor: Editor | null) => {
    clearTimeout(timerRef.current)
    if (!editor || editor.isDestroyed) return
    if (!dirtyRef.current) return
    dirtyRef.current = false
    onSaveRef.current(editor.storage.markdown.getMarkdown())
  }

  const editor = useEditor({
    extensions: embeds ? DOC_EDITOR_EXTENSIONS_WITH_EMBEDS : DOC_EDITOR_EXTENSIONS,
    content: initial,
    editorProps: {
      attributes: { class: 'wiki-doc prose-body diary-markdown text-neutral-700 dark:text-neutral-200 outline-none no-focus-ring' },
      handleClick(_view, _pos, event) {
        const a = (event.target as HTMLElement).closest('a[href]') as HTMLAnchorElement | null
        if (a && (event.metaKey || event.ctrlKey) && !a.closest('.wikilink-node')) {
          window.open(a.href, '_blank', 'noopener,noreferrer')
          return true
        }
        return false
      },
      // The `[[` popover takes the arrows, Enter, Tab and Escape while it's
      // open (its own capture-phase listener); keep them from the editor.
      handleKeyDown(_view, event) {
        return !!popoverRef.current &&
          ['ArrowUp', 'ArrowDown', 'Enter', 'Tab', 'Escape'].includes(event.key)
      },
      handlePaste(view, event) {
        // A YouTube or Google Docs link pasted on an empty line embeds. Over
        // selected words it names them; anywhere else it's a plain link. All
        // three are done here: tiptap-markdown would otherwise parse the
        // pasted URL as a one-line page, where it is alone on its line.
        const text = (event.clipboardData?.getData('text/plain') ?? '').trim()
        const { schema, selection } = view.state
        if (schema.nodes.embed && text && !/\s/.test(text) && parseEmbed(text)) {
          const $from = selection.$from
          if ($from.parent.type.spec.code || $from.marks().some((m) => m.type.spec.code)) return false
          event.preventDefault()
          const link = schema.marks.link.create({ href: text })
          const emptyLine = selection.empty && $from.parent.type.name === 'paragraph'
            && $from.parent.content.size === 0
          const tr = emptyLine
            ? view.state.tr.replaceSelectionWith(schema.nodes.embed.create({ src: text }))
            : selection.empty
              ? view.state.tr.replaceSelectionWith(schema.text(text, [link]), false)
              : view.state.tr.addMark(selection.from, selection.to, link)
          view.dispatch(tr)
          return true
        }
        const file = Array.from(event.clipboardData?.items ?? [])
          .find(it => it.type.startsWith('image/'))?.getAsFile()
        if (!file) return false
        event.preventDefault()
        const type = view.state.schema.nodes.image
        const placeholder = type.create({ src: null })
        view.dispatch(view.state.tr.replaceSelectionWith(placeholder))
        const findPlaceholder = () => {
          let at = -1
          view.state.doc.descendants((n, pos) => {
            if (at < 0 && n === placeholder) at = pos
            return at < 0
          })
          return at
        }
        uploadImage(file).then(url => {
          const at = findPlaceholder()
          if (at >= 0) view.dispatch(view.state.tr.setNodeMarkup(at, undefined, { src: url, alt: '' }))
        }).catch(err => {
          console.error('[wiki paste] image upload failed', err)
          const at = findPlaceholder()
          if (at >= 0) view.dispatch(view.state.tr.delete(at, at + 1))
        })
        return true
      },
    },
    onUpdate: ({ editor, transaction }) => {
      setPopoverIfChanged(detectPopover(editor))
      if (!transaction.docChanged) return
      dirtyRef.current = true
      clearTimeout(timerRef.current)
      timerRef.current = setTimeout(() => flush(editor), SAVE_DEBOUNCE_MS)
    },
    onSelectionUpdate: ({ editor }) => setPopoverIfChanged(detectPopover(editor)),
    onBlur: ({ editor }) => { flush(editor) },
  })

  // Leaving the page (or the app) mid-debounce still saves.
  useEffect(() => {
    if (!editor) return
    const onHide = () => flush(editor)
    window.addEventListener('pagehide', onHide)
    document.addEventListener('visibilitychange', onHide)
    return () => {
      window.removeEventListener('pagehide', onHide)
      document.removeEventListener('visibilitychange', onHide)
      flush(editor)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editor])

  return (
    <>
      <EditorContent editor={editor} />
      {popover && editor && (
        <WikilinkPopover
          query={popover.query}
          anchor={popover.anchor}
          onPick={s => {
            const to = editor.state.selection.from
            editor.chain().focus()
              .deleteRange({ from: popover.from, to })
              .insertContent([{ type: 'wikilink', attrs: { target: s.insert } }, { type: 'text', text: ' ' }])
              .run()
            setPopover(null)
          }}
          onClose={() => setPopover(null)}
        />
      )}
    </>
  )
}
