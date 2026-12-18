import { AuthedImage } from '../common/AuthedImage'
import { ownImagePath } from '../../lib/safeMarkdown'

/** A pasted wiki image.
 *
 *  `/wiki-images/*` was a StaticFiles mount that answered anybody holding the
 *  URL. It needs a session now — and since m107 it needs to be *your* image
 *  (tenancy audit II, finding 4) — so the bytes are fetched rather than
 *  linked. `AuthedImage` does that part, and food photos use it too.
 *
 *  Used by BOTH renderers. There are two — `PageContent` for markdown pages
 *  and `RenderedBlockContent` for outline blocks — and outline is the mode
 *  daily notes use, so fixing only the markdown one left every pasted
 *  screenshot in the wiki broken while the page it was on looked fine.
 */
export function WikiImage({
  src,
  alt,
  className = 'my-3 max-w-full rounded border border-neutral-200 dark:border-neutral-800',
}: {
  src: string
  alt: string
  className?: string
}) {
  // Only the person's own images are fetched. A remote image URL can carry
  // data to whatever host it names (see lib/safeMarkdown), so anything else
  // shows its alt text.
  const own = ownImagePath(src)
  if (!own) return alt ? <span>{alt}</span> : null

  return (
    <AuthedImage
      src={own}
      alt={alt}
      className={className}
      fallback={<span className="my-2">[image unavailable]</span>}
    />
  )
}
