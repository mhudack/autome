/**
 * Pure, React-free data helpers for the Labs Calm Brief.
 *
 * 100% data-driven and generic across users — no hardcoded personal values.
 * Combines blood test trends with optional DNA priors/insights when available,
 * and degrades cleanly when a user has no DNA data on file.
 */
import type { BiomarkerTrend, BloodFlag } from '../hooks/useBloodTests'
import { formatResultValue } from '../hooks/useBloodTests'
import { deriveRange, formatRange } from '../components/charts/labRange'
import { biomarkerInfo } from './biomarkerInfo'
import type { PriorPhenotypeEntry } from '../types'
import type { Insight, InsightsResponse, Reconciliation } from './dnaInsights'

export const CATEGORY_ORDER = [
  'Lipids',
  'Liver',
  'Kidney',
  'Thyroid',
  'Haematology',
  'Hematology',
  'Vitamins & Minerals',
  'Iron',
  'Vitamins',
  'Hormones',
  'Metabolic',
  'Inflammation',
  'Electrolytes',
  'Muscle',
]

/** Map canonical biomarker IDs to prior_phenotype entry_keys (mirrors
 *  backend/data/prior_phenotype_map.json). */
export const PRIOR_KEYS_BY_BIOMARKER: Record<string, string[]> = {
  ldl_cholesterol: ['ldl_prs', 'slco1b1_lipids'],
  apolipoprotein_b: ['ldl_prs', 'cad_prs', 'slco1b1_lipids'],
  non_hdl_cholesterol: ['ldl_prs', 'slco1b1_lipids'],
  lipoprotein_a: ['lpa_variants', 'cad_prs'],
  lipoprotein_a_mass: ['lpa_variants', 'cad_prs'],
  hs_crp: ['cad_prs'],
  hba1c: ['t2d_prs'],
  glucose: ['t2d_prs'],
  glucose_fasting: ['t2d_prs'],
  insulin_fasting: ['t2d_prs'],
  ferritin: ['hfe'],
  transferrin_saturation: ['hfe'],
  iron: ['hfe'],
  bilirubin: ['ugt1a1_bilirubin'],
  homocysteine: ['mthfr_homocysteine'],
  folate_serum: ['mthfr_homocysteine'],
  folate: ['mthfr_homocysteine'],
  alt: ['pnpla3_liver'],
  ast: ['pnpla3_liver'],
  ggt: ['pnpla3_liver'],
  vitamin_d: ['vitd_variants'],
  intraocular_pressure: ['glaucoma_prs', 'iop_prs'],
  d_dimer: ['vte'],
  creatine_kinase: ['slco1b1_lipids'],
}

/** Canonical IDs where rising toward the upper ceiling inside range warrants attention. */
const DRIFT_UP_CONCERNING = new Set([
  'alt',
  'ast',
  'ggt',
  'alp',
  'alkaline_phosphatase',
  'bilirubin',
  'hba1c',
  'glucose',
  'glucose_fasting',
  'insulin_fasting',
  'ldl_cholesterol',
  'apolipoprotein_b',
  'non_hdl_cholesterol',
  'triglycerides',
  'creatinine',
  'uric_acid',
  'psa',
  'tsh',
  'ferritin',
  'hs_crp',
  'c_reactive_protein',
  'homocysteine',
  'systolic_blood_pressure',
  'diastolic_blood_pressure',
  'systolic_bp',
  'diastolic_bp',
  'intraocular_pressure',
])

/** Canonical IDs where falling toward the lower floor inside range warrants attention. */
const DRIFT_DOWN_CONCERNING = new Set([
  'egfr',
  'hemoglobin',
  'haemoglobin',
  'hematocrit',
  'haematocrit',
  'ferritin',
  'vitamin_b12',
  'vitamin_b12_active',
  'folate',
  'folate_serum',
  'vitamin_d',
  'platelets',
  'hdl_cholesterol',
  'albumin',
  'tsh',
  'free_t4',
  'free_t3',
  'testosterone',
  'free_testosterone',
])

const NAME_TO_CANON_ALIAS: Record<string, string> = {
  'ldl cholesterol': 'ldl_cholesterol',
  ldl: 'ldl_cholesterol',
  'ldl-c': 'ldl_cholesterol',
  'non-hdl cholesterol': 'non_hdl_cholesterol',
  'non-hdl': 'non_hdl_cholesterol',
  'non hdl cholesterol': 'non_hdl_cholesterol',
  'hdl cholesterol': 'hdl_cholesterol',
  hdl: 'hdl_cholesterol',
  'hdl-c': 'hdl_cholesterol',
  'apolipoprotein b': 'apolipoprotein_b',
  apob: 'apolipoprotein_b',
  'apo b': 'apolipoprotein_b',
  'lipoprotein (a)': 'lipoprotein_a',
  'lipoprotein(a)': 'lipoprotein_a',
  'lp(a)': 'lipoprotein_a',
  triglycerides: 'triglycerides',
  'hs-crp': 'hs_crp',
  'high-sensitivity crp': 'hs_crp',
  crp: 'c_reactive_protein',
  'c-reactive protein': 'c_reactive_protein',
  alt: 'alt',
  ast: 'ast',
  ggt: 'ggt',
  alp: 'alp',
  'alkaline phosphatase': 'alp',
  bilirubin: 'bilirubin',
  'total bilirubin': 'bilirubin',
  'direct bilirubin': 'direct_bilirubin',
  'conjugated bilirubin': 'direct_bilirubin',
  albumin: 'albumin',
  'transferrin saturation': 'transferrin_saturation',
  tsat: 'transferrin_saturation',
  ferritin: 'ferritin',
  'serum ferritin': 'ferritin',
  iron: 'iron',
  'serum iron': 'iron',
  'vitamin d': 'vitamin_d',
  '25-hydroxyvitamin d': 'vitamin_d',
  '25-oh vitamin d': 'vitamin_d',
  'vitamin b12': 'vitamin_b12',
  'vitamin b12 (active)': 'vitamin_b12_active',
  folate: 'folate',
  'serum folate': 'folate_serum',
  homocysteine: 'homocysteine',
  hba1c: 'hba1c',
  glucose: 'glucose',
  'fasting glucose': 'glucose_fasting',
  'glucose fasting': 'glucose_fasting',
  'fasting insulin': 'insulin_fasting',
  creatinine: 'creatinine',
  egfr: 'egfr',
  'uric acid': 'uric_acid',
  tsh: 'tsh',
  'free t4': 'free_t4',
  'free t3': 'free_t3',
  testosterone: 'testosterone',
  'free testosterone': 'free_testosterone',
  psa: 'psa',
  hemoglobin: 'hemoglobin',
  haemoglobin: 'hemoglobin',
  hematocrit: 'hematocrit',
  platelets: 'platelets',
  'creatine kinase': 'creatine_kinase',
  ck: 'creatine_kinase',
  cpk: 'creatine_kinase',
  'eye pressure': 'intraocular_pressure',
  'intraocular pressure': 'intraocular_pressure',
  iop: 'intraocular_pressure',
  'systolic blood pressure': 'systolic_blood_pressure',
  'diastolic blood pressure': 'diastolic_blood_pressure',
  'd-dimer': 'd_dimer',
}

export interface BiomarkerGuide {
  role: string
  whyCare: string
}

/** Curated plain-English role (2–4 words) and "What this is & why you care"
 *  copy keyed by lowercase biomarker name or canonical_id. */
