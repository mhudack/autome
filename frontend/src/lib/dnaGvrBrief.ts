/** Genes vs. Reality brief and executive summary builders. */
import type { PriorPhenotypeEntry } from '../types'
import { formatStarAllele, ordinalPct } from './dnaUi'

export interface GvrHistoryItem {
  date: string
  marker: string
  value: number
  unit: string
  ref: string
  flagged: boolean
}

export interface GvrBrief {
  headline: string
  verdictDetail: string
  whatItMeasures: string
  advice: string[]
  history: GvrHistoryItem[]
  insightKeywords: string[]
}

const GVR_BIOLOGY: Record<string, { what: string; keywords: string[]; defaultAdvice: string[] }> = {
  ldl_prs: {
    what: 'LDL cholesterol and non-HDL cholesterol measure cholesterol carried inside artery-clogging ApoB particles. Your LDL polygenic score estimates how high LDL tends to run from genetics alone.',
    keywords: ['ldl', 'cholesterol'],
    defaultAdvice: [
      'Track ApoB alongside LDL-C on routine lipid panels — ApoB directly counts plaque-forming particles.',
      'Add a one-time Lipoprotein(a) [Lp(a)] blood test if you have never measured it.',
      'Discuss target LDL-C and ApoB thresholds with your physician in light of blood pressure and family history.',
    ],
  },
  cad_prs: {
    what: 'Coronary artery disease (CAD) reflects plaque buildup in the arteries feeding your heart muscle. Pairing your CAD polygenic score with ApoB, hs-CRP, Lp(a), and coronary calcium (CAC) shows whether risk is actually expressing.',
    keywords: ['coronary artery', 'heart attack'],
    defaultAdvice: [
      'Keep ApoB, LDL-C, blood pressure, and hs-CRP well controlled — modifiable risk factors dominate real-world heart risk.',
      'Ensure you have a one-time Lipoprotein(a) test on file to complete your cardiovascular baseline.',
    ],
  },
  ugt1a1_bilirubin: {
    what: 'Total bilirubin measures the yellow breakdown pigment of old red blood cells cleared by your liver via the UGT1A1 enzyme. ALT, AST, and GGT check whether liver cells themselves are inflamed or injured.',
    keywords: ['bilirubin'],
    defaultAdvice: [
      'Mild isolated total bilirubin bumps with normal ALT, AST, and GGT are classic benign Gilbert-pattern genetics and need no liver treatment.',
      'If bilirubin spikes sharply or liver enzymes (ALT/AST/GGT) rise together, review promptly with your doctor.',
      'Flag UGT1A1 reduced-metabolizer status before specialist drugs like irinotecan, belinostat, or atazanavir.',
    ],
  },
  slco1b1_lipids: {
    what: 'SLCO1B1 is a liver transporter that clears statin medications from the bloodstream. Unlike a polygenic risk score, this pharmacogenomic rule guides which statin and starting dose fit best whenever cholesterol therapy is considered.',
    keywords: ['statin'],
    defaultAdvice: [
      'Share your SLCO1B1 call with your doctor before starting any statin.',
      'Per CPIC guidelines for decreased SLCO1B1 function, prefer better-tolerated options (like rosuvastatin or pravastatin), avoid high-dose simvastatin, and monitor for muscle aches.',
      'Non-statin lipid therapies (such as ezetimibe) are unaffected by SLCO1B1.',
    ],
  },
  sbp_prs: {
    what: 'Systolic blood pressure (the top number) measures artery pressure when the heart contracts. Keeping resting home readings cleanly below 120–125 mmHg protects both heart and brain vessels.',
    keywords: ['blood pressure', 'hypertension'],
    defaultAdvice: [
      'Log occasional calm morning home-cuff readings so your blood pressure trend stays current.',
      'Aerobic exercise, sleep quality, potassium-rich whole foods, and limiting excess sodium are the strongest levers.',
    ],
  },
  dbp_prs: {
    what: 'Diastolic blood pressure (the bottom number) measures artery pressure between heartbeats while the heart refills.',
    keywords: ['blood pressure', 'hypertension'],
    defaultAdvice: [
      'Track diastolic alongside systolic readings on occasional calm home blood-pressure checks.',
      'Keep resting readings under 80 mmHg through regular aerobic conditioning and restorative sleep.',
    ],
  },
  af_prs: {
    what: 'Atrial fibrillation (AFib) is an irregular upper-chamber heart rhythm. We pair your AFib polygenic score with resting heart rate and any irregular-rhythm alerts.',
    keywords: ['atrial fibrillation'],
    defaultAdvice: [
      'Keep wearable irregular-rhythm notifications enabled for effortless passive monitoring.',
      'Good sleep quality, moderating alcohol, and healthy blood pressure are the biggest modifiable buffers against AFib.',
    ],
  },
  iop_prs: {
    what: 'Intraocular pressure (IOP) is fluid pressure inside the eyeball — the primary modifiable risk factor for glaucoma.',
    keywords: ['glaucoma', 'intraocular'],
    defaultAdvice: [
      'Ask for your exact intraocular pressure numbers (mmHg) at your next routine optometrist or ophthalmologist visit and log them in Autome.',
    ],
  },
  vte: {
    what: 'Venous thromboembolism (VTE) includes deep-vein blood clots (DVT) and pulmonary embolism. We evaluate single high-impact variants (Factor V Leiden, Prothrombin G20210A) alongside your clotting polygenic score.',
    keywords: ['clot', 'pulmonary embolism', 'thromb'],
    defaultAdvice: [
      'Hydrate and move/flex calves every 1–2 hours on flights longer than 4 hours.',
      'Share elevated clotting predisposition before major surgery or prolonged leg immobilization.',
    ],
  },
  lpa_variants: {
    what: 'Lipoprotein(a) [Lp(a)] is an inherited, sticky cholesterol particle that standard lipid panels do not include.',
    keywords: ['lipoprotein', 'ldl'],
    defaultAdvice: [
      'Ask to add a one-time Lipoprotein(a) blood test (prefer nmol/L units) to your next routine blood draw — levels stay mostly stable for life.',
    ],
  },
  t2d_prs: {
    what: 'Type 2 diabetes reflects long-term blood-sugar regulation and insulin sensitivity, measured directly via HbA1c, fasting glucose, and fasting insulin.',
    keywords: ['diabetes', 'blood sugar'],
    defaultAdvice: [
      'Include HbA1c and fasting glucose (plus fasting insulin if available) on routine blood work to verify your real-world glycemic control.',
    ],
  },
  mthfr_homocysteine: {
    what: 'MTHFR helps process folate to clear homocysteine. Most carriers have normal homocysteine when dietary folate and B12 are adequate.',
    keywords: ['folate', 'mthfr'],
    defaultAdvice: [
      'If you want to test whether MTHFR is actually affecting you, measure serum homocysteine, folate, and B12 rather than supplementing blindly.',
    ],
  },
  vitd_variants: {
    what: 'Vitamin D binding protein (GC) variants influence baseline circulating 25-OH vitamin D levels.',
    keywords: ['vitamin d'],
    defaultAdvice: [
      'Check a routine 25-OH vitamin D blood level (especially in winter) to tailor any supplementation to your real level.',
    ],
  },
  hfe: {
    what: 'HFE variants (C282Y, H63D) influence iron absorption and storage, checked directly via ferritin and fasting transferrin saturation.',
    keywords: ['iron', 'ferritin'],
    defaultAdvice: [
      'Pair ferritin with a fasting transferrin saturation test to see your actual iron balance.',
    ],
  },
}

