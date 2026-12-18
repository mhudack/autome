import type {
  AnatomyFigure,
  MuscleId,
  MuscleIntensityLevel,
} from '../../hooks/useWorkouts'

/**
 * Anatomical SVG geometry and theme-calibrated heatmap ramp for HUD-535.
 *
 * Pure data + path helpers (zero React/DOM imports) so both the lazy-loaded
 * `MuscleHeatmap` UI and static/node verification suites can import it directly.
 *
 * ViewBox is `0 0 200 440` centered on `x = 100`. Every paired muscle group is
 * authored on the viewer's right side (`x >= 100`) and mirrored mathematically
 * across `x = 100` for exact bilateral symmetry.
 */

export const ANATOMY_VIEWBOX = '0 0 200 440'

export const CANONICAL_MUSCLE_IDS: readonly MuscleId[] = [
  'chest',
  'shoulders',
  'biceps',
  'forearms',
  'abs',
  'obliques',
  'quads',
  'calves',
  'traps',
  'upper_back',
  'lats',
  'triceps',
  'lower_back',
  'glutes',
  'hamstrings',
] as const

export const MUSCLE_INTENSITY_ORDER: readonly MuscleIntensityLevel[] = [
  'none',
  'light',
  'moderate',
  'high',
  'peak',
] as const

export const MUSCLE_INTENSITY_LABELS: Record<MuscleIntensityLevel, string> = {
  none: 'None',
  light: 'Light',
  moderate: 'Moderate',
  high: 'High',
  peak: 'Peak',
}

/**
 * Five-step terracotta-clay sequential luminance ramp aligned with Autome's
 * warm Alabaster (#F6F4EF / #FFFFFF) and Matte Obsidian (#0A0B0A / #000000)
 * surfaces (THEME.md). Luminance moves monotonically away from the panel ground
 * in both themes (darker on white paper, brighter on pure black) so unworked
 * regions recede quietly and heavily worked regions pop cleanly without glare.
 */
export interface HeatmapThemeTokens {
  bodyFill: string
  bodyStroke: string
  detailStroke: string
  muscleStroke: string
  activeStroke: string
  hoverStroke: string
  levels: Record<MuscleIntensityLevel, string>
  levelText: Record<MuscleIntensityLevel, string>
}

export const MUSCLE_HEATMAP_PALETTE: Record<'light' | 'dark', HeatmapThemeTokens> = {
  light: {
    bodyFill: '#F6F4EF',
    bodyStroke: '#C2BDB2',
    detailStroke: '#D8D3C8',
    muscleStroke: '#FFFFFF',
    activeStroke: '#171918',
    hoverStroke: '#4A4D4B',
    levels: {
      none: '#EAE6DC',
      light: '#E9C9B3',
      moderate: '#D98D6B',
      high: '#BF5137',
      peak: '#852519',
    },
    levelText: {
      none: '#686B68',
      light: '#7A4A30',
      moderate: '#9A4B2C',
      high: '#A63A22',
      peak: '#7E2015',
    },
  },
  dark: {
    bodyFill: '#111312',
    bodyStroke: '#363937',
    detailStroke: '#252826',
    muscleStroke: '#0A0B0A',
    activeStroke: '#F6F4EF',
    hoverStroke: '#C2BDB2',
    levels: {
      none: '#222624',
      light: '#543227',
      moderate: '#924835',
      high: '#CC6349',
      peak: '#EE907B',
    },
    levelText: {
      none: '#969894',
      light: '#C99784',
      moderate: '#E29780',
      high: '#EE9B86',
      peak: '#F6B4A4',
    },
  },
}

type PathSegment =
  | { type: 'L'; x: number; y: number }
  | { type: 'Q'; x1: number; y1: number; x: number; y: number }
  | { type: 'C'; x1: number; y1: number; x2: number; y2: number; x: number; y: number }

