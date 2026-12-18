#!/usr/bin/env python3
"""Frontend tests for 3D sculpted human body, Canvas 2D software 3D fallback,
segmental averaging/colors, training overlay, module-attached date ranges,
and auto-avatar behavior (HUD-565, HUD-566, HUD-567, HUD-568)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "src"

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}: {detail}")
        failures.append(name)


def _bundle_ts(entry: Path, out: Path) -> None:
    esbuild = ROOT / "frontend" / "node_modules" / ".bin" / "esbuild"
    assert esbuild.exists(), f"missing esbuild at {esbuild}"
    env = {**os.environ, "NODE_PATH": str(ROOT / "frontend" / "node_modules")}
    res = subprocess.run(
        [
            str(esbuild),
            str(entry),
            "--bundle",
            "--platform=node",
            "--format=cjs",
            "--jsx=automatic",
            "--loader:.bin=empty",
            "--loader:.png=empty",
            f"--outfile={out}",
        ],
        cwd=str(ROOT / "frontend"),
        env=env,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"esbuild failed:\n{res.stderr}")


def test_human_body_3d_geometry():
    assets_dir = SRC / "assets" / "body3d"
    mesh_bin = assets_dir / "body-mesh.bin"
    male_png = assets_dir / "muscle-map-male.png"
    female_png = assets_dir / "muscle-map-female.png"
    male_nrm_png = assets_dir / "normal-map-male.png"
    female_nrm_png = assets_dir / "normal-map-female.png"
    lic_txt = assets_dir / "LICENSE.txt"

    check("CC0 MakeHuman body3d v2 assets, normal maps, and LICENSE.txt exist",
          mesh_bin.exists() and male_png.exists() and female_png.exists()
          and male_nrm_png.exists() and female_nrm_png.exists() and lic_txt.exists()
          and "CC0 1.0" in lic_txt.read_text(encoding="utf-8"))

    # Verify all 4 PNGs are 1024x1024 opaque RGB (color type 2 in PNG IHDR) so Safari never premultiplies alpha
    for label, png in (
        ("male muscle-map", male_png),
        ("female muscle-map", female_png),
        ("male normal-map", male_nrm_png),
        ("female normal-map", female_nrm_png),
    ):
        hdr = png.read_bytes()[:29]
        png_w = int.from_bytes(hdr[16:20], "big")
        png_h = int.from_bytes(hdr[20:24], "big")
        color_type = hdr[25]
        check(f"{label} PNG is 1024x1024 opaque RGB (color_type=2)",
              hdr[:8] == b"\x89PNG\r\n\x1a\n" and png_w == 1024 and png_h == 1024 and color_type == 2,
              (png_w, png_h, color_type))

    with tempfile.TemporaryDirectory() as td:
        bundle = Path(td) / "body3d.cjs"
        # Strip ?url suffixes on a copy so esbuild bundles cleanly in Node
        tmp_src = Path(td) / "HumanBody3D.tsx"
        raw_tsx = (SRC / "components" / "body" / "HumanBody3D.tsx").read_text(encoding="utf-8")
        raw_tsx = raw_tsx.replace("?url'", "'").replace('?url"', '"')
        # Point relative imports back to real SRC
        raw_tsx = raw_tsx.replace("../../", str(SRC) + "/").replace("../workouts/", str(SRC / "components" / "workouts") + "/")
        tmp_src.write_text(raw_tsx, encoding="utf-8")
        _bundle_ts(tmp_src, bundle)
        script = f"""
const fs = require('fs');
const mod = require({json.dumps(str(bundle))});
const buf = fs.readFileSync({json.dumps(str(mesh_bin))});
const ab = buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength);
const parsed = mod.parseBodyMeshBinary(ab);

let nonFinite = 0, badIdx = 0, badUv = 0;
for (let i = 0; i < parsed.indexCount; i++) {{
  if (parsed.indices[i] >= parsed.vertexCount) badIdx++;
}}
for (let i = 0; i < parsed.uvs.length; i++) {{
  const u = parsed.uvs[i];
  if (!Number.isFinite(u) || u < 0 || u > 1) badUv++;
}}

const segSet = new Set();
const musSet = new Set();
for (let i = 0; i < parsed.vertexCount; i++) {{
  segSet.add(parsed.vertexSegIds[i]);
  musSet.add(parsed.vertexMuscleIds[i]);
}}

const stats = {{}};
for (const [fig, pos, nrm] of [
  ['male', parsed.malePositions, parsed.maleNormals],
  ['female', parsed.femalePositions, parsed.femaleNormals],
]) {{
  const bySeg = {{}};
  for (let s = 0; s <= 5; s++) bySeg[s] = {{ count: 0, sumX: 0, minX: Infinity, maxX: -Infinity, minY: Infinity, maxY: -Infinity, minZ: Infinity, maxZ: -Infinity }};
  for (let i = 0; i < parsed.vertexCount; i++) {{
    const x = pos[i * 3], y = pos[i * 3 + 1], z = pos[i * 3 + 2];
    const nx = nrm[i * 3], ny = nrm[i * 3 + 1], nz = nrm[i * 3 + 2];
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z) ||
        !Number.isFinite(nx) || !Number.isFinite(ny) || !Number.isFinite(nz)) nonFinite++;
    const s = parsed.vertexSegIds[i];
    const b = bySeg[s];
    b.count++; b.sumX += x;
    if (x < b.minX) b.minX = x; if (x > b.maxX) b.maxX = x;
    if (y < b.minY) b.minY = y; if (y > b.maxY) b.maxY = y;
    if (z < b.minZ) b.minZ = z; if (z > b.maxZ) b.maxZ = z;
  }}
  stats[fig] = {{
    height: Number(Math.max(...Object.values(bySeg).map((b) => b.maxY)).toFixed(3)),
    torsoSpanX: Number((bySeg[1].maxX - bySeg[1].minX).toFixed(4)),
    torsoSpanZ: Number((bySeg[1].maxZ - bySeg[1].minZ).toFixed(4)),
    leftArmMeanX: Number((bySeg[2].sumX / bySeg[2].count).toFixed(4)),
    rightArmMeanX: Number((bySeg[3].sumX / bySeg[3].count).toFixed(4)),
    leftLegMeanX: Number((bySeg[4].sumX / bySeg[4].count).toFixed(4)),
    rightLegMeanX: Number((bySeg[5].sumX / bySeg[5].count).toFixed(4)),
  }};
}}
// Verify hostile overflow header is rejected cleanly (no 32-bit bitwise wraparound)
let overflowRejected = false;
try {{
  const bad = new ArrayBuffer(32);
  const dv = new DataView(bad);
  dv.setUint32(0, 0x48423344, true);
  dv.setUint32(4, 1, true);
  dv.setUint32(8, 0x20000000, true);
  dv.setUint32(12, 0x40000000, true);
  mod.parseBodyMeshBinary(bad);
}} catch (_e) {{
  overflowRejected = true;
}}

console.log(JSON.stringify({{
  vertexCount: parsed.vertexCount,
  triCount: parsed.indexCount / 3,
  nonFinite, badIdx, badUv,
  overflowRejected,
  segs: Array.from(segSet).sort((a, b) => a - b),
  muscles: Array.from(musSet).sort((a, b) => a - b),
  stats,
}}));
"""
        proc = subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
        data = json.loads(proc.stdout)

    check("Sculpted CC0 mesh has >25,000 tris, 0 non-finite verts, 0 OOB indices, valid UVs, rejects overflow headers",
          data["triCount"] > 25000 and data["nonFinite"] == 0 and data["badIdx"] == 0 and data["badUv"] == 0 and data["overflowRejected"],
          (data["triCount"], data["nonFinite"], data["badIdx"], data["badUv"], data["overflowRejected"]))
    check("All 6 segment IDs (0..5) and all 15 canonical muscle IDs (1..15) present in binary mesh",
          data["segs"] == [0, 1, 2, 3, 4, 5] and all(m in data["muscles"] for m in range(1, 16)),
          (data["segs"], data["muscles"]))
    for fig in ("male", "female"):
        st = data["stats"][fig]
        torso_ratio = st["torsoSpanZ"] / max(0.001, st["torsoSpanX"])
        check(f"{fig} sculpted torso has real 3D depth (spanZ/spanX > 0.45)",
              torso_ratio > 0.45, (st["torsoSpanX"], st["torsoSpanZ"], torso_ratio))
        check(f"{fig} anatomical 3D L/R chirality (+X=left, -X=right)",
              st["leftArmMeanX"] > 0.15 and st["rightArmMeanX"] < -0.15
              and st["leftLegMeanX"] > 0.05 and st["rightLegMeanX"] < -0.05,
              st)
    check("Male and female meshes have distinct sculpted heights/proportions",
          data["stats"]["male"]["height"] > data["stats"]["female"]["height"] + 0.08,
          (data["stats"]["male"]["height"], data["stats"]["female"]["height"]))


def test_segmental_comp_helpers():
    with tempfile.TemporaryDirectory() as td:
        bundle = Path(td) / "comp.cjs"
        _bundle_ts(SRC / "lib" / "segmentalComp.ts", bundle)
        script = f"""
