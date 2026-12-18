import { useEffect, useState } from 'react'
import { AuthedImage } from '../common/AuthedImage'

/**
 * Product thumbnail for a supplement.
 *
 * Cached supplement images live behind `/api/supplements/:id/image/:file` and
 * therefore must go through `AuthedImage` so both web cookies and iOS
 * Capacitor bearer tokens authenticate the fetch. External URLs still fall
 * back to a plain `<img>` tag, with error state reset whenever `src` changes.
 */
export function SupplementImage({
  src,
  alt,
  size = 'sm',
}: {
  src: string | null
  alt: string
  size?: 'sm' | 'md' | 'lg'
}) {
  const [error, setError] = useState(false)

  useEffect(() => {
    setError(false)
  }, [src])

  const boxCls =
    size === 'sm'
      ? 'w-16 h-16'
      : size === 'md'
        ? 'w-20 h-20 sm:w-24 sm:h-24'
        : 'w-28 h-28'

  const iconCls =
    size === 'sm'
      ? 'w-7 h-7'
      : size === 'md'
        ? 'w-9 h-9'
        : 'w-10 h-10'

  const placeholder = (
    <div
      className={`${boxCls} bg-neutral-100 dark:bg-neutral-900 border border-neutral-200/70 dark:border-neutral-800 rounded-lg flex items-center justify-center flex-shrink-0`}
      aria-hidden="true"
    >
      {/* Monochrome geometric capsule stroke matching NavIcons.tsx */}
      <svg
        className={`${iconCls} text-neutral-400 dark:text-neutral-600`}
        fill="none"
        stroke="currentColor"
        viewBox="0 0 24 24"
        strokeWidth={1.65}
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <path d="M10.5 20.5 19 12a4.95 4.95 0 1 0-7-7l-8.5 8.5a4.95 4.95 0 1 0 7 7Z" />
        <path d="m8.5 8.5 7 7" />
      </svg>
    </div>
  )

  if (!src || error) {
    return placeholder
  }

  const imgCls = `${boxCls} object-contain bg-neutral-50 dark:bg-neutral-900 border border-neutral-200/70 dark:border-neutral-800 rounded-lg flex-shrink-0`

  if (src.startsWith('/api/') || src.startsWith('/wiki-images/')) {
    return (
      <AuthedImage
        src={src}
        alt={alt}
        className={imgCls}
        placeholder={placeholder}
        fallback={placeholder}
      />
    )
  }

  return (
    <img
      src={src}
      alt={alt}
      onError={() => setError(true)}
      className={imgCls}
    />
  )
}