/** Mirror an absolute SVG path horizontally across `x = cx`. */
export function mirrorPathX(d: string, cx = 100): string {
  const tokens = d.match(/[A-Za-z]|-?\d*\.?\d+/g) ?? []
  const out: string[] = []
  let i = 0
  const pairCounts: Record<string, number> = { M: 1, L: 1, T: 1, Q: 2, S: 2, C: 3, Z: 0 }
  while (i < tokens.length) {
    const t = tokens[i++]
    if (/[A-Za-z]/.test(t)) {
      out.push(t)
      const pairs = pairCounts[t.toUpperCase()] ?? 0
      while (pairs > 0 && i < tokens.length && !/[A-Za-z]/.test(tokens[i])) {
        for (let p = 0; p < pairs; p++) {
          const x = Number.parseFloat(tokens[i++])
          const y = Number.parseFloat(tokens[i++])
          const mx = Math.round((2 * cx - x) * 100) / 100
          out.push(String(mx), String(y))
        }
      }
    }
  }
  return out.join(' ')
}

/** Build a closed bilaterally symmetric SVG path from right-side segments. */
function symmetricBodyPath(startY: number, segments: PathSegment[], cx = 100): string {
  const parts: string[] = [`M ${cx} ${startY}`]
  const pts: Array<{ x: number; y: number }> = [{ x: cx, y: startY }]
  for (const s of segments) {
    if (s.type === 'C') {
      parts.push(`C ${s.x1} ${s.y1} ${s.x2} ${s.y2} ${s.x} ${s.y}`)
      pts.push({ x: s.x, y: s.y })
    } else if (s.type === 'Q') {
      parts.push(`Q ${s.x1} ${s.y1} ${s.x} ${s.y}`)
      pts.push({ x: s.x, y: s.y })
    } else {
      parts.push(`L ${s.x} ${s.y}`)
      pts.push({ x: s.x, y: s.y })
    }
  }
  const mx = (v: number) => Math.round((2 * cx - v) * 100) / 100
  for (let i = segments.length - 1; i >= 0; i--) {
    const s = segments[i]
    const prev = pts[i]
    if (s.type === 'C') {
      parts.push(`C ${mx(s.x2)} ${s.y2} ${mx(s.x1)} ${s.y1} ${mx(prev.x)} ${prev.y}`)
    } else if (s.type === 'Q') {
      parts.push(`Q ${mx(s.x1)} ${s.y1} ${mx(prev.x)} ${prev.y}`)
    } else {
      parts.push(`L ${mx(prev.x)} ${prev.y}`)
    }
  }
  parts.push('Z')
  return parts.join(' ')
}

function pair(rightPath: string, cx = 100): string[] {
  return [rightPath, mirrorPathX(rightPath, cx)]
}

export interface AnatomyFigureGeometry {
  head: string
  body: string
  frontDetails: { clavicle: string; kneeCx: [number, number]; kneeCy: number }
  backDetails: { spineY1: number; spineY2: number }
  front: Partial<Record<MuscleId, string[]>>
  back: Partial<Record<MuscleId, string[]>>
}

// ─── Male silhouette & anatomical muscle paths ──────────────────────────────

const MALE_HEAD = symmetricBodyPath(13, [
  { type: 'C', x1: 112, y1: 13, x2: 117, y2: 22, x: 116, y: 35 },
  { type: 'C', x1: 115.5, y1: 45, x2: 113, y2: 53, x: 108, y: 59 },
  { type: 'C', x1: 105, y1: 62, x2: 102, y2: 63, x: 100, y: 63 },
])

