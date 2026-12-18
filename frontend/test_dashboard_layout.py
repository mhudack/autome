#!/usr/bin/env python3
"""The dashboard's module layout (HUD-413).

* a stored layout resolves to every known module exactly once: junk, unknown
  and duplicate ids are dropped, and a module the saved order doesn't name
  (one added after it was saved) lands in its default place, shown, unless
  it's an optional (defaultHidden) card like the diary (HUD-420);
* moving skips modules the editor doesn't list, and stops at the ends;
* the dashboard draws only shown modules, in order, after the preferences
  load, and every module id has a case in it;
* Settings carries the editor, and the dashboard links to it.

`python frontend/test_dashboard_layout.py`.
"""

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
SRC = FRONTEND / "src"
ESBUILD = FRONTEND / "node_modules/.bin/esbuild"
LIB = SRC / "lib/dashboardLayout.ts"
DASHBOARD = SRC / "pages/Dashboard.tsx"
SECTION = SRC / "components/settings/DashboardModulesSection.tsx"

failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name} {'' if cond else detail}")
    if not cond:
        failures.append(name)


def _run_lib(script: str) -> object:
    assert ESBUILD.exists(), "esbuild missing: run npm ci in frontend"
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "bundle.cjs"
        subprocess.run(
            [str(ESBUILD), "--bundle", "--platform=node", "--format=cjs",
             "--loader=ts", "--log-level=error", "--sourcefile=entry.ts", f"--outfile={out}"],
            input="export * from './lib/dashboardLayout'\n", text=True, cwd=SRC, check=True,
        )
        runner = f"const m=require({json.dumps(str(out))});" + script
        res = subprocess.run(["node", "-e", runner], capture_output=True, text=True,
                             env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"})
        assert res.returncode == 0, res.stderr[-2000:]
    return json.loads(res.stdout.strip().splitlines()[-1])


DEFAULT = ["daily", "correlations", "diary", "tides", "food", "workouts", "glp1", "gratitude",
           "biometrics", "body_dna", "food_body", "mood", "habits"]


def test_resolve():
    cases = [None, "junk", [], {"order": 5},
             {"order": ["habits", "daily", "nope", "daily", 3], "hidden": ["food", "nope", "food"]},
             {"order": ["food", "habits"]},
             {"order": list(reversed(DEFAULT))}]
    out = _run_lib(f"const xs={json.dumps(cases)};console.log(JSON.stringify(xs.map(x=>m.resolveLayout(x))))")
    for raw in out[:4]:
        check(f"junk resolves to the default ({raw})", raw == {"order": DEFAULT, "hidden": ["diary"]}, raw)
    mixed = out[4]
    check("every module once", sorted(mixed["order"]) == sorted(DEFAULT), mixed)
    check("saved ids keep their order", mixed["order"][:2] == ["habits", "daily"], mixed)
    check("unknown and duplicate hidden ids dropped; diary, never saved, starts hidden",
          mixed["hidden"] == ["food", "diary"], mixed)
    partial = out[5]["order"]
    check("missing modules land after their default predecessor",
          partial == ["daily", "correlations", "diary", "tides", "food", "workouts", "glp1", "gratitude", "biometrics",
                      "body_dna", "food_body", "mood", "habits"], partial)
    check("a full saved order is kept as is", out[6]["order"] == list(reversed(DEFAULT)), out[6])


def test_new_module_lands_in_place():
    # A layout saved before body_dna existed (or that lost it) gets it back
    # after biometrics, not at the end.
    saved = [x for x in reversed(DEFAULT) if x != "body_dna"]
    out = _run_lib(f"console.log(JSON.stringify(m.resolveLayout({{order:{json.dumps(saved)}}}).order))")
    i = out.index("body_dna")
    check("new module follows its default predecessor", out[i - 1] == "biometrics", out)


def test_optional_module_starts_hidden():
    """HUD-420: diary is defaultHidden. Off by default, off in a layout saved
    before it existed, on once a saved layout names it shown, and Reset
    turns it back off."""
    before = [x for x in DEFAULT if x != "diary"]
    script = f"""
      const d=m.resolveLayout(null);
      const on=m.setHidden(d,'diary',false);
      const old=m.resolveLayout({{order:{json.dumps(before)},hidden:['food']}});
      const saved=m.resolveLayout(JSON.parse(JSON.stringify(on)));
      const movedThenSaved=m.resolveLayout(JSON.parse(JSON.stringify(
        {{...d,order:m.moveModule(d.order,'habits',-1,new Set(d.order))}})));
      console.log(JSON.stringify([
        d.hidden, m.isDefaultLayout(d), old.hidden, saved.hidden, m.isDefaultLayout(on),
        m.layoutSummary(d,d.order), m.layoutSummary(on,on.order),
        m.layoutSummary(m.setHidden(on,'food',true),on.order),
        movedThenSaved.hidden,
      ]))"""
    out = _run_lib(script)
    check("default: diary hidden", out[0] == ["diary"], out[0])
    check("default is default with diary hidden", out[1] is True)
    check("a layout saved before diary keeps its hidden and adds diary hidden",
          out[2] == ["food", "diary"], out[2])
    check("switched on and saved: stays on", out[3] == [], out[3])
    check("switched on isn't default (Reset shows)", out[4] is False)
    check("no summary at the default", out[5] is None, out[5])
    check("switched on reads as added", out[6] == "1 added", out[6])
    check("hidden and added counted apart", out[7] == "1 hidden · 1 added", out[7])
    check("saving any other change keeps diary hidden", out[8] == ["diary"], out[8])


def test_move():
    script = """
      const o=['daily','tides','food','workouts','glp1','gratitude'];
      const all=new Set(o), noGlp=new Set(o.filter(x=>x!=='glp1'));
      console.log(JSON.stringify([
        m.moveModule(o,'food',-1,all),
        m.moveModule(o,'daily',-1,all),
        m.moveModule(o,'gratitude',1,all),
        m.moveModule(o,'workouts',1,noGlp),
        m.moveModule(o,'gratitude',-1,noGlp),
        m.isDefaultLayout(m.resolveLayout(null)),
        m.isDefaultLayout(m.setHidden(m.resolveLayout(null),'mood',true)),
        m.setHidden(m.setHidden(m.resolveLayout(null),'mood',true),'mood',false).hidden,
      ]))"""
    out = _run_lib(script)
    check("up one", out[0] == ["daily", "food", "tides", "workouts", "glp1", "gratitude"], out[0])
    check("top stays", out[1] == ["daily", "tides", "food", "workouts", "glp1", "gratitude"], out[1])
    check("bottom stays", out[2] == ["daily", "tides", "food", "workouts", "glp1", "gratitude"], out[2])
    check("down skips an unlisted module",
          out[3] == ["daily", "tides", "food", "glp1", "gratitude", "workouts"], out[3])
    check("up skips an unlisted module",
          out[4] == ["daily", "tides", "food", "gratitude", "workouts", "glp1"], out[4])
    check("the default is default", out[5] is True)
    check("hiding one isn't default", out[6] is False)
    check("show undoes hide (diary stays hidden by default)", out[7] == ["diary"], out[7])


def test_ready_without_waiting_out_retries():
    out = _run_lib("""console.log(JSON.stringify([
      m.layoutReady({hasData:true,isError:false,failureCount:0}),
      m.layoutReady({hasData:false,isError:true,failureCount:3}),
      m.layoutReady({hasData:false,isError:false,failureCount:1}),
      m.layoutReady({hasData:false,isError:false,failureCount:0}),
    ]))""")
    check("ready with data", out[0] is True)
    check("ready on error (default layout)", out[1] is True)
    check("ready after the first failure, not after the retries", out[2] is True)
    check("not ready while the first load is pending", out[3] is False)
    lib = LIB.read_text()
    check("pickLayout uses layoutReady with the failure count",
          "layoutReady({ hasData: !!prefs.data, isError: prefs.isError, failureCount: prefs.failureCount })" in lib)


def test_pick_layout():
    script = """
      const K='dashboard.layout', S={order:['habits']}, D={order:['mood']}, F={order:['food']};
      const p=(data,isError=false,failureCount=0)=>({data,isError,failureCount});
      console.log(JSON.stringify([
        m.pickLayout({inFlight:{value:F},prefs:p({[K]:S}),device:undefined}),
        m.pickLayout({inFlight:{value:null},prefs:p({[K]:S}),device:undefined}),
        m.pickLayout({inFlight:null,prefs:p({[K]:S}),device:D}),
        m.pickLayout({inFlight:null,prefs:p(undefined),device:D}),
        m.pickLayout({inFlight:null,prefs:p(undefined),device:undefined}),
        m.pickLayout({inFlight:null,prefs:p(undefined,true,3),device:undefined}),
      ]))"""
    out = _run_lib(script)
    check("a save in flight beats the stored preferences", out[0] == {"raw": {"order": ["food"]}, "loaded": True}, out[0])
    check("an in-flight reset (null) still wins", out[1] == {"raw": None, "loaded": True}, out[1])
    check("stored preferences beat the device copy", out[2] == {"raw": {"order": ["habits"]}, "loaded": True}, out[2])
    check("the device copy alone draws at once", out[3] == {"raw": {"order": ["mood"]}, "loaded": True}, out[3])
    check("nothing at all: not yet", out[4] == {"loaded": False}, out[4])
    check("load error: default, drawn", out[5] == {"loaded": True}, out[5])
    hook = (SRC / "hooks/useDashboardLayout.ts").read_text()
    check("the hook picks through pickLayout", "pickLayout({\n    inFlight: queue.current()," in hook)
    check("the device copy isn't written mid-save", "if (prefs.data && !queue.current()) writeDevice(" in hook)


def test_save_queue():
    # put() promises resolved by hand, so the order of sends, what shows while
    # they're in flight, and recovery from a failure are all observable.
    script = """
      const sent=[], idle=[], gates=[];
      const q=m.createSaveQueue(v=>new Promise((res,rej)=>{sent.push(v);gates.push({res,rej})}),
                                (last,failed)=>idle.push([last,failed]));
      const tick=()=>new Promise(r=>setTimeout(r,0));
      (async()=>{
        const r={};
        r.idleAtStart=q.current();
        q.save('a'); q.save('b'); q.save('c');
        await tick();
        r.sentFirst=[...sent];                 // one at a time
        r.showing=q.current();                 // the last asked for
        gates[0].rej(new Error('x')); await tick(); await tick();
        r.sentAfterFail=[...sent];             // a failure doesn't stop the queue
        gates[1].res(); await tick(); await tick();
        r.idleMidway=[...idle];
        gates[2].res(); await tick(); await tick();
        r.sentAll=[...sent]; r.idle=[...idle]; r.current=q.current();
        q.save('d'); await tick(); gates[3].res(); await tick(); await tick();
        r.idle2=[...idle];
        console.log(JSON.stringify(r));
      })();"""
    out = _run_lib(script)
    check("nothing in flight at start", out["idleAtStart"] is None, out)
    check("saves go one at a time", out["sentFirst"] == ["a"], out)
    check("in flight, the last layout asked for shows", out["showing"] == {"value": "c"}, out)
    check("a failed save doesn't block the next", out["sentAfterFail"] == ["a", "b"], out)
    check("no idle call while saves remain", out["idleMidway"] == [], out)
    check("sent in tap order", out["sentAll"] == ["a", "b", "c"], out)
    check("idle once, with the last layout and the failure", out["idle"] == [["c", True]], out)
    check("idle clears what's shown", out["current"] is None, out)
    check("the failure flag resets for the next batch", out["idle2"] == [["c", True], ["d", False]], out)


def test_summary_and_device_cache():
    script = """
      const d=m.resolveLayout(null);
      const listed=d.order.filter(x=>x!=='glp1');
      const moved={...d,order:m.moveModule(d.order,'habits',-1,new Set(listed))};
      const L=x=>x.order.filter(id=>id!=='glp1');
      const priv={order:['glp1','habits','body_dna','daily','gratitude'],hidden:['glp1','mood','gratitude','body_dna']};
      console.log(JSON.stringify([
        m.layoutSummary(d,listed),
        m.layoutSummary(moved,L(moved)),
        m.layoutSummary(m.setHidden(m.setHidden(moved,'mood',true),'food',true),L(moved)),
        m.layoutSummary(m.setHidden(d,'glp1',true),listed),
        m.cacheableLayout(m.resolveLayout(priv)),
        m.resolveLayout(m.cacheableLayout(m.resolveLayout(priv))).order,
      ]))"""
    out = _run_lib(script)
    check("no line at the default", out[0] is None, out[0])
    check("a move says so", out[1] == "Custom order", out[1])
    check("order and hidden together", out[2] == "Custom order · 2 hidden", out[2])
    check("an unlisted hidden module isn't counted", out[3] is None, out[3])
    cached = out[4]
    for pid in ("glp1", "gratitude", "body_dna"):
        check(f"{pid} never in the device cache", pid not in cached["order"] and pid not in cached["hidden"], cached)
    check("non-private hidden kept in the cache", cached["hidden"] == ["mood", "diary"], cached)
    check("private modules come back at default places", out[5].index("glp1") == out[5].index("workouts") + 1, out[5])
    hook = (SRC / "hooks/useDashboardLayout.ts").read_text()
    check("the hook writes the device copy through cacheableLayout", "JSON.stringify(cacheableLayout(layout))" in hook)
    check("sign-out forgets the device copy", "'hh.dashboard-layout'" in (SRC / "lib/signOut.ts").read_text())


def test_dashboard_wiring():
    src = DASHBOARD.read_text()
    ids = re.findall(r"\{ id: '([a-z0-9_]+)'", LIB.read_text())
    check("lib lists the default order", ids == DEFAULT, ids)
    for i in ids:
        check(f"dashboard renders {i}", f"case '{i}':" in src)
    check("draws only shown modules, after load",
          "loaded && layout.order.filter(id => !layout.hidden.includes(id))" in src)
    check("dashboard links to the editor", 'to="/settings#dashboard"' in src)
    # The modules are drawn from the layout, not also hardcoded below it.
    body = src[src.index("export function Dashboard()"):]
    for comp in ("<FoodLogSection />", "<HabitsSection />", "<WorkoutsCard />", "<CaltrackSection />"):
        check(f"{comp} not hardcoded in the page body", comp not in body)


def test_settings_wiring():
    settings = (SRC / "pages/Settings.tsx").read_text()
    check("Settings → Dashboard carries the editor",
          re.search(r'id="dashboard"[^>]*>\s*<DashboardModulesSection />', settings) is not None)
    sec = SECTION.read_text()
    check("each row has a switch", "<Switch" in sec)
    check("move buttons are labeled", "`Move ${label} up`" in sec and "`Move ${label} down`" in sec)
    check("reset stores null", "save(null)" in sec)
    check("titled Cards", 'title="Cards"' in sec)
    check("rows only once the stored layout is here (never on a load error)",
          "{!editable ? (" in sec and "editable: !!prefs.data" in (SRC / "hooks/useDashboardLayout.ts").read_text())
    check("a failed save says so", "Couldn't save." in sec)


def test_diary_card_pins():
    """HUD-420. Source checks on the card, each for a bug that happened or
    that THEME.md rules out."""
    card = (SRC / "components/wiki/DiaryCard.tsx").read_text()
    outliner = (SRC / "components/wiki/Outliner.tsx").read_text()
    # /today's answer has no blocks; handed to the Outliner it seeds a new
    # empty line on every load (found in the HUD-420 screenshots).
    check("blocks come from the page query", "const page = useWikiPage(title)" in card
          and "const data = page.data\n" in card and "blocks={data.blocks}" in card, "")
    check("nothing from /today reaches the Outliner",
          "today.data.blocks" not in card and "today.data?.blocks" not in card
          and "page.data ?? today.data" not in card)
    check("the card never takes focus on load", "autoFocus={false}" in card)
    check("the Outliner focuses a seeded line only when asked",
          "if (autoFocus) setFocusId(b.id)" in outliner and "autoFocus = true" in outliner)
    check("a failed page load shows the error, not a spinner",
          "today.isError || page.isError" in card)
    check("today's note is keyed by the local day, so midnight moves it",
          "useWikiToday(useLocalDay())" in card
          and "day ? ['wiki-today', day] : ['wiki-today']" in (SRC / "hooks/useWiki.ts").read_text())


def _run():
    # Every test_* here, found rather than listed: a listed one was left out
    # once (HUD-420), and its checks never ran.
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    if failures:
        print(f"\nFAILED: {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
