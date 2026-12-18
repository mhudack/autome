import { useEffect, useRef, useState } from 'react'
import * as THREE from 'three'
import type { AnatomyFigure } from '../../hooks/useWorkouts'
import type { RegionalMuscleLoad } from '../../hooks/useWithings'
import type { BodySegmentId } from '../workouts/muscleAnatomyPaths'
import { BODY_SEGMENT_LABELS } from '../workouts/muscleAnatomyPaths'
import type { SegmentalMetric } from '../../lib/segmentalComp'
import bodyMeshUrl from '../../assets/body3d/body-mesh.bin?url'
import maleMuscleMapUrl from '../../assets/body3d/muscle-map-male.png?url'
import femaleMuscleMapUrl from '../../assets/body3d/muscle-map-female.png?url'
import maleNormalMapUrl from '../../assets/body3d/normal-map-male.png?url'
import femaleNormalMapUrl from '../../assets/body3d/normal-map-female.png?url'
import {
  applyBodyMorph,
  buildSmoothVertexSegWeights,
  computeSegmentBodyParams,
  type BodyMorphParams,
  type SegmentFatMap,
} from '../../lib/bodyMorph'
import {
  buildCameraBasis,
  drawTurntableFloor2D,
  ensureSoftwareBuffers,
  rasterizeBodyFrame,
  type SoftwareMeshInput,
  type SoftwareMuscleMap,
  type SoftwareRenderBuffers,
  type SoftwareRenderStyle,
} from '../../lib/bodySoftwareRenderer'

export interface HumanBody3DProps {
  figure: AnatomyFigure
  dark: boolean
  metric?: SegmentalMetric
  segmentColors: Record<BodySegmentId, string>
  /** Actual Withings segmental body fat % (`fat_ratio`) driving live 3D morph & muscle definition. */
  segmentFatPct?: SegmentFatMap
  /** Representative whole-body fat % (used for head/neck continuity & fallback when a segment lacks fat %). */
  wholeBodyFatPct?: number | null
  muscleLoads?: RegionalMuscleLoad[]
  selectedSegment: BodySegmentId
  hoveredSegment: BodySegmentId | null
  onSelect: (seg: BodySegmentId) => void
  onHover: (seg: BodySegmentId | null) => void
  /** Incremented by parent view-preset buttons to smoothly animate camera yaw/pitch. */
  cameraTarget?: { yawDeg: number; pitchDeg: number; seq: number }
}

const SEG_INDEX_TO_ID: Record<number, BodySegmentId> = {
  1: 'torso',
  2: 'left_arm',
  3: 'right_arm',
  4: 'left_leg',
  5: 'right_leg',
}

const SEG_ID_TO_INDEX: Record<BodySegmentId, number> = {
  torso: 1,
  left_arm: 2,
  right_arm: 3,
  left_leg: 4,
  right_leg: 5,
}

// Matches the 1..15 canonical muscle IDs encoded in `body-mesh.bin` (`vertexMuscleIds`)
const MUSCLE_ID_TO_INDEX = new Map<string, number>([
  ['chest', 1],
  ['shoulders', 2],
  ['biceps', 3],
  ['forearms', 4],
  ['abs', 5],
  ['obliques', 6],
  ['quads', 7],
  ['calves', 8],
  ['traps', 9],
  ['upper_back', 10],
  ['lats', 11],
  ['triceps', 12],
  ['lower_back', 13],
  ['glutes', 14],
  ['hamstrings', 15],
])

export interface ParsedBodyMesh {
  version: number
  vertexCount: number
  indexCount: number
  indices: Uint16Array
  uvs: Float32Array
  malePositions: Float32Array
  maleNormals: Float32Array
  femalePositions: Float32Array
  femaleNormals: Float32Array
  vertexSegIds: Uint8Array
  vertexMuscleIds: Uint8Array
  /** Optional v2 MakeHuman CC0 weight & sculpted muscle morph deltas (meters). */
  maleFatDelta: Float32Array | null
  maleMuscleDelta: Float32Array | null
  femaleFatDelta: Float32Array | null
  femaleMuscleDelta: Float32Array | null
  /** Cached 1-ring smoothed segment ownership weights (`vertexCount * 6`) for seamless joint morphing. */
  smoothSegWeights: Float32Array
}

function align4(n: number): number {
  return Math.ceil(n / 4) * 4
}

/** Parse compact `body-mesh.bin` v1/v2 (MakeHuman CC0 sculpted male & female meshes + body-fat/muscle morphs). */
export function parseBodyMeshBinary(buffer: ArrayBuffer): ParsedBodyMesh {
  if (buffer.byteLength < 16) {
    throw new Error('Invalid body-mesh.bin header')
  }
  const view = new DataView(buffer)
  const magic = view.getUint32(0, true)
  const version = view.getUint32(4, true)
  const vertexCount = view.getUint32(8, true)
  const indexCount = view.getUint32(12, true)
  if (
    magic !== 0x48423344 ||
    (version !== 1 && version !== 2) ||
    vertexCount === 0 ||
    vertexCount > 65536 ||
    indexCount === 0 ||
    indexCount > 500_000 ||
    indexCount % 3 !== 0
  ) {
    throw new Error(`Unsupported body-mesh.bin format (magic=${magic.toString(16)}, v=${version})`)
  }

  let off = 16
  const idxBytes = indexCount * 2
  const uvBytes = vertexCount * 2 * 2
  const posBytes = vertexCount * 3 * 2
  const nrmBytes = vertexCount * 3
  const segBytes = vertexCount

  const baseNeeded =
    16 +
    align4(idxBytes) +
    align4(uvBytes) +
    align4(posBytes) +
    align4(nrmBytes) +
    align4(posBytes) +
    align4(nrmBytes) +
    align4(segBytes) +
    align4(segBytes)
  const needed = version === 2 ? baseNeeded + 4 * align4(posBytes) : baseNeeded
  if (buffer.byteLength < needed) {
    throw new Error(`Truncated body-mesh.bin (${buffer.byteLength} < ${needed})`)
  }

  const indices = new Uint16Array(buffer, off, indexCount).slice()
  for (let i = 0; i < indexCount; i++) {
    if (indices[i] >= vertexCount) {
      throw new Error(`Out-of-bounds vertex index ${indices[i]} >= ${vertexCount}`)
    }
  }
  off += align4(idxBytes)

  const uvU16 = new Uint16Array(buffer, off, vertexCount * 2)
  const uvs = new Float32Array(vertexCount * 2)
  for (let i = 0; i < uvU16.length; i++) uvs[i] = uvU16[i] / 65535
  off += align4(uvBytes)

  const decodePos = (o: number) => {
    const src = new Int16Array(buffer, o, vertexCount * 3)
    const dst = new Float32Array(vertexCount * 3)
    for (let i = 0; i < src.length; i++) dst[i] = src[i] / 10000
    return dst
  }

  const decodeNrm = (o: number) => {
    const src = new Int8Array(buffer, o, vertexCount * 3)
    const dst = new Float32Array(vertexCount * 3)
    for (let i = 0; i < src.length; i++) dst[i] = src[i] / 127
    return dst
  }

  const malePositions = decodePos(off)
  off += align4(posBytes)
  const maleNormals = decodeNrm(off)
  off += align4(nrmBytes)

  const femalePositions = decodePos(off)
  off += align4(posBytes)
  const femaleNormals = decodeNrm(off)
  off += align4(nrmBytes)

  const vertexSegIds = new Uint8Array(buffer, off, vertexCount).slice()
  for (let i = 0; i < vertexCount; i++) {
    if (vertexSegIds[i] > 5) {
      throw new Error(`Invalid segment id ${vertexSegIds[i]}`)
    }
  }
  off += align4(segBytes)
  const vertexMuscleIds = new Uint8Array(buffer, off, vertexCount).slice()
  for (let i = 0; i < vertexCount; i++) {
    if (vertexMuscleIds[i] > 15) {
      throw new Error(`Invalid muscle id ${vertexMuscleIds[i]}`)
    }
  }
  off += align4(segBytes)

  let maleFatDelta: Float32Array | null = null
  let maleMuscleDelta: Float32Array | null = null
  let femaleFatDelta: Float32Array | null = null
  let femaleMuscleDelta: Float32Array | null = null
  if (version === 2) {
    maleFatDelta = decodePos(off)
    off += align4(posBytes)
    maleMuscleDelta = decodePos(off)
    off += align4(posBytes)
    femaleFatDelta = decodePos(off)
    off += align4(posBytes)
    femaleMuscleDelta = decodePos(off)
  }

  const smoothSegWeights = buildSmoothVertexSegWeights(vertexCount, indices, vertexSegIds, 3)

  return {
    version,
    vertexCount,
    indexCount,
    indices,
    uvs,
    malePositions,
    maleNormals,
    femalePositions,
    femaleNormals,
    vertexSegIds,
    vertexMuscleIds,
    maleFatDelta,
    maleMuscleDelta,
    femaleFatDelta,
    femaleMuscleDelta,
    smoothSegWeights,
  }
}