const MALE_BODY = symmetricBodyPath(57, [
  { type: 'L', x: 110, y: 57 },
  { type: 'C', x1: 110, y1: 65, x2: 111, y2: 72, x: 115, y: 77 },
  { type: 'C', x1: 123, y1: 82, x2: 135, y2: 85, x: 146, y: 89 },
  { type: 'C', x1: 156, y1: 93, x2: 162, y2: 102, x: 162, y: 117 },
  { type: 'C', x1: 163, y1: 133, x2: 164, y2: 149, x: 165, y: 165 },
  { type: 'C', x1: 165, y1: 173, x2: 168, y2: 180, x: 170, y: 189 },
  { type: 'C', x1: 174, y1: 202, x2: 175, y2: 217, x: 174, y: 231 },
  { type: 'C', x1: 173, y1: 238, x2: 173, y2: 243, x: 173, y: 247 },
  { type: 'C', x1: 177, y1: 254, x2: 178, y2: 265, x: 175, y: 273 },
  { type: 'C', x1: 173, y1: 277, x2: 169, y2: 277, x: 167, y: 272 },
  { type: 'C', x1: 166, y1: 266, x2: 164, y2: 261, x: 162, y: 263 },
  { type: 'C', x1: 160, y1: 260, x2: 161, y2: 252, x: 163, y: 246 },
  { type: 'C', x1: 161, y1: 231, x2: 157, y2: 212, x: 153, y: 192 },
  { type: 'C', x1: 151, y1: 182, x2: 150, y2: 173, x: 149, y: 162 },
  { type: 'C', x1: 147, y1: 148, x2: 144, y2: 138, x: 140, y: 131 },
  { type: 'C', x1: 139, y1: 147, x2: 134, y2: 165, x: 130, y: 184 },
  { type: 'C', x1: 131, y1: 195, x2: 136, y2: 207, x: 138, y: 222 },
  { type: 'C', x1: 140, y1: 238, x2: 140, y2: 256, x: 138, y: 274 },
  { type: 'C', x1: 136, y1: 292, x2: 133, y2: 309, x: 130, y: 323 },
  { type: 'C', x1: 129, y1: 330, x2: 129, y2: 337, x: 131, y: 345 },
  { type: 'C', x1: 135, y1: 358, x2: 134, y2: 375, x: 129, y: 391 },
  { type: 'C', x1: 126, y1: 401, x2: 125, y2: 409, x: 125, y: 416 },
  { type: 'C', x1: 130, y1: 421, x2: 135, y2: 426, x: 133, y: 430 },
  { type: 'C', x1: 131, y1: 433, x2: 118, y2: 433, x: 115, y: 430 },
  { type: 'C', x1: 113, y1: 427, x2: 113, y2: 421, x: 115, y: 416 },
  { type: 'C', x1: 115, y1: 404, x2: 111, y2: 390, x: 111, y: 374 },
  { type: 'C', x1: 111, y1: 360, x2: 113, y2: 348, x: 115, y: 339 },
  { type: 'C', x1: 116, y1: 331, x2: 115, y2: 323, x: 113, y: 314 },
  { type: 'C', x1: 110, y1: 294, x2: 106, y2: 270, x: 103, y: 249 },
  { type: 'C', x1: 101.5, y1: 244, x2: 100.8, y2: 243, x: 100, y: 243 },
])

