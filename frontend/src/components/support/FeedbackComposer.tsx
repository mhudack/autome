import { useEffect, useId, useRef, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { ACTION_PILL_CLS, FIELD_CLS, togglePillCls } from '../common/controls'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { ModalDialog } from '../common/ModalDialog'
import { Switch } from '../common/Switch'
import { ApiRequestError } from '../../lib/api'
import {
  collectContext,
  contextRows,
  KIND_LABEL,
  KINDS,
  MESSAGE_MAX,
  personReferenceLabel,
  SCREENSHOT_MAX_BYTES,
  SCREENSHOT_TYPES,
  type SupportContext,
  type SupportKind,
} from '../../lib/support'
import { useCreateSupportRequest, useReferencePreview } from '../../hooks/useSupport'
import type { OpenFeedback } from './FeedbackProvider'
import { SentWithList, SUPPORT_LABEL_CLS } from './SupportKit'
import { SupportEmailOptIn } from './SupportEmailOptIn'

/**
 * The feedback composer (HUD-68). One form for every way in.
 *
 * Analytics: the server records the sent event (kind and entry) when
 * the request is stored, so nothing is sent from here.
 *
 * What's attached is listed under "Sent with it" from the same object that
 * is sent, so the list can't drift from the request. The screenshot is off
 * until the person picks an image, and they see it before sending.
 */

function formatSize(n: number): string {
  if (n < 1024 * 1024) return `${Math.max(1, Math.round(n / 1024))} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

/** Fixed sentences keyed on what the server said; never its raw text
 *  unless it sent a code, which marks the detail as written for people. */
function sendError(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code && e.detail) return e.detail
    if (e.status === 413) return 'Screenshots can be up to 10 MB.'
    if (e.status === 415) return 'Screenshots can be PNG or JPEG.'
  }
  return "Couldn't send. Try again."
}

/** Draw an image the browser can decode to a canvas and take a JPEG of it.
 *  Null when the browser can't decode it (HEIC outside WebKit). */
async function heicToJpeg(file: File): Promise<File | null> {
  const url = URL.createObjectURL(file)
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const i = new Image()
      i.onload = () => resolve(i)
      i.onerror = reject
      i.src = url
    })
    const canvas = document.createElement('canvas')
    canvas.width = img.naturalWidth
    canvas.height = img.naturalHeight
    canvas.getContext('2d')?.drawImage(img, 0, 0)
    const blob = await new Promise<Blob | null>(r => canvas.toBlob(r, 'image/jpeg', 0.9))
    return blob ? new File([blob], file.name.replace(/\.hei[cf]$/i, '') + '.jpg', { type: 'image/jpeg' }) : null
  } catch {
    return null
  } finally {
    URL.revokeObjectURL(url)
  }
}

export default function FeedbackComposer({ entry, reference, kind: initialKind, onClose }: OpenFeedback & { onClose: () => void }) {
  const { pathname } = useLocation()
  const [kind, setKind] = useState<SupportKind | null>(initialKind ?? (reference ? 'problem' : null))
  const [body, setBody] = useState('')
  const [ctx, setCtx] = useState<SupportContext | null>(null)
  const [wantShot, setWantShot] = useState(false)
  const [shot, setShot] = useState<File | null>(null)
  const [shotUrl, setShotUrl] = useState<string | null>(null)
  const [shotError, setShotError] = useState<string | null>(null)
  const [previewFailed, setPreviewFailed] = useState(false)
  const [tried, setTried] = useState(false)
  const [sentId, setSentId] = useState<number | null>(null)
  const create = useCreateSupportRequest()
  const fileRef = useRef<HTMLInputElement>(null)
  const textRef = useRef<HTMLTextAreaElement>(null)
  const titleId = useId()
  // The server's label for the record, and its check that the record can
  // be referenced. One it refuses is listed as not attached, and isn't sent.
  const preview = useReferencePreview(reference ? { table: reference.table, id: reference.id } : null)
  const refUsable = !!reference && !preview.isError
  const recordRow = reference
    ? { label: preview.isError ? 'Not attached' : (personReferenceLabel(preview.data) ?? reference.label) }
    : null

  // The context is read once, for the page the composer was opened on.
  useEffect(() => {
    let live = true
    void collectContext(pathname).then(c => { if (live) setCtx(c) })
    return () => { live = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (!shot) { setShotUrl(null); return }
    const url = URL.createObjectURL(shot)
    setShotUrl(url)
    setPreviewFailed(false)
    return () => URL.revokeObjectURL(url)
  }, [shot])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onClose])

  useEffect(() => { if (kind) textRef.current?.focus() }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const trimmed = body.trim()
  const over = body.length > MESSAGE_MAX
  const kindMissing = tried && !kind
  const bodyMissing = tried && !trimmed

  async function pick(file: File | undefined) {
    setShotError(null)
    if (!file) return
    let f: File | null = file
    // The server decodes PNG and JPEG only. An iPhone screenshot can come
    // through as HEIC; WebKit can draw it, so it goes up as a JPEG.
    if (!SCREENSHOT_TYPES.includes(f.type) && (/hei[cf]/i.test(f.type) || /\.hei[cf]$/i.test(f.name))) {
      f = await heicToJpeg(f)
    }
    if (!f || !SCREENSHOT_TYPES.includes(f.type)) { setShotError('Screenshots can be PNG or JPEG.'); return }
    if (f.size > SCREENSHOT_MAX_BYTES) { setShotError('Screenshots can be up to 10 MB.'); return }
    setShot(f)
  }

  function setScreenshotOn(on: boolean) {
    setWantShot(on)
    setShotError(null)
    if (!on) { setShot(null); if (fileRef.current) fileRef.current.value = '' }
    // In the tap itself: WebKit opens a file picker only from a user gesture.
    else fileRef.current?.click()
  }

  function submit() {
    setTried(true)
    if (!kind || !trimmed || over || !ctx || create.isPending || (reference && preview.isLoading)) return
    create.mutate(
      {
        kind,
        message: trimmed,
        // A record the server won't take (deleted, or APOE now hidden) goes
        // as an ordinary request: `record` entries must carry one.
        entry: reference && !refUsable ? 'menu' : entry,
        context: ctx,
        reference: reference && refUsable ? { table: reference.table, id: reference.id } : null,
        screenshot: wantShot ? shot : null,
      },
      { onSuccess: (r) => setSentId(r.id) },
    )
  }

  const rows = contextRows(ctx, recordRow)
  rows.push(['Screenshot', wantShot && shot ? `${shot.name} · ${formatSize(shot.size)}` : 'None'])

  return (
    <ModalDialog
      onClose={onClose}
      ariaLabelledBy={titleId}
      closedby={!trimmed || create.isSuccess ? 'any' : 'closerequest'}
      className="w-full sm:w-[calc(100%-2rem)] sm:max-w-xl mt-auto mb-0 sm:mt-[8vh] sm:mb-auto mx-auto"
    >
      <div className="w-full bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border border-neutral-200 dark:border-neutral-800 max-h-[92dvh] sm:max-h-[84vh] overflow-y-auto overscroll-contain pb-[env(safe-area-inset-bottom)]">
        <div className="flex items-baseline justify-between gap-3 px-4 sm:px-5 pt-4 pb-3 border-b border-neutral-100 dark:border-neutral-800">
          <h2 id={titleId} className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
            {reference ? 'Report a problem' : 'Send feedback'}
          </h2>
          <button type="button" onClick={onClose} className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white">
            Close
          </button>
        </div>

        {create.isSuccess ? (
          <div className="px-4 sm:px-5 py-5">
            <div className="text-sm font-semibold text-neutral-900 dark:text-white">Sent</div>
            {sentId != null && (
              <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-300 tabular-nums">Request #{sentId}</p>
            )}
            {create.data?.screenshotError != null && (
              <p className="mt-1 text-xs text-red-600 dark:text-red-400">
                Sent without the screenshot. {sendError(create.data.screenshotError)}
              </p>
            )}
            <div className="mt-4 flex flex-wrap gap-2">
              <Link to={sentId != null ? `/support/${sentId}` : '/support'} onClick={onClose} className={ACTION_PILL_CLS}>
                Open request
              </Link>
            </div>
          </div>
        ) : (
          <form
            className="px-4 sm:px-5 py-4 space-y-5"
            onSubmit={(e) => { e.preventDefault(); submit() }}
            noValidate
          >
            <fieldset>
              <legend className={SUPPORT_LABEL_CLS}>Kind</legend>
              <div role="radiogroup" className="mt-2 flex flex-wrap gap-2">
                {KINDS.map(k => (
                  <button
                    key={k}
                    type="button"
                    role="radio"
                    aria-checked={kind === k}
                    onClick={() => setKind(k)}
                    className={togglePillCls(kind === k)}
                  >
                    {KIND_LABEL[k]}
                  </button>
                ))}
              </div>
              {kindMissing && <p className="mt-1.5 text-xs text-red-600 dark:text-red-400">Choose one.</p>}
            </fieldset>

            <div>
              <div className="flex items-baseline justify-between gap-3">
                <label htmlFor={`${titleId}-msg`} className={SUPPORT_LABEL_CLS}>Message</label>
                <span className={`text-[10px] tabular-nums ${over ? 'text-red-600 dark:text-red-400' : 'text-neutral-400 dark:text-neutral-500'}`}>
                  {body.length.toLocaleString('en-US')} / {MESSAGE_MAX.toLocaleString('en-US')}
                </span>
              </div>
              <textarea
                id={`${titleId}-msg`}
                ref={textRef}
                value={body}
                onChange={(e) => setBody(e.target.value)}
                rows={6}
                className={`${FIELD_CLS} mt-2 w-full text-base sm:text-sm leading-relaxed resize-y`}
              />
              {bodyMissing && <p className="mt-1.5 text-xs text-red-600 dark:text-red-400">Write a message.</p>}
              {over && <p className="mt-1.5 text-xs text-red-600 dark:text-red-400">Up to 5,000 characters.</p>}
            </div>

            <div>
              <div className="flex items-center justify-between gap-3">
                <span className={SUPPORT_LABEL_CLS}>Screenshot</span>
                <Switch checked={wantShot} onChange={setScreenshotOn} label="Attach a screenshot" />
              </div>
              <p className="mt-1 text-[11px] text-neutral-500 dark:text-neutral-400">
                Support sees everything in the image. Crop out anything you don't want to send.
              </p>
              <input
                ref={fileRef}
                type="file"
                accept="image/png,image/jpeg,image/heic,image/heif,.heic,.heif"
                className="hidden"
                onChange={(e) => { void pick(e.target.files?.[0]) }}
              />
              {wantShot && (
                <div className="mt-2 space-y-2">
                  {shot && shotUrl ? (
                    <>
                      {previewFailed ? (
                        <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 px-3 py-6 text-center text-xs text-neutral-500 dark:text-neutral-400">
                          No preview
                        </div>
                      ) : (
                        <img
                          src={shotUrl}
                          alt="Screenshot to attach"
                          onError={() => setPreviewFailed(true)}
                          className="max-h-56 w-auto rounded-xl border border-neutral-200 dark:border-neutral-800"
                        />
                      )}
                      <div className="flex items-baseline gap-3 text-[11px] text-neutral-500 dark:text-neutral-400">
                        <span className="truncate min-w-0">{shot.name} · {formatSize(shot.size)}</span>
                        <button type="button" onClick={() => fileRef.current?.click()} className="shrink-0 underline decoration-dotted underline-offset-2 hover:decoration-solid">Change</button>
                        <button type="button" onClick={() => setScreenshotOn(false)} className="shrink-0 underline decoration-dotted underline-offset-2 hover:decoration-solid">Remove</button>
                      </div>
                    </>
                  ) : (
                    <button type="button" onClick={() => fileRef.current?.click()} className={SECONDARY_PILL_CLS}>Choose image</button>
                  )}
                  {shotError && <p className="text-xs text-red-600 dark:text-red-400">{shotError}</p>}
                </div>
              )}
            </div>

            <div>
              <div className={SUPPORT_LABEL_CLS}>Sent with it</div>
              <SentWithList rows={rows} loading={!ctx} />
            </div>

            {create.isError && <p className="text-xs text-red-600 dark:text-red-400">{sendError(create.error)}</p>}

            <p className="text-[11px] text-neutral-500 dark:text-neutral-400">Read by the Autome team.</p>

            <SupportEmailOptIn />

            <div className="flex flex-wrap items-center gap-2">
              <button type="submit" disabled={create.isPending || !ctx || (!!reference && preview.isLoading)} className={`${ACTION_PILL_CLS} disabled:opacity-50`}>
                {create.isPending ? 'Sending…' : 'Send'}
              </button>
              <button type="button" onClick={onClose} className={SECONDARY_PILL_CLS}>Cancel</button>
            </div>
          </form>
        )}
      </div>
    </ModalDialog>
  )
}