const m = require({json.dumps(str(bundle))});
function mkPt(date, torsoM, laM, raM, llM, rlM, torsoFR) {{
  return {{
    date,
    timestamp: date + 'T08:00:00',
    grpid: Number(date.replace(/-/g, '')),
    segments: {{
      torso: {{ position: 12, muscle_mass: torsoM, fat_mass: 9.0, fat_free_mass: torsoM + 1.5, fat_ratio: torsoFR }},
      left_arm: {{ position: 3, muscle_mass: laM, fat_mass: 0.9, fat_free_mass: laM + 0.3, fat_ratio: 16.0 }},
      right_arm: {{ position: 2, muscle_mass: raM, fat_mass: 0.9, fat_free_mass: raM + 0.3, fat_ratio: 16.0 }},
      left_leg: {{ position: 10, muscle_mass: llM, fat_mass: 2.5, fat_free_mass: llM + 0.7, fat_ratio: 18.0 }},
      right_leg: {{ position: 11, muscle_mass: rlM, fat_mass: 2.5, fat_free_mass: rlM + 0.7, fat_ratio: 18.0 }},
    }},
  }};
}}
const series = [
  mkPt('2026-04-01', 33.0, 4.0, 3.8, 10.0, 10.0, 22.0),
  mkPt('2026-04-05', 33.4, 4.0, 3.8, 10.2, 10.0, 21.6),
  mkPt('2026-06-04', 34.4, 4.3, 4.1, 10.7, 10.5, 20.2),
  mkPt('2026-06-08', 34.8, 4.4, 4.2, 10.9, 10.7, 19.8),
  mkPt('2026-06-10', 35.0, 4.5, 4.3, 11.1, 10.9, 19.6),
];
const avg7 = m.averageSegmentsInWindow(series, '2026-06-10', 7);
const avg14 = m.averageSegmentsInWindow(series, '2026-06-10', 14);
const chg = m.computePeriodChange(series, series);

function hexRgb(hex) {{
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}}
const muscleLight = hexRgb(m.segmentMetricColor('muscle_mass', 34, 4, 35, false, 'male'));
const muscleDark = hexRgb(m.segmentMetricColor('muscle_mass', 34, 4, 35, true, 'male'));
const fatLight = hexRgb(m.segmentMetricColor('fat_ratio', 24, 10, 35, false, 'male'));
const fatDark = hexRgb(m.segmentMetricColor('fat_ratio', 24, 10, 35, true, 'male'));

const trainingDaily = [
  {{ date: '2026-06-05', total_sets: 12, total_volume_kg: 6000, regions: {{ torso: {{ effective_sets: 8, direct_sets: 8, volume_kg: 4000 }}, arms: {{ effective_sets: 4, direct_sets: 2, volume_kg: 1200 }}, legs: {{ effective_sets: 2, direct_sets: 2, volume_kg: 800 }} }} }},
  {{ date: '2026-06-09', total_sets: 10, total_volume_kg: 5000, regions: {{ torso: {{ effective_sets: 2, direct_sets: 0, volume_kg: 1000 }}, arms: {{ effective_sets: 0, direct_sets: 0, volume_kg: 0 }}, legs: {{ effective_sets: 10, direct_sets: 10, volume_kg: 5000 }} }} }},
];
const rollLegs = m.computeRollingTraining7d(trainingDaily, ['2026-06-08', '2026-06-10'], 'legs');
const rollAll = m.computeRollingTraining7d(trainingDaily, ['2026-06-10'], 'all');
const regTot = m.computeRegionWindowTotals(trainingDaily, '2026-06-10', 7, 'legs');
const spine = m.buildTrainingSpineDates('2026-06-01', '2026-06-10', ['2026-06-01', '2026-06-10']);
const limbGainHex = m.segmentChangeColor('muscle_mass', 0.3, 2.0, false, 4.0);
const limbGainRgb = hexRgb(limbGainHex);
const setBadges = {{
  zero: m.formatSetsBadge(0),
  neg: m.formatSetsBadge(-2),
  nan: m.formatSetsBadge(NaN),
  inf: m.formatSetsBadge(Infinity),
  tiny: m.formatSetsBadge(0.04),
  subOne: m.formatSetsBadge(0.5),
  one: m.formatSetsBadge(1),
  oneFloat: m.formatSetsBadge(1.0),
  roundDownToOne: m.formatSetsBadge(1.04),
  roundToOne: m.formatSetsBadge(0.99),
  half: m.formatSetsBadge(4.5),
  roundUpInt: m.formatSetsBadge(7.96),
  eight: m.formatSetsBadge(8),
}};
const waterSplit = {{
  exact: m.computeBodyWaterSplit(30, 20),
  rounded: m.computeBodyWaterSplit(29, 20),
  allInside: m.computeBodyWaterSplit(30, 0),
  allOutside: m.computeBodyWaterSplit(0, 30),
  zeros: m.computeBodyWaterSplit(0, 0),
  negFirst: m.computeBodyWaterSplit(-5, 20),
  negSecond: m.computeBodyWaterSplit(20, -5),
  overCap: m.computeBodyWaterSplit(600, 600),
  huge: m.computeBodyWaterSplit(1e308, 1e308),
  missingFirst: m.computeBodyWaterSplit(null, 20),
  missingSecond: m.computeBodyWaterSplit(20, null),
  nanSecond: m.computeBodyWaterSplit(20, NaN),
}};

