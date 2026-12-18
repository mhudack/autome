/**
 * Physiological body-fat & muscularity morphing for the CC0 MakeHuman 3D
 * anatomical écorché mesh (`body-mesh.bin` v2).
 *
 * Maps actual Withings segmental `fat_ratio` % (sex-specific clinical bands)
 * and relative muscularity into:
 *   - `fatMorph` (`[-0.35, +1.00]`): drives MakeHuman `maxweight`/`minweight` vertex deltas
 *   - `muscleMorph` (`[0.12, 0.80]`): drives MakeHuman `maxmuscle` + sculpted muscle relief deltas
 *   - `definition` (`[0.14, 1.00]`): modulates shader normal-map relief, fiber striation contrast,
 *     inter-muscular cleft depth, and subcutaneous adipose smoothing.
 */

import type { AnatomyFigure } from '../hooks/useWorkouts'
import type { BodySegmentId } from '../components/workouts/muscleAnatomyPaths'

const MAX_VERTEX_COUNT = 262_144
const MAX_SMOOTH_PASSES = 16

export type SegmentFatMap = Partial<Record<BodySegmentId, number | null | undefined>>

export interface BodyMorphParams {
  /** Indexed by Withings segId 0..5 (0 = head/hands/feet, 1 = torso, 2 = L arm, 3 = R arm, 4 = L leg, 5 = R leg). */
  fatMorph: Float32Array
  muscleMorph: Float32Array
  definition: Float32Array
  /** Whole-body representative fat % (used for head/neck continuity & diagnostics). */
  wholeBodyFatPct: number | null
}

function clamp(v: number, lo: number, hi: number): number {
  return v < lo ? lo : v > hi ? hi : v
}

/**
 * Convert one segment's `fat_ratio` % into `(fatMorph, muscleMorph, definition)`
 * using sex-specific physiological body-fat anchors:
 *   - Male:   8% shredded -> 15% athletic baseline -> 22% moderate -> 32%+ fuller
 *   - Female: 16% shredded -> 23% athletic baseline -> 30% moderate -> 40%+ fuller
 */
export function bodyFatToMorphTriplet(
  fatPct: number | null | undefined,
  figure: AnatomyFigure,
): [number, number, number] {
  if (fatPct == null || !Number.isFinite(fatPct)) {
    // Athletic écorché default when segmental fat_ratio isn't available
    return [0.0, 0.38, 0.78]
  }
  const leanAnchor = figure === 'female' ? 16 : 8
  const baseAnchor = figure === 'female' ? 23 : 15
  const highAnchor = figure === 'female' ? 40 : 32
  const f = clamp(fatPct, leanAnchor - 4, highAnchor + 8)

  // Normalized fat axis: -0.35 at ultra-lean, 0.0 at athletic baseline, +0.95 at highAnchor
  let fatMorph: number
  if (f <= baseAnchor) {
    const t = clamp((f - leanAnchor) / Math.max(1, baseAnchor - leanAnchor), 0, 1)
    fatMorph = -0.35 + t * 0.35
  } else {
    const t = clamp((f - baseAnchor) / Math.max(1, highAnchor - baseAnchor), 0, 1.15)
    fatMorph = clamp(t * 0.92, 0, 1.0)
  }

  // Sculpted muscle relief peaks in lean-to-athletic band, tapers slightly as subcutaneous layer thickens
  const fatSpanNorm = clamp((f - leanAnchor) / Math.max(1, highAnchor - leanAnchor), 0, 1)
  const definition = clamp(1.0 - 0.84 * Math.pow(fatSpanNorm, 0.92), 0.14, 1.0)
  const muscleMorph = clamp(0.72 - 0.56 * fatSpanNorm, 0.12, 0.80)

  return [fatMorph, muscleMorph, definition]
}

