/**
 * One line on what each biomarker is, and where to read more.
 *
 * Every `url` here was taken from the MedlinePlus lab-tests index
 * (https://medlineplus.gov/lab-tests/) and not constructed by pattern — the
 * obvious-looking slug is often wrong (`/lab-tests/ldl-cholesterol-test/` is a
 * 404, the real page is `/lab-tests/cholesterol-levels/`). If you add a marker,
 * take the URL from that index or leave it out. A missing link is fine; a
 * broken link on a health page is not.
 *
 * MedlinePlus is the US National Library of Medicine's patient-facing service,
 * which is why it's the target: authoritative, free, no paywall, no ads.
 *
 * Markers with no entry render without a subhead rather than with filler.
 */
export interface BiomarkerInfo {
  /** One sentence: what it is and why it's measured. */
  blurb: string
  /** Verified MedlinePlus page, or omitted if the index has none. */
  url?: string
}

const MP = 'https://medlineplus.gov/lab-tests/'

export const BIOMARKER_INFO: Record<string, BiomarkerInfo> = {
  // ── Lipids ──────────────────────────────────────────────────────────────
  'Total Cholesterol': {
    blurb: 'All cholesterol carried in the blood. A broad first look at cardiovascular risk, but the split between LDL and HDL matters more than the total.',
    url: `${MP}cholesterol-levels/`,
  },
  'LDL Cholesterol': {
    blurb: 'The particles that deposit cholesterol in artery walls — the main driver of atherosclerosis, and the number most lipid treatment targets.',
    url: `${MP}cholesterol-levels/`,
  },
  'HDL Cholesterol': {
    blurb: 'Carries cholesterol back to the liver for disposal. Higher is generally better, which is why it has a floor rather than a ceiling.',
    url: `${MP}cholesterol-levels/`,
  },
  'Non-HDL Cholesterol': {
    blurb: 'Total cholesterol minus HDL — everything atherogenic in one number. Often a better risk predictor than LDL alone.',
    url: `${MP}cholesterol-levels/`,
  },
  'Cholesterol:HDL Ratio': {
    blurb: 'Total cholesterol divided by HDL. Summarises the balance between the particles that deposit cholesterol and those that clear it.',
    url: `${MP}cholesterol-levels/`,
  },
  Triglycerides: {
    blurb: 'Circulating fat used for energy. Rises with alcohol, refined carbohydrate and excess calories; high levels track with insulin resistance.',
    url: `${MP}triglycerides-test/`,
  },
  'Apolipoprotein B': {
    blurb: 'One ApoB sits on every atherogenic particle, so it counts them directly rather than weighing their cargo — often a sharper risk marker than LDL.',
  },
  'Apolipoprotein A': {
    blurb: 'The main structural protein of HDL, so it stands in for how much cholesterol-clearing capacity is in circulation.',
  },
  'ApoB:ApoA Ratio': {
    blurb: 'Atherogenic particles against protective ones. A particle-count view of the same balance the cholesterol ratio estimates.',
  },

  // ── Liver ───────────────────────────────────────────────────────────────
  ALT: {
    blurb: 'An enzyme concentrated in liver cells. Rises when they are damaged, making it the most liver-specific of the routine enzymes.',
    url: `${MP}alt-blood-test/`,
  },
  AST: {
    blurb: 'An enzyme found in liver but also muscle and heart, so it is read alongside ALT — hard exercise alone can lift it.',
    url: `${MP}ast-test/`,
  },
  ALP: {
    blurb: 'Alkaline phosphatase, from liver bile ducts and from bone. Elevation points at bile flow or bone turnover rather than liver cells.',
    url: `${MP}alkaline-phosphatase/`,
  },
  GGT: {
    blurb: 'A bile-duct enzyme, sensitive to alcohol and to some medicines. Used to tell whether a raised ALP is coming from liver or bone.',
    url: `${MP}gamma-glutamyl-transferase-ggt-test/`,
  },
  Bilirubin: {
    blurb: 'The pigment left over from recycling red blood cells. Mildly raised levels are often benign Gilbert syndrome rather than liver disease.',
    url: `${MP}bilirubin-blood-test/`,
  },
  Albumin: {
    blurb: 'The main protein the liver makes. Reflects long-run liver synthesis and nutrition, and holds fluid inside blood vessels.',
    url: `${MP}albumin-blood-test/`,
  },
  Globulin: {
    blurb: 'The other half of blood protein — antibodies, transport and clotting proteins. Read against albumin as a ratio.',
    url: `${MP}globulin-test/`,
  },
  'Total Protein': {
    blurb: 'Albumin and globulin combined. A broad check on liver, kidney and nutritional status.',
    url: `${MP}total-protein-and-albumin-globulin-a-g-ratio/`,
  },

  // ── Kidney ──────────────────────────────────────────────────────────────
  Creatinine: {
    blurb: 'Muscle waste cleared by the kidneys. Rises when filtration falls — but also with muscle mass and heavy training.',
    url: `${MP}creatinine-test/`,
  },
  eGFR: {
    blurb: 'Estimated filtration rate, calculated from creatinine, age and sex. The headline number for kidney function.',
    url: `${MP}glomerular-filtration-rate-gfr-test/`,
  },
  Urea: {
    blurb: 'Nitrogen waste from protein breakdown, cleared by the kidneys. Sensitive to hydration and protein intake as well as kidney function.',
    url: `${MP}bun-blood-urea-nitrogen/`,
  },
  'Uric Acid': {
    blurb: 'The end product of purine breakdown. High levels can crystallise in joints as gout and track with metabolic syndrome.',
    url: `${MP}uric-acid-test/`,
  },

  // ── Thyroid ─────────────────────────────────────────────────────────────
  TSH: {
    blurb: 'The pituitary signal telling the thyroid to work harder. Rises when thyroid output is low — usually the first test to move.',
    url: `${MP}tsh-thyroid-stimulating-hormone-test/`,
  },
  'Free T4': {
    blurb: 'The unbound storage hormone the thyroid releases, converted to active T3 in tissues. Read with TSH to locate a problem.',
    url: `${MP}thyroxine-t4-test/`,
  },
  'Free T3': {
    blurb: 'The active thyroid hormone that sets metabolic rate in tissues.',
    url: `${MP}triiodothyronine-t3-tests/`,
  },

  // ── Metabolic ───────────────────────────────────────────────────────────
  HbA1c: {
    blurb: 'Glucose stuck to hemoglobin, averaging blood sugar over roughly three months. Immune to what you ate this morning.',
    url: `${MP}hemoglobin-a1c-hba1c-test/`,
  },
  Glucose: {
    blurb: 'Blood sugar at the moment of the draw. Interpretation depends heavily on whether you were fasting.',
    url: `${MP}blood-glucose-test/`,
  },
  'Glucose (Random)': {
    blurb: 'Blood sugar taken without fasting, so it is a screen rather than a diagnosis.',
    url: `${MP}blood-glucose-test/`,
  },

  // ── Inflammation ────────────────────────────────────────────────────────
  CRP: {
    blurb: 'A liver protein that climbs within hours of infection or injury. A general marker of active inflammation.',
    url: `${MP}c-reactive-protein-crp-test/`,
  },
  'hs-CRP': {
    blurb: 'The same protein measured at low concentrations, where it reflects chronic low-grade inflammation and cardiovascular risk.',
    url: `${MP}c-reactive-protein-crp-test/`,
  },
  ESR: {
    blurb: 'How fast red cells settle in a tube — a slow, non-specific signal of inflammation somewhere in the body.',
    url: `${MP}erythrocyte-sedimentation-rate-esr/`,
  },

  // ── Hormones ────────────────────────────────────────────────────────────
  Testosterone: {
    blurb: 'Total circulating testosterone, most of it bound to protein and biologically unavailable. Varies through the day, peaking in the morning.',
    url: `${MP}testosterone-levels-test/`,
  },
  'Free Testosterone': {
    blurb: 'The unbound fraction that can actually enter cells and act — typically 1–2% of the total, and the more meaningful figure when SHBG is unusual.',
    url: `${MP}testosterone-levels-test/`,
  },
  SHBG: {
    blurb: 'Sex hormone binding globulin, the protein that binds testosterone and oestrogen and controls how much stays active.',
    url: `${MP}shbg-blood-test/`,
  },
  PSA: {
    blurb: 'A prostate protein used to screen for prostate disease. Raised by benign enlargement and inflammation as well as cancer.',
    url: `${MP}prostate-specific-antigen-psa-test/`,
  },

  // ── Muscle ──────────────────────────────────────────────────────────────
  'Creatine Kinase': {
    blurb: 'An enzyme released by damaged muscle. Heavy or unaccustomed training raises it for days, so timing matters.',
    url: `${MP}creatine-kinase/`,
  },

  // ── Hematology ─────────────────────────────────────────────────────────
  Hemoglobin: {
    blurb: 'The oxygen-carrying protein in red cells. The core measure of anemia.',
    url: `${MP}hemoglobin-test/`,
  },
  Hematocrit: {
    blurb: 'The share of blood volume made up of red cells. Tracks hemoglobin, and rises with dehydration.',
    url: `${MP}hematocrit-test/`,
  },
  'Red Cell Count': { blurb: 'How many red cells are circulating.', url: `${MP}red-blood-cell-rbc-count/` },
  'White Cell Count': { blurb: 'Total immune cells in circulation — raised by infection, inflammation and stress.', url: `${MP}white-blood-count-wbc/` },
  'White blood cells': { blurb: 'Total immune cells in circulation — raised by infection, inflammation and stress.', url: `${MP}white-blood-count-wbc/` },
  Platelets: { blurb: 'Cell fragments that form clots. Low counts risk bleeding, high counts clotting.', url: `${MP}platelet-tests/` },
  Neutrophils: { blurb: 'The first-responder white cells, dominant in bacterial infection.', url: `${MP}complete-blood-count-cbc/` },
  Lymphocytes: { blurb: 'The white cells behind viral defense and immune memory.', url: `${MP}complete-blood-count-cbc/` },
  Eosinophils: { blurb: 'White cells raised in allergy and parasitic infection.', url: `${MP}complete-blood-count-cbc/` },
  Basophils: { blurb: 'The rarest white cells, involved in allergic response.', url: `${MP}complete-blood-count-cbc/` },
  MCV: { blurb: 'Average red cell size. Small cells suggest iron deficiency, large ones B12 or folate deficiency.', url: `${MP}mcv-mean-corpuscular-volume/` },
  MCH: { blurb: 'Average hemoglobin per red cell — read alongside MCV when classifying anemia.', url: `${MP}complete-blood-count-cbc/` },
  MCHC: { blurb: 'Hemoglobin concentration within each red cell.', url: `${MP}complete-blood-count-cbc/` },
  RDW: { blurb: 'How much red cell sizes vary. Widening often precedes an obvious anemia.', url: `${MP}rdw-red-cell-distribution-width/` },
  MPV: { blurb: 'Average platelet size, a hint at how fast platelets are being produced.', url: `${MP}platelet-tests/` },

  // ── Vitamins & minerals ─────────────────────────────────────────────────
  Ferritin: {
    blurb: 'Stored iron — the earliest marker of iron depletion. Also an inflammatory protein, so it rises misleadingly during illness.',
    url: `${MP}ferritin-blood-test/`,
  },
  Iron: { blurb: 'Iron circulating in the blood right now. Swings with the time of day and recent meals, so it is weak alone.', url: `${MP}iron-tests/` },
  TIBC: { blurb: 'Total iron binding capacity — how much iron the blood could carry. Rises when stores are low.', url: `${MP}iron-tests/` },
  UIBC: { blurb: 'The unused portion of iron binding capacity.', url: `${MP}iron-tests/` },
  'Transferrin Saturation': {
    blurb: 'What share of the blood’s iron-carrying capacity is actually filled. Low points to deficiency, persistently high to iron overload.',
    url: `${MP}iron-tests/`,
  },
  'Vitamin D': {
    blurb: 'Measured as 25-hydroxyvitamin D. Governs calcium absorption and bone health; depends on sunlight, so it falls through winter.',
    url: `${MP}vitamin-d-test/`,
  },
  'Vitamin B12 (Active)': {
    blurb: 'The fraction of B12 available to cells. Needed for nerve function and red cell production.',
    url: `${MP}vitamin-b-test/`,
  },
  Folate: { blurb: 'B9, required for making DNA and red cells. Deficiency causes large-cell anemia.', url: `${MP}vitamin-b-test/` },
  'Red Cell Folate': { blurb: 'Folate held inside red cells — a longer-run store than the serum level.', url: `${MP}vitamin-b-test/` },
  Zinc: { blurb: 'A trace mineral needed for immune function, wound healing and testosterone production. Blood levels are a rough guide to status.' },
  Copper: { blurb: 'A trace mineral for iron handling and connective tissue. Balances against zinc, which competes with it for absorption.' },
  Magnesium: { blurb: 'Involved in muscle and nerve function and hundreds of enzymes. Blood holds a small fraction of body stores.', url: `${MP}magnesium-blood-test/` },
  Calcium: { blurb: 'Bone mineral and signaling ion, held in a tight range by parathyroid hormone and vitamin D.', url: `${MP}calcium-blood-test/` },
  'Calcium (Corrected)': { blurb: 'Calcium adjusted for albumin, since much of it travels bound to that protein.', url: `${MP}calcium-blood-test/` },
  Phosphate: { blurb: 'Works with calcium in bone and in cellular energy. Managed by the kidneys.', url: `${MP}phosphate-in-blood/` },

  // ── Electrolytes ────────────────────────────────────────────────────────
  Sodium: { blurb: 'Sets fluid balance and nerve signaling, held in a narrow range by the kidneys.', url: `${MP}sodium-blood-test/` },
  Potassium: { blurb: 'Critical to heart rhythm and muscle contraction; both high and low are dangerous.', url: `${MP}potassium-blood-test/` },
  Chloride: { blurb: 'Moves with sodium to maintain fluid balance and blood acidity.', url: `${MP}chloride-blood-test/` },
  Bicarbonate: { blurb: 'The blood’s acid buffer, reported from dissolved CO2. Shifts with breathing and kidney handling of acid.', url: `${MP}carbon-dioxide-co2-in-blood/` },

  // ── Body, heart, ECG (Neko panel) ───────────────────────────────────────
  BMI: { blurb: 'Weight against height squared. A crude population screen that cannot distinguish muscle from fat.' },
  'Grip Strength': { blurb: 'Hand strength, a well-validated proxy for whole-body strength and a predictor of healthy ageing.' },
  'Eye pressure': { blurb: 'Intraocular pressure. Sustained elevation is the main modifiable risk factor for glaucoma.' },
  'Systolic blood pressure': { blurb: 'Arterial pressure during a heartbeat — the number most tied to cardiovascular risk after midlife.' },
  'Diastolic blood pressure': { blurb: 'Arterial pressure between beats, while the heart refills.' },
  'Blood oxygen': { blurb: 'The share of hemoglobin carrying oxygen, measured at the fingertip.' },
  'Heart rate': { blurb: 'Beats per minute at rest. Lower generally tracks with better aerobic fitness.' },
  'Heart age': { blurb: 'A modelled figure comparing your cardiovascular risk profile to the average for a given age.' },
  ABI: { blurb: 'Ankle-brachial index — ankle pressure over arm pressure. Low values indicate narrowed leg arteries.' },
  'Ankle pressure': { blurb: 'Blood pressure at the ankle, used with arm pressure to compute the ankle-brachial index.' },
  'Conduction time': { blurb: 'How long the electrical signal takes to travel from the atria to the ventricles.' },
  'Ventricular contraction': { blurb: 'The QRS duration — how long the ventricles take to depolarise.' },
  'Contract and reset time': { blurb: 'The QT interval — ventricular contraction plus electrical reset. Prolongation can predispose to arrhythmia.' },
}

export function biomarkerInfo(name: string): BiomarkerInfo | undefined {
  return Object.hasOwn(BIOMARKER_INFO, name) ? BIOMARKER_INFO[name] : undefined
}