console.log(JSON.stringify({{ avg7, avg14, chg, muscleLight, muscleDark, fatLight, fatDark, rollLegs, rollAll, regTot, spine, limbGainRgb, setBadges, waterSplit }}));
"""
        proc = subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
        res = json.loads(proc.stdout)

    # 7d avg ending 2026-06-10 includes 06-04, 06-08, 06-10 (3 scans -> avg torso muscle = (34.4+34.8+35.0)/3 = 34.73)
    check("7d avg averages all 3 scans in trailing 7 days and computes symmetry",
          res["avg7"]["scanCount"] == 3
          and abs(res["avg7"]["segments"]["torso"]["muscle_mass"] - 34.73) < 0.02
          and abs(res["avg7"]["symmetry"]["arms_muscle_diff_kg"] - 0.2) < 0.02,
          res["avg7"])
    # Change mode compares end 14d avg (34.73) vs baseline 14d avg (33.2) -> +1.53 kg torso muscle, -1.9 pp fat
    check("Change mode computes smoothed end-vs-baseline delta (+1.53 kg muscle, -1.9 pp fat)",
          res["chg"]["hasComparison"] is True
          and abs(res["chg"]["deltas"]["torso"]["muscle_mass"] - 1.53) < 0.05
          and abs(res["chg"]["deltas"]["torso"]["fat_ratio"] - (-1.9)) < 0.15,
          res["chg"]["deltas"]["torso"])
    # Colors: Muscle = Red (R clearly dominant over G and B), Fat = Yellow (both R & G clearly higher than B)
    ml, md = res["muscleLight"], res["muscleDark"]
    fl, fd = res["fatLight"], res["fatDark"]
    check("Muscle color ramp is red in light & dark mode",
          ml[0] > ml[1] + 40 and ml[0] > ml[2] + 40 and md[0] > md[1] + 40 and md[0] > md[2] + 40,
          (ml, md))
    check("Fat color ramp is yellow in light & dark mode",
          fl[0] > fl[2] + 80 and fl[1] > fl[2] + 60 and fd[0] > fd[2] + 80 and fd[1] > fd[2] + 60,
          (fl, fd))
    # Rolling 7d training load alignment
    check("Rolling 7d training aligns legs (2.0 on 06-08, 12.0 on 06-10) and all (22.0 on 06-10)",
          res["rollLegs"][0]["effectiveSets7d"] == 2.0
          and res["rollLegs"][1]["effectiveSets7d"] == 12.0
          and res["rollAll"][0]["effectiveSets7d"] == 22.0,
          (res["rollLegs"], res["rollAll"]))
    check("Deduplicated regional window totals & continuous calendar spine work cleanly",
          res["regTot"]["effectiveSets"] == 12.0
          and res["regTot"]["volumeKg"] == 5800.0
          and len(res["spine"]) == 10,
          (res["regTot"], len(res["spine"])))
    # +0.3 kg on a 4.0 kg arm (+7.5%) renders strongly red even when torso maxAbs=2.0 kg
    lg = res["limbGainRgb"]
    check("Relative-% Change coloring preserves strong red signal on limb gains",
          lg[0] > lg[1] + 80 and lg[0] > lg[2] + 80,
          lg)
    sb = res["setBadges"]
    check("formatSetsBadge uses explicit set/sets (never bare 's' that reads like seconds)",
          sb["zero"] == "0"
          and sb["neg"] == "0"
          and sb["nan"] == "0"
          and sb["inf"] == "0"
          and sb["tiny"] == "0"
          and sb["subOne"] == "0.5 sets"
          and sb["one"] == "1 set"
          and sb["oneFloat"] == "1 set"
          and sb["roundDownToOne"] == "1 set"
          and sb["roundToOne"] == "1 set"
          and sb["half"] == "4.5 sets"
          and sb["roundUpInt"] == "8 sets"
          and sb["eight"] == "8 sets",
          sb)
    ws = res["waterSplit"]
    check("computeBodyWaterSplit returns plain total + 100%-summed cell percentages and rejects invalid inputs",
          ws["exact"] == {"totalKg": 50, "insideCellsPct": 60, "outsideCellsPct": 40}
          and ws["rounded"] == {"totalKg": 49, "insideCellsPct": 59, "outsideCellsPct": 41}
          and ws["allInside"] == {"totalKg": 30, "insideCellsPct": 100, "outsideCellsPct": 0}
          and ws["allOutside"] == {"totalKg": 30, "insideCellsPct": 0, "outsideCellsPct": 100}
          and ws["zeros"] is None
          and ws["negFirst"] is None
          and ws["negSecond"] is None
          and ws["overCap"] is None
          and ws["huge"] is None
          and ws["missingFirst"] is None
          and ws["missingSecond"] is None
          and ws["nanSecond"] is None,
          ws)


def test_segmental_ewma_trends():
    with tempfile.TemporaryDirectory() as td:
        bundle = Path(td) / "comp.cjs"
        _bundle_ts(SRC / "lib" / "segmentalComp.ts", bundle)
        script = f"""
const m = require({json.dumps(str(bundle))});

function addDays(base, n) {{
  const d = new Date(base + 'T00:00:00Z');
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}}

function mkScan(date, torsoM, laM, raM, llM, rlM, armFr = 16.0, omitRightArm = false) {{
  const segs = {{
    torso: {{ position: 12, muscle_mass: torsoM, fat_mass: 9.0, fat_free_mass: torsoM + 1.5, fat_ratio: 20.0 }},
    left_arm: {{ position: 3, muscle_mass: laM, fat_mass: 0.9, fat_free_mass: laM + 0.3, fat_ratio: armFr }},
    left_leg: {{ position: 10, muscle_mass: llM, fat_mass: 2.5, fat_free_mass: llM + 0.7, fat_ratio: 18.0 }},
    right_leg: {{ position: 11, muscle_mass: rlM, fat_mass: 2.5, fat_free_mass: rlM + 0.7, fat_ratio: 18.0 }},
  }};
  if (!omitRightArm) {{
    segs.right_arm = {{ position: 2, muscle_mass: raM, fat_mass: 0.9, fat_free_mass: raM + 0.3, fat_ratio: armFr }};
  }}
  return {{ date, timestamp: date + 'T08:00:00', grpid: Number(date.replace(/-/g, '')), segments: segs }};
}}

// 60 scans every 2 days with steady +0.4 kg arm gain and +-0.25 kg alternating BIA noise,
// plus realistic electrode glitches (1.16 kg on scan #2 and 9.18 kg on scan #25).
const full = [];
for (let i = 0; i < 60; i++) {{
  const dt = addDays('2026-01-01', i * 2);
  const noise = (i % 2 === 0 ? 1 : -1) * 0.25;
  const trueArm = 5.0 + (i / 59) * 0.4;
  let ra = trueArm + noise;
  let armFr = 16.0 + (i % 2 === 0 ? 0.4 : -0.4);
  if (i === 2) ra = 1.16;       // early electrode drop before 5 residuals
  if (i === 25) ra = 9.18;      // mid-series electrode spike
  if (i === 30) armFr = 0.9;    // fat_ratio contact glitch
  full.push(mkScan(dt, 39.0 + (i / 59) * 0.8 + noise * 2, trueArm - noise, ra, 13.0 + noise, 13.0 - noise, armFr, i === 40));
}}

// 1) Full-history smoothing + outlier rejection on right_arm
const raRes = m.buildSegmentalTrendSeries(full, full, 'muscle_mass', 'right_arm');
const rawSteps = [];
const trendSteps = [];
for (let i = 1; i < raRes.points.length; i++) {{
  const a = raRes.points[i - 1], b = raRes.points[i];
  if (!a.outlier && !b.outlier && a.raw != null && b.raw != null) rawSteps.push(Math.abs(b.raw - a.raw));
  if (a.trend != null && b.trend != null) trendSteps.push(Math.abs(b.trend - a.trend));
}}
const mean = (arr) => arr.reduce((s, v) => s + v, 0) / arr.length;

// 2) Warm-up on fullSeries before slicing to trailing 20 scans
const win20 = full.slice(-20);
const warmed = m.buildSegmentalTrendSeries(full, win20, 'muscle_mass', 'torso');
const cold = m.buildSegmentalTrendSeries(win20, win20, 'muscle_mass', 'torso');

// 3) Combined 3-region 'arms' skips partial scan (i=40 missing right_arm) without a -50% cliff
const armsRes = m.buildSegmentalTrendSeries(full, full, 'muscle_mass', 'arms');
const armsPartialPt = armsRes.points[40];

// 4) Fat % glitch rejection & deltaPct === null for fat_ratio
const frRes = m.buildSegmentalTrendSeries(full, full, 'fat_ratio', 'right_arm');

// 5) Scan #0 glitch seeding (first scan is 1.16 kg, next two are ~5.0 kg)
const glitch0Series = [
  mkScan('2026-01-01', 39.0, 5.0, 1.16, 13.0, 13.0),
  mkScan('2026-01-03', 39.0, 5.0, 4.95, 13.0, 13.0),
  mkScan('2026-01-05', 39.0, 5.0, 5.05, 13.0, 13.0),
];
const glitch0Res = m.buildSegmentalTrendSeries(glitch0Series, glitch0Series, 'muscle_mass', 'right_arm');

// 6) >30d gap increments EWMA segment ID while <=14d weekly scans stay in segment 0
const gapSeries = [
  mkScan('2026-01-01', 39.0, 5.0, 5.0, 13.0, 13.0),
  mkScan('2026-01-15', 39.2, 5.0, 5.0, 13.0, 13.0),
  mkScan('2026-03-01', 40.0, 5.2, 5.2, 13.2, 13.2),
];
const gapRes = m.buildSegmentalTrendSeries(gapSeries, gapSeries, 'muscle_mass', 'torso');