const MALE_FRONT: Partial<Record<MuscleId, string[]>> = {
  traps: pair('M 111 75 C 118 81 128 85 140 88 C 134 92 122 93 111 90 C 110 84 110 79 111 75 Z'),
  shoulders: pair('M 141 90 C 153 92 160 100 160 115 C 160 123 157 130 153 134 C 147 130 142 123 140 114 C 138 104 138 96 141 90 Z'),
  chest: pair('M 102 97 C 112 96 125 97 138 102 C 139 112 138 123 136 131 C 128 137 113 139 102 134 Z'),
  biceps: pair('M 143 128 C 148 133 154 135 159 133 C 161 147 161 160 158 172 C 154 174 151 171 149 163 C 147 151 145 139 143 128 Z'),
  forearms: pair('M 160 177 C 166 183 171 196 172 212 C 173 225 171 236 169 243 L 164 243 C 161 230 157 212 154 193 C 154 185 157 180 160 177 Z'),
  abs: [
    ...pair('M 101.5 140 C 106 140 110 141 113 142 C 114 147 114 152 113 156 L 101.5 156 Z'),
    ...pair('M 101.5 158.5 L 113 158.5 C 113.5 164 113 170 112 174 L 101.5 174 Z'),
    ...pair('M 101.5 176.5 L 112 176.5 C 112 182.5 111.5 188 110.5 192.5 L 101.5 192.5 Z'),
    ...pair('M 101.5 195 L 110.5 195 C 110 203 108.5 211 105.5 217 C 104 219.5 102.5 220.5 101.5 220.5 Z'),
  ],
  obliques: pair('M 115.5 142 C 123 141 131 138 136 135 C 134 151 130 167 128 184 C 129 193 133 202 135 212 C 127 216 118 215 113 207 C 114 187 115.5 164 115.5 142 Z'),
  quads: [
    ...pair('M 127.5 228 C 134 231 138 239 138.5 252 C 138.5 272 135.5 294 129.5 315 C 126.5 317 125 313 125.5 306 C 127 284 128 256 127.5 228 Z'),
    ...pair('M 115.5 230 C 120 227 124.5 228 126 235 C 127 258 126 287 123.5 316 C 121 320 117.5 320 116.5 315 C 114.5 288 114 257 115.5 230 Z'),
    ...pair('M 108 256 C 111.5 255 113.5 262 114.5 274 C 115.5 292 116 309 115 319 C 112 321 109 316 108.5 305 C 107.5 289 106.5 270 108 256 Z'),
  ],
  calves: [
    ...pair('M 124.5 349 C 129 351 132 358 132 368 C 131 380 128 392 124 401 C 122 399 122 391 123 380 C 124 369 124 358 124.5 349 Z'),
    ...pair('M 116 353 C 118.5 355 119 364 118.5 377 C 117.5 388 116 396 115 399 C 113 391 112 379 112 368 C 113 360 114 355 116 353 Z'),
  ],
}

const MALE_BACK: Partial<Record<MuscleId, string[]>> = {
  traps: [
    symmetricBodyPath(67, [
      { type: 'L', x: 109, y: 69 },
      { type: 'C', x1: 114, y1: 78, x2: 124, y2: 84, x: 136, y: 89 },
      { type: 'C', x1: 127, y1: 96, x2: 120, y2: 106, x: 114, y: 118 },
      { type: 'C', x1: 110, y1: 128, x2: 105, y2: 139, x: 100, y: 145 },
    ]),
  ],
  shoulders: pair('M 141 90 C 153 92 160 100 160 115 C 160 122 157 129 153 132 C 147 129 142 123 140 114 C 138 104 138 96 141 90 Z'),
  upper_back: pair('M 137.5 92 C 138.5 103 139.5 115 141 124 C 134 130 122 132 111.5 131 C 115.5 117 124.5 102 137.5 92 Z'),
  lats: pair('M 140 128 C 138 146 133 165 129 183 C 122 185 116 181 113 172 C 110 160 109 146 111 135 C 122 136 132 133 140 128 Z'),
  triceps: [
    ...pair('M 152.5 135 C 156.5 135 160 133 161.5 136 C 163 147 163 159 160 169 C 157 171 155 167 154 159 C 153 150 152.5 142 152.5 135 Z'),
    ...pair('M 144 130 C 147 133 150 135 151 139 C 152 150 153 162 153 172 C 150 173 148 169 147 161 C 145 150 144 139 144 130 Z'),
  ],
  forearms: pair('M 160 178 C 166 184 171 196 172 212 C 173 225 171 236 169 243 L 164 243 C 161 230 157 212 154 193 C 154 185 157 180 160 178 Z'),
  lower_back: pair('M 102 149 C 107 150 110 162 112 177 C 115 186 121 191 126 194 C 120 201 110 203 102 203 Z'),
  glutes: pair('M 102 206 C 112 205 123 200 132 206 C 138 214 139 229 136 241 C 131 250 119 254 109 251 C 104 249 102 244 102 238 Z'),
  hamstrings: [
    ...pair('M 121.5 255 C 127 254 133 252 136 250 C 136 273 133 298 128 320 C 125 323 122 320 122 313 C 122 293 122 273 121.5 255 Z'),
    ...pair('M 107 253 C 112 256 116 256 119.5 256 C 120.5 275 120.5 296 119.5 316 C 117 321 114 320 113 314 C 110 295 108 273 107 253 Z'),
  ],
  calves: [
    ...pair('M 122 344 C 127 344 131 349 132 359 C 132 371 129 384 124 396 C 122 397 121 391 121 382 C 121 369 121 355 122 344 Z'),
    ...pair('M 114 346 C 117 344 120 345 120 351 C 120 364 120 378 119 392 C 117 396 115 393 114 385 C 112 374 111 361 114 346 Z'),
  ],
}