let cachedMeshPromise: Promise<ParsedBodyMesh> | null = null

function loadBodyMesh(): Promise<ParsedBodyMesh> {
  if (!cachedMeshPromise) {
    cachedMeshPromise = fetch(bodyMeshUrl)
      .then((res) => {
        if (!res.ok) throw new Error(`Failed to fetch 3D body mesh (${res.status})`)
        return res.arrayBuffer()
      })
      .then(parseBodyMeshBinary)
      .catch((err) => {
        cachedMeshPromise = null
        throw err
      })
  }
  return cachedMeshPromise
}

const cachedMuscleMaps = new Map<string, Promise<SoftwareMuscleMap>>()
const MAX_MUSCLE_MAP_DIM = 4096

function loadMuscleMapPixels(url: string): Promise<SoftwareMuscleMap> {
  const existing = cachedMuscleMaps.get(url)
  if (existing) return existing
  const promise = new Promise<SoftwareMuscleMap>((resolve, reject) => {
    const img = new Image()
    img.crossOrigin = 'anonymous'
    img.decoding = 'async'
    img.onload = () => {
      const c = document.createElement('canvas')
      try {
        const w = img.naturalWidth || img.width
        const h = img.naturalHeight || img.height
        if (w <= 0 || h <= 0 || w > MAX_MUSCLE_MAP_DIM || h > MAX_MUSCLE_MAP_DIM) {
          reject(new Error(`Invalid muscle map dimensions (${w}x${h})`))
          return
        }
        c.width = w
        c.height = h
        const ctx = c.getContext('2d')
        if (!ctx) {
          reject(new Error('Canvas 2D unavailable for muscle map decode'))
          return
        }
        ctx.drawImage(img, 0, 0, w, h)
        const data = ctx.getImageData(0, 0, w, h).data
        resolve({ width: w, height: h, data })
      } catch (err) {
        reject(err)
      } finally {
        c.width = 0
        c.height = 0
      }
    }
    img.onerror = () => reject(new Error(`Failed to load 3D muscle map (${url})`))
    img.src = url
  }).catch((err) => {
    cachedMuscleMaps.delete(url)
    throw err
  })
  cachedMuscleMaps.set(url, promise)
  return promise
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v))
}

function inkHexFor(metric: SegmentalMetric | undefined, dark: boolean): string {
  if (dark) return '#141010'
  if (metric === 'fat_ratio' || metric === 'fat_mass') return '#5c430c'
  if (metric === 'fat_free_mass') return '#1e293b'
  return '#4f1b1b'
}

/** Sculpted anatomical écorché shader: striated muscle bellies, pale fibrous tendons/fascia,
 *  tangent-space normal-mapped relief, and live body-fat subcutaneous modulation. */
const ANATOMY_VERTEX_SHADER = /* glsl */ `
  attribute float aMuscleLoad;
  varying vec2 vUv;
  varying vec3 vViewNormal;
  varying vec3 vViewPos;
  varying float vMuscleLoad;

  void main() {
    vUv = uv;
    vViewNormal = normalize(normalMatrix * normal);
    vec4 mvPos = modelViewMatrix * vec4(position, 1.0);
    vViewPos = -mvPos.xyz;
    vMuscleLoad = aMuscleLoad;
    gl_Position = projectionMatrix * mvPos;
  }
`