// 7) Flat noisy series stays inside noise floor (significant === false)
const flat = [];
for (let i = 0; i < 20; i++) {{
  const dt = addDays('2026-05-01', i * 2);
  const n = (i % 2 === 0 ? 0.2 : -0.2);
  flat.push(mkScan(dt, 39.0 + n, 5.0 + n, 5.0 - n, 13.0, 13.0));
}}
const flatRes = m.buildSegmentalTrendSeries(flat, flat, 'muscle_mass', 'torso');

// 8) MAD outlier filter (strictly below isHardGlitch, above 4 * robustSd)
const madSeries = [];
for (let i = 0; i < 12; i++) {{
  const dt = addDays('2026-07-01', i * 2);
  const w = (i % 2 === 0 ? 0.05 : -0.05);
  const torsoVal = i === 10 ? 42.5 : 38.0 + w * 2;   // +4.5 kg on 38 kg torso (< 9.5 hard glitch, > 3.8 MAD floor)
  const armVal = i === 10 ? 6.0 : 5.0 + w;           // +1.0 kg on 5 kg arm (< 1.25 hard glitch, > 0.60 MAD floor)
  const frVal = i === 10 ? 22.0 : 16.0 + w * 4;      // +6.0 pp (< 10 pp hard glitch, > 4.8 pp MAD floor)
  madSeries.push(mkScan(dt, torsoVal, 5.0, armVal, 13.0, 13.0, frVal));
}}
const madTorsoRes = m.buildSegmentalTrendSeries(madSeries, madSeries, 'muscle_mass', 'torso');
const madArmRes = m.buildSegmentalTrendSeries(madSeries, madSeries, 'muscle_mass', 'right_arm');
const madFrRes = m.buildSegmentalTrendSeries(madSeries, madSeries, 'fat_ratio', 'right_arm');

// 9) Bilateral fat_ratio: mass-weighted vs naive mean, fallback when masses null, reject zero-mass limb
const asymFrPt = {{
  date: '2026-08-01', timestamp: '2026-08-01T08:00:00', grpid: 1,
  segments: {{
    left_arm: {{ position: 3, muscle_mass: 6.0, fat_mass: 3.0, fat_free_mass: 7.0, fat_ratio: 30.0 }},
    right_arm: {{ position: 2, muscle_mass: 4.0, fat_mass: 0.5, fat_free_mass: 4.5, fat_ratio: 10.0 }},
  }},
}};
const fallbackFrPt = {{
  date: '2026-08-02', timestamp: '2026-08-02T08:00:00', grpid: 2,
  segments: {{
    left_arm: {{ position: 3, muscle_mass: null, fat_mass: null, fat_free_mass: null, fat_ratio: 22.0 }},
    right_arm: {{ position: 2, muscle_mass: null, fat_mass: null, fat_free_mass: null, fat_ratio: 18.0 }},
  }},
}};
const zeroLimbFrPt = {{
  date: '2026-08-03', timestamp: '2026-08-03T08:00:00', grpid: 3,
  segments: {{
    left_arm: {{ position: 3, muscle_mass: 0, fat_mass: 0, fat_free_mass: 0, fat_ratio: null }},
    right_arm: {{ position: 2, muscle_mass: 4.0, fat_mass: 1.0, fat_free_mass: 4.0, fat_ratio: 20.0 }},
  }},
}};
const asymArmsFr = m.extractSeriesMetric(asymFrPt, 'arms', 'fat_ratio');
const fallbackArmsFr = m.extractSeriesMetric(fallbackFrPt, 'arms', 'fat_ratio');
const zeroLimbArmsFr = m.extractSeriesMetric(zeroLimbFrPt, 'arms', 'fat_ratio');

// 10) Outlier inside a >30d gap does not advance lastValidDay
const midGapOutlierSeries = [
  mkScan('2026-01-01', 39.0, 5.0, 5.0, 13.0, 13.0),
  mkScan('2026-01-21', 39.0, 5.0, 9.5, 13.0, 13.0), // outlier at day 20
  mkScan('2026-02-05', 39.0, 5.0, 5.2, 13.0, 13.0), // day 35 (>30d from day 0) -> must restart seg=1
];
const midGapRes = m.buildSegmentalTrendSeries(midGapOutlierSeries, midGapOutlierSeries, 'muscle_mass', 'right_arm');

// 11) 365-day noise window cutoff & band bounds (clamped >= 0, null when <3 residuals)
const oldNoisyThenCalm = [];
for (let i = 0; i < 10; i++) {{
  oldNoisyThenCalm.push(mkScan(addDays('2024-01-01', i * 2), 38.0 + (i % 2 === 0 ? 1.2 : -1.2), 5.0, 5.0, 13.0, 13.0));
}}
for (let i = 0; i < 10; i++) {{
  oldNoisyThenCalm.push(mkScan(addDays('2026-06-01', i * 2), 39.0 + (i % 2 === 0 ? 0.05 : -0.05), 5.0, 5.0, 13.0, 13.0));
}}
const oldNoiseRes = m.buildSegmentalTrendSeries(oldNoisyThenCalm, oldNoisyThenCalm.slice(-10), 'muscle_mass', 'torso');
const shortBandRes = m.buildSegmentalTrendSeries(oldNoisyThenCalm.slice(-2), oldNoisyThenCalm.slice(-2), 'muscle_mass', 'torso');
const leanFatSeries = [
  {{ date: '2026-09-01', timestamp: '2026-09-01T08:00:00', grpid: 1, segments: {{ left_arm: {{ position: 3, muscle_mass: 5, fat_mass: 0.1, fat_free_mass: 5.2, fat_ratio: 2 }} }} }},
  {{ date: '2026-09-03', timestamp: '2026-09-03T08:00:00', grpid: 2, segments: {{ left_arm: {{ position: 3, muscle_mass: 5, fat_mass: 0.4, fat_free_mass: 5.2, fat_ratio: 7 }} }} }},
  {{ date: '2026-09-05', timestamp: '2026-09-05T08:00:00', grpid: 3, segments: {{ left_arm: {{ position: 3, muscle_mass: 5, fat_mass: 0.05, fat_free_mass: 5.2, fat_ratio: 1 }} }} }},
  {{ date: '2026-09-07', timestamp: '2026-09-07T08:00:00', grpid: 4, segments: {{ left_arm: {{ position: 3, muscle_mass: 5, fat_mass: 0.35, fat_free_mass: 5.2, fat_ratio: 6 }} }} }},
  {{ date: '2026-09-09', timestamp: '2026-09-09T08:00:00', grpid: 5, segments: {{ left_arm: {{ position: 3, muscle_mass: 5, fat_mass: 0.08, fat_free_mass: 5.2, fat_ratio: 2 }} }} }},
];
const leanBandRes = m.buildSegmentalTrendSeries(leanFatSeries, leanFatSeries, 'fat_mass', 'left_arm');

// 12) Hostile/edge & extreme finite inputs (empty, NaN, negative, 1e16, 1e308, direct segmentalEwma NaN)
const emptyRes = m.buildSegmentalTrendSeries([], [], 'muscle_mass', 'torso');
const hostileSeries = [
  mkScan('not-a-date', 39.0, 5.0, 5.0, 13.0, 13.0),
  mkScan('2026-06-02', NaN, -3.0, 1e308, 1e16, 1e16),
  mkScan('2026-06-03', 1e308, 1e308, 1e308, 1e16 + 4, 1e16 + 4),
  mkScan('2026-06-01', 39.0, 5.0, 5.0, 13.0, 13.0),
];
const hostileRes = m.buildSegmentalTrendSeries(hostileSeries, hostileSeries, 'muscle_mass', 'arms', -5);
const directNanEwma = m.segmentalEwma([
  {{ date: '2026-06-01', value: 5.0 }},
  {{ date: '2026-06-03', value: NaN }},
  {{ date: '2026-06-05', value: Infinity }},
  {{ date: '2026-06-07', value: 5.1 }},
], 'muscle_mass');

