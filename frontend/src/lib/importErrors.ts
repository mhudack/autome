/**
 * What Add data says when an import fails (HUD-78 §2.5). Fixed sentences
 * keyed on the server's `code`, then the HTTP status — never on wording,
 * never the file, an exception or an id.
 *
 * As with lab reports (`uploadFailureText`), a server that sends a code with
 * a `detail` is sending its copy, so that detail is shown, including for a
 * code this build doesn't know yet. A failure with no code gets the fixed
 * sentence for its status, or the generic one.
 */

export const OFFLINE_TEXT = 'The connection dropped before the file was sent. Try again.'
export const SIGNED_OUT_TEXT = "You're signed out. Sign in, then choose the file again."
export const GENERIC_IMPORT_TEXT = "The file couldn't be imported."

interface ErrLike { status?: unknown; code?: unknown; detail?: unknown; name?: unknown }

function parts(err: unknown): { status: number | null; code: string | null; detail: string } {
  const e = (err ?? null) as ErrLike | null
  const status = typeof e?.status === 'number' ? e.status : null
  const code = typeof e?.code === 'string' && e.code ? e.code : null
  const detail = code && typeof e?.detail === 'string' ? e.detail.trim() : ''
  return { status, code, detail }
}

/** A request that never got an answer (fetch's TypeError, an XHR network
 *  error) or a 401. Null for anything else. */
export function transportText(err: unknown): string | null {
  const { status } = parts(err)
  if (status === 401) return SIGNED_OUT_TEXT
  if (status === null || status === 0) {
    if (err instanceof TypeError || (err as ErrLike | null)?.name === 'NetworkError') return OFFLINE_TEXT
  }
  return null
}

/** 23andMe / AncestryDNA and whole-genome refusals (Phase 0b's codes). */
export const GENOME_ERRORS: Record<string, string> = {
  unsupported_format: "This file isn't a 23andMe or AncestryDNA raw-data file, a VCF or a .genome file.",
  refused_vendor: "This raw-data file can't be imported. 23andMe and AncestryDNA files are supported.",
  too_large: 'This file is too large to import.',
  zip_contents: 'The zip must contain exactly one .txt file.',
  damaged: 'The zip file is damaged.',
  malformed_input: "This VCF couldn't be read. Export it again and upload it unedited.",
  would_overwrite: 'A genome is already imported, so nothing was changed.',
  busy: 'Another import or an update to your genome is still running. Try again when it finishes.',
  providers: "The genome reference files aren't available on the server.",
  no_room: "The server doesn't have room for this file right now. Try again later.",
  upload_interrupted: 'The upload stopped partway. Choose the file again to resume.',
  empty_file: 'This file is empty.',
  interrupted: 'The import stopped when the server restarted. Choose the file again.',
  error: GENERIC_IMPORT_TEXT,
}

export const ARRAY_TOO_LARGE_TEXT = 'A raw-data file must be at most 64 MB.'

export function genomeFailureText(err: unknown, kind: 'array' | 'genome'): string {
  const t = transportText(err)
  if (t) return t
  const { status, code, detail } = parts(err)
  if (detail) return detail
  if (code === 'too_large' || status === 413) return kind === 'array' ? ARRAY_TOO_LARGE_TEXT : GENOME_ERRORS.too_large
  if (code && GENOME_ERRORS[code]) return GENOME_ERRORS[code]
  if (status === 507) return GENOME_ERRORS.no_room
  return GENERIC_IMPORT_TEXT
}

/** A job that failed after the upload: `upload_jobs.error_code` and, with
 *  it, the server's fixed sentence in `status_line` (Phase 0b). The job's
 *  `error_message` is never shown for a failure — older servers wrote
 *  exception text there — so a job with no code gets the generic copy. */
export function genomeJobFailureText(code: string | null | undefined, kind: 'array' | 'genome', line?: string | null): string {
  if (code && line && line.trim()) return line.trim()
  if (code === 'too_large') return kind === 'array' ? ARRAY_TOO_LARGE_TEXT : GENOME_ERRORS.too_large
  return (code && GENOME_ERRORS[code]) || GENERIC_IMPORT_TEXT
}

/** Strong CSV refusals (Phase 0c). */
export const STRONG_ERRORS: Record<string, string> = {
  unsupported_format: "This file isn't a Strong export.",
  nothing_found: 'No workouts were found in this file.',
  too_large: 'This Strong export is too large to import.',
  error: GENERIC_IMPORT_TEXT,
}

export function strongFailureText(err: unknown): string {
  const t = transportText(err)
  if (t) return t
  const { status, code, detail } = parts(err)
  if (detail) return detail
  if (code && STRONG_ERRORS[code]) return STRONG_ERRORS[code]
  if (status === 413) return STRONG_ERRORS.too_large
  return GENERIC_IMPORT_TEXT
}

/** Food-export refusals at upload. The endpoint sends HUD-27's fixed
 *  strings without a code, so these are keyed on status and are word for
 *  word `COPY` in backend/services/imports/nutrition/errors.py
 *  (frontend/test_import_copy.py checks the two agree). */
export const FOOD_UPLOAD_ERRORS: Record<number, string> = {
  400: "This file isn't a MyFitnessPal, Cronometer or MacroFactor export.",
  409: 'Another import is still running for this account. Try again when it finishes.',
  413: 'A nutrition export must be at most 32 MB.',
  503: 'Imports are busy right now. Try again in a few minutes.',
}

export function foodUploadFailureText(err: unknown): string {
  const t = transportText(err)
  if (t) return t
  const { status, detail } = parts(err)
  if (detail) return detail
  return (status != null && FOOD_UPLOAD_ERRORS[status]) || GENERIC_IMPORT_TEXT
}
