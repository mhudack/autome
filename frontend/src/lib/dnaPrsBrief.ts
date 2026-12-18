/** Plain-English Polygenic Score explainers and cross-trait cluster context. */
import type { PrsScore } from '../types'
import { ordinalPct, titleCase } from './dnaUi'

const FEMALE_SPECIFIC_PATTERNS = [
  'menstrual', 'endometriosis', 'menopause', 'menarche', 'ovarian', 'uterine',
  'cervical', 'pregnancy', 'preeclampsia', 'gestational', 'polycystic ovary',
  'fibroid', 'hysterectomy', 'breastfeeding', 'breast cancer', 'breast carcinoma',
]

const MALE_SPECIFIC_PATTERNS = [
  'prostate', 'prostatic', 'testicular', 'erectile',
]

export function isSexInapplicableTrait(trait: string, sexInferred: string | null | undefined): boolean {
  if (!sexInferred) return false
  const s = sexInferred.toLowerCase()
  const t = (trait || '').toLowerCase()
  if (s === 'xy' || s === 'male' || s === 'm') {
    return FEMALE_SPECIFIC_PATTERNS.some((p) => t.includes(p))
  }
  if (s === 'xx' || s === 'female' || s === 'f') {
    return MALE_SPECIFIC_PATTERNS.some((p) => t.includes(p))
  }
  return false
}

const BEHAVIORAL_OR_CATALOG_PATTERNS = [
  'eye measurement', 'number of children', 'household income', 'educational attainment',
  'self-injurious', 'behavioural disinhibition', 'neuroticism', 'worry measurement',
  'tiredness measurement', 'fish consumption', 'tea consumption', 'diet measurement',
  'lifestyle measurement', 'smoking status', 'smoking initiation', 'smoking cessation',
  'sitting height', 'body height', 'balding measurement', 'age at first', 'reproductive behavior',
  'executive function', 'comparative body size', 'ease of getting up', 'nap during day',
  'time spent outdoors', 'suntan', 'skin aging', 'family history', 'clinical history',
  'sugar avoidance', 'sunscreen / uv protection', 'never had sexual intercourse',
  'health satisfaction', 'wellbeing measurement', 'health trait',
  'alcohol dependence', 'alcohol-induced', 'substance-related', 'autism spectrum',
  'depressive episode', 'depressive symptom', 'depressive disorder', 'major depressive',
  'birth weight',
]

export function isBehavioralOrSurveyTrait(score: Pick<PrsScore, 'trait' | 'category'> & { panel?: string | null }): boolean {
  if (score.category === 'fun' || score.panel === 'fun') return true
  const t = (score.trait || '').toLowerCase()
  return BEHAVIORAL_OR_CATALOG_PATTERNS.some((p) => t.includes(p))
}

/** Strip ontology boilerplate (`[AUTO: ...]`, `[NCIT: ...]`, `[EFO: ...]`,
 *  `[MONDO: ...]`, trailing `| ...` duplicate definitions, non-breaking spaces)
 *  from PGS Catalog trait descriptions before displaying them to users. */
export function cleanTraitDescription(raw: string | null | undefined): string {
  if (!raw) return ''
  let s = String(raw).replace(/\u00a0/g, ' ')
  // Keep only the primary definition before pipe-separated secondary ontology glosses.
  s = s.replace(/\s*\|.*$/, '')
  // Strip bracketed ontology provenance / citation tags like [AUTO: ...], [NCIT: C2982], [EFO: ...], [MONDO: ...], [ NCI ]]
  s = s.replace(
    /\s*\[\s*(?:AUTO|NCIT|NCI|EFO|MONDO|DOID|GARD|GOC|HPO_CONTRIBUTOR|MESH|OGMS|OMIM|Orphanet|PMID|PRO|Wikipedia|obo|\d+)\b[^\]]*\]\]?/gi,
    '',
  )
  // Collapse whitespace and tidy punctuation spacing.
  s = s.replace(/\s+/g, ' ').replace(/\s+([.,;:])/g, '$1').trim()
  return s
}

const PRESERVE_CAP_WORDS = new Set([
  'LDL', 'HDL', 'VLDL', 'IDL', 'HbA1c', 'A1c', 'QRS', 'QT', 'PR', 'RR', 'PP',
  'BMI', 'BMD', 'ApoB', 'ApoA', 'ApoE', 'APOE', 'ECG', 'EKG', 'PSA', 'TSH',
  'ALT', 'AST', 'GGT', 'ALP', 'MCH', 'MCHC', 'MCV', 'MPV', 'PDW', 'RDW', 'WBC',
  'RBC', 'NLR', 'FEV', 'FEV1', 'FVC', 'REM', 'ADHD', 'COPD', 'ICD', 'ICD-10',
  'IBD', 'IBS', 'IgE', 'IgA', 'IgG', 'IgM', 'GFR', 'eGFR', 'Lp(a)', 'AAA',
  'BPH', 'CKD', 'CAD', 'VTE', 'DVT', 'PE', 'AFib', 'GP', 'HIV', 'DNA',
  "Alzheimer's", "Parkinson's", "Crohn's", "Graves'", "Hodgkin", "Raynaud",
  "Gilbert", "Barrett's", "Sjögren", "Parkinson", "Alzheimer", "Crohn",
])

/** Format a raw trait string into a clean inline English phrase (e.g.
 *  "platelet volume" or "LDL cholesterol"), stripping generic "measurement"
 *  suffixes so fallback phrasing reads naturally. */
export function cleanTraitPhrase(trait: string | null | undefined): string {
  const raw = (trait ?? '').trim().replace(/\s+/g, ' ')
  if (!raw) return 'this trait'
  const stripped = raw
    .replace(/\s+(?:measurement|amount|quantity)$/i, '')
    .trim() || raw
  const words = stripped.split(' ')
  return words
    .map((w, idx) => {
      const bare = w.replace(/[(),.;:]/g, '')
      if (PRESERVE_CAP_WORDS.has(bare)) return w
      if (/^[A-Z0-9-]{2,}$/.test(bare)) return w
      if (idx === 0 && /^[A-Z][a-z]/.test(w)) {
        return w.charAt(0).toLowerCase() + w.slice(1)
      }
      return w
    })
    .join(' ')
}

export interface PrsExplainer {
  displayName: string
  dirLabel: string
  dirTone: 'amber' | 'pine' | 'neutral'
  oneLiner: string
  whatItMeans: string
  yourContext: string
  whatToDo: string
  linkedGvrKey?: string
}

export interface PrsExplainerRule {
  match: RegExp
  displayName?: string
  dirHigh: string
  dirLow: string
  toneHigh: 'amber' | 'pine' | 'neutral'
  toneLow?: 'amber' | 'pine' | 'neutral'
  oneLiner: string
  whatItMeans: string
  yourContext: (pct: number, siblings: PrsScore[]) => string
  whatToDo: string
  linkedGvrKey?: string
}

