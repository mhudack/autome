/**
 * Pure-TypeScript Canvas 2D software z-buffer rasterizer for the CC0 MakeHuman
 * 3D anatomical mesh (`body-mesh.bin` + `1024×1024` RGB muscle map).
 *
 * Used automatically by `HumanBody3D.tsx` whenever WebGL is unavailable (e.g.
 * Chromium/Chrome with `--disable-gpu` and no SwiftShader fallback, VMs, or
 * lost WebGL contexts) so every browser gets the same interactive 360° matte
 * editorial anatomical figure with zero dead-end fallback banners.
 */

export interface SoftwareMeshInput {
  vertexCount: number
  indexCount: number
  indices: Uint16Array
  uvs: Float32Array
  positions: Float32Array
  normals: Float32Array
  vertexSegIds: Uint8Array
  vertexMuscleIds: Uint8Array
}

export interface SoftwareMuscleMap {
  width: number
  height: number
  /** RGBA byte buffer of length `width * height * 4` (top-to-bottom PNG layout). */
  data: Uint8ClampedArray
}

export interface SoftwareRenderStyle {
  /** 6 hex colors for segment IDs 0..5 (0 = neutral head/hands/feet, 1..5 = Withings segments). */
  segHexColors: readonly [string, string, string, string, string, string]
  frameHex: string
  inkHex: string
  selectedSeg: number
  hoveredSeg: number
  dark: boolean
  /** Length-16 worked-muscle intensities in `[0, 1]` indexed by canonical muscle ID `0..15`. */
  muscleLoadById: Float32Array
  /** Optional length-6 anatomical definition `[0.14..1.0]` per segment driven by Withings body fat %. */
  segDefinition?: Float32Array
  /** True when active metric is `fat_ratio` or `fat_mass` (shifts subcutaneous warmth toward golden amber). */
  isFatMetric?: boolean
}

export interface SoftwareCameraParams {
  yaw: number
  pitch: number
  lookY: number
  distance: number
  fovDeg?: number
}

export interface CameraBasis {
  eyeX: number
  eyeY: number
  eyeZ: number
  rx: number
  ry: number
  rz: number
  ux: number
  uy: number
  uz: number
  fx: number
  fy: number
  fz: number
  projX: number
  projY: number
  halfW: number
  halfH: number
}

export interface SoftwareRenderBuffers {
  width: number
  height: number
  rgba: Uint8ClampedArray
  zBuf: Float32Array
  hitSeg: Uint8Array
  /** Reusable per-vertex scratch arrays to avoid per-frame allocations while orbiting. */
  vCap: number
  sx: Float32Array
  sy: Float32Array
  invZ: Float32Array
  shade: Float32Array
  vLoad: Float32Array
}

// Match the WebGL studio lights in `HumanBody3D.tsx`:
// key = normalize(0.42, 0.62, 0.66), fill = normalize(-0.55, 0.25, 0.55)
const KEY_LEN = Math.hypot(0.42, 0.62, 0.66)
const KEY_X = 0.42 / KEY_LEN
const KEY_Y = 0.62 / KEY_LEN
const KEY_Z = 0.66 / KEY_LEN

const FILL_LEN = Math.hypot(-0.55, 0.25, 0.55)
const FILL_X = -0.55 / FILL_LEN
const FILL_Y = 0.25 / FILL_LEN
const FILL_Z = 0.55 / FILL_LEN

const NEAR_CLIP = 0.1
const MAX_BUFFER_DIM = 4096
const MAX_VERTEX_COUNT = 262_144
const SRGB_LUT_MAX = 4095
const LIN_TO_SRGB = new Uint8Array(SRGB_LUT_MAX + 1)
for (let i = 0; i <= SRGB_LUT_MAX; i++) {
  const lin = i / SRGB_LUT_MAX
  const srgb = lin <= 0.0031308 ? lin * 12.92 : 1.055 * Math.pow(lin, 1 / 2.4) - 0.055
  LIN_TO_SRGB[i] = Math.min(255, Math.max(0, Math.round(srgb * 255)))
}

function srgbByteToLinear(byteVal: number): number {
  const c = byteVal / 255
  return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4)
}

