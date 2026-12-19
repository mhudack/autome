"""HUD-249: the body-composition trend math in lib/bodyTrend.ts, run in node
through the esbuild that vite ships. Pins the EWMA formula, its restart after
gaps over 10 days with the line interpolated across them (HUD-271), the noise
band, and that a delta inside the band isn't
significant."""
import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent



def run_js(body: str):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    with tempfile.TemporaryDirectory() as d:
        mod = Path(d) / "bt.mjs"
        subprocess.run([str(esbuild), str(FRONTEND / "src/lib/bodyTrend.ts"), "--bundle", "--format=esm", "--platform=node",
                        "--log-level=error", f"--outfile={mod}"], check=True)
        runner = Path(d) / "run.mjs"
        runner.write_text(f"import * as m from {json.dumps(str(mod))};\n{body}")
        out = subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def test_ewma_alpha_and_gap_restart():
    r = run_js("""
const pts=[{date:'2026-01-01',value:80},{date:'2026-01-08',value:82},{date:'2026-01-30',value:70}];
console.log(JSON.stringify(m.ewma(pts,7)));""")
    assert r["trend"][0] == 80
    assert abs(r["trend"][1] - 81) < 1e-9, r  # 7 days at half-life 7: alpha .5
    assert r["trend"][2] == 70 and r["segment"] == [0, 0, 1], r  # 22-day gap restarts


def test_half_life_is_a_two_week_average():
    # HUD-273: about a 14-day moving average. Same mean lag as a 14-day SMA
    # (alpha = 2/15) at a half-life of 4.85 days, rounded to 5.
    r = run_js("console.log(JSON.stringify(m.HALF_LIFE_DAYS));")
    assert r == 5, r
    assert round(math.log(0.5) / math.log(1 - 2 / 15)) == r


def test_every_panel_uses_the_five_day_half_life():
    # bodyPanels must smooth every panel at HALF_LIFE_DAYS, not per metric.
    r = run_js("""
const w=[{date:'2026-01-01',value:100},{date:'2026-01-06',value:90}];
const f=[{date:'2026-01-01',value:20},{date:'2026-01-06',value:30}];
const p=m.bodyPanels(w,f,'2026-01-06',30);
const last=k=>p[k].all.find(x=>x.date==='2026-01-06').trend;
console.log(JSON.stringify({weight:last('weight'),pct:last('pct'),fat:last('fat'),lean:last('lean')}));""")
    # 5 days at half-life 5: alpha .5, so halfway between the two readings.
    assert abs(r["weight"] - 95) < 1e-9, r
    assert abs(r["pct"] - 25) < 1e-9, r
    assert abs(r["fat"] - (20 + 27) / 2) < 1e-9, r
    assert abs(r["lean"] - (80 + 63) / 2) < 1e-9, r


def test_panels_order_and_units():
    r = run_js("console.log(JSON.stringify(m.PANELS));")
    assert [p["key"] for p in r] == ["weight", "pct", "fat", "lean"], r
    # Mass panels follow the body-weight unit (HUD-425).
    assert [p["unit"] for p in r] == ["mass", "%", "mass", "mass"], r
    assert [p["deltaUnit"] for p in r] == ["mass", "pts", "mass", "mass"], r
    assert [p["goodWhenUp"] for p in r] == [None, False, False, True], r


def test_delta_sub_and_with_unit():
    r = run_js("""
console.log(JSON.stringify({
 up:m.deltaSub({delta:0.34,significant:false},false,'pts'),
 down:m.deltaSub({delta:-1.26,significant:true},false,'mass'),
 down_lb:m.deltaSub({delta:-2.78,significant:true},false,'mass','lb'),
 down_st:m.deltaSub({delta:-17,significant:true},false,'mass','st'),
 zero_kg:m.deltaSub({delta:-0.04,significant:true},false,'mass'),
 rise:m.deltaSub({delta:0.8,significant:true},false,'pts'),
 zero:m.deltaSub({delta:-0.04,significant:true},false,'pts'),
 none:m.deltaSub({delta:null,significant:false},false,'mass'),
 pct:m.withUnit(18.34,'%'), kg:m.withUnit(75.5,'mass'),
 lb:m.withUnit(213.2,'mass','lb'), st:m.withUnit(213,'mass','st'),
 parts:m.massParts(213,'st')}));""")
    assert r["up"]["sub"] == "+0.3 pts 4w" and "neutral" in r["up"]["subClass"], r
    assert r["down"]["sub"] == "−1.3 kg 4w" and "green" in r["down"]["subClass"], r
    assert r["down_lb"]["sub"] == "−2.8 lb 4w", r
    assert r["down_st"]["sub"] == "−1 st 3 lb 4w", r
    assert r["zero_kg"]["sub"] == "0.0 kg 4w" and "neutral" in r["zero_kg"]["subClass"], r
    assert "red" in r["rise"]["subClass"], r
    assert r["zero"]["sub"] == "0.0 pts 4w" and "neutral" in r["zero"]["subClass"], r
    assert r["none"] == {}, r
    assert r["pct"] == "18.3%" and r["kg"] == "75.5 kg", r
    assert r["lb"] == "213.2 lb" and r["st"] == "15 st 3 lb", r
    assert r["parts"] == {"value": "15 st 3", "unit": "lb"}, r