const BIOMARKER_GUIDES: Record<string, BiomarkerGuide> = {
  // Lipids
  'ldl cholesterol': {
    role: 'Artery-wall cholesterol',
    whyCare:
      'LDL particles carry cholesterol through your bloodstream and can lodge inside artery walls over decades, gradually building plaque. Tracking LDL alongside ApoB is one of the highest-leverage ways to protect long-term heart health.',
  },
  'non-hdl cholesterol': {
    role: 'All plaque-forming cholesterol',
    whyCare:
      'Non-HDL subtracts protective HDL from total cholesterol, capturing every cholesterol-carrying particle capable of contributing to arterial plaque in a single number.',
  },
  'apolipoprotein b': {
    role: 'Direct count of plaque particles',
    whyCare:
      'Every plaque-forming lipoprotein particle carries exactly one ApoB protein on its surface. Counting ApoB measures how many particles are circulating — often a sharper indicator of cardiovascular risk than LDL cholesterol weight alone.',
  },
  'hdl cholesterol': {
    role: 'Cholesterol-clearing particles',
    whyCare:
      'HDL helps transport excess cholesterol away from tissues back to the liver for disposal. Higher levels generally track with regular aerobic exercise and strong metabolic health.',
  },
  'total cholesterol': {
    role: 'Combined blood cholesterol',
    whyCare:
      'The sum of LDL, HDL, and remnant cholesterol in blood. It gives a broad starting point, though the split between atherogenic particles (LDL/Non-HDL/ApoB) and HDL matters far more than the total alone.',
  },
  triglycerides: {
    role: 'Circulating blood fats',
    whyCare:
      'Triglycerides are circulating energy fats. Elevated fasting levels are an early signal of insulin resistance, excess refined carbohydrates, or alcohol intake.',
  },
  'apolipoprotein a1': {
    role: 'Main HDL structural protein',
    whyCare:
      'ApoA1 is the primary protein on HDL particles, reflecting your bloodstream’s cholesterol-clearing capacity.',
  },
  'apolipoprotein a': {
    role: 'Main HDL structural protein',
    whyCare:
      'ApoA1 is the primary protein on HDL particles, reflecting your bloodstream’s cholesterol-clearing capacity.',
  },
  'apob:apoa1 ratio': {
    role: 'Plaque vs. clearing balance',
    whyCare:
      'Compares plaque-forming ApoB particles directly against protective ApoA1 particles. Lower ratios reflect a more favorable cardiovascular balance.',
  },
  'apob:apoa ratio': {
    role: 'Plaque vs. clearing balance',
    whyCare:
      'Compares plaque-forming ApoB particles directly against protective ApoA1 particles. Lower ratios reflect a more favorable cardiovascular balance.',
  },
  'cholesterol:hdl ratio': {
    role: 'Total vs. clearing balance',
    whyCare:
      'Divides total cholesterol by protective HDL to summarize overall lipid balance.',
  },
  'lipoprotein (a)': {
    role: 'Inherited cholesterol particle',
    whyCare:
      'Lipoprotein(a) is a genetically determined cholesterol particle that promotes clotting and plaque independently of standard LDL. Because levels stay mostly stable across adulthood, measuring it once clarifies lifelong cardiovascular risk.',
  },
  'lipoprotein(a)': {
    role: 'Inherited cholesterol particle',
    whyCare:
      'Lipoprotein(a) is a genetically determined cholesterol particle that promotes clotting and plaque independently of standard LDL. Because levels stay mostly stable across adulthood, measuring it once clarifies lifelong cardiovascular risk.',
  },

  // Liver
  alt: {
    role: 'Liver cell enzyme',
    whyCare:
      'ALT (alanine aminotransferase) is an enzyme concentrated inside liver cells. When liver cells get irritated — from liver fat, alcohol, medications, supplements, or occasionally intense muscle breakdown from heavy workouts — ALT leaks into the bloodstream. It is the earliest routine signal of liver stress.',
  },
  ast: {
    role: 'Liver & muscle enzyme',
    whyCare:
      'AST lives in both liver cells and skeletal muscle. Clinicians read it alongside ALT and GGT to tell liver irritation apart from normal muscle breakdown after hard training.',
  },
  ggt: {
    role: 'Bile-duct & liver enzyme',
    whyCare:
      'GGT is a liver and bile-duct enzyme that responds to alcohol, certain medications, and bile flow — and does not rise from lifting weights. A clean GGT helps distinguish workout-related ALT/AST bumps from liver strain.',
  },
  alp: {
    role: 'Bile-duct & bone enzyme',
    whyCare:
      'Alkaline phosphatase comes mainly from bile ducts in the liver and from active bone turnover. Reading it alongside GGT shows whether an elevation comes from the liver or bone.',
  },
  'alkaline phosphatase': {
    role: 'Bile-duct & bone enzyme',
    whyCare:
      'Alkaline phosphatase comes mainly from bile ducts in the liver and from active bone turnover. Reading it alongside GGT shows whether an elevation comes from the liver or bone.',
  },
  bilirubin: {
    role: 'Red-cell breakdown pigment',
    whyCare:
      'Bilirubin is the natural yellow pigment left over when your body recycles old red blood cells, packaged by the liver for disposal. Doctors check it to screen for liver or bile-duct issues, though mild lifelong elevation in an otherwise healthy liver is commonly a benign Gilbert pattern.',
  },
  'total bilirubin': {
    role: 'Red-cell breakdown pigment',
    whyCare:
      'Bilirubin is the natural yellow pigment left over when your body recycles old red blood cells, packaged by the liver for disposal. Mild lifelong elevation with normal liver enzymes is commonly a benign Gilbert pattern.',
  },
  'direct bilirubin': {
    role: 'Liver-processed bilirubin',
    whyCare:
      'Direct (conjugated) bilirubin is the fraction already processed by the liver for excretion in bile. Elevations point toward bile-duct obstruction or liver-cell injury rather than benign Gilbert syndrome and should be reviewed with a clinician.',
  },
  'conjugated bilirubin': {
    role: 'Liver-processed bilirubin',
    whyCare:
      'Conjugated (direct) bilirubin is the fraction already processed by the liver for excretion in bile. Elevations point toward bile-duct obstruction or liver-cell injury rather than benign Gilbert syndrome and should be reviewed with a clinician.',
  },
  albumin: {
    role: 'Main liver-made blood protein',
    whyCare:
      'Albumin is produced by the liver to hold fluid in blood vessels and carry hormones and nutrients. It reflects long-run liver synthesis, protein nutrition, and hydration.',
  },
  globulin: {
    role: 'Immune & transport proteins',
    whyCare:
      'Globulins include antibodies and transport proteins. Read alongside albumin, they help screen for chronic inflammation or liver and immune conditions.',
  },
  'total protein': {
    role: 'Combined blood proteins',
    whyCare:
      'Measures albumin and globulin together as a broad check on liver synthesis, kidney retention, and nutritional status.',
  },

  // Iron & Vitamins
  'transferrin saturation': {
    role: 'Iron-carrying fullness',
    whyCare:
      'Your blood transports iron on a carrier protein called transferrin. Transferrin saturation (TSAT) shows what percentage of those seats are filled. Persistently high fasting saturation can signal excess iron absorption, while low saturation points toward iron deficiency.',
  },
  ferritin: {
    role: 'Long-term stored iron',
    whyCare:
      'Ferritin reflects the iron stored inside your cells. Low stores are the earliest sign of iron deficiency (causing fatigue and reduced endurance), while steadily rising high ferritin can signal iron overload or inflammation.',
  },
  iron: {
    role: 'Circulating iron today',
    whyCare:
      'Measures iron floating in your blood at the moment of the draw. Because it swings with meals and time of day, it is interpreted together with Ferritin and Transferrin Saturation.',
  },
  'serum iron': {
    role: 'Circulating iron today',
    whyCare:
      'Measures iron floating in your blood at the moment of the draw. Because it swings with meals and time of day, it is interpreted together with Ferritin and Transferrin Saturation.',
  },
  tibc: {
    role: 'Total iron carrying capacity',
    whyCare:
      'Measures how much iron your blood transferrin proteins could carry in total. It rises when iron stores run low and falls when iron is abundant.',
  },
  'vitamin d': {
    role: 'Bone & immune hormone',
    whyCare:
      'Measured as 25-hydroxyvitamin D, this hormone regulates calcium absorption, bone density, and immune health. Levels depend heavily on sun exposure and commonly dip in winter.',
  },
  'vitamin b12 (active)': {
    role: 'Cell-ready vitamin B12',
    whyCare:
      'Active B12 (holotranscobalamin) is the fraction of vitamin B12 cells can actually use for nerve insulation, energy metabolism, and red blood cell production.',
  },
  'vitamin b12': {
    role: 'Nerve & red-cell vitamin',
    whyCare:
      'Essential for nerve health, DNA synthesis, and red blood cell production. Low levels develop slowly over years and can cause fatigue or tingling.',
  },
  folate: {
    role: 'DNA repair & red-cell vitamin',
    whyCare:
      'Vitamin B9 is required for DNA repair, red blood cell production, and keeping homocysteine low.',
  },
  magnesium: {
    role: 'Muscle & nerve mineral',
    whyCare:
      'Magnesium supports muscle relaxation, nerve signaling, blood pressure, and hundreds of cellular reactions. Blood holds only a small fraction of total body stores.',
  },
  calcium: {
    role: 'Bone & signaling mineral',
    whyCare:
      'Blood calcium is tightly controlled by parathyroid hormone and vitamin D to support nerve firing, heart rhythm, and bone integrity.',
  },
  homocysteine: {
    role: 'Methylation & vascular marker',
    whyCare:
      'An amino acid processed using folate, B12, and B6 and cleared in part by the kidneys. Elevated homocysteine can reflect low B-vitamin status or reduced kidney clearance and is associated with higher vascular risk.',
  },

  // Metabolic & Inflammation
  hba1c: {
    role: '3-month average blood sugar',
    whyCare:
      'HbA1c measures glucose attached to red blood cells, averaging your blood sugar over the past 2–3 months without being skewed by what you ate this morning.',
  },
  glucose: {
    role: 'Blood sugar at draw',
    whyCare:
      'Measures circulating blood sugar at the moment of the blood draw. Fasting values reflect how smoothly your body maintains baseline blood sugar overnight.',
  },
  'hs-crp': {
    role: 'Low-grade vascular inflammation',
    whyCare:
      'High-sensitivity C-reactive protein detects subtle chronic inflammation linked with cardiovascular risk. It also spikes temporarily during minor colds or injuries.',
  },
  crp: {
    role: 'Whole-body inflammation',
    whyCare:
      'C-reactive protein is produced by the liver in response to infection, tissue injury, or systemic inflammation. Quiet levels indicate calm inflammatory tone.',
  },

  // Kidney
  creatinine: {
    role: 'Kidney filtration / muscle waste',
    whyCare:
      'Creatinine is a natural waste product from muscle metabolism cleared by your kidneys. It is used to estimate kidney filtration — though higher muscle mass, hard training, or creatine supplements naturally raise it even in healthy kidneys.',
  },
  egfr: {
    role: 'Estimated kidney filtration',
    whyCare:
      'Estimates how efficiently your kidneys filter waste from blood, calculated from creatinine, age, and sex. Muscular adults can occasionally read slightly lower on creatinine-based eGFR despite healthy kidneys.',
  },
  urea: {
    role: 'Protein breakdown waste',
    whyCare:
      'Urea carries nitrogen waste from protein metabolism out through the kidneys. It rises with higher protein intake or mild dehydration as well as kidney strain.',
  },
  'uric acid': {
    role: 'Gout & metabolic marker',
    whyCare:
      'The end product of breaking down purines from food and normal cell turnover. High levels can form painful gout crystals in joints and often track with metabolic strain.',
  },

  // Thyroid & Hormones
  tsh: {
    role: 'Thyroid thermostat signal',
    whyCare:
      'Your pituitary sends TSH to tell the thyroid how hard to work. It is the primary screen for thyroid function (both underactive and overactive thyroid), rising when thyroid hormone output dips and falling when output runs high.',
  },
  'free t4': {
    role: 'Unbound thyroid reserve',
    whyCare:
      'The free storage hormone released by your thyroid, converted into active T3 in tissues. Read alongside TSH to confirm steady thyroid output.',
  },
  'free t3': {
    role: 'Active metabolic hormone',
    whyCare:
      'The active thyroid hormone that sets cellular metabolic rate across tissues.',
  },
  testosterone: {
    role: 'Total androgen hormone',
    whyCare:
      'Supports muscle maintenance, bone density, red blood cell production, and mood. Levels peak in the morning and vary with sleep and stress.',
  },
  'free testosterone': {
    role: 'Active unbound testosterone',
    whyCare:
      'The 1–2% fraction of testosterone not bound to SHBG that can directly enter cells and act.',
  },
  shbg: {
    role: 'Sex-hormone binding protein',
    whyCare:
      'Binds testosterone and estrogen in blood, governing how much stays bioavailable to tissues.',
  },
  psa: {
    role: 'Prostate screening protein',
    whyCare:
      'A protein produced by the prostate gland. Tracking a calm baseline over time helps spot meaningful changes early, though benign enlargement and inflammation can also raise it.',
  },

  // Hematology
  hemoglobin: {
    role: 'Oxygen-carrying blood protein',
    whyCare:
      'Hemoglobin carries oxygen from your lungs to muscles and organs. Low values define anemia and cause fatigue; healthy levels support aerobic endurance.',
  },
  haemoglobin: {
    role: 'Oxygen-carrying blood protein',
    whyCare:
      'Hemoglobin carries oxygen from your lungs to muscles and organs. Low values define anemia and cause fatigue; healthy levels support aerobic endurance.',
  },
  hematocrit: {
    role: 'Red-cell share of blood',
    whyCare:
      'The percentage of blood volume made up of red blood cells. Tracks closely with hemoglobin and hydration.',
  },
  platelets: {
    role: 'Blood clotting cells',
    whyCare:
      'Cell fragments that form clots to seal vessel injuries. Both unusually low and high counts are monitored on routine complete blood counts.',
  },
  'white cell count': {
    role: 'Immune defense cells',
    whyCare:
      'Total circulating white blood cells that defend against infection and respond to inflammation or physical stress.',
  },
  'white blood cells': {
    role: 'Immune defense cells',
    whyCare:
      'Total circulating white blood cells that defend against infection and respond to inflammation or physical stress.',
  },
  'white blood cell count': {
    role: 'Immune defense cells',
    whyCare:
      'Total circulating white blood cells that defend against infection and respond to inflammation or physical stress.',
  },
  'red cell count': {
    role: 'Circulating red blood cells',
    whyCare: 'Total count of oxygen-carrying red blood cells per volume of blood.',
  },
  mcv: {
    role: 'Average red cell size',
    whyCare:
      'Measures average red blood cell volume. Smaller cells can suggest iron deficiency; larger cells can point toward B12 or folate deficiency.',
  },

  // Muscle & Screening
  'creatine kinase': {
    role: 'Muscle-breakdown enzyme',
    whyCare:
      'Creatine kinase leaks out of muscle fibers whenever they repair micro-tears. In sedentary adults an elevated value can signal muscle injury, thyroid imbalance, or medication side effects, while strenuous training routinely raises it for 4–7 days.',
  },
  'eye pressure': {
    role: 'Fluid pressure inside eye',
    whyCare:
      'Intraocular pressure is the main modifiable risk factor for glaucoma, a silent optic-nerve condition monitored at routine eye exams.',
  },
  'systolic blood pressure': {
    role: 'Peak heartbeat pressure',
    whyCare:
      'Arterial pressure as the heart contracts — one of the strongest modifiable predictors of long-term cardiovascular and kidney health.',
  },
  'diastolic blood pressure': {
    role: 'Resting vessel pressure',
    whyCare:
      'Arterial pressure between heartbeats while the heart refills.',
  },
  sodium: {
    role: 'Fluid & nerve electrolyte',
    whyCare:
      'Regulates fluid balance and nerve conduction, held tightly in range by the kidneys.',
  },
  potassium: {
    role: 'Heart & muscle electrolyte',
    whyCare:
      'Essential for steady heart rhythm and muscle contraction; both low and high values matter clinically.',
  },
}

