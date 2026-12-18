import { useEffect, useRef, useState } from 'react'

/** An image behind a session, fetched rather than linked.
 *
 *  An `<img src>` cannot authenticate: the shim that attaches the bearer token
 *  wraps `window.fetch` only, and on native the webview's origin is
 *  `capacitor://localhost`, so no cookie travels either. Fetching the bytes
 *  and handing the tag a blob is what makes an authenticated image tag work
 *  in both places.
 *
 *  Uses IntersectionObserver (200px rootMargin) when `loading !== 'eager'` so
 *  offscreen images don't eagerly fetch/decode on mount, plus AbortController
 *  so navigating away cancels in-flight requests cleanly.
 */
export function AuthedImage({
  src,
  alt,
  className,
  style,
  loading,
  placeholder = null,
  fallback = '[image unavailable]',
}: {
  src: string
  alt: string
  className?: string
  /** Passed through to the tag. The progress-photo comparison positions one
   *  image with `clipPath`, which has to reach the <img> and not this
   *  wrapper. */
  style?: React.CSSProperties
  loading?: 'eager' | 'lazy'
  /** Shown while the image bytes are loading so layouts don't shift. */
  placeholder?: React.ReactNode
  /** Shown when the fetch fails. A blank space where a picture used to be
   *  reads as "it was lost", which is how that regression hid last time. */
  fallback?: React.ReactNode
}) {
  const eager = loading === 'eager' || typeof IntersectionObserver === 'undefined'
  const [inView, setInView] = useState(eager)
  const [href, setHref] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const sentinelRef = useRef<HTMLSpanElement | null>(null)

  useEffect(() => {
    if (eager || inView) return
    const el = sentinelRef.current
    if (!el) return
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setInView(true)
          io.disconnect()
        }
      },
      { rootMargin: '200px' },
    )
    io.observe(el)
    return () => io.disconnect()
  }, [eager, inView])

  useEffect(() => {
    if (!inView) return
    const controller = new AbortController()
    let cancelled = false
    let objectUrl: string | null = null
    setFailed(false)
    setHref(null)

    fetch(src, { signal: controller.signal, headers: { Accept: 'image/*' } })
      .then((r) => (r.ok ? r.blob() : Promise.reject(new Error(String(r.status)))))
      .then((blob) => {
        if (cancelled) return
        objectUrl = URL.createObjectURL(blob)
        setHref(objectUrl)
      })
      .catch((err) => {
        if (cancelled || (err instanceof DOMException && err.name === 'AbortError')) return
        setFailed(true)
      })

    return () => {
      cancelled = true
      controller.abort()
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [src, inView])

  if (failed) {
    if (typeof fallback === 'string') {
      return (
        <span className="inline-block text-[11px] text-neutral-400 dark:text-neutral-500">
          {fallback}
        </span>
      )
    }
    return <>{fallback}</>
  }
  if (!inView) {
    return (
      <span
        ref={sentinelRef}
        className={placeholder ? 'inline-block max-w-full' : (className ?? 'inline-block min-h-[1px] min-w-[1px]')}
        style={placeholder ? undefined : style}
      >
        {placeholder}
      </span>
    )
  }
  if (!href) return <>{placeholder}</>

  return (
    <img src={href} alt={alt} className={className} style={style}
         loading={loading ?? 'lazy'} />
  )
}