def test_panels_plot_in_the_body_weight_unit():
    r = run_js("""
const w=[{date:'2026-01-01',value:90},{date:'2026-01-02',value:91}];
const f=[{date:'2026-01-01',value:20},{date:'2026-01-02',value:20}];
const kg=m.bodyPanels(w,f,'2026-01-02',30), lb=m.bodyPanels(w,f,'2026-01-02',30,'lb');
console.log(JSON.stringify({kg:kg.weight.all.map(x=>x.raw), lb:lb.weight.all.map(x=>x.raw),
  fatkg:kg.fat.all.map(x=>x.raw), fatlb:lb.fat.all.map(x=>x.raw), pct:lb.pct.all.map(x=>x.raw)}));""")
    assert r["kg"] == [90, 91], r
    assert [round(v, 2) for v in r["lb"]] == [198.42, 200.62], r
    assert [round(v / 0.45359237, 6) for v in r["fatkg"]] == [round(v, 6) for v in r["fatlb"]], r
    assert r["pct"] == [20, 20], r


def test_composition_panels_hidden_without_fat_data():
    r = run_js("""
const p=m.bodyPanels([{date:'2026-01-01',value:90},{date:'2026-01-02',value:91}],[],'2026-01-02',30);
console.log(JSON.stringify(m.visiblePanels(p).map(x=>x.key)));""")
    assert r == ["weight"], r


def test_flat_noisy_series_is_not_significant():
    # The trainer's check (HUD-273): with the 5-day half-life, ±sigma reading
    # noise on a flat series doesn't color a 4-week change.
    r = run_js("""
let x=12345;const rnd=()=>{x=(x*1103515245+12345)%2147483648;return x/2147483648;};
const pts=[];
for(let i=0;i<120;i++){const d=new Date(Date.UTC(2026,0,1+i)).toISOString().slice(0,10);
  const g=Math.sqrt(-2*Math.log(rnd()+1e-12))*Math.cos(2*Math.PI*rnd());
  pts.push({date:d,value:20+0.8*g});}
const {rows,sd}=m.buildRows(pts,m.HALF_LIFE_DAYS,'2026-04-30');
const flags=[];
for(let end=60;end<rows.length;end++)flags.push(m.trendDelta(rows.slice(0,end+1),sd).significant);
console.log(JSON.stringify({sd,share:flags.filter(Boolean).length/flags.length}));""")
    assert 0.5 < r["sd"] < 1.3, r
    assert r["share"] < 0.1, r


def test_every_panel_has_a_date_axis():
    # No DOM test setup here, so this reads the source: HUD-249 hid the x-axis
    # on all but the last panel.
    # HUD-557: one chart, weight and body fat lanes on one date axis.
    src = (FRONTEND / "src/components/body/BodyCompCharts.tsx").read_text()
    assert "<XAxis dates={dates}" in src, "the chart lost its date axis"


def test_rows_continuous_across_gaps():
    r = run_js("""
const pts=[{date:'2026-01-01',value:80},{date:'2026-01-11',value:80},{date:'2026-01-22',value:80}];
const {rows}=m.buildRows(pts,7,'2026-01-22');
console.log(JSON.stringify(rows.map(x=>x.trend!==null)));""")
    # HUD-271: continuous across both the 10-day and the 11-day gap.
    assert all(r), r


