/**
 * What kind of file someone just dropped on Add data (HUD-78 §2.3).
 *
 * A pure function over the file's name, size, first 4 KB and, for a zip, the
 * names in its central directory. It only picks the row and the words on the
 * confirm card: the server decides by content, and when the two disagree the
 * result follows the server.
 *
 * Only the enum and a fixed label ever leave this module. Nothing read from
 * the file is shown, logged or sent to analytics.
 */
import type { OnboardingAnswers } from './onboarding'

/** The import types, as the analytics events name them. */
export type ImportType =
  | 'lab_pdf'
  | 'genome_array'
  | 'genome_wgs'
  | 'nutrition'
  | 'workouts'
  | 'imaging_dicom'
  | 'read_depth'
  | 'unknown'

/** The hub's rows, as `?type=` names them. */
export type RowKey = 'lab' | 'nutrition' | 'array' | 'genome' | 'workouts' | 'imaging'

export interface Detected {
  type: ImportType
  /** Fixed copy: "23andMe raw data", "MyFitnessPal export". Null for unknown. */
  label: string | null
  /** The same, as a noun with its article, for a sentence: "a whole-genome
   *  file", "an AncestryDNA file". Null for unknown. */
  noun?: string | null
}

export interface DetectInput {
  name: string
  size: number
  /** The first 4 KB, decoded as text (latin1 is fine; only ASCII is read). */
  head: string
  /** Entry names from a zip's central directory; null when not a zip or unread. */
  zipNames: string[] | null
}

// ─── Rows ─────────────────────────────────────────────────────────────

const CANONICAL: RowKey[] = ['nutrition', 'array', 'genome', 'workouts', 'imaging']

/** The rows that exist in this build. */
export const ENABLED_ROWS = new Set<RowKey>(['lab', 'nutrition', 'array', 'genome', 'workouts', 'imaging'])

/** Lab report first; then what onboarding says they have; then the rest in
 *  canonical order (§1.3). Nothing is left out. */
export function rowOrder(answers: OnboardingAnswers | null): RowKey[] {
  const t = new Set(answers?.tracks ?? [])
  const first: RowKey[] = []
  if (['myfitnesspal', 'cronometer', 'macrofactor'].some(k => t.has(k))) first.push('nutrition')
  if (answers?.has_dna_file) first.push('array')
  if (answers?.has_wgs) first.push('genome')
  const order = ['lab', ...first, ...CANONICAL.filter(k => !first.includes(k))] as RowKey[]
  return order.filter(k => ENABLED_ROWS.has(k))
}


export const ROW_OF_TYPE: Record<Exclude<ImportType, 'unknown'>, RowKey> = {
  lab_pdf: 'lab',
  genome_array: 'array',
  genome_wgs: 'genome',
  nutrition: 'nutrition',
  workouts: 'workouts',
  imaging_dicom: 'imaging',
  read_depth: 'genome',
}

export const TYPE_OF_ROW: Record<Exclude<RowKey, 'imaging'>, Exclude<ImportType, 'unknown' | 'imaging_dicom' | 'read_depth'>> = {
  lab: 'lab_pdf',
  array: 'genome_array',
  genome: 'genome_wgs',
  nutrition: 'nutrition',
  workouts: 'workouts',
}

const MFP_MEMBER = /(^|\/)(nutrition-summary[^/]*\.csv|food_diary\.csv|meal-level[^/]*\.csv)$/i
const GENOME_BUNDLE = /\.(genome|genome\.tar|genome\.tar\.gz|genome\.tgz|genome\.zip|tar|tar\.gz|tgz)$/

function headerCells(head: string): string[] {
  const first = head.replace(/^﻿/, '').split(/\r?\n/).find(l => l.trim()) ?? ''
  return first.split(',').map(c => c.trim().replace(/^"|"$/g, '').toLowerCase())
}

function csvKind(head: string): Detected {
  const cells = headerCells(head)
  const has = (c: string) => cells.includes(c)
  const hasLike = (re: RegExp) => cells.some(c => re.test(c))
  if (has('workout name') && has('exercise name')) return { type: 'workouts', label: 'Strong workouts CSV' }
  if (has('date') && has('meal') && hasLike(/^calories/)) return { type: 'nutrition', label: 'MyFitnessPal export' }
  if (has('food name') && (has('group') || has('day'))) return { type: 'nutrition', label: 'Cronometer export' }
  if ((has('date') || has('day')) && (hasLike(/^energy\b/) || has('completed'))) return { type: 'nutrition', label: 'Cronometer export' }
  return { type: 'unknown', label: null }
}

