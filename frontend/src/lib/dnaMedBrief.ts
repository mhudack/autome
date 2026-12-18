/** Drug-first medication profile builders for the DNA Medications tab. */
import type { PharmCatGene, PharmCatRecommendation } from '../types'
import type { Insight } from './dnaInsights'
import { cleanClinicalRecText, formatStarAllele, titleCase } from './dnaUi'

export interface MedicationProfile {
  id: string
  genes: PharmCatGene[]
  drugHeadline: string
  specificDrugs: string
  severity: 'Actionable' | 'Dose lower' | 'Monitor' | 'Mostly historical'
  tone: 'amber' | 'blue' | 'neutral'
  priority: boolean
  historical?: boolean
  shortSummary: string
  plainEnglish: string
  tellDoctor: string
  recommendations: {
    drug: string
    source: string
    classification: string
    recommendation: string
    implications: string
  }[]
  linkedInsights: Insight[]
}

interface MedProfileTemplate {
  id: string
  geneSymbols: string[]
  drugHeadline: string
  specificDrugs: string
  severity: MedicationProfile['severity']
  tone: MedicationProfile['tone']
  priority: boolean
  historical?: boolean
  shortSummary: string
  plainEnglish: string
  tellDoctor: (genes: PharmCatGene[]) => string
  insightKeywords: string[]
}