export const PRS_EXPLAINER_RULES: PrsExplainerRule[] = [
  // ── Liver & bilirubin ─────────────────────────────────────────────────────
  {
    match: /^bilirubin measurement$/i,
    displayName: 'Bilirubin (liver bile pigment)',
    dirHigh: 'Higher baseline bilirubin',
    dirLow: 'Lower baseline bilirubin',
    toneHigh: 'pine',
    oneLiner: 'Yellow bile pigment cleared by your liver — high scores commonly reflect benign Gilbert-pattern genetics (mildly higher bilirubin on blood panels).',
    whatItMeans: 'Bilirubin is a natural yellow pigment made when your body recycles old red blood cells. Your liver converts it into a water-soluble form (primarily via UGT1A1) so it leaves in bile. High percentiles reflect slower baseline bilirubin clearance (Gilbert pattern), which often causes mildly elevated total bilirubin even when the liver is completely healthy.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genome leans ${p >= 50 ? 'toward higher baseline bilirubin' : 'toward lower baseline bilirubin'}. Compare against your actual total bilirubin and liver enzymes (ALT, AST, GGT) in Genes vs. Reality.`,
    whatToDo: 'Benign Gilbert-pattern bilirubin elevation needs no treatment when liver enzymes (ALT, AST, GGT) are normal. Mention UGT1A1 status if specialist oncology or HIV drugs ever come up.',
    linkedGvrKey: 'ugt1a1_bilirubin',
  },
  {
    match: /^bilirubin metabolism disease$/i,
    displayName: 'Bilirubin metabolism disorder (Gilbert / clearance)',
    dirHigh: 'Higher tendency for slower clearance',
    dirLow: 'Lower tendency for slower clearance',
    toneHigh: 'pine',
    oneLiner: 'Inherited predisposition toward slower bilirubin clearance (most commonly benign Gilbert syndrome) — distinct from acute liver injury.',
    whatItMeans: 'This disease-ontology score tracks inherited bilirubin-processing conditions (chiefly benign Gilbert syndrome caused by reduced UGT1A1 activity). Elevated percentiles are typically harmless when liver enzymes (ALT, AST, GGT) stay normal.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic profile leans ${p >= 50 ? 'toward slower bilirubin processing' : 'away from inherited bilirubin clearance conditions'}.`,
    whatToDo: 'Verify liver enzymes (ALT, AST, GGT) are normal whenever bilirubin is mildly elevated, and note UGT1A1 status for specialist medications.',
    linkedGvrKey: 'ugt1a1_bilirubin',
  },
  {
    match: /gamma-glutamyl transferase|^ggt$/i,
    displayName: 'GGT (liver & bile-duct enzyme)',
    dirHigh: 'Higher baseline GGT',
    dirLow: 'Lower baseline GGT',
    toneHigh: 'neutral',
    toneLow: 'pine',
    oneLiner: 'Liver enzyme involved in antioxidant recycling — genetics strongly shifts baseline GGT even in healthy livers.',
    whatItMeans: 'Gamma-glutamyl transferase (GGT) is concentrated in liver cells and bile ducts and helps recycle glutathione. Genetics can raise or lower baseline GGT independently of liver disease.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline leans ${p >= 50 ? 'toward higher baseline GGT' : 'toward lower baseline GGT'} — check your actual measured GGT on your latest liver panel, since measured reality always wins.`,
    whatToDo: 'Track GGT alongside ALT and AST on routine blood panels.',
    linkedGvrKey: 'ugt1a1_bilirubin',
  },

  // ── Heart rhythm & ECG ────────────────────────────────────────────────────
  {
    match: /^qrs duration$/i,
    displayName: 'QRS duration (heart ECG wave width)',
    dirHigh: 'Slightly wider ECG wave',
    dirLow: 'Narrower ECG wave',
    toneHigh: 'amber',
    oneLiner: 'How many milliseconds an electrical impulse takes to contract the heart’s lower chambers (ventricles) on an ECG.',
    whatItMeans: 'On an electrocardiogram (ECG/EKG), the QRS complex is the main spike for each heartbeat. QRS duration measures — in milliseconds (normally 80–100 ms) — how quickly the electrical signal sweeps across the ventricles. A higher percentile means your natural baseline QRS interval leans a few milliseconds wider than average, often reflecting chamber geometry or slightly slower conduction.',
    yourContext: (p) => `A ${ordinalPct(p)}-percentile polygenic score does not diagnose an arrhythmia or heart disease — common genetics typically shifts QRS width by only a handful of milliseconds near the normal range.`,
    whatToDo: 'No urgent action if you feel well (no fainting, lightheadedness, or unexplained palpitations). If a routine 12-lead ECG ever notes a mildly wider baseline QRS, this genetic baseline is helpful context.',
    linkedGvrKey: 'af_prs',
  },
  {
    match: /^rr interval$/i,
    displayName: 'RR interval (beat-to-beat ECG pause)',
    dirHigh: 'Slower resting heart rate',
    dirLow: 'Faster resting heart rate',
    toneHigh: 'pine',
    toneLow: 'neutral',
    oneLiner: 'Time between consecutive ventricular heartbeats (R-waves) on an ECG — a LONGER RR interval means a SLOWER resting heart rate.',
    whatItMeans: 'The RR interval measures the pause in milliseconds from one main ventricular spike (R-wave) to the next on an ECG. Longer pauses between beats correspond directly to fewer beats per minute at rest.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genome leans toward a ${p >= 50 ? 'longer RR interval (naturally slower resting heart rate)' : 'shorter RR interval (slightly faster resting heart rate)'}.`,
    whatToDo: 'Reassuring physiological context unless accompanied by dizziness or fainting.',
    linkedGvrKey: 'af_prs',
  },
  {
    match: /^pp interval$/i,
    displayName: 'PP interval (atrial beat-to-beat ECG pause)',
    dirHigh: 'Slower atrial resting rate',
    dirLow: 'Faster atrial resting rate',
    toneHigh: 'pine',
    toneLow: 'neutral',
    oneLiner: 'Time between consecutive upper-chamber (atrial P-wave) beats on an ECG — a LONGER PP interval means a SLOWER natural sinus rhythm.',
    whatItMeans: 'The PP interval measures the pause in milliseconds between successive atrial pacemaker activations (P-waves) on an ECG. Like the RR interval, a longer PP interval reflects a slower baseline resting heart rate.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline leans toward a ${p >= 50 ? 'longer PP interval (slower sinus rate)' : 'shorter PP interval (slightly faster sinus rate)'}.`,
    whatToDo: 'Reassuring physiological context unless accompanied by lightheadedness or fainting.',
    linkedGvrKey: 'af_prs',
  },
  {
    match: /^ventricular rate/i,
    displayName: 'Resting heart rate (ventricular rate)',
    dirHigh: 'Faster resting heart rate',
    dirLow: 'Slower resting heart rate',
    toneHigh: 'neutral',
    toneLow: 'pine',
    oneLiner: 'Baseline heartbeats per minute — lower percentiles mean a genetically slower resting heart rate.',
    whatItMeans: 'Ventricular rate is how many times per minute the heart’s lower chambers beat at rest. Lower percentiles point to a slower natural resting pulse.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your baseline resting heart rate leans ${p <= 25 ? 'noticeably slower than average' : p >= 75 ? 'slightly faster than average' : 'near average'}.`,
    whatToDo: 'Compare against your actual wearable or clinical resting heart rate.',
    linkedGvrKey: 'af_prs',
  },

  // ── Bone density & ultrasound ─────────────────────────────────────────────
  {
    match: /^velocity of sound measurement$/i,
    displayName: 'Heel bone ultrasound speed (bone stiffness)',
    dirHigh: 'Denser, stiffer bone',
    dirLow: 'Less dense bone',
    toneHigh: 'pine',
    toneLow: 'amber',
    oneLiner: 'How fast ultrasound travels through your heel bone — sound travels faster through denser, stronger bone.',
    whatItMeans: 'In biobank studies like UK Biobank, researchers estimate bone strength without X-rays by sending a harmless ultrasound pulse through the heel bone (calcaneus) and measuring its speed ("velocity of sound", in m/s). Sound travels faster through dense, well-mineralized bone and slower through porous bone. Higher percentiles indicate genetically denser, stiffer bone structure.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genes lean toward ${p >= 50 ? 'denser, stiffer heel bone' : 'less dense heel bone'}.`,
    whatToDo: 'Maintain resistance/load-bearing exercise and adequate protein and vitamin D to support long-term bone strength.',
  },
  {
    match: /^heel bone mineral density$/i,
    displayName: 'Heel bone mineral density (calcaneus BMD)',
    dirHigh: 'Higher baseline bone density',
    dirLow: 'Lower baseline bone density',
    toneHigh: 'pine',
    toneLow: 'amber',
    oneLiner: 'Estimated mineral density of the heel bone from quantitative ultrasound — higher percentiles indicate denser bone.',
    whatItMeans: 'Heel bone mineral density (estimated via broadband ultrasound attenuation at the calcaneus) correlates strongly with skeletal bone density and fracture resistance. Higher percentiles reflect genetically denser baseline bone.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline leans toward ${p >= 50 ? 'higher heel bone mineral density' : 'lower heel bone mineral density'}.`,
    whatToDo: 'Prioritize progressive resistance training, impact loading, adequate protein, and vitamin D.',
  },
  {
    match: /^bone quantitative ultrasound/i,
    displayName: 'Bone quantitative ultrasound (heel density)',
    dirHigh: 'Denser, stronger heel bone',
    dirLow: 'Lower heel bone density',
    toneHigh: 'pine',
    toneLow: 'amber',
    oneLiner: 'Quantitative ultrasound estimate of heel-bone mineral density and micro-architecture — higher percentiles are favorable.',
    whatItMeans: 'Quantitative bone ultrasound estimates bone mineral density and structural stiffness at the heel without X-rays. Higher percentiles point toward stronger bone architecture and lower lifetime fracture risk.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline leans toward ${p >= 50 ? 'stronger, denser heel bones' : 'lower baseline heel bone density'}.`,
    whatToDo: 'Keep up weight-bearing strength training and adequate protein and vitamin D.',
  },
  {
    match: /^bone tissue density$/i,
    displayName: 'Bone tissue density',
    dirHigh: 'Higher baseline bone density',
    dirLow: 'Lower baseline bone density',
    toneHigh: 'pine',
    toneLow: 'amber',
    oneLiner: 'Overall mineral density of bone tissue (e.g. DXA/QUS bone mass) — higher percentiles point toward stronger bone structure.',
    whatItMeans: 'Bone tissue density reflects how tightly mineralized bone matrix is packed. Higher percentiles indicate a genetically denser skeletal baseline and lower osteoporosis susceptibility.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline leans toward ${p >= 50 ? 'higher bone tissue density' : 'lower baseline bone tissue density'}.`,
    whatToDo: 'Prioritize progressive resistance training, impact loading, protein, and vitamin D.',
  },

  // ── Eye & vision ──────────────────────────────────────────────────────────
  {
    match: /^eye measurement$/i,
    displayName: 'Eye structure (unspecified UK Biobank metric)',
    dirHigh: 'Ambiguous catalog bucket',
    dirLow: 'Ambiguous catalog bucket',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Too vague to interpret alone — the PGS Catalog merged multiple different eye tests (corneal thickness, pressure, refraction) under one generic label.',
    whatItMeans: 'This score cannot tell you whether you have larger or smaller eyes or corneas. In the PGS Catalog, the generic ontology term "eye measurement" (EFO_0004731) is a catch-all bucket that different studies used for distinct eye metrics (corneal thickness, intraocular pressure, refractive error, or retinal layer thickness) without preserving which exact metric was scored.',
    yourContext: (p, siblings) => {
      const spread = siblings.length > 1
        ? ` Across ${siblings.length} PGS Catalog models under this exact label, your percentiles span ${Math.round(Math.min(...siblings.map((s) => s.percentile ?? p)))}th to ${Math.round(Math.max(...siblings.map((s) => s.percentile ?? p)))}th — confirming they measure different underlying eye features.`
        : ''
      return `Your lead score sits at the ${ordinalPct(p)} percentile.${spread} Look at specific named eye scores instead (such as Intraocular pressure, Corneal hysteresis, or Corneal resistance factor).`
    },
    whatToDo: 'Ignore this generic catalog label and rely on routine comprehensive eye exams (including eye-pressure tonometry).',
    linkedGvrKey: 'iop_prs',
  },
  {
    match: /^intraocular pressure/i,
    displayName: 'Eye pressure (intraocular pressure)',
    dirHigh: 'Higher baseline eye pressure',
    dirLow: 'Lower baseline eye pressure',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Fluid pressure inside the eyeball — higher baseline pressure is worth tracking at routine eye exams.',
    whatItMeans: 'Intraocular pressure (IOP) is the fluid pressure inside the eye measured during routine eye exams (tonometry). Higher percentiles indicate a genetic tilt toward higher baseline eye pressure, which is the main modifiable risk factor for glaucoma.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your inherited eye-pressure baseline is ${p >= 85 ? 'higher than most peers' : p <= 15 ? 'lower than most peers' : 'near average'}.`,
    whatToDo: 'At your next routine eye exam, ask for your exact intraocular pressure readings (in mmHg) so you know your real baseline.',
    linkedGvrKey: 'iop_prs',
  },
  {
    match: /^corneal hysteresis$/i,
    displayName: 'Corneal hysteresis (shock absorption)',
    dirHigh: 'More shock-absorbing cornea',
    dirLow: 'Less shock-absorbing cornea',
    toneHigh: 'pine',
    toneLow: 'amber',
    oneLiner: 'How well the cornea dampens and absorbs pressure pulses — higher corneal hysteresis is generally protective against glaucoma.',
    whatItMeans: 'Corneal hysteresis measures the viscous shock-absorbing capacity of the clear front window of the eye (the cornea). Higher values are associated with better optic-nerve resilience against eye pressure.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline points toward ${p >= 50 ? 'higher corneal hysteresis (more shock-absorbing)' : 'lower corneal hysteresis'}.`,
    whatToDo: 'Informational baseline — routine comprehensive eye exams remain the gold standard.',
  },
  {
    match: /^corneal resistance factor$/i,
    displayName: 'Corneal resistance factor (corneal stiffness)',
    dirHigh: 'Stiffer / thicker cornea',
    dirLow: 'Thinner / more compliant cornea',
    toneHigh: 'pine',
    toneLow: 'amber',
    oneLiner: 'Overall biomechanical resistance and elastic stiffness of the cornea — related to central corneal thickness.',
    whatItMeans: 'Corneal resistance factor reflects the overall elastic stiffness and thickness of the cornea. A thicker, stiffer cornea can also cause standard eye-pressure tonometry readings to read slightly higher.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline points toward ${p >= 50 ? 'higher corneal resistance (stiffer/thicker cornea)' : 'lower corneal resistance'}.`,
    whatToDo: 'Informational baseline — routine comprehensive eye exams remain the gold standard.',
  },
  {
    match: /^corneal dystrophy$/i,
    displayName: 'Corneal dystrophy (gradual corneal clouding)',
    dirHigh: 'Higher lifetime risk',
    dirLow: 'Lower lifetime risk',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Inherited slow buildup of fluid or deposits in the cornea (most commonly Fuchs dystrophy later in life).',
    whatItMeans: 'Corneal dystrophies cause gradual changes in the clear front layer of the eye, occasionally leading to glare or morning haziness in older adulthood.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, inherited susceptibility is ${p >= 85 ? 'higher than average' : p <= 15 ? 'lower than average' : 'near average'}.`,
    whatToDo: 'Routine comprehensive eye exams detect any early corneal changes long before vision is affected.',
  },

  // ── Survey, behavioral & socioeconomic ────────────────────────────────────
  {
    match: /^self-injurious behavior$/i,
    displayName: 'Self-harm & suicidal-thought survey score',
    dirHigh: 'Higher survey overlap (not clinical)',
    dirLow: 'Lower survey overlap',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Measures genetic overlap with UK Biobank questionnaire items on ever having self-harmed or had suicidal thoughts — NOT recklessness, and NOT a prediction.',
    whatItMeans: 'In UK Biobank, "self-injurious behavior" (HP_0100716) is NOT about physical recklessness or thrill-seeking (those are scored separately under behavioural disinhibition). It reflects genetic correlation with questionnaire responses about lifetime self-harm or suicidal thoughts, overlapping heavily with general depression, insomnia, and stress-sensitivity genetics.',
    yourContext: (p) => `A ${ordinalPct(p)}-percentile score is NOT a clinical prediction — behavioral GWAS scores explain only ~1–2% of individual variance, and the vast majority of high-percentile people never experience self-harm.`,
    whatToDo: 'Treat strictly as background context alongside sleep and mood resilience. Protect sleep, exercise, and stress recovery, and always talk with a clinician if mood ever feels heavy.',
  },
  {
    match: /^number of children ever born/i,
    displayName: 'Family size (number of children, survey trait)',
    dirHigh: 'Tilted toward MORE children',
    dirLow: 'Tilted toward FEWER children',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Higher percentile literally points toward having MORE children on average in UK Biobank cohorts — though genetics explains ~1% while life choices dominate.',
    whatItMeans: 'This score aggregates variants statistically correlated with reporting more biological children in large population studies (UK Biobank). It blends subtle biological fertility signals with social and behavioral traits in the study cohort.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your score leans toward ${p >= 50 ? 'MORE children' : 'FEWER children'} on average across population studies, with a tiny real-world effect size.`,
    whatToDo: 'Population-genetics curiosity only — no medical meaning or action.',
  },
  {
    match: /^household income$/i,
    displayName: 'Household income (socioeconomic survey trait)',
    dirHigh: 'Tilted toward HIGHER income',
    dirLow: 'Tilted toward LOWER income',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Higher percentile correlates with HIGHER reported household income in UK Biobank — not a "wealth gene," mostly an indirect proxy for education and health.',
    whatItMeans: 'UK Biobank participants reported their household income bracket, and researchers ran a GWAS on it. There is no DNA sequence for money — the score mostly captures indirect genetic correlations with educational attainment, overall health, and regional ancestry patterns inside the UK study.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your variants align with ${p >= 50 ? 'HIGHER' : 'LOWER'} self-reported household income in the UK Biobank cohort.`,
    whatToDo: 'Non-medical survey curiosity — safe to ignore from a health perspective.',
  },
  {
    match: /^educational attainment$/i,
    displayName: 'Educational attainment (years of schooling)',
    dirHigh: 'Tilted toward MORE schooling',
    dirLow: 'Tilted toward LESS schooling',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Genetic variants correlated with completing MORE years of formal education in biobank cohorts (non-medical survey trait).',
    whatItMeans: 'Educational attainment measures total years of formal schooling completed across large biobank cohorts. It reflects a blend of cognitive, personality, and family-environment correlations.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your score points toward ${p >= 50 ? 'MORE' : 'FEWER'} years of schooling on average in population studies.`,
    whatToDo: 'Informational survey trait only — no medical action.',
  },
  {
    match: /^behavioural disinhibition/i,
    displayName: 'Impulsivity & risk-taking (survey trait)',
    dirHigh: 'Higher risk-taking / novelty tilt',
    dirLow: 'More cautious tilt',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Genetic overlap with survey items on risk tolerance, novelty-seeking, and impulsive choices (distinct from self-harm).',
    whatItMeans: 'Unlike "self-injurious behavior," this score relates to risk appetite, novelty-seeking, and impulsive decision-making in population surveys (e.g., willingness to take risks or try new experiences).',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic score leans toward ${p >= 50 ? 'higher risk tolerance and novelty-seeking' : 'more cautious decision-making'}.`,
    whatToDo: 'Informational temperament context only — no medical action.',
  },

  // ── Depression & mood (each distinct phenotype keeps its accurate name) ───
  {
    match: /^major depressive disorder$/i,
    displayName: 'Major depressive disorder',
    dirHigh: 'Higher mood vulnerability',
    dirLow: 'Lower mood vulnerability',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Polygenic score trained on clinically diagnosed major depressive disorder (2+ week episodes) — reflects baseline vulnerability, not a diagnosis.',
    whatItMeans: 'Major depressive disorder (MONDO_0002009) models are trained on clinically ascertained cases of persistent depressive episodes lasting two weeks or more. Different depression cohorts and methods can yield very different percentiles for the same person.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your inherited baseline vulnerability for major depressive disorder sits ${p >= 85 ? 'higher than average' : p <= 15 ? 'lower than average' : 'near average'}. Compare against related depression scores in the same cluster before drawing conclusions.`,
    whatToDo: 'Aerobic exercise, steady sleep, and stress recovery are the strongest biological mood buffers; discuss any persistent mood symptoms with a clinician.',
  },
  {
    match: /^depression \(icd-10\)$/i,
    displayName: 'Depression (ICD-10)',
    dirHigh: 'Higher ICD-10 diagnosis overlap',
    dirLow: 'Lower ICD-10 diagnosis overlap',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Polygenic score trained on hospital / medical-record ICD-10 depression diagnoses — distinct from self-reported mood questionnaires.',
    whatItMeans: 'This score was developed using ICD-10 clinical diagnostic codes for depression in biobank health records. Because medical-record diagnoses capture a narrower group than self-report surveys, its percentile can differ sharply from symptom-survey scores.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your score leans ${p >= 85 ? 'higher than most peers' : p <= 15 ? 'lower than most peers' : 'near average'} on ICD-10 depression-code genetics — not a clinical diagnosis.`,
    whatToDo: 'Prioritize restorative sleep, regular aerobic movement, and stress management; speak with a clinician if mood ever feels heavy.',
  },
  {
    match: /^depressive disorder$/i,
    displayName: 'Depressive disorder',
    dirHigh: 'Higher mood vulnerability',
    dirLow: 'Lower mood vulnerability',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Broad clinical depressive-disorder category (spanning major and milder depressive diagnoses) — reflects baseline stress sensitivity, not a diagnosis.',
    whatItMeans: 'Depressive disorder (MONDO_0002050) is a broader diagnostic umbrella than major depressive disorder alone, combining clinical depressive conditions across studies. Most people in high percentiles never experience clinical depression.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic score for broad depressive disorder sits ${p >= 85 ? 'higher than average' : p <= 15 ? 'lower than average' : 'near average'}.`,
    whatToDo: 'Regular aerobic exercise, consistent sleep timing, and stress recovery remain the highest-leverage buffers.',
  },
  {
    match: /^depressive symptom/i,
    displayName: 'Depressive symptoms (self-reported)',
    dirHigh: 'Higher survey symptom tilt',
    dirLow: 'Lower survey symptom tilt',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Questionnaire-based score measuring self-reported low mood or depressive symptoms — broader and noisier than clinical diagnosis scores.',
    whatItMeans: 'Depressive symptom measurement (EFO_0007006) comes from population questionnaires asking about recent low mood, tiredness, or loss of interest rather than formal psychiatric diagnoses. It commonly diverges from clinical MDD scores for the same person.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic overlap with self-reported depressive symptoms is ${p >= 85 ? 'higher than average' : p <= 15 ? 'lower than average' : 'near average'}.`,
    whatToDo: 'Treat strictly as background context — protect sleep, exercise, and recovery habits.',
  },
  {
    match: /^depressive episode/i,
    displayName: 'Depressive episodes (frequency & severity)',
    dirHigh: 'Higher episode-severity tilt',
    dirLow: 'Lower episode-severity tilt',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Biobank metric tracking reported frequency or severity of depressive episodes — reflects survey overlap, not a clinical prediction.',
    whatItMeans: 'Depressive episode measurement (EFO_0007704) quantifies the reported frequency or severity of depressive episodes in biobank questionnaires. Polygenic scores for survey mood traits have modest individual predictive power.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your score leans ${p >= 85 ? 'higher than average' : p <= 15 ? 'lower than average' : 'near average'} on reported depressive episode metrics.`,
    whatToDo: 'Use alongside sleep and stress habits as low-weight background context.',
  },
  {
    match: /seeing a general practitioner.*depress/i,
    displayName: 'Anxiety & depression care-seeking (GP)',
    dirHigh: 'Higher GP care-seeking overlap',
    dirLow: 'Lower GP care-seeking overlap',
    toneHigh: 'neutral',
    toneLow: 'pine',
    oneLiner: 'UK Biobank questionnaire item: “Have you ever seen a GP for nerves, anxiety, tension, or depression?” — mixes mood vulnerability with healthcare-seeking behavior.',
    whatItMeans: 'This score (EFO_0009820) comes from a single UK Biobank survey question asking whether a participant ever visited a primary-care doctor for nerves, anxiety, tension, or depression. It blends broad emotional sensitivity with willingness to consult a doctor.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your variants show ${p >= 85 ? 'higher' : p <= 15 ? 'lower' : 'typical'} overlap with UK Biobank respondents who answered yes to visiting a GP for nerves, anxiety, or low mood.`,
    whatToDo: 'Survey-proxy trait — interpret lightly and alongside any clinical mood or sleep context.',
  },
  {
    match: /seeing a psychiatrist.*depress/i,
    displayName: 'Anxiety & depression care-seeking (psychiatrist)',
    dirHigh: 'Higher specialist care-seeking overlap',
    dirLow: 'Lower specialist care-seeking overlap',
    toneHigh: 'neutral',
    toneLow: 'pine',
    oneLiner: 'UK Biobank questionnaire item: “Have you ever seen a psychiatrist for nerves, anxiety, tension, or depression?” — a broad self-reported proxy, not a diagnosis.',
    whatItMeans: 'This score (EFO_0009821) reflects a UK Biobank survey question about ever consulting a psychiatrist for nerves, anxiety, tension, or depression. Like other care-seeking GWAS traits, it reflects both mood sensitivity and access/propensity to seek specialist care.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your variants show ${p >= 85 ? 'higher' : p <= 15 ? 'lower' : 'typical'} overlap with specialist care-seeking responses in UK Biobank.`,
    whatToDo: 'Survey-proxy trait — not a clinical diagnosis; maintain strong sleep, movement, and stress recovery.',
  },

  // ── Body composition & strength (strictly split: lean mass vs grip) ───────
  {
    match: /^lean body mass$/i,
    displayName: 'Lean body mass',
    dirHigh: 'Higher baseline lean mass (favorable)',
    dirLow: 'Lower baseline lean mass',
    toneHigh: 'pine',
    toneLow: 'neutral',
    oneLiner: 'Total fat-free body mass (skeletal muscle, bone, and organs) — higher percentiles point toward a naturally more muscular build.',
    whatItMeans: 'Lean body mass (EFO_0004995) measures total body weight minus body fat, largely driven by skeletal muscle and frame size. Higher percentiles reflect a genetic baseline toward greater fat-free mass, which supports metabolic health and healthy aging.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline points toward ${p >= 50 ? 'higher baseline lean body mass' : 'lower baseline lean body mass'}.`,
    whatToDo: 'Consistent resistance training and adequate daily protein help you realize and preserve lean mass with age.',
  },
  {
    match: /^grip strength/i,
    displayName: 'Hand grip strength',
    dirHigh: 'Stronger baseline grip (favorable)',
    dirLow: 'Lower baseline grip strength',
    toneHigh: 'pine',
    toneLow: 'neutral',
    oneLiner: 'Maximal isometric squeezing force of the hand (dynamometer test) — a distinct neuromuscular strength biomarker linked to healthy aging.',
    whatItMeans: 'Hand grip strength (EFO_0006941) measures peak hand squeezing force in kilograms using a dynamometer. Although related to lean body mass, grip strength captures neuromuscular power and tendon/motor-unit drive separately from total body size.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline points toward ${p >= 50 ? 'stronger baseline hand grip strength' : 'lower baseline hand grip strength'}.`,
    whatToDo: 'Progressive strength training (pulls, carries, and compound lifts) directly improves real-world grip and functional strength.',
  },

  // ── Hematology: platelets ─────────────────────────────────────────────────
  {
    match: /^(?:mean )?platelet volume$/i,
    displayName: 'Mean platelet volume (MPV)',
    dirHigh: 'Larger baseline platelets',
    dirLow: 'Smaller baseline platelets',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Average size of your blood-clotting platelets on a Complete Blood Count — strongly inherited and normally inverse to platelet count.',
    whatItMeans: 'Mean platelet volume (MPV) measures the average size of circulating platelets in femtoliters (fL). Healthy people naturally trade off platelet size and platelet count (fewer, slightly larger platelets vs. more, slightly smaller platelets) to keep total platelet mass steady.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genome leans ${p >= 50 ? 'toward higher baseline platelet volume (slightly larger platelets)' : 'toward lower baseline platelet volume (slightly smaller platelets)'}.`,
    whatToDo: 'Helpful context if MPV ever reads near the edge of the lab reference range on a routine CBC while platelet count is healthy.',
  },
  {
    match: /^platelet count$/i,
    displayName: 'Platelet count',
    dirHigh: 'Higher baseline platelet count',
    dirLow: 'Lower baseline platelet count',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Number of clotting platelets per microliter of blood — your personal CBC setpoint is heavily shaped by genetics.',
    whatItMeans: 'Platelets are tiny cell fragments that stop bleeding by forming clots. Baseline platelet count varies widely across healthy adults (typically 150–400 K/µL) and often moves inversely with mean platelet volume (MPV).',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your natural baseline platelet count leans ${p >= 50 ? 'toward the upper end of normal' : 'toward the lower end of normal'}.`,
    whatToDo: 'Useful reference context when reviewing routine Complete Blood Count (CBC) panels.',
  },
  {
    match: /^platelet ?crit$/i,
    displayName: 'Plateletcrit (total platelet volume %)',
    dirHigh: 'Higher baseline plateletcrit',
    dirLow: 'Lower baseline plateletcrit',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Percentage of total blood volume occupied by platelets (platelet count × mean platelet volume) — reflects benign CBC baseline.',
    whatItMeans: 'Plateletcrit (PCT) combines platelet count and average platelet size into the total share of blood volume made up of platelets. It is strongly heritable and reflects normal individual hematology variation.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline leans ${p >= 50 ? 'toward higher baseline plateletcrit' : 'toward lower baseline plateletcrit'}.`,
    whatToDo: 'Purely informational CBC baseline — no action needed unless a clinician flags abnormal clotting or CBC results.',
  },
  {
    match: /^platelet (?:component )?distribution width$/i,
    displayName: 'Platelet distribution width (PDW)',
    dirHigh: 'Wider platelet size variation',
    dirLow: 'More uniform platelet sizes',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'How much your platelets vary in size from smallest to largest on a Complete Blood Count — mostly reflects benign inherited variation.',
    whatItMeans: 'Platelet distribution width (PDW) captures the spread of platelet sizes in a blood sample. Like MPV and platelet count, baseline PDW is strongly heritable and usually benign when overall CBC counts are normal.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genome leans ${p >= 50 ? 'toward wider baseline variation in platelet size' : 'toward more uniform baseline platelet sizes'}.`,
    whatToDo: 'Informational context on a routine Complete Blood Count.',
  },

  // ── Hematology: red blood cells & hemoglobin ──────────────────────────────
  {
    match: /^erythrocyte count$|^red blood cell count$/i,
    displayName: 'Red blood cell count (erythrocytes)',
    dirHigh: 'Higher baseline red cell count',
    dirLow: 'Lower baseline red cell count',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Number of oxygen-carrying red blood cells per microliter of blood — strongly heritable CBC baseline.',
    whatItMeans: 'Red blood cell (erythrocyte) count measures how many red cells circulate in each unit of blood. Genetics shapes your personal baseline alongside iron status, altitude, and endurance training.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline leans ${p >= 50 ? 'toward a higher red blood cell count' : 'toward a lower red blood cell count'}.`,
    whatToDo: 'Review alongside hemoglobin, hematocrit, and iron markers (ferritin) on routine blood work.',
  },
  {
    match: /^erythrocyte volume$|^mean corpuscular volume$/i,
    displayName: 'Mean corpuscular volume (MCV — red cell size)',
    dirHigh: 'Larger baseline red blood cells',
    dirLow: 'Smaller baseline red blood cells',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Average size of each red blood cell (MCV) on a routine CBC — genetics explains a large share of normal individual variation.',
    whatItMeans: 'Mean corpuscular volume (MCV, called "erythrocyte volume" in the ontology) measures average red blood cell size in femtoliters. While extreme shifts can reflect B12, folate, or iron changes, healthy baselines vary noticeably by genetics.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genome leans ${p >= 50 ? 'toward slightly larger baseline red blood cells (higher MCV)' : 'toward slightly smaller baseline red blood cells (lower MCV)'}.`,
    whatToDo: 'Helpful context alongside vitamin B12, folate, and ferritin if MCV ever sits near a reference edge.',
  },
  {
    match: /^hematocrit$/i,
    displayName: 'Hematocrit (red blood cell share)',
    dirHigh: 'Higher baseline hematocrit',
    dirLow: 'Lower baseline hematocrit',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Percentage of blood volume made up by red blood cells — moves closely with hemoglobin and red cell count.',
    whatItMeans: 'Hematocrit measures the packed volume of red blood cells as a percentage of total blood volume. Baseline hematocrit is strongly influenced by genetics as well as hydration, altitude, and iron levels.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline leans ${p >= 50 ? 'toward higher baseline hematocrit' : 'toward lower baseline hematocrit'}.`,
    whatToDo: 'Review alongside hemoglobin and iron panels on routine CBC blood work.',
  },
  {
    match: /^hemoglobin measurement$|^hemoglobin$/i,
    displayName: 'Hemoglobin (red blood cell oxygen carrier)',
    dirHigh: 'Higher baseline hemoglobin',
    dirLow: 'Lower baseline hemoglobin',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'The oxygen-carrying protein inside red blood cells — higher baseline levels often aid aerobic capacity.',
    whatItMeans: 'Hemoglobin binds oxygen in the lungs and delivers it to muscles and organs. A higher score indicates a genetic tendency toward higher baseline hemoglobin concentration in blood.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline leans ${p >= 50 ? 'toward higher baseline hemoglobin' : 'toward lower baseline hemoglobin'}.`,
    whatToDo: 'Review alongside routine CBC and iron panels (ferritin and transferrin saturation).',
  },
  {
    match: /^mean corpuscular hemoglobin$/i,
    displayName: 'Mean corpuscular hemoglobin (MCH)',
    dirHigh: 'More hemoglobin per red cell',
    dirLow: 'Less hemoglobin per red cell',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Average weight of oxygen-carrying hemoglobin packed inside each individual red blood cell — closely tracks red cell size (MCV).',
    whatItMeans: 'Mean corpuscular hemoglobin (MCH) reports the average amount of hemoglobin per red blood cell (in picograms). It is distinct from total blood hemoglobin and mostly mirrors inherited red blood cell size.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genome leans ${p >= 50 ? 'toward higher baseline hemoglobin per red cell (MCH)' : 'toward lower baseline hemoglobin per red cell (MCH)'}.`,
    whatToDo: 'Informational CBC context alongside MCV, hemoglobin, and ferritin.',
  },
  {
    match: /^mean corpuscular hemoglobin concentration$/i,
    displayName: 'Mean corpuscular hemoglobin concentration (MCHC)',
    dirHigh: 'More concentrated hemoglobin in red cells',
    dirLow: 'Less concentrated hemoglobin in red cells',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'How densely hemoglobin is packed relative to red blood cell size — reflects benign baseline CBC variation.',
    whatItMeans: 'Mean corpuscular hemoglobin concentration (MCHC) measures the concentration of hemoglobin inside a given volume of red blood cells (MCH divided by MCV). Baseline differences within the normal range are largely inherited.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genome leans ${p >= 50 ? 'toward higher baseline MCHC' : 'toward lower baseline MCHC'}.`,
    whatToDo: 'Informational CBC baseline — interpret alongside overall hemoglobin and iron labs.',
  },
  {
    match: /^reticulocyte count$/i,
    displayName: 'Reticulocyte count (new red blood cells)',
    dirHigh: 'Higher baseline reticulocytes',
    dirLow: 'Lower baseline reticulocytes',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Count of newly minted immature red blood cells released from bone marrow — reflects normal red-cell turnover baseline.',
    whatItMeans: 'Reticulocytes are freshly formed red blood cells that mature in circulation over 1–2 days. Baseline reticulocyte count varies normally across healthy people due to genetics.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your baseline reticulocyte count leans ${p >= 50 ? 'toward higher baseline levels' : 'toward lower baseline levels'}.`,
    whatToDo: 'Informational hematology context only.',
  },
  {
    match: /^reticulocyte amount$/i,
    displayName: 'Reticulocyte fraction (immature red blood cells)',
    dirHigh: 'Higher baseline reticulocyte share',
    dirLow: 'Lower baseline reticulocyte share',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Share of circulating red blood cells that are newly released reticulocytes — reflects normal inherited bone-marrow turnover.',
    whatItMeans: 'Reticulocyte fraction measures what proportion of red blood cells are newly produced. Healthy baseline values vary modestly by genetics.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genome leans ${p >= 50 ? 'toward a higher baseline reticulocyte fraction' : 'toward a lower baseline reticulocyte fraction'}.`,
    whatToDo: 'Informational hematology context only.',
  },
  {
    match: /^mean reticulocyte volume$/i,
    displayName: 'Mean reticulocyte volume (MRV)',
    dirHigh: 'Larger baseline new red cells',
    dirLow: 'Smaller baseline new red cells',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Average size of newly formed red blood cells (reticulocytes) — closely mirrors inherited red-cell size (MCV).',
    whatItMeans: 'Mean reticulocyte volume measures the size of freshly released red blood cells before they mature. Genetics strongly shapes normal baseline cell size.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genome leans ${p >= 50 ? 'toward larger baseline reticulocytes' : 'toward smaller baseline reticulocytes'}.`,
    whatToDo: 'Informational hematology context only.',
  },

  // ── Hematology: white blood cells ─────────────────────────────────────────
  {
    match: /^leukocyte quantity$|^white blood cell count$/i,
    displayName: 'White blood cell count (leukocytes)',
    dirHigh: 'Higher baseline white cell count',
    dirLow: 'Lower baseline white cell count',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Total immune white blood cells on a routine CBC — genetics strongly sets where healthy adults sit within the reference range.',
    whatItMeans: 'Total white blood cell (leukocyte) count sums neutrophils, lymphocytes, monocytes, eosinophils, and basophils. Many healthy people naturally run near the lower or upper end of normal due to genetics alone.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline leans ${p >= 50 ? 'toward a higher white blood cell count' : 'toward a lower white blood cell count'}.`,
    whatToDo: 'Reassuring context if your routine CBC white-cell count consistently sits near the low or high edge of normal when you feel well.',
  },
  {
    match: /^neutrophil count$/i,
    displayName: 'Neutrophil count (first-responder white cells)',
    dirHigh: 'Higher baseline neutrophils',
    dirLow: 'Lower baseline neutrophils',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Most abundant white blood cells (innate first-responders to bacteria) — baseline count is strongly inherited.',
    whatItMeans: 'Neutrophils make up roughly half to two-thirds of circulating white blood cells and are first on the scene for bacterial defense. Genetics strongly influences healthy baseline neutrophil counts.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your baseline neutrophil count leans ${p >= 50 ? 'toward the upper end of normal' : 'toward the lower end of normal'}.`,
    whatToDo: 'Helpful baseline context when reviewing routine CBC differentials.',
  },
  {
    match: /^neutrophil percentage/i,
    displayName: 'Neutrophil percentage of white blood cells',
    dirHigh: 'Higher baseline neutrophil share',
    dirLow: 'Lower baseline neutrophil share',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Percentage of your white blood cells that are neutrophils (relative to lymphocytes and other white cells).',
    whatItMeans: 'Neutrophil percentage reports the proportion of total white blood cells that are neutrophils. Because percentages sum to 100%, a higher neutrophil share typically pairs with a lower lymphocyte share.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your baseline white-cell differential leans ${p >= 50 ? 'toward a higher neutrophil percentage' : 'toward a lower neutrophil percentage'}.`,
    whatToDo: 'Informational context on a routine Complete Blood Count differential.',
  },
  {
    match: /^lymphocyte count$/i,
    displayName: 'Lymphocyte count (adaptive immune cells)',
    dirHigh: 'Higher baseline lymphocytes',
    dirLow: 'Lower baseline lymphocytes',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'T-cells, B-cells, and NK cells driving targeted immune memory — baseline count is largely benign inherited variation.',
    whatItMeans: 'Lymphocytes orchestrate adaptive immunity against viruses and build immune memory. Healthy baseline lymphocyte counts vary considerably from person to person due to common genetic variants.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your baseline lymphocyte count leans ${p >= 50 ? 'toward the upper end of normal' : 'toward the lower end of normal'}.`,
    whatToDo: 'Informational context on a routine Complete Blood Count.',
  },
  {
    match: /^lymphocyte percentage/i,
    displayName: 'Lymphocyte percentage of white blood cells',
    dirHigh: 'Higher baseline lymphocyte share',
    dirLow: 'Lower baseline lymphocyte share',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Share of total white blood cells made up by lymphocytes — typically mirrors neutrophil percentage inversely.',
    whatItMeans: 'Lymphocyte percentage shows what fraction of your white blood cells are lymphocytes on a CBC differential. Healthy baseline ratios vary normally by genetics.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your baseline white-cell differential leans ${p >= 50 ? 'toward a higher lymphocyte percentage' : 'toward a lower lymphocyte percentage'}.`,
    whatToDo: 'Informational context on a routine Complete Blood Count differential.',
  },
  {
    match: /^eosinophil count$/i,
    displayName: 'Eosinophil count (allergy white blood cells)',
    dirHigh: 'Higher baseline eosinophils',
    dirLow: 'Lower baseline eosinophils',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'White blood cells active in allergic and airway signaling — baseline levels are strongly heritable and often overlap with allergy or asthma genetics.',
    whatItMeans: 'Eosinophils make up 1–4% of white blood cells and participate in allergic responses and mucosal defense. Higher genetic percentiles reflect a naturally higher baseline count on a CBC.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your baseline eosinophil count leans ${p >= 50 ? 'toward higher baseline eosinophils' : 'toward lower baseline eosinophils'}.`,
    whatToDo: 'Helpful context on a routine CBC, especially if you have seasonal allergies or asthma.',
  },
  {
    match: /^eosinophil percentage/i,
    displayName: 'Eosinophil percentage of white blood cells',
    dirHigh: 'Higher baseline eosinophil share',
    dirLow: 'Lower baseline eosinophil share',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Share of white blood cells that are allergy-linked eosinophils — reflects benign baseline CBC differential variation.',
    whatItMeans: 'Eosinophil percentage measures the proportion of circulating white blood cells that are eosinophils. Like absolute eosinophil count, normal baseline variation is strongly heritable.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your baseline differential leans ${p >= 50 ? 'toward a higher eosinophil percentage' : 'toward a lower eosinophil percentage'}.`,
    whatToDo: 'Informational CBC differential context.',
  },
  {
    match: /^monocyte count$/i,
    displayName: 'Monocyte count (cleanup white blood cells)',
    dirHigh: 'Higher baseline monocytes',
    dirLow: 'Lower baseline monocytes',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Immune cleanup cells that clear cellular debris and coordinate tissue repair — baseline count reflects normal CBC genetics.',
    whatItMeans: 'Monocytes circulate in blood and enter tissues as macrophages to clear debris and regulate inflammation. Healthy baseline counts vary naturally with genetics.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your baseline monocyte count leans ${p >= 50 ? 'toward the upper end of normal' : 'toward the lower end of normal'}.`,
    whatToDo: 'Informational context on a routine Complete Blood Count.',
  },
  {
    match: /^monocyte percentage/i,
    displayName: 'Monocyte percentage of white blood cells',
    dirHigh: 'Higher baseline monocyte share',
    dirLow: 'Lower baseline monocyte share',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Proportion of white blood cells made up by monocytes — reflects normal inherited CBC differential variation.',
    whatItMeans: 'Monocyte percentage reports the share of white blood cells that are monocytes. Healthy baselines vary normally across individuals.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your baseline differential leans ${p >= 50 ? 'toward a higher monocyte percentage' : 'toward a lower monocyte percentage'}.`,
    whatToDo: 'Informational context on a routine Complete Blood Count.',
  },
  {
    match: /^basophil count$/i,
    displayName: 'Basophil count (allergy white blood cells)',
    dirHigh: 'Higher baseline basophils',
    dirLow: 'Lower baseline basophils',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Absolute count of the rarest white blood cell type (<1%) involved in histamine signaling — reflects benign baseline CBC variation.',
    whatItMeans: 'Basophils are the rarest white blood cell type (<1% of circulating white cells), involved in allergic and histamine responses. White-cell differential traits are strongly heritable and almost always represent benign individual baseline variation.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your baseline basophil count on a routine CBC tends to sit ${p >= 50 ? 'toward the upper end of normal' : 'toward the lower end of normal'}.`,
    whatToDo: 'Purely informational — helpful context on a routine Complete Blood Count.',
  },
  {
    match: /^basophil percentage/i,
    displayName: 'Basophil percentage of white blood cells',
    dirHigh: 'Higher baseline basophil share',
    dirLow: 'Lower baseline basophil share',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Percentage of total white blood cells that are basophils (<1% normally) — reflects benign inherited CBC variation.',
    whatItMeans: 'Basophil percentage divides basophil count by total white blood cell count. Because basophils are so scarce, small baseline shifts are routine and benign.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your baseline basophil percentage leans ${p >= 50 ? 'slightly higher within the normal range' : 'slightly lower within the normal range'}.`,
    whatToDo: 'Purely informational CBC context.',
  },
  {
    match: /^neutrophil-to-lymphocyte ratio$/i,
    displayName: 'Neutrophil-to-lymphocyte ratio (NLR)',
    dirHigh: 'Higher baseline NLR',
    dirLow: 'Lower baseline NLR',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Ratio of innate neutrophils to adaptive lymphocytes on a CBC — genetics shifts your healthy resting baseline.',
    whatItMeans: 'The neutrophil-to-lymphocyte ratio (NLR) compares two major white blood cell lineages. While acute illness temporarily spikes NLR, resting baseline NLR is noticeably heritable.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your resting baseline NLR leans ${p >= 50 ? 'higher than average' : 'lower than average'}.`,
    whatToDo: 'Informational context when viewing CBC white-cell ratios.',
  },

  // ── Sleep & respiratory ───────────────────────────────────────────────────
  {
    match: /^obstructive sleep apnea/i,
    displayName: 'Obstructive sleep apnea',
    dirHigh: 'Higher lifetime risk',
    dirLow: 'Lower lifetime risk',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Repeated brief upper-airway narrowing or breathing pauses during sleep — worth checking if you snore or wake unrefreshed.',
    whatItMeans: 'Obstructive sleep apnea happens when upper-airway throat muscles relax during sleep and momentarily narrow or block airflow, fragmenting sleep and dipping oxygen. Genetics influences airway anatomy and breathing drive even in lean adults.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your inherited risk is ${p >= 85 ? 'higher than most peers' : p <= 15 ? 'lower than most peers' : 'near average'}.`,
    whatToDo: 'If you notice loud snoring, waking unrefreshed, or nighttime SpO2 dips on a wearable, an at-home sleep study is easy and conclusive.',
  },
  {
    match: /^sleep apnea syndrome$/i,
    displayName: 'Sleep apnea syndrome',
    dirHigh: 'Higher lifetime risk',
    dirLow: 'Lower lifetime risk',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Broad sleep-apnea diagnosis category (primarily obstructive plus central breathing pauses during sleep).',
    whatItMeans: 'Sleep apnea syndrome (MONDO_0005296) covers repeated pauses in breathing during sleep across hospital and biobank records. Genetics influences airway anatomy and nighttime breathing control.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your inherited susceptibility for sleep apnea syndrome is ${p >= 85 ? 'higher than most peers' : p <= 15 ? 'lower than most peers' : 'near average'}.`,
    whatToDo: 'Mention loud snoring, daytime fatigue, or overnight SpO2 dips to your doctor; home sleep tests are straightforward.',
  },
  {
    match: /^insomnia$/i,
    displayName: 'Insomnia (clinical sleep disorder)',
    dirHigh: 'Higher vulnerability',
    dirLow: 'Lower vulnerability',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Inherited vulnerability to clinical insomnia (persistent trouble falling or staying asleep) — steady sleep timing and morning light pay extra dividends.',
    whatItMeans: 'Clinical insomnia (MONDO_0013600) polygenic scores capture baseline arousal in sleep-wake and circadian circuits. It does not mean you will have chronic insomnia, only that late caffeine or irregular schedules can disrupt sleep more easily.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, sleep consistency is ${p >= 85 ? 'an especially high-leverage habit' : 'good preventive care'}.`,
    whatToDo: 'Keep a consistent wake time, get morning outdoor daylight, and cut caffeine early in the afternoon.',
  },
  {
    match: /^insomnia measurement$/i,
    displayName: 'Insomnia symptoms (self-reported)',
    dirHigh: 'Higher survey symptom tilt',
    dirLow: 'Lower survey symptom tilt',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Biobank questionnaire score for self-reported sleeplessness or trouble staying asleep — broader than clinical insomnia.',
    whatItMeans: 'Insomnia measurement (EFO_0007876) comes from population surveys asking how often participants have trouble falling asleep or wake up in the middle of the night.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic overlap with self-reported insomnia symptoms is ${p >= 85 ? 'higher than most peers' : p <= 15 ? 'lower than most peers' : 'near average'}.`,
    whatToDo: 'Anchor wake time, morning outdoor light, and an early caffeine cutoff.',
  },
  {
    match: /^vital capacity$/i,
    displayName: 'Forced vital capacity (total lung volume)',
    dirHigh: 'Larger lung volume (favorable)',
    dirLow: 'Smaller lung volume',
    toneHigh: 'pine',
    toneLow: 'amber',
    oneLiner: 'Total air volume your lungs can exhale after a full deep breath (FVC) — higher percentiles are favorable.',
    whatItMeans: 'Vital capacity (FVC) measures the total volume of air you can forcibly exhale after inhaling fully. Higher scores indicate genetically larger baseline lung reserve.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your inherited total lung volume leans ${p >= 50 ? 'larger than average (favorable)' : 'smaller than average'}.`,
    whatToDo: 'Regular aerobic training helps preserve lung elasticity as you age.',
  },
  {
    match: /^forced expiratory volume$/i,
    displayName: 'Forced expiratory volume (FEV1 airflow)',
    dirHigh: 'Stronger 1-second airflow (favorable)',
    dirLow: 'Lower 1-second airflow',
    toneHigh: 'pine',
    toneLow: 'amber',
    oneLiner: 'How much air you can forcefully blow out in the first second (FEV1) — reflects airway caliber and lung power.',
    whatItMeans: 'Forced expiratory volume in 1 second (FEV1) measures both lung volume and how open your airways are during rapid exhalation. Higher percentiles are favorable and linked to lower COPD risk.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your inherited expiratory airflow leans ${p >= 50 ? 'stronger than average (favorable)' : 'lower than average'}.`,
    whatToDo: 'Avoid smoking and keep up regular aerobic conditioning to preserve airway reserve.',
  },
  {
    match: /^fev\/fvc ratio$/i,
    displayName: 'Airway flow ratio (FEV1/FVC)',
    dirHigh: 'More open airways (higher FEV1/FVC)',
    dirLow: 'Lower FEV1/FVC ratio',
    toneHigh: 'pine',
    toneLow: 'amber',
    oneLiner: 'Fraction of total lung volume exhaled in the first second — higher percentiles mean wider, less obstructed airways.',
    whatItMeans: 'FEV1/FVC is the primary spirometry ratio used to screen for airway obstruction and COPD. Higher percentiles indicate a genetically higher baseline ratio; inverted-sign COPD risk models are polarity-normalized to this same direction.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your inherited FEV1/FVC ratio leans ${p >= 50 ? 'higher than average' : 'lower than average'}.`,
    whatToDo: 'Avoid smoking and inhaled irritants; spirometry is the clinical test if airway symptoms ever arise.',
  },
  {
    match: /^glomerular filtration rate$/i,
    displayName: 'Kidney filtration rate (eGFR)',
    dirHigh: 'Higher baseline eGFR',
    dirLow: 'Lower baseline eGFR',
    toneHigh: 'pine',
    toneLow: 'amber',
    oneLiner: 'Estimated kidney filtration baseline (eGFR) — higher percentiles mean higher baseline filtration.',
    whatItMeans: 'Estimated glomerular filtration rate (eGFR) reflects how efficiently the kidneys filter blood, typically estimated from serum creatinine or cystatin C. Higher percentiles indicate higher baseline eGFR; inverted-sign CKD risk models are polarity-normalized to this same direction.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic eGFR baseline leans ${p >= 50 ? 'higher than average' : 'lower than average'}.`,
    whatToDo: 'Track actual eGFR alongside cystatin C (especially if you carry higher muscle mass, which raises creatinine independently of kidney function).',
  },
  {
    match: /^all-cause mortality \(female\)$/i,
    displayName: 'All-cause mortality (female composite risk)',
    dirHigh: 'Higher composite mortality hazard',
    dirLow: 'Lower composite mortality hazard',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Composite polygenic hazard score combining disease and risk-factor weights — lower percentiles mean lower mortality risk.',
    whatItMeans: 'This composite score weights multiple disease and risk-factor polygenic scores by their all-cause mortality log hazard ratios in female cohorts. Higher percentiles indicate higher modeled mortality hazard (and more years of life lost); lower percentiles indicate lower risk.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your composite mortality hazard score sits ${p <= 25 ? 'below average' : p >= 75 ? 'above average' : 'near average'}.`,
    whatToDo: 'Focus on the underlying modifiable drivers — blood pressure, ApoB, glycemic control, fitness, and cancer screening.',
  },
  {
    match: /^all-cause mortality \(male\)$/i,
    displayName: 'All-cause mortality (male composite risk)',
    dirHigh: 'Higher composite mortality hazard',
    dirLow: 'Lower composite mortality hazard',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Composite polygenic hazard score combining disease and risk-factor weights — lower percentiles mean lower mortality risk.',
    whatItMeans: 'This composite score weights multiple disease and risk-factor polygenic scores by their all-cause mortality log hazard ratios in male cohorts. Higher percentiles indicate higher modeled mortality hazard (and more years of life lost); lower percentiles indicate lower risk.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your composite mortality hazard score sits ${p <= 25 ? 'below average' : p >= 75 ? 'above average' : 'near average'}.`,
    whatToDo: 'Focus on the underlying modifiable drivers — blood pressure, ApoB, glycemic control, fitness, and cancer screening.',
  },
  {
    match: /^health trait$/i,
    displayName: 'Self-rated overall health',
    dirHigh: 'Better self-rated health',
    dirLow: 'Poorer self-rated health',
    toneHigh: 'pine',
    toneLow: 'amber',
    oneLiner: 'Self-reported overall health rating in UK Biobank — higher percentiles mean better self-rated health.',
    whatItMeans: 'This survey-based polygenic score reflects UK Biobank participants’ overall self-rated health. Reverse-coded models are polarity-normalized so higher percentiles consistently lean toward better self-rated health.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your survey-based self-rated health baseline sits ${p >= 60 ? 'above average' : p <= 40 ? 'below average' : 'near average'}.`,
    whatToDo: 'Informational survey baseline — rely on objective labs and clinical measurements.',
  },
  {
    match: /^health satisfaction measurement$/i,
    displayName: 'Health satisfaction (survey baseline)',
    dirHigh: 'Higher health satisfaction',
    dirLow: 'Lower health satisfaction',
    toneHigh: 'pine',
    toneLow: 'neutral',
    oneLiner: 'Self-reported satisfaction with personal health — higher percentiles mean higher satisfaction.',
    whatItMeans: 'Survey-based polygenic score for general happiness with one’s own health in UK Biobank. Reverse-coded models are polarity-normalized so higher percentiles mean higher satisfaction.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your survey health-satisfaction baseline sits ${p >= 60 ? 'above average' : p <= 40 ? 'below average' : 'near average'}.`,
    whatToDo: 'Informational survey trait — no clinical action required.',
  },
  {
    match: /^wellbeing measurement$/i,
    displayName: 'General happiness & wellbeing',
    dirHigh: 'Higher baseline happiness',
    dirLow: 'Lower baseline happiness',
    toneHigh: 'pine',
    toneLow: 'neutral',
    oneLiner: 'Self-reported general happiness in UK Biobank — higher percentiles mean higher baseline happiness.',
    whatItMeans: 'Survey-based polygenic score for general happiness and subjective wellbeing. Reverse-coded models are polarity-normalized so higher percentiles consistently indicate higher baseline wellbeing.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic wellbeing baseline sits ${p >= 60 ? 'above average' : p <= 40 ? 'below average' : 'near average'}.`,
    whatToDo: 'Informational behavioral trait — sleep, exercise, and social connection matter far more than genetics.',
  },
  {
    match: /^sugar avoidance/i,
    displayName: 'Sugar avoidance (never eat sugar)',
    dirHigh: 'More likely to avoid sugar',
    dirLow: 'Less likely to avoid sugar',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Self-reported dietary preference to avoid sugar-containing foods — higher percentiles mean stronger avoidance.',
    whatItMeans: 'Derived from the UK Biobank dietary questionnaire ("never eat sugar or foods/drinks containing sugar"). Higher percentiles lean toward avoiding sweet foods.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genes lean ${p >= 60 ? 'more toward avoiding sugar' : p <= 40 ? 'less toward avoiding sugar' : 'near average'}.`,
    whatToDo: 'Informational dietary preference trait.',
  },
  {
    match: /^sunscreen \/ uv protection use$/i,
    displayName: 'Sunscreen & UV protection use',
    dirHigh: 'More frequent UV protection use',
    dirLow: 'Less frequent UV protection use',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Self-reported habit of using sunscreen or UV protection — higher percentiles often correlate with fairer, sun-sensitive skin.',
    whatItMeans: 'Survey-based score for self-reported use of sun/UV protection in UK Biobank. Much of its genetic signal reflects pigmentation variants associated with sun sensitivity.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic profile leans ${p >= 60 ? 'toward more frequent sunscreen use' : p <= 40 ? 'toward less frequent sunscreen use' : 'near average'}.`,
    whatToDo: 'Informational behavioral/pigmentation trait.',
  },
  {
    match: /^chronotype measurement$/i,
    displayName: 'Chronotype (morning vs. evening)',
    dirHigh: 'Morning-leaning chronotype',
    dirLow: 'Evening-leaning chronotype',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Inherited circadian timing preference — higher percentiles lean toward morning person, lower toward night owl.',
    whatItMeans: 'Chronotype reflects your internal circadian phase preference. All chronotype models are normalized to the same scale: higher percentiles lean toward earlier waking (morningness) and lower percentiles lean toward later evenings.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic chronotype leans ${p >= 60 ? 'more morning-oriented' : p <= 40 ? 'more evening-oriented' : 'intermediate'}.`,
    whatToDo: 'Morning outdoor light and a consistent wake time anchor circadian rhythm regardless of baseline chronotype.',
  },
  {
    match: /^suntan$/i,
    displayName: 'Skin tanning response',
    dirHigh: 'Tans more easily',
    dirLow: 'Burns more easily / tans less',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'How easily skin tans versus burns after UV exposure — higher percentiles mean easier tanning.',
    whatItMeans: 'Skin tanning scores capture pigmentation variants (such as MC1R and IRF4) affecting melanin response to UV light. Reverse-coded survey models are normalized so higher percentiles consistently mean easier tanning and lower percentiles mean easier burning.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genes lean toward ${p >= 60 ? 'tanning more easily' : p <= 40 ? 'burning more easily / tanning less' : 'typical tanning response'}.`,
    whatToDo: 'Use broad-spectrum UV protection and routine skin checks, especially if your baseline leans toward burning.',
  },

  // ── Vascular, lipids, kidney, minerals & other biomarkers ─────────────────
  {
    match: /^hemorrhoid$/i,
    displayName: 'Hemorrhoids (swollen rectal veins)',
    dirHigh: 'Higher lifetime risk',
    dirLow: 'Lower lifetime risk',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Swollen veins in the lower rectum — driven by inherited connective-tissue and vascular-wall elasticity.',
    whatItMeans: 'Hemorrhoids happen when venous cushions in the lower rectum stretch under pressure. Large genetic studies show connective-tissue elasticity and vascular-wall structure are strongly heritable.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, inherited susceptibility is ${p >= 85 ? 'elevated' : p <= 15 ? 'low' : 'typical'}, though daily fiber and hydration largely determine symptoms.`,
    whatToDo: 'Keep daily fiber and hydration consistent and avoid straining; no medical action unless symptomatic.',
  },
  {
    match: /^calcium measurement$/i,
    displayName: 'Serum calcium setpoint',
    dirHigh: 'Higher baseline calcium',
    dirLow: 'Lower baseline calcium',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Your body’s genetically tuned serum calcium thermostat — high scores often sit near the upper edge of normal.',
    whatItMeans: 'Blood calcium is tightly regulated by the parathyroid glands and kidneys. Genetic differences in calcium-sensing receptors shift a person’s natural setpoint slightly higher or lower within the normal range.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your natural calcium setpoint sits ${p >= 85 ? 'near the upper end of normal' : p <= 15 ? 'near the lower end of normal' : 'near average'}.`,
    whatToDo: 'Helpful context if serum calcium ever reads borderline high on a routine metabolic panel (checking PTH and vitamin D clarifies it easily).',
  },
  {
    match: /^hearing disorder$/i,
    displayName: 'Age- and noise-related hearing loss',
    dirHigh: 'Higher vulnerability',
    dirLow: 'Lower vulnerability',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Gradual inner-ear hair-cell wear from noise and aging — hearing protection carries extra payoff.',
    whatItMeans: 'This score aggregates variants affecting cochlear sensory hair cells and their long-term resilience to loud noise and aging.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, protecting inner-ear hair cells from loud noise is ${p >= 85 ? 'especially high-leverage' : 'good preventive hygiene'}.`,
    whatToDo: 'Wear hearing protection at loud concerts, flights, or power-tool work, and consider a baseline audiogram.',
  },
  {
    match: /^pulmonary embolism$/i,
    displayName: 'Lung blood clot (pulmonary embolism)',
    dirHigh: 'Higher clotting risk',
    dirLow: 'Lower clotting risk',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Blood clots traveling from deep leg veins to the lungs — practical awareness on long flights and around surgery.',
    whatItMeans: 'Pulmonary embolism occurs when a deep-vein blood clot travels to the lung arteries. Common variants across coagulation pathways can raise baseline clotting tendency even without single mutations like Factor V Leiden.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, clotting susceptibility is ${p >= 85 ? 'higher than average' : p <= 15 ? 'lower than average' : 'typical'}. In healthy active adults, clots are usually triggered by prolonged immobility or surgery rather than happening spontaneously.`,
    whatToDo: 'Hydrate and walk/flex calves every 1–2 hours on flights >4 hours, and mention this baseline before major surgery.',
    linkedGvrKey: 'vte',
  },
  {
    match: /^abdominal aortic aneurysm$/i,
    displayName: 'Abdominal aortic aneurysm (AAA)',
    dirHigh: 'Higher lifetime risk',
    dirLow: 'Lower lifetime risk',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Gradual widening of the main artery in the abdomen — easy to screen with a quick painless ultrasound later in life.',
    whatItMeans: 'An abdominal aortic aneurysm is a gradual ballooning of the main blood vessel running through the abdomen. Because it is usually silent until large, knowing elevated risk early helps guide preventive screening.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your inherited AAA risk is ${p >= 85 ? 'higher than most peers' : p <= 15 ? 'lower than most peers' : 'near average'}. Avoiding smoking and keeping blood pressure clean dramatically cut real-world risk.`,
    whatToDo: 'Keep blood pressure well-controlled, avoid smoking, and discuss a one-time abdominal ultrasound screening in your late 50s–60s.',
  },
  {
    match: /^benign prostatic hyperplasia$/i,
    displayName: 'Enlarged prostate (BPH, non-cancerous)',
    dirHigh: 'Higher lifetime risk',
    dirLow: 'Lower lifetime risk',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Non-cancerous age-related enlargement of the prostate gland — completely distinct from prostate cancer.',
    whatItMeans: 'Benign prostatic hyperplasia (BPH) is non-cancerous enlargement of the prostate that can gradually slow urinary flow with age. BPH does not cause prostate cancer.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic tendency toward benign prostate enlargement is ${p >= 85 ? 'higher than most peers' : p <= 15 ? 'lower than most peers' : 'near average'}.`,
    whatToDo: 'No action needed without symptoms; mention urinary-flow changes early if they ever arise in later decades.',
  },
  {
    match: /^rectosigmoid junction neoplasm$/i,
    displayName: 'Lower-colon / rectal polyps & growths',
    dirHigh: 'Higher lifetime risk',
    dirLow: 'Lower lifetime risk',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Benign polyps or growths in the lower colon — staying on schedule with routine colonoscopy screening catches them early.',
    whatItMeans: 'The rectosigmoid junction is the lower bend of the large intestine where polyps commonly develop. Most growths begin as benign polyps that take years to change and are easily removed during standard screening colonoscopy.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, staying right on time for routine colon cancer screening (starting at age 45 under standard guidelines, or earlier with family history) is high-value.`,
    whatToDo: 'Stay on schedule with routine colonoscopy screening and keep daily dietary fiber high.',
  },
  {
    match: /^low density lipoprotein/i,
    displayName: 'LDL cholesterol ("bad" cholesterol)',
    dirHigh: 'Higher baseline LDL',
    dirLow: 'Lower baseline LDL',
    toneHigh: 'amber',
    toneLow: 'pine',
    oneLiner: 'Genetic tilt for circulating LDL cholesterol particles — compare directly against your real LDL-C and ApoB blood tests.',
    whatItMeans: 'LDL particles carry cholesterol into artery walls. Higher polygenic scores reflect slightly slower baseline clearance of LDL particles from the bloodstream.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic LDL baseline sits ${p >= 85 ? 'higher than most peers' : p <= 15 ? 'lower than most peers' : 'near average'}. Actual blood LDL-C and ApoB matter far more than the genetic score.`,
    whatToDo: 'Track ApoB and LDL-C on your lipid panel and consider a one-time Lipoprotein(a) test.',
    linkedGvrKey: 'ldl_prs',
  },
  {
    match: /^hematuria$/i,
    displayName: 'Blood in urine (hematuria)',
    dirHigh: 'Higher baseline tendency',
    dirLow: 'Lower tendency',
    toneHigh: 'amber',
    toneLow: 'neutral',
    oneLiner: 'Genetic tendency toward red blood cells on a urine test — often tied to benign kidney-filter thickness.',
    whatItMeans: 'Hematuria means red blood cells detected on a urine test. Common variants in kidney-filter collagen genes can cause harmless trace hematuria without kidney disease, though visible blood always warrants prompt evaluation.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, this provides useful background if a routine urinalysis ever notes trace microscopic blood (visible blood always warrants prompt medical evaluation).`,
    whatToDo: 'Informational — mention to your doctor if routine urinalysis detects trace microscopic blood.',
  },
  {
    match: /^microscopic hematuria$/i,
    displayName: 'Microscopic blood in urine (hematuria)',
    dirHigh: 'Higher baseline tendency',
    dirLow: 'Lower tendency',
    toneHigh: 'amber',
    toneLow: 'neutral',
    oneLiner: 'Genetic tendency toward trace microscopic red blood cells on a urine test — often tied to benign thin basement membranes.',
    whatItMeans: 'Microscopic hematuria refers specifically to trace red blood cells visible only on urinalysis or microscopy (not visible to the naked eye). Common collagen variants in kidney filters can explain benign persistent trace readings.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, this offers helpful context if routine urinalysis ever flags trace microscopic blood.`,
    whatToDo: 'Informational — discuss any persistent urinalysis blood findings with your clinician.',
  },
  {
    match: /^vitamin d level$/i,
    displayName: 'Vitamin D baseline level',
    dirHigh: 'Higher baseline vitamin D (favorable)',
    dirLow: 'Lower baseline vitamin D',
    toneHigh: 'pine',
    toneLow: 'amber',
    oneLiner: 'Genetic tendency for holding onto 25-OH vitamin D from sunlight and food — higher percentiles are favorable.',
    whatItMeans: 'Variants in vitamin D synthesis and binding proteins influence baseline circulating 25-OH vitamin D levels.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, your genetic baseline leans toward ${p >= 50 ? 'higher baseline vitamin D' : 'lower baseline vitamin D'}.`,
    whatToDo: 'Confirm with a routine 25-OH vitamin D blood test before choosing a supplement dose.',
    linkedGvrKey: 'vitd_variants',
  },
  {
    match: /^serum creatinine/i,
    displayName: 'Serum creatinine (muscle byproduct / kidney marker)',
    dirHigh: 'Higher baseline creatinine',
    dirLow: 'Lower baseline creatinine',
    toneHigh: 'neutral',
    toneLow: 'neutral',
    oneLiner: 'Muscle-metabolism byproduct used to estimate kidney filtration — high scores often reflect lean muscle mass rather than weak kidneys.',
    whatItMeans: 'Creatinine is produced steadily by skeletal muscle and filtered by the kidneys. Higher genetic scores frequently reflect greater lean muscle mass or tubular handling rather than weaker kidney function.',
    yourContext: (p) => `At the ${ordinalPct(p)} percentile, baseline serum creatinine leans ${p >= 50 ? 'slightly higher' : 'lower'}.`,
    whatToDo: 'If routine creatinine ever looks borderline high, a Cystatin C blood test separates muscle mass from true kidney filtration.',
  },
]

