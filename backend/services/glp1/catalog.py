"""GLP-1 and GIP/GLP-1 medicines: labeled dose steps and maximums (HUD-140).

Medicines are code, not rows (spec, decision 3). Each entry is one product
and route as its US label describes it; the steps are the labeled
maintenance and escalation doses for adults, pediatric-only doses left out.
The longevity physician verified this table against the US labels
(docs/plans/hud-140-prebuild.md, "Catalog") and re-checks it against
DailyMed before merge.

Sources, per the physician: the Novo Nordisk labels at novo-pi.com, the Lilly
labels at uspl.lilly.com, and the FDA and Healio approval notices. Decision
3's three items, cited here because they are the ones that moved recently:

  1. Wegovy 7.2 mg — the higher maintenance dose ("Wegovy HD") added to the
     Wegovy injection label (novo-pi.com/wegovy.pdf; FDA approval notice).
     So `wegovy_inj` tops out at 7.2, not 2.4.
  2. Oral Wegovy — semaglutide tablets for weight management, 1.5 / 4 / 9 /
     25 mg (novo-pi.com/wegovytablets.pdf; FDA approval notice, Healio).
     That is `wegovy_tab`.
  3. Rybelsus 1.5 / 4 / 9 mg — the reformulated tablets. In the US they are
     sold as "Ozempic tablets"; in the UK and EU they keep the Rybelsus name
     (novo-pi.com/rybelsus.pdf). That is `ozempic_tab`. The original US
     Rybelsus (3 / 7 / 14 mg) is a different formulation and stays its own
     entry, `rybelsus`, so neither set of steps is checked against the other.

Warnings are keyed to the catalog id, never the brand: 1 mg is a labeled
step for Ozempic injection and not for Ozempic tablets.

Regions (HUD-146). Each branded product also carries its label in the UK
and the EU, from the SmPCs the physician read (docs/plans/hud-146-labels.md,
EMA EPARs and emc): whether it is authorized there, the dose steps and
maximum, the presentations, the missed-dose rule and the source. Warnings,
the picker and the missed-dose text use the person's region. A product not
authorized in it stays selectable (people import medicines) and is checked
against its US label. The two that differ most: EU Rybelsus goes to 25 and
50 mg (max 50) while the UK stops at 9; Zepbound is authorized in neither
the UK nor the EU, and Foundayo not in the EU.

Pure: no database, no network.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Optional
from urllib.parse import quote_plus

INJECTION, ORAL = "injection", "oral"
ROUTES = (INJECTION, ORAL)
WEEKLY, DAILY, EVERY_N_DAYS = "weekly", "daily", "every_n_days"
SCHEDULES = (WEEKLY, DAILY, EVERY_N_DAYS)

OTHER = "other"
COMPOUNDED_SEMAGLUTIDE = "compounded_semaglutide"
COMPOUNDED_TIRZEPATIDE = "compounded_tirzepatide"

DAILYMED_SEARCH = "https://dailymed.nlm.nih.gov/dailymed/search.cfm?query="


@dataclass(frozen=True)
class Drug:
    id: str
    generic: str
    brands: tuple[str, ...]
    label: str
    routes: tuple[str, ...]
    schedule: Optional[str]
    steps_mg: tuple[float, ...] = ()
    # Labeled maximum per route. Compounded entries carry the molecule's
    # maximum for each route (a weak check: compounded products have no label).
    max_by_route: dict = field(default_factory=dict)
    compounded: bool = False
    custom_name: bool = False
    dailymed_query: str = ""

    @property
    def route(self) -> Optional[str]:
        return self.routes[0] if len(self.routes) == 1 else None

    def max_mg(self, route: Optional[str] = None) -> Optional[float]:
        if route and route in self.max_by_route:
            return self.max_by_route[route]
        if len(self.max_by_route) == 1:
            return next(iter(self.max_by_route.values()))
        return None

    @property
    def prescribing_info_url(self) -> str:
        return DAILYMED_SEARCH + quote_plus(self.dailymed_query or self.generic)


def _branded(id, generic, brands, label, route, schedule, steps, query):
    return Drug(id=id, generic=generic, brands=tuple(brands), label=label, routes=(route,),
                schedule=schedule, steps_mg=tuple(steps), max_by_route={route: max(steps)},
                dailymed_query=query)


# The physician's table (prebuild, "Catalog"), row for row.
DRUGS: tuple[Drug, ...] = (
    _branded("wegovy_inj", "semaglutide", ["Wegovy", "Wegovy HD"], "Wegovy injection",
             INJECTION, WEEKLY, [0.25, 0.5, 1, 1.7, 2.4, 7.2], "Wegovy"),
    _branded("wegovy_tab", "semaglutide", ["Wegovy (tablet)", "Wegovy tablets"], "Wegovy tablets",
             ORAL, DAILY, [1.5, 4, 9, 25], "Wegovy"),
    _branded("ozempic_inj", "semaglutide", ["Ozempic"], "Ozempic injection",
             INJECTION, WEEKLY, [0.25, 0.5, 1, 2], "Ozempic"),
    _branded("ozempic_tab", "semaglutide", ["Ozempic tablets", "Rybelsus (UK/EU)"], "Ozempic tablets",
             ORAL, DAILY, [1.5, 4, 9], "semaglutide tablets"),
    _branded("rybelsus", "semaglutide", ["Rybelsus"], "Rybelsus",
             ORAL, DAILY, [3, 7, 14], "Rybelsus"),
    _branded("mounjaro", "tirzepatide", ["Mounjaro"], "Mounjaro",
             INJECTION, WEEKLY, [2.5, 5, 7.5, 10, 12.5, 15], "Mounjaro"),
    _branded("zepbound", "tirzepatide", ["Zepbound"], "Zepbound",
             INJECTION, WEEKLY, [2.5, 5, 7.5, 10, 12.5, 15], "Zepbound"),
    _branded("foundayo", "orforglipron", ["Foundayo"], "Foundayo",
             ORAL, DAILY, [0.8, 2.5, 5.5, 9, 14.5, 17.2], "orforglipron"),
    _branded("victoza", "liraglutide", ["Victoza", "liraglutide (generic)"], "Victoza",
             INJECTION, DAILY, [0.6, 1.2, 1.8], "Victoza"),
    _branded("saxenda", "liraglutide", ["Saxenda", "liraglutide (generic)"], "Saxenda",
             INJECTION, DAILY, [0.6, 1.2, 1.8, 2.4, 3], "Saxenda"),
    _branded("trulicity", "dulaglutide", ["Trulicity"], "Trulicity",
             INJECTION, WEEKLY, [0.75, 1.5, 3, 4.5], "Trulicity"),
    # Compounded: milligrams, checked only against the molecule's maximum for
    # the route (oral semaglutide 25, injected semaglutide 7.2, tirzepatide 15).
    Drug(id=COMPOUNDED_SEMAGLUTIDE, generic="semaglutide", brands=("compounded semaglutide",),
         label="compounded semaglutide", routes=(INJECTION, ORAL), schedule=None,
         max_by_route={INJECTION: 7.2, ORAL: 25}, compounded=True, dailymed_query="semaglutide"),
    Drug(id=COMPOUNDED_TIRZEPATIDE, generic="tirzepatide", brands=("compounded tirzepatide",),
         label="compounded tirzepatide", routes=(INJECTION,), schedule=None,
         max_by_route={INJECTION: 15}, compounded=True, dailymed_query="tirzepatide"),
    # Other / investigational: a free-text name and a numeric mg dose, nothing checked.
    Drug(id=OTHER, generic="", brands=("Other / investigational",), label="Other / investigational",
         routes=(INJECTION, ORAL), schedule=None, custom_name=True, dailymed_query="GLP-1"),
)

BY_ID: dict[str, Drug] = {d.id: d for d in DRUGS}
IDS = tuple(BY_ID)


def get(drug_id) -> Optional[Drug]:
    return BY_ID.get(drug_id) if isinstance(drug_id, str) else None


def search(q: Optional[str]) -> list[Drug]:
    """Brand and generic names, case-insensitive substring, every country."""
    q = (q or "").strip().lower()
    if not q:
        return list(DRUGS)
    return [d for d in DRUGS
            if q in d.generic.lower() or q in d.label.lower() or any(q in b.lower() for b in d.brands)
            or any(q in b.lower() for r in REGIONS for b in _region_brands(d.id, r))]


def _region_brands(drug_id: str, region: str) -> tuple[str, ...]:
    lab = LABELS.get((drug_id, region))
    return lab.brands if lab else ()


def fmt_mg(x) -> str:
    """0.25, 0.5, 1, 2, 7.2: no trailing zeros."""
    return f"{float(x):g}"


# ── Regions (HUD-146) ─────────────────────────────────────────────────────

US, UK, EU = "US", "UK", "EU"
REGIONS = (US, UK, EU)
REGION_NAMES = {US: "the US", UK: "the UK", EU: "the EU"}
AUTHORIZED, DISCONTINUED, NOT_AUTHORIZED = "authorized", "discontinued", "not_authorized"


@dataclass(frozen=True)
class Label:
    """One product's label in one region. `name` is what warnings and the
    picker call it there; `steps_mg` and `max_mg` are adult doses.
    `verified` is True only when every field was read from `source`."""
    drug_id: str
    region: str
    status: str
    name: str
    brands: tuple[str, ...]
    steps_mg: tuple[float, ...]
    max_mg: Optional[float]
    presentations: str
    missed_dose: Optional[str]
    source: str
    verified: bool
    notes: str = ""

    @property
    def authorized(self) -> bool:
        return self.status != NOT_AUTHORIZED


EMA = "https://www.ema.europa.eu/en/medicines/human/EPAR/"
EMC = "https://www.medicines.org.uk/emc/product/"
NOVO = "https://www.novo-pi.com/"
LILLY = "https://uspl.lilly.com/"

# The missed-dose rules, short forms of the label wording.
_SKIP_NEXT_DAY = "Skip the missed dose; take the next dose the following day."
_WITHIN_5D = ("Give as soon as possible within 5 days; if more than 5 days have passed, skip it and "
              "take the next dose on the scheduled day.")
_WITHIN_4D = ("Give as soon as possible within 4 days; if more than 4 days have passed, skip it and "
              "take the next dose on the scheduled day.")
_DULA = ("Give as soon as possible if at least 3 days (72 hours) remain until the next dose; otherwise "
         "skip it and take the next dose on the scheduled day.")
_SAXENDA_EU = ("If within 12 hours of the usual time, take it as soon as possible; if less than 12 hours "
               "remain to the next dose, skip it. No extra or increased dose.")
_WEGOVY_RESTART = " If more doses are missed, consider a lower starting dose for re-initiation."

# US rows: the steps are the physician's HUD-140 table (DRUGS above, so one
# copy); presentations and missed-dose wording are from the US prescribing
# information and not yet re-read by the physician, hence verified=False.
_US = {
    "wegovy_inj": ("Single-dose pens.",
                   "If the next scheduled dose is more than 2 days away, give it as soon as possible; if "
                   "less than 2 days, skip it and take the next dose on the scheduled day. If more than 2 "
                   "weeks of doses are missed, restart as your prescriber advises.",
                   NOVO + "wegovy.pdf"),
    "wegovy_tab": ("Tablets 1.5, 4, 9, 25 mg.", _SKIP_NEXT_DAY, NOVO + "wegovytablets.pdf"),
    "ozempic_inj": ("Multi-dose pens: one pen for 0.25 and 0.5 mg, one each for 1 and 2 mg.",
                    _WITHIN_5D, NOVO + "ozempic.pdf"),
    "ozempic_tab": ("Tablets 1.5, 4, 9 mg.", _SKIP_NEXT_DAY, NOVO + "rybelsus.pdf"),
    "rybelsus": ("Tablets 3, 7, 14 mg.", _SKIP_NEXT_DAY, NOVO + "rybelsus.pdf"),
    "mounjaro": ("Single-dose pens and vials, 2.5 to 15 mg.", _WITHIN_4D, LILLY + "mounjaro/mounjaro.html#pi"),
    "zepbound": ("Single-dose pens and vials, 2.5 to 15 mg.", _WITHIN_4D, LILLY + "zepbound/zepbound.html#pi"),
    "foundayo": ("Tablets 0.8, 2.5, 5.5, 9, 14.5, 17.2 mg.", None, DAILYMED_SEARCH + "orforglipron"),
    "victoza": ("6 mg/mL multi-dose pen.",
                "Resume with the next scheduled dose. Don't take an extra or larger dose. If more than 3 "
                "days have passed since the last dose, restart at 0.6 mg and step up again.",
                NOVO + "victoza.pdf"),
    "saxenda": ("6 mg/mL multi-dose pen.",
                "Resume with the next scheduled dose. If more than 3 days have passed since the last "
                "dose, restart at 0.6 mg and step up again.",
                NOVO + "saxenda.pdf"),
    "trulicity": ("Single-dose pens 0.75, 1.5, 3, 4.5 mg.", _DULA, LILLY + "trulicity/trulicity.html#pi"),
}


def _L(drug_id, region, status, name, brands, steps, presentations, missed, source, verified,
       notes="", max_mg=None):
    steps = tuple(steps)
    return Label(drug_id=drug_id, region=region, status=status, name=name, brands=tuple(brands),
                 steps_mg=steps, max_mg=max_mg if max_mg is not None else (max(steps) if steps else None),
                 presentations=presentations, missed_dose=missed, source=source, verified=verified,
                 notes=notes)


def _both(drug_id, *a, **k):
    return [_L(drug_id, UK, *a, **k), _L(drug_id, EU, *a, **k)]


# docs/plans/hud-146-labels.md, row for row ("both" is one row per region).
_UK_EU: list[Label] = [
    _L("wegovy_inj", EU, AUTHORIZED, "Wegovy", ["Wegovy"], [0.25, 0.5, 1, 1.7, 2.4, 7.2],
       "FlexTouch multi-dose pens, 4 doses per pen (0.25 to 2.4 mg); single-dose pens 0.25 to 2.4 mg and "
       "a 7.2 mg single-dose pen; pre-filled syringes 0.25 to 2.4 mg. 7.2 mg is one 7.2 mg injection or "
       "three 2.4 mg injections, depending on the device.",
       _WITHIN_5D + _WEGOVY_RESTART, EMA + "wegovy", True,
       "7.2 mg after at least 4 weeks on 2.4 mg, in adults with BMI >= 30 at initiation. Adolescents: max 2.4 mg."),
    _L("wegovy_inj", UK, AUTHORIZED, "Wegovy", ["Wegovy"], [0.25, 0.5, 1, 1.7, 2.4, 7.2],
       "FlexTouch multi-dose pens, 4 doses per pen (0.25 to 2.4 mg); a 7.2 mg single-dose pen. 7.2 mg is "
       "one injection or three 2.4 mg injections, one after the other.",
       _WITHIN_5D + _WEGOVY_RESTART, EMC + "13803/smpc; " + EMC + "102093/smpc", True,
       "7.2 mg is for weight management in obesity, after at least 4 weeks on 2.4 mg."),
    *_both("wegovy_tab", AUTHORIZED, "Wegovy tablets", ["Wegovy tablets"], [1.5, 4, 9, 25],
           "Tablets 1.5, 4, 9, 25 mg. One tablet per day.", _SKIP_NEXT_DAY,
           EMA + "wegovy; " + EMC + "102347/smpc", True,
           "At least 4 weeks per step. UK authorization Jun 2026; EU variation Jul 2026."),
    *_both("ozempic_inj", AUTHORIZED, "Ozempic", ["Ozempic"], [0.25, 0.5, 1, 2],
           "Multi-dose pens, one strength per pen: 0.25 mg (4 doses), 0.5 mg (4 doses; EU also 8), 1 mg "
           "(4 doses; EU also 8), 2 mg (4 doses). EU also authorizes 0.25 to 1 mg pre-filled syringes.",
           _WITHIN_5D, EMA + "ozempic; " + EMC + "14975/smpc", True, "0.25 mg is not a maintenance dose."),
    _L("ozempic_tab", UK, AUTHORIZED, "Rybelsus (1.5 mg start)", ["Rybelsus"], [1.5, 4, 9],
       "Tablets 1.5, 4, 9 mg.", _SKIP_NEXT_DAY, EMC + "101231/smpc", True,
       "No 25 or 50 mg in the UK SmPC."),
    _L("ozempic_tab", EU, AUTHORIZED, "Rybelsus (1.5 mg start)", ["Rybelsus"], [1.5, 4, 9, 25, 50],
       "Tablets 1.5, 4, 9, 25, 50 mg.", _SKIP_NEXT_DAY, EMA + "rybelsus", True,
       "The EU label adds 25 and 50 mg maintenance doses, max 50 mg. Steps up at least monthly."),
    _L("rybelsus", EU, AUTHORIZED, "Rybelsus (3 mg start)", ["Rybelsus"], [3, 7, 14, 25, 50],
       "Tablets 3, 7, 14, 25, 50 mg.", _SKIP_NEXT_DAY, EMA + "rybelsus", True,
       "The EU label adds 25 and 50 mg. Whether 3, 7 and 14 mg are still marketed varies by country (unverified)."),
    _L("rybelsus", UK, DISCONTINUED, "Rybelsus (3 mg start)", ["Rybelsus"], [3, 7, 14],
       "Discontinued in the UK (emc).", _SKIP_NEXT_DAY, EMC + "11507/smpc", True,
       "Kept for earlier entries."),
    _L("mounjaro", UK, AUTHORIZED, "Mounjaro", ["Mounjaro"], [2.5, 5, 7.5, 10, 12.5, 15],
       "KwikPen only: multi-dose, 4 doses per pen, one strength per pen (2.5 to 15 mg).",
       _WITHIN_4D, EMC + "15486/smpc", True, "Covers both diabetes and weight. No separate Zepbound."),
    _L("mounjaro", EU, AUTHORIZED, "Mounjaro", ["Mounjaro"], [2.5, 5, 7.5, 10, 12.5, 15],
       "Single-dose pens, single-dose vials and KwikPen (multi-dose, 4 doses), each 2.5 to 15 mg. Which "
       "are marketed varies by country (unverified).",
       _WITHIN_4D, EMA + "mounjaro", True, "Maintenance doses 5, 10 and 15 mg; 7.5 and 12.5 are escalation steps."),
    *_both("zepbound", NOT_AUTHORIZED, "Zepbound", ["Zepbound"], [], "Not authorized in the UK or EU.",
           None, EMA + "mounjaro", True,
           "No EPAR and nothing on emc; Mounjaro carries the weight indication."),
    _L("foundayo", UK, AUTHORIZED, "Foundayo", ["Foundayo"], [0.8, 2.5, 5.5, 9, 14.5, 17.2],
       "Film-coated tablets 0.8, 2.5, 5.5, 9, 14.5, 17.2 mg.",
       "Resume as soon as possible. Don't take more than one tablet a day.", EMC + "102532/smpc", True,
       "MHRA authorization Aug 10, 2026. At least 30 days per step. Max 9 mg with a strong CYP3A4 or "
       "OATP1B inhibitor."),
    _L("foundayo", EU, NOT_AUTHORIZED, "Foundayo", ["Foundayo"], [], "Not authorized in the EU as of Oct 2026.",
       None, "https://www.ema.europa.eu/en/search?search_api_fulltext=orforglipron", False,
       "Reportedly under EMA review; no CHMP opinion found."),
    _L("victoza", EU, AUTHORIZED, "Victoza", ["Victoza", "Liraglutide STADA"], [0.6, 1.2, 1.8],
       "6 mg/mL multi-dose pen.",
       "If more than 12 hours late, skip it and take the next dose the following day.",
       EMA + "victoza; " + EMA + "liraglutide-stada", True,
       "Missed-dose rule from the patient leaflet; SmPC 4.2 has none. Victoza is being withdrawn across the EU/EEA by the end of 2026. Liraglutide STADA steps assumed "
       "from Victoza (SmPC not read)."),
    _L("victoza", UK, AUTHORIZED, "liraglutide (Diavic, Liraglutide Biocon, Zegluxen)",
       ["Diavic", "Liraglutide Biocon", "Zegluxen"], [0.6, 1.2, 1.8],
       "6 mg/mL pre-filled pens.", None,
       EMC + "100178/smpc; " + EMC + "100248/smpc; " + EMC + "100225/smpc; "
       "https://pharmaceutical-journal.com/article/news/manufacturer-confirms-discontinuation-of-type-2-"
       "diabetes-mellitus-treatment-victoza", True,
       "Victoza itself was discontinued in the UK in Dec 2024; generics carry the label. No missed-dose "
       "rule in SmPC 4.2."),
    *_both("saxenda", AUTHORIZED, "Saxenda", ["Saxenda"], [0.6, 1.2, 1.8, 2.4, 3],
           "6 mg/mL multi-dose pen.", _SAXENDA_EU, EMA + "saxenda; " + EMC + "2313/smpc", True,
           "At least 1 week per step."),
    *_both("trulicity", AUTHORIZED, "Trulicity", ["Trulicity"], [0.75, 1.5, 3, 4.5],
           "Pre-filled pens 0.75, 1.5, 3, 4.5 mg.", _DULA, EMA + "trulicity; " + EMC + "11930/smpc", True,
           "Monotherapy is 0.75 mg; add-on starts at 1.5 mg, then 3 and 4.5 mg after at least 4 weeks each."),
]


def _us_labels() -> list[Label]:
    out = []
    for d in DRUGS:
        if d.compounded or d.custom_name:
            continue
        pres, missed, src = _US[d.id]
        out.append(_L(d.id, US, AUTHORIZED, d.label, d.brands, d.steps_mg, pres, missed, src, False,
                      "Steps verified against the US label (HUD-140); presentations and missed-dose wording "
                      "not yet re-read.", max_mg=d.max_mg(d.route)))
    return out


LABELS: dict[tuple[str, str], Label] = {(lab.drug_id, lab.region): lab for lab in _us_labels() + _UK_EU}
# The UK Saxenda generics share Saxenda's label.
LABELS[("saxenda", UK)] = replace(
    LABELS[("saxenda", UK)], brands=("Saxenda", "Biolide", "Nevolat", "Plaobes"),
    source=LABELS[("saxenda", UK)].source + "; " + EMC + "100249/smpc; " + EMC + "100226/smpc; "
    + EMC + "101453/smpc")


def valid_region(value) -> bool:
    return isinstance(value, str) and value in REGIONS


def label(drug_id: str, region: str) -> Optional[Label]:
    """The product's own label in `region`, authorized or not."""
    return LABELS.get((drug_id, region))