const ANATOMY_FRAGMENT_SHADER = /* glsl */ `
  uniform sampler2D uMuscleMap;
  uniform sampler2D uNormalMap;
  uniform vec3 uSegColors[6];
  uniform float uSegDefinition[6];
  uniform vec3 uFrameColor;
  uniform vec3 uInkColor;
  uniform float uSelectedSeg;
  uniform float uHoveredSeg;
  uniform float uDark;
  uniform float uIsFatMetric;

  varying vec2 vUv;
  varying vec3 vViewNormal;
  varying vec3 vViewPos;
  varying float vMuscleLoad;

  vec3 segColorAt(int id) {
    if (id == 1) return uSegColors[1];
    if (id == 2) return uSegColors[2];
    if (id == 3) return uSegColors[3];
    if (id == 4) return uSegColors[4];
    if (id == 5) return uSegColors[5];
    return uSegColors[0];
  }

  float segDefAt(int id) {
    if (id == 1) return uSegDefinition[1];
    if (id == 2) return uSegDefinition[2];
    if (id == 3) return uSegDefinition[3];
    if (id == 4) return uSegDefinition[4];
    if (id == 5) return uSegDefinition[5];
    return uSegDefinition[0];
  }

  // Screen-space cotangent frame (standard perturbNormal2Arb) — works cleanly with live morphed vertices
  vec3 perturbNormal(vec3 eyePos, vec3 surfNorm, vec2 uv, vec3 mapN) {
    vec3 q0 = dFdx(eyePos);
    vec3 q1 = dFdy(eyePos);
    vec2 st0 = dFdx(uv);
    vec2 st1 = dFdy(uv);
    vec3 N = normalize(surfNorm);
    vec3 q1perp = cross(q1, N);
    vec3 q0perp = cross(N, q0);
    vec3 T = q1perp * st0.x + q0perp * st1.x;
    vec3 B = q1perp * st0.y + q0perp * st1.y;
    float det = max(dot(T, T), dot(B, B));
    float scale = (det == 0.0) ? 0.0 : inversesqrt(det);
    vec3 perturbed = T * (mapN.x * scale) + B * (mapN.y * scale) + N * mapN.z;
    float pLen2 = dot(perturbed, perturbed);
    return pLen2 > 1e-12 ? perturbed * inversesqrt(pLen2) : N;
  }

  void main() {
    // Snap UVs to nearest texel center for categorical segId (zero 1-texel seam between segments)
    // while keeping smooth bilinear filtering for striated tissue (G), cleft AO (B), and normal map.
    vec2 snappedUv = (floor(vUv * 1024.0) + 0.5) / 1024.0;
    float segRaw = texture2D(uMuscleMap, snappedUv).r;
    vec3 mask = texture2D(uMuscleMap, vUv).rgb;
    int segId = int(clamp(floor(segRaw * 5.1 + 0.5), 0.0, 5.0));

    float tissue = mask.g;
    float cleftMask = mask.b;
    float def = clamp(segDefAt(segId), 0.14, 1.0);
    float subcut = 1.0 - def;

    // Decode anatomical tissue layers:
    //   0.00..0.20 = neutral/bone, 0.22..0.46 = pale ivory tendon/aponeurosis/fascia,
    //   0.50..0.99 = striated muscle belly (directional fiber wave encoded in 0.56..0.98)
    float muscleFactor = smoothstep(0.42, 0.60, tissue);
    float tendonFactor = smoothstep(0.14, 0.28, tissue) * (1.0 - muscleFactor);
    float fiberWave = clamp((tissue - 0.56) / 0.42, 0.0, 1.0);

    vec3 rawSegCol = segColorAt(segId);
    // Rich anatomical crimson/terracotta base (or warm golden amber in fat metric mode)
    vec3 anatBase = uIsFatMetric > 0.5
      ? (uDark > 0.5 ? vec3(0.34, 0.16, 0.025) : vec3(0.58, 0.29, 0.04))
      : (uDark > 0.5 ? vec3(0.38, 0.036, 0.028) : vec3(0.34, 0.028, 0.022));

    vec3 muscleCol = segId > 0
      ? mix(anatBase, rawSegCol, 0.66)
      : anatBase * 0.85;

    // Directional muscle fiber striations (sharper at low body fat %, softer at higher body fat %)
    float fiberContrast = mix(0.14, 0.46, def);
    muscleCol *= (1.0 + (fiberWave - 0.5) * fiberContrast);

    // Subtle worked-muscle tonal richness inside each Withings segment
    if (vMuscleLoad > 0.01 && segId > 0) {
      muscleCol = mix(muscleCol, muscleCol * (uDark > 0.5 ? 1.16 : 0.86), clamp(vMuscleLoad, 0.0, 1.0) * 0.42);
    }

    // Luminous pale warm-ivory tendons, aponeuroses, and fascia sheets (linea alba, IT band, thoracolumbar, Achilles)
    vec3 tendonIvory = uDark > 0.5 ? vec3(0.59, 0.53, 0.45) : vec3(0.83, 0.77, 0.68);
    vec3 tendonCol = segId > 0 ? mix(tendonIvory, rawSegCol, 0.09) : tendonIvory;

    vec3 baseCol = mix(uFrameColor, tendonCol, tendonFactor);
    baseCol = mix(baseCol, muscleCol, muscleFactor);

    // Subcutaneous body-fat tissue modulation: higher fat % smoothly veils deep fiber/tendon contrast
    if (subcut > 0.02) {
      vec3 subcutTint = uIsFatMetric > 0.5
        ? (uDark > 0.5 ? vec3(0.47, 0.26, 0.04) : vec3(0.81, 0.56, 0.20))
        : (uDark > 0.5 ? vec3(0.25, 0.17, 0.12) : vec3(0.74, 0.60, 0.46));
      vec3 veilCol = segId > 0 ? mix(subcutTint, rawSegCol, 0.38) : subcutTint;
      baseCol = mix(baseCol, veilCol, subcut * (uIsFatMetric > 0.5 ? 0.48 : 0.36));
    }

    // Deep inter-muscular cleft ambient occlusion separating individual anatomical bundles
    vec3 cleftCol = mix(uDark > 0.5 ? vec3(0.012, 0.004, 0.004) : vec3(0.045, 0.008, 0.008), uInkColor, 0.25);
    baseCol = mix(baseCol, cleftCol, cleftMask * mix(0.28, 0.80, def));

    // Selection & hover spotlight (keeps unselected regions cohesive, highlights active segment)
    float activeSeg = uHoveredSeg > 0.5 ? uHoveredSeg : uSelectedSeg;
    float fSeg = float(segId);
    bool isSelected = abs(fSeg - uSelectedSeg) < 0.5;
    bool isHovered = uHoveredSeg > 0.5 && abs(fSeg - uHoveredSeg) < 0.5;
    if (segId > 0 && activeSeg > 0.5 && abs(fSeg - activeSeg) > 0.5) {
      baseCol = mix(baseCol, uFrameColor, 0.14);
    }

    // Tangent-space sculpted anatomical normal mapping (relief strength scales with body-fat definition!)
    // Pass -vViewPos (+mvPos.xyz) to match Three.js getTangentFrame polarity so convex muscle bellies shade outward.
    vec3 mapN = texture2D(uNormalMap, vUv).xyz * 2.0 - 1.0;
    float normalStrength = mix(0.32, 1.25, def);
    mapN.xy *= normalStrength;
    vec3 n = perturbNormal(-vViewPos, vViewNormal, vUv, mapN);

    // Sculptural anatomical studio lighting (warm key, cool opposing fill, subtle satin fascia highlight)
    vec3 keyDir = normalize(vec3(0.42, 0.64, 0.64));
    vec3 fillDir = normalize(vec3(-0.58, 0.22, 0.52));
    vec3 viewDir = normalize(vViewPos);
    float ndKey = max(0.0, dot(n, keyDir));
    float ndFill = max(0.0, dot(n, fillDir));
    float hemi = 0.5 + 0.5 * n.y;
    // Wrap diffuse gives organic warm scattering across muscle bellies without harsh CG terminator
    float wrapKey = max(0.0, (dot(n, keyDir) + 0.22) / 1.22);
    float lit = 0.36 + 0.42 * wrapKey + 0.14 * ndFill + 0.09 * hemi;

    // Subtle anatomical satin sheen on fibrous tendons and lean muscle crests (zero plastic gloss!)
    vec3 halfKey = normalize(keyDir + viewDir);
    float sheen = pow(max(0.0, dot(n, halfKey)), 20.0) * (0.09 * tendonFactor + 0.045 * muscleFactor * def);

    // Subtle grazing silhouette rim separating limbs/torso cleanly from background
    vec3 geoN = normalize(vViewNormal);
    float rim = max(0.0, geoN.z);
    float contour = rim < 0.22 ? (0.78 + (rim / 0.22) * 0.22) : 1.0;
    float backRim = pow(1.0 - rim, 2.8) * (uDark > 0.5 ? 0.12 : 0.05);

    vec3 finalCol = baseCol * lit * contour + vec3(sheen + backRim * 0.35);

    // Crisp subtle lift on hovered or selected segment
    if (isHovered) {
      finalCol = mix(finalCol, finalCol * 1.12 + vec3(0.025), 0.75);
    } else if (isSelected && segId > 0) {
      finalCol = mix(finalCol, finalCol * 1.05 + vec3(0.01), 0.6);
    }

    gl_FragColor = vec4(finalCol, 1.0);
    #include <colorspace_fragment>
  }
`

function createShadowTexture(dark: boolean): THREE.CanvasTexture {
  const size = 256
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d')
  if (ctx) {
    const cx = size / 2
    const grad = ctx.createRadialGradient(cx, cx, size * 0.04, cx, cx, size * 0.48)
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
    ctx.fillRect(0, 0, size, size)
  }
  const tex = new THREE.CanvasTexture(canvas)
  tex.needsUpdate = true
  return tex
}