export type LabPriority = 'attention' | 'explained' | 'normal'

export interface DnaBridge {
  label: string
  text: string
  entryKeys: string[]
  insightId?: number
}

export interface EnrichedBiomarker {
  id: string
  trend: BiomarkerTrend
  latest: BiomarkerTrend['data_points'][number]
  previous: BiomarkerTrend['data_points'][number] | null
  range: { low: number | null; high: number | null; comparator: string | null }
  unitDisplay: string
  category: string
  role: string
  whyCare: string
  medlineUrl?: string
  priority: LabPriority
  isCritical: boolean
  isActiveFlag: boolean
  outDir: 'high' | 'low' | 'abnormal' | null
  statusLabel: string | null
  isDriftingUp: boolean
  isDriftingDown: boolean
  isStaleFlag: boolean
  isImprovingFlag: boolean
  deltaPct: number | null
  rowNote: string | null
  briefSummary: string
  meaning: string
  advice: string[]
  dna: DnaBridge | null
}

export interface NextDrawItem {
  id: string
  title: string
  why: string
  biomarkerName: string
}

export interface LabsBriefResult {
  items: EnrichedBiomarker[]
  attention: EnrichedBiomarker[]
  explained: EnrichedBiomarker[]
  inRange: EnrichedBiomarker[]
  nextDraw: NextDrawItem[]
  dnaLinkedCount: number
}

export interface EnrichOptions {
  /** blood_test_results.id values marked critical or panic by the lab. */
  criticalResultIds?: ReadonlySet<number>
  /** Lowercased biomarker names whose current result is marked critical. */
  criticalBiomarkerNames?: ReadonlySet<string>
}

interface CompanionSnapshot {
  val: number | null
  flag: BloodFlag
  name: string
  unit: string
  date: string
  hasRange: boolean
  out: boolean
}

function normKey(s: string | null | undefined): string {
  return (s || '').trim().toLowerCase()
}

function normUnit(u: string | null | undefined): string {
  return (u || '').trim().toLowerCase().replace(/[µμ]/g, 'u')
}

function slugId(raw: string): string {
  const s = raw.toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '')
  return s || 'item'
}

function resolveCanonicalId(trend: BiomarkerTrend): string {
  const cid = normKey(trend.canonical_id)
  if (cid) return cid
  const nameKey = normKey(trend.biomarker_name)
  if (Object.hasOwn(NAME_TO_CANON_ALIAS, nameKey)) {
    return NAME_TO_CANON_ALIAS[nameKey]
  }
  return ''
}

function daysBetween(aIso: string, bIso: string): number {
  const ta = Date.parse(aIso.slice(0, 10))
  const tb = Date.parse(bIso.slice(0, 10))
  if (!Number.isFinite(ta) || !Number.isFinite(tb)) return 0
  return Math.round((tb - ta) / 86_400_000)
}

export function isOutOfRange(
  val: number | null | undefined,
  range: { low: number | null; high: number | null; comparator?: string | null },
  flag: BloodFlag,
): { out: boolean; dir: 'high' | 'low' | 'abnormal' | null } {
  if (flag === 'H') return { out: true, dir: 'high' }
  if (flag === 'L') return { out: true, dir: 'low' }
  if (flag === 'A') return { out: true, dir: 'abnormal' }
  if (val != null && Number.isFinite(val)) {
    if (range.high != null) {
      if (range.comparator === '<' ? val >= range.high : val > range.high) {
        return { out: true, dir: 'high' }
      }
    }
    if (range.low != null) {
      if (range.comparator === '>' ? val <= range.low : val < range.low) {
        return { out: true, dir: 'low' }
      }
    }
  }
  return { out: false, dir: null }
}