console.log(JSON.stringify({{
  raOutlier2: raRes.points[2].outlier,
  raOutlier25: raRes.points[25].outlier,
  raTrend2: raRes.points[2].trend,
  raTrend25: raRes.points[25].trend,
  raSd: raRes.sd,
  raDelta: raRes.delta,
  raDeltaPct: raRes.deltaPct,
  raSig: raRes.significant,
  rawStepMean: mean(rawSteps),
  trendStepMean: mean(trendSteps),
  warmedStart: warmed.points[0].trend,
  coldStart: cold.points[0].trend,
  warmedRaw0: warmed.points[0].raw,
  armsPartialRaw: armsPartialPt.raw,
  armsPartialTrend: armsPartialPt.trend,
  armsBaseline: armsRes.baselineTrend,
  frOutlier30: frRes.points[30].outlier,
  frDeltaPct: frRes.deltaPct,
  glitch0Outlier: glitch0Res.points[0].outlier,
  glitch0Trend: glitch0Res.points[0].trend,
  gapSegs: gapRes.points.map((p) => p.seg),
  flatSig: flatRes.significant,
  madTorsoOutlier10: madTorsoRes.points[10].outlier,
  madArmOutlier10: madArmRes.points[10].outlier,
  madFrOutlier10: madFrRes.points[10].outlier,
  asymArmsFr,
  fallbackArmsFr,
  zeroLimbArmsFr,
  midGapOutlier1: midGapRes.points[1].outlier,
  midGapSegs: midGapRes.points.map((p) => p.seg),
  oldNoiseSd: oldNoiseRes.sd,
  shortBandNull: shortBandRes.points.every((p) => p.band === null),
  leanBandNonNeg: leanBandRes.points.every((p) => p.band != null && p.band[0] >= 0 && p.band[1] > p.band[0]),
  emptyLen: emptyRes.points.length,
  hostileSafe: hostileRes.points.every((p) => p.trend === null || (Number.isFinite(p.trend) && p.trend < 2001)),
  directNanSafe: directNanEwma.outliers[1] && directNanEwma.outliers[2] && directNanEwma.trend.every((v) => Number.isFinite(v)),
}}));
"""
        proc = subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
        res = json.loads(proc.stdout)

    check("EWMA rejects early (#2: 1.16 kg) and mid (#25: 9.18 kg) electrode glitches without pulling trend or inflating SD",
          res["raOutlier2"] is True
          and res["raOutlier25"] is True
          and 4.7 < res["raTrend2"] < 5.3
          and 4.9 < res["raTrend25"] < 5.5
          and res["raSd"] is not None and res["raSd"] < 0.45,
          res)
    check("EWMA cuts step-to-step BIA jitter >3x while preserving real multi-month gain and significance",
          res["trendStepMean"] < res["rawStepMean"] / 3.0
          and res["raDelta"] is not None and 0.25 < res["raDelta"] < 0.55
          and res["raDeltaPct"] is not None and 5.0 < res["raDeltaPct"] < 11.0
          and res["raSig"] is True,
          (res["rawStepMean"], res["trendStepMean"], res["raDelta"], res["raDeltaPct"], res["raSig"]))
    check("Full-history warm-up prevents day-1 edge jump when slicing to a trailing window",
          abs(res["warmedStart"] - res["warmedRaw0"]) > 0.15
          and abs(res["warmedStart"] - res["coldStart"]) > 0.1,
          (res["warmedStart"], res["coldStart"], res["warmedRaw0"]))
    check("Combined 3-region 'arms' sums L+R cleanly and skips partial single-limb scans",
          res["armsPartialRaw"] is None
          and res["armsPartialTrend"] is None
          and res["armsBaseline"] is not None and 9.5 < res["armsBaseline"] < 10.5,
          (res["armsPartialRaw"], res["armsPartialTrend"], res["armsBaseline"]))
    check("Fat % glitch rejected, deltaPct omitted for fat_ratio, and scan #0 glitch seeded cleanly via trimmed mean",
          res["frOutlier30"] is True
          and res["frDeltaPct"] is None
          and res["glitch0Outlier"] is True
          and abs(res["glitch0Trend"] - 5.0) < 0.01,
          (res["frOutlier30"], res["frDeltaPct"], res["glitch0Outlier"], res["glitch0Trend"]))
    check("MAD outlier filter rejects moderate spikes below isHardGlitch on torso (+4.5 kg), arm (+1.0 kg), and fat_ratio (+6.0 pp)",
          res["madTorsoOutlier10"] is True
          and res["madArmOutlier10"] is True
          and res["madFrOutlier10"] is True,
          (res["madTorsoOutlier10"], res["madArmOutlier10"], res["madFrOutlier10"]))
    check("Bilateral fat_ratio uses mass-weighting (23.33% vs 20% naive), falls back to mean when masses null, and rejects zero-mass limb",
          res["asymArmsFr"] is not None and abs(res["asymArmsFr"] - (3.5 / 15.0 * 100.0)) < 0.05
          and res["fallbackArmsFr"] == 20.0
          and res["zeroLimbArmsFr"] is None,
          (res["asymArmsFr"], res["fallbackArmsFr"], res["zeroLimbArmsFr"]))
    check("Gap >30d restarts EWMA segment, outlier inside gap does not suppress restart, 365d noise cutoff & non-negative bands hold",
          res["gapSegs"] == [0, 0, 1]
          and res["midGapOutlier1"] is True
          and res["midGapSegs"] == [0, 0, 1]
          and res["oldNoiseSd"] is not None and res["oldNoiseSd"] < 0.25
          and res["shortBandNull"] is True
          and res["leanBandNonNeg"] is True
          and res["flatSig"] is False,
          (res["gapSegs"], res["midGapSegs"], res["oldNoiseSd"], res["shortBandNull"], res["leanBandNonNeg"], res["flatSig"]))
    check("Empty, hostile, extreme finite (1e16/1e308), and direct NaN/Infinity EWMA inputs fail closed cleanly",
          res["emptyLen"] == 0
          and res["hostileSafe"] is True
          and res["directNanSafe"] is True,
          (res["emptyLen"], res["hostileSafe"], res["directNanSafe"]))


def test_software_3d_renderer():
    from PIL import Image

    assets_dir = SRC / "assets" / "body3d"
    mesh_bin = assets_dir / "body-mesh.bin"
    male_png = assets_dir / "muscle-map-male.png"
    female_png = assets_dir / "muscle-map-female.png"

    with tempfile.TemporaryDirectory() as td:
        sw_bundle = Path(td) / "sw.cjs"
        body_bundle = Path(td) / "body3d.cjs"
        _bundle_ts(SRC / "lib" / "bodySoftwareRenderer.ts", sw_bundle)
        tmp_src = Path(td) / "HumanBody3D.tsx"
        raw_tsx = (SRC / "components" / "body" / "HumanBody3D.tsx").read_text(encoding="utf-8")
        raw_tsx = raw_tsx.replace("?url'", "'").replace('?url"', '"')
        raw_tsx = raw_tsx.replace("../../", str(SRC) + "/").replace("../workouts/", str(SRC / "components" / "workouts") + "/")
        tmp_src.write_text(raw_tsx, encoding="utf-8")
        _bundle_ts(tmp_src, body_bundle)

        male_raw = Path(td) / "male.rgba"
        female_raw = Path(td) / "female.rgba"
        male_raw.write_bytes(Image.open(male_png).convert("RGBA").tobytes())
        female_raw.write_bytes(Image.open(female_png).convert("RGBA").tobytes())

        script = f"""
const fs = require('fs');
const sw = require({json.dumps(str(sw_bundle))});
const bodyMod = require({json.dumps(str(body_bundle))});