export function explainPrsTrait(score: PrsScore, siblings: PrsScore[] = []): PrsExplainer {
  const p = score.percentile != null ? Math.round(score.percentile) : 50
  const isHigh = p >= 50
  const hit = PRS_EXPLAINER_RULES.find((r) => r.match.test((score.trait || '').trim()))
  if (hit) {
    return {
      displayName: hit.displayName ?? titleCase(score.trait),
      dirLabel: isHigh ? hit.dirHigh : hit.dirLow,
      dirTone: isHigh ? hit.toneHigh : (hit.toneLow ?? 'pine'),
      oneLiner: hit.oneLiner,
      whatItMeans: hit.whatItMeans,
      yourContext: hit.yourContext(p, siblings),
      whatToDo: hit.whatToDo,
      linkedGvrKey: hit.linkedGvrKey,
    }
  }

  const cleanDesc = cleanTraitDescription(score.trait_description)
  const traitPhrase = cleanTraitPhrase(score.trait)
  const isDisease =
    score.category === 'screening' ||
    score.category === 'clinical' ||
    /disorder|disease|cancer|carcinoma|syndrome|neoplasm|aneurysm|hernia|injury|inflammation|headache|dermatitis|pain|infarction|atherosclerosis|angina|glaucoma|osteoporosis|fracture|diabetes|crohn|colitis|asthma|fibrillation|stroke/i.test(
      score.trait || '',
    )

  const dirLabel = isDisease
    ? (p >= 85 ? 'Higher genetic risk' : p <= 15 ? 'Lower genetic risk (favorable)' : 'Average genetic risk')
    : (p >= 85 ? `Higher baseline ${traitPhrase}` : p <= 15 ? `Lower baseline ${traitPhrase}` : `Average baseline ${traitPhrase}`)

  const dirTone: PrsExplainer['dirTone'] = isDisease
    ? (p >= 85 ? 'amber' : p <= 15 ? 'pine' : 'neutral')
    : 'neutral'

  const dirPhrase = isDisease
    ? (p >= 85
        ? `higher-than-average genetic risk for ${traitPhrase}`
        : p <= 15
          ? `lower-than-average genetic risk for ${traitPhrase}`
          : `near-average genetic risk for ${traitPhrase}`)
    : (p >= 85
        ? `toward higher baseline ${traitPhrase}`
        : p <= 15
          ? `toward lower baseline ${traitPhrase}`
          : `toward average baseline ${traitPhrase}`)

  return {
    displayName: titleCase(score.trait),
    dirLabel,
    dirTone,
    oneLiner: cleanDesc
      ? `${cleanDesc.replace(/\.$/, '')} — your ${ordinalPct(p)} percentile ${isDisease ? 'points to' : 'leans'} ${dirPhrase}.`
      : `Your ${ordinalPct(p)} percentile ${isDisease ? 'points to' : 'leans'} ${dirPhrase}.`,
    whatItMeans: cleanDesc
      ? `${cleanDesc.replace(/\.$/, '')}. This polygenic score adds up small effects across ${(score.n_used || score.n_resolved || 0).toLocaleString('en-US')} variants in your genome. Higher percentiles point toward ${isDisease ? `higher genetic risk for ${traitPhrase}` : `higher baseline ${traitPhrase}`}; lower percentiles point in the opposite direction.`
      : `This polygenic score combines ${(score.n_used || score.n_resolved || 0).toLocaleString('en-US')} genetic variants to estimate your inherited baseline for ${traitPhrase}. Higher percentiles indicate ${isDisease ? `higher genetic risk for ${traitPhrase}` : `higher baseline ${traitPhrase}`}; lower percentiles indicate the opposite.`,
    yourContext: `At the ${ordinalPct(p)} percentile, your genome ${isDisease ? 'shows' : 'leans'} ${dirPhrase} compared against ${score.reference_population || 'matched'} reference genomes${score.n_gwas ? ` (${score.n_gwas.toLocaleString('en-US')} study participants)` : ''}.`,
    whatToDo: p >= 85 && isDisease
      ? 'Use this as context alongside real labs, vitals, and family history — measured clinical results always take priority over a polygenic score.'
      : 'Informational baseline — no specific action required based on this score alone.',
  }
}