def test_rows_interpolate_across_restart():
    # HUD-271: a 21-day gap restarts the EWMA at 90; the line ramps to it
    # linearly, gap rows keep the earlier segment and are flagged, and the
    # band follows the line through the gap.
    r = run_js("""
const pts=[];
for(let i=0;i<10;i++){const d=new Date(Date.UTC(2025,11,22+i)).toISOString().slice(0,10);
  pts.push({date:d,value:80+(i%2?0.5:-0.5)});}
pts.push({date:'2026-01-01',value:80});
pts.push({date:'2026-01-22',value:90});
const {rows,sd}=m.buildRows(pts,7,'2026-01-22');
const at=d=>rows.find(x=>x.date===d);
console.log(JSON.stringify({sd,a:at('2026-01-01'),g:at('2026-01-12'),b:at('2026-01-22'),
  segs:rows.filter(x=>x.date>='2026-01-01').map(x=>x.seg)}));""")
    a, g, b = r["a"]["trend"], r["g"]["trend"], r["b"]["trend"]
    assert b == 90, r
    assert abs(g - (a + (90 - a) * 11 / 21)) < 1e-9, r
    assert r["segs"] == [0] * 21 + [1], r
    assert r["g"]["gap"] and not r["a"]["gap"] and not r["b"]["gap"], r
    assert r["sd"] is not None, r
    assert abs(r["g"]["band"][1] - r["g"]["band"][0] - 2 * r["sd"]) < 1e-9, r


def test_noise_band_and_significance():
    r = run_js("""
const pts=[];
for(let i=0;i<60;i++){const d=new Date(Date.UTC(2026,0,1+i)).toISOString().slice(0,10);
  pts.push({date:d,value:80+(i%2?0.5:-0.5)});}
const {rows,sd}=m.buildRows(pts,7,'2026-03-01');
const last=rows[rows.length-1];
const small=m.trendDelta(rows,sd);
const big=m.trendDelta(rows,0.0001);
console.log(JSON.stringify({sd,band:last.band,trend:last.trend,small,big}));""")
    assert 0.3 < r["sd"] < 0.7, r
    assert abs(r["band"][1] - r["band"][0] - 2 * r["sd"]) < 1e-9, r
    assert r["small"]["delta"] is not None and not r["small"]["significant"], r
    assert r["big"]["significant"], r


def test_composition_masses():
    r = run_js("""
console.log(JSON.stringify(m.composition(
 [{date:'2026-01-01',value:100},{date:'2026-01-02',value:90}],
 [{date:'2026-01-01',value:20}])));""")
    assert r == {"fat": [{"date": "2026-01-01", "value": 20}],
                 "lean": [{"date": "2026-01-01", "value": 80}]}, r


def test_stale_and_cross_gap_delta():
    r = run_js("""
const pts=[];
for(let i=0;i<10;i++){const d=new Date(Date.UTC(2026,0,1+i)).toISOString().slice(0,10);pts.push({date:d,value:80});}
const {rows,sd}=m.buildRows(pts,7,'2026-02-15');
const stale=m.trendDelta(rows,sd);
const a=m.buildRows([{date:'2026-01-01',value:80},{date:'2026-02-01',value:90},{date:'2026-02-10',value:90}],7,'2026-02-10');
const cross=m.trendDelta(a.rows,1,28);
console.log(JSON.stringify({stale,cross,dom:m.fixedDomain(rows,4)}));""")
    assert r["stale"]["asOf"] == "2026-01-10", r
    assert r["cross"]["delta"] is None, r  # 28 days back is before the restart
    assert r["dom"][1] - r["dom"][0] >= 4, r


def test_residual_sd_is_one_step_ahead_and_skips_restarts():
    r = run_js("""
const pts=[{date:'2026-01-01',value:80},{date:'2026-01-02',value:81},{date:'2026-01-03',value:80},
 {date:'2026-01-04',value:81},{date:'2026-03-01',value:50}];
const e=m.ewma(pts,7);
console.log(JSON.stringify({sd:m.residualSd(pts,e.trend,e.segment),few:m.residualSd(pts.slice(0,3),m.ewma(pts.slice(0,3),7).trend,[0,0,0])}));""")
    assert r["few"] is None, r  # two residuals
    assert 0.4 < r["sd"] < 1.5, r  # the 50 after the gap is a restart, not a residual


def test_recent_weight_and_composition_can_end_on_different_dates():
    r = run_js("""
const rows=Array.from({length:40},(_,i)=>({date:'d'+i,trend:80+i/10,seg:0}));
const fat=rows.map((r,i)=>i>32?{...r,trend:null}:r);
console.log(JSON.stringify([m.trendDelta(rows,1),m.trendDelta(fat,1)]));""")
    assert all(x["asOf"] is None and x["delta"] is not None for x in r), r
    assert [x["endDate"] for x in r] == ["d39", "d32"], r