/** Evaluate an individual historical point strictly against its OWN lab flag and reference bounds. */
export function isPointOutOfRange(
  pt: BiomarkerTrend['data_points'][number],
): { out: boolean; dir: 'high' | 'low' | 'abnormal' | null } {
  return isOutOfRange(
    pt.value,
    { low: pt.range_low, high: pt.range_high, comparator: pt.range_comparator ?? null },
    pt.flag,
  )
}

function ordinalPct(n: number): string {
  const r = Math.round(n)
  const mod100 = r % 100
  if (mod100 >= 11 && mod100 <= 13) return `${r}th`
  return `${r}${({ 1: 'st', 2: 'nd', 3: 'rd' } as Record<number, string>)[r % 10] ?? 'th'}`
}

function formatValWithUnit(val: number | null | undefined, unit?: string | null): string {
  const v = formatResultValue(val)
  return unit ? `${v} ${unit}` : v
}

function lookupGuide(trend: BiomarkerTrend): { role: string; whyCare: string; medlineUrl?: string } {
  const nameKey = normKey(trend.biomarker_name)
  const canonKey = normKey(trend.canonical_id).replace(/_/g, ' ')
  const guide =
    (Object.hasOwn(BIOMARKER_GUIDES, nameKey) ? BIOMARKER_GUIDES[nameKey] : undefined) ||
    (Object.hasOwn(BIOMARKER_GUIDES, canonKey) ? BIOMARKER_GUIDES[canonKey] : undefined)
  const mp = biomarkerInfo(trend.biomarker_name)
  if (guide) {
    return { role: guide.role, whyCare: guide.whyCare, medlineUrl: mp?.url }
  }
  if (mp) {
    return {
      role: trend.category || 'Lab biomarker',
      whyCare: mp.blurb,
      medlineUrl: mp.url,
    }
  }
  return {
    role: trend.category || 'Lab biomarker',
    whyCare: `${trend.biomarker_name} is a laboratory biomarker tracked across your uploaded reports to monitor trends over time against its reference range.`,
  }
}

function exactAliasSet(trend: BiomarkerTrend): Set<string> {
  const set = new Set<string>()
  const nameKey = normKey(trend.biomarker_name)
  const cid = resolveCanonicalId(trend)
  if (nameKey) set.add(nameKey)
  if (cid) {
    set.add(cid)
    set.add(cid.replace(/_/g, ' '))
    for (const [alias, target] of Object.entries(NAME_TO_CANON_ALIAS)) {
      if (target === cid) set.add(alias)
    }
  }
  return set
}

function findMatchingPriors(trend: BiomarkerTrend, priorEntries: PriorPhenotypeEntry[]): PriorPhenotypeEntry[] {
  const keys = new Set<string>()
  const cid = resolveCanonicalId(trend)
  if (cid && Object.hasOwn(PRIOR_KEYS_BY_BIOMARKER, cid)) {
    for (const k of PRIOR_KEYS_BY_BIOMARKER[cid]) keys.add(k)
  }
  return priorEntries.filter((e) => keys.has(e.entry_key) && e.prior_available)
}

function findMatchingReconciliation(trend: BiomarkerTrend, reconciliations: Reconciliation[]): Reconciliation | null {
  const aliases = exactAliasSet(trend)
  if (!aliases.size) return null
  for (const rec of reconciliations) {
    if (
      rec.labs.some((l) => {
        const lm = normKey(l.marker)
        return Boolean(lm) && aliases.has(lm)
      })
    ) {
      return rec
    }
  }
  return null
}

function findLinkedInsight(trend: BiomarkerTrend, insights: Insight[]): Insight | null {
  const aliases = exactAliasSet(trend)
  if (!aliases.size) return null
  for (const ins of insights) {
    if (
      (ins.live_measurements ?? []).some((m) => {
        const mm = normKey(m.marker)
        return Boolean(mm) && aliases.has(mm)
      })
    ) {
      return ins
    }
  }
  return null
}

function isReducedSlco1b1(entry: PriorPhenotypeEntry | undefined): boolean {
  if (!entry || !entry.prior_available) return false
  if (entry.prior_value?.level === 'high') return true
  const pheno = (entry.prior_value?.pgx?.phenotype || '').toLowerCase()
  return pheno.includes('decreased') || pheno.includes('poor')
}

function isReducedUgt1a1(entry: PriorPhenotypeEntry | undefined): boolean {
  if (!entry || !entry.prior_available) return false
  return entry.prior_value?.level === 'high'
}