const MED_PROFILE_TEMPLATES: MedProfileTemplate[] = [
  {
    id: 'statins',
    geneSymbols: ['SLCO1B1', 'ABCG2'],
    drugHeadline: 'Statins (cholesterol medications)',
    specificDrugs: 'Simvastatin, atorvastatin, lovastatin, rosuvastatin',
    severity: 'Actionable',
    tone: 'amber',
    priority: true,
    shortSummary: 'Your liver transports certain statins out of the bloodstream more slowly, raising the chance of statin-related muscle aches at higher doses.',
    plainEnglish: 'The SLCO1B1 and ABCG2 transporters pull statin medications from your bloodstream into your liver, where they lower cholesterol. Reduced transporter function leaves more of certain statins (especially simvastatin, lovastatin, or high-dose atorvastatin) circulating in muscle tissue. This does not rule out statins — it guides picking a better-tolerated molecule and starting dose.',
    tellDoctor: (gs) => `I carry ${gs.map((g) => `${g.gene} ${formatStarAllele(g.diplotype)} (${g.phenotype || 'variant'})`).join(' and ')}. If we start a statin, please follow CPIC dosing guidance or consider better-tolerated alternatives.`,
    insightKeywords: ['statin'],
  },
  {
    id: 'ugt1a1-irinotecan',
    geneSymbols: ['UGT1A1'],
    drugHeadline: 'Irinotecan (chemo), atazanavir & bilirubin clearance',
    specificDrugs: 'Irinotecan, belinostat, atazanavir (HIV); also linked to benign elevated bilirubin',
    severity: 'Actionable',
    tone: 'amber',
    priority: true,
    shortSummary: 'Slower UGT1A1 liver clearance — often the benign reason total bilirubin sits slightly high — and important before certain oncology or HIV drugs.',
    plainEnglish: 'UGT1A1 packages bilirubin (a normal yellow breakdown product of old red blood cells) and a small group of specialist medications so your body can clear them. Reduced UGT1A1 activity commonly causes mild, harmless Gilbert-pattern bilirubin elevation on routine blood panels, and increases side-effect or jaundice risk with irinotecan, belinostat, and atazanavir.',
    tellDoctor: (gs) => `I carry ${gs.map((g) => `${g.gene} ${formatStarAllele(g.diplotype)} (${g.phenotype || 'reduced activity'})`).join(', ')}. Please note this for benign bilirubin elevation and adjust or substitute if irinotecan, belinostat, or atazanavir is ever considered.`,
    insightKeywords: ['irinotecan', 'bilirubin'],
  },
  {
    id: 'nat2-acetylator',
    geneSymbols: ['NAT2'],
    drugHeadline: 'Hydralazine (blood pressure), isoniazid & sulfa drugs',
    specificDrugs: 'Hydralazine, isoniazid (TB), sulfasalazine, amifampridine, procainamide',
    severity: 'Actionable',
    tone: 'amber',
    priority: true,
    shortSummary: 'Your body clears a specific family of older blood-pressure, antibiotic, and autoimmune drugs more slowly ("slow acetylator"), so standard doses can build up.',
    plainEnglish: 'The NAT2 enzyme attaches a chemical tag ("acetylation") to clear a specific set of prescription medications. With reduced NAT2 activity, everyday modern drugs are mostly unaffected, but hydralazine, isoniazid, sulfasalazine, and amifampridine can reach higher blood levels and cause preventable side effects unless started conservatively.',
    tellDoctor: (gs) => `I am a ${gs.map((g) => `${g.gene} ${formatStarAllele(g.diplotype)} (${g.phenotype || 'slow acetylator'})`).join(', ')}. Please start at lower doses and monitor closely if prescribing hydralazine, isoniazid, or sulfonamide drugs.`,
    insightKeywords: ['acetylator', 'nat2', 'hydralazine'],
  },
  {
    id: 'warfarin',
    geneSymbols: ['VKORC1', 'CYP4F2', 'CYP2C9'],
    drugHeadline: 'Warfarin (Coumadin) blood thinner & NSAIDs',
    specificDrugs: 'Warfarin (vitamin-K blood thinner); newer blood thinners like apixaban are unaffected',
    severity: 'Dose lower',
    tone: 'amber',
    priority: true,
    shortSummary: 'Altered sensitivity or clearance for warfarin — if ever needed, conservative starting doses and close INR monitoring prevent over-thinning.',
    plainEnglish: 'Warfarin dosing depends on how sensitive your vitamin-K clotting target is (VKORC1 / CYP4F2) and how quickly your liver clears the drug (CYP2C9). Modern oral blood thinners (DOACs like apixaban or rivaroxaban) are unaffected by these variants, but if warfarin is ever prescribed, genetics guides a safer starting dose.',
    tellDoctor: (gs) => `I carry ${gs.map((g) => `${g.gene} ${formatStarAllele(g.diplotype)}`).join(' · ')}. If warfarin is ever prescribed, please use pharmacogenetic-guided lower starting doses and monitor INR closely.`,
    insightKeywords: ['warfarin', 'blood thinner', 'nsaid'],
  },
  {
    id: 'cyp2c19',
    geneSymbols: ['CYP2C19'],
    drugHeadline: 'Clopidogrel (Plavix), acid-reflux PPIs & certain SSRIs',
    specificDrugs: 'Clopidogrel, omeprazole/esomeprazole, citalopram, escitalopram, voriconazole',
    severity: 'Actionable',
    tone: 'amber',
    priority: true,
    shortSummary: 'Altered activation or breakdown of antiplatelet drug clopidogrel, common proton-pump inhibitors, and several SSRIs.',
    plainEnglish: 'CYP2C19 activates clopidogrel (a common post-stent blood thinner) and clears many stomach-acid PPIs and SSRI antidepressants. Depending on whether your activity is reduced or rapid, doctors may choose an alternative antiplatelet or adjust PPI/SSRI dosing.',
    tellDoctor: (gs) => `I carry ${gs.map((g) => `${g.gene} ${formatStarAllele(g.diplotype)} (${g.phenotype || 'variant'})`).join(', ')}. Please check CPIC guidance before prescribing clopidogrel, PPIs, or CYP2C19-cleared SSRIs.`,
    insightKeywords: ['clopidogrel', 'ppi', 'cyp2c19'],
  },
  {
    id: 'cyp2d6',
    geneSymbols: ['CYP2D6'],
    drugHeadline: 'Codeine, tramadol, tamoxifen & several antidepressants',
    specificDrugs: 'Codeine, tramadol, tamoxifen, ondansetron, tricyclic antidepressants, atomoxetine',
    severity: 'Actionable',
    tone: 'amber',
    priority: true,
    shortSummary: 'Changes how your body activates pain relievers like codeine/tramadol and processes several psychiatric and oncology drugs.',
    plainEnglish: 'CYP2D6 converts prodrugs like codeine and tramadol into their active pain-relieving forms and clears dozens of common medications. Non-normal CYP2D6 activity can mean pain drugs either fail to work or convert too strongly.',
    tellDoctor: (gs) => `I carry ${gs.map((g) => `${g.gene} ${formatStarAllele(g.diplotype)} (${g.phenotype || 'variant'})`).join(', ')}. Please check CPIC guidance before prescribing codeine, tramadol, tamoxifen, or CYP2D6-cleared medications.`,
    insightKeywords: ['codeine', 'tramadol', 'cyp2d6'],
  },
  {
    id: 'cyp3a',
    geneSymbols: ['CYP3A4', 'CYP3A5'],
    drugHeadline: 'Tacrolimus & drugs cleared via the CYP3A liver route',
    specificDrugs: 'Tacrolimus (transplant), certain calcium-channel blockers, some statins & sleep/anxiety meds',
    severity: 'Monitor',
    tone: 'blue',
    priority: false,
    shortSummary: 'CYP3A4 and CYP3A5 clear a broad share of prescription drugs. Note that CYP3A5 *3/*3 is the standard baseline in ~85% of European-ancestry adults.',
    plainEnglish: 'CYP3A4 and CYP3A5 together metabolize nearly half of prescription drugs. One crucial point prevents false alarm: CYP3A5 *3/*3 ("poor metabolizer") is actually the default in most European-ancestry adults, so standard FDA dosing was designed around it. Alongside reduced CYP3A4 activity (such as *1/*22), narrow-window CYP3A substrates like tacrolimus warrant routine level monitoring.',
    tellDoctor: (gs) => `I carry ${gs.map((g) => `${g.gene} ${formatStarAllele(g.diplotype)} (${g.phenotype || 'variant'})`).join(' and ')}. Standard starting doses fit most everyday meds, with routine monitoring on narrow-window CYP3A substrates like tacrolimus.`,
    insightKeywords: ['tacrolimus', 'cyp3a'],
  },
  {
    id: 'thiopurines',
    geneSymbols: ['TPMT', 'NUDT15'],
    drugHeadline: 'Thiopurines (azathioprine, mercaptopurine)',
    specificDrugs: 'Azathioprine, 6-mercaptopurine, thioguanine (autoimmune & oncology)',
    severity: 'Actionable',
    tone: 'amber',
    priority: true,
    shortSummary: 'Reduced breakdown of thiopurine immunosuppressants — requires substantial dose reduction to protect white blood cell counts.',
    plainEnglish: 'TPMT and NUDT15 inactivate thiopurine drugs used for IBD, autoimmune conditions, and certain leukemias. Standard doses in reduced-activity carriers can cause severe bone-marrow suppression.',
    tellDoctor: (gs) => `I carry ${gs.map((g) => `${g.gene} ${formatStarAllele(g.diplotype)} (${g.phenotype || 'variant'})`).join(' and ')}. Please reduce starting dose per CPIC guidelines if azathioprine or mercaptopurine is ever prescribed.`,
    insightKeywords: ['azathioprine', 'thiopurine', 'tpmt', 'nudt15'],
  },
  {
    id: 'dpyd',
    geneSymbols: ['DPYD'],
    drugHeadline: 'Fluoropyrimidine chemotherapy (5-FU, capecitabine)',
    specificDrugs: 'Fluorouracil (5-FU), capecitabine',
    severity: 'Actionable',
    tone: 'amber',
    priority: true,
    shortSummary: 'Reduced clearance of fluoropyrimidine oncology drugs — critical dose adjustment before any 5-FU or capecitabine therapy.',
    plainEnglish: 'DPYD clears fluorouracil and capecitabine. Decreased DPD enzyme activity significantly increases toxicity risk unless doses are reduced upfront per CPIC oncology guidelines.',
    tellDoctor: (gs) => `I carry ${gs.map((g) => `${g.gene} ${formatStarAllele(g.diplotype)} (${g.phenotype || 'variant'})`).join(', ')}. Dose adjustment per CPIC is critical before fluorouracil or capecitabine.`,
    insightKeywords: ['fluorouracil', 'capecitabine', 'dpyd'],
  },
  {
    id: 'ifnl3',
    geneSymbols: ['IFNL3'],
    drugHeadline: 'Older Hepatitis C interferon therapy',
    specificDrugs: 'Peginterferon-alfa + ribavirin (largely replaced by modern oral antivirals)',
    severity: 'Mostly historical',
    tone: 'neutral',
    priority: false,
    historical: true,
    shortSummary: 'Influenced response to older interferon injections for Hepatitis C — rarely relevant today because modern oral direct-acting antivirals work regardless of genotype.',
    plainEnglish: 'IFNL3 regulates an antiviral immune signal that used to predict whether older peginterferon regimens cleared Hepatitis C. Modern oral direct-acting antivirals (DAAs) cure >95% of cases regardless of IFNL3 status, so this variant is primarily of historical interest.',
    tellDoctor: (gs) => `${gs.map((g) => `${g.gene} ${formatStarAllele(g.diplotype)}`).join(', ')} — affects older interferon Hepatitis C regimens; no impact on modern oral antivirals.`,
    insightKeywords: ['hepatitis c', 'ifnl3'],
  },
]