def test_delta_flips_at_the_band():
    r = run_js("""
const rows=[];for(let i=0;i<40;i++)rows.push({date:'d'+i,raw:null,trend:i<=12?80:81,band:null,seg:0});
console.log(JSON.stringify([m.trendDelta(rows,1.5),m.trendDelta(rows,0.5),m.trendDelta(rows.slice(0,20),0.5)]));""")
    assert r[0]["delta"] == 1 and not r[0]["significant"], r
    assert r[1]["significant"], r
    assert r[2]["delta"] is None, r  # shorter than 4 weeks


def test_tooltip_lines_reading_gap_and_year():
    # HUD-474: a day with a reading, a day inside a gap (no reading, interpolated
    # trend), the year on long ranges, and the headline's rounding.
    r = run_js("""
const row={date:'2026-08-29',raw:95.51,trend:95.04,band:[94.1,96.3],seg:0,gap:false};
const gap={...row,raw:null,gap:true};
console.log(JSON.stringify({
  a:m.tooltipLines(row,'mass','kg',false), b:m.tooltipLines(gap,'mass','kg',true),
  c:m.tooltipLines({...row,raw:18.26,trend:18.84,band:[17.2,19.4]},'%','kg',false),
  d:m.tooltipLines({...gap,band:null},'mass','kg',false)}));""")
    assert r["a"] == {"date": "Sat, Aug 29", "trend": "95.0 kg", "reading": "95.5 kg", "range": "94.1 – 96.3 kg"}, r
    assert r["b"] == {"date": "Sat, Aug 29 '26", "trend": "95.0 kg", "reading": None, "range": "94.1 – 96.3 kg"}, r
    assert r["c"]["trend"] == "18.8%" and r["c"]["reading"] == "18.3%" and r["c"]["range"] == "17.2 – 19.4%", r
    assert r["d"]["range"] is None, r


def test_tooltip_trend_matches_headline_at_last_point():
    r = run_js("""
const w=[{date:'2026-01-01',value:100},{date:'2026-01-06',value:90}];
const p=m.bodyPanels(w,[],'2026-01-09',30,'lb').weight;
console.log(JSON.stringify({t:m.tooltipLines(p.all.find(x=>x.date==='2026-01-06'),'mass','lb').trend,h:m.withUnit(m.trendDelta(p.all,p.sd).value,'mass','lb')}));""")
    assert r["t"] == r["h"], r


def test_tooltip_units_lookup_and_after_last_reading():
    r = run_js("""
const row={date:'2026-08-29',raw:95.24,trend:95.5,band:[94.1,96.9],seg:0,gap:false};
const after={date:'2026-09-02',raw:null,trend:null,band:null,seg:null,gap:false};
const rows=[row,after];
console.log(JSON.stringify({
  st:m.tooltipLines(row,'mass','st',false), lb:m.tooltipLines(row,'mass','lb',false),
  after:m.tooltipLines(after,'mass','kg',false),
  hit:m.tooltipForLabel(rows,'2026-08-29','mass','kg',365), miss:m.tooltipForLabel(rows,'2026-01-01','mass','kg',90),
  bad:m.tooltipForLabel(rows,undefined,'mass','kg',90), short:m.tooltipForLabel(rows,'2026-08-29','mass','kg',90).date,
  clipped:m.tooltipForLabel([{...row,raw:140}],'2026-08-29','mass','kg',90).reading}));""")
    assert r["st"]["range"].count("st") == 2 and r["st"]["range"].count("lb") == 2, r  # not "15 st 2.5 – ..."
    assert r["lb"]["range"].endswith(" lb") and r["lb"]["range"].count("lb") == 1, r
    assert r["after"] == {"date": "Wed, Sep 2", "trend": None, "reading": None, "range": None}, r
    assert r["hit"]["date"] == "Sat, Aug 29 '26" and r["short"] == "Sat, Aug 29", r  # year past 90d only
    assert r["miss"] is None and r["bad"] is None, r
    assert r["clipped"] is not None, r  # an off-axis reading still shows


