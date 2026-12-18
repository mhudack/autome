#!/usr/bin/env python3
"""GLP-1 tracking, the frontend (HUD-140).

The card and page state, the dose arithmetic and warnings, the dates, the
prompts and the analytics exclusion are pure functions in
`src/lib/glp1.ts` and `src/lib/unrecordedPaths.ts`. This compiles both with
esbuild and runs the real functions under node, rather than reimplementing
them in Python and testing the copy. Then a few static checks over the
screens for the rules a function can't carry: no analytics on anything
GLP-1, no prompt on the dashboard, nothing GLP-1 drawn while it's off, and
the fixed wording.

`python frontend/test_glp1.py`.
"""

import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def read(rel):
    return (SRC / rel).read_text()


def strip_comments(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", src)


TODAY = "2026-10-11"

OZEMPIC = {"id": "ozempic_inj", "label": "Ozempic injection", "generic": "semaglutide",
           "brands": ["Ozempic"], "route": "injection", "routes": ["injection"],
           "schedule": "weekly", "steps_mg": [0.25, 0.5, 1, 2], "max_mg": 2,
           "max_mg_by_route": {"injection": 2}, "compounded": False, "custom_name": False}
COMP_SEMA = {"id": "compounded_semaglutide", "label": "Compounded semaglutide",
             "generic": "semaglutide", "brands": [], "route": None,
             "routes": ["injection", "oral"], "schedule": None, "steps_mg": [],
             "max_mg": None, "max_mg_by_route": {"injection": 7.2, "oral": 25},
             "compounded": True, "custom_name": False}
OTHER = {"id": "other", "label": "Other / investigational", "generic": None, "brands": [],
         "route": None, "routes": ["injection", "oral"], "schedule": None, "steps_mg": [],
         "max_mg": None, "max_mg_by_route": {}, "compounded": False, "custom_name": True}
MOUNJARO = {"id": "mounjaro", "label": "Mounjaro", "generic": "tirzepatide",
            "brands": ["Mounjaro"], "route": "injection", "routes": ["injection"],
            "schedule": "weekly", "steps_mg": [2.5, 5, 7.5, 10, 12.5, 15], "max_mg": 15,
            "max_mg_by_route": {"injection": 15}, "compounded": False, "custom_name": False}

REG_OLD = {"id": 11, "drug_id": "ozempic_inj", "label": "Ozempic injection", "route": "injection",
           "dose_mg": 0.5, "schedule": "weekly", "weekday": 0,
           "started_on": "2026-08-01", "ended_on": "2026-08-31"}
REG_NEW = {"id": 12, "drug_id": "ozempic_inj", "label": "Ozempic injection", "route": "injection",
           "dose_mg": 1, "schedule": "weekly", "weekday": 0,
           "started_on": "2026-09-01", "ended_on": None}


def run(expr_cases, extra=None, extra_ctx=None):
    """Compile the two pure modules and evaluate each JS expression."""
    lib = (SRC / "lib" / "glp1.ts").read_text()
    paths = (SRC / "lib" / "unrecordedPaths.ts").read_text()
    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "mod.ts")
        with open(mod, "w") as fh:
            fh.write(lib)
            fh.write("\n")
            fh.write(paths)
            fh.write("\nconst ctx: any = JSON.parse(require('fs').readFileSync(process.argv[2], 'utf8'))\n")
            fh.write("const out: any = {}\n")
            for name, expr in expr_cases.items():
                fh.write(f"try {{ out[{json.dumps(name)}] = {expr} }} catch (e: any) {{ out[{json.dumps(name)}] = 'THREW ' + e.message }}\n")
            fh.write("console.log(JSON.stringify(out))\n")
        built = os.path.join(tmp, "mod.js")
        r = subprocess.run([str(ESBUILD), mod, "--bundle", "--platform=node", "--format=cjs",
                            f"--outfile={built}", "--log-level=error"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"esbuild failed: {r.stderr[-600:]}")
        ctx = {"OZ": OZEMPIC, "CS": COMP_SEMA, "OT": OTHER, "MJ": MOUNJARO,
               "OLD": REG_OLD, "NEW": REG_NEW, "TODAY": TODAY, **(extra or {}), **(extra_ctx or {})}
        ctx_file = os.path.join(tmp, "ctx.json")
        with open(ctx_file, "w") as fh:
            json.dump(ctx, fh)
        res = subprocess.run(["node", built, ctx_file], capture_output=True, text=True)
        if res.returncode != 0:
            raise AssertionError(f"node failed: {res.stderr[-600:]}")
        return json.loads(res.stdout)


def test_pure_functions():
    got = run({
        # Criterion 5: units need a concentration; 20 units at 2.5 mg/mL is 0.5 mg.
        "units_ok": "unitsToMg(20, 2.5)",
        "units_no_conc": "unitsToMg(20, null)",
        "units_over": "unitsToMg(101, 2.5)",
        "units_zero_conc": "unitsToMg(20, 0)",
        # Criterion 4: Ozempic 1.5 mg warns off-label, 3 mg warns over the maximum.
        "oz_1_5": "doseWarning(ctx.OZ, 'injection', 1.5)",
        "oz_3": "doseWarning(ctx.OZ, 'injection', 3)",
        "oz_1": "doseWarning(ctx.OZ, 'injection', 1)",
        "oz_0_25": "doseWarning(ctx.OZ, 'injection', 0.25)",
        "comp_inj_10": "doseWarning(ctx.CS, 'injection', 10)",
        "comp_inj_1_3": "doseWarning(ctx.CS, 'injection', 1.3)",
        "comp_oral_20": "doseWarning(ctx.CS, 'oral', 20)",
        "other_500": "doseWarning(ctx.OT, 'injection', 50)",
        "custom": "[isCustomDrug(ctx.OT), isCustomDrug(ctx.OZ)]",
        "steps_join": "doseWarning(ctx.MJ, 'injection', 3)",
        # Picker: brand and generic, any case.
        "match_brand": "matchesDrug(ctx.OZ, 'ozem')",
        "match_generic": "matchesDrug(ctx.MJ, 'TIRZ')",
        "match_none": "matchesDrug(ctx.MJ, 'semaglutide')",
        "match_other": "[matchesDrug(ctx.OT, 'retatrutide'), matchesDrug(ctx.OT, '')]",
        # The dose form files a dose under the regimen covering its date.
        "for_date": """[regimenForDate([ctx.OLD, ctx.NEW], 'ozempic_inj', '2026-08-15')?.id,
            regimenForDate([ctx.OLD, ctx.NEW], 'ozempic_inj', '2026-08-31')?.id,
            regimenForDate([ctx.OLD, ctx.NEW], 'ozempic_inj', '2026-09-01')?.id,
            regimenForDate([ctx.OLD, ctx.NEW], 'ozempic_inj', ctx.TODAY)?.id,
            regimenForDate([ctx.OLD, ctx.NEW], 'ozempic_inj', '2026-07-01'),
            regimenForDate([ctx.OLD, ctx.NEW], 'mounjaro', ctx.TODAY)]""",
        "series": """doseSeries([ctx.OLD, ctx.NEW, {...ctx.OLD, id: 30, drug_id: 'mounjaro', label: 'Mounjaro', started_on: '2026-01-01', ended_on: '2026-02-01'}]).map(r => r.id)""",
        "series_key": "[seriesKey({drug_id: 'other', custom_name: 'X'}), seriesKey({drug_id: 'mounjaro'})]",
        # Errors: the code's sentence, never the server's text.
        "errors": "[errorSentence('regimen_overlaps'), errorSentence('regimen_ended'), errorSentence('dose_before_start'), errorSentence('save_failed'), errorSentence('invalid_dose'), errorSentence(null)]",
        # Marker labels: side by half, collisions dropped.
        "placed": """placeMarkers([
            {date: '2026-01-02', label: '0.25 → 0.5 mg'},
            {date: '2026-01-03', label: '0.5 → 1 mg'},
            {date: '2026-01-09', label: '1 → 2 mg'},
            {date: '2026-02-01', label: 'not on the axis'}],
            Array.from({length: 10}, (_, i) => `2026-01-${String(i + 1).padStart(2, '0')}`))""",
        "fmt": "[formatMg(0.25), formatMg(1), formatMg(1.7), formatMg(7.2), formatMg(null)]",
        # Dates are strings: no zone can move them.
        "short": "[shortDate('2026-10-05', ctx.TODAY), shortDate('2027-01-02', ctx.TODAY)]",
        "due_today": "dueLabel({date: ctx.TODAY, due_today: true}, ctx.TODAY)",
        "due_today_flagless": "dueLabel({date: ctx.TODAY}, ctx.TODAY)",
        "due_later": "dueLabel({date: '2026-10-09', due_today: false}, ctx.TODAY)",
        "due_next_year": "dueLabel({date: '2027-01-02'}, ctx.TODAY)",
        "due_none": "dueLabel(null, ctx.TODAY)",
        "due_no_date": "dueLabel({date: null}, ctx.TODAY)",
        "last": "lastDoseLabel({local_date: '2026-10-02', dose_mg: 1, status: 'taken'}, ctx.TODAY)",
        "last_missed": "lastDoseLabel({local_date: '2026-10-02', dose_mg: 1, status: 'missed'}, ctx.TODAY)",
        "last_none": "lastDoseLabel(null, ctx.TODAY)",
        # The toggle is on only for exactly true.
        "enabled": "[isGlp1Enabled({'glp1.enabled': true}), isGlp1Enabled({'glp1.enabled': 'true'}), isGlp1Enabled({}), isGlp1Enabled(null)]",
        # Card / page state.
        "v_prefs_loading": "glp1View({enabled: undefined, status: 'success', regimens: [ctx.NEW], today: ctx.TODAY}).kind",
        "v_off": "glp1View({enabled: false, status: 'success', regimens: [ctx.NEW], today: ctx.TODAY}).kind",
        "v_404": "glp1View({enabled: true, status: 'not_found', today: ctx.TODAY}).kind",
        "v_pending": "glp1View({enabled: true, status: 'pending', today: ctx.TODAY}).kind",
        "v_error": "glp1View({enabled: true, status: 'error', today: ctx.TODAY}).kind",
        "v_empty": "glp1View({enabled: true, status: 'success', regimens: [], today: ctx.TODAY}).kind",
        "v_only_ended": "glp1View({enabled: true, status: 'success', regimens: [ctx.OLD], today: ctx.TODAY}).kind",
        "v_nulls": "glp1View({enabled: true, status: 'success', regimens: null, nextDoses: null, today: ctx.TODAY}).kind",
        "v_active": """glp1View({enabled: true, status: 'success', regimens: [ctx.OLD, ctx.NEW],
            nextDoses: [{regimen_id: 12, date: '2026-10-09', due_today: false,
                         last_dose: {local_date: '2026-10-02', dose_mg: 1, status: 'taken'}}],
            drugs: [ctx.OZ], today: ctx.TODAY})""",
        "headline": """(() => { const v: any = glp1View({enabled: true, status: 'success',
            regimens: [ctx.NEW, {...ctx.NEW, id: 40, drug_id: 'mounjaro', label: 'Mounjaro', dose_mg: 5}],
            nextDoses: [{regimen_id: 40, date: '2026-10-14'},
                        {regimen_id: 12, date: '2026-10-09', last_dose: {local_date: '2026-10-02', dose_mg: 1, status: 'taken'}}],
            drugs: [ctx.OZ, ctx.MJ], today: ctx.TODAY}); const h = cardHeadline(v.rows)!;
            return [h.row.figure, cardSubline(h, ctx.TODAY)] })()""",
        "figures": "[nextDoseFigure({date: ctx.TODAY}, ctx.TODAY), nextDoseFigure({date: '2026-10-12'}, ctx.TODAY), nextDoseFigure({date: '2027-01-02'}, ctx.TODAY), nextDoseFigure(null, ctx.TODAY)]",
        "frames": "[nextDoseFrame('2026-10-08', ctx.TODAY), nextDoseFrame(ctx.TODAY, ctx.TODAY), nextDoseFrame('2026-10-12', ctx.TODAY), nextDoseFrame(null, ctx.TODAY), nextDoseFigure({date: '2026-10-08'}, ctx.TODAY)]",
        "v_active_no_next": """glp1View({enabled: true, status: 'success', regimens: [ctx.NEW],
            nextDoses: [], drugs: [ctx.OZ], today: ctx.TODAY})""",
        # Prompts: the server says which; the text is fixed here. No C.
        "prompts": "promptLines([{id: 'E', until: '2026-11-02'}, {id: 'C'}, {id: 'A', text: 'something else'}])",
        "prompts_ids": "promptLines(['D'])",
        "prompts_junk": "[promptLines(null), promptLines('A'), promptLines([{}])]",
        "prompt_texts": "PROMPT_TEXT",
        "pregnancy": "PREGNANCY_LINE",
        # Gaps are null, never 0; a real 0 stays 0.
        "gaps": "[gap(0), gap(null), gap(undefined), gap('5'), gap(NaN), gap(2140)]",
        # The floor caption and grams.
        "floor": "floorCaption({g_per_kg: 1.2, grams: 91, weight_kg: 75.5, weighed_on: '2026-08-12', as_of: '2026-08-14', basis: '7_day_mean', adjusted: false, actual_weight_kg: 75.5}, ctx.TODAY)",
        "floor_adj": "floorCaption({g_per_kg: 1.2, grams: 99, weight_kg: 82.1, weighed_on: '2026-08-12', as_of: '2026-08-14', basis: '7_day_mean', adjusted: true, actual_weight_kg: 110.4}, ctx.TODAY)",
        "floor_none": "[floorCaption(null, ctx.TODAY), floorCaption({weight_kg: null}, ctx.TODAY)]",
        "floor_g": "[floorGrams({grams: 91, weight_kg: 75.5}), floorGrams({g_per_kg: 1.2, weight_kg: 75.5}), floorGrams(null)]",
        # Markers: a change is the server's label; a start names the medicine.
        "markers": """markerLabels([
            {date: '2026-08-01', regimen_id: 11, kind: 'start', label: '0.5 mg'},
            {date: '2026-09-01', regimen_id: 12, kind: 'change', label: '0.5 → 1 mg'},
            {date: '2026-09-02', regimen_id: 99, kind: 'start', label: null}],
            [ctx.OLD, ctx.NEW], [ctx.OZ])""",
        "sites": "[siteLabel('upper_arm_left'), siteLabel('abdomen_right'), siteLabel(null), siteLabel('elbow')]",
        "regimen_title_other": "regimenTitle({id: 1, drug_id: 'other', custom_name: 'Retatrutide', route: 'injection', dose_mg: 4, schedule: 'weekly', started_on: '2026-10-01'}, [ctx.OT])",
        "sorted": """sortDoses([
            {id: 1, regimen_id: 12, status: 'taken', local_date: '2026-10-02', taken_at: '2026-10-02T08:00:00Z'},
            {id: 2, regimen_id: 12, status: 'missed', local_date: '2026-10-09', taken_at: null},
            {id: 3, regimen_id: 12, status: 'taken', local_date: '2026-10-02', taken_at: '2026-10-02T20:00:00Z'}]).map(d => d.id)""",
        # Analytics: /glp1 is never recorded.
        "unrecorded": """[isUnrecordedPath('/glp1'), isUnrecordedPath('/glp1/'), isUnrecordedPath('/GLP1'),
            isUnrecordedPath('/glp1/anything'), isUnrecordedPath('https://example.com/glp1?x=1'),
            isUnrecordedPath('capacitor://localhost/glp1'), isUnrecordedPath('/glp1#doses')]""",
        "recorded": """[isUnrecordedPath('/'), isUnrecordedPath('/food'), isUnrecordedPath('/glp1x'),
            isUnrecordedPath('https://example.com/'), isUnrecordedPath(null), isUnrecordedPath(42)]""",
    })

    print("\ntest_units_to_mg")
    check("20 units at 2.5 mg/mL is 0.5 mg", got["units_ok"] == 0.5, got["units_ok"])
    check("no concentration, no mg", got["units_no_conc"] is None)
    check("over 100 units, no mg", got["units_over"] is None)
    check("a zero concentration, no mg", got["units_zero_conc"] is None)

    print("\ntest_dose_warnings")
    check("Ozempic 1.5 mg: off-label, exact words",
          got["oz_1_5"] == "Not a labeled step for Ozempic injection (0.25, 0.5, 1, 2 mg).", got["oz_1_5"])
    check("Ozempic 3 mg: the maximum only, exact words",
          got["oz_3"] == "Above the labeled maximum for Ozempic injection (2 mg).", got["oz_3"])
    check("a labeled step has no warning", got["oz_1"] is None and got["oz_0_25"] is None)
    check("compounded injection over 7.2 mg warns",
          got["comp_inj_10"] == "Above the labeled maximum for Compounded semaglutide (7.2 mg).", got["comp_inj_10"])
    check("compounded is never off-step", got["comp_inj_1_3"] is None)
    check("compounded oral uses the oral maximum (25)", got["comp_oral_20"] is None)
    check("other is never warned", got["other_500"] is None)
    check("other is the custom drug", got["custom"] == [True, False])
    check("steps print as labeled", got["steps_join"] ==
          "Not a labeled step for Mounjaro (2.5, 5, 7.5, 10, 12.5, 15 mg).", got["steps_join"])

    print("\ntest_picker_and_numbers")
    check("brand, any case", got["match_brand"] is True)
    check("generic, any case", got["match_generic"] is True)
    check("a different molecule doesn't match", got["match_none"] is False)
    check("Other always stays in the list", got["match_other"] == [True, True])

    print("\ntest_dose_goes_to_the_regimen_covering_its_date")
    check("old dose, last day of old, first day of new, today; none before; none for another drug",
          got["for_date"] == [11, 11, 12, 12, None, None], got["for_date"])
    check("one choice per medicine, open first", got["series"] == [12, 30], got["series"])
    check("other is keyed by its name", got["series_key"] == ["other:X", "mounjaro"], got["series_key"])

    print("\ntest_error_sentences")
    check("each code its sentence; anything else the generic one", got["errors"] == [
        "This medicine already has a dose from that date. Choose a later date.",
        "That dose had ended by this date.",
        "That date is before this dose started.",
        "Couldn't save. Try again.",
        "Couldn't save. Try again.",
        "Couldn't save. Try again."], got["errors"])

    print("\ntest_marker_labels")
    placed = got["placed"]
    check("off-axis markers dropped", len(placed) == 3, placed)
    check("left half: label to the right", placed and placed[0]["side"] == "right" and placed[0]["labeled"], placed)
    check("a label that would overlap is dropped", len(placed) > 1 and placed[1]["labeled"] is False, placed)
    check("right half: label to the left, kept", len(placed) > 2 and placed[2]["side"] == "left" and placed[2]["labeled"], placed)
    check("mg prints without trailing zeros", got["fmt"] == ["0.25", "1", "1.7", "7.2", "--"], got["fmt"])

    print("\ntest_dates_and_card_copy")
    check("en-US short dates, year only when it differs",
          got["short"] == ["Oct 5", "Jan 2, 2027"], got["short"])
    check("Due today", got["due_today"] == "Due today" and got["due_today_flagless"] == "Due today")
    check("Due Oct 9", got["due_later"] == "Due Oct 9", got["due_later"])
    check("another year carries it", got["due_next_year"] == "Due Jan 2, 2027", got["due_next_year"])
    check("no next dose, no line", got["due_none"] is None and got["due_no_date"] is None)
    check("Last dose Oct 2, 1 mg", got["last"] == "Last dose Oct 2, 1 mg", got["last"])
    check("a missed dose has no amount", got["last_missed"] == "Missed Oct 2", got["last_missed"])
    check("no last dose, no line", got["last_none"] is None)

    print("\ntest_card_state")
    check("only exactly true is on", got["enabled"] == [True, False, False, False], got["enabled"])
    check("preferences loading: hidden, no flash", got["v_prefs_loading"] == "hidden")
    check("off: hidden", got["v_off"] == "hidden")
    check("a confirmed 404: hidden", got["v_404"] == "hidden")
    check("loading", got["v_pending"] == "loading")
    check("a failure is an error, not absence", got["v_error"] == "error")
    check("no medicine: empty", got["v_empty"] == "empty")
    check("only ended regimens: empty", got["v_only_ended"] == "empty")
    check("null lists: empty, no crash", got["v_nulls"] == "empty", got["v_nulls"])
    active = got["v_active"]
    check("active, one row for the open regimen",
          active.get("kind") == "active" and len(active.get("rows", [])) == 1, active)
    row = (active.get("rows") or [{}])[0]
    check("row copy", row == {"regimenId": 12, "title": "Ozempic injection 1 mg",
                              "nextDate": "2026-10-09", "figure": "Fri, Oct 9",
                              "next": "Due Oct 9", "last": "Last dose Oct 2, 1 mg",
                              "lastDate": "2026-10-02"}, row)
    check("one headline: the earliest next dose; one subline",
          got["headline"] == ["Fri, Oct 9", "Ozempic injection 1 mg · last Oct 2 · +1 more"], got["headline"])
    check("a passed date reads 'Due · Thu, Oct 8'; otherwise 'Next dose'",
          got["frames"] == ["Due", "Next dose", "Next dose", "Next dose", "Thu, Oct 8"], got["frames"])
    check("headline figure: Today, or weekday and date",
          got["figures"] == ["Today", "Mon, Oct 12", "Sat, Jan 2, 2027", None], got["figures"])
    nn = (got["v_active_no_next"].get("rows") or [{}])[0]
    check("no next dose from the server: none invented", nn.get("next") is None and nn.get("figure") is None and nn.get("last") is None, nn)

    print("\ntest_prompts")
    texts = got["prompt_texts"]
    check("A word for word", texts["A"] == "Severe abdominal pain can be serious. Contact a clinician promptly.")
    check("B word for word", texts["B"] == "Vomiting or being unable to keep fluids down can be serious. Contact a clinician promptly.")
    check("D word for word (pre-build wording)", texts["D"] ==
          "Insulin or a sulfonylurea taken with a GLP-1 medicine can raise the chance of low blood sugar. Talk to your prescriber.")
    check("E word for word", texts["E"] ==
          "Tell the team doing your procedure that you take a GLP-1 medicine. It slows stomach emptying, which matters for sedation.")
    check("there is no prompt C", "C" not in texts)
    check("fixed order, unknown ids dropped, the app's own text",
          got["prompts"] == [texts["A"], texts["E"]], got["prompts"])
    check("bare ids work too", got["prompts_ids"] == [texts["D"]])
    check("junk is no prompt", got["prompts_junk"] == [[], [], []])
    check("pregnancy line word for word",
          got["pregnancy"] == "If you're pregnant or trying to conceive, talk to your prescriber about this medicine.")

    print("\ntest_gaps_and_floor")
    check("no data is null, a real 0 is 0", got["gaps"] == [0, None, None, None, None, 2140], got["gaps"])
    check("floor caption", got["floor"] == "1.2 g/kg at 75.5 kg, 7-day mean to Aug 14", got["floor"])
    check("adjusted weight is named",
          got["floor_adj"] == "1.2 g/kg at 82.1 kg adjusted, 7-day mean to Aug 14", got["floor_adj"])
    check("no weigh-in, no caption", got["floor_none"] == [None, None])
    check("floor grams: the server's, else 1.2 × weight, else none", got["floor_g"] == [91, 91, None], got["floor_g"])

    print("\ntest_markers_sites_history")
    check("start names the medicine; change is the server's label; empty dropped",
          got["markers"] == [{"date": "2026-08-01", "label": "Ozempic injection 0.5 mg"},
                             {"date": "2026-09-01", "label": "0.5 → 1 mg"}], got["markers"])
    check("site labels", got["sites"] == ["Upper arm, left", "Abdomen, right", "--", "elbow"], got["sites"])
    check("other shows its typed name", got["regimen_title_other"] == "Retatrutide 4 mg", got["regimen_title_other"])
    check("history newest first, then by time", got["sorted"] == [2, 3, 1], got["sorted"])

    print("\ntest_unrecorded_paths")
    check("every form of /glp1 is unrecorded", got["unrecorded"] == [True] * 7, got["unrecorded"])
    check("nothing else is", got["recorded"] == [False] * 6, got["recorded"])


GLP1_FILES = [
    "lib/glp1.ts", "hooks/useGlp1.ts", "pages/Glp1.tsx",
    "components/glp1/Glp1Card.tsx", "components/glp1/Glp1Forms.tsx",
    "components/glp1/Glp1Charts.tsx", "components/glp1/Glp1Levels.tsx", "components/settings/Glp1Section.tsx",
]


def test_hud145_pure_functions():
    dates = ["2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04"]
    got = run({
        "bands": "symptomBands(ctx.SYM, ctx.DATES)",
        "bands_junk": "[symptomBands(null, ctx.DATES), symptomBands([{date: '2026-10-01', symptom: 'nausea', severity: 4}, {date: '2026-10-01', symptom: 'hiccups', severity: 2}, {date: '2026-09-01', symptom: 'nausea', severity: 2}, {date: '2026-10-01', symptom: 'nausea', severity: '2'}], ctx.DATES)]",
        "headline": "periodHeadline({weight_change_kg: -3.1, weight_days: 35, fat_share_pct: 72})",
        "headline_no_fat": "periodHeadline({weight_change_kg: -3.1, weight_days: 35, fat_share_pct: null})",
        "headline_gain": "periodHeadline({weight_change_kg: 0.4, weight_days: 1})",
        "headline_none": "[periodHeadline({weight_change_kg: null, weight_days: 35}), periodHeadline({weight_change_kg: -1, weight_days: null}), periodHeadline(null), periodHeadline({})]",
        "headline_src": "[headlineSource('withings'), headlineSource(null), headlineSource('other')]",
        "hrv_src": "[hrvSourceLabel('oura'), hrvSourceLabel('apple_health'), hrvSourceLabel(null), hrvSourceLabel('fitbit')]",
        "band_none": "cardWeightBand([{date: 'a', weight_kg: null}, {date: 'b'}]).state",
        "band_empty": "cardWeightBand(null)",
        "band_one": "cardWeightBand([{date: 'a', weight_kg: null}, {date: 'b', weight_kg: 75.5}, {date: 'c', weight_kg: null}])",
        "band_many": "cardWeightBand([{date: 'a', weight_kg: 97}, {date: 'b', weight_kg: 96.8}, {date: 'c', weight_kg: null}, {date: 'd', weight_kg: 96.5}])",
    }, extra={"SYM": [
        {"date": "2026-10-01", "symptom": "nausea", "severity": 2},
        {"date": "2026-10-03", "symptom": "nausea", "severity": 0},
        {"date": "2026-10-02", "symptom": "fatigue", "severity": 3},
    ], "DATES": dates})

    print("\ntest_symptom_bands")
    b = got["bands"]
    check("one band per symptom with entries, in the form's order; none for the rest",
          [x["id"] for x in b] == ["nausea", "fatigue"], b)
    check("a day with no entry is null, never 0; a logged None stays 0",
          b[0]["values"] == [2, None, 0, None] and b[1]["values"] == [None, 3, None, None], b)
    check("unknown symptoms, out-of-range days and bad severities draw nothing",
          got["bands_junk"] == [[], []], got["bands_junk"])

    print("\ntest_period_headline")
    check("headline with fat share", got["headline"] == "−3.1 kg over 35 days · 72% fat mass", got["headline"])
    check("no body fat at an end: share omitted", got["headline_no_fat"] == "−3.1 kg over 35 days", got["headline_no_fat"])
    check("a gain is signed, one day singular", got["headline_gain"] == "+0.4 kg over 1 day", got["headline_gain"])
    check("no change from the server: no headline", got["headline_none"] == [None, None, None, None], got["headline_none"])
    check("the source caption", got["headline_src"] == ["Withings, 7-day means", None, None], got["headline_src"])

    print("\ntest_hrv_source")
    check("HRV source named; unknown is unnamed", got["hrv_src"] == ["Oura", "Apple Health", None, None], got["hrv_src"])

    print("\ntest_card_band_states")
    check("zero weigh-ins: no band", got["band_none"] == "none" and got["band_empty"]["state"] == "none", got["band_empty"])
    one = got["band_one"]
    check("one point: a dot (lone), not an invisible line",
          one["state"] == "one" and [r["lone"] for r in one["rows"]] == [None, 75.5, None], one)
    many = got["band_many"]
    check("many: a line, gaps kept as null, an isolated point gets a dot",
          many["state"] == "many" and [r["weight"] for r in many["rows"]] == [97, 96.8, None, 96.5]
          and [r["lone"] for r in many["rows"]] == [None, None, None, 96.5], many)


def test_no_analytics_on_anything_glp1():
    print("\ntest_no_analytics_on_anything_glp1")
    for rel in GLP1_FILES:
        code = strip_comments(read(rel))
        check(f"{rel}: no analytics import", "lib/analytics" not in code and "posthog" not in code.lower())
        check(f"{rel}: no track(", not re.search(r"\btrack\s*\(", code))
        # EmptyState sends `empty_state_action` with the page's route.
        check(f"{rel}: no <EmptyState> (it sends an event naming the page)", "<EmptyState" not in code)
    an = strip_comments(read("lib/analytics.ts"))
    tp = an[an.index("export function trackPageview"):]
    tp = tp[:tp.index("\n}\n")]
    check("trackPageview skips unrecorded paths", "if (isUnrecordedPath(pathname)) return" in tp)
    sc = an[an.index("function scrub("):]
    sc = sc[:sc.index("\n}\n")]
    check("scrub drops any event on an unrecorded page",
          "isUnrecordedPath(p.$current_url)" in sc and "return null" in sc)
    check("scrub strips it from referrers and person properties",
          "$referrer" in sc and "$set_once" in sc)


def test_off_means_absent():
    print("\ntest_off_means_absent")
    layout = strip_comments(read("components/layout/Layout.tsx"))
    check("nav item only when enabled",
          "useGlp1Enabled() === true" in layout and "glp1On ? [...baseDaily, glp1Item] : baseDaily" in layout)
    check("both menus use the gated list",
          'items={visibleDaily}' in layout and "visibleDaily.map(" in layout and "dailyItems.map(" not in layout)
    page = strip_comments(read("pages/Glp1.tsx"))
    check("the page redirects home when off or 404",
          '<Navigate to="/" replace />' in page and "enabled === false" in page and "state.data === null" in page)
    card = strip_comments(read("components/glp1/Glp1Card.tsx"))
    check("the card draws nothing when hidden", "if (view.kind === 'hidden') return null" in card)
    hook = strip_comments(read("hooks/useGlp1.ts"))
    check("queries run only when enabled", hook.count("enabled: enabled === true") >= 3)
    check("only a 404 is absence", "e.status === 404" in hook)
    hook_enabled = strip_comments(read("hooks/useGlp1Enabled.ts"))
    check("unreadable preferences count as off", "if (prefs.isError) return false" in hook_enabled)
    dash = strip_comments(read("pages/Dashboard.tsx"))
    check("dashboard renders the card", "<Glp1Card />" in dash)
    # The order is each person's since HUD-413; by default the card still
    # sits directly below Workouts (HUD-135), in the registry's order.
    check("dashboard renders the card for its module id", "case 'glp1': return <Glp1Card />" in dash)
    ids = re.findall(r"\{ id: '([a-z0-9_]+)'", read("lib/dashboardLayout.ts"))
    check("card sits directly below the Workouts card by default",
          "workouts" in ids and ids[ids.index("workouts") + 1 : ids.index("workouts") + 2] == ["glp1"], ids)


def test_no_prompt_outside_the_page():
    print("\ntest_no_prompt_outside_the_page")
    for rel in ["components/glp1/Glp1Card.tsx", "pages/Dashboard.tsx", "components/settings/Glp1Section.tsx"]:
        code = strip_comments(read(rel))
        check(f"{rel}: no prompt text", "PROMPT_TEXT" not in code and "promptLines" not in code and ".prompts" not in code)
    page = strip_comments(read("pages/Glp1.tsx"))
    check("the page shows prompts", "promptLines(data.prompts)" in page)
    check("the page shows the fixed pregnancy line", "{PREGNANCY_LINE}" in page)
    check("no pregnancy switch", "Pregnant or trying to conceive" not in page)


def test_charts_carry_no_verdict():
    print("\ntest_charts_carry_no_verdict")
    charts = strip_comments(read("components/glp1/Glp1Charts.tsx"))
    for bad in ["GOOD", "goalTone", "green", "rangeRule", "BAD"]:
        check(f"charts: no {bad}", not re.search(rf"\b{bad}\b", charts))
    for bad in ["lost", "results", "before", "after", "per mg", "kg/mg", "%  lost"]:
        check(f"charts: no '{bad}' copy", bad not in charts.lower().replace("isanimationactive", ""))
    check("lines break at gaps", "connectNulls={false}" in charts and "connectNulls\n" not in charts)
    check("provenance caption word for word", "Withings smart-scale bioimpedance (BIA), 7-day mean;" in charts and "Fat mass = weight × body fat %." in charts)
    check("floor drawn per day as a neutral dashed line that breaks at gaps",
          'dataKey="floor" stroke={REFERENCE} strokeDasharray="4 3"' in charts and "floor: gap(d.floor_g)" in charts
          and "ReferenceLine y=" not in charts)
    check("fat mass and fat-free mass in separate bands",
          'title="Fat mass"' in charts and 'title="Fat-free mass"' in charts and "yAxisId" not in charts.replace("yAxisId?: string", "").replace("{ yAxisId }", "").replace("yAxisId ?", ""))
    check("period average says over how many days", "over {n(p.days_averaged)}" in charts)
    # HUD-145
    check("side effects: one band per symptom from symptomBands, opacity not color",
          "symptomBands(series.symptoms" in charts and "SEVERITY_OPACITY[sev]" in charts
          and "<SeverityBar" in charts)
    sev = charts[charts.index("function SeverityBar"):charts.index("interface SymptomRow")]
    check("side effects: no track behind a symptom (a blank day is blank)",
          "background=" not in charts[charts.index("bands.map("):charts.index("{hasBody && (")]
          and "sev == null" in sev and "return null" in sev)
    check("side effects: dose rules and injection ticks on every band",
          "markerLines(markers, ink2, first)" in charts and 'dataKey="injTop"' in charts)
    check("HRV band beside RHR, source named in its label, gaps not joined",
          'title="HRV"' in charts and "hrvSourceLabel(series.hrvSource)" in charts
          and 'dataKey="hrv"' in charts and 'title="Resting heart rate"' in charts)
    heart = charts[charts.index('title="HRV"'):]
    heart = heart[:heart.index("</Band>")]
    check("HRV: an overlay only, no statistic", not re.search(r"mean|average|avg|median|trend|change", heart, re.I)
          and "connectNulls={false}" in heart)
    check("period headline and its provenance", "periodHeadline(p, change)" in charts and "headlineSource(p.body_source)" in charts)


def test_fixed_copy():
    print("\ntest_fixed_copy")
    settings = read("components/settings/Glp1Section.tsx")
    for s in ['title="GLP-1 tracking"', 'desc="Log GLP-1 doses, sites and side effects."',
              "Doses, side effects and the medical context you add are stored with your health data.",
              "Delete GLP-1 data", "Delete all GLP-1 doses, medicines and side effects?"]:
        check(f"settings: {s[:50]}", s in settings)
    check("settings: no browser confirm()", "confirm(" not in strip_comments(settings).replace("setConfirming(", ""))
    forms = read("components/glp1/Glp1Forms.tsx")
    for s in ["Units (U-100 syringe)", "Concentration (mg/mL)", "Log dose", "Add medicine"]:
        check(f"forms: {s}", s in forms)
    check("forms: computed mg shown as '= x mg'", "= {formatMg(mg)} mg" in forms)
    card = read("components/glp1/Glp1Card.tsx")
    page_src = read("pages/Glp1.tsx")
    for s in ["No medicine added.", 'label="Set up GLP-1"', "Next dose", 'label="Log dose"']:
        check(f"card: {s}", s in card)
    code = strip_comments(card)
    check("card: adding is the header +, no worded pill, no slab, no EmptyState",
          "ACTION_PILL_CLS" not in code and "MetricSlab" not in code and "<EmptyState" not in code
          and '<CardAddButton label="Log dose"' in code)
    check("card: the + is the shared CardAddButton, not a copy",
          "from '../common/CardAddButton'" in code and 'd="M12 4v16m8-8H4"' not in code)
    check("card: the frame is computed, never 'overdue' or 'missed'",
          "nextDoseFrame(h.row.nextDate, today)" in code and not re.search(r"overdue|missed", code, re.I))
    check("card: loading matches the loaded height on phones", "h-12 sm:h-[52px]" in code)
    check("card: one headline figure at the card size",
          code.count("text-xl sm:text-2xl font-bold") == 1)
    check("card: the medicine line stays, one weight band under it (HUD-145)",
          "cardSubline(h, today)" in code and code.index("cardSubline(h, today)") < code.index("<WeightBand series")
          and "<WeightBand" in code and "cardWeightBand(series.days)" in code
          and "if (band.state === 'none') return null" in code)
    check("card: the band is a panelKit Band with the dose rules, no color",
          "<Band title=\"Weight\"" in code and "strokeDasharray=\"3 3\"" in code
          and not re.search(r"\b(GOOD|BAD|goalTone|green)\b", code))
    check("card: the band shares the page's 90-day query", "CARD_SERIES_DAYS = 90" in code
          and "useState<number>(90)" in page_src)
    page = read("pages/Glp1.tsx")
    check("page: buttons that open the form say New", ">Add medicine<" not in page and page.count(">New medicine<") == 2)
    check("forms: the submit keeps Add medicine", "'Add medicine'" in forms)
    check("forms: errors keyed on the code, not the server's text",
          "errorSentence(" in forms and ".detail" not in strip_comments(forms))
    lib = read("lib/glp1.ts")
    check("about line word for word", "GLP-1 tracking records what you log. It isn't medical advice." in lib)
    for rel in GLP1_FILES:
        code = read(rel)
        check(f"{rel}: en-US only", "en-GB" not in code and not re.search(r"colour|labelled|behaviour", code, re.I))
    theme = (ROOT.parent / "THEME.md").read_text()
    glp = theme[theme.index("## GLP-1 tracking"):]
    check("THEME.md GLP-1 section: US spelling", not re.search(r"colour|labelled", glp, re.I))


def test_hud147_level_curve():
    pts = [{"t": "2026-10-14T00:00:00+00:00", "pct": 50.0, "low": 35.0, "high": 65.0},
           {"t": "2026-10-14T06:00:00+00:00", "pct": None, "low": None, "high": None}]
    c1 = {"drug_id": "a", "dose_days": ["2026-10-01"]}
    c2 = {"drug_id": "b", "dose_days": ["2026-10-08"]}
    got = run({
        "caption": "levelCaption({half_life: 'about 1 week'})",
        "tag": "[levelTag({strength_unverified: true}), levelTag({strength_unverified: false})]",
        "rows": "levelRows(ctx.PTS)",
        "phase": "[stripPhase({days_since: 0, schedule: 'daily'}), stripPhase({days_since: 1, schedule: 'daily'}), stripPhase({days_since: 5, schedule: 'weekly'})]",
        "card": "cardCurve([ctx.C1, ctx.C2])?.drug_id",
        "card_none": "cardCurve([])",
    }, extra_ctx={"PTS": pts, "C1": c1, "C2": c2})
    print("\ntest_hud147_level_curve")
    check("caption is the fixed label with the drug's half-life",
          got["caption"] == "Estimated from label half-life · not measured · half-life about 1 week", got["caption"])
    check("compounded is tagged, others are not", got["tag"] == ["Strength not verified", None], got["tag"])
    check("a gap stays a gap in line and band, never 0",
          got["rows"][1]["pct"] is None and got["rows"][1]["band"] is None and got["rows"][0]["band"] == [35, 65], got["rows"])
    check("strip phase words", got["phase"] == ["Dose today", "1 day since the last dose", "5 days since the last dose"], got["phase"])
    check("the card shows the drug dosed most recently", got["card"] == "b" and got["card_none"] is None, got["card"])
    lv = strip_comments(read("components/glp1/Glp1Levels.tsx"))
    check("curve: dashed ink line, no hue, no ng/mL, no projection",
          'strokeDasharray="4 3"' in lv and not re.search(r"\b(GOOD|OK|BAD|ALERT|goalTone|green|red-)\b", lv)
          and "ng/mL" not in lv and "ReferenceArea" not in lv)
    check("curve stops at the server's last point (domain is the data)", "domain={[first, last]}" in lv)
    check("the page shows the missed-dose rule under the curve", "curve.missed_dose" in lv)
    card = strip_comments(read("components/glp1/Glp1Card.tsx"))
    check("card: the level band is compact and uses the shared query hook", "compact" in card and "useGlp1Levels" in card)


def test_hud150_labs_weeks_and_sites():
    print("\ntest_hud150_labs_weeks_and_sites")
    def lab(cid, date, v, unit="mg/dL", lo=70, hi=99, cmp=None):
        return {"canonical_id": cid, "name": cid.upper(), "date": date, "value": v, "unit": unit,
                "reference_low": lo, "reference_high": hi, "range_comparator": cmp}
    labs = [lab("glucose", "2026-09-01", 5.0, "mmol/L", 3.9, 5.5), lab("glucose", "2026-09-10", 92),
            lab("glucose", "2026-09-20", 95, hi=100), lab("glucose", "2026-01-01", 99),
            lab("alt", "2026-09-05", 22, "U/L", None, 40, "<="),
            lab("hba1c", "2026-09-05", 5.4, "%", 4, 5.6),
            lab("ldl_cholesterol", "2026-09-05", None, "mg/dL")]
    days = [f"2026-09-{d:02d}" for d in range(1, 16)]
    vals = [60.0, None, 60.0, None, 60.0, None, None] + [None, None, None, 61.0, None, None, None] + [62.0]
    doses = [
        {"site": "abdomen_left", "local_date": "2026-10-11", "status": "taken"},
        {"site": "thigh_right", "local_date": "2026-09-13", "status": "late"},
        {"site": "thigh_left", "local_date": "2026-10-04", "status": "missed"},
        {"site": "abdomen", "local_date": "2026-10-01", "status": "taken"},
        {"site": None, "local_date": "2026-10-02", "status": "taken"},
    ]
    got = run({
        "labs": "labCharts(ctx.LABS, '2026-09-01', '2026-09-30')",
        "weeks": "weeklyMeans(ctx.DAYS, ctx.VALS)",
        "weeks_none": "weeklyMeans(ctx.DAYS, ctx.DAYS.map(() => null))",
        "sites": "siteMap(ctx.DOSES, ctx.TODAY)",
        "spots": "SITES.every(s => !!SITE_SPOTS[s]) && SITES.filter(s => s.endsWith('_left')).every(s => SITE_SPOTS[s].x > SITE_SPOTS[s.replace('_left', '_right')].x)",
    }, extra_ctx={"LABS": labs, "DAYS": days, "VALS": vals, "DOSES": doses})
    by = {c["id"]: c for c in got["labs"]}
    check("HbA1c is not a chart; LDL with no value and a result outside the window are left out",
          sorted(by) == ["alt", "glucose"], sorted(by))
    g = by["glucose"]
    check("mixed units: only the newest result's unit is drawn, and the rest is counted",
          [p["value"] for p in g["points"]] == [92, 95] and g["unit"] == "mg/dL" and g["otherUnit"] == 1, g)
    check("ranges that differ between results draw no band", g["rangesDiffer"] is True, g)
    check("a null lower bound stays null and the comparator is kept",
          by["alt"]["low"] is None and by["alt"]["high"] == 40 and by["alt"]["comparator"] == "<="
          and by["alt"]["rangesDiffer"] is False and len(by["alt"]["points"]) == 1, by["alt"])
    w = got["weeks"]
    check("weeks: blocks of seven from the first day; under four readings is a gap",
          w[0] == 60 and w[7] is None and w[14] is None and sum(x is not None for x in w) == 1, w)
    check("weeks: a single weigh-in is no week", w[7] is None and w[14] is None)
    check("weeks: no readings, no points", all(x is None for x in got["weeks_none"]))
    s = got["sites"]
    check("sites: taken and late are dots, newest first; missed and no-site are not",
          [d["site"] for d in s["dots"]] == ["abdomen_left", "thigh_right"], s["dots"])
    check("sites: a site the map doesn't know is listed, not dropped",
          s["unmapped"] == [{"site": "abdomen", "date": "2026-10-01"}], s["unmapped"])
    check("sites: today is solid; 28 days is half; the floor holds",
          s["dots"][0]["opacity"] == 1 and abs(s["dots"][1]["opacity"] - (1 - 28 / 56)) < 1e-9, s["dots"])
    check("sites: every site has a spot, and the person's left is the viewer's right", got["spots"] is True)
    sites = strip_comments(read("components/glp1/Glp1Sites.tsx"))
    check("sites: nothing is ranked, counted or marked next",
          not re.search(r"\b(next|least|recommend|suggest\w*|count|rank\w*)\b", sites, re.I))


DOSES = (0.25, 0.5, 0.8, 1, 1.5, 1.7, 1.8, 2, 2.4, 3, 4, 4.5, 5, 7, 7.2, 8, 9, 10, 14, 15, 17.2,
         17.5, 20, 25, 30, 50, 60)


def test_warnings_match_the_server_in_every_region():
    """HUD-146: the form's warning is the server's, word for word, for every
    product in every region, from the catalog JSON the server sends."""
    sys.path.insert(0, str(ROOT.parent))
    from backend.services.glp1 import catalog as C
    cases, want = [], {}
    cat = {}
    for region in C.REGIONS:
        cat[region] = {d.id: C.as_json(d, region) for d in C.DRUGS}
        for d in C.DRUGS:
            for route in d.routes:
                for mg in DOSES:
                    key = f"{region}|{d.id}|{route}|{mg}"
                    w = C.warnings(d.id, route, mg, region)
                    want[key] = w[0]["message"] if w else None
                    cases.append([key, region, d.id, route, mg])
    got = run({"all": """(() => { const o: any = {};
        for (const [k, reg, id, route, mg] of ctx.CASES) o[k] = doseWarning(ctx.CAT[reg][id], route, mg);
        return o })()""",
               "eu_ryb_50": "doseWarning(ctx.CAT.EU.ozempic_tab, 'oral', 50)",
               "uk_ryb_14": "doseWarning(ctx.CAT.UK.ozempic_tab, 'oral', 14)",
               "uk_zep_tag": "[pickerLabel(ctx.CAT.UK.zepbound), ctx.CAT.UK.zepbound.region_tag]",
               "uk_ryb_label": "pickerLabel(ctx.CAT.UK.ozempic_tab)",
               "diavic": "matchesDrug(ctx.CAT.US.victoza, 'diavic')",
               "regions": "[GLP1_REGIONS, isGlp1Region('UK'), isGlp1Region('uk'), isGlp1Region(null), GLP1_REGION_KEY]"},
              {"CAT": cat, "CASES": cases})
    diff = [k for k in want if got["all"].get(k) != want[k]]
    check(f"doseWarning == the server's warnings ({len(want)} cases)", not diff,
          [(k, got["all"].get(k), want[k]) for k in diff[:3]])
    check("EU Rybelsus 50 mg: no warning", got["eu_ryb_50"] is None, got["eu_ryb_50"])
    check("UK Rybelsus 14 mg: above the UK maximum",
          got["uk_ryb_14"] == "Above the UK labeled maximum for Rybelsus (1.5 mg start): 9 mg.", got["uk_ryb_14"])
    check("UK Zepbound: selectable, tagged", got["uk_zep_tag"] == ["Zepbound", "Not authorized in the UK"], got["uk_zep_tag"])
    check("UK Ozempic tablets are named Rybelsus", got["uk_ryb_label"] == "Rybelsus (1.5 mg start)")
    check("the picker finds UK generics", got["diavic"] is True)
    check("regions", got["regions"] == [["US", "UK", "EU"], True, False, False, "glp1.region"], got["regions"])


def test_region_selector():
    src = strip_comments(read("components/settings/Glp1Section.tsx"))
    check("Settings: a region selector writing glp1.region",
          "useSetGlp1Region" in src and "GLP1_REGIONS.map" in src and 'role="radiogroup"' in src)
    hook = read("hooks/useGlp1.ts")
    check("changing region refetches every GLP-1 query",
          re.search(r"useSetGlp1Region[\s\S]*?invalidateQueries\(\{ queryKey: \['glp1'\] \}\)", hook) is not None)
    page = strip_comments(read("pages/Glp1.tsx"))
    check("the page shows the regimen's missed-dose rule", "r.missed_dose" in page)


def test_hud452_dose_grid():
    print("\ntest_hud452_dose_grid")
    grid = {"days": 7, "min_n": 3,
            "symptoms": [{"symptom": "vomiting", "cells": [{"n": 1, "value": None}] * 7},
                         {"symptom": "nausea", "cells": [{"n": 0, "value": None}] * 7},
                         {"symptom": "bogus", "cells": [{"n": 5, "value": 1}] * 7},
                         {"symptom": "fatigue", "cells": [{"n": 0, "value": None}] * 7}]}
    got = run({
        "rows": "gridSymptomRows(ctx.GRID).map(r => r.id)",
        "none": "gridSymptomRows(null)",
        "op": "[gridSeverityOpacity(null), gridSeverityOpacity(0), gridSeverityOpacity(3), gridSeverityOpacity(1.5)]",
        "intake": "[gridIntakeOpacity(null, 100), gridIntakeOpacity(100, 100), gridIntakeOpacity(50, 0)]",
    }, extra_ctx={"GRID": grid})
    check("grid rows: the form's order, known ids only, only rows with an entry",
          got["rows"] == ["vomiting"], got["rows"])
    check("grid rows: a row with no entries anywhere is dropped", "fatigue" not in got["rows"] and "bogus" not in got["rows"])
    check("grid rows: no grid, no rows", got["none"] == [])
    op = got["op"]
    check("severity opacity: empty and 0 draw no ink, 3 is full ink, more is darker",
          op[0] == 0 and op[1] == 0 and op[2] == 1 and abs(op[3] - 0.56) < 1e-9, op)
    check("intake opacity: empty is none, the row's max is darkest, no max is none",
          got["intake"][0] == 0 and 0.5 < got["intake"][1] <= 1 and got["intake"][2] == 0, got["intake"])
    src = strip_comments(read("components/glp1/Glp1DoseGrid.tsx"))
    check("grid: every cell shows its n and an empty one draws no ink",
          "cell.n" in src and "border-dashed" in src)
    check("grid: no coefficient, score or verdict wording",
          not re.search(r"correlat|coefficient|\bscore\b|\bsignificant|\bworse\b|\bbetter\b", src, re.I))
    page = strip_comments(read("pages/Glp1.tsx"))
    check("the page renders the grid from its query hook", "Glp1DoseGrid" in page and "useGlp1DoseGrid" in page)


def main():
    if not ESBUILD.exists():
        print("  \033[33mNOT RUN\033[0m  needs frontend/node_modules (npm ci)")
        return 1
    test_pure_functions()
    test_hud145_pure_functions()
    test_hud147_level_curve()
    test_hud150_labs_weeks_and_sites()
    test_hud452_dose_grid()
    test_warnings_match_the_server_in_every_region()
    test_region_selector()
    test_no_analytics_on_anything_glp1()
    test_off_means_absent()
    test_no_prompt_outside_the_page()
    test_charts_carry_no_verdict()
    test_fixed_copy()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
