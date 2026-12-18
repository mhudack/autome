import type { EmbedInfo } from '../../lib/embeds'

/** A YouTube video or Google Docs/Sheets/Slides preview, inline in a wiki
 *  page (HUD-562). The caller has already parsed the link with `parseEmbed`;
 *  only its rebuilt `embedUrl` is framed.
 *
 *  Spans, not divs: outline blocks render their markdown inside a span, and
 *  the doc editor's node view is inline.
 *
 *  Sandboxed without allow-top-navigation, so a framed page can't send this
 *  tab elsewhere. Scripts and same-origin are what YouTube's player and
 *  Google's preview need; popups let "open in YouTube" work. */
export function WikiEmbed({ embed, href, onRemove }: {
  embed: EmbedInfo
  /** The link as written, for the "open" link under the frame. */
  href: string
  /** Shown in the editor, where the frame can't be selected and deleted
   *  like text. */
  onRemove?: () => void
}) {
  const frame =
    embed.provider === 'youtube' || embed.provider === 'google_slides'
      ? 'aspect-video'
      : 'h-[28rem] sm:h-[36rem]'
  return (
    <span className="block my-3 max-w-2xl">
      <span className={`block w-full ${frame} overflow-hidden rounded border border-neutral-200 dark:border-neutral-800 bg-neutral-100 dark:bg-neutral-900`}>
        <iframe
          src={embed.embedUrl}
          title={embed.label}
          loading="lazy"
          className="w-full h-full border-0"
          sandbox="allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox allow-presentation"
          allow="encrypted-media; picture-in-picture; fullscreen"
          allowFullScreen
          referrerPolicy="strict-origin-when-cross-origin"
        />
      </span>
      <span className="flex items-center justify-between gap-3 mt-1 text-xs text-neutral-500 dark:text-neutral-400">
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          onClick={(e) => e.stopPropagation()}
          className="truncate !no-underline hover:text-neutral-900 dark:hover:text-white"
        >
          {embed.label} ↗
        </a>
        {onRemove && (
          <button
            type="button"
            onClick={onRemove}
            className="shrink-0 hover:text-neutral-900 dark:hover:text-white"
            aria-label={`Remove ${embed.label}`}
          >
            Remove
          </button>
        )}
      </span>
    </span>
  )
}