const bin = fs.readFileSync({json.dumps(str(mesh_bin))});
const parsed = bodyMod.parseBodyMeshBinary(bin.buffer.slice(bin.byteOffset, bin.byteOffset + bin.byteLength));
const loadMap = (p) => {{
  const b = fs.readFileSync(p);
  return {{ width: 1024, height: 1024, data: new Uint8ClampedArray(b.buffer, b.byteOffset, b.byteLength) }};
}};
const maleMap = loadMap({json.dumps(str(male_raw))});
const femaleMap = loadMap({json.dumps(str(female_raw))});

const W = 280, H = 320;
const bufs = sw.createSoftwareBuffers(W, H, parsed.vertexCount);

function renderStats(fig, map, yawDeg, segHex, dark, extraStyle) {{
  const isF = fig === 'female';
  const mesh = {{
    vertexCount: parsed.vertexCount,
    indexCount: parsed.indexCount,
    indices: parsed.indices,
    uvs: parsed.uvs,
    positions: isF ? parsed.femalePositions : parsed.malePositions,
    normals: isF ? parsed.femaleNormals : parsed.maleNormals,
    vertexSegIds: parsed.vertexSegIds,
    vertexMuscleIds: parsed.vertexMuscleIds,
  }};
  const style = {{
    segHexColors: [dark ? '#44444a' : '#dfddd9', segHex, segHex, segHex, segHex, segHex],
    frameHex: dark ? '#38383e' : '#eae7e3',
    inkHex: dark ? '#141010' : '#4f1b1b',
    selectedSeg: 1,
    hoveredSeg: 0,
    dark,
    muscleLoadById: new Float32Array(16),
    ...(extraStyle || {{}}),
  }};
  sw.rasterizeBodyFrame(
    mesh,
    map,
    {{ yaw: (yawDeg * Math.PI) / 180, pitch: (5 * Math.PI) / 180, lookY: isF ? 0.85 : 0.90, distance: isF ? 3.25 : 3.45 }},
    style,
    bufs,
  );
  let opaque = 0;
  const hitCounts = [0, 0, 0, 0, 0, 0];
  const hitSumX = [0, 0, 0, 0, 0, 0];
  let torsoR = 0, torsoG = 0, torsoB = 0, torsoN = 0;
  for (let y = 0; y < H; y++) {{
    for (let x = 0; x < W; x++) {{
      const p = y * W + x;
      const a = bufs.rgba[p * 4 + 3];
      if (a === 255) opaque++;
      const s = bufs.hitSeg[p];
      if (a === 255 && s < 6) {{
        hitCounts[s]++;
        hitSumX[s] += x;
        if (s === 1) {{
          torsoR += bufs.rgba[p * 4];
          torsoG += bufs.rgba[p * 4 + 1];
          torsoB += bufs.rgba[p * 4 + 2];
          torsoN++;
        }}
      }}
    }}
  }}
  return {{
    opaque,
    hitCounts,
    leftArmX: hitCounts[2] ? hitSumX[2] / hitCounts[2] : -1,
    rightArmX: hitCounts[3] ? hitSumX[3] / hitCounts[3] : -1,
    torsoMeanRgb: torsoN ? [torsoR / torsoN, torsoG / torsoN, torsoB / torsoN] : [0, 0, 0],
  }};
}}

const maleFront = renderStats('male', maleMap, 0, '#dc2626', false, {{ segDefinition: new Float32Array([0.95, 0.95, 0.95, 0.95, 0.95, 0.95]) }});
const maleBack = renderStats('male', maleMap, 180, '#dc2626', false);
const femaleFatDark = renderStats('female', femaleMap, -24, '#f59e0b', true, {{ isFatMetric: true, segDefinition: new Float32Array([0.35, 0.35, 0.35, 0.35, 0.35, 0.35]) }});
const nanDefSafe = renderStats('male', maleMap, 0, '#dc2626', false, {{ segDefinition: new Float32Array([NaN, NaN, NaN, NaN, NaN, NaN]) }});

// Synthetic z-buffer occlusion test in BOTH draw orders:
// (a) near red quad first, far blue quad second; (b) far blue quad first, near red quad second.
// Both orders must keep near red quad (seg 1) on top, catching both broken z-tests and first-write-wins bugs.
const quadBase = {{
  vertexCount: 8,
  indexCount: 12,
  uvs: new Float32Array([
    0.25, 0.5, 0.25, 0.5, 0.25, 0.5, 0.25, 0.5,
    0.75, 0.5, 0.75, 0.5, 0.75, 0.5, 0.75, 0.5,
  ]),
  positions: new Float32Array([
    -0.4, 0.5, 0.5,  0.4, 0.5, 0.5,  0.4, 1.3, 0.5,  -0.4, 1.3, 0.5,
    -0.4, 0.5, -0.5, 0.4, 0.5, -0.5, 0.4, 1.3, -0.5, -0.4, 1.3, -0.5,
  ]),
  normals: new Float32Array([
    0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1,
    0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1,
  ]),
  vertexSegIds: new Uint8Array([1, 1, 1, 1, 2, 2, 2, 2]),
  vertexMuscleIds: new Uint8Array(8),
}};
// 2x1 muscle map: x=0 -> seg 1 (R=51), full muscleFill (G=255); x=1 -> seg 2 (R=102), full muscleFill (G=255)
const tinyMap = {{ width: 2, height: 1, data: new Uint8ClampedArray([51, 255, 0, 255, 102, 255, 0, 255]) }};
const quadStyle = {{
  segHexColors: ['#888888', '#dc2626', '#2563eb', '#2563eb', '#2563eb', '#2563eb'],
  frameHex: '#eae7e3',
  inkHex: '#000000',
  selectedSeg: 1,
  hoveredSeg: 0,
  dark: false,
  muscleLoadById: new Float32Array(16),
}};
const zBufs = sw.createSoftwareBuffers(64, 64, 4); // intentionally undersized vCap=4 to verify auto-grow
const centerP = 32 * 64 + 32;
sw.rasterizeBodyFrame(
  {{ ...quadBase, indices: new Uint16Array([0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7]) }},
  tinyMap,
  {{ yaw: 0, pitch: 0, lookY: 0.9, distance: 3.0 }},
  quadStyle,
  zBufs,
);
const zNearFirst = {{
  centerSeg: zBufs.hitSeg[centerP],
  centerR: zBufs.rgba[centerP * 4],
  centerB: zBufs.rgba[centerP * 4 + 2],
}};
sw.rasterizeBodyFrame(
  {{ ...quadBase, indices: new Uint16Array([4, 5, 6, 4, 6, 7, 0, 1, 2, 0, 2, 3]) }},
  tinyMap,
  {{ yaw: 0, pitch: 0, lookY: 0.9, distance: 3.0 }},
  quadStyle,
  zBufs,
);
const zFarFirst = {{
  centerSeg: zBufs.hitSeg[centerP],
  centerR: zBufs.rgba[centerP * 4],
  centerB: zBufs.rgba[centerP * 4 + 2],
}};

// Backface culling test: CW-wound quad facing away must produce 0 opaque pixels
sw.rasterizeBodyFrame(
  {{ ...quadBase, indexCount: 6, indices: new Uint16Array([0, 2, 1, 0, 3, 2]) }},
  tinyMap,
  {{ yaw: 0, pitch: 0, lookY: 0.9, distance: 3.0 }},
  quadStyle,
  zBufs,
);
let backOpaque = 0;
for (let i = 3; i < zBufs.rgba.length; i += 4) if (zBufs.rgba[i] > 0) backOpaque++;

// Hostile NaN / empty / non-string inputs must fail closed cleanly without writing garbage or throwing
let hostileSafe = true;
try {{
  const nanBufs = sw.createSoftwareBuffers(NaN, NaN, NaN);
  const badHex = sw.parseHexToLinearRgb(null);
  if (!Number.isFinite(nanBufs.width) || !Number.isFinite(badHex[0])) hostileSafe = false;
  sw.rasterizeBodyFrame(
    {{ ...quadBase, indices: new Uint16Array([0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7]) }},
    {{ width: NaN, height: NaN, data: new Uint8ClampedArray(0) }},
    {{ yaw: 0, pitch: 0, lookY: 0.9, distance: 3.0 }},
    quadStyle,
    zBufs,
  );
  if (zBufs.rgba[centerP * 4 + 3] !== 0) hostileSafe = false;
}} catch (_e) {{
  hostileSafe = false;
}}