function isActionablePharmCatGene(g: PharmCatGene): boolean {
  const status = (g.status ?? '').toLowerCase()
  if (status && status !== 'called' && status !== 'ambiguous') return false
  if (!g.diplotype) return false
  const gene = g.gene.toUpperCase()
  if (gene === 'CACNA1S' || gene === 'RYR1' || gene === 'CFTR') return false
  const ph = (g.phenotype ?? '').toLowerCase().trim()
  if (ph.includes('indeterminate')) return false
  if (ph && /^(?:likely\s+)?normal\b/.test(ph)) return false
  // Single-variant genes like VKORC1, IFNL3, CYP4F2 may carry a variant diplotype with empty phenotype
  if (!ph) {
    const dip = g.diplotype.toLowerCase()
    if (dip === 'reference/reference' || dip === '*1/*1') return false
    if (dip.includes('reference') && !dip.includes('variant')) return false
  }
  return true
}

function recsForGeneSymbols(
  symbols: string[],
  allRecs: PharmCatRecommendation[],
): MedicationProfile['recommendations'] {
  const set = new Set(symbols.map((s) => s.toUpperCase()))
  const seen = new Set<string>()
  const out: MedicationProfile['recommendations'] = []
  for (const r of allRecs) {
    const rGenes = (r.genes ?? '')
      .split(/[,;/\s]+/)
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean)
    if (!rGenes.some((g) => set.has(g))) continue
    const cleanRec = cleanClinicalRecText(r.recommendation)
    const drug = (r.drug ?? '').trim()
    if (!drug || !cleanRec) continue
    const key = `${drug.toLowerCase()}|${cleanRec.slice(0, 60)}`
    if (seen.has(key)) continue
    seen.add(key)
    out.push({
      drug,
      source: r.source ?? 'CPIC',
      classification: r.classification ?? '',
      recommendation: cleanRec,
      implications: cleanClinicalRecText(r.implications),
    })
  }
  return out
}