// ── Related PRS Trait Clusters & Honest Divergence Analysis ──────────────────

export interface PrsTraitCluster {
  id: string
  label: string
  /**
   * True ONLY when traits in this cluster share the same directional polarity
   * (higher percentile consistently points in the same risk/direction across
   * phenotypes, e.g. depression/mood or blood pressure). False for domains
   * containing mathematically inverse or orthogonal traits (e.g. RR interval
   * vs. ventricular rate, HDL vs. LDL, MPV vs. platelet count, neutrophil %
   * vs. lymphocyte %, BMD vs. osteoporosis) where opposite percentiles mean
   * agreement rather than divergence.
   */
  comparablePolarity: boolean
}

const PRS_TRAIT_CLUSTERS: {
  id: string
  label: string
  comparablePolarity: boolean
  match: RegExp
}[] = [
  {
    id: 'mood-depression',
    label: 'Depression & mood',
    comparablePolarity: true,
    match: /depress|anxiety|nerves, anxiety|neuroticism|worry measurement|bipolar|self-injurious/i,
  },
  {
    id: 'body-composition',
    label: 'Body composition & strength',
    comparablePolarity: false,
    match: /lean body mass|grip strength|body mass index|waist|body fat|fat-free mass|comparative body size|obesity/i,
  },
  {
    id: 'lipids-cad',
    label: 'Lipids & coronary heart risk',
    comparablePolarity: false,
    match: /cholesterol|lipoprotein|triglyceride|apolipoprotein|hyperlipidemia|coronary|myocardial|angina|atherosclerosis/i,
  },
  {
    id: 'blood-pressure',
    label: 'Blood pressure',
    comparablePolarity: true,
    match: /blood pressure|hypertension|pulse pressure/i,
  },
  {
    id: 'glycemia-diabetes',
    label: 'Blood sugar & diabetes',
    comparablePolarity: true,
    match: /diabetes|glucose|hba1c|glycated hemoglobin|insulin resistance|fasting insulin|blood insulin/i,
  },
  {
    id: 'hematology-platelets',
    label: 'Platelets & clotting',
    comparablePolarity: false,
    match: /platelet|venous thromboembolism|pulmonary embolism|deep vein thrombosis/i,
  },
  {
    id: 'hematology-rbc',
    label: 'Red blood cells & hemoglobin',
    comparablePolarity: false,
    match: /erythrocyte|red blood cell|mean corpuscular|hemoglobin|hematocrit|reticulocyte/i,
  },
  {
    id: 'hematology-wbc',
    label: 'White blood cells',
    comparablePolarity: false,
    match: /leukocyte|white blood cell|neutrophil|lymphocyte|eosinophil|monocyte|basophil/i,
  },
  {
    id: 'sleep-circadian',
    label: 'Sleep & circadian rhythm',
    comparablePolarity: false,
    match: /insomnia|sleep|chronotype|snoring|nap during day|ease of getting up/i,
  },
  {
    id: 'ecg-heart-rhythm',
    label: 'Heart rhythm & ECG',
    comparablePolarity: false,
    match: /qrs duration|rr interval|pp interval|pr interval|qt interval|ventricular rate|heart rate|atrial fibrillation/i,
  },
  {
    id: 'bone-density',
    label: 'Bone density & strength',
    comparablePolarity: false,
    match: /velocity of sound|bone quantitative ultrasound|bone tissue density|bone mineral density|osteoporosis|bone fracture/i,
  },
  {
    id: 'eye-vision',
    label: 'Eye pressure & structure',
    comparablePolarity: false,
    match: /intraocular pressure|glaucoma|corneal|eye measurement|macular degeneration|cataract|myopia/i,
  },
  {
    id: 'liver-bilirubin',
    label: 'Liver & bilirubin',
    comparablePolarity: false,
    match: /bilirubin|gamma-glutamyl|ggt|alanine aminotransferase|aspartate aminotransferase|alkaline phosphatase|liver|cirrhosis|steatotic/i,
  },
  {
    id: 'kidney-urinary',
    label: 'Kidney & urinary markers',
    comparablePolarity: false,
    match: /creatinine|glomerular filtration|kidney|hematuria|uric acid|urate/i,
  },
  {
    id: 'respiratory-lung',
    label: 'Lung function & airways',
    comparablePolarity: false,
    match: /vital capacity|forced expiratory volume|peak expiratory flow|asthma|chronic obstructive pulmonary/i,
  },
]