def effective_label(drug_id: str, region: str) -> Optional[Label]:
    """The label the checks use: the region's when the product is
    authorized there, the US label when it isn't. None for compounded and
    other (they have no label)."""
    lab = label(drug_id, region if valid_region(region) else US)
    if lab is not None and lab.authorized:
        return lab
    return LABELS.get((drug_id, US))


def region_tag(drug_id: str, region: str) -> Optional[str]:
    """"Not authorized in the UK", "Discontinued in the UK", or None."""
    lab = label(drug_id, region)
    if lab is None:
        return None
    if lab.status == NOT_AUTHORIZED:
        return f"Not authorized in {REGION_NAMES[region]}"
    if lab.status == DISCONTINUED:
        return f"Discontinued in {REGION_NAMES[region]}"
    return None


def warnings(drug_id: str, route: str, dose_mg, region: str = US) -> list[dict]:
    """Soft warnings for a dose: never block a save (decision 5). Checked
    against the label in the person's region (US when the product isn't
    authorized there). A US person on a US label reads the HUD-140 wording
    unchanged; anyone else is told which label."""
    d = get(drug_id)
    if d is None or d.custom_name or dose_mg is None:
        return []
    dose = round(float(dose_mg), 4)
    region = region if valid_region(region) else US
    lab = None if d.compounded else effective_label(d.id, region)
    if lab is not None:
        steps, mx, name, lreg = lab.steps_mg, lab.max_mg, lab.name, lab.region
    else:
        steps, mx, name, lreg = d.steps_mg, d.max_mg(route), d.label, US
    plain = lab is None or (region == US and lreg == US)
    if mx is not None and dose > mx + 1e-9:
        msg = (f"Above the labeled maximum for {name} ({fmt_mg(mx)} mg)." if plain
               else f"Above the {lreg} labeled maximum for {name}: {fmt_mg(mx)} mg.")
        return [{"code": "above_max", "catalog_id": d.id, "label_region": lreg, "message": msg}]
    if steps and not any(abs(dose - s) < 1e-6 for s in steps):
        joined = ", ".join(fmt_mg(s) for s in steps)
        msg = (f"Not a labeled step for {name} ({joined} mg)." if plain
               else f"Not a step on the {lreg} label for {name}: {joined} mg.")
        return [{"code": "off_label_step", "catalog_id": d.id, "label_region": lreg, "message": msg}]
    return []