/** Build per-segment morph & definition parameters from actual Withings segmental fat %. */
export function computeSegmentBodyParams(
  figure: AnatomyFigure,
  segmentFatPct?: SegmentFatMap | null,
  wholeBodyFatPct?: number | null,
): BodyMorphParams {
  const fatMorph = new Float32Array(6)
  const muscleMorph = new Float32Array(6)
  const definition = new Float32Array(6)

  const segOrder: BodySegmentId[] = ['torso', 'left_arm', 'right_arm', 'left_leg', 'right_leg']
  const validVals: number[] = []
  for (const id of segOrder) {
    const v = segmentFatPct?.[id]
    if (v != null && Number.isFinite(v)) validVals.push(v)
  }
  const rawRep =
    wholeBodyFatPct != null && Number.isFinite(wholeBodyFatPct)
      ? wholeBodyFatPct
      : validVals.length > 0
        ? validVals.reduce((a, b) => a + b, 0) / validVals.length
        : null
  const repFat = rawRep != null && Number.isFinite(rawRep) ? rawRep : null

  // Segment 0 (head/neck/hands/feet) follows whole-body representative fat % (damped)
  const [f0, m0, d0] = bodyFatToMorphTriplet(repFat, figure)
  fatMorph[0] = f0 * 0.55
  muscleMorph[0] = m0 * 0.65
  definition[0] = d0

  for (let i = 0; i < segOrder.length; i++) {
    const raw = segmentFatPct?.[segOrder[i]]
    const effectiveFat = raw != null && Number.isFinite(raw) ? raw : repFat
    const [fm, mm, df] = bodyFatToMorphTriplet(effectiveFat, figure)
    fatMorph[i + 1] = fm
    muscleMorph[i + 1] = mm
    definition[i + 1] = df
  }

  return { fatMorph, muscleMorph, definition, wholeBodyFatPct: repFat }
}

/**
 * Precompute 1-ring smoothed segment ownership weights (`vertexCount * 6` floats)
 * so morphing adjacent segments (e.g. torso vs arms/legs) transitions smoothly
 * across shoulder and hip joints with zero seam or crease.
 */
export function buildSmoothVertexSegWeights(
  vertexCount: number,
  indices: Uint16Array,
  vertexSegIds: Uint8Array,
  smoothPasses = 3,
): Float32Array {
  if (!Number.isInteger(vertexCount) || vertexCount <= 0 || vertexCount > MAX_VERTEX_COUNT) {
    return new Float32Array(0)
  }
  let cur = new Float32Array(vertexCount * 6)
  for (let i = 0; i < vertexCount; i++) {
    const rawSeg = i < vertexSegIds.length ? vertexSegIds[i] : 0
    const s = rawSeg >= 0 && rawSeg < 6 ? rawSeg : 0
    cur[i * 6 + s] = 1
  }
  const passes = Number.isFinite(smoothPasses) ? clamp(Math.floor(smoothPasses), 0, MAX_SMOOTH_PASSES) : 0
  if (passes <= 0 || indices.length < 3) return cur

  const deg = new Uint32Array(vertexCount)
  const ic = indices.length - (indices.length % 3)
  for (let t = 0; t < ic; t += 3) {
    const a = indices[t]
    const b = indices[t + 1]
    const c = indices[t + 2]
    if (a >= vertexCount || b >= vertexCount || c >= vertexCount) continue
    deg[a] += 2
    deg[b] += 2
    deg[c] += 2
  }

  let next = new Float32Array(vertexCount * 6)
  for (let pass = 0; pass < passes; pass++) {
    next.fill(0)
    for (let t = 0; t < ic; t += 3) {
      const a = indices[t]
      const b = indices[t + 1]
      const c = indices[t + 2]
      if (a >= vertexCount || b >= vertexCount || c >= vertexCount) continue
      const a6 = a * 6
      const b6 = b * 6
      const c6 = c * 6
      for (let s = 0; s < 6; s++) {
        const va = cur[a6 + s]
        const vb = cur[b6 + s]
        const vc = cur[c6 + s]
        next[a6 + s] += vb + vc
        next[b6 + s] += va + vc
        next[c6 + s] += va + vb
      }
    }
    for (let i = 0; i < vertexCount; i++) {
      const d = deg[i]
      const i6 = i * 6
      if (d === 0) {
        for (let s = 0; s < 6; s++) next[i6 + s] = cur[i6 + s]
      } else {
        const inv = 1 / (d + 2)
        for (let s = 0; s < 6; s++) {
          next[i6 + s] = (cur[i6 + s] * 2 + next[i6 + s]) * inv
        }
      }
    }
    const tmp = cur
    cur = next
    next = tmp
  }
  return cur
}

/**
 * Apply MakeHuman CC0 fat + sculpted muscle morph deltas to `basePositions`
 * into `outPositions`, then recompute smooth unit vertex normals in `outNormals`.
 */
