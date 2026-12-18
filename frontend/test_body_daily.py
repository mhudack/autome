"""HUD-556/557: the Body comp chart's math in lib/bodyDaily.ts, run in node
through the esbuild that vite ships. Pins the day spine, the y-domain that
clips a stray reading instead of chasing it, and tick labels that say their
tick; and that the page stays one Recharts-free chart."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
sys.path.insert(0, str(FRONTEND))


def run_js(body: str):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    with tempfile.TemporaryDirectory() as d:
        mod = Path(d) / "bd.mjs"
        subprocess.run([str(esbuild), str(FRONTEND / "src/lib/bodyDaily.ts"), "--bundle", "--format=esm",
                        "--platform=node", "--log-level=error", f"--outfile={mod}"], check=True)
        runner = Path(d) / "run.mjs"
        runner.write_text(f"import * as m from {json.dumps(str(mod))};\n{body}")
        out = subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True).stdout
    return json.loads(out)


# Consecutive-day TrendRows from a list of readings (None = no reading).
ROWS = """
const mk=(start,vals)=>vals.map((v,i)=>{const d=new Date(start+'T00:00:00Z');d.setUTCDate(d.getUTCDate()+i);
  return {date:d.toISOString().slice(0,10),raw:v,trend:v,band:null,seg:0,gap:false}});
"""


def test_spine_fills_missing_days():
    r = run_js(ROWS + """
const days=m.onSpine(mk('2026-01-05',[1,2]),'2026-01-03','2026-01-08');
console.log(JSON.stringify(days.map(d=>[d.date,d.raw,d.trend])));""")
    assert r == [["2026-01-03", None, None], ["2026-01-04", None, None], ["2026-01-05", 1, 1],
                 ["2026-01-06", 2, 2], ["2026-01-07", None, None], ["2026-01-08", None, None]], r


def test_domain_clips_a_stray_reading():
    r = run_js(ROWS + """
const days=m.onSpine(mk('2026-01-01',[80,80.4,79.8,80.2,120]),'2026-01-01','2026-01-05').map(d=>({...d,trend:80}));
console.log(JSON.stringify({clip:m.dailyDomain(days,0.5,2),keep:m.dailyDomain(days,null,2)}));""")
    lo, hi = r["clip"]
    assert hi < 90 and lo > 75 and hi - lo >= 2, r  # 120 is 80 SDs off the trend: clipped
    assert r["keep"][1] > 120, r  # without a noise band nothing is judged a stray


def test_single_reading_domain():
    r = run_js(ROWS + "console.log(JSON.stringify(m.dailyDomain(m.onSpine(mk('2026-01-01',[80]),'2026-01-01','2026-01-01'),null,2)))")
    lo, hi = r
    assert lo < 80 < hi and hi - lo >= 2, r


def test_tick_labels_say_their_tick():
    # QA HUD-556: a 2.5 step labeled at 0 decimals printed 82.5 as "83".
    # Also guarantees >= 2 ticks on spans like 11.9..17.5 (body fat) and 92.5..99.5 (1yr weight).
    r = run_js("""
const spans=[[82,89.5],[16,23.5],[60.3,62.4],[180,196],[26.1,27.9],[48,49.1],[150,212],[11.9,17.5],[92.5,99.5]];
console.log(JSON.stringify(spans.map(([a,b])=>{const t=m.niceTicks(a,b,2);const d=m.tickDecimals(t.step);
  return {t:t.ticks,labels:t.ticks.map(v=>Number(v.toFixed(d)))}})));""")
    for case in r:
        assert len(case["t"]) >= 2, case
        assert all(abs(a - b) < 1e-9 for a, b in zip(case["t"], case["labels"])), case


def test_tighter_bia_domain_clips_hydration_spikes():
    r = run_js(ROWS + """