function buildDnaBridge(
  trend: BiomarkerTrend,
  matchedPriors: PriorPhenotypeEntry[],
  reconciliation: Reconciliation | null,
  linkedInsight: Insight | null,
): DnaBridge | null {
  if (!matchedPriors.length && !reconciliation && !linkedInsight) return null

  const cid = resolveCanonicalId(trend)
  const labelParts: string[] = []
  const textParts: string[] = []
  const entryKeys: string[] = []

  for (const p of matchedPriors) {
    entryKeys.push(p.entry_key)
    const pgx = p.prior_value?.pgx
    const prs = p.prior_value?.prs
    const sites = p.prior_value?.sites

    if (pgx) {
      labelParts.push(`${pgx.gene} ${pgx.diplotype}${pgx.phenotype ? ` (${pgx.phenotype})` : ''}`)
    } else if (prs && typeof prs.percentile === 'number') {
      labelParts.push(`${p.prior_label || p.entry_key} (${ordinalPct(prs.percentile)} pct)`)
    } else if (sites && sites.length > 0) {
      const sSummary = sites
        .map((s) => `${s.name || s.rsid} ${s.alleles || (s.copies === 0 ? 'clear' : `${s.copies} copies`)}`)
        .join(', ')
      labelParts.push(sSummary)
    }

    if (p.entry_key === 'ugt1a1_bilirubin') {
      if (isReducedUgt1a1(p)) {
        const callDesc = pgx
          ? `${pgx.gene} ${pgx.diplotype}${pgx.phenotype ? ` (${pgx.phenotype})` : ''}`
          : 'a UGT1A1 reduced-clearance variant'
        textParts.push(
          `You carry ${callDesc}, which slows bilirubin clearance and is consistent with a benign Gilbert pattern when liver enzymes and blood counts are normal. Confirm once with your clinician (including fractionated bilirubin if not previously checked), keep it on file for specialist drug dosing such as irinotecan or atazanavir, and reassess if liver enzymes rise or symptoms occur.`,
        )
      }
    } else if (p.entry_key === 'slco1b1_lipids') {
      if (isReducedSlco1b1(p)) {
        const callDesc = pgx
          ? `${pgx.gene} ${pgx.diplotype}${pgx.phenotype ? ` (${pgx.phenotype})` : ''}`
          : 'a reduced-function SLCO1B1 variant'
        if (cid === 'creatine_kinase') {
          textParts.push(
            `You carry ${callDesc}, which increases muscle sensitivity to certain statins. Having a rested creatine kinase baseline on record makes future monitoring much clearer if a statin is ever prescribed.`,
          )
        } else {
          textParts.push(
            `You carry ${callDesc}${pgx ? ' (CPIC guideline call)' : ''}. If you and your doctor ever consider a statin, share this result so they pick a better-tolerated option and starting dose (typically avoiding simvastatin/lovastatin).`,
          )
        }
      }
    } else if (p.entry_key === 'ldl_prs' && prs) {
      const pct = Math.round(prs.percentile)
      if (pct >= 75) {
        textParts.push(`Your LDL polygenic score sits at the ${ordinalPct(pct)} percentile, meaning genetics nudges your baseline LDL higher than average.`)
      } else if (pct <= 25) {
        textParts.push(`Your LDL polygenic score is low (${ordinalPct(pct)} percentile), so elevated readings are more likely driven by diet or lifestyle than common genetics.`)
      }
    } else if (p.entry_key === 'cad_prs' && prs) {
      const pct = Math.round(prs.percentile)
      textParts.push(
        pct <= 35
          ? `Your coronary artery disease polygenic score is lower than average (${ordinalPct(pct)} percentile), though causal blood markers like ApoB and Lipoprotein(a) still act independently.`
          : pct >= 80
            ? `Your coronary artery disease polygenic score is elevated (${ordinalPct(pct)} percentile), making tight ApoB and blood-pressure control higher leverage.`
            : `Your coronary artery disease polygenic score sits near average (${ordinalPct(pct)} percentile).`,
      )
    } else if (p.entry_key === 'lpa_variants' && sites && sites.length > 0) {
      const copies = sites.reduce((acc, s) => acc + (s.copies ?? 0), 0)
      textParts.push(
        copies > 0
          ? `Genetic variants associated with elevated Lipoprotein(a) were detected; a direct blood Lp(a) measurement clarifies your actual level.`
          : `No major common LPA risk alleles were detected at the assayed sites; a one-time blood Lp(a) test remains the gold standard because kringle-repeat length is not captured by single SNPs alone.`,
      )
    } else if (p.entry_key === 't2d_prs' && prs) {
      const pct = Math.round(prs.percentile)
      textParts.push(
        pct >= 80
          ? `Your type 2 diabetes polygenic score is elevated (${ordinalPct(pct)} percentile), making regular HbA1c and fasting glucose tracking especially useful.`
          : pct <= 25
            ? `Your type 2 diabetes polygenic score is low (${ordinalPct(pct)} percentile), though lifestyle and body composition remain the main drivers of blood sugar.`
            : `Your type 2 diabetes polygenic score sits near average (${ordinalPct(pct)} percentile).`,
      )
    } else if (p.entry_key === 'hfe' && sites && sites.length > 0) {
      const c282y = sites.find((s) => (s.name || '').toUpperCase().includes('C282Y') || s.rsid === 'rs1800562')
      if (c282y && c282y.copies === 0) {
        textParts.push(`No hereditary hemochromatosis HFE C282Y variant was detected (${c282y.alleles || 'reference'}).`)
      } else if (c282y && c282y.copies === 1) {
        textParts.push(`You carry 1 copy (heterozygous) of HFE C282Y — a single copy rarely causes iron overload on its own, though periodic iron and ferritin monitoring is reasonable if readings stay elevated.`)
      } else if (c282y && (c282y.copies ?? 0) >= 2) {
        textParts.push(`You carry 2 copies (homozygous) of HFE C282Y, which significantly increases hereditary iron-overload risk — review fasting Transferrin Saturation and Ferritin with your clinician.`)
      }
    } else if (p.entry_key === 'pnpla3_liver' && sites && sites.length > 0) {
      const s = sites[0]
      if ((s.copies ?? 0) > 0) {
        textParts.push(`You carry ${s.copies} ${s.copies === 1 ? 'copy' : 'copies'} of PNPLA3 I148M, which increases sensitivity to liver-fat accumulation — worth keeping in mind if ALT trends upward.`)
      } else {
        textParts.push(`PNPLA3 I148M is reference (no elevated genetic liver-fat variant detected at this site).`)
      }
    } else if (p.entry_key === 'mthfr_homocysteine' && sites && sites.length > 0) {
      const copies = sites.reduce((acc, s) => acc + (s.copies ?? 0), 0)
      textParts.push(
        copies >= 2
          ? `Homozygous MTHFR variation can mildly slow folate processing and nudge homocysteine upward when dietary folate is low — your measured homocysteine and folate show how it plays out in practice.`
          : `MTHFR genetics evaluated (${p.status.replace(/-/g, ' ')}); measured folate and homocysteine are the practical guide.`,
      )
    } else if (p.entry_key === 'vitd_variants' && sites && sites.length > 0) {
      textParts.push(`Vitamin D binding-protein genetics evaluated (${p.status.replace(/-/g, ' ')}).`)
    } else if (p.entry_key === 'vte' && sites && sites.length > 0) {
      const copies = sites.reduce((acc, s) => acc + (s.copies ?? 0), 0)
      textParts.push(
        copies > 0
          ? `A genetic clotting-risk variant was detected; share this with clinicians in situations that raise clot risk (such as surgery, prolonged immobility, or hormone therapy).`
          : `No common Factor V Leiden / prothrombin clotting variants were detected at the assayed sites.`,
      )
    } else if (p.entry_key === 'glaucoma_prs' && prs) {
      const pct = Math.round(prs.percentile)
      if (pct >= 80) {
        textParts.push(`Your glaucoma polygenic score sits at the ${ordinalPct(pct)} percentile — worth mentioning at routine dilated eye exams.`)
      }
    } else if (p.entry_key === 'iop_prs' && prs) {
      const pct = Math.round(prs.percentile)
      if (pct >= 80) {
        textParts.push(`Your intraocular pressure polygenic score sits at the ${ordinalPct(pct)} percentile — worth tracking exact eye pressure (mmHg) at routine optometry visits.`)
      }
    }
  }

  if (reconciliation) {
    if (!labelParts.length) labelParts.push(`Reconciled ${reconciliation.label || reconciliation.topic} findings`)
    textParts.push(reconciliation.explanation)
  } else if (!textParts.length && linkedInsight) {
    labelParts.push(linkedInsight.title)
    textParts.push(linkedInsight.summary || linkedInsight.verdict)
  }

  if (!textParts.length) return null

  return {
    label: labelParts.slice(0, 3).join(' · ') || 'DNA context',
    text: textParts.join(' '),
    entryKeys,
    insightId: linkedInsight?.id,
  }
}