function clampInt(value: number, lo: number, hi: number, fallback: number): number {
  if (!Number.isFinite(value)) return fallback
  const floored = Math.floor(value)
  if (floored < lo) return lo
  if (floored > hi) return hi
  return floored
}

/** Parse `#rgb` or `#rrggbb` into linear RGB `[r, g, b]` matching `THREE.Color`. */
export function parseHexToLinearRgb(hex: string, fallback = '#dc2626'): [number, number, number] {
  const safeFallback = typeof fallback === 'string' && fallback.trim() ? fallback : '#dc2626'
  const input = typeof hex === 'string' && hex.trim() ? hex : safeFallback
  const raw = input.trim().replace(/^#/, '')
  let rByte = 220
  let gByte = 38
  let bByte = 38
  if (raw.length === 6 && /^[0-9a-fA-F]{6}$/.test(raw)) {
    const n = parseInt(raw, 16)
    rByte = (n >> 16) & 255
    gByte = (n >> 8) & 255
    bByte = n & 255
  } else if (raw.length === 3 && /^[0-9a-fA-F]{3}$/.test(raw)) {
    rByte = parseInt(raw[0] + raw[0], 16)
    gByte = parseInt(raw[1] + raw[1], 16)
    bByte = parseInt(raw[2] + raw[2], 16)
  } else if (input !== safeFallback) {
    return parseHexToLinearRgb(safeFallback, '#dc2626')
  }
  return [srgbByteToLinear(rByte), srgbByteToLinear(gByte), srgbByteToLinear(bByte)]
}

export function createSoftwareBuffers(
  width: number,
  height: number,
  vertexCount = 16384,
): SoftwareRenderBuffers {
  const w = clampInt(width, 1, MAX_BUFFER_DIM, 1)
  const h = clampInt(height, 1, MAX_BUFFER_DIM, 1)
  const vCap = clampInt(vertexCount, 1, MAX_VERTEX_COUNT, 16384)
  return {
    width: w,
    height: h,
    rgba: new Uint8ClampedArray(w * h * 4),
    zBuf: new Float32Array(w * h),
    hitSeg: new Uint8Array(w * h),
    vCap,
    sx: new Float32Array(vCap),
    sy: new Float32Array(vCap),
    invZ: new Float32Array(vCap),
    shade: new Float32Array(vCap),
    vLoad: new Float32Array(vCap),
  }
}

export function ensureSoftwareBuffers(
  existing: SoftwareRenderBuffers | null,
  width: number,
  height: number,
  vertexCount: number,
): SoftwareRenderBuffers {
  const w = clampInt(width, 1, MAX_BUFFER_DIM, 1)
  const h = clampInt(height, 1, MAX_BUFFER_DIM, 1)
  const neededV = clampInt(vertexCount, 1, MAX_VERTEX_COUNT, 1)
  if (!existing || existing.width !== w || existing.height !== h) {
    const existingCap = existing && Number.isFinite(existing.vCap) ? existing.vCap : 0
    return createSoftwareBuffers(w, h, Math.max(neededV, existingCap))
  }
  if (existing.vCap < neededV || existing.sx.length < neededV) {
    existing.vCap = neededV
    existing.sx = new Float32Array(neededV)
    existing.sy = new Float32Array(neededV)
    existing.invZ = new Float32Array(neededV)
    existing.shade = new Float32Array(neededV)
    existing.vLoad = new Float32Array(neededV)
  }
  return existing
}

/** Build right-handed Three.js-compatible lookAt camera basis + perspective projection. */
export function buildCameraBasis(
  cam: SoftwareCameraParams,
  width: number,
  height: number,
): CameraBasis {
  const safeW = Number.isFinite(width) ? Math.max(1, width) : 1
  const safeH = Number.isFinite(height) ? Math.max(1, height) : 1
  const rawFov = cam.fovDeg ?? 30
  const clampedFov = Number.isFinite(rawFov) ? Math.min(179, Math.max(1, rawFov)) : 30
  const fovRad = (clampedFov * Math.PI) / 180
  const cosP = Math.cos(cam.pitch)
  const eyeX = Math.sin(cam.yaw) * cosP * cam.distance
  const eyeY = cam.lookY + Math.sin(cam.pitch) * cam.distance
  const eyeZ = Math.cos(cam.yaw) * cosP * cam.distance

  // f = normalize(eye - target) (camera +Z points back toward eye)
  let fx = eyeX
  let fy = eyeY - cam.lookY
  let fz = eyeZ
  const fLen = Math.hypot(fx, fy, fz) || 1
  fx /= fLen
  fy /= fLen
  fz /= fLen

  // r = normalize(cross((0, 1, 0), f)) = (fz, 0, -fx)
  let rx = fz
  let ry = 0
  let rz = -fx
  const rLen = Math.hypot(rx, ry, rz)
  if (rLen > 1e-6) {
    rx /= rLen
    rz /= rLen
  } else {
    rx = 1
    ry = 0
    rz = 0
  }

  // u = cross(f, r)
  const ux = fy * rz - fz * ry
  const uy = fz * rx - fx * rz
  const uz = fx * ry - fy * rx

  const tanHalf = Math.tan(fovRad * 0.5)
  const projY = 1 / tanHalf
  const aspect = safeW / safeH
  const projX = projY / aspect

  return {
    eyeX,
    eyeY,
    eyeZ,
    rx,
    ry,
    rz,
    ux,
    uy,
    uz,
    fx,
    fy,
    fz,
    projX,
    projY,
    halfW: safeW * 0.5,
    halfH: safeH * 0.5,
  }
}

/** Project a 3D world point to 2D canvas coordinates `[sx, sy, depth]`, or `null` if behind camera. */
export function projectWorldPoint(
  basis: CameraBasis,
  x: number,
  y: number,
  z: number,
): [number, number, number] | null {
  const dx = x - basis.eyeX
  const dy = y - basis.eyeY
  const dz = z - basis.eyeZ
  const vx = basis.rx * dx + basis.ry * dy + basis.rz * dz
  const vy = basis.ux * dx + basis.uy * dy + basis.uz * dz
  const vz = basis.fx * dx + basis.fy * dy + basis.fz * dz
  const depth = -vz
  if (depth <= NEAR_CLIP) return null
  const invD = 1 / depth
  const sx = (vx * basis.projX * invD + 1) * basis.halfW
  const sy = (1 - vy * basis.projY * invD) * basis.halfH
  return [sx, sy, depth]
}

/**
 * Rasterize one frame of the sculpted 3D human body into `buffers.rgba` (RGBA
 * with transparent background outside the figure) and `buffers.hitSeg` (per-pixel
 * Withings segment ID `0..5` for instant O(1) hover/click hit-testing).
 */
export function rasterizeBodyFrame(
  mesh: SoftwareMeshInput,
  muscleMap: SoftwareMuscleMap,
  cam: SoftwareCameraParams,
  style: SoftwareRenderStyle,
  buffers: SoftwareRenderBuffers,
): CameraBasis {
  const { width, height, rgba, zBuf, hitSeg } = buffers
  const basis = buildCameraBasis(cam, width, height)

  rgba.fill(0)
  zBuf.fill(Infinity)
  hitSeg.fill(0)

  const pxCount = width * height
  if (
    !Number.isInteger(width) ||
    !Number.isInteger(height) ||
    width <= 0 ||
    height <= 0 ||
    rgba.length < pxCount * 4 ||
    zBuf.length < pxCount ||
    hitSeg.length < pxCount
  ) {
    return basis
  }

  if (
    !Number.isInteger(muscleMap.width) ||
    !Number.isInteger(muscleMap.height) ||
    muscleMap.width <= 0 ||
    muscleMap.height <= 0 ||
    muscleMap.data.length < muscleMap.width * muscleMap.height * 4
  ) {
    return basis
  }

  const vc = Number.isInteger(mesh.vertexCount) ? mesh.vertexCount : 0
  let ic = Number.isInteger(mesh.indexCount) ? Math.min(mesh.indexCount, mesh.indices.length) : 0
  ic -= ic % 3
  if (
    vc <= 0 ||
    vc > MAX_VERTEX_COUNT ||
    ic < 3 ||
    mesh.positions.length < vc * 3 ||
    mesh.normals.length < vc * 3 ||
    mesh.uvs.length < vc * 2 ||
    mesh.vertexMuscleIds.length < vc
  ) {
    return basis
  }

  if (buffers.vCap < vc || buffers.sx.length < vc) {
    ensureSoftwareBuffers(buffers, width, height, vc)
  }

  const pos = mesh.positions
  const nrm = mesh.normals
  const uvs = mesh.uvs
  const indices = mesh.indices
  const vMusIds = mesh.vertexMuscleIds
  const loadById = style.muscleLoadById

  const sxArr = buffers.sx
  const syArr = buffers.sy
  const invZArr = buffers.invZ
  const shadeArr = buffers.shade
  const vLoadArr = buffers.vLoad

  const {
    eyeX,
    eyeY,
    eyeZ,
    rx,
    ry,
    rz,
    ux,
    uy,
    uz,
    fx,
    fy,
    fz,
    projX,
    projY,
    halfW,
    halfH,
  } = basis

  // 1. Vertex transform + matte studio lighting pass
  for (let i = 0; i < vc; i++) {
    const i3 = i * 3
    const dx = pos[i3] - eyeX
    const dy = pos[i3 + 1] - eyeY
    const dz = pos[i3 + 2] - eyeZ
    const vz = fx * dx + fy * dy + fz * dz
    const depth = -vz
    if (depth <= NEAR_CLIP) {
      invZArr[i] = 0
      continue
    }
    const vx = rx * dx + ry * dy + rz * dz
    const vy = ux * dx + uy * dy + uz * dz
    const iz = 1 / depth
    invZArr[i] = iz
    sxArr[i] = (vx * projX * iz + 1) * halfW
    syArr[i] = (1 - vy * projY * iz) * halfH

    const nx = nrm[i3]
    const ny = nrm[i3 + 1]
    const nz = nrm[i3 + 2]
    let vnx = rx * nx + ry * ny + rz * nz
    let vny = ux * nx + uy * ny + uz * nz
    let vnz = fx * nx + fy * ny + fz * nz
    const nLen = Math.hypot(vnx, vny, vnz)
    if (nLen > 1e-6) {
      vnx /= nLen
      vny /= nLen
      vnz /= nLen
    }

    const ndKey = Math.max(0, vnx * KEY_X + vny * KEY_Y + vnz * KEY_Z)
    const ndFill = Math.max(0, vnx * FILL_X + vny * FILL_Y + vnz * FILL_Z)
    const hemi = 0.5 + 0.5 * vny
    const lit = 0.48 + 0.32 * ndKey + 0.14 * ndFill + 0.08 * hemi
    const rim = Math.max(0, vnz)
    const contour = rim < 0.24 ? 0.76 + (rim / 0.24) * 0.24 : 1.0
    shadeArr[i] = lit * contour

    const mId = vMusIds[i]
    vLoadArr[i] = mId < loadById.length ? loadById[mId] : 0
  }

  // 2. Precompute linear-space palette matching the GLSL uniforms
  const segR = new Float32Array(6)
  const segG = new Float32Array(6)
  const segB = new Float32Array(6)
  for (let s = 0; s < 6; s++) {
    const [lr, lg, lb] = parseHexToLinearRgb(style.segHexColors[s])
    segR[s] = lr
    segG[s] = lg
    segB[s] = lb
  }
  const [frameR, frameG, frameB] = parseHexToLinearRgb(style.frameHex)
  const [inkR, inkG, inkB] = parseHexToLinearRgb(style.inkHex)

  const dark = style.dark
  const isFatMetric = Boolean(style.isFatMetric)
  const rawSegDef = style.segDefinition
  const defBySeg = new Float32Array(6)
  for (let s = 0; s < 6; s++) {
    const raw = rawSegDef && s < rawSegDef.length ? rawSegDef[s] : 0.78
    defBySeg[s] = Number.isFinite(raw) ? (raw < 0.14 ? 0.14 : raw > 1 ? 1 : raw) : 0.78
  }
  const loadScale = dark ? 1.16 : 0.86
  const selectedSeg = style.selectedSeg
  const hoveredSeg = style.hoveredSeg
  const activeSeg = hoveredSeg > 0 ? hoveredSeg : selectedSeg

  // Anatomical écorché base colors in linear RGB:
  //   - Pale warm ivory fibrous tendons / aponeuroses / fascia
  //   - Warm subcutaneous adipose tissue layer (blends in at higher body fat %)
  //   - Deep arterial crimson / terracotta anatomical muscle base
  const [tendonR, tendonG, tendonB] = parseHexToLinearRgb(dark ? '#cbc1b3' : '#ebe3d6')
  const [subcutR, subcutG, subcutB] = parseHexToLinearRgb(
    isFatMetric ? (dark ? '#b68932' : '#e8c47a') : dark ? '#8a725e' : '#dfcab4',
  )
  const [anatMusR, anatMusG, anatMusB] = parseHexToLinearRgb(
    isFatMetric ? (dark ? '#9c6d24' : '#c99335') : dark ? '#a6342e' : '#9c2c28',
  )
  const [cleftR, cleftG, cleftB] = parseHexToLinearRgb(dark ? '#170a0a' : '#3a1010')

  const mapW = muscleMap.width
  const mapH = muscleMap.height
  const mapWMax = mapW - 1
  const mapHMax = mapH - 1
  const mapData = muscleMap.data
  const inv255 = 1 / 255
  const segFactor = 5.1 / 255

  // 3. Triangle setup + z-buffered software rasterization
  for (let t = 0; t < ic; t += 3) {
    const i0 = indices[t]
    const i1 = indices[t + 1]
    const i2 = indices[t + 2]
    if (i0 >= vc || i1 >= vc || i2 >= vc) continue

    const iz0 = invZArr[i0]
    const iz1 = invZArr[i1]
    const iz2 = invZArr[i2]
    if (!(iz0 > 0) || !(iz1 > 0) || !(iz2 > 0)) continue

    const x0 = sxArr[i0]
    const y0 = syArr[i0]
    const x1 = sxArr[i1]
    const y1 = syArr[i1]
    const x2 = sxArr[i2]
    const y2 = syArr[i2]

    // Screen-space Y points down, so right-handed CCW front faces have area2 < 0.
    const area2 = (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0)
    if (!(area2 < 0)) continue

    let minX = Math.floor(Math.min(x0, x1, x2))
    let maxX = Math.ceil(Math.max(x0, x1, x2)) - 1
    let minY = Math.floor(Math.min(y0, y1, y2))
    let maxY = Math.ceil(Math.max(y0, y1, y2)) - 1
    if (maxX < 0 || maxY < 0 || minX >= width || minY >= height) continue
    if (minX < 0) minX = 0
    if (minY < 0) minY = 0
    if (maxX >= width) maxX = width - 1
    if (maxY >= height) maxY = height - 1

    const invArea = 1 / area2

    // Edge equation deltas for pixel center stepping
    const a12 = y1 - y2
    const b12 = x2 - x1
    const a20 = y2 - y0
    const b20 = x0 - x2
    const a01 = y0 - y1
    const b01 = x1 - x0

    const startPx = minX + 0.5
    const startPy = minY + 0.5
    let e0Row = (x2 - x1) * (startPy - y1) - (y2 - y1) * (startPx - x1)
    let e1Row = (x0 - x2) * (startPy - y2) - (y0 - y2) * (startPx - x2)
    let e2Row = (x1 - x0) * (startPy - y0) - (y1 - y0) * (startPx - x0)

    // Perspective-divided vertex attributes
    const u0z = uvs[i0 * 2] * iz0
    const v0z = uvs[i0 * 2 + 1] * iz0
    const u1z = uvs[i1 * 2] * iz1
    const v1z = uvs[i1 * 2 + 1] * iz1
    const u2z = uvs[i2 * 2] * iz2
    const v2z = uvs[i2 * 2 + 1] * iz2

    const sh0 = shadeArr[i0]
    const sh1 = shadeArr[i1]
    const sh2 = shadeArr[i2]
    const ld0 = vLoadArr[i0]
    const ld1 = vLoadArr[i1]
    const ld2 = vLoadArr[i2]

    for (let py = minY; py <= maxY; py++) {
      let e0 = e0Row
      let e1 = e1Row
      let e2 = e2Row
      const rowOff = py * width

      for (let px = minX; px <= maxX; px++) {
        if (e0 <= 0 && e1 <= 0 && e2 <= 0) {
          const w0 = e0 * invArea
          const w1 = e1 * invArea
          const w2 = 1 - w0 - w1

          const iz = w0 * iz0 + w1 * iz1 + w2 * iz2
          const depth = 1 / iz
          const pIdx = rowOff + px
          if (depth < zBuf[pIdx]) {
            zBuf[pIdx] = depth

            const u = (w0 * u0z + w1 * u1z + w2 * u2z) * depth
            const v = (w0 * v0z + w1 * v1z + w2 * v2z) * depth

            // Nearest texel for categorical segId (matches GLSL snappedUv)
            let txN = Math.floor(u * mapW)
            let tyN = Math.floor((1 - v) * mapH)
            if (txN < 0) txN = 0
            else if (txN > mapWMax) txN = mapWMax
            if (tyN < 0) tyN = 0
            else if (tyN > mapHMax) tyN = mapHMax
            const rByte = mapData[(tyN * mapW + txN) * 4]
            let segId = Math.floor(rByte * segFactor + 0.5)
            if (segId < 0) segId = 0
            else if (segId > 5) segId = 5
            hitSeg[pIdx] = segId

            // Bilinear filter for smooth muscleFill (G) and anatomical ink lines (B)
            const fxTex = u * mapW - 0.5
            const fyTex = (1 - v) * mapH - 0.5
            let tx0 = Math.floor(fxTex)
            let ty0 = Math.floor(fyTex)
            const fracX = fxTex - tx0
            const fracY = fyTex - ty0
            let tx1 = tx0 + 1
            let ty1 = ty0 + 1
            if (tx0 < 0) tx0 = 0
            else if (tx0 > mapWMax) tx0 = mapWMax
            if (tx1 < 0) tx1 = 0
            else if (tx1 > mapWMax) tx1 = mapWMax
            if (ty0 < 0) ty0 = 0
            else if (ty0 > mapHMax) ty0 = mapHMax
            if (ty1 < 0) ty1 = 0
            else if (ty1 > mapHMax) ty1 = mapHMax

            const o00 = (ty0 * mapW + tx0) * 4
            const o10 = (ty0 * mapW + tx1) * 4
            const o01 = (ty1 * mapW + tx0) * 4
            const o11 = (ty1 * mapW + tx1) * 4
            const omx = 1 - fracX
            const omy = 1 - fracY
            const k00 = omx * omy
            const k10 = fracX * omy
            const k01 = omx * fracY
            const k11 = fracX * fracY

            const tissueVal =
              (mapData[o00 + 1] * k00 +
                mapData[o10 + 1] * k10 +
                mapData[o01 + 1] * k01 +
                mapData[o11 + 1] * k11) *
              inv255
            const cleftMask =
              (mapData[o00 + 2] * k00 +
                mapData[o10 + 2] * k10 +
                mapData[o01 + 2] * k01 +
                mapData[o11 + 2] * k11) *
              inv255

            // Unpack anatomical écorché tissue channel:
            //   0.00..0.20 = neutral/bone, 0.22..0.46 = pale fibrous tendon/fascia,
            //   0.50..0.99 = striated muscle belly (directional fiber wave encoded in 0.56..0.98)
            let mT = (tissueVal - 0.42) / 0.18
            if (mT < 0) mT = 0
            else if (mT > 1) mT = 1
            const muscleFactor = mT * mT * (3 - 2 * mT)

            let tT = (tissueVal - 0.14) / 0.14
            if (tT < 0) tT = 0
            else if (tT > 1) tT = 1
            const tendonFactor = tT * tT * (3 - 2 * tT) * (1 - muscleFactor)

            let fiberWave = (tissueVal - 0.56) / 0.42
            if (fiberWave < 0) fiberWave = 0
            else if (fiberWave > 1) fiberWave = 1

            const def = defBySeg[segId]
            const subcut = 1 - def

            // Segment color blended with anatomical écorché terracotta/crimson (or warm amber in fat mode)
            const rawSr = segR[segId]
            const rawSg = segG[segId]
            const rawSb = segB[segId]
            let sr = rawSr
            let sg = rawSg
            let sb = rawSb
            if (segId > 0) {
              sr = anatMusR + (sr - anatMusR) * 0.66
              sg = anatMusG + (sg - anatMusG) * 0.66
              sb = anatMusB + (sb - anatMusB) * 0.66
            } else {
              // Head/neck écorché musculature uses muted anatomical crimson
              sr = anatMusR * 0.85
              sg = anatMusG * 0.85
              sb = anatMusB * 0.85
            }

            // Directional muscle fiber striation contrast (matches WebGL mix(0.14, 0.46, def))
            const fiberDelta = (fiberWave - 0.5) * (0.14 + 0.32 * def)
            const fiberMult = 1 + fiberDelta
            sr *= fiberMult
            sg *= fiberMult
            sb *= fiberMult

            // Subtle worked-muscle tonal richness inside each segment
            const mLoad = w0 * ld0 + w1 * ld1 + w2 * ld2
            if (mLoad > 0.01 && segId > 0) {
              const tLoad = (mLoad > 1 ? 1 : mLoad) * 0.42
              const mult = 1 + (loadScale - 1) * tLoad
              sr *= mult
              sg *= mult
              sb *= mult
            }

            // Pale fibrous tendon/aponeurosis/fascia color (lightly tinted by raw segment color, matching WebGL)
            const segWash = segId > 0 ? 0.09 : 0.0
            const tr = tendonR + (rawSr - tendonR) * segWash
            const tg = tendonG + (rawSg - tendonG) * segWash
            const tb = tendonB + (rawSb - tendonB) * segWash

            // Neutral base frame -> tendon/fascia -> striated muscle belly
            let br = frameR + (tr - frameR) * tendonFactor
            let bg = frameG + (tg - frameG) * tendonFactor
            let bb = frameB + (tb - frameB) * tendonFactor
            br += (sr - br) * muscleFactor
            bg += (sg - bg) * muscleFactor
            bb += (sb - bb) * muscleFactor

            // Subcutaneous body-fat veil softens deep fiber/tendon contrast at higher body fat %
            if (subcut > 0.02) {
              const veil = subcut * (isFatMetric ? 0.48 : 0.36)
              const targetR = subcutR + (segR[segId] - subcutR) * (segId > 0 ? 0.38 : 0.0)
              const targetG = subcutG + (segG[segId] - subcutG) * (segId > 0 ? 0.38 : 0.0)
              const targetB = subcutB + (segB[segId] - subcutB) * (segId > 0 ? 0.38 : 0.0)
              br += (targetR - br) * veil
              bg += (targetG - bg) * veil
              bb += (targetB - bb) * veil
            }

            // Deep inter-muscular cleft AO separating individual muscle bundles
            const cleftMix = cleftMask * (0.28 + 0.52 * def)
            const cR = cleftR + (inkR - cleftR) * 0.25
            const cG = cleftG + (inkG - cleftG) * 0.25
            const cB = cleftB + (inkB - cleftB) * 0.25
            br += (cR - br) * cleftMix
            bg += (cG - bg) * cleftMix
            bb += (cB - bb) * cleftMix

            // Selection & hover spotlight
            if (segId > 0 && activeSeg > 0 && segId !== activeSeg) {
              br += (frameR - br) * 0.14
              bg += (frameG - bg) * 0.14
              bb += (frameB - bb) * 0.14
            }

            // Matte editorial illumination + silhouette contour
            const sh = w0 * sh0 + w1 * sh1 + w2 * sh2
            let outR = br * sh
            let outG = bg * sh
            let outB = bb * sh

            if (hoveredSeg > 0 && segId === hoveredSeg) {
              outR = outR * 1.09 + 0.01875
              outG = outG * 1.09 + 0.01875
              outB = outB * 1.09 + 0.01875
            } else if (segId > 0 && segId === selectedSeg) {
              outR = outR * 1.03 + 0.006
              outG = outG * 1.03 + 0.006
              outB = outB * 1.03 + 0.006
            }

            const lutR = outR <= 0 ? 0 : outR >= 1 ? SRGB_LUT_MAX : (outR * SRGB_LUT_MAX + 0.5) | 0
            const lutG = outG <= 0 ? 0 : outG >= 1 ? SRGB_LUT_MAX : (outG * SRGB_LUT_MAX + 0.5) | 0
            const lutB = outB <= 0 ? 0 : outB >= 1 ? SRGB_LUT_MAX : (outB * SRGB_LUT_MAX + 0.5) | 0

            const p4 = pIdx * 4
            rgba[p4] = LIN_TO_SRGB[lutR]
            rgba[p4 + 1] = LIN_TO_SRGB[lutG]
            rgba[p4 + 2] = LIN_TO_SRGB[lutB]
            rgba[p4 + 3] = 255
          }
        }
        e0 += a12
        e1 += a20
        e2 += a01
      }
      e0Row += b12
      e1Row += b20
      e2Row += b01
    }
  }

  return basis
}

/** Draw the turntable studio floor shadow, compass ring, and 4 cardinal ticks in Canvas 2D. */
export function drawTurntableFloor2D(
  ctx: CanvasRenderingContext2D,
  basis: CameraBasis,
  dark: boolean,
): void {
  const center = projectWorldPoint(basis, 0, 0.002, 0)
  if (!center) return

  // Compute projected horizontal & vertical radii of the floor shadow ellipse
  const rShadow = 0.52
  let maxRx = 0
  let maxRy = 0
  for (let i = 0; i < 16; i++) {
    const a = (i / 16) * Math.PI * 2
    const pt = projectWorldPoint(basis, Math.cos(a) * rShadow, 0.002, Math.sin(a) * rShadow)
    if (!pt) continue
    maxRx = Math.max(maxRx, Math.abs(pt[0] - center[0]))
    maxRy = Math.max(maxRy, Math.abs(pt[1] - center[1]))
  }

  if (maxRx > 2 && maxRy > 1) {
    ctx.save()
    ctx.translate(center[0], center[1])
    ctx.scale(1, maxRy / maxRx)
    const grad = ctx.createRadialGradient(0, 0, maxRx * 0.08, 0, 0, maxRx)
    if (dark) {
      grad.addColorStop(0, 'rgba(0,0,0,0.58)')
      grad.addColorStop(0.5, 'rgba(0,0,0,0.20)')
      grad.addColorStop(1, 'rgba(0,0,0,0)')
    } else {
      grad.addColorStop(0, 'rgba(15,23,42,0.16)')
      grad.addColorStop(0.55, 'rgba(15,23,42,0.05)')
      grad.addColorStop(1, 'rgba(15,23,42,0)')
    }
    ctx.fillStyle = grad
    ctx.beginPath()
    ctx.arc(0, 0, maxRx, 0, Math.PI * 2)
    ctx.fill()
    ctx.restore()
  }

  // Subtle turntable compass ring
  ctx.save()
  ctx.strokeStyle = dark ? 'rgba(255,255,255,0.11)' : 'rgba(15,23,42,0.09)'
  ctx.lineWidth = Math.max(1.2, basis.halfH * 0.006)
  ctx.beginPath()
  let started = false
  const ringR = 0.425
  for (let i = 0; i <= 64; i++) {
    const a = (i / 64) * Math.PI * 2
    const pt = projectWorldPoint(basis, Math.cos(a) * ringR, 0.003, Math.sin(a) * ringR)
    if (!pt) continue
    if (!started) {
      ctx.moveTo(pt[0], pt[1])
      started = true
    } else {
      ctx.lineTo(pt[0], pt[1])
    }
  }
  ctx.stroke()

  // 4 cardinal compass ticks
  for (let i = 0; i < 4; i++) {
    const a = (i * Math.PI) / 2
    const p0 = projectWorldPoint(basis, Math.sin(a) * 0.431, 0.003, Math.cos(a) * 0.431)
    const p1 = projectWorldPoint(basis, Math.sin(a) * 0.473, 0.003, Math.cos(a) * 0.473)
    if (!p0 || !p1) continue
    ctx.beginPath()
    ctx.moveTo(p0[0], p0[1])
    ctx.lineTo(p1[0], p1[1])
    ctx.stroke()
  }
  ctx.restore()
}
