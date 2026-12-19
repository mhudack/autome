"""HUD-560: the driver lanes under the Body comp chart (lib/bodyDrivers.ts),
run in node through the esbuild that vite ships. Pins the weekly buckets
(Monday weeks, rates averaged over measured days, amounts summed, partial
weeks flagged), the bar scale, and when a lane is drawn at all."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def run_js(body: str):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    with tempfile.TemporaryDirectory() as d:
        mod = Path(d) / "bd.mjs"
        subprocess.run([str(esbuild), str(FRONTEND / "src/lib/bodyDrivers.ts"), "--bundle", "--format=esm",
                        "--platform=node", "--log-level=error", f"--outfile={mod}"], check=True)
        runner = Path(d) / "run.mjs"
        runner.write_text(f"import * as m from {json.dumps(str(mod))};\n{body}")
        out = subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True).stdout
    return json.loads(out)


# 2026-12-02 is a Wednesday; the spine runs Wed Dec 2 .. Sun Dec 20.
SPINE = """
const spine=[];for(let i=0;i<19;i++){const d=new Date('2026-12-02T00:00:00Z');d.setUTCDate(d.getUTCDate()+i);spine.push(d.toISOString().slice(0,10))}
const map=(o)=>new Map(Object.entries(o));
"""


def test_monday_of():
    r = run_js("console.log(JSON.stringify(['2026-12-07','2026-12-09','2026-12-13','2027-01-01'].map(m.mondayOf)))")
    check("mondayOf: Monday, midweek, Sunday, across a year",
          r == ["2026-12-07", "2026-12-07", "2026-12-07", "2026-12-28"], r)


def test_every_range_is_weekly():
    # Personal trainer: daily bars against a weight level read as noise.
    src = (FRONTEND / "src/lib/bodyDrivers.ts").read_text()
    check("no daily mode", "weekly: boolean" not in src and "DAILY_MAX_DAYS" not in src)
    r = run_js(SPINE + "console.log(JSON.stringify(m.bucketize(spine.slice(0,3),{key:'steps',byDate:map({})})))")
    check("a 3-day spine is one partial week", r == [{"i0": 0, "i1": 2, "value": None, "partial": True}], r)


def test_data_start_cuts_a_week():
    # QA: a week straddling the start of the driver data sums only part of
    # itself, so it is partial, and days before the start don't count.
    r = run_js(SPINE + """
const by=map({'2026-12-07':100,'2026-12-08':100,'2026-12-10':100,'2026-12-11':100});
const b=m.bucketize(spine,{key:'lifted',byDate:by,from:'2026-12-09'});
const s=m.bucketize(spine,{key:'steps',byDate:map({'2026-12-07':1,'2026-12-08':1,'2026-12-09':1,'2026-12-10':1}),from:'2026-12-09'});
console.log(JSON.stringify([b[0],b[1],b[2].partial,s[1].value]))""")
    check("weeks wholly before the data are null", r[0]["value"] is None and r[0]["partial"] is True, r)
    check("the straddling week counts only covered days, and is partial",
          r[1]["value"] == 200 and r[1]["partial"] is True, r)
    check("a full week after the start is whole", r[2] is False, r)
    check("a rate with under 3 covered days is null", r[3] is None, r)


MAINT = """
const mk=(start,n,trend,kcal)=>{const days=[];const intake=new Map();
  for(let i=0;i<n;i++){const d=new Date(start+'T00:00:00Z');d.setUTCDate(d.getUTCDate()+i);const s=d.toISOString().slice(0,10);
    days.push({date:s,trend:trend(i)});if(kcal(i)!=null)intake.set(s,kcal(i))}return {days,intake}};
"""


def test_maintenance():
    r = run_js(MAINT + """