function rawDataKind(head: string): Detected | null {
  const first = head.split(/\r?\n/).find(l => l.trim()) || ''
  if (first.includes('23andMe') || (head.includes('23andMe') && first.startsWith('#'))) {
    return { type: 'genome_array', label: '23andMe raw data' }
  }
  if (first.includes('AncestryDNA') || (head.includes('AncestryDNA') && first.startsWith('#'))) {
    const m = head.match(/array\s+version\s*:\s*V?(\d)/i)
    return { type: 'genome_array', label: m ? `AncestryDNA v${m[1]}` : 'AncestryDNA raw data' }
  }
  return null
}

function zipKind(names: string[] | null): Detected {
  if (!names) return { type: 'unknown', label: null }
  const files = names.filter(n => !n.endsWith('/') && !/(^|\/)(__MACOSX\/|\.)/.test(n))
  if (files.some(n => MFP_MEMBER.test(n))) return { type: 'nutrition', label: 'MyFitnessPal export' }
  if (files.some(n => n === 'xl/workbook.xml')) return { type: 'nutrition', label: 'MacroFactor export' }
  if (files.some(n => /\.vcf(\.gz)?$/i.test(n))) return { type: 'genome_wgs', label: '.genome bundle' }
  if (files.some(n => /(^|\/)(dicomdir|[^/]+\.dcm)$/i.test(n))) return { type: 'imaging_dicom', label: 'DICOM study' }
  const txt = files.filter(n => /\.txt$/i.test(n))
  if (txt.length === 1 && files.length === 1) return { type: 'genome_array', label: 'Zipped raw data' }
  return { type: 'unknown', label: null }
}

const RADIOLOGY_PDF_HINT = /(^|[\s._-])(mri|ct|xray|x-ray|radiology|ultrasound|dexa|dxa|mammogram|echocardiogram|pet-ct|dicom|imaging)([\s._-]|$)/i

/** True when a PDF filename looks like it could be an imaging/radiology report rather than a lab panel. */
export function isAmbiguousRadiologyPdf(filename: string): boolean {
  return filename.toLowerCase().endsWith('.pdf') && RADIOLOGY_PDF_HINT.test(filename)
}

const NOUN: Record<string, string> = {
  'Lab report PDF': 'a lab report',
  '23andMe raw data': 'a 23andMe file',
  'AncestryDNA raw data': 'an AncestryDNA file',
  'Zipped raw data': 'a raw-data file',
  'Compressed raw data': 'a raw-data file',
  'MyFitnessPal export': 'a MyFitnessPal export',
  'Cronometer export': 'a Cronometer export',
  'MacroFactor export': 'a MacroFactor export',
  'Strong workouts CSV': 'a Strong export',
  'DICOM study': 'an imaging study',
  'Read depth': 'a read-depth file',
  VCF: 'a whole-genome file',
  '.genome bundle': 'a whole-genome file',
}

/** "a whole-genome file" for a detection, by its label. */
export function nounOf(d: Detected): string | null {
  if (!d.label) return null
  if (/^AncestryDNA v\d$/.test(d.label)) return 'an AncestryDNA file'
  return NOUN[d.label] ?? null
}

/** The table in §2.3, in order. */
export function detectImport(f: DetectInput): Detected {
  const d = detectKind(f)
  return { ...d, noun: nounOf(d) }
}

function detectKind(f: DetectInput): Detected {
  const n = f.name.toLowerCase()
  const head = f.head ?? ''
  if (head.startsWith('%PDF') || n.endsWith('.pdf')) return { type: 'lab_pdf', label: 'Lab report PDF' }
  if (n.endsWith('.vcf') || n.endsWith('.vcf.gz') || head.startsWith('##fileformat=VCF')) {
    return { type: 'genome_wgs', label: 'VCF' }
  }
  if (GENOME_BUNDLE.test(n)) return { type: 'genome_wgs', label: '.genome bundle' }
  if (n.endsWith('.bed') || n.endsWith('.bed.gz') || n.endsWith('.depth') || /(^|[_-])depth\.tsv(\.gz)?$/.test(n)) {
    return { type: 'read_depth', label: 'Read depth' }
  }
  if (n.endsWith('.txt.gz')) return { type: 'genome_array', label: 'Compressed raw data' }
  if (n.endsWith('.xlsx')) return { type: 'nutrition', label: 'MacroFactor export' }
  if (n.endsWith('.zip') || head.startsWith('PK\u0003\u0004')) return zipKind(f.zipNames)
  if (n.endsWith('.csv')) return csvKind(head)
  if (n.endsWith('.txt') || head.startsWith('#')) {
    return rawDataKind(head) ?? (n.endsWith('.txt') ? { type: 'unknown', label: null } : csvKind(head))
  }
  // No telling extension (iOS can hand over a file without one): the content.
  return rawDataKind(head) ?? csvKind(head)
}