export function buildGvrBrief(
  entry: PriorPhenotypeEntry,
  bucket: string,
  statusLabel: string,
): GvrBrief {
  const bio = GVR_BIOLOGY[entry.entry_key]
  const label = entry.prior_label || entry.entry_key
  const latestMap = entry.latest_observed ?? {}
  const primaryPairs = Object.entries(latestMap).filter(([, v]) => !v.context_only)
  const flaggedPrimary = primaryPairs.filter(
    ([, v]) => (v.high != null && v.value > v.high) || (v.low != null && v.value < v.low),
  )

  // Extract chronological history across all observed series
  const history: GvrHistoryItem[] = []
  for (const [marker, arr] of Object.entries(entry.observed ?? {})) {
    if (!Array.isArray(arr)) continue
    for (const item of arr) {
      const flagged =
        (item.high != null && item.value > item.high) ||
        (item.low != null && item.value < item.low)
      history.push({
        date: String(item.date ?? '').slice(0, 10),
        marker,
        value: item.value,
        unit: item.unit ?? '',
        ref: item.low != null && item.high != null
          ? `${item.low}–${item.high}`
          : item.high != null
            ? `< ${item.high}`
            : item.low != null
              ? `> ${item.low}`
              : '—',
        flagged,
      })
    }
  }
  history.sort((a, b) => b.date.localeCompare(a.date))

  const pct = entry.prior_percentile
  const pctStr = pct != null ? `${ordinalPct(pct)} percentile` : null
  const pctBand =
    pct == null
      ? 'Typical'
      : pct < 25
        ? 'Low'
        : pct < 40
          ? 'Below-average'
          : pct <= 60
            ? 'Average'
            : pct < 85
              ? 'Above-average'
              : 'High'
  const pgx = entry.prior_value?.pgx
  const priorPhrase = pgx
    ? `${pgx.gene} ${formatStarAllele(pgx.diplotype)}${pgx.phenotype ? ` — ${pgx.phenotype}` : ''}`
    : pctStr
      ? `${pctStr} genetic score`
      : 'genetic marker'

  const firstPrimary = primaryPairs[0]
  const firstPrimaryVal = firstPrimary
    ? `${firstPrimary[1].value}${firstPrimary[1].unit ? ` ${firstPrimary[1].unit}` : ''}`
    : null
  const cacPair = primaryPairs.find(([k]) => k.toLowerCase().includes('cac'))
  const shortTrait = label.replace(/\s+PRS$/i, '')

  const flaggedSummary = flaggedPrimary
    .map(([k, v]) => `${k} (${v.value}${v.unit ? ` ${v.unit}` : ''})`)
    .join(', ')

  let headline: string
  let verdictDetail: string

  if (bucket === 'actionable-med') {
    headline =
      entry.entry_key === 'slco1b1_lipids'
        ? 'Important before starting a statin — guides choice and dose even when labs look manageable'
        : `Important before starting affected medications — ${pgx?.gene ?? shortTrait} guides choice and dose`
    verdictDetail = `Unlike a disease-risk score, ${priorPhrase} changes how your body handles specific medications regardless of whether your current labs are in range.${flaggedSummary ? ` Because ${flaggedSummary} is currently out of range, keeping this pharmacogenomic rule on hand is immediately practical.` : ''}`
  } else if (bucket === 'explains-lab') {
    const markerName = flaggedPrimary[0]?.[0] ?? firstPrimary?.[0] ?? 'lab'
    headline = pgx
      ? `Your ${pgx.gene} genes directly explain your elevated ${markerName.toLowerCase()} (liver enzymes normal)`
      : `Your genetic baseline directly explains your elevated ${markerName.toLowerCase()}`
    verdictDetail = `Your measured ${flaggedSummary || 'biomarker'} sits mildly above range while supporting liver/context markers are normal — strongly consistent with your inherited ${priorPhrase} rather than acute organ injury.`
  } else if (bucket === 'not-the-genes') {
    const markerName = flaggedPrimary[0]?.[0] ?? firstPrimary?.[0] ?? 'marker'
    const isLow = (entry.prior_value?.direction ?? 'higher') === 'lower'
    headline = `${pctBand} ${shortTrait.replace(/\s+cholesterol$/i, '')} genetic risk, yet ${markerName} is ${isLow ? 'below range' : 'elevated'} — likely lifestyle or non-genetic drivers`
    verdictDetail = `Your genetic baseline for ${shortTrait} is not elevated (${priorPhrase}), yet ${flaggedSummary || 'your latest measurement'} sits outside the optimal range. That usually means non-genetic factors (lifestyle, nutrition, sleep, age, or medications) are driving the number — which also means it is often highly modifiable.`
  } else if (bucket === 'confirmed-high') {
    const markerName = flaggedPrimary[0]?.[0] ?? firstPrimary?.[0]
    headline = `High genetic risk (${pgx ? `${pgx.gene} ${formatStarAllele(pgx.diplotype)}` : pctStr ?? shortTrait}) confirmed in your latest ${markerName ? markerName : 'lab'}`
    verdictDetail = `Both your genetic prior (${priorPhrase}) and your measured ${flaggedSummary || 'biomarker'} point in the same elevated direction. This is a high-value area to actively monitor and discuss with your physician.`
  } else if (bucket === 'outperforming') {
    headline = pctStr
      ? `Beating a ${pctStr.replace(' percentile', '-percentile')} genetic headwind — measured labs are cleanly in range`
      : `Outperforming your genetics — measured labs are cleanly in range despite ${priorPhrase}`
    verdictDetail = `Even though your genetic prior sits elevated (${priorPhrase}), your actual measured biomarkers are currently within healthy limits. Keep up the habits or treatments producing those results.`
  } else if (bucket === 'untested' || entry.status === 'insufficient-data') {
    const recTestShort = entry.prior_value?.recommended_test
    headline = recTestShort
      ? `High genetic prior (${pctStr ?? priorPhrase}) — no matching lab yet; check ${recTestShort}`
      : `${label} — no matching measurement on file yet`
    verdictDetail = `Your genome is scored for ${label} (${priorPhrase}), but Autome doesn’t have a recent matching blood test or clinical reading yet to compare against it.`
  } else if (bucket === 'monitor') {
    headline = `High genetic baseline (${pctStr ?? priorPhrase}) — keep on routine watch even when readings look acceptable`
    verdictDetail = `Your genetic prior leans elevated (${priorPhrase}). Your latest readings are currently acceptable, making periodic routine checks the right balance.`
  } else {
    if (entry.entry_key === 'cad_prs' && cacPair && cacPair[1].value === 0) {
      headline = `${pctBand} genetic CAD score — backed up by a zero coronary calcium score`
    } else if (entry.entry_key === 'af_prs' && firstPrimaryVal) {
      headline = `${pctBand} atrial fibrillation genes — measured resting heart rate is ${firstPrimaryVal}`
    } else if (entry.entry_key === 'dbp_prs' && firstPrimaryVal) {
      headline = `${pctBand} diastolic BP genes — measured cleanly at ${firstPrimaryVal}`
    } else if (entry.entry_key === 'sbp_prs' && firstPrimaryVal) {
      headline = `${pctBand} genetic tilt for high systolic BP — measured at ${firstPrimaryVal}`
    } else if (firstPrimary && firstPrimaryVal) {
      headline = `${pctBand} ${shortTrait.toLowerCase()} genes — measured ${firstPrimary[0]} is in range (${firstPrimaryVal})`
    } else {
      headline = `${statusLabel} — measured reality lines up comfortably with your ${priorPhrase}`
    }
    verdictDetail = `Your ${priorPhrase} and your real-world measurements are both sitting comfortably in range — a reassuring baseline.`
  }

  const advice: string[] = []
  const recTest = entry.prior_value?.recommended_test
  if ((bucket === 'untested' || entry.status === 'insufficient-data') && recTest) {
    advice.push(`To test this genetic prior against reality, include ${recTest} on your next routine checkup and upload the result.`)
  }
  if (bio?.defaultAdvice) {
    advice.push(...bio.defaultAdvice)
  } else if (advice.length === 0) {
    advice.push(
      recTest
        ? `Continue tracking ${recTest} periodically and review changes with your clinician.`
        : 'Continue routine preventive checkups and review any out-of-range measurements with your physician.',
    )
  }

  return {
    headline,
    verdictDetail,
    whatItMeasures:
      bio?.what ??
      `Compares your inherited genetic baseline for ${label} against real-world blood tests or vitals so you can see whether a genetic tendency is actually showing up.`,
    advice,
    history,
    insightKeywords: bio?.keywords ?? [label.toLowerCase().split(/\s+/)[0]],
  }
}