const {days,intake}=mk('2026-11-01',35,i=>90-0.05*i,()=>2000);
const flat=days.map(d=>({...d,trend:90}));
console.log(JSON.stringify({loss:m.maintenance(days,intake,7700),flat:m.maintenance(flat,intake,7700),
  lb:m.maintenance(days.map(d=>({...d,trend:d.trend*2.2046})),intake,3500),
  few:m.maintenance(days,new Map([...intake].slice(0,13)),7700),
  short:m.maintenance(days.slice(0,27),intake,7700),
  noTrend:m.maintenance(days.map(d=>({...d,trend:null})),intake,7700)}))""")
    check("losing 0.05 kg/day on 2000 kcal: maintenance 2385", abs(r["loss"] - 2385) < 1, r)
    check("flat weight: maintenance is intake", abs(r["flat"] - 2000) < 1e-6, r)
    check("pounds (and stone, charted in pounds) give the same answer within rounding",
          abs(r["lb"] - r["loss"]) < 15, r)
    check("under 14 logged days: no estimate", r["few"] is None, r)
    check("under a 28-day span: no estimate", r["short"] is None, r)
    check("no trend: no estimate", r["noTrend"] is None, r)


def test_weekly_maintenance():
    # 140 days: losing 0.05 kg/day on 2000 kcal for 70 days, then flat on 2000.
    r = run_js(MAINT + """
const {days,intake}=mk('2026-06-01',140,i=>i<70?90-0.05*i:86.5,()=>2000);
const all=m.weeklyMaintenance(days,intake,7700);
const late=m.weeklyMaintenance(days.slice(50),intake,7700);
const wk=m.mondayOf('2026-07-15');
console.log(JSON.stringify({first:all.get(m.mondayOf('2026-06-01'))??null,mid:all.get(wk),
  last:all.get(m.mondayOf(days[139].date)),same:late.get(m.mondayOf(days[139].date)),n:all.size}))""")
    check("the first weeks have under 28 days behind them: no estimate", r["first"] is None, r)
    check("mid-loss week: about 2385", abs(r["mid"] - 2385) < 1, r)
    check("eight weeks into the flat stretch: about 2000", abs(r["last"] - 2000) < 1, r)
    check("a week's figure doesn't depend on how much history came before",
          abs(r["same"] - r["last"]) < 1e-6, r)


def test_weekly_rates_and_amounts():
    r = run_js(SPINE + """
const by={};
// Week of Dec 7: balance logged on 3 days, -300 -500 -100; steps on 2 days only.
by.balance=map({'2026-12-07':-300,'2026-12-08':-500,'2026-12-09':-100,'2026-12-10':null});
by.steps=map({'2026-12-07':10000,'2026-12-08':6000});
by.zone2=map({'2026-12-07':30,'2026-12-09':0,'2026-12-12':45});
by.lifted=map({'2026-12-03':1000,'2026-12-08':2500,'2026-12-11':500});
const out={};for(const k of Object.keys(by)){out[k]=m.bucketize(spine,{key:k,byDate:by[k]})}
console.log(JSON.stringify(out))""")
    b = r["balance"]
    check("weekly: Monday weeks, first and last cut short",
          [(x["i0"], x["i1"], x["partial"]) for x in b] == [(0, 4, True), (5, 11, False), (12, 18, False)], b)
    check("weekly rate: the mean of measured days", b[1]["value"] == -300, b[1])
    check("weekly rate: fewer than 3 measured days is no value", r["steps"][1]["value"] is None, r["steps"])
    check("weekly amount: the week's total", r["zone2"][1]["value"] == 75, r["zone2"])
    check("weekly amount: a partial week sums what it has",
          r["lifted"][0]["value"] == 1000 and r["lifted"][1]["value"] == 3000 and r["lifted"][2]["value"] is None,
          r["lifted"])


def test_domain_and_signal():
    r = run_js("""