export function getRelatedTraitCluster(
  score: Pick<PrsScore, 'trait' | 'trait_efo'>,
): PrsTraitCluster | null {
  const trait = (score.trait || '').trim()
  if (!trait) return null
  const hit = PRS_TRAIT_CLUSTERS.find((c) => c.match.test(trait))
  return hit ? { id: hit.id, label: hit.label, comparablePolarity: hit.comparablePolarity } : null
}

export function formatPrsSource(source: string | null | undefined): string {
  if (source === 'in_app') return 'In-app panel'
  if (source === 'pgsc_calc') return 'PGS Catalog'
  return source ? source : 'PGS Catalog'
}

export interface RelatedScoreEntry {
  score: PrsScore
  displayName: string
  groupKey: string
  isSameEfo: boolean
}

export interface ClusterDivergenceInfo {
  cluster: PrsTraitCluster | null
  siblingCount: number
  relatedScores: RelatedScoreEntry[]
  minPct: number | null
  maxPct: number | null
  spread: number
  isWideSpread: boolean
}

export const WIDE_PRS_SPREAD_THRESHOLD = 30

/**
 * Cross-reference sibling models (same EFO) and related scores in the same
 * biological domain (different EFOs, e.g. MDD vs. self-reported depressive
 * symptoms vs. Depression ICD-10). Never averages or combines overlapping
 * percentiles — instead surfaces spread honestly when models diverge widely.
 */