const days=m.onSpine(mk('2026-01-01',[15,15.2,14.8,11.9,17.5]),'2026-01-01','2026-01-05').map(d=>({...d,trend:15}));
console.log(JSON.stringify({
  wide:m.dailyDomain(days,1.2,2,3),
  tight:m.dailyDomain(days,1.2,2,1.5),
  zeroSd:m.dailyDomain(days,0,2,1.5),
  badTicks:[m.niceTicks(5,5,3),m.niceTicks(10,5,3),m.niceTicks(NaN,10,3),m.niceTicks(-10,-4,2)],
}));""")
    assert r["wide"][1] - r["wide"][0] > 5, r
    assert r["tight"][1] - r["tight"][0] < 3, r
    assert r["zeroSd"][1] - r["zeroSd"][0] >= 2, r
    assert r["badTicks"][0]["ticks"] == [] and r["badTicks"][1]["ticks"] == [] and r["badTicks"][2]["ticks"] == [], r
    assert len(r["badTicks"][3]["ticks"]) >= 2, r


def test_mobile_contract_guards_on_body_comp():
    charts = (FRONTEND / "src/components/body/BodyCompCharts.tsx").read_text()
    photos = (FRONTEND / "src/components/body/ProgressPhotos.tsx").read_text()
    assert "top-[calc(3.5rem+env(safe-area-inset-top,0px))]" in charts, "sticky scrubber slides behind header"
    assert photos.count("mobileSheet") >= 3, "ProgressPhotos modals must use mobileSheet"
    assert "closedby={remove.isPending || reanalyze.isPending ? 'none' : 'any'}" in photos, "detail modal must lock dismiss while delete or re-analyze is pending"


def test_chart_spine():
    r = run_js(ROWS + """
const w=mk('2026-01-01',Array(40).fill(80));       // Jan 1 - Feb 9
const f=mk('2026-01-20',Array(21).fill(20));       // Jan 20 - Feb 9
const late=m.chartSpine(w,f,'2026-02-09',30);
const all=m.chartSpine(w,f,'2026-02-09',3650);
const oldFat=m.chartSpine(w,mk('2025-11-01',[20,21]),'2026-02-09',30);
const stale=m.chartSpine(mk('2025-06-01',[80,81]),[], '2026-02-09',30);
console.log(JSON.stringify({
  late:[late.w.length,late.f.length,late.w[0].date,late.f[0].raw,late.f.at(-1).raw],
  all:[all.w[0].date,all.w.length],
  oldFat:[oldFat.hasW,oldFat.hasF], stale:[stale.hasW,stale.hasF]}));""")
    # 30d window: both lanes the same 31 days; fat padded where it hadn't started.
    assert r["late"] == [31, 31, "2026-01-10", None, 20], r
    assert r["all"] == ["2026-01-01", 40], r  # All starts at the first reading
    assert r["oldFat"] == [True, False], r  # fat stopped before the window: no lane
    assert r["stale"] == [False, False], r


def test_one_week_trend_delta():
    # The headline's "1 week" is the trend's change over 7 days (bodyTrend.trendDelta).
    import test_body_trend as bt
    r = bt.run_js("""
const pts=Array.from({length:30},(_,i)=>{const d=new Date('2026-01-01T00:00:00Z');d.setUTCDate(d.getUTCDate()+i);
  return {date:d.toISOString().slice(0,10),value:80-i*0.1}});
const {rows,sd}=m.buildRows(pts,m.HALF_LIFE_DAYS,'2026-01-30');
const short=m.buildRows(pts.slice(-5),m.HALF_LIFE_DAYS,'2026-01-30');
const d=m.trendDelta(rows,sd,7);
console.log(JSON.stringify({delta:d.delta,want:rows.at(-1).trend-rows.at(-8).trend,short:m.trendDelta(short.rows,short.sd,7).delta}));""")
    assert abs(r["delta"] - r["want"]) < 1e-12 and r["delta"] < 0, r
    assert r["short"] is None, r  # under a week of history: no 1-week figure


def test_page_is_one_calm_chart():
    # HUD-557: simplify. One chart of readings and trend for weight and
    # body fat; no rolling-average lines, change bars, stats strip or table.
    charts = (FRONTEND / "src/components/body/BodyCompCharts.tsx").read_text()
    for rel in ("src/pages/Withings.tsx", "src/components/body/BodyCompCharts.tsx"):
        src = (FRONTEND / rel).read_text()
        assert "from 'recharts'" not in src, f"{rel} imports recharts"
        assert "charts/panelKit'" not in src, f"{rel} imports panelKit, which pulls recharts"
    import re
    assert 'data-calm-panel="body-comp"' in charts and charts.count("<svg") >= 1, "calm panel missing"
    assert "<rect" not in re.sub(r"<clipPath[\s\S]*?</clipPath>", "", charts), "driver bands must use 7d trailing lines, not bars"
    assert "No readings in this range" in charts, "an empty window draws a 0-1 axis"
    assert "fD.asOf" in charts, "a stale body fat figure isn't dated"
    for gone in ("avg7", "avg30", "Weekly averages", "Monthly averages", "Biggest", "Typical", "Weigh-in to weigh-in"):
        assert gone not in charts, f"{gone} is back"


def _run():
    names = [n for n in sorted(globals()) if n.startswith("test_")]
    failed = 0
    for n in names:
        try:
            globals()[n]()
            print(f"ok {n}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {n}: {e}")
    print(f"{len(names) - failed}/{len(names)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