const B=(vs)=>vs.map((v,i)=>({i0:i,i1:i,value:v,partial:false}));
console.log(JSON.stringify({
  signed:m.driverDomain(B([-600,200,null]),true), plain:m.driverDomain(B([3,9]),false),
  empty:m.driverDomain(B([null]),false),
  zeros:m.hasSignal(B([0,0]),'lifted'), rateZero:m.hasSignal(B([0]),'balance'),
  none:m.hasSignal(B([null]),'steps'), some:m.hasSignal(B([null,5]),'zone2'),
  at:m.bucketAt([{i0:0,i1:4},{i0:5,i1:11}],7), miss:m.bucketAt([{i0:0,i1:4}],9)}))""")
    check("signed scale is symmetric about zero", r["signed"] == [-600, 600], r)
    check("plain scale starts at zero", r["plain"] == [0, 9], r)
    check("an empty lane still has an axis", r["empty"] == [0, 1], r)
    check("a lane of zero lifting isn't drawn", r["zeros"] is False, r)
    check("a balance of exactly zero is a value", r["rateZero"] is True, r)
    check("nothing measured: no lane", r["none"] is False and r["some"] is True, r)
    check("bucketAt finds the week holding a day", r["at"] == {"i0": 5, "i1": 11} and r["miss"] is None, r)


def test_chart_wiring():
    import re
    src = (FRONTEND / "src/components/body/BodyCompCharts.tsx").read_text()
    page = (FRONTEND / "src/pages/Withings.tsx").read_text()
    no_clips = re.sub(r"<clipPath[\s\S]*?</clipPath>", "", src)
    check("calm bands panel replaces bar lanes with 7d trailing lines",
          'data-calm-panel="body-comp"' in src and "<rect" not in no_clips)
    check("drivers align on the shared body-comp spine", "const dates = useMemo(() => spineDays.map((d) => d.date)" in src)
    check("balance is intake against estimated maintenance, not device burn",
          "net_burn" not in page and "weeklyMaintenance(panels.weight.all" in src and "d.consumed" in page)
    check("Oura burn comparison line is passed and disambiguated from est. maint.",
          "ouraBurnByDate" in page and "d.burned" in page and "Oura burn" in src and "est. maint." in src)
    check("stone takes the pound's kcal", "wu === 'kg' ? KCAL_PER.kg : KCAL_PER.lb" in src)
    check("withUnit always passes explicit 'mass' kind (supports stone)",
          "withUnit(" in src and not re.search(r"withUnit\([^,]+,\s*wu\)", src))
    check("4-week read narrative card is rendered", 'data-testid="four-week-read"' in src)
    check("hover photo card fetches progress photo via auth fetch",
          'data-testid="hover-photo-card"' in src and "/api/progress-photos/${matchedPhoto.id}/image" in src)
    check("today is left out of the rates", "day(r) !== today" in page)
    check("page reads useCalorieBalance with warm-up window", "useCalorieBalance(BALANCE_DAYS)" in page)
    for hook in ("useVitalsSummary", "useZone2", "useDailyTonnage"):
        check(f"page reads {hook}", f"{hook}(DRIVER_DAYS)" in page)


def test_trailing_lines_and_photo_matching():
    r = run_js(SPINE + """
const prot = map({
  '2026-11-30': 140, '2026-12-01': 160, '2026-12-02': 150,
  '2026-12-03': 170, '2026-12-04': 180
});
const ma7 = m.trailingAverageSeries(spine.slice(0, 5), prot, { windowDays: 7, minValues: 3 });
const sparseMa = m.trailingAverageSeries(['2026-12-15'], prot, { windowDays: 7, minValues: 3 });
const z2 = map({ '2026-12-01': 45, '2026-12-03': 60, '2026-12-10': 30 });
// Full 7-day window required from `from`: Dec 9 starts Dec 3 (covered -> 60); Dec 8 starts Dec 2 (< from -> null).
const z2sum = m.trailingSumSeries(
  ['2026-12-08', '2026-12-09', '2026-12-10', '2026-12-11'],
  z2,
  { windowDays: 7, from: '2026-12-03', today: '2026-12-11' },
);
const mean28 = m.trailingMean(prot, '2026-12-04', 28, 5);
const meanFew = m.trailingMean(prot, '2026-12-04', 28, 6);
const photos = [
  { id: 10, date: '2026-11-19' },
  { id: 12, date: '2026-11-25' },
  { id: 13, date: '2026-11-25' },
  { id: 15, date: '2026-12-12' },
];
console.log(JSON.stringify({
  ma7,
  sparseMa,
  z2sum,
  mean28,
  meanFew,
  exact: m.matchPhotoForDate('2026-11-25', photos),
  prior: m.matchPhotoForDate('2026-11-29', photos),
  nearbyUpcomingBeatsStalePrior: m.matchPhotoForDate('2026-12-11', photos),
  after: m.matchPhotoForDate('2026-11-15', photos),
  tooEarly: m.matchPhotoForDate('2026-10-15', photos),
  empty: m.matchPhotoForDate('2026-12-02', []),
}));""")
    # Day 0 (Dec 2) warms up from Nov 30 + Dec 1 + Dec 2 => mean(140,160,150) = 150
    check("trailingAverageSeries warms up before spine start", r["ma7"][0] == 150 and r["ma7"][2] == 160, r["ma7"])
    check("trailingAverageSeries returns null with < minValues", r["sparseMa"] == [None], r["sparseMa"])
    # Dec 8 -> null (partial); Dec 9 -> 60; Dec 10 -> 30; Dec 11 (empty today) -> holds Dec 10 window (30)
    check("trailingSumSeries requires full window and avoids empty-today dip",
          r["z2sum"] == [None, 60, 30, 30], r["z2sum"])
    check("trailingMean averages measured days and enforces minDays",
          r["mean28"] == 160 and r["meanFew"] is None, (r["mean28"], r["meanFew"]))
    check("matchPhotoForDate picks latest exact-day photo",
          r["exact"]["relation"] == "exact" and r["exact"]["photo"]["id"] == 13 and r["exact"]["badge"] == "Exact day",
          r["exact"])
    check("matchPhotoForDate picks most recent prior photo",
          r["prior"]["relation"] == "prior" and r["prior"]["photo"]["id"] == 13 and r["prior"]["badge"] == "4d earlier",
          r["prior"])
    check("matchPhotoForDate prefers 1d-later photo over 16d-earlier photo",
          r["nearbyUpcomingBeatsStalePrior"]["relation"] == "after"
          and r["nearbyUpcomingBeatsStalePrior"]["photo"]["id"] == 15
          and r["nearbyUpcomingBeatsStalePrior"]["badge"] == "1d later",
          r["nearbyUpcomingBeatsStalePrior"])
    check("matchPhotoForDate snaps to earliest photo within 7d ahead",
          r["after"]["relation"] == "after" and r["after"]["photo"]["id"] == 10 and r["after"]["badge"] == "4d later",
          r["after"])
    check("matchPhotoForDate returns null >7d before earliest photo",
          r["tooEarly"]["photo"] is None and r["tooEarly"]["earliest"]["id"] == 10, r["tooEarly"])
    check("matchPhotoForDate handles empty list", r["empty"]["photo"] is None and r["empty"]["earliest"] is None, r["empty"])


def test_visual_domain_clamping_and_helpers():
    r = run_js(SPINE + """