def test_headline_trends_match_body_panels_exactly():
    # Dashboard tiles and Body comp (/scales) must never disagree on weight or
    # body fat % (same 5-day half-life EWMA).
    r = run_js("""
const w = [
  {date:'2026-01-01',value:84.2},{date:'2026-01-05',value:83.9},{date:'2026-01-12',value:83.4},
  {date:'2026-01-20',value:83.1},{date:'2026-01-29',value:82.7},{date:'2026-02-05',value:82.5},
  {date:'2026-02-10',value:82.2},{date:'2026-02-12',value:82.0},
];
const f = [
  {date:'2026-01-01',value:16.4},{date:'2026-01-05',value:16.0},{date:'2026-01-12',value:15.6},
  {date:'2026-01-20',value:15.3},{date:'2026-01-29',value:15.2},{date:'2026-02-05',value:15.0},
  {date:'2026-02-10',value:14.7},{date:'2026-02-12',value:14.6},
];
const h = m.headlineTrends(w, f, '2026-02-12');
const pKg = m.bodyPanels(w, f, '2026-02-12', 90, 'kg');
const pLb = m.bodyPanels(w, f, '2026-02-12', 90, 'lb');
const pSt = m.bodyPanels(w, f, '2026-02-12', 90, 'st');
console.log(JSON.stringify({
  hPct: h.pct,
  pPct: m.trendDelta(pKg.pct.all, pKg.pct.sd),
  hWeightKg: h.weight,
  pWeightKg: m.trendDelta(pKg.weight.all, pKg.weight.sd),
  pWeightLbVal: m.massParts(m.trendDelta(pLb.weight.all, pLb.weight.sd).value, 'lb'),
  pWeightStVal: m.massParts(m.trendDelta(pSt.weight.all, pSt.weight.sd).value, 'st'),
}));""")
    assert r["hPct"] == r["pPct"], r
    assert r["hWeightKg"] == r["pWeightKg"], r
    # Check weight conversion matches massParts across lb and st too
    kg = r["hWeightKg"]["value"]
    lb = kg * 2.20462262185
    assert r["pWeightLbVal"]["value"] == f"{lb:.1f}", r
    st_whole = int(round(lb) // 14)
    st_rem = int(round(lb) % 14)
    assert r["pWeightStVal"]["value"] == f"{st_whole} st {st_rem}", r


def test_dashboard_and_food_goals_use_body_trend_headlines():
    for rel in (
        "src/components/dashboard/DailyHealthSection.tsx",
        "src/components/dashboard/BiometricsAndBody.tsx",
        "src/pages/FoodGoals.tsx",
    ):
        src = (FRONTEND / rel).read_text()
        assert "useBodyTrendHeadlines" in src, f"{rel} should use useBodyTrendHeadlines"
        assert "useWithingsAverages" not in src, f"{rel} still uses 7-day SQL averages"


def test_headline_trends_hand_worked_values():
    # Against numbers worked by hand, not against bodyPanels (which shares
    # buildRows and would agree with a wrong half-life too).
    r = run_js("""
const a = m.headlineTrends([{date:'2026-01-01',value:100},{date:'2026-01-06',value:90},{date:'2026-01-16',value:90}], [], '2026-01-16');
const pts = []; for (let d = 4; d <= 29; d += 5) pts.push({date:`2026-01-${String(d).padStart(2,'0')}`, value:80});
pts.push({date:'2026-02-03', value:70});
const b = m.headlineTrends(pts, [], '2026-02-03');
const stale = m.headlineTrends([{date:'2026-01-01',value:80},{date:'2026-01-02',value:80}], [], '2026-01-20');
console.log(JSON.stringify({a: a.weight, b: b.weight, stale: stale.weight}));""")
    # 5 days at half-life 5: alpha .5 -> 95; 10 more days: capped at alpha .5 -> 92.5.
    assert abs(r["a"]["value"] - 92.5) < 1e-9, r
    assert r["a"]["delta"] is None, r  # 15 days of history doesn't reach back 28
    # Flat 80 every 5 days, then 70 five days on: trend 75; 28 days earlier it was 80.
    assert abs(r["b"]["value"] - 75) < 1e-9, r
    assert abs(r["b"]["delta"] - (-5)) < 1e-9, r
    # Last reading 18 days before today: the figure says what date it is from.
    assert r["stale"]["asOf"] == "2026-01-02", r


def test_ewma_caps_post_gap_alpha_and_rejects_guest_outlier():
    # A 9-day gap gives alpha = 0.5 (not 0.71), and a guest stepping on the scale
    # (e.g. 65 kg for a 95 kg user) is held at the prior trend in both kg and lb.
    r = run_js("""
const base = [
  {date:'2026-01-01',value:95.0},{date:'2026-01-02',value:95.2},{date:'2026-01-03',value:94.9},
  {date:'2026-01-04',value:95.1},{date:'2026-01-05',value:95.0},{date:'2026-01-06',value:95.1},
];
const guest = [...base, {date:'2026-01-07',value:65.0}, {date:'2026-01-08',value:95.0}];
const gapPts = [{date:'2026-01-01',value:95.0}, {date:'2026-01-10',value:97.0}];
const kg = m.bodyPanels(guest, [], '2026-01-08', 30, 'kg').weight.all;
const lb = m.bodyPanels(guest, [], '2026-01-08', 30, 'lb').weight.all;
console.log(JSON.stringify({
  gapTrend: m.ewma(gapPts, 5).trend[1],
  guestDayKg: kg.find(x => x.date === '2026-01-07').trend,
  prevDayKg: kg.find(x => x.date === '2026-01-06').trend,
  guestDayLb: lb.find(x => x.date === '2026-01-07').trend,
  prevDayLb: lb.find(x => x.date === '2026-01-06').trend,
}));""")
    assert abs(r["gapTrend"] - 96.0) < 1e-9, r  # capped at alpha=0.5 -> halfway to 97
    assert abs(r["guestDayKg"] - r["prevDayKg"]) < 1e-9, r
    assert abs(r["guestDayLb"] - r["prevDayLb"]) < 1e-9, r


def test_guest_outlier_does_not_inflate_sd_or_leak_to_fat_or_lb():
    # QA + trainer review: rejected guest must not inflate residualSd for 365 days,
    # must drop paired fat_ratio on that day, must not prevent a >GAP_DAYS restart,
    # and must give identical fat/lean results in kg vs lb even below 40 kg fat mass.
    r = run_js("""
const baseW = Array.from({length: 12}, (_, i) => ({
  date: `2026-01-${String(i + 1).padStart(2, '0')}`,
  value: 82.0 + (i % 2 ? 0.2 : -0.2),
}));
const baseF = baseW.map((p, i) => ({ date: p.date, value: 15.0 + (i % 2 ? 0.3 : -0.3) }));
const guestW = [...baseW, {date:'2026-01-13', value:55.0}, {date:'2026-01-14', value:82.0}];
const guestF = [...baseF, {date:'2026-01-13', value:21.0}, {date:'2026-01-14', value:15.0}];
const clean = m.bodyPanels(baseW, baseF, '2026-01-14', 30, 'kg');
const withGuestKg = m.bodyPanels(guestW, guestF, '2026-01-14', 30, 'kg');
const withGuestLb = m.bodyPanels(guestW, guestF, '2026-01-14', 30, 'lb');
// Mid-vacation guest at day 6 of a 12-day real hiatus: must still restart on day 13.
const hiatus = [...baseW, {date:'2026-01-18', value:55.0}, {date:'2026-01-24', value:79.0}];
const hEwma = m.ewma(hiatus, 5);
console.log(JSON.stringify({
  sdClean: clean.weight.sd,
  sdGuest: withGuestKg.weight.sd,
  pctClean: m.trendDelta(clean.pct.all, clean.pct.sd).value,
  pctGuest: m.trendDelta(withGuestKg.pct.all, withGuestKg.pct.sd).value,
  fatKg: m.trendDelta(withGuestKg.fat.all, withGuestKg.fat.sd).value,
  fatLbAsKg: m.trendDelta(withGuestLb.fat.all, withGuestLb.fat.sd).value * 0.45359237,
  hiatusLastSeg: hEwma.segment[hEwma.segment.length - 1],
  hiatusLastTrend: hEwma.trend[hEwma.trend.length - 1],
}));""")
    assert r["sdGuest"] < 1.0 and abs(r["sdGuest"] - r["sdClean"]) < 0.25, r
    assert abs(r["pctGuest"] - r["pctClean"]) < 0.3, r
    assert abs(r["fatKg"] - r["fatLbAsKg"]) < 1e-6, r
    assert r["hiatusLastSeg"] == 1 and r["hiatusLastTrend"] == 79.0, r


def test_headline_trends_edge_inputs():
    r = run_js("""
const z = (w) => m.headlineTrends(w, w, '2026-01-10').weight;
console.log(JSON.stringify({
  undef: z(undefined), empty: z([]), nulls: z([{date:'2026-01-01',value:null}]),
  one: z([{date:'2026-01-10',value:81.5}]),
  unsorted: z([{date:'2026-01-06',value:90},{date:'2026-01-01',value:100},{date:'2026-01-06T07:00:00',value:92}]),
}));""")
    for k in ("undef", "empty", "nulls"):
        assert r[k]["value"] is None and r[k]["delta"] is None and r[k]["significant"] is False, (k, r)
    assert r["one"]["value"] == 81.5 and r["one"]["delta"] is None, r
    # Sorted, and the two Jan 6 readings averaged to 91: halfway from 100 is 95.5.
    assert abs(r["unsorted"]["value"] - 95.5) < 1e-9, r


def test_headline_figures_rules():
    # What the Dashboard tiles and Food Goals show (HUD-485 review of a8242469).
    r = run_js("""
const H = (value, delta, significant = false, asOf = null) => ({value, delta, significant, asOf});
const fb = {weight: 99, fatRatio: 22, weightChange: 3, fatChange: 1.2};
console.log(JSON.stringify({
  loading: m.headlineFigures({weight: H(80, -1), pct: H(15, -1, true), isLoading: true}, fb),
  shortHistory: m.headlineFigures({weight: H(80, null), pct: H(15, null), isLoading: false}, fb),
  noTrend: m.headlineFigures({weight: H(null, null), pct: H(null, null), isLoading: false}, fb),
  fatUp: m.headlineFigures({weight: H(80, 1), pct: H(16, 0.8, true), isLoading: false}, fb),
  fatDown: m.headlineFigures({weight: H(80, -1), pct: H(14, -0.8, true), isLoading: false}, fb),
  fatNoise: m.headlineFigures({weight: H(80, -1), pct: H(15, -0.1, false), isLoading: false}, fb),
  noFatTrend: m.headlineFigures({weight: H(80, -1, false, '2026-01-02'), pct: H(null, null), isLoading: false}, fb),
}));""")
    lo = r["loading"]
    assert lo["loading"] and lo["weight"] is None and lo["fat"] is None and lo["weightDelta"] is None, r
    # A trend too short for a 4-week delta shows none, never the backend 30-day change.
    sh = r["shortHistory"]
    assert sh["weight"] == 80 and sh["weightDelta"] is None and sh["fatDelta"] is None, r
    # No trend at all: the latest reading and the backend change, untoned.
    nt = r["noTrend"]
    assert (nt["weight"], nt["fat"], nt["weightDelta"], nt["fatDelta"], nt["fatTone"]) == (99, 22, 3, 1.2, None), r
    assert r["fatUp"]["fatTone"] == "bad" and r["fatDown"]["fatTone"] == "good", r
    assert r["fatNoise"]["fatTone"] is None, r  # inside the noise band
    # Weight from the trend means fat % from the trend too, not the latest reading.
    assert r["noFatTrend"]["fat"] is None and r["noFatTrend"]["asOf"] == "2026-01-02", r
    assert "weightTone" not in r["fatUp"], "weight has no good direction; it carries no tone"


def test_dashboard_and_food_goals_use_headline_figures():
    dash = (FRONTEND / "src/components/dashboard/DailyHealthSection.tsx").read_text()
    goals = (FRONTEND / "src/pages/FoodGoals.tsx").read_text()
    assert "headlineFigures(bodyTrend" in dash and "headlineFigures(bodyTrend" in goals
    # The Weight tile's sub line is never colored.
    weight_tile = dash[dash.index('label="Weight"'):dash.index('label="Body Fat"')]
    assert "subClass" not in weight_tile, "the Weight tile colors its delta"
    assert "body.fatTone" in dash
    assert "!body.loading && withingsWeight == null" in dash, "Apple weight can flash while the trend loads"
    assert "body.asOf" in goals, "Food Goals doesn't date a stale trend"
    # While the trend loads, Food Goals must not ask a connected person to connect Withings.
    prompt = goals.index("Needs your weight and body fat.")
    assert ") : body.loading ? null : (" in goals[max(0, prompt - 200):prompt], "Connect prompt shows while loading"


def _run():
    names = [n for n in sorted(globals()) if n.startswith("test_")]
    failed = 0
    for n in names:
        try:
            globals()[n]()
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {n}: {e}")
    print(f"{len(names) - failed}/{len(names)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