/** Names from a zip's central directory, given the file's last bytes and
 *  where they start in the file. Null when the end record isn't in `tail`
 *  (a zip with a long comment, or not a zip). Reads no file content. */
export function zipCentralNames(tail: Uint8Array, tailStart: number, readCd?: (offset: number, size: number) => Uint8Array | null): string[] | null {
  const dv = new DataView(tail.buffer, tail.byteOffset, tail.byteLength)
  let eocd = -1
  for (let i = tail.length - 22; i >= 0; i--) {
    if (dv.getUint32(i, true) === 0x06054b50) { eocd = i; break }
  }
  if (eocd < 0) return null
  const count = dv.getUint16(eocd + 10, true)
  const cdSize = dv.getUint32(eocd + 12, true)
  const cdOffset = dv.getUint32(eocd + 16, true)
  let cd: Uint8Array | null
  if (cdOffset >= tailStart && cdOffset + cdSize <= tailStart + tail.length) {
    cd = tail.subarray(cdOffset - tailStart, cdOffset - tailStart + cdSize)
  } else {
    cd = readCd ? readCd(cdOffset, cdSize) : null
  }
  if (!cd) return null
  const cv = new DataView(cd.buffer, cd.byteOffset, cd.byteLength)
  const names: string[] = []
  let p = 0
  const dec = new TextDecoder('utf-8', { fatal: false })
  for (let k = 0; k < count && k < 2000 && p + 46 <= cd.length; k++) {
    if (cv.getUint32(p, true) !== 0x02014b50) break
    const nameLen = cv.getUint16(p + 28, true)
    const extraLen = cv.getUint16(p + 30, true)
    const commentLen = cv.getUint16(p + 32, true)
    names.push(dec.decode(cd.subarray(p + 46, p + 46 + nameLen)))
    p += 46 + nameLen + extraLen + commentLen
  }
  return names
}

const CD_MAX = 1024 * 1024

/** Read what `detectImport` needs from a File: 4 KB from the front, and for
 *  a zip its directory (from the last 64 KB, or wherever the end record
 *  says, up to 1 MB). Any read that fails leaves detection to the name. */
export async function sniffFile(file: File): Promise<DetectInput> {
  let head = ''
  let zipNames: string[] | null = null
  try {
    const buf = new Uint8Array(await file.slice(0, 4096).arrayBuffer())
    head = Array.from(buf, b => String.fromCharCode(b)).join('')
  } catch { /* unreadable here; the server decides */ }
  const n = file.name.toLowerCase()
  if (head.startsWith('PK\u0003\u0004') || n.endsWith('.zip')) {
    try {
      const start = Math.max(0, file.size - 65536)
      const tail = new Uint8Array(await file.slice(start).arrayBuffer())
      let cdBytes: Uint8Array | null = null
      const names = zipCentralNames(tail, start, () => cdBytes)
      if (names) zipNames = names
      else {
        // The directory sits before the tail: read it on its own.
        const dv = new DataView(tail.buffer)
        for (let i = tail.length - 22; i >= 0; i--) {
          if (dv.getUint32(i, true) === 0x06054b50) {
            const size = dv.getUint32(i + 12, true)
            const offset = dv.getUint32(i + 16, true)
            if (size <= CD_MAX) {
              cdBytes = new Uint8Array(await file.slice(offset, offset + size).arrayBuffer())
              zipNames = zipCentralNames(tail, start, () => cdBytes)
            }
            break
          }
        }
      }
    } catch { /* unread: the name decides */ }
  }
  return { name: file.name, size: file.size, head, zipNames }
}

export async function detectFile(file: File): Promise<Detected> {
  return detectImport(await sniffFile(file))
}

/** "24.1 MB", "812 KB". */
export function formatSize(bytes: number): string {
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`
  return `${Math.max(1, Math.round(bytes / 1024))} KB`
}

/** What each row is called inside a sentence ("This is a VCF, not a lab report."). */
export const ROW_NOUN: Record<Exclude<RowKey, 'imaging'>, string> = {
  lab: 'a lab report',
  nutrition: 'a food log export',
  array: 'a 23andMe or AncestryDNA file',
  genome: 'a whole-genome file',
  workouts: 'a Strong export',
}

export const UNKNOWN_FILE_TEXT =
  "This file isn't one we can import. Supported: lab report PDFs, 23andMe and AncestryDNA raw data, " +
  'VCF and .genome files, MyFitnessPal, Cronometer and MacroFactor exports, and Strong CSVs.'

export const SEVERAL_FILES_TEXT = 'One file at a time.'