export function enrichBiomarkers(
  trends: BiomarkerTrend[],
  priorEntries: PriorPhenotypeEntry[] = [],
  insightsData?: InsightsResponse | null,
  latestPanelDate?: string | null,
  options?: EnrichOptions,
): LabsBriefResult {
  const reconciliations = insightsData?.reconciliations ?? []
  const allInsights = (insightsData?.domains ?? []).flatMap((d) => d.insights ?? [])
  const criticalResultIds = options?.criticalResultIds
  const criticalBiomarkerNames = options?.criticalBiomarkerNames

  // Reference latest date across all trends if latestPanelDate not provided
  const globalLatestDate =
    latestPanelDate ||
    trends.reduce<string>((acc, t) => {
      const d = t.data_points[t.data_points.length - 1]?.date || ''
      return d > acc ? d : acc
    }, '')

  // Quick lookup for companion markers (e.g. GGT/ALT/AST/ALP for Bilirubin, Ferritin for TSAT, ApoB for LDL)
  const latestByCanon = new Map<string, CompanionSnapshot>()
  for (const t of trends) {
    if (t.unresolved) continue
    const lp = t.data_points[t.data_points.length - 1]
    if (!lp) continue
    const cid = resolveCanonicalId(t)
    const key = cid || normKey(t.biomarker_name)
    const r = deriveRange(t)
    const lpRange =
      lp.range_low != null || lp.range_high != null
        ? { low: lp.range_low, high: lp.range_high, comparator: lp.range_comparator ?? null }
        : r
    const out = isOutOfRange(lp.value, lpRange, lp.flag).out
    const hasRange = lpRange.low != null || lpRange.high != null
    const unit = t.unit || ''
    latestByCanon.set(key, {
      val: lp.value,
      flag: lp.flag,
      name: t.biomarker_name,
      unit,
      date: lp.date,
      hasRange,
      out,
    })
  }

  const items: EnrichedBiomarker[] = []

  for (const rawTrend of trends) {
    if (!rawTrend.data_points.length) continue
    // Hydrate critical flags onto historical data points when supplied via criticalResultIds
    const hasHydratedCritical =
      Boolean(criticalResultIds?.size) &&
      rawTrend.data_points.some((p) => !p.critical && p.result_id != null && criticalResultIds!.has(p.result_id))
    const trend: BiomarkerTrend = hasHydratedCritical
      ? {
          ...rawTrend,
          data_points: rawTrend.data_points.map((p) =>
            p.result_id != null && criticalResultIds!.has(p.result_id) ? { ...p, critical: true } : p,
          ),
        }
      : rawTrend
    const pts = trend.data_points
    const latest = pts[pts.length - 1]
    const previous = pts.length > 1 ? pts[pts.length - 2] : null
    const first = pts[0]
    const range = deriveRange(trend)
    const latestRange =
      latest.range_low != null || latest.range_high != null
        ? { low: latest.range_low, high: latest.range_high, comparator: latest.range_comparator ?? null }
        : range
    const unitDisplay = trend.unit && !trend.unresolved ? trend.unit : ''
    const { role, whyCare, medlineUrl } = lookupGuide(trend)
    const cid = resolveCanonicalId(trend)
    const nameKey = normKey(trend.biomarker_name)

    const isCritical = Boolean(
      latest.critical ||
        (latest.result_id != null && criticalResultIds?.has(latest.result_id)) ||
        criticalBiomarkerNames?.has(nameKey),
    )

    const rawOut = isOutOfRange(latest.value, latestRange, latest.flag)
    const outInfo: { out: boolean; dir: 'high' | 'low' | 'abnormal' | null } = isCritical && !rawOut.out
      ? { out: true, dir: 'abnormal' }
      : rawOut

    const deltaPct =
      latest.value != null &&
      Number.isFinite(latest.value) &&
      previous?.value != null &&
      Number.isFinite(previous.value) &&
      previous.value !== 0
        ? Math.round(((latest.value - previous.value) / Math.abs(previous.value)) * 100)
        : null

    // Stale flag: flagged on latest draw for this marker, and global labs have moved on by >= 240 days
    const daysBehind = globalLatestDate && latest.date ? daysBetween(latest.date, globalLatestDate) : 0
    const isStaleFlag = outInfo.out && daysBehind >= 240

    // Improving flag: currently out of range high but dropped >= 8% from prior draw (or low and rose >= 8%)
    const isImprovingFlag =
      outInfo.out &&
      !isCritical &&
      deltaPct != null &&
      ((outInfo.dir === 'high' && deltaPct <= -8) || (outInfo.dir === 'low' && deltaPct >= 8))

    // Direction-aware in-range drift: >= 3 finite points, currently in range, moved markedly toward a clinically concerning bound
    let isDriftingUp = false
    let isDriftingDown = false
    const finitePts = pts.filter((p) => p.value != null && Number.isFinite(p.value))
    if (!outInfo.out && finitePts.length >= 3 && latest.value != null && first.value != null) {
      const spanRatio = first.value > 0 ? (latest.value - first.value) / first.value : 0
      if (DRIFT_UP_CONCERNING.has(cid) && latestRange.high != null) {
        const floor = latestRange.low ?? 0
        const posInCorridor = (latest.value - floor) / Math.max(1e-6, latestRange.high - floor)
        if (spanRatio >= 0.45 && posInCorridor >= 0.8 && (previous?.value == null || latest.value >= previous.value)) {
          isDriftingUp = true
        }
      }
      if (DRIFT_DOWN_CONCERNING.has(cid) && latestRange.low != null) {
        if (latestRange.high != null) {
          const posInCorridor = (latest.value - latestRange.low) / Math.max(1e-6, latestRange.high - latestRange.low)
          if (spanRatio <= -0.35 && posInCorridor <= 0.18 && (previous?.value == null || latest.value <= previous.value)) {
            isDriftingDown = true
          }
        } else {
          // One-sided lower-bound range (e.g., eGFR > 60 or HDL > 1.0)
          if (
            spanRatio <= -0.25 &&
            latest.value <= latestRange.low * 1.25 &&
            (previous?.value == null || latest.value <= previous.value)
          ) {
            isDriftingDown = true
          }
        }
      }
    }

    const matchedPriors = findMatchingPriors(trend, priorEntries)
    const reconciliation = findMatchingReconciliation(trend, reconciliations)
    const linkedInsight = findLinkedInsight(trend, allInsights)
    const dna = buildDnaBridge(trend, matchedPriors, reconciliation, linkedInsight)
    const slcoPrior = matchedPriors.find((p) => p.entry_key === 'slco1b1_lipids')
    const hasReducedSlco = isReducedSlco1b1(slcoPrior)

    // Determine whether a non-critical out-of-range flag has clear benign/contextual explanation
    let isBenignExplained = false
    let explainedReason: 'dna' | 'training' | null = null

    // 1. UGT1A1 Gilbert pattern explaining mildly elevated TOTAL bilirubin (never Direct/Conjugated)
    const isTotalBilirubin = cid === 'bilirubin' && (nameKey === 'bilirubin' || nameKey === 'total bilirubin' || normKey(trend.canonical_id) === 'bilirubin')
    if (!isCritical && !trend.unresolved && outInfo.out && outInfo.dir === 'high' && isTotalBilirubin && latest.value != null && Number.isFinite(latest.value)) {
      const ugt = matchedPriors.find((p) => p.entry_key === 'ugt1a1_bilirubin')
      const uNorm = normUnit(trend.unit)
      const withinCap =
        uNorm === 'umol/l'
          ? latest.value <= 60
          : uNorm === 'mg/dl'
            ? latest.value <= 3.5
            : false

      const liverEnzymes = ['alt', 'ast', 'ggt', 'alp', 'alkaline_phosphatase']
        .map((k) => latestByCanon.get(k))
        .filter((e): e is CompanionSnapshot => Boolean(e))
      const anyLiverOut = liverEnzymes.some((e) => e.out)
      const hasRecentNormalLiverEnzyme = liverEnzymes.some(
        (e) =>
          !e.out &&
          e.hasRange &&
          Boolean(e.date) &&
          Boolean(latest.date) &&
          Math.abs(daysBetween(e.date, latest.date)) <= 90,
      )

      if (isReducedUgt1a1(ugt) && withinCap && !anyLiverOut && hasRecentNormalLiverEnzyme) {
        isBenignExplained = true
        explainedReason = 'dna'
      }
    }

    // 2. Mild single-draw Creatine Kinase elevation (< 500 U/L, verified U/L unit, not persistent across >= 2 draws)
    if (!isCritical && !trend.unresolved && outInfo.out && outInfo.dir === 'high' && cid === 'creatine_kinase' && latest.value != null && Number.isFinite(latest.value)) {
      const uNorm = normUnit(trend.unit)
      const validCkUnit = uNorm === 'u/l' || uNorm === 'iu/l'
      const elevatedCount = pts.filter((p) => isPointOutOfRange(p).out).length
      if (validCkUnit && latest.value < 500 && elevatedCount <= 1) {
        isBenignExplained = true
        explainedReason = 'training'
      }
    }

    // Assign priority tier — NEVER demote an active out-of-range flag into "In range" (normal)
    let priority: LabPriority = 'normal'
    if (isCritical) {
      priority = 'attention'
    } else if (isBenignExplained) {
      priority = 'explained'
    } else if (outInfo.out || isDriftingUp || isDriftingDown) {
      priority = 'attention'
    }

    const isActiveFlag = isCritical || (outInfo.out && priority !== 'explained')
    const dirLabel = outInfo.dir === 'low' ? 'Low' : outInfo.dir === 'high' ? 'High' : outInfo.dir === 'abnormal' ? 'Abnormal' : null
    const statusLabel = isCritical ? 'Critical' : outInfo.out ? dirLabel : null

    // Concise row note (only when genuinely informative — normal steady markers stay empty!)
    let rowNote: string | null = null
    if (isCritical) {
      rowNote = 'Critical'
    } else if (priority === 'explained') {
      rowNote = explainedReason === 'dna' ? 'Explained by DNA' : 'Possible training context'
    } else if (outInfo.out) {
      if (isStaleFlag) rowNote = `${dirLabel} · needs repeat`
      else if (isImprovingFlag) rowNote = `${dirLabel} · improving`
      else if (outInfo.dir === 'high' && latest.value != null && latestRange.high != null && latest.value <= latestRange.high * 1.08) {
        rowNote = 'Borderline high'
      } else {
        rowNote = dirLabel
      }
    } else if (isDriftingUp) {
      rowNote = 'Drifting up'
    } else if (isDriftingDown) {
      rowNote = 'Drifting down'
    } else if (deltaPct != null && Math.abs(deltaPct) >= 15 && cid === 'apolipoprotein_b') {
      rowNote = deltaPct < 0 ? `Down ${Math.abs(deltaPct)}%` : `Up ${deltaPct}%`
    }

    // Build human-readable "What your result means" & briefSummary & advice
    const valStr = formatValWithUnit(latest.value, unitDisplay)
    const refStr = formatRange(latestRange.low, latestRange.high, latestRange.comparator)
    const { briefSummary, meaning, advice } = buildNarrative({
      trend,
      cid,
      valStr,
      refStr,
      latest,
      previous,
      first,
      ptsCount: pts.length,
      outInfo,
      isCritical,
      isStaleFlag,
      isImprovingFlag,
      isDriftingUp,
      isDriftingDown,
      isBenignExplained,
      explainedReason,
      deltaPct,
      hasReducedSlco,
      reconciliation,
      latestByCanon,
    })

    items.push({
      id: trend.canonical_id || trend.biomarker_name,
      trend,
      latest,
      previous,
      range,
      unitDisplay,
      category: trend.category || 'Other',
      role,
      whyCare,
      medlineUrl,
      priority,
      isCritical,
      isActiveFlag,
      outDir: outInfo.dir,
      statusLabel,
      isDriftingUp,
      isDriftingDown,
      isStaleFlag,
      isImprovingFlag,
      deltaPct,
      rowNote,
      briefSummary,
      meaning,
      advice,
      dna,
    })
  }

  // Sort within categories consistently
  const catRank = (cat: string) => {
    const idx = CATEGORY_ORDER.indexOf(cat)
    return idx === -1 ? 999 : idx
  }
  items.sort((a, b) => {
    const cd = catRank(a.category) - catRank(b.category)
    if (cd !== 0) return cd
    return a.trend.biomarker_name.localeCompare(b.trend.biomarker_name)
  })

  // Sort attention items: critical first, then active out-of-range (stale & non-improving first), then drifting
  const attention = items
    .filter((i) => i.priority === 'attention')
    .sort((a, b) => {
      const score = (x: EnrichedBiomarker) =>
        (x.isCritical ? 1000 : 0) +
        (x.isActiveFlag ? 100 : 0) +
        (x.isStaleFlag ? 20 : 0) +
        (x.isImprovingFlag ? 10 : 15) +
        (x.isDriftingUp || x.isDriftingDown ? 40 : 0)
      return score(b) - score(a)
    })

  const explained = items.filter((i) => i.priority === 'explained')
  const inRange = items.filter((i) => i.priority === 'normal')
  const nextDraw = buildNextDrawPrep(items, latestByCanon, priorEntries)
  const dnaLinkedCount = items.filter((i) => i.dna !== null).length

  return { items, attention, explained, inRange, nextDraw, dnaLinkedCount }
}