// ─── Female silhouette & anatomical muscle paths ────────────────────────────

const FEMALE_HEAD = symmetricBodyPath(15, [
  { type: 'C', x1: 110.5, y1: 15, x2: 114, y2: 24, x: 113.5, y: 36 },
  { type: 'C', x1: 113, y1: 46, x2: 110, y2: 54, x: 105, y: 59 },
  { type: 'C', x1: 103, y1: 61, x2: 101.5, y2: 62, x: 100, y: 62 },
])

const FEMALE_BODY = symmetricBodyPath(57, [
  { type: 'L', x: 108, y: 57 },
  { type: 'C', x1: 108, y1: 65, x2: 109, y2: 73, x: 111, y: 78 },
  { type: 'C', x1: 117, y1: 83, x2: 127, y2: 87, x: 137, y: 91 },
  { type: 'C', x1: 146, y1: 95, x2: 151, y2: 103, x: 152, y: 116 },
  { type: 'C', x1: 153, y1: 131, x2: 155, y2: 147, x: 157, y: 163 },
  { type: 'C', x1: 158, y1: 172, x2: 160, y2: 179, x: 162, y: 188 },
  { type: 'C', x1: 165, y1: 201, x2: 167, y2: 215, x: 166, y: 229 },
  { type: 'C', x1: 166, y1: 237, x2: 166, y2: 243, x: 166, y: 247 },
  { type: 'C', x1: 169, y1: 254, x2: 170, y2: 264, x: 167, y: 272 },
  { type: 'C', x1: 165, y1: 276, x2: 162, y2: 276, x: 160, y: 271 },
  { type: 'C', x1: 159, y1: 265, x2: 158, y2: 260, x: 156, y: 262 },
  { type: 'C', x1: 154, y1: 259, x2: 155, y2: 252, x: 157, y: 246 },
  { type: 'C', x1: 155, y1: 231, x2: 151, y2: 212, x: 148, y: 192 },
  { type: 'C', x1: 146, y1: 182, x2: 145, y2: 173, x: 144, y: 162 },
  { type: 'C', x1: 142, y1: 149, x2: 138, y2: 138, x: 133, y: 132 },
  { type: 'C', x1: 132, y1: 147, x2: 125, y2: 164, x: 123, y: 181 },
  { type: 'C', x1: 127, y1: 194, x2: 139, y2: 207, x: 142, y: 226 },
  { type: 'C', x1: 143, y1: 243, x2: 141, y2: 260, x: 137, y: 277 },
  { type: 'C', x1: 134, y1: 294, x2: 130, y2: 310, x: 128, y: 324 },
  { type: 'C', x1: 127, y1: 331, x2: 127, y2: 338, x: 128, y: 345 },
  { type: 'C', x1: 131, y1: 358, x2: 130, y2: 374, x: 126, y: 390 },
  { type: 'C', x1: 123, y1: 400, x2: 122, y2: 409, x: 122, y: 416 },
  { type: 'C', x1: 126, y1: 421, x2: 130, y2: 426, x: 129, y: 430 },
  { type: 'C', x1: 127, y1: 432, x2: 116, y2: 432, x: 113, y: 429 },
  { type: 'C', x1: 111, y1: 426, x2: 111, y2: 421, x: 113, y: 416 },
  { type: 'C', x1: 113, y1: 404, x2: 110, y2: 390, x: 110, y: 374 },
  { type: 'C', x1: 110, y1: 360, x2: 112, y2: 348, x: 114, y: 339 },
  { type: 'C', x1: 115, y1: 331, x2: 114, y2: 323, x: 112, y: 314 },
  { type: 'C', x1: 109, y1: 294, x2: 106, y2: 270, x: 103, y: 250 },
  { type: 'C', x1: 101.5, y1: 246, x2: 100.8, y2: 245, x: 100, y: 245 },
])