export type PrsClusterIndex = Map<string, RelatedScoreEntry[]>

/** Pre-index PRS trait groups by related cluster id in O(N) so rendering N rows
 *  looks up related scores in O(1) instead of O(N²) scans per render. */
export function buildPrsClusterIndex(
  allGroups: { key: string; scores: PrsScore[] }[],
  explanationByKey?: Map<string, ReturnType<typeof explainPrsTrait>>,
): PrsClusterIndex {
  const index: PrsClusterIndex = new Map()
  for (const g of allGroups) {
    const gLead = g.scores[0]
    if (!gLead) continue
    const gCluster = getRelatedTraitCluster(gLead)
    if (!gCluster) continue
    const exp = explanationByKey?.get(g.key) ?? explainPrsTrait(gLead, g.scores)
    const entry: RelatedScoreEntry = {
      score: gLead,
      displayName: exp.displayName,
      groupKey: g.key,
      isSameEfo: false,
    }
    const list = index.get(gCluster.id)
    if (list) list.push(entry)
    else index.set(gCluster.id, [entry])
  }
  for (const list of index.values()) {
    list.sort((a, b) => (b.score.percentile ?? -1) - (a.score.percentile ?? -1))
  }
  return index
}

export function analyzePrsClusterContext(
  lead: PrsScore,
  siblings: PrsScore[],
  allGroups: { key: string; scores: PrsScore[] }[],
  currentGroupKey?: string,
  clusterIndex?: PrsClusterIndex,
): ClusterDivergenceInfo {
  const cluster = getRelatedTraitCluster(lead)
  const selfKey = currentGroupKey ?? (lead.trait_efo || lead.trait.toLowerCase())
  const relatedScores: RelatedScoreEntry[] = []

  if (cluster) {
    if (clusterIndex) {
      for (const entry of clusterIndex.get(cluster.id) ?? []) {
        if (entry.groupKey !== selfKey) relatedScores.push(entry)
      }
    } else {
      for (const g of allGroups) {
        if (g.key === selfKey) continue
        const gLead = g.scores[0]
        if (!gLead) continue
        const gCluster = getRelatedTraitCluster(gLead)
        if (!gCluster || gCluster.id !== cluster.id) continue
        const exp = explainPrsTrait(gLead, g.scores)
        relatedScores.push({
          score: gLead,
          displayName: exp.displayName,
          groupKey: g.key,
          isSameEfo: false,
        })
      }
      relatedScores.sort((a, b) => (b.score.percentile ?? -1) - (a.score.percentile ?? -1))
    }
  }

  // Only compare percentiles across same-EFO siblings plus clusters with
  // matching directional polarity — inverse/orthogonal traits (e.g. RR interval
  // vs. ventricular rate, HDL vs. LDL, MPV vs. platelet count) stay cross-linked
  // for navigation without falsely flagging wide numerical spread as uncertainty.
  const allPctValues: number[] = []
  for (const s of siblings) {
    if (s.calibrated && s.percentile != null) allPctValues.push(Math.round(s.percentile))
  }
  if (cluster?.comparablePolarity) {
    for (const r of relatedScores) {
      if (r.score.calibrated && r.score.percentile != null) {
        allPctValues.push(Math.round(r.score.percentile))
      }
    }
  }

  const minPct = allPctValues.length >= 2 ? Math.min(...allPctValues) : null
  const maxPct = allPctValues.length >= 2 ? Math.max(...allPctValues) : null
  const spread = minPct != null && maxPct != null ? maxPct - minPct : 0

  return {
    cluster,
    siblingCount: Math.max(0, siblings.length - 1),
    relatedScores,
    minPct,
    maxPct,
    spread,
    isWideSpread: spread >= WIDE_PRS_SPREAD_THRESHOLD,
  }
}

// ── Dynamic Genes vs. Reality Briefs & Actionable Advice ─────────────────────