export function applyBodyMorph(
  vertexCount: number,
  indices: Uint16Array,
  basePositions: Float32Array,
  fatDelta: Float32Array | null,
  muscleDelta: Float32Array | null,
  smoothSegWeights: Float32Array,
  params: BodyMorphParams,
  outPositions: Float32Array,
  outNormals: Float32Array,
): void {
  if (
    !Number.isInteger(vertexCount) ||
    vertexCount <= 0 ||
    vertexCount > MAX_VERTEX_COUNT ||
    basePositions.length < vertexCount * 3 ||
    outPositions.length < vertexCount * 3 ||
    outNormals.length < vertexCount * 3 ||
    smoothSegWeights.length < vertexCount * 6
  ) {
    return
  }

  const safeFatDelta = fatDelta && fatDelta.length >= vertexCount * 3 ? fatDelta : null
  const safeMusDelta = muscleDelta && muscleDelta.length >= vertexCount * 3 ? muscleDelta : null

  const fm = new Float32Array(6)
  const mm = new Float32Array(6)
  for (let s = 0; s < 6; s++) {
    const fv = s < params.fatMorph.length ? params.fatMorph[s] : 0
    const mv = s < params.muscleMorph.length ? params.muscleMorph[s] : 0
    fm[s] = Number.isFinite(fv) ? clamp(fv, -1, 2) : 0
    mm[s] = Number.isFinite(mv) ? clamp(mv, -1, 2) : 0
  }

  if (!safeFatDelta && !safeMusDelta) {
    outPositions.set(basePositions.subarray(0, vertexCount * 3))
  } else {
    for (let i = 0; i < vertexCount; i++) {
      const i6 = i * 6
      const fw =
        smoothSegWeights[i6] * fm[0] +
        smoothSegWeights[i6 + 1] * fm[1] +
        smoothSegWeights[i6 + 2] * fm[2] +
        smoothSegWeights[i6 + 3] * fm[3] +
        smoothSegWeights[i6 + 4] * fm[4] +
        smoothSegWeights[i6 + 5] * fm[5]
      const mw =
        smoothSegWeights[i6] * mm[0] +
        smoothSegWeights[i6 + 1] * mm[1] +
        smoothSegWeights[i6 + 2] * mm[2] +
        smoothSegWeights[i6 + 3] * mm[3] +
        smoothSegWeights[i6 + 4] * mm[4] +
        smoothSegWeights[i6 + 5] * mm[5]
      const i3 = i * 3
      let px = basePositions[i3]
      let py = basePositions[i3 + 1]
      let pz = basePositions[i3 + 2]
      if (safeFatDelta) {
        px += fw * safeFatDelta[i3]
        py += fw * safeFatDelta[i3 + 1]
        pz += fw * safeFatDelta[i3 + 2]
      }
      if (safeMusDelta) {
        px += mw * safeMusDelta[i3]
        py += mw * safeMusDelta[i3 + 1]
        pz += mw * safeMusDelta[i3 + 2]
      }
      outPositions[i3] = px
      outPositions[i3 + 1] = py
      outPositions[i3 + 2] = pz
    }
  }

  // Recompute smooth area-weighted vertex normals for the morphed surface
  outNormals.fill(0, 0, vertexCount * 3)
  const ic = indices.length - (indices.length % 3)
  for (let t = 0; t < ic; t += 3) {
    const i0 = indices[t]
    const i1 = indices[t + 1]
    const i2 = indices[t + 2]
    if (i0 >= vertexCount || i1 >= vertexCount || i2 >= vertexCount) continue
    const a3 = i0 * 3
    const b3 = i1 * 3
    const c3 = i2 * 3
    const ax = outPositions[a3]
    const ay = outPositions[a3 + 1]
    const az = outPositions[a3 + 2]
    const e1x = outPositions[b3] - ax
    const e1y = outPositions[b3 + 1] - ay
    const e1z = outPositions[b3 + 2] - az
    const e2x = outPositions[c3] - ax
    const e2y = outPositions[c3 + 1] - ay
    const e2z = outPositions[c3 + 2] - az
    const fnx = e1y * e2z - e1z * e2y
    const fny = e1z * e2x - e1x * e2z
    const fnz = e1x * e2y - e1y * e2x
    outNormals[a3] += fnx
    outNormals[a3 + 1] += fny
    outNormals[a3 + 2] += fnz
    outNormals[b3] += fnx
    outNormals[b3 + 1] += fny
    outNormals[b3 + 2] += fnz
    outNormals[c3] += fnx
    outNormals[c3 + 1] += fny
    outNormals[c3 + 2] += fnz
  }
  for (let i = 0; i < vertexCount; i++) {
    const i3 = i * 3
    const nx = outNormals[i3]
    const ny = outNormals[i3 + 1]
    const nz = outNormals[i3 + 2]
    const len = Math.hypot(nx, ny, nz)
    if (Number.isFinite(len) && len > 1e-8) {
      const inv = 1 / len
      outNormals[i3] = nx * inv
      outNormals[i3 + 1] = ny * inv
      outNormals[i3 + 2] = nz * inv
    } else {
      outNormals[i3] = 0
      outNormals[i3 + 1] = 0
      outNormals[i3 + 2] = 1
    }
  }
}