const FEMALE_FRONT: Partial<Record<MuscleId, string[]>> = {
  traps: pair('M 109 77 C 115 83 123 87 133 90 C 127 94 118 94 110 91 C 109 85 109 81 109 77 Z'),
  shoulders: pair('M 134 92 C 144 94 150 102 150 115 C 150 123 148 129 144 133 C 139 130 135 123 133 114 C 131 105 131 97 134 92 Z'),
  chest: pair('M 102 98 C 111 97 122 98 131 103 C 132 113 131 124 127 132 C 120 137 110 137 102 132 Z'),
  biceps: pair('M 136 129 C 141 133 146 135 151 133 C 153 146 154 159 152 171 C 148 173 145 170 144 162 C 141 151 139 140 136 129 Z'),
  forearms: pair('M 154 177 C 159 183 163 195 164 211 C 165 224 164 235 162 242 L 157 242 C 155 229 151 212 148 192 C 148 185 151 180 154 177 Z'),
  abs: [
    ...pair('M 101.5 140 C 105 140 108 141 110.5 142 C 111 147 111 152 110 156 L 101.5 156 Z'),
    ...pair('M 101.5 158.5 L 110 158.5 C 110.5 164 110 170 109.5 174 L 101.5 174 Z'),
    ...pair('M 101.5 176.5 L 109.5 176.5 C 109.5 182.5 109 188 108 192.5 L 101.5 192.5 Z'),
    ...pair('M 101.5 195 L 108 195 C 107.5 203 106.5 211 104.5 217 C 103.5 219.5 102.5 220.5 101.5 220.5 Z'),
  ],
  obliques: pair('M 113 142 C 119 141 125 139 129 136 C 127 151 123 165 121 181 C 123 190 129 200 133 211 C 126 215 117 214 112 206 C 112 187 113 164 113 142 Z'),
  quads: [
    ...pair('M 127.5 228 C 134.5 231 139.5 240 140 253 C 139 273 134 295 128 315 C 125 317 123.5 314 124 307 C 126 285 128 256 127.5 228 Z'),
    ...pair('M 115.5 230 C 120 228 124.5 229 126 236 C 126.5 258 125 287 122 316 C 119.5 320 116.5 320 115.5 315 C 114 288 114 257 115.5 230 Z'),
    ...pair('M 108 257 C 111.5 256 113.5 263 114.5 275 C 115.5 293 115.5 309 114.5 319 C 112 321 109 316 108.5 306 C 107.5 290 106.5 271 108 257 Z'),
  ],
  calves: [
    ...pair('M 123 350 C 127 352 129 359 129 369 C 128 380 125 392 122 400 C 120 398 120 390 121 380 C 122 369 122 359 123 350 Z'),
    ...pair('M 115 354 C 117 356 118 365 117 377 C 116 388 115 395 114 398 C 112 390 111 378 111 368 C 112 360 113 356 115 354 Z'),
  ],
}