const B=(vs, partial=false)=>vs.map((v,i)=>({i0:i,i1:i,value:v,partial}));
const out = m.driverVisualDomain(B([-100,-120,150,-80,200,-150,-1100]), true);
const mild = m.driverVisualDomain(B([-100,-120,150,-80,200,-150,-250]), true);
const sparseZero = m.driverVisualDomain(B([0,0,0,0,0,0,0,0,0,0,5000,6000,7000]), false);
const med = m.driverMedian(B([10000,12000,15000,11000]));
const medPos = m.driverMedian(B([0,0,0,0,4000,6000,8000]), true);
const lm = m.latestMaintenance(new Map([['2026-10-05', 2400], ['2026-11-02', 2655], ['2026-10-19', 2500]]), '2026-11-15');
const lmStale = m.latestMaintenance(new Map([['2026-01-05', 2400]]), '2026-11-15');
const lmBad = m.latestMaintenance(new Map([['2026-11-02', -200], ['2026-11-09', 25000]]), '2026-11-15');
const prot = m.bucketize(spine, {key:'protein', byDate:map({'2026-12-07':150,'2026-12-08':170,'2026-12-09':160})});
console.log(JSON.stringify({out, mild, sparseZero, med, medPos, lm, lmStale, lmBad, prot:prot[1]}));""")
    check("outlier week clamps signed visual domain", r["out"]["clamped"] is True and r["out"]["domain"][1] < 400, r["out"])
    check("normal range is not clamped", r["mild"]["clamped"] is False and r["mild"]["domain"] == [-250, 250], r["mild"])
    check("dense zero weeks do not poison unsigned P90 clamping",
          r["sparseZero"]["clamped"] is False and r["sparseZero"]["domain"] == [0, 7000], r["sparseZero"])
    check("driverMedian returns middle value", r["med"] == 11500, r["med"])
    check("driverMedian(positiveOnly) ignores inactive zero-weeks", r["medPos"] == 6000, r["medPos"])
    check("latestMaintenance picks the newest recent plausible week", r["lm"] == {"week": "2026-11-02", "value": 2655}, r["lm"])
    check("latestMaintenance drops stale estimates (>35d)", r["lmStale"] is None, r["lmStale"])
    check("latestMaintenance drops implausible values", r["lmBad"] is None, r["lmBad"])
    check("protein averages measured days and records count",
          r["prot"]["value"] == 160 and r["prot"]["measured"] == 3, r["prot"])


def test_photo_bf_series_and_domain():
    r = run_js(SPINE + """