console.log(JSON.stringify({{ maleFront, maleBack, femaleFatDark, nanDefSafe, zNearFirst, zFarFirst, backOpaque, hostileSafe }}));
"""
        proc = subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
        res = json.loads(proc.stdout)

    mf = res["maleFront"]
    mb = res["maleBack"]
    ff = res["femaleFatDark"]
    nd = res["nanDefSafe"]
    zn = res["zNearFirst"]
    zf = res["zFarFirst"]
    check("Software 3D renderer rasterizes male front with all 5 segments hit-testable",
          mf["opaque"] > 10000 and all(mf["hitCounts"][s] > 400 for s in range(1, 6)),
          (mf["opaque"], mf["hitCounts"]))
    check("Software 3D renderer preserves front/back L/R chirality when orbiting 180 deg",
          mf["leftArmX"] > mf["rightArmX"] + 40 and mb["rightArmX"] > mb["leftArmX"] + 40,
          (mf["leftArmX"], mf["rightArmX"], mb["leftArmX"], mb["rightArmX"]))
    check("Software 3D renderer matches red muscle & yellow fat palettes in light/dark themes and guards NaN segDefinition",
          mf["torsoMeanRgb"][0] > mf["torsoMeanRgb"][1] + 35
          and ff["opaque"] > 10000
          and ff["torsoMeanRgb"][0] > ff["torsoMeanRgb"][2] + 35
          and ff["torsoMeanRgb"][1] > ff["torsoMeanRgb"][2] + 20
          and nd["torsoMeanRgb"][0] > 80,
          (mf["torsoMeanRgb"], ff["opaque"], ff["torsoMeanRgb"], nd["torsoMeanRgb"]))
    check("Software 3D z-buffer preserves closer geometry in BOTH draw orders, culls backfaces, and rejects NaN/hostile inputs",
          zn["centerSeg"] == 1 and zn["centerR"] > zn["centerB"] + 60
          and zf["centerSeg"] == 1 and zf["centerR"] > zf["centerB"] + 60
          and res["backOpaque"] == 0
          and res["hostileSafe"] is True,
          (zn, zf, res["backOpaque"], res["hostileSafe"]))


def test_body_fat_morphing():
    assets_dir = SRC / "assets" / "body3d"
    mesh_bin = assets_dir / "body-mesh.bin"
    with tempfile.TemporaryDirectory() as td:
        morph_bundle = Path(td) / "morph.cjs"
        body_bundle = Path(td) / "body3d.cjs"
        _bundle_ts(SRC / "lib" / "bodyMorph.ts", morph_bundle)
        tmp_src = Path(td) / "HumanBody3D.tsx"
        raw_tsx = (SRC / "components" / "body" / "HumanBody3D.tsx").read_text(encoding="utf-8")
        raw_tsx = raw_tsx.replace("?url'", "'").replace('?url"', '"')
        raw_tsx = raw_tsx.replace("../../", str(SRC) + "/").replace("../workouts/", str(SRC / "components" / "workouts") + "/")
        tmp_src.write_text(raw_tsx, encoding="utf-8")
        _bundle_ts(tmp_src, body_bundle)

        script = f"""
const fs = require('fs');
const morph = require({json.dumps(str(morph_bundle))});
const bodyMod = require({json.dumps(str(body_bundle))});

const bin = fs.readFileSync({json.dumps(str(mesh_bin))});
const parsed = bodyMod.parseBodyMeshBinary(bin.buffer.slice(bin.byteOffset, bin.byteOffset + bin.byteLength));

const leanMale = morph.computeSegmentBodyParams('male', {{ torso: 10, left_arm: 9, right_arm: 9, left_leg: 10, right_leg: 10 }}, 10);
const heavyMale = morph.computeSegmentBodyParams('male', {{ torso: 30, left_arm: 28, right_arm: 28, left_leg: 29, right_leg: 29 }}, 29);
const leanFemale = morph.computeSegmentBodyParams('female', {{ torso: 18, left_arm: 18, right_arm: 18, left_leg: 19, right_leg: 19 }}, 18.5);
const heavyFemale = morph.computeSegmentBodyParams('female', {{ torso: 38, left_arm: 36, right_arm: 36, left_leg: 37, right_leg: 37 }}, 37);

function torsoMetrics(basePos, fatD, musD, params) {{
  const outPos = new Float32Array(basePos.length);
  const outNrm = new Float32Array(basePos.length);
  morph.applyBodyMorph(
    parsed.vertexCount,
    parsed.indices,
    basePos,
    fatD,
    musD,
    parsed.smoothSegWeights,
    params,
    outPos,
    outNrm,
  );
  let minY = Infinity, waistMinX = Infinity, waistMaxX = -Infinity, waistMinZ = Infinity, waistMaxZ = -Infinity;
  let badNrm = 0;
  for (let i = 0; i < parsed.vertexCount; i++) {{
    const x = outPos[i * 3], y = outPos[i * 3 + 1], z = outPos[i * 3 + 2];
    if (y < minY) minY = y;
    if (parsed.vertexSegIds[i] === 1 && y > 1.0 && y < 1.25) {{
      if (x < waistMinX) waistMinX = x;
      if (x > waistMaxX) waistMaxX = x;
      if (z < waistMinZ) waistMinZ = z;
      if (z > waistMaxZ) waistMaxZ = z;
    }}
    const nl = Math.hypot(outNrm[i * 3], outNrm[i * 3 + 1], outNrm[i * 3 + 2]);
    if (!Number.isFinite(nl) || Math.abs(nl - 1) > 0.05) badNrm++;
  }}
  return {{
    minY: Number(minY.toFixed(4)),
    waistSpanX: Number((waistMaxX - waistMinX).toFixed(4)),
    waistSpanZ: Number((waistMaxZ - waistMinZ).toFixed(4)),
    badNrm,
  }};
}}

const mLeanGeo = torsoMetrics(parsed.malePositions, parsed.maleFatDelta, parsed.maleMuscleDelta, leanMale);
const mHeavyGeo = torsoMetrics(parsed.malePositions, parsed.maleFatDelta, parsed.maleMuscleDelta, heavyMale);
const fLeanGeo = torsoMetrics(parsed.femalePositions, parsed.femaleFatDelta, parsed.femaleMuscleDelta, leanFemale);
const fHeavyGeo = torsoMetrics(parsed.femalePositions, parsed.femaleFatDelta, parsed.femaleMuscleDelta, heavyFemale);

// Sex-specific anchor parity at identical 20% BF: female must be leaner & higher definition than male
const maleAt20 = morph.bodyFatToMorphTriplet(20, 'male');
const femaleAt20 = morph.bodyFatToMorphTriplet(20, 'female');
const nullDefault = morph.bodyFatToMorphTriplet(null, 'male');
const nanDefault = morph.bodyFatToMorphTriplet(NaN, 'female');
const extremeLow = morph.bodyFatToMorphTriplet(0, 'male');
const extremeHigh = morph.bodyFatToMorphTriplet(80, 'female');

// Asymmetric per-segment morphing (high torso fat, lean limbs)
const asymParams = morph.computeSegmentBodyParams('male', {{ torso: 30, left_arm: 10, right_arm: 10, left_leg: 10, right_leg: 10 }}, 20);
// Hostile computeSegmentBodyParams & buildSmoothVertexSegWeights bounds safety
const infParams = morph.computeSegmentBodyParams('male', {{ torso: 1e308, left_arm: 1e308 }}, null);
const negSmooth = morph.buildSmoothVertexSegWeights(-5, new Uint16Array(0), new Uint8Array(0), Infinity);

// Truncated v2 buffer must fail closed cleanly
let truncRejected = false;
try {{
  bodyMod.parseBodyMeshBinary(bin.buffer.slice(bin.byteOffset, bin.byteOffset + bin.byteLength - 64));
}} catch (_e) {{
  truncRejected = true;
}}