export default function HumanBody3D({
  figure,
  dark,
  metric = 'muscle_mass',
  segmentColors,
  segmentFatPct,
  wholeBodyFatPct,
  muscleLoads,
  selectedSegment,
  hoveredSegment,
  onSelect,
  onHover,
  cameraTarget,
}: HumanBody3DProps) {
  const containerRef = useRef<HTMLDivElement>(null)
  const [rendererFailed, setRendererFailed] = useState(false)
  const [meshError, setMeshError] = useState(false)
  const [forceSoftware, setForceSoftware] = useState(false)
  const [renderMode, setRenderMode] = useState<'webgl' | 'software'>('webgl')

  const morphParams = computeSegmentBodyParams(figure, segmentFatPct, wholeBodyFatPct)

  const onSelectRef = useRef(onSelect)
  const onHoverRef = useRef(onHover)
  const darkRef = useRef(dark)
  const metricRef = useRef(metric)
  const colorsRef = useRef(segmentColors)
  const muscleLoadsRef = useRef(muscleLoads)
  const selectedRef = useRef(selectedSegment)
  const hoveredRef = useRef(hoveredSegment)
  const morphParamsRef = useRef<BodyMorphParams>(morphParams)
  onSelectRef.current = onSelect
  onHoverRef.current = onHover
  darkRef.current = dark
  metricRef.current = metric
  colorsRef.current = segmentColors
  muscleLoadsRef.current = muscleLoads
  selectedRef.current = selectedSegment
  hoveredRef.current = hoveredSegment
  morphParamsRef.current = morphParams

  const shaderMatRef = useRef<THREE.ShaderMaterial | null>(null)
  const muscleLoadAttrRef = useRef<THREE.BufferAttribute | null>(null)
  const vertexMuscleIdsRef = useRef<Uint8Array | null>(null)
  const ringMatRef = useRef<THREE.MeshBasicMaterial | null>(null)
  const shadowMatRef = useRef<THREE.MeshBasicMaterial | null>(null)
  const shadowTexRef = useRef<THREE.CanvasTexture | null>(null)
  const shadowDarkRef = useRef<boolean | null>(null)
  const swRequestDrawRef = useRef<(() => void) | null>(null)
  const applyMorphFnRef = useRef<((params: BodyMorphParams) => void) | null>(null)

  const orbitRef = useRef({
    yaw: (-22 * Math.PI) / 180,
    pitch: (6 * Math.PI) / 180,
    targetYaw: (-22 * Math.PI) / 180,
    targetPitch: (6 * Math.PI) / 180,
    velYaw: 0,
    dragging: false,
    moved: false,
    startX: 0,
    startY: 0,
    lastX: 0,
    lastY: 0,
    animatingPreset: false,
  })

  useEffect(() => {
    if (!cameraTarget) return
    const o = orbitRef.current
    const desired = (cameraTarget.yawDeg * Math.PI) / 180
    let delta = ((desired - o.yaw + Math.PI) % (Math.PI * 2)) - Math.PI
    if (delta < -Math.PI) delta += Math.PI * 2
    o.targetYaw = o.yaw + delta
    o.targetPitch = clamp((cameraTarget.pitchDeg * Math.PI) / 180, -0.34, 0.44)
    o.velYaw = 0
    o.animatingPreset = true
    swRequestDrawRef.current?.()
  }, [cameraTarget])

  // Build 3D scene (WebGL primary, seamless Canvas 2D software z-buffer fallback when WebGL is unavailable)
  useEffect(() => {
    const container = containerRef.current
    if (!container) return
    let cancelled = false

    const isFemale = figure === 'female'
    const lookY = isFemale ? 0.85 : 0.90
    const camDistance = isFemale ? 3.25 : 3.45
    const mapUrl = isFemale ? femaleMuscleMapUrl : maleMuscleMapUrl
    const normalMapUrl = isFemale ? femaleNormalMapUrl : maleNormalMapUrl

    // Try WebGL first unless we already fell back to software (e.g. after webglcontextlost)
    let renderer: THREE.WebGLRenderer | null = null
    if (!forceSoftware) {
      try {
        const candidate = new THREE.WebGLRenderer({
          antialias: true,
          alpha: true,
          powerPreference: 'high-performance',
        })
        const gl = candidate.getContext()
        if (gl && !gl.isContextLost()) {
          renderer = candidate
        } else {
          candidate.dispose()
        }
      } catch {
        renderer = null
      }
    }

    // Canvas 2D software 3D fallback: renders the exact same MakeHuman mesh + 1024x1024 muscle map
    if (!renderer) {
      const visCanvas = document.createElement('canvas')
      const visCtx = visCanvas.getContext('2d')
      const offCanvas = document.createElement('canvas')
      const offCtx = offCanvas.getContext('2d')
      if (!visCtx || !offCtx) {
        setRendererFailed(true)
        return
      }
      setRendererFailed(false)
      setMeshError(false)
      setRenderMode('software')

      visCanvas.style.width = '100%'
      visCanvas.style.height = '100%'
      visCanvas.style.display = 'block'
      visCanvas.style.touchAction = 'none'
      visCanvas.style.cursor = 'grab'
      container.replaceChildren(visCanvas)

      let meshInput: SoftwareMeshInput | null = null
      let muscleMap: SoftwareMuscleMap | null = null
      let swBuffers: SoftwareRenderBuffers | null = null
      let swImageData: ImageData | null = null
      let visW = 360
      let visH = 380
      let bufW = 360
      let bufH = 380
      let rafId = 0
      let disposed = false
      const muscleLoadById = new Float32Array(16)

      const syncSizes = () => {
        const cssW = Math.max(180, container.clientWidth)
        const cssH = Math.max(260, container.clientHeight)
        const dpr = Math.min(window.devicePixelRatio || 1, 2)
        const nextVisW = Math.min(4096, Math.max(180, Math.round(cssW * dpr)))
        const nextVisH = Math.min(4096, Math.max(260, Math.round(cssH * dpr)))
        if (visCanvas.width !== nextVisW || visCanvas.height !== nextVisH) {
          visCanvas.width = nextVisW
          visCanvas.height = nextVisH
        }
        visW = nextVisW
        visH = nextVisH

        // Cap raster resolution uniformly so software frames stay under ~5ms while preserving aspect ratio
        const swScale = Math.min(dpr, 1.5, 560 / cssH, 760 / cssW)
        const nextBufW = Math.max(1, Math.round(cssW * swScale))
        const nextBufH = Math.max(1, Math.round(cssH * swScale))
        if (offCanvas.width !== nextBufW || offCanvas.height !== nextBufH || !swImageData) {
          offCanvas.width = nextBufW
          offCanvas.height = nextBufH
          swImageData = offCtx.createImageData(nextBufW, nextBufH)
          swBuffers = ensureSoftwareBuffers(
            swBuffers,
            nextBufW,
            nextBufH,
            meshInput?.vertexCount ?? 16384,
          )
          swBuffers.rgba = swImageData.data
        }
        bufW = nextBufW
        bufH = nextBufH
      }

      const hitTestSoftware = (clientX: number, clientY: number): BodySegmentId | null => {
        if (!swBuffers || !meshInput) return null
        const rect = visCanvas.getBoundingClientRect()
        if (rect.width <= 0 || rect.height <= 0) return null
        const px = Math.floor(((clientX - rect.left) / rect.width) * bufW)
        const py = Math.floor(((clientY - rect.top) / rect.height) * bufH)
        if (px < 0 || py < 0 || px >= bufW || py >= bufH) return null
        const segIdx = swBuffers.hitSeg[py * bufW + px]
        return SEG_INDEX_TO_ID[segIdx] ?? null
      }

      const drawSoftwareFrame = () => {
        if (disposed) return
        const o = orbitRef.current
        const isD = darkRef.current
        const camParams = {
          yaw: o.yaw,
          pitch: o.pitch,
          lookY,
          distance: camDistance,
          fovDeg: 30,
        }

        visCtx.clearRect(0, 0, visW, visH)
        const visBasis = buildCameraBasis(camParams, visW, visH)
        drawTurntableFloor2D(visCtx, visBasis, isD)

        if (!meshInput || !muscleMap || !swBuffers || !swImageData) return

        const c = colorsRef.current
        muscleLoadById.fill(0)
        for (const m of muscleLoadsRef.current ?? []) {
          const idx = MUSCLE_ID_TO_INDEX.get(m.id)
          if (idx !== undefined) muscleLoadById[idx] = clamp(m.intensity ?? 0, 0, 1)
        }

        const mMetric = metricRef.current
        const style: SoftwareRenderStyle = {
          segHexColors: [
            isD ? '#44444a' : '#dfddd9',
            c.torso || '#dc2626',
            c.left_arm || '#dc2626',
            c.right_arm || '#dc2626',
            c.left_leg || '#dc2626',
            c.right_leg || '#dc2626',
          ],
          frameHex: isD ? '#38383e' : '#eae7e3',
          inkHex: inkHexFor(mMetric, isD),
          selectedSeg: SEG_ID_TO_INDEX[selectedRef.current] ?? 1,
          hoveredSeg: hoveredRef.current ? SEG_ID_TO_INDEX[hoveredRef.current] : 0,
          dark: isD,
          muscleLoadById,
          segDefinition: morphParamsRef.current.definition,
          isFatMetric: mMetric === 'fat_ratio' || mMetric === 'fat_mass',
        }

        swBuffers = ensureSoftwareBuffers(swBuffers, bufW, bufH, meshInput.vertexCount)
        swBuffers.rgba = swImageData.data
        rasterizeBodyFrame(meshInput, muscleMap, camParams, style, swBuffers)
        offCtx.putImageData(swImageData, 0, 0)
        visCtx.imageSmoothingEnabled = true
        visCtx.imageSmoothingQuality = 'high'
        visCtx.drawImage(offCanvas, 0, 0, visW, visH)
      }

      const tickSoftware = () => {
        rafId = 0
        if (disposed) return
        const o = orbitRef.current
        let needsMore = false
        if (o.animatingPreset) {
          const dy = o.targetYaw - o.yaw
          const dp = o.targetPitch - o.pitch
          o.yaw += dy * 0.14
          o.pitch += dp * 0.14
          if (Math.abs(dy) < 0.002 && Math.abs(dp) < 0.002) {
            o.yaw = o.targetYaw
            o.pitch = o.targetPitch
            o.animatingPreset = false
          } else {
            needsMore = true
          }
        } else if (!o.dragging && Math.abs(o.velYaw) > 0.00025) {
          o.yaw += o.velYaw
          o.velYaw *= 0.91
          if (Math.abs(o.velYaw) > 0.00025) needsMore = true
        }
        drawSoftwareFrame()
        if (needsMore && !disposed) {
          rafId = window.requestAnimationFrame(tickSoftware)
        }
      }

      const requestDraw = () => {
        if (disposed || rafId !== 0) return
        rafId = window.requestAnimationFrame(tickSoftware)
      }
      swRequestDrawRef.current = requestDraw

      syncSizes()
      requestDraw()
      const ro = new ResizeObserver(() => {
        syncSizes()
        requestDraw()
      })
      ro.observe(container)

      const onPointerDown = (e: PointerEvent) => {
        if (e.button !== 0 && e.pointerType === 'mouse') return
        const o = orbitRef.current
        o.dragging = true
        o.moved = false
        o.animatingPreset = false
        o.velYaw = 0
        o.startX = e.clientX
        o.startY = e.clientY
        o.lastX = e.clientX
        o.lastY = e.clientY
      }

      const onWindowPointerMove = (e: PointerEvent) => {
        const o = orbitRef.current
        if (!o.dragging) return
        const totalDist = Math.hypot(e.clientX - o.startX, e.clientY - o.startY)
        if (!o.moved && totalDist > 4) {
          o.moved = true
          try {
            visCanvas.setPointerCapture(e.pointerId)
          } catch {
            // ignore synthetic events
          }
          visCanvas.style.cursor = 'grabbing'
        }
        if (o.moved) {
          const dx = e.clientX - o.lastX
          const dy = e.clientY - o.lastY
          o.lastX = e.clientX
          o.lastY = e.clientY
          const dYaw = -dx * 0.0115
          o.yaw += dYaw
          o.velYaw = dYaw
          o.pitch = clamp(o.pitch + dy * 0.007, -0.34, 0.44)
          requestDraw()
        }
      }

      const onCanvasHoverMove = (e: PointerEvent) => {
        if (orbitRef.current.dragging) return
        if (e.pointerType !== 'mouse' || e.target !== visCanvas) return
        const hit = hitTestSoftware(e.clientX, e.clientY)
        onHoverRef.current(hit)
        visCanvas.style.cursor = hit ? 'pointer' : 'grab'
      }

      const endDrag = (e: PointerEvent) => {
        const o = orbitRef.current
        if (!o.dragging) return
        const wasMoved = o.moved
        o.dragging = false
        o.moved = false
        if (visCanvas.hasPointerCapture(e.pointerId)) {
          try {
            visCanvas.releasePointerCapture(e.pointerId)
          } catch {
            // ignore
          }
        }
        visCanvas.style.cursor = 'grab'
        if (e.type === 'pointerup' && !wasMoved) {
          const hit = hitTestSoftware(e.clientX, e.clientY)
          if (hit) onSelectRef.current(hit)
        } else {
          if (e.target !== visCanvas) onHoverRef.current(null)
          if (Math.abs(o.velYaw) > 0.00025) requestDraw()
        }
      }

      const onPointerLeave = () => {
        if (!orbitRef.current.dragging) {
          onHoverRef.current(null)
        }
      }

      const disposeSoftware = () => {
        if (disposed) return
        disposed = true
        cancelled = true
        orbitRef.current.dragging = false
        orbitRef.current.moved = false
        if (rafId !== 0) {
          window.cancelAnimationFrame(rafId)
          rafId = 0
        }
        ro.disconnect()
        visCanvas.removeEventListener('pointerdown', onPointerDown)
        visCanvas.removeEventListener('pointermove', onCanvasHoverMove)
        visCanvas.removeEventListener('pointerleave', onPointerLeave)
        window.removeEventListener('pointermove', onWindowPointerMove)
        window.removeEventListener('pointerup', endDrag)
        window.removeEventListener('pointercancel', endDrag)
        swRequestDrawRef.current = null
        applyMorphFnRef.current = null
        visCanvas.width = 0
        visCanvas.height = 0
        offCanvas.width = 0
        offCanvas.height = 0
        visCanvas.remove()
      }

      visCanvas.addEventListener('pointerdown', onPointerDown)
      visCanvas.addEventListener('pointermove', onCanvasHoverMove)
      visCanvas.addEventListener('pointerleave', onPointerLeave)
      window.addEventListener('pointermove', onWindowPointerMove)
      window.addEventListener('pointerup', endDrag)
      window.addEventListener('pointercancel', endDrag)

      Promise.all([loadBodyMesh(), loadMuscleMapPixels(mapUrl)])
        .then(([parsed, pxMap]) => {
          if (cancelled || disposed) return
          const basePos = isFemale ? parsed.femalePositions : parsed.malePositions
          const fatDelta = isFemale ? parsed.femaleFatDelta : parsed.maleFatDelta
          const musDelta = isFemale ? parsed.femaleMuscleDelta : parsed.maleMuscleDelta
          const morphedPos = new Float32Array(basePos.length)
          const morphedNrm = new Float32Array(basePos.length)
          const applySwMorph = (params: BodyMorphParams) => {
            if (disposed) return
            applyBodyMorph(
              parsed.vertexCount,
              parsed.indices,
              basePos,
              fatDelta,
              musDelta,
              parsed.smoothSegWeights,
              params,
              morphedPos,
              morphedNrm,
            )
            requestDraw()
          }
          applySwMorph(morphParamsRef.current)
          applyMorphFnRef.current = applySwMorph

          meshInput = {
            vertexCount: parsed.vertexCount,
            indexCount: parsed.indexCount,
            indices: parsed.indices,
            uvs: parsed.uvs,
            positions: morphedPos,
            normals: morphedNrm,
            vertexSegIds: parsed.vertexSegIds,
            vertexMuscleIds: parsed.vertexMuscleIds,
          }
          muscleMap = pxMap
          requestDraw()
        })
        .catch(() => {
          if (!cancelled && !disposed) {
            disposeSoftware()
            setMeshError(true)
          }
        })

      return disposeSoftware
    }

    setRendererFailed(false)
    setMeshError(false)
    setRenderMode('webgl')
    swRequestDrawRef.current = null

    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
    renderer.outputColorSpace = THREE.SRGBColorSpace
    renderer.domElement.style.width = '100%'
    renderer.domElement.style.height = '100%'
    renderer.domElement.style.display = 'block'
    renderer.domElement.style.touchAction = 'none'
    container.replaceChildren(renderer.domElement)

    const scene = new THREE.Scene()
    const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 20)
    const lookTarget = new THREE.Vector3(0, lookY, 0)

    const isDarkInit = darkRef.current

    // Turntable floor shadow & subtle ring
    const shadowTex = createShadowTexture(isDarkInit)
    shadowTexRef.current = shadowTex
    shadowDarkRef.current = isDarkInit
    const shadowGeo = new THREE.PlaneGeometry(1.15, 1.15)
    const shadowMat = new THREE.MeshBasicMaterial({
      map: shadowTex,
      transparent: true,
      depthWrite: false,
    })
    shadowMatRef.current = shadowMat
    const shadowPlane = new THREE.Mesh(shadowGeo, shadowMat)
    shadowPlane.rotation.x = -Math.PI / 2
    shadowPlane.position.y = 0.002
    scene.add(shadowPlane)

    const ringGeo = new THREE.RingGeometry(0.42, 0.431, 64)
    const ringMat = new THREE.MeshBasicMaterial({
      color: new THREE.Color(isDarkInit ? '#ffffff' : '#0f172a'),
      transparent: true,
      opacity: isDarkInit ? 0.11 : 0.09,
      side: THREE.DoubleSide,
      depthWrite: false,
    })
    ringMatRef.current = ringMat
    const ringMesh = new THREE.Mesh(ringGeo, ringMat)
    ringMesh.rotation.x = -Math.PI / 2
    ringMesh.position.y = 0.003
    scene.add(ringMesh)

    const tickGeo = new THREE.PlaneGeometry(0.011, 0.042)
    for (let i = 0; i < 4; i++) {
      const angle = (i * Math.PI) / 2
      const tick = new THREE.Mesh(tickGeo, ringMat)
      tick.rotation.x = -Math.PI / 2
      tick.rotation.z = -angle
      tick.position.set(Math.sin(angle) * 0.452, 0.003, Math.cos(angle) * 0.452)
      scene.add(tick)
    }

    let bodyGeo: THREE.BufferGeometry | null = null
    let bodyMesh: THREE.Mesh | null = null
    let shaderMat: THREE.ShaderMaterial | null = null
    let maskTex: THREE.Texture | null = null
    let pendingTex: THREE.Texture | null = null
    let normalTex: THREE.Texture | null = null
    let pendingNormalTex: THREE.Texture | null = null
    let vertexSegIds: Uint8Array | null = null
    let rafId = 0
    let disposed = false

    const resize = () => {
      const w = Math.max(180, container.clientWidth)
      const h = Math.max(260, container.clientHeight)
      camera.aspect = w / h
      camera.updateProjectionMatrix()
      renderer.setSize(w, h, false)
    }
    resize()
    const ro = new ResizeObserver(resize)
    ro.observe(container)

    const raycaster = new THREE.Raycaster()
    const pointerNdc = new THREE.Vector2()

    const hitTest = (clientX: number, clientY: number): BodySegmentId | null => {
      if (!bodyMesh || !vertexSegIds) return null
      const rect = renderer.domElement.getBoundingClientRect()
      if (rect.width <= 0 || rect.height <= 0) return null
      pointerNdc.x = ((clientX - rect.left) / rect.width) * 2 - 1
      pointerNdc.y = -((clientY - rect.top) / rect.height) * 2 + 1
      raycaster.setFromCamera(pointerNdc, camera)
      const hits = raycaster.intersectObject(bodyMesh, false)
      if (!hits.length || !hits[0].face) return null
      const segIdx = vertexSegIds[hits[0].face.a]
      return SEG_INDEX_TO_ID[segIdx] ?? null
    }

    const dom = renderer.domElement
    const onPointerDown = (e: PointerEvent) => {
      if (e.button !== 0 && e.pointerType === 'mouse') return
      const o = orbitRef.current
      o.dragging = true
      o.moved = false
      o.animatingPreset = false
      o.velYaw = 0
      o.startX = e.clientX
      o.startY = e.clientY
      o.lastX = e.clientX
      o.lastY = e.clientY
    }

    const onWindowPointerMove = (e: PointerEvent) => {
      const o = orbitRef.current
      if (!o.dragging) return
      const totalDist = Math.hypot(e.clientX - o.startX, e.clientY - o.startY)
      if (!o.moved && totalDist > 4) {
        o.moved = true
        try {
          dom.setPointerCapture(e.pointerId)
        } catch {
          // ignore synthetic events
        }
        dom.style.cursor = 'grabbing'
      }
      if (o.moved) {
        const dx = e.clientX - o.lastX
        const dy = e.clientY - o.lastY
        o.lastX = e.clientX
        o.lastY = e.clientY
        const dYaw = -dx * 0.0115
        o.yaw += dYaw
        o.velYaw = dYaw
        o.pitch = clamp(o.pitch + dy * 0.007, -0.34, 0.44)
      }
    }

    const onCanvasHoverMove = (e: PointerEvent) => {
      if (orbitRef.current.dragging) return
      if (e.pointerType !== 'mouse' || e.target !== dom) return
      const hit = hitTest(e.clientX, e.clientY)
      onHoverRef.current(hit)
      dom.style.cursor = hit ? 'pointer' : 'grab'
    }

    const endDrag = (e: PointerEvent) => {
      const o = orbitRef.current
      if (!o.dragging) return
      const wasMoved = o.moved
      o.dragging = false
      o.moved = false
      if (dom.hasPointerCapture(e.pointerId)) {
        try {
          dom.releasePointerCapture(e.pointerId)
        } catch {
          // ignore
        }
      }
      dom.style.cursor = 'grab'
      if (e.type === 'pointerup' && !wasMoved) {
        const hit = hitTest(e.clientX, e.clientY)
        if (hit) onSelectRef.current(hit)
      } else if (e.target !== dom) {
        onHoverRef.current(null)
      }
    }

    const onPointerLeave = () => {
      if (!orbitRef.current.dragging) {
        onHoverRef.current(null)
      }
    }

    const disposeScene = () => {
      if (disposed) return
      disposed = true
      cancelled = true
      orbitRef.current.dragging = false
      orbitRef.current.moved = false
      window.cancelAnimationFrame(rafId)
      ro.disconnect()
      dom.removeEventListener('pointerdown', onPointerDown)
      dom.removeEventListener('pointermove', onCanvasHoverMove)
      dom.removeEventListener('pointerleave', onPointerLeave)
      dom.removeEventListener('webglcontextlost', onContextLost)
      window.removeEventListener('pointermove', onWindowPointerMove)
      window.removeEventListener('pointerup', endDrag)
      window.removeEventListener('pointercancel', endDrag)

      bodyGeo?.dispose()
      shaderMat?.dispose()
      maskTex?.dispose()
      if (pendingTex && pendingTex !== maskTex) {
        pendingTex.dispose()
      }
      normalTex?.dispose()
      if (pendingNormalTex && pendingNormalTex !== normalTex) {
        pendingNormalTex.dispose()
      }
      shadowGeo.dispose()
      ringGeo.dispose()
      tickGeo.dispose()
      shadowMat.dispose()
      ringMat.dispose()
      if (shadowTexRef.current && shadowTexRef.current !== shadowTex) {
        shadowTexRef.current.dispose()
      }
      shadowTex.dispose()
      shaderMatRef.current = null
      muscleLoadAttrRef.current = null
      vertexMuscleIdsRef.current = null
      ringMatRef.current = null
      shadowMatRef.current = null
      shadowTexRef.current = null
      shadowDarkRef.current = null
      applyMorphFnRef.current = null
      renderer.dispose()
      dom.remove()
    }

    const onContextLost = (e: Event) => {
      e.preventDefault()
      disposeScene()
      setForceSoftware(true)
    }

    dom.style.cursor = 'grab'
    dom.addEventListener('pointerdown', onPointerDown)
    dom.addEventListener('pointermove', onCanvasHoverMove)
    dom.addEventListener('pointerleave', onPointerLeave)
    dom.addEventListener('webglcontextlost', onContextLost)
    window.addEventListener('pointermove', onWindowPointerMove)
    window.addEventListener('pointerup', endDrag)
    window.addEventListener('pointercancel', endDrag)

    const texLoader = new THREE.TextureLoader()

    Promise.all([
      loadBodyMesh(),
      new Promise<THREE.Texture>((resolve, reject) => {
        pendingTex = texLoader.load(mapUrl, resolve, undefined, reject)
      }),
      new Promise<THREE.Texture>((resolve, reject) => {
        pendingNormalTex = texLoader.load(normalMapUrl, resolve, undefined, reject)
      }),
    ])
      .then(([parsed, tex, nrmTex]) => {
        if (cancelled || disposed) {
          tex.dispose()
          nrmTex.dispose()
          return
        }
        tex.colorSpace = THREE.NoColorSpace
        tex.minFilter = THREE.LinearFilter
        tex.magFilter = THREE.LinearFilter
        tex.generateMipmaps = false
        tex.needsUpdate = true
        maskTex = tex

        nrmTex.colorSpace = THREE.NoColorSpace
        nrmTex.minFilter = THREE.LinearFilter
        nrmTex.magFilter = THREE.LinearFilter
        nrmTex.generateMipmaps = false
        nrmTex.needsUpdate = true
        normalTex = nrmTex

        vertexSegIds = parsed.vertexSegIds
        vertexMuscleIdsRef.current = parsed.vertexMuscleIds
        const basePos = isFemale ? parsed.femalePositions : parsed.malePositions
        const fatDelta = isFemale ? parsed.femaleFatDelta : parsed.maleFatDelta
        const musDelta = isFemale ? parsed.femaleMuscleDelta : parsed.maleMuscleDelta
        const morphedPos = new Float32Array(basePos.length)
        const morphedNrm = new Float32Array(basePos.length)

        const geo = new THREE.BufferGeometry()
        const posAttr = new THREE.BufferAttribute(morphedPos, 3)
        const nrmAttr = new THREE.BufferAttribute(morphedNrm, 3)
        geo.setAttribute('position', posAttr)
        geo.setAttribute('normal', nrmAttr)
        geo.setAttribute('uv', new THREE.BufferAttribute(parsed.uvs, 2))

        const applyGlMorph = (params: BodyMorphParams) => {
          if (disposed) return
          applyBodyMorph(
            parsed.vertexCount,
            parsed.indices,
            basePos,
            fatDelta,
            musDelta,
            parsed.smoothSegWeights,
            params,
            morphedPos,
            morphedNrm,
          )
          posAttr.needsUpdate = true
          nrmAttr.needsUpdate = true
          geo.computeBoundingSphere()
          if (shaderMat) {
            const defs = shaderMat.uniforms.uSegDefinition.value as number[]
            for (let s = 0; s < 6; s++) defs[s] = params.definition[s]
            shaderMat.uniformsNeedUpdate = true
          }
        }
        applyGlMorph(morphParamsRef.current)
        applyMorphFnRef.current = applyGlMorph

        // Build worked-muscle intensities from latest ref inside .then() to avoid mid-fetch stale loads
        const loadArr = new Float32Array(16)
        for (const m of muscleLoadsRef.current ?? []) {
          const idx = MUSCLE_ID_TO_INDEX.get(m.id)
          if (idx !== undefined) loadArr[idx] = clamp(m.intensity ?? 0, 0, 1)
        }
        const vLoads = new Float32Array(parsed.vertexCount)
        for (let i = 0; i < parsed.vertexCount; i++) {
          vLoads[i] = loadArr[parsed.vertexMuscleIds[i]] ?? 0
        }
        const loadAttr = new THREE.BufferAttribute(vLoads, 1)
        geo.setAttribute('aMuscleLoad', loadAttr)
        muscleLoadAttrRef.current = loadAttr
        geo.setIndex(new THREE.BufferAttribute(parsed.indices, 1))
        bodyGeo = geo

        const c = colorsRef.current
        const isD = darkRef.current
        const mMetric = metricRef.current
        const segCols = [
          new THREE.Color(isD ? '#44444a' : '#dfddd9'),
          new THREE.Color(c.torso || '#dc2626'),
          new THREE.Color(c.left_arm || '#dc2626'),
          new THREE.Color(c.right_arm || '#dc2626'),
          new THREE.Color(c.left_leg || '#dc2626'),
          new THREE.Color(c.right_leg || '#dc2626'),
        ]
        const initDefs = Array.from(morphParamsRef.current.definition)

        const mat = new THREE.ShaderMaterial({
          vertexShader: ANATOMY_VERTEX_SHADER,
          fragmentShader: ANATOMY_FRAGMENT_SHADER,
          uniforms: {
            uMuscleMap: { value: tex },
            uNormalMap: { value: nrmTex },
            uSegColors: { value: segCols },
            uSegDefinition: { value: initDefs },
            uFrameColor: { value: new THREE.Color(isD ? '#38383e' : '#eae7e3') },
            uInkColor: { value: new THREE.Color(inkHexFor(mMetric, isD)) },
            uSelectedSeg: { value: SEG_ID_TO_INDEX[selectedRef.current] ?? 1 },
            uHoveredSeg: { value: hoveredRef.current ? SEG_ID_TO_INDEX[hoveredRef.current] : 0 },
            uDark: { value: isD ? 1.0 : 0.0 },
            uIsFatMetric: { value: mMetric === 'fat_ratio' || mMetric === 'fat_mass' ? 1.0 : 0.0 },
          },
        })
        shaderMat = mat
        shaderMatRef.current = mat

        const mesh = new THREE.Mesh(geo, mat)
        bodyMesh = mesh
        scene.add(mesh)
      })
      .catch(() => {
        if (!cancelled && !disposed) {
          disposeScene()
          setMeshError(true)
        }
      })

    const renderLoop = () => {
      if (disposed) return
      const o = orbitRef.current
      if (o.animatingPreset) {
        const dy = o.targetYaw - o.yaw
        const dp = o.targetPitch - o.pitch
        o.yaw += dy * 0.14
        o.pitch += dp * 0.14
        if (Math.abs(dy) < 0.002 && Math.abs(dp) < 0.002) {
          o.yaw = o.targetYaw
          o.pitch = o.targetPitch
          o.animatingPreset = false
        }
      } else if (!o.dragging && Math.abs(o.velYaw) > 0.00025) {
        o.yaw += o.velYaw
        o.velYaw *= 0.91
      }

      const cosP = Math.cos(o.pitch)
      camera.position.set(
        Math.sin(o.yaw) * cosP * camDistance,
        lookTarget.y + Math.sin(o.pitch) * camDistance,
        Math.cos(o.yaw) * cosP * camDistance,
      )
      camera.lookAt(lookTarget)
      renderer.render(scene, camera)
      rafId = window.requestAnimationFrame(renderLoop)
    }
    rafId = window.requestAnimationFrame(renderLoop)

    return disposeScene
  }, [figure, forceSoftware])

  // Update live 3D body-fat & muscularity morph geometry + shader definition whenever fat % changes
  const torsoFat = segmentFatPct?.torso ?? null
  const leftArmFat = segmentFatPct?.left_arm ?? null
  const rightArmFat = segmentFatPct?.right_arm ?? null
  const leftLegFat = segmentFatPct?.left_leg ?? null
  const rightLegFat = segmentFatPct?.right_leg ?? null
  useEffect(() => {
    const nextParams = computeSegmentBodyParams(
      figure,
      {
        torso: torsoFat,
        left_arm: leftArmFat,
        right_arm: rightArmFat,
        left_leg: leftLegFat,
        right_leg: rightLegFat,
      },
      wholeBodyFatPct,
    )
    morphParamsRef.current = nextParams
    applyMorphFnRef.current?.(nextParams)
  }, [figure, torsoFat, leftArmFat, rightArmFat, leftLegFat, rightLegFat, wholeBodyFatPct])

  // Update dynamic shader uniforms (colors, metric ink, worked muscles, selection, hover, theme)
  useEffect(() => {
    swRequestDrawRef.current?.()
    const mat = shaderMatRef.current
    if (!mat) return
    const segCols = mat.uniforms.uSegColors.value as THREE.Color[]
    segCols[0].set(dark ? '#44444a' : '#dfddd9')
    segCols[1].set(segmentColors.torso || '#dc2626')
    segCols[2].set(segmentColors.left_arm || '#dc2626')
    segCols[3].set(segmentColors.right_arm || '#dc2626')
    segCols[4].set(segmentColors.left_leg || '#dc2626')
    segCols[5].set(segmentColors.right_leg || '#dc2626')

    ;(mat.uniforms.uFrameColor.value as THREE.Color).set(dark ? '#38383e' : '#eae7e3')
    ;(mat.uniforms.uInkColor.value as THREE.Color).set(inkHexFor(metric, dark))
    mat.uniforms.uSelectedSeg.value = SEG_ID_TO_INDEX[selectedSegment] ?? 1
    mat.uniforms.uHoveredSeg.value = hoveredSegment ? SEG_ID_TO_INDEX[hoveredSegment] : 0
    mat.uniforms.uDark.value = dark ? 1.0 : 0.0
    mat.uniforms.uIsFatMetric.value = metric === 'fat_ratio' || metric === 'fat_mass' ? 1.0 : 0.0
    const defs = mat.uniforms.uSegDefinition.value as number[]
    for (let s = 0; s < 6; s++) defs[s] = morphParamsRef.current.definition[s]

    const loadAttr = muscleLoadAttrRef.current
    const vMuscles = vertexMuscleIdsRef.current
    if (loadAttr && vMuscles) {
      const byIdx = new Float32Array(16)
      for (const m of muscleLoads ?? []) {
        const idx = MUSCLE_ID_TO_INDEX.get(m.id)
        if (idx !== undefined) byIdx[idx] = clamp(m.intensity ?? 0, 0, 1)
      }
      const arr = loadAttr.array as Float32Array
      for (let i = 0; i < vMuscles.length; i++) {
        arr[i] = byIdx[vMuscles[i]] ?? 0
      }
      loadAttr.needsUpdate = true
    }
    mat.uniformsNeedUpdate = true
  }, [segmentColors, metric, muscleLoads, selectedSegment, hoveredSegment, dark])

  // Update theme-dependent studio floor shadow & ring (skip duplicate initial mount allocation)
  useEffect(() => {
    if (ringMatRef.current) {
      ringMatRef.current.color.set(dark ? '#ffffff' : '#0f172a')
      ringMatRef.current.opacity = dark ? 0.11 : 0.09
    }
    if (shadowMatRef.current && shadowDarkRef.current !== dark) {
      const nextTex = createShadowTexture(dark)
      shadowMatRef.current.map = nextTex
      shadowMatRef.current.needsUpdate = true
      if (shadowTexRef.current) shadowTexRef.current.dispose()
      shadowTexRef.current = nextTex
      shadowDarkRef.current = dark
    }
  }, [dark])

  if (rendererFailed || meshError) {
    return (
      <div className="h-[340px] sm:h-[380px] flex items-center justify-center text-xs text-neutral-500 dark:text-neutral-400 text-center px-4">
        {meshError
          ? 'Could not load the 3D anatomical model. Select a body region from the cards to inspect its metrics.'
          : '3D anatomical view is unavailable in this browser. Select a body region from the cards to inspect its metrics.'}
      </div>
    )
  }

  return (
    <div
      ref={containerRef}
      role="img"
      aria-label={`Interactive 3D ${figure} anatomical body model. Selected region: ${BODY_SEGMENT_LABELS[selectedSegment]}. Drag to rotate 360 degrees and click any region to inspect.`}
      data-testid="human-body-3d"
      data-anatomy-figure={figure}
      data-render-mode={renderMode}
      className="relative w-full h-[350px] sm:h-[400px] select-none"
    />
  )
}