const photos = [
  { id: 1, date: '2026-12-03', bfLow: 15, bfHigh: 17, bfMid: 16 },
  { id: 2, date: '2026-12-08', bfLow: 16, bfHigh: 18, bfMid: 17 },
  { id: 3, date: '2026-12-08', bfLow: 14, bfHigh: 16, bfMid: 15 },
  { id: 4, date: '2026-12-12', bfLow: null, bfHigh: null, bfMid: null },
  { id: 5, date: '2026-12-15', bfLow: 15.5, bfHigh: 13.5, bfMid: null },
];
const pts = m.photoBfSeries(spine, photos);
const expWithBase = m.expandBodyFatDomain([16, 20], true, [13.5, 17]);
const expNoBase = m.expandBodyFatDomain([0, 1], false, [15, 16]);
console.log(JSON.stringify({ pts, expWithBase, expNoBase }));""")
    pts = r["pts"]
    check("photoBfSeries keeps valid chronological points and latest same-day id",
          [(p["id"], p["low"], p["high"], p["mid"]) for p in pts] == [
              (1, 15, 17, 16),
              (3, 14, 16, 15),
              (5, 13.5, 15.5, 14.5),
          ], pts)
    check("expandBodyFatDomain widens BIA domain to include lower photo range",
          r["expWithBase"][0] < 13.5 and r["expWithBase"][1] == 20, r["expWithBase"])
    check("expandBodyFatDomain creates >=4pt padded domain when no BIA base exists",
          r["expNoBase"][0] <= 14 and r["expNoBase"][1] >= 17 and (r["expNoBase"][1] - r["expNoBase"][0]) >= 4,
          r["expNoBase"])

    src = (FRONTEND / "src/components/body/BodyCompCharts.tsx").read_text()
    pp_src = (FRONTEND / "src/components/body/ProgressPhotos.tsx").read_text()
    check("BodyCompCharts plots photo BF% error bars and midpoint line",
          'data-series="photo-bf-line"' in src and 'data-series="photo-bf-point"' in src and "PHOTO_BF_COLOR" in src)
    check("ProgressPhotos exposes Re-analyze action",
          "/reanalyze" in pp_src and "Re-analyze" in pp_src)


def test_scan_bf_series_and_clinical_scans_ui():
    r = run_js(SPINE + """
const scans = [
  { id: 1, date: '2026-12-03', scanType: 'inbody', bodyFatPct: 14.8, label: 'InBody 570' },
  { id: 2, date: '2026-12-03', scanType: 'dexa', bodyFatPct: 15.2, label: 'GE Lunar iDXA' },
  { id: 3, date: '2026-12-03', scanType: 'inbody', bodyFatPct: 14.5, label: 'InBody 570' },
  { id: 4, date: '2026-12-10', scanType: 'inbody', bodyFatPct: null, label: 'InBody 570' },
  { id: 5, date: '2026-12-15', scanType: 'dexa', bodyFatPct: 14.9, label: 'GE Lunar iDXA' },
];
const pts = m.scanBfSeries(spine, scans);
console.log(JSON.stringify(pts));""")
    check("scanBfSeries keeps both modalities on same day and latest id per modality",
          [(p["id"], p["scanType"], p["bodyFatPct"]) for p in r] == [
              (2, "dexa", 15.2),
              (3, "inbody", 14.5),
              (5, "dexa", 14.9),
          ], r)
    charts_src = (FRONTEND / "src/components/body/BodyCompCharts.tsx").read_text()
    scans_src = (FRONTEND / "src/components/body/BodyCompScans.tsx").read_text()
    scans_hook = (FRONTEND / "src/hooks/useBodyCompScans.ts").read_text()
    check("BodyCompCharts plots InBody and DEXA series with polygons",
          'data-series="inbody-bf-line"' in charts_src and 'data-series="dexa-bf-line"' in charts_src and 'data-scan-id=' in charts_src)
    check("BodyCompScans supports PDF/photo extract, review, and both InBody & DEXA modalities",
          "/api/body-comp-scans/extract" in scans_hook and "InBody" in scans_src and "DEXA" in scans_src and "mobileSheet" in scans_src)


def _run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            fn()
    if failures:
        print(f"{len(failures)} failed")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