export function buildMedicationProfiles(
  genes: PharmCatGene[],
  recommendations: PharmCatRecommendation[],
  medInsights: Insight[] = [],
): MedicationProfile[] {
  const actionable = genes.filter(isActionablePharmCatGene)
  const bySymbol = new Map(actionable.map((g) => [g.gene.toUpperCase(), g]))
  const consumed = new Set<string>()
  const profiles: MedicationProfile[] = []

  for (const tpl of MED_PROFILE_TEMPLATES) {
    const matchedGenes = tpl.geneSymbols
      .map((sym) => bySymbol.get(sym))
      .filter((g): g is PharmCatGene => Boolean(g))
    if (matchedGenes.length === 0) continue
    matchedGenes.forEach((g) => consumed.add(g.gene.toUpperCase()))
    const linkedInsights = medInsights.filter((ins) => {
      const text = `${ins.title} ${ins.verdict}`.toLowerCase()
      return tpl.insightKeywords.some((kw) => text.includes(kw))
    })
    profiles.push({
      id: tpl.id,
      genes: matchedGenes,
      drugHeadline: tpl.drugHeadline,
      specificDrugs: tpl.specificDrugs,
      severity: tpl.severity,
      tone: tpl.tone,
      priority: tpl.priority,
      historical: tpl.historical,
      shortSummary: tpl.shortSummary,
      plainEnglish: tpl.plainEnglish,
      tellDoctor: tpl.tellDoctor(matchedGenes),
      recommendations: recsForGeneSymbols(
        matchedGenes.map((g) => g.gene),
        recommendations,
      ),
      linkedInsights,
    })
  }

  // Dynamic fallback for any additional non-normal CPIC gene not in templates
  for (const g of actionable) {
    if (consumed.has(g.gene.toUpperCase())) continue
    const recs = recsForGeneSymbols([g.gene], recommendations)
    const drugList = [...new Set(recs.map((r) => titleCase(r.drug)))].slice(0, 4)
    const headline = drugList.length > 0
      ? `${drugList.join(', ')} (${g.gene})`
      : `${g.gene} medication processing`
    profiles.push({
      id: `gene-${g.gene.toLowerCase()}`,
      genes: [g],
      drugHeadline: headline,
      specificDrugs: drugList.length > 0 ? drugList.join(', ') : `${g.gene} substrates`,
      severity: 'Actionable',
      tone: 'amber',
      priority: true,
      shortSummary: `${g.phenotype || 'Variant detected'} (${formatStarAllele(g.diplotype)}) — check dosing guidance before starting medications cleared by ${g.gene}.`,
      plainEnglish: `Your genome carries ${g.gene} ${formatStarAllele(g.diplotype)}${g.phenotype ? ` (${g.phenotype})` : ''}. Share this result with your prescriber or pharmacist when starting medications metabolized by ${g.gene}.`,
      tellDoctor: `I carry ${g.gene} ${formatStarAllele(g.diplotype)}${g.phenotype ? ` (${g.phenotype})` : ''}. Please check CPIC dosing guidelines for drugs cleared by ${g.gene}.`,
      recommendations: recs,
      linkedInsights: medInsights.filter((ins) =>
        `${ins.title} ${ins.technical_detail ?? ''}`.toLowerCase().includes(g.gene.toLowerCase()),
      ),
    })
  }

  return profiles
}

// ── Plain-English Polygenic Score Explainers & Directionality ────────────────