console.log(JSON.stringify({{
  version: parsed.version,
  hasMorphDeltas: Boolean(parsed.maleFatDelta && parsed.maleMuscleDelta && parsed.femaleFatDelta && parsed.femaleMuscleDelta),
  leanDefM: leanMale.definition[1],
  heavyDefM: heavyMale.definition[1],
  leanDefF: leanFemale.definition[1],
  heavyDefF: heavyFemale.definition[1],
  mLeanGeo, mHeavyGeo, fLeanGeo, fHeavyGeo, truncRejected,
  maleAt20, femaleAt20, nullDefault, nanDefault, extremeLow, extremeHigh,
  asymTorsoFat: asymParams.fatMorph[1],
  asymArmFat: asymParams.fatMorph[2],
  infRepNull: infParams.wholeBodyFatPct === null,
  negSmoothEmpty: negSmooth.length === 0,
}}));
"""
        proc = subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
        res = json.loads(proc.stdout)

    check("body-mesh.bin v2 carries all 4 CC0 fat/muscle morph targets and rejects truncated v2 payloads",
          res["version"] == 2 and res["hasMorphDeltas"] is True and res["truncRejected"] is True,
          (res["version"], res["hasMorphDeltas"], res["truncRejected"]))
    check("Higher body fat % lowers anatomical definition and widens morphed 3D waist silhouette for both sexes",
          res["leanDefM"] > res["heavyDefM"] + 0.45
          and res["leanDefF"] > res["heavyDefF"] + 0.45
          and res["mHeavyGeo"]["waistSpanX"] > res["mLeanGeo"]["waistSpanX"] + 0.03
          and res["mHeavyGeo"]["waistSpanZ"] > res["mLeanGeo"]["waistSpanZ"] + 0.02
          and res["fHeavyGeo"]["waistSpanX"] > res["fLeanGeo"]["waistSpanX"] + 0.03
          and res["fHeavyGeo"]["waistSpanZ"] > res["fLeanGeo"]["waistSpanZ"] + 0.02,
          res)
    check("Sex-specific anchors, asymmetric segments, and hostile/NaN morph inputs behave cleanly",
          res["femaleAt20"][2] > res["maleAt20"][2] + 0.20
          and res["femaleAt20"][0] < res["maleAt20"][0]
          and res["nullDefault"][2] == 0.78 and res["nanDefault"][2] == 0.78
          and res["extremeLow"][2] == 1.0 and abs(res["extremeHigh"][2] - 0.16) < 0.01
          and res["asymTorsoFat"] > 0.6 and res["asymArmFat"] < -0.1
          and res["infRepNull"] is True and res["negSmoothEmpty"] is True,
          res)
    check("Morphed meshes keep feet planted near y=0 with valid unit vertex normals",
          abs(res["mLeanGeo"]["minY"]) < 0.01 and abs(res["mHeavyGeo"]["minY"]) < 0.01
          and res["mLeanGeo"]["badNrm"] == 0 and res["mHeavyGeo"]["badNrm"] == 0
          and res["fLeanGeo"]["badNrm"] == 0 and res["fHeavyGeo"]["badNrm"] == 0,
          (res["mLeanGeo"], res["mHeavyGeo"], res["fLeanGeo"], res["fHeavyGeo"]))


def test_ui_wiring_and_constraints():
    comp = (SRC / "components" / "body" / "SegmentalBodyComp.tsx").read_text(encoding="utf-8")
    body3d = (SRC / "components" / "body" / "HumanBody3D.tsx").read_text(encoding="utf-8")
    page = (SRC / "pages" / "Withings.tsx").read_text(encoding="utf-8")
    charts = (SRC / "components" / "body" / "BodyCompCharts.tsx").read_text(encoding="utf-8")
    muscles = (SRC / "components" / "workouts" / "MuscleHeatmap.tsx").read_text(encoding="utf-8")

    check("SegmentalBodyComp lazy-loads real Three.js matte anatomical HumanBody3D (zero clearcoat/plastic)",
          "lazy(() => import('./HumanBody3D'))" in comp
          and "THREE.WebGLRenderer" in body3d
          and "THREE.ShaderMaterial" in body3d
          and "clearcoat" not in body3d
          and "MeshPhysicalMaterial" not in body3d
          and "Raycaster" in body3d)
    check("SegmentalBodyComp has attached readout modes (Last scan, 7d avg, 14d avg, Change) and Range pills",
          "Last scan" in comp
          and "7d avg" in comp
          and "14d avg" in comp
          and "Change" in comp
          and "RANGE_OPTIONS" in comp)
    check("SegmentalBodyComp renders synced training load band and selected region muscle breakdown",
          'data-testid="training-load-band"' in comp
          and 'data-testid="region-training-panel"' in comp
          and "computeRollingTraining7d" in comp)
    check("BodyCompCharts attaches its own date-range picker and Withings PageHeader has no global RangePicker",
          "onRangeChange" in charts
          and "Trends &amp; Drivers" in charts
          and "function RangePicker" not in page)
    check("Auto-avatar on BOTH Body Comp and Workouts -> Muscles (zero manual Male/Female toggle)",
          "anatomyOverride" not in comp
          and "anatomyOverride" not in muscles
          and "data?.anatomy ?? 'male'" in comp
          and "data?.anatomy ?? 'male'" in muscles)
    check("HumanBody3D falls back seamlessly to Canvas 2D software 3D renderer when WebGL is unavailable or lost",
          "rasterizeBodyFrame" in body3d
          and "drawTurntableFloor2D" in body3d
          and "setForceSoftware(true)" in body3d
          and "data-render-mode={renderMode}" in body3d)
    check("SegmentalBodyComp passes actual Withings body fat % into HumanBody3D for live écorché morphing",
          "segmentFatPct={segmentFatPct}" in comp
          and "wholeBodyFatPct={wholeBodyFatPct}" in comp
          and "uNormalMap" in body3d
          and "uSegDefinition" in body3d
          and "perturbNormal(-vViewPos," in body3d)
    check("SegmentalTrendGraph uses warmed-up EWMA, 3-region All with % change, and single-segment ±1σ band",
          "buildSegmentalTrendSeries" in comp
          and "fullSeries={fullSeries}" in comp
          and "['torso', 'arms', 'legs']" in comp
          and "'Change %'" in comp
          and 'data-testid="segmental-noise-band"' in comp
          and 'data-testid="segmental-raw-readout"' in comp)
    check("Plain-English Body Comp labels: no bare 's' set badges or clinical bioimpedance acronyms (ICW/ECW, FFM, BMR, BIA, pp, EWMA)",
          "formatSetsBadge(" in comp
          and "computeBodyWaterSplit(" in comp
          and "'Body water'" in comp
          and "'Resting burn'" in comp
          and "'Deep organ fat index'" in comp
          and "Fat-free {formatSegValue(" in comp
          and "width, padL, trainDomMax" in comp
          and "trainBot, width, padL" in comp
          and "'ICW / ECW'" not in comp
          and "label: 'BMR'" not in comp
          and "FFM {" not in comp
          and "' pp'" not in comp
          and "'pp'" not in comp
          and "effective_sets.toFixed(1)}s" not in comp
          and "' BIA)'" not in charts
          and "`BIA ·" not in charts
          and "'BIA fat-free'" not in charts
          and "EWMA trend" not in charts
          and "From scale ·" in charts
          and "from scale" in charts
          and "14d trend" in charts)
    check("Zero gray-* Tailwind classes and no raw 'Pos' or 'Balanced' copy in segmental files",
          re.search(r"\bgray-\d{2,3}\b", comp) is None
          and re.search(r"\bgray-\d{2,3}\b", body3d) is None
          and "Pos ${" not in comp
          and "'Balanced'" not in comp)


if __name__ == "__main__":
    test_human_body_3d_geometry()
    test_body_fat_morphing()
    test_software_3d_renderer()
    test_segmental_comp_helpers()
    test_segmental_ewma_trends()
    test_ui_wiring_and_constraints()
    if failures:
        print(f"\n{len(failures)} failed: {failures}")
        sys.exit(1)
    print("\nall passed")