const FEMALE_BACK: Partial<Record<MuscleId, string[]>> = {
  traps: [
    symmetricBodyPath(67, [
      { type: 'L', x: 107, y: 69 },
      { type: 'C', x1: 111, y1: 78, x2: 120, y2: 85, x: 130, y: 90 },
      { type: 'C', x1: 122, y1: 97, x2: 115, y2: 106, x: 111, y: 118 },
      { type: 'C', x1: 107, y1: 127, x2: 104, y2: 137, x: 100, y: 143 },
    ]),
  ],
  shoulders: pair('M 134 92 C 144 94 150 102 150 115 C 150 122 148 128 144 131 C 139 128 135 122 133 114 C 131 105 131 97 134 92 Z'),
  upper_back: pair('M 131.5 93 C 132.5 104 133.5 115 135 124 C 129 129 119 131 109.5 130 C 113.5 116 120.5 103 131.5 93 Z'),
  lats: pair('M 133 128 C 130 146 125 164 121 180 C 116 182 112 178 110 170 C 108 159 108 146 109 134 C 118 135 126 132 133 128 Z'),
  triceps: [
    ...pair('M 145 135 C 149 135 152 133 153 136 C 155 147 156 158 154 168 C 151 170 149 166 148 158 C 147 149 146 142 145 135 Z'),
    ...pair('M 138 131 C 141 134 143 136 144 140 C 145 150 146 161 146 171 C 144 172 142 168 141 160 C 139 150 138 140 138 131 Z'),
  ],
  forearms: pair('M 154 178 C 159 184 163 195 164 211 C 165 224 164 235 162 242 L 157 242 C 155 229 151 212 148 192 C 148 185 151 180 154 178 Z'),
  lower_back: pair('M 102 147 C 106 148 109 160 110 174 C 113 183 118 189 123 192 C 117 199 108 201 102 201 Z'),
  glutes: pair('M 102 204 C 113 203 125 199 135 207 C 142 217 143 234 139 247 C 132 257 119 260 108 256 C 104 254 102 248 102 241 Z'),
  hamstrings: [
    ...pair('M 120.5 259 C 127 258 134 256 138 253 C 137 275 132 299 126 320 C 123 323 121 320 121 313 C 121 294 121 276 120.5 259 Z'),
    ...pair('M 107 257 C 111 260 115 260 118.5 260 C 119.5 278 119.5 298 118.5 317 C 116 321 113 320 112 314 C 109 296 107 276 107 257 Z'),
  ],
  calves: [
    ...pair('M 121 345 C 125 345 129 350 129 360 C 129 371 126 384 122 396 C 120 397 119 391 119 382 C 120 369 120 356 121 345 Z'),
    ...pair('M 113 347 C 116 345 118 346 118 352 C 118 364 118 378 117 391 C 115 395 114 392 113 385 C 111 374 110 361 113 347 Z'),
  ],
}

export const ANATOMY_FIGURES: Record<AnatomyFigure, AnatomyFigureGeometry> = {
  male: {
    head: MALE_HEAD,
    body: MALE_BODY,
    frontDetails: { clavicle: 'M 88 94 Q 100 98 112 94', kneeCx: [80, 120], kneeCy: 332 },
    backDetails: { spineY1: 84, spineY2: 202 },
    front: MALE_FRONT,
    back: MALE_BACK,
  },
  female: {
    head: FEMALE_HEAD,
    body: FEMALE_BODY,
    frontDetails: { clavicle: 'M 89 95 Q 100 98 111 95', kneeCx: [80, 120], kneeCy: 333 },
    backDetails: { spineY1: 84, spineY2: 200 },
    front: FEMALE_FRONT,
    back: FEMALE_BACK,
  },
}

// ─── Segmental body composition mapping (HUD-565) ───────────────────────────
// Reuses ANATOMY_FIGURES' bilateral muscle paths without duplicating coordinates.
// Every paired muscle in ANATOMY_FIGURES is built by `pair(viewerRightPath)`, so:
//   - even index (0, 2, ...) sits on viewer's right (x >= 100)
//   - odd  index (1, 3, ...) sits on viewer's left  (x <= 100)
// Anatomically:
//   - Front view (figure faces viewer): viewer's right = anatomical LEFT; viewer's left = anatomical RIGHT.
//   - Back view  (back faces viewer):   viewer's right = anatomical RIGHT; viewer's left = anatomical LEFT.

export type BodySegmentId = 'torso' | 'left_arm' | 'right_arm' | 'left_leg' | 'right_leg'

export const BODY_SEGMENT_IDS: readonly BodySegmentId[] = [
  'torso',
  'left_arm',
  'right_arm',
  'left_leg',
  'right_leg',
] as const

export const BODY_SEGMENT_LABELS: Record<BodySegmentId, string> = {
  torso: 'Torso',
  left_arm: 'Left arm',
  right_arm: 'Right arm',
  left_leg: 'Left leg',
  right_leg: 'Right leg',
}