function buildNarrative(ctx: {
  trend: BiomarkerTrend
  cid: string
  valStr: string
  refStr: string
  latest: BiomarkerTrend['data_points'][number]
  previous: BiomarkerTrend['data_points'][number] | null
  first: BiomarkerTrend['data_points'][number]
  ptsCount: number
  outInfo: { out: boolean; dir: 'high' | 'low' | 'abnormal' | null }
  isCritical: boolean
  isStaleFlag: boolean
  isImprovingFlag: boolean
  isDriftingUp: boolean
  isDriftingDown: boolean
  isBenignExplained: boolean
  explainedReason: 'dna' | 'training' | null
  deltaPct: number | null
  hasReducedSlco: boolean
  reconciliation: Reconciliation | null
  latestByCanon: Map<string, CompanionSnapshot>
}): { briefSummary: string; meaning: string; advice: string[] } {
  const {
    trend,
    cid,
    valStr,
    refStr,
    latest,
    previous,
    first,
    ptsCount,
    outInfo,
    isCritical,
    isStaleFlag,
    isImprovingFlag,
    isDriftingUp,
    isDriftingDown,
    isBenignExplained,
    explainedReason,
    deltaPct,
    hasReducedSlco,
    reconciliation,
    latestByCanon,
  } = ctx

  const advice: string[] = []
  let briefSummary = ''
  let meaning = ''

  if (isCritical) {
    const dirWord = outInfo.dir === 'low' ? 'below' : outInfo.dir === 'high' ? 'above' : 'outside'
    briefSummary = `Marked critical by the lab at ${valStr}${refStr !== '—' ? ` (ref ${refStr})` : ''}. Contact your doctor or urgent clinical care promptly.`
    meaning = `${trend.biomarker_name} measured ${valStr}, ${dirWord} the reference range${refStr !== '—' ? ` (${refStr})` : ''}, and was flagged critical by the laboratory. Critical values require prompt clinical review rather than waiting for a routine follow-up.`
    advice.push(
      'Your lab marked this result critical — contact your doctor or urgent clinical care promptly rather than waiting for a routine panel.',
      'Seek immediate medical attention if you feel unwell or have acute symptoms.',
    )
    return { briefSummary, meaning, advice }
  }

  // Specific rich clinical narratives for key biomarkers
  if (isBenignExplained && explainedReason === 'dna' && cid === 'bilirubin') {
    const prevPhrase =
      previous?.value != null && latest.value != null && latest.value < previous.value
        ? ` and down from ${formatResultValue(previous.value)} on your prior draw`
        : ''
    briefSummary = `Mildly above the lab cutoff at ${valStr}${prevPhrase}, consistent with a benign UGT1A1 Gilbert pattern while liver enzymes stay in range.`
    meaning = `Your latest total bilirubin is ${valStr} (reference ${refStr})${prevPhrase}. With normal liver enzymes and your UGT1A1 variant on file, a mild elevation here is consistent with a benign Gilbert pattern rather than liver injury. Fasting, dehydration, or hard exercise can push bilirubin higher temporarily.`
    advice.push(
      'Confirm once with your clinician (including fractionated direct vs. indirect bilirubin if not previously checked), and reassess promptly if liver enzymes rise or symptoms such as jaundice, dark urine, or abdominal pain occur.',
      'Keep your UGT1A1 result noted for future clinicians so specialist drug dosing (such as irinotecan or atazanavir) is adjusted if ever needed.',
    )
    return { briefSummary, meaning, advice }
  }

  if (isBenignExplained && explainedReason === 'training' && cid === 'creatine_kinase') {
    briefSummary = `Mildly elevated at ${valStr} (ref ${refStr}) — commonly seen for 4–7 days after strenuous training, though a rested recheck confirms baseline.`
    meaning = `At ${valStr} (reference ${refStr}), a single mild creatine kinase elevation often reflects recent resistance or endurance training. Other causes — including statin medications, thyroid imbalance, or muscle injury — are worth keeping in mind, especially if you have muscle weakness, pain, swelling, or dark urine.`
    advice.push('Capture one reading after 4–7 full rest days from strenuous exercise so your chart has a true rested baseline.')
    advice.push('Review with your doctor promptly if you take a statin, notice persistent muscle weakness or swelling, or have dark urine.')
    if (hasReducedSlco) {
      advice.push('A rested baseline is especially useful alongside your SLCO1B1 statin-sensitivity profile if lipid medication is ever considered.')
    }
    return { briefSummary, meaning, advice }
  }

  if (cid === 'creatine_kinase' && outInfo.out && outInfo.dir === 'high') {
    briefSummary = `Elevated at ${valStr} (ref ${refStr}). Repeat after 4–7 rest days and review with your clinician to rule out muscle, medication, or thyroid causes.`
    meaning = `Creatine kinase is elevated at ${valStr} (reference ${refStr}). While heavy training can raise CK temporarily, higher or persistent elevations warrant clinical review — especially alongside statin use, thyroid status, muscle weakness, swelling, or dark urine.`
    advice.push(
      'Discuss this result with your clinician and recheck after 4–7 full rest days from strenuous exercise (sooner if you have muscle pain, weakness, swelling, or dark urine).',
    )
    if (hasReducedSlco) {
      advice.push('Share your SLCO1B1 pharmacogenomic call if you currently take or are considering a statin.')
    }
    return { briefSummary, meaning, advice }
  }

  if (cid === 'alt') {
    if (isDriftingUp && first.value != null && latest.value != null) {
      const ggt = latestByCanon.get('ggt')
      const ggtNote = ggt && !ggt.out && ggt.val != null ? ` Reassuringly, GGT is in range at ${formatValWithUnit(ggt.val, ggt.unit)}.` : ''
      briefSummary = `An enzyme inside liver cells that leaks into blood when those cells are irritated — or after heavy workouts. Still inside the ${refStr} cutoff at ${valStr}, but it has climbed from ${formatResultValue(first.value)} across ${ptsCount} draws.`
      meaning = `A standard lab report won’t flag ${valStr} because it sits inside the ${refStr} cutoff. What matters is the trajectory: your reading climbed from ${formatResultValue(first.value)} to ${formatResultValue(latest.value)} across ${ptsCount} draws.${ggtNote} In active adults, strenuous training can nudge ALT upward for several days, so a rested recheck separates sore muscles from true liver strain.`
      advice.push(
        'Take 4–7 days off strenuous or heavy strength training before your next blood draw and test ALT, AST, and GGT together.',
        'If a rested draw stays near or above the upper limit, review any new supplements, medications, alcohol intake, or metabolic changes with your doctor.',
      )
      return { briefSummary, meaning, advice }
    }
  }

  if (cid === 'ldl_cholesterol' && outInfo.out && outInfo.dir === 'high') {
    const apob = latestByCanon.get('apolipoprotein_b')
    const apobStr = apob?.val != null ? formatValWithUnit(apob.val, apob.unit) : null
    const apobBit = apobStr ? ` alongside an ApoB of ${apobStr}` : ''
    if (isImprovingFlag && previous?.value != null) {
      briefSummary = `Your main plaque-forming cholesterol dropped ${Math.abs(deltaPct || 0)}% since your prior draw (${formatResultValue(previous.value)} → ${formatResultValue(latest.value)})${apobBit}, though it still sits above the ${refStr} target.`
      meaning = `At ${valStr}, LDL sits above the lab ceiling (${refStr}), so it stays on your watchlist — but moving down from ${formatResultValue(previous.value)} is real progress.${apobStr ? ` Pairing it with ApoB (${apobStr}) gives a sharper count of circulating particles.` : ''}`
    } else {
      briefSummary = `Your main plaque-forming cholesterol is above target at ${valStr} (ref ${refStr})${apobBit}. Track ApoB alongside it and discuss lifestyle or medical options with your clinician.`
      meaning = `LDL cholesterol sits above the ${refStr} target at ${valStr}.${apobStr ? ` Read it alongside your ApoB (${apobStr}) and overall cardiovascular risk.` : ''}`
    }
    advice.push(
      'Increasing soluble fiber (10–15 g/day from psyllium husk, oats, or legumes) and trimming saturated fat are the highest-yield dietary levers for lowering LDL and ApoB.',
      'If you have never checked Lipoprotein(a) [Lp(a)], add a one-time test on your next lipid panel.',
      'Recheck LDL and ApoB together in 3–6 months and review targets with your doctor.',
    )
    if (hasReducedSlco) {
      advice.push(
        'If you and your doctor ever discuss statin therapy, share your SLCO1B1 pharmacogenomic call first so they choose an appropriate drug and starting dose.',
      )
    }
    return { briefSummary, meaning, advice }
  }

  if (cid === 'transferrin_saturation' && outInfo.out) {
    const ferritin = latestByCanon.get('ferritin')
    const ferritinStr = ferritin?.val != null ? formatValWithUnit(ferritin.val, ferritin.unit) : null
    if (outInfo.dir === 'high') {
      const ferritinBit =
        ferritinStr && !ferritin!.out
          ? ` Your stored iron (Ferritin) sits steadily in range at ${ferritinStr}.`
          : ''
      briefSummary = isStaleFlag
        ? `Measures how full your blood’s iron-transport proteins are. It flagged high at ${valStr} on an older panel and hasn’t been repeated since — recheck fasting in the morning to close the loop.`
        : `Measures how full your blood’s iron-transport proteins are. Flagged high at ${valStr} (ref ${refStr}).${ferritinBit}`
      meaning = `Your latest Transferrin Saturation was ${valStr} (reference ${refStr}).${ferritinBit} Because a single non-fasting draw or iron/vitamin C supplement can spike saturation sharply, a fasting morning repeat is the standard way to verify whether this reflects a real pattern.`
      advice.push(
        'Order a fasting morning full iron panel (Ferritin, Serum Iron, TIBC, and Transferrin Saturation) on your next draw.',
        'Skip iron or vitamin C supplements for 24 hours before testing; if a confirmed fasting reading stays above range, review it with your doctor.',
      )
      if (reconciliation?.next_step) advice.push(reconciliation.next_step)
      return { briefSummary, meaning, advice }
    }
    if (outInfo.dir === 'low') {
      const ferritinBit = ferritinStr ? ` Your Ferritin measured ${ferritinStr}.` : ''
      briefSummary = isStaleFlag
        ? `Low iron saturation at ${valStr} on an older panel — recheck alongside Ferritin and a complete blood count to assess iron stores.`
        : `Iron saturation is below range at ${valStr} (ref ${refStr}), which can point toward iron deficiency or low iron availability.${ferritinBit}`
      meaning = `Your latest Transferrin Saturation measured ${valStr} (reference ${refStr}), below the typical lower bound.${ferritinBit} Low saturation is commonly evaluated alongside Ferritin, hemoglobin, and MCV to check for iron deficiency or chronic inflammation.`
      advice.push(
        'Review this result with your clinician alongside Ferritin and a complete blood count (hemoglobin and MCV) before starting any iron supplement.',
        'Repeat a fasting morning iron panel on your next draw to track recovery.',
      )
      return { briefSummary, meaning, advice }
    }
  }

  // Generic data-driven narratives for all other biomarkers
  if (outInfo.out) {
    const dirWord = outInfo.dir === 'low' ? 'below' : outInfo.dir === 'high' ? 'above' : 'outside'
    const trendPhrase =
      isImprovingFlag && previous?.value != null
        ? ` — improving from ${formatResultValue(previous.value)} on your prior draw`
        : previous?.value != null && deltaPct != null && Math.abs(deltaPct) >= 5
          ? ` (previously ${formatResultValue(previous.value)})`
          : ''
    briefSummary = `Latest reading of ${valStr} sits ${dirWord} the reference range (${refStr})${trendPhrase}.${isStaleFlag ? ' This marker has not been repeated on your more recent panels.' : ''}`
    meaning = `${trend.biomarker_name} measured ${valStr} against a reference range of ${refStr}${trendPhrase}. A single out-of-range result is a prompt to check context (fasting, hydration, exercise, medications) and confirm on a follow-up test rather than a diagnosis on its own.`
    advice.push(
      isStaleFlag
        ? `Include ${trend.biomarker_name} on your next blood panel to check whether it has returned to range.`
        : `Share this ${outInfo.dir || 'out-of-range'} result with your clinician and retest on your next panel to confirm the trend.`,
    )
  } else if (isDriftingUp || isDriftingDown) {
    const dirWord = isDriftingUp ? 'upward' : 'downward'
    briefSummary = `Still inside the ${refStr} reference range at ${valStr}, but trending ${dirWord} from ${formatResultValue(first.value)} across ${ptsCount} draws.`
    meaning = `At ${valStr}, ${trend.biomarker_name} remains inside the lab’s ${refStr} range — standard reports do not flag it. Tracking the multi-draw trajectory (${formatResultValue(first.value)} → ${formatResultValue(latest.value)} over ${ptsCount} panels) lets you spot gradual drift early.`
    advice.push(`Keep ${trend.biomarker_name} on your next routine blood panel to see whether the ${dirWord} drift stabilizes or continues.`)
  } else {
    const historyNote =
      ptsCount > 1 && first.value != null
        ? ` Across ${ptsCount} draws, readings have ranged smoothly from ${formatResultValue(first.value)} to ${formatResultValue(latest.value)}.`
        : ''
    briefSummary = `In range at ${valStr} (reference ${refStr}).`
    meaning = `${trend.biomarker_name} sits inside its reference range at ${valStr} (reference ${refStr}).${historyNote}`
    if (cid === 'creatinine') {
      advice.push('In range today. If creatinine ever edges above range alongside strength training or creatine use, ask for Cystatin C — a muscle-independent kidney filtration marker.')
    } else if (cid === 'hba1c') {
      advice.push('Healthy multi-month glucose average; continue checking annually (consider pairing with fasting insulin if not yet on file).')
    } else if (cid === 'vitamin_d') {
      advice.push('Healthy level; keep your current maintenance habits and recheck once in late winter.')
    } else {
      advice.push('Inside reference range; no immediate action needed beyond routine periodic screening.')
    }
  }

  return { briefSummary, meaning, advice }
}