def missed_dose(drug_id: str, region: str) -> Optional[str]:
    lab = effective_label(drug_id, region)
    return lab.missed_dose if lab else None


def _steps(xs):
    return [_num(s) for s in xs]


def label_json(lab: Label) -> dict:
    return {
        "region": lab.region, "status": lab.status, "authorized": lab.authorized, "name": lab.name,
        "brands": list(lab.brands), "steps_mg": _steps(lab.steps_mg), "max_mg": _num(lab.max_mg),
        "presentations": lab.presentations, "missed_dose": lab.missed_dose, "source": lab.source,
        "verified": lab.verified, "notes": lab.notes,
    }


def as_json(d: Drug, region: str = US) -> dict:
    """One medicine for the picker. `steps_mg`, `max_mg` and
    `max_mg_by_route` are the label the checks use in `region`
    (`label_region` says which); `labels` has all three."""
    region = region if valid_region(region) else US
    lab = None if (d.compounded or d.custom_name) else effective_label(d.id, region)
    steps = lab.steps_mg if lab else d.steps_mg
    by_route = {k: _num(v) for k, v in d.max_by_route.items()}
    mx = d.max_mg()
    if lab:
        mx = lab.max_mg
        by_route = {r: _num(lab.max_mg) for r in d.routes}
    own = label(d.id, region)
    return {
        "id": d.id, "generic": d.generic, "brands": list(d.brands), "label": d.label,
        "route": d.route, "routes": list(d.routes), "schedule": d.schedule,
        "steps_mg": _steps(steps),
        "max_mg": _num(mx), "max_mg_by_route": by_route,
        "compounded": d.compounded, "custom_name": d.custom_name,
        "prescribing_info_url": d.prescribing_info_url,
        # HUD-146
        "region": region,
        "label_region": lab.region if lab else None,
        "region_label": own.name if own else d.label,
        "authorized": own.authorized if own else True,
        "region_tag": region_tag(d.id, region),
        "missed_dose": lab.missed_dose if lab else None,
        "presentations": (own or lab).presentations if (own or lab) else None,
        "label_source": lab.source if lab else None,
        "labels": {r: label_json(LABELS[(d.id, r)]) for r in REGIONS if (d.id, r) in LABELS},
    }


def _num(x):
    if x is None:
        return None
    x = float(x)
    return int(x) if x == int(x) else x