export type GvrPerformanceBandKey =
  | 'underperforming'
  | 'overperforming'
  | 'monitor'
  | 'explains-lab'
  | 'actionable-med'
  | 'baseline'
  | 'untested'

export interface GvrSummaryRowLike {
  bucket: string
  entry: Pick<PriorPhenotypeEntry, 'entry_key' | 'prior_label'>
}

function shortGvrLabel(row: GvrSummaryRowLike): string {
  return (row.entry.prior_label || row.entry.entry_key)
    .replace(/\s+PRS$/i, '')
    .replace(/\s*\([^)]*\)\s*/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

function joinList(items: string[], max = 3): string {
  const uniq = [...new Set(items)].slice(0, max)
  if (uniq.length === 0) return ''
  if (uniq.length === 1) return uniq[0]
  if (uniq.length === 2) return `${uniq[0]} and ${uniq[1]}`
  return `${uniq.slice(0, -1).join(', ')}, and ${uniq[uniq.length - 1]}`
}

/**
 * Dynamic 2–3 sentence plain-English executive narrative summarizing how the
 * user's real labs and vitals compare against their genetic baseline:
 * overperforming vs. underperforming, elevated baselines on routine watch,
 * benign genetic explanations, actionable medications, and untested high-prior
 * gaps.
 */
export function buildGvrExecutiveSummary(
  rows: GvrSummaryRowLike[],
  extraUntestedCount = 0,
): string {
  const under = rows.filter(
    (r) => r.bucket === 'not-the-genes' || r.bucket === 'confirmed-high',
  )
  const over = rows.filter((r) => r.bucket === 'outperforming')
  const monitor = rows.filter((r) => r.bucket === 'monitor')
  const explains = rows.filter((r) => r.bucket === 'explains-lab')
  const meds = rows.filter((r) => r.bucket === 'actionable-med')
  const baseline = rows.filter((r) => r.bucket === 'baseline')
  const highUntested = rows.filter((r) => r.bucket === 'untested')

  const measuredCount =
    under.length + over.length + monitor.length + explains.length + baseline.length + meds.length
  const sentences: string[] = []

  // Sentence 1: Core overperforming vs. underperforming contrast
  if (over.length > 0 && under.length > 0) {
    sentences.push(
      `Across ${measuredCount} evaluated marker${measuredCount === 1 ? '' : 's'}, you are beating your genetics on ${over.length} (${joinList(over.map(shortGvrLabel))}) while ${under.length} ${under.length === 1 ? 'marker is' : 'markers are'} underperforming your genetic baseline (${joinList(under.map(shortGvrLabel))}).`,
    )
  } else if (over.length > 0) {
    sentences.push(
      `Across ${measuredCount} evaluated marker${measuredCount === 1 ? '' : 's'}, you are outperforming your genetics on ${over.length} (${joinList(over.map(shortGvrLabel))}), with no measured markers currently underperforming.`,
    )
  } else if (under.length > 0) {
    const nonGen = under.filter((r) => r.bucket === 'not-the-genes')
    const confirmed = under.filter((r) => r.bucket === 'confirmed-high')
    const detail =
      nonGen.length > 0 && confirmed.length === 0
        ? ' — driven by non-genetic factors despite low genetic risk'
        : confirmed.length > 0 && nonGen.length === 0
          ? ' — where high genetic risk is confirmed in your latest labs'
          : ''
    sentences.push(
      `Across ${measuredCount} evaluated marker${measuredCount === 1 ? '' : 's'}, ${under.length} ${under.length === 1 ? 'marker is' : 'markers are'} underperforming your genetic baseline (${joinList(under.map(shortGvrLabel))})${detail}.`,
    )
  } else if (monitor.length > 0) {
    sentences.push(
      `Across ${measuredCount} evaluated marker${measuredCount === 1 ? '' : 's'}, no markers are currently out of range in a predicted risk direction, while ${monitor.length} elevated genetic baseline${monitor.length === 1 ? '' : 's'} (${joinList(monitor.map(shortGvrLabel))}) warrant${monitor.length === 1 ? 's' : ''} routine watch.`,
    )
  } else if (measuredCount > 0) {
    sentences.push(
      `Across ${measuredCount} evaluated marker${measuredCount === 1 ? '' : 's'}, your measured labs and vitals are tracking cleanly on pace with your genetic baseline.`,
    )
  }

  // Sentence 2: Benign genetic explanations, actionable medication genetics, and routine monitor baselines
  const secondaryClauses: string[] = []
  if (monitor.length > 0 && (over.length > 0 || under.length > 0)) {
    secondaryClauses.push(
      `${monitor.length} elevated genetic baseline${monitor.length === 1 ? '' : 's'} (${joinList(monitor.map(shortGvrLabel))}) warrant${monitor.length === 1 ? 's' : ''} routine watch`,
    )
  }
  if (explains.length > 0) {
    secondaryClauses.push(
      `your genome provides a benign genetic explanation for ${explains.length} flagged lab${explains.length === 1 ? '' : 's'} (${joinList(explains.map(shortGvrLabel))}) alongside normal supporting markers`,
    )
  }
  if (meds.length > 0) {
    secondaryClauses.push(
      `you have ${meds.length} actionable medication rule${meds.length === 1 ? '' : 's'} (${joinList(meds.map(shortGvrLabel))}) to keep on hand`,
    )
  }
  if (secondaryClauses.length > 0) {
    const first = secondaryClauses[0].charAt(0).toUpperCase() + secondaryClauses[0].slice(1)
    if (secondaryClauses.length === 1) {
      sentences.push(`${first}.`)
    } else if (secondaryClauses.length === 2) {
      sentences.push(`${first}, and ${secondaryClauses[1]}.`)
    } else {
      sentences.push(`${first}; ${secondaryClauses[1]}; and ${secondaryClauses[2]}.`)
    }
  }

  // Sentence 3: Untested high priors (or on-track closing context)
  if (highUntested.length > 0) {
    sentences.push(
      `${highUntested.length} high-prior marker${highUntested.length === 1 ? '' : 's'} (${joinList(highUntested.map(shortGvrLabel))}) still ${highUntested.length === 1 ? 'lacks' : 'lack'} a matching blood test or repeat reading.`,
    )
  } else if (sentences.length < 2 && baseline.length > 0) {
    sentences.push(
      `${baseline.length} additional marker${baseline.length === 1 ? '' : 's'} ${baseline.length === 1 ? 'is' : 'are'} sitting comfortably in range${extraUntestedCount > 0 ? `, with ${extraUntestedCount} untested marker${extraUntestedCount === 1 ? '' : 's'} available below` : ''}.`,
    )
  }

  return sentences.join(' ')
}