function buildNextDrawPrep(
  items: EnrichedBiomarker[],
  latestByCanon: Map<string, CompanionSnapshot>,
  priorEntries: PriorPhenotypeEntry[],
): NextDrawItem[] {
  const prep: NextDrawItem[] = []
  const seen = new Set<string>()
  const add = (item: NextDrawItem) => {
    if (seen.has(item.id)) return
    seen.add(item.id)
    prep.push(item)
  }

  // 1. Missing one-time Lp(a) when user has high LDL (or lipid genetics)
  const ldl = items.find((i) => resolveCanonicalId(i.trend) === 'ldl_cholesterol')
  const hasLpa = latestByCanon.has('lipoprotein_a') || latestByCanon.has('lipoprotein_a_mass')
  const hasLipidGeneticTrigger = priorEntries.some((p) => p.prior_available && (p.entry_key === 'lpa_variants' || p.entry_key === 'cad_prs'))
  if (ldl && !hasLpa && ((ldl.isActiveFlag && ldl.outDir === 'high') || hasLipidGeneticTrigger)) {
    add({
      id: 'prep-lpa',
      title: 'Add a one-time Lipoprotein(a) [Lp(a)] blood test',
      why: 'Measures an inherited cholesterol particle standard lipid panels miss, completing your baseline alongside LDL and ApoB.',
      biomarkerName: ldl.trend.biomarker_name,
    })
  }

  // 2. Active Transferrin Saturation flag (high vs low tailored copy)
  const tsat = items.find((i) => resolveCanonicalId(i.trend) === 'transferrin_saturation' && i.isActiveFlag)
  if (tsat) {
    if (tsat.outDir === 'low') {
      add({
        id: 'prep-tsat',
        title: 'Review low Transferrin Saturation alongside Ferritin and CBC',
        why: 'Clarifies iron stores and checks for iron deficiency before deciding on any supplementation with your doctor.',
        biomarkerName: tsat.trend.biomarker_name,
      })
    } else {
      add({
        id: 'prep-tsat',
        title: 'Repeat a fasting morning full iron panel (including Transferrin Saturation)',
        why: tsat.isStaleFlag
          ? 'Verifies whether your earlier high reading was a one-off non-fasting spike or a persistent pattern.'
          : 'Confirms your iron saturation under clean fasting morning conditions alongside Ferritin and TIBC.',
        biomarkerName: tsat.trend.biomarker_name,
      })
    }
  }

  // 3. Rested draw for drifting/high ALT or elevated Creatine Kinase
  const altWatch = items.find((i) => resolveCanonicalId(i.trend) === 'alt' && (i.isDriftingUp || (i.isActiveFlag && i.outDir === 'high')))
  const ckHigh = items.find((i) => resolveCanonicalId(i.trend) === 'creatine_kinase' && i.priority !== 'normal' && i.outDir === 'high')
  if (altWatch || ckHigh) {
    add({
      id: 'prep-rest',
      title: 'Take 4–7 days off strenuous lifting before your next draw (ALT, AST, CK)',
      why: 'Separates normal post-workout muscle enzyme release from liver strain and establishes a clean rested baseline.',
      biomarkerName: (altWatch || ckHigh)!.trend.biomarker_name,
    })
  }

  // 4. Any other stale flagged attention marker
  for (const item of items) {
    if (prep.length >= 4) break
    if (item.priority === 'attention' && item.isStaleFlag && item !== tsat) {
      add({
        id: `prep-repeat-${slugId(item.id)}`,
        title: `Recheck ${item.trend.biomarker_name}`,
        why: 'Flagged on an older panel and not yet repeated on your most recent blood draw.',
        biomarkerName: item.trend.biomarker_name,
      })
    }
  }

  return prep
}