export const BODY_SEGMENT_POSITIONS: Record<BodySegmentId, number> = {
  torso: 12,
  left_arm: 3,
  right_arm: 2,
  left_leg: 10,
  right_leg: 11,
}

const TORSO_FRONT_MUSCLES: readonly MuscleId[] = ['traps', 'chest', 'abs', 'obliques']
const TORSO_BACK_MUSCLES: readonly MuscleId[] = ['traps', 'upper_back', 'lats', 'lower_back']
const ARM_FRONT_MUSCLES: readonly MuscleId[] = ['shoulders', 'biceps', 'forearms']
const ARM_BACK_MUSCLES: readonly MuscleId[] = ['shoulders', 'triceps', 'forearms']
const LEG_FRONT_MUSCLES: readonly MuscleId[] = ['quads', 'calves']
const LEG_BACK_MUSCLES: readonly MuscleId[] = ['glutes', 'hamstrings', 'calves']

function pickSidePaths(
  regions: Partial<Record<MuscleId, string[]>>,
  muscles: readonly MuscleId[],
  viewerSide: 'right' | 'left',
): string[] {
  const parity = viewerSide === 'right' ? 0 : 1
  const out: string[] = []
  for (const m of muscles) {
    const paths = regions[m]
    if (!paths) continue
    for (let i = 0; i < paths.length; i++) {
      if (i % 2 === parity) out.push(paths[i])
    }
  }
  return out
}

function collectAllPaths(
  regions: Partial<Record<MuscleId, string[]>>,
  muscles: readonly MuscleId[],
): string[] {
  const out: string[] = []
  for (const m of muscles) {
    const paths = regions[m]
    if (paths) out.push(...paths)
  }
  return out
}

/** Return the SVG paths belonging to each of the 5 Withings body segments
 *  for a given anatomy silhouette and face (`front` or `back`). */
export function getSegmentPaths(
  figure: AnatomyFigure,
  view: 'front' | 'back',
): Record<BodySegmentId, string[]> {
  const geom = ANATOMY_FIGURES[figure]
  const regions = view === 'front' ? geom.front : geom.back
  const torsoMuscles = view === 'front' ? TORSO_FRONT_MUSCLES : TORSO_BACK_MUSCLES
  const armMuscles = view === 'front' ? ARM_FRONT_MUSCLES : ARM_BACK_MUSCLES
  const legMuscles = view === 'front' ? LEG_FRONT_MUSCLES : LEG_BACK_MUSCLES

  // Front view: viewer right (x >= 100) is anatomical LEFT.
  // Back view:  viewer right (x >= 100) is anatomical RIGHT.
  const leftSide: 'right' | 'left' = view === 'front' ? 'right' : 'left'
  const rightSide: 'right' | 'left' = view === 'front' ? 'left' : 'right'

  return {
    torso: collectAllPaths(regions, torsoMuscles),
    left_arm: pickSidePaths(regions, armMuscles, leftSide),
    right_arm: pickSidePaths(regions, armMuscles, rightSide),
    left_leg: pickSidePaths(regions, legMuscles, leftSide),
    right_leg: pickSidePaths(regions, legMuscles, rightSide),
  }
}

/** ViewBox (0 0 200 440) anchor centers for subtle callout dots on each face. */
export const SEGMENT_ANCHORS: Record<'front' | 'back', Record<BodySegmentId, { x: number; y: number }>> = {
  front: {
    torso: { x: 100, y: 152 },
    left_arm: { x: 156, y: 154 },
    right_arm: { x: 44, y: 154 },
    left_leg: { x: 123, y: 282 },
    right_leg: { x: 77, y: 282 },
  },
  back: {
    torso: { x: 100, y: 148 },
    left_arm: { x: 44, y: 154 },
    right_arm: { x: 156, y: 154 },
    left_leg: { x: 77, y: 282 },
    right_leg: { x: 123, y: 282 },
  },
}
