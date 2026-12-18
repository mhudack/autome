import { useEffect, useRef, useState } from 'react'
import { type Editor } from '@tiptap/core'
import { EditorContent, useEditor } from '@tiptap/react'
import StarterKit from '@tiptap/starter-kit'
import LinkMark from '@tiptap/extension-link'
import { Markdown } from 'tiptap-markdown'
import { detectPopover, WikilinkNode, type PopoverState } from './WikiDocEditor'
import { WikilinkPopover } from './WikilinkPopover'

/**
 * A table cell's text, edited in place: the same rich text as the wiki page
 * (bold, italic, links, `[[wikilinks]]` with autocomplete), in the cell's
 * own typography. Clicking a cell doesn't swap the text for an input box —
 * the words stay where they were, wrap the same, and the caret lands where
 * you clicked. Stored as markdown, like the page.
 *
 * Keys, spreadsheet-style: Enter saves (Shift+Enter is a line break), Tab /
 * Shift+Tab save and move, Escape puts it back, clicking away saves.
 */
export function CellEditor({ initial, at, className, onSave, onExit }: {
  initial: string
  /** Where the click landed, to put the caret there rather than at the end. */
  at: { x: number; y: number } | null
  className: string
  /** The cell's new markdown — only ever called after a real edit. */
  onSave: (markdown: string) => void
  /** Leave the cell (after saving, if anything changed); `move` is Tab's. */
  onExit: (move?: 1 | -1) => void
}) {
  const [popover, setPopover] = useState<PopoverState | null>(null)
  const popoverRef = useRef(popover)
  popoverRef.current = popover
  const done = useRef(false)
  // Set by an edit. Saving keys off this, not off the text differing: the
  // editor re-spells markdown it loads, so "differs" is true of a cell
  // that was only clicked into (the same trap the page editor had).
  const dirty = useRef(false)
  const focused = useRef(false)
  const saveRef = useRef(onSave)
  saveRef.current = onSave
  const exitRef = useRef(onExit)
  exitRef.current = onExit

  const save = (editor: Editor) => {
    if (!dirty.current || editor.isDestroyed) return
    dirty.current = false
    saveRef.current((editor.storage.markdown.getMarkdown() as string).trim())
  }
  const finish = (editor: Editor, move?: 1 | -1) => {
    if (done.current) return
    done.current = true
    save(editor)
    exitRef.current(move)
  }

  const editor = useEditor({
    extensions: [
      // A cell is a line or a short paragraph: no headings, quotes, code
      // blocks or rules — those are what the page underneath is for.
      StarterKit.configure({ heading: false, blockquote: false, codeBlock: false, horizontalRule: false }),
      LinkMark.configure({ openOnClick: false, autolink: true, HTMLAttributes: { rel: 'noopener noreferrer', target: '_blank' } }),
      WikilinkNode,
      Markdown.configure({ html: false, tightLists: true, breaks: false, linkify: true }),
    ],
    content: initial,
    autofocus: false,
    editorProps: {
      attributes: { class: `${className} outline-none no-focus-ring cell-doc` },
      handleKeyDown(view, event) {
        // The `[[` popover owns these keys while it's open.
        if (popoverRef.current && ['ArrowUp', 'ArrowDown', 'Enter', 'Tab', 'Escape'].includes(event.key)) return true
        const ed = (view.dom as HTMLElement & { editor?: Editor }).editor
        if (!ed) return false
        if (event.key === 'Escape') { done.current = true; dirty.current = false; exitRef.current(); return true }
        if (event.key === 'Tab') { event.preventDefault(); finish(ed, event.shiftKey ? -1 : 1); return true }
        if (event.key === 'Enter' && event.shiftKey) { ed.commands.setHardBreak(); return true }
        if (event.key === 'Enter' && !ed.isActive('listItem')) { finish(ed); return true }
        return false
      },
    },
    onUpdate: ({ editor, transaction }) => {
      if (transaction.docChanged) dirty.current = true
      setPopover(detectPopover(editor))
    },
    onFocus: () => { focused.current = true },
    onSelectionUpdate: ({ editor }) => setPopover(detectPopover(editor)),
    onBlur: ({ editor }) => {
      // Only a blur after it really had focus counts as clicking away.
      if (!focused.current) return
      setTimeout(() => { if (!editor.isDestroyed && !editor.isFocused && !popoverRef.current) finish(editor) }, 0)
    },
  })

  // Focus once the editor is on the page — not in onCreate, when its DOM
  // isn't mounted yet and the focus is lost on the way in — and put the
  // caret where the click landed.
  useEffect(() => {
    if (!editor) return
    const id = requestAnimationFrame(() => {
      if (editor.isDestroyed) return
      const pos = at ? editor.view.posAtCoords({ left: at.x, top: at.y }) : null
      editor.chain().focus().setTextSelection(pos ? pos.pos : editor.state.doc.content.size).run()
    })
    // Unmounted mid-edit (the row re-sorted, the page changed): save what
    // was typed. Never exit from here — React remounts in development, and
    // an unmount that ended the edit closed every cell the moment it opened.
    return () => { cancelAnimationFrame(id); save(editor) }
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
